"""Phase 4 session recording and command search API routes."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, TypedDict
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.api.session_recording_schemas import (
    GraphicalAuditMark,
    GraphicalPlaybackSessionResponse,
    GraphicalRecordingManifestResponse,
    GraphicalReplayableMapResponse,
    SessionCommandEventCreate,
    SessionCommandEventListResponse,
    SessionCommandEventResponse,
    SessionRecordingCreate,
    SessionRecordingResponse,
)
from app.api.sessions.access import load_session, org_condition, scoped_organization
from app.api.sessions.routes import get_graphical_recording_coordinator, recording_store
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, current_user
from app.graphical.recording import (
    GraphicalCommandMark,
    GraphicalPlaybackSession,
    GraphicalRecordingCoordinator,
    GraphicalRecordingError,
)
from app.models.connector import Connector
from app.models.session_recording import SessionCommandEvent, SessionRecording
from app.policy.repository import build_tenant_policy_service
from app.policy.schemas import (
    CommandDecisionRequest,
    CommandDecisionResponse,
    CommandFilterEffect,
    MaskingRequest,
    ResourceRef,
    SubjectRef,
)
from app.rbac.permissions import (
    has_any_permission,
    require_any_permission_or_403,
    require_permission_or_403,
)
from app.services.command_risk import RiskLevel, is_blocked, risk_level
from app.services.command_search import (
    CommandSearchBackendError,
    ElasticsearchCommandSearchBackend,
)
from app.services.http_public_error import logged_client_error
from app.services.safe_exception import log_redacted_exception
from app.services.session_observation import SessionObservationBroker, session_observation_broker
from app.services.terminal_recording import FORMAT, RecordingError, verified_cast
from app.tenancy.scope import actor_scope_from_user

router = APIRouter(tags=["会话录制"])
logger = logging.getLogger(__name__)
COMMAND_SEARCH_LIMIT = 200


def _graphical_http_status(code: str) -> int:
    """跨租户与缺失统一 404（不存在）；完整性冲突 409；永不返回「没权限」文案。"""

    if code == "GRAPHICAL_RECORDING_INTEGRITY_ERROR":
        return 409
    return 404


def _playback_response(session: GraphicalPlaybackSession) -> GraphicalPlaybackSessionResponse:
    return GraphicalPlaybackSessionResponse(
        recording_id=session.recording_id,
        tenant_id=session.tenant_id,
        status=session.status,
        storage_uri=session.storage_uri,
        byte_count=session.byte_count,
        content_sha256=session.content_sha256,
        started_at=session.started_at,
        ended_at=session.ended_at,
        session_id=session.session_id,
        subject_id=session.subject_id,
        asset_id=session.asset_id,
        account_id=session.account_id,
        protocol=session.protocol,
        audit_marks=(
            [_audit_mark(mark, session.protocol) for mark in session.command_marks]
            or [GraphicalAuditMark(offset_ms=offset) for offset in session.audit_marks_ms]
        ),
    )


_SECRET_ASSIGNMENT_PATTERN = re.compile(r"(?i)\b(token|password|secret|credential)=\S+")


@router.post(
    "/sessions/{session_id}/recordings",
    response_model=SessionRecordingResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_session_recording(
    session_id: str,
    data: SessionRecordingCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> SessionRecordingResponse:
    _require_recording_permission(user, "session-recordings:write")
    recording = SessionRecording(
        tenant_id=str(user.get("tenant_id") or "default"),
        session_id=session_id,
        subject_id=str(user.get("id") or ""),
        asset_id=data.asset_id,
        account_id=data.account_id,
        protocol=data.protocol,
        storage_uri=data.storage_uri,
        status="recording",
    )
    db.add(recording)
    await db.commit()
    await db.refresh(recording)
    return _recording_response(recording)


@router.post(
    "/session-recordings/{recording_id}/commands",
    response_model=SessionCommandEventResponse,
    status_code=status.HTTP_201_CREATED,
)
async def append_session_command_event(
    recording_id: int,
    data: SessionCommandEventCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> SessionCommandEventResponse:
    _require_recording_permission(user, "session-recordings:write")
    recording = await _get_scoped_recording(db=db, user=user, recording_id=recording_id)
    _ensure_recording_is_open(recording)
    event = await _persist_command_event(db=db, user=user, recording=recording, data=data)
    await _publish_observation_event(event)
    return _command_response(event, recording.protocol)


@router.post(
    "/connectors/{connector_id}/session-recordings/{recording_id}/commands",
    response_model=SessionCommandEventResponse,
    status_code=status.HTTP_201_CREATED,
)
async def ingest_connector_session_command_event(
    connector_id: int,
    recording_id: int,
    data: SessionCommandEventCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> SessionCommandEventResponse:
    _require_recording_permission(user, "connectors:write")
    await _get_active_scoped_connector(db=db, user=user, connector_id=connector_id)
    recording = await _get_scoped_recording(db=db, user=user, recording_id=recording_id)
    _ensure_recording_is_open(recording)
    event = await _persist_command_event(db=db, user=user, recording=recording, data=data)
    await _publish_observation_event(event)
    return _command_response(event, recording.protocol)


@router.get(
    "/session-recordings/{recording_id}/commands",
    response_model=SessionCommandEventListResponse,
)
async def list_session_recording_commands(
    recording_id: int,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> SessionCommandEventListResponse:
    recording = await readable_recording(db, user, recording_id)
    result = await db.execute(
        select(SessionCommandEvent)
        .where(SessionCommandEvent.tenant_id == recording.tenant_id)
        .where(
            SessionCommandEvent.recording_id == recording.id,
            SessionCommandEvent.session_id == recording.session_id,
        )
        .order_by(SessionCommandEvent.sequence.asc(), SessionCommandEvent.id.asc())
    )
    events = result.scalars().all()
    items = [_command_response(event, recording.protocol) for event in events]
    return SessionCommandEventListResponse(items=items, total=len(items))


@router.post(
    "/session-recordings/{recording_id}/close",
    response_model=SessionRecordingResponse,
)
async def close_session_recording(
    recording_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> SessionRecordingResponse:
    _require_recording_permission(user, "session-recordings:write")
    recording = await _get_scoped_recording(db=db, user=user, recording_id=recording_id)
    if recording.status != "recording" or recording.recording_format == FORMAT:
        raise HTTPException(status_code=404, detail="SESSION_RECORDING_NOT_FOUND")

    recording.status = "closed"
    recording.ended_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(recording)
    return _recording_response(recording)


@router.get(
    "/session-recordings/graphical-replayable",
    response_model=GraphicalReplayableMapResponse,
)
async def list_graphical_replayable(
    session_ids: str = Query(default="", max_length=8000),
    user: dict[str, Any] = Depends(current_user),
    coordinator: GraphicalRecordingCoordinator = Depends(get_graphical_recording_coordinator),
) -> GraphicalReplayableMapResponse:
    """批量查询哪些会话有可重放图形录像；用于列表行显示「重放」。"""

    ids = [part.strip() for part in session_ids.split(",") if part.strip()]
    if scoped_organization(user) or not has_any_permission(
        user.get("permissions", []), "audit:read", "session-recordings:read"
    ):
        async with coordinator.session_factory() as db:
            ids = list(
                await db.scalars(
                    select(SessionRecording.session_id).where(
                        *recording_scope(user),
                        SessionRecording.session_id.in_(ids),
                        *(
                            []
                            if has_any_permission(
                                user.get("permissions", ()), "session-recordings:read", "audit:read"
                            )
                            else [SessionRecording.subject_id == str(user["id"])]
                        ),
                    )
                )
            )
    mapping = await coordinator.list_replayable_session_ids(
        ids, tenant_id=str(user.get("tenant_id") or "default")
    )
    return GraphicalReplayableMapResponse(items=mapping)


@router.get("/session-recordings/commands", response_model=SessionCommandEventListResponse)
async def search_session_commands(
    query: str = Query(min_length=1, max_length=120),
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> SessionCommandEventListResponse:
    require_any_permission_or_403(user, "audit:read", "session-recordings:read")
    tenant_id = str(user.get("tenant_id") or "default")
    if settings.COMMAND_SEARCH_BACKEND == "elasticsearch" and not scoped_organization(user):
        backend = ElasticsearchCommandSearchBackend(
            endpoint=settings.COMMAND_SEARCH_ENDPOINT,
            index=settings.COMMAND_SEARCH_INDEX,
            bearer_token=settings.COMMAND_SEARCH_BEARER_TOKEN,
            timeout_seconds=settings.COMMAND_SEARCH_TIMEOUT_SECONDS,
        )
        try:
            search_result = await backend.search(
                tenant_id=tenant_id, query=query, limit=COMMAND_SEARCH_LIMIT
            )
        except CommandSearchBackendError as exc:
            raise HTTPException(
                status_code=503,
                detail=logged_client_error(logger, "command search failed", exc),
            ) from exc
        protocols: dict[int, str] = {}
        if search_result.items:
            recording_ids = {hit.recording_id for hit in search_result.items}
            protocol_rows = await db.execute(
                select(SessionRecording.id, SessionRecording.protocol).where(
                    *recording_scope(user), SessionRecording.id.in_(recording_ids)
                )
            )
            protocols = dict(protocol_rows.tuples().all())
        items = [
            SessionCommandEventResponse(
                id=hit.id,
                tenant_id=hit.tenant_id,
                recording_id=hit.recording_id,
                session_id=hit.session_id,
                sequence=hit.sequence,
                command=hit.command,
                exit_code=hit.exit_code,
                output_excerpt=hit.output_excerpt,
                occurred_at=hit.occurred_at,
                **_risk_fields(
                    hit.command, hit.output_excerpt, hit.exit_code, protocols.get(hit.recording_id, "")
                ),
            )
            for hit in search_result.items
        ]
        return SessionCommandEventListResponse(items=items, total=search_result.total)
    dialect_name = db.get_bind().dialect.name
    protocol_column = (
        select(SessionRecording.protocol)
        .where(SessionRecording.id == SessionCommandEvent.recording_id)
        .scalar_subquery()
    )
    result = await db.execute(
        select(SessionCommandEvent, func.count().over(), protocol_column)
        .where(SessionCommandEvent.tenant_id == tenant_id)
        .where(
            SessionCommandEvent.recording_id.in_(
                select(SessionRecording.id).where(*recording_scope(user))
            )
        )
        .where(_build_command_search_filter(query=query, dialect_name=dialect_name))
        .order_by(SessionCommandEvent.occurred_at.desc(), SessionCommandEvent.id.desc())
        .limit(COMMAND_SEARCH_LIMIT)
    )
    rows = result.all()
    items = [_command_response(event, protocol or "") for event, _, protocol in rows]
    return SessionCommandEventListResponse(items=items, total=rows[0][1] if rows else 0)


@router.get(
    "/session-recordings/{recording_id}/graphical-manifest",
    response_model=GraphicalRecordingManifestResponse,
)
async def get_graphical_recording_manifest(
    recording_id: int,
    user: dict[str, Any] = Depends(current_user),
    coordinator: GraphicalRecordingCoordinator = Depends(get_graphical_recording_coordinator),
) -> GraphicalRecordingManifestResponse:
    """返回同租户已完成图形录像的脱敏播放 manifest。"""

    await authorize_graphical(coordinator, user, recording_id)
    try:
        manifest = await coordinator.get_playback_manifest(
            recording_id, tenant_id=str(user.get("tenant_id") or "default")
        )
    except GraphicalRecordingError as exc:
        raise HTTPException(status_code=_graphical_http_status(exc.code), detail=exc.code) from exc
    return GraphicalRecordingManifestResponse(
        recording_id=manifest.recording_id,
        tenant_id=manifest.tenant_id,
        status=manifest.status,
        storage_uri=manifest.storage_uri,
        byte_count=manifest.byte_count,
        content_sha256=manifest.content_sha256,
        started_at=manifest.started_at,
        ended_at=manifest.ended_at,
    )


@router.get("/session-recordings/{recording_id}/graphical-content")
async def download_graphical_recording(
    recording_id: int,
    user: dict[str, Any] = Depends(current_user),
    coordinator: GraphicalRecordingCoordinator = Depends(get_graphical_recording_coordinator),
) -> Response:
    """下载同租户已完成图形录像，文件名不携带本地路径或租户内部布局。"""

    await authorize_graphical(coordinator, user, recording_id)
    try:
        content = await coordinator.read_playback_content(
            recording_id, tenant_id=str(user.get("tenant_id") or "default")
        )
    except GraphicalRecordingError as exc:
        raise HTTPException(status_code=_graphical_http_status(exc.code), detail=exc.code) from exc
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="recording-{recording_id}.guac"'},
    )


@router.get(
    "/session-recordings/{recording_id}/graphical-playback",
    response_model=GraphicalPlaybackSessionResponse,
)
async def get_graphical_playback_session(
    recording_id: int,
    user: dict[str, Any] = Depends(current_user),
    coordinator: GraphicalRecordingCoordinator = Depends(get_graphical_recording_coordinator),
) -> GraphicalPlaybackSessionResponse:
    """控制台内重放：同租户 + completed + hash 一致才返回；跨租户 404。"""

    await authorize_graphical(coordinator, user, recording_id)
    try:
        session = await coordinator.get_playback_session(
            recording_id, tenant_id=str(user.get("tenant_id") or "default")
        )
    except GraphicalRecordingError as exc:
        raise HTTPException(status_code=_graphical_http_status(exc.code), detail=exc.code) from exc
    return _playback_response(session)


@router.get(
    "/sessions/{session_id}/graphical-recording",
    response_model=GraphicalPlaybackSessionResponse,
)
async def get_session_graphical_recording(
    session_id: str,
    user: dict[str, Any] = Depends(current_user),
    coordinator: GraphicalRecordingCoordinator = Depends(get_graphical_recording_coordinator),
) -> GraphicalPlaybackSessionResponse:
    """会话/审计行「重放」入口：无可重放录像时 404（不存在）。"""

    if scoped_organization(user) or not has_any_permission(
        user.get("permissions", []), "audit:read", "session-recordings:read"
    ):
        async with coordinator.session_factory() as db:
            await load_session(db, user, session_id)
    session = await coordinator.find_replayable_by_session(
        session_id, tenant_id=str(user.get("tenant_id") or "default")
    )
    if session is None:
        raise HTTPException(status_code=404, detail="GRAPHICAL_RECORDING_NOT_FOUND")
    return _playback_response(session)


async def _persist_command_event(
    *,
    db: AsyncSession,
    user: dict[str, Any],
    recording: SessionRecording,
    data: SessionCommandEventCreate,
) -> SessionCommandEvent:
    """在入库前走 PolicyDecisionService：拒绝则阻断并审计，放行则脱敏后落库。

    SSH / K8s 连接器均经 ``HttpCommandEventSink`` POST 到本路径，因此这是 #t65
    命令过滤与脱敏在生产管线上的接线点。拒绝时**不落明文命令**。
    """

    policy = await build_tenant_policy_service(db, actor_scope_from_user(user))
    tenant_id = recording.tenant_id
    subject = SubjectRef(
        id=recording.subject_id or str(user.get("id") or ""),
        type="user",
        tenant_id=tenant_id,
    )
    resource = ResourceRef(
        id=recording.asset_id,
        type=recording.protocol or "asset",
        tenant_id=tenant_id,
    )
    try:
        decision = policy.evaluate_command(
            CommandDecisionRequest(
                subject=subject,
                resource=resource,
                account_id=recording.account_id,
                command=data.command,
            )
        )
    except Exception:
        decision = CommandDecisionResponse(
            effect=CommandFilterEffect.DENY,
            action="reject",
            reason_code="COMMAND_EVALUATE_FAILED",
            explain_trace=["evaluate_command_failed"],
            audit_event_id=f"pde_{uuid4().hex}",
        )
    if decision.effect in (CommandFilterEffect.DENY, CommandFilterEffect.REVIEW):
        await _audit_rejected_command(user=user, recording=recording, data=data, decision=decision)
        raise HTTPException(status_code=403, detail=decision.reason_code)

    masking = policy.mask(
        MaskingRequest(
            subject=subject,
            resource=resource,
            account_id=recording.account_id,
            text=data.output_excerpt,
        )
    )
    event = SessionCommandEvent(
        tenant_id=recording.tenant_id,
        recording_id=recording.id,
        session_id=recording.session_id,
        sequence=data.sequence,
        command=data.command,
        exit_code=data.exit_code,
        output_excerpt=_redact_command_excerpt(masking.masked_text),
    )
    db.add(event)
    await db.commit()
    await db.refresh(event)
    return event


async def _publish_observation_event(
    event: SessionCommandEvent, broker: SessionObservationBroker | None = None
) -> None:
    """把已脱敏命令事件送入观察 broker；观察故障不阻断已经落库的审计事件。"""

    try:
        occurred_at = _as_utc(event.occurred_at)
        await (broker or session_observation_broker).publish(
            event.session_id,
            {
                "type": "session.command",
                "session_id": event.session_id,
                "recording_id": event.recording_id,
                "sequence": event.sequence,
                "command": event.command,
                "exit_code": event.exit_code,
                "output_excerpt": event.output_excerpt,
                "occurred_at": occurred_at.isoformat() if occurred_at else None,
            },
        )
    except Exception as exc:  # noqa: BLE001 - observation is an optional side channel
        log_redacted_exception(logger, "session observation broker publish failed", exc)


async def _audit_rejected_command(
    *,
    user: dict[str, Any],
    recording: SessionRecording,
    data: SessionCommandEventCreate,
    decision: CommandDecisionResponse,
) -> None:
    """把拒绝写入审计账本；metadata 只存命令摘要哈希，不落明文。"""

    await audit_service.create_event(
        AuditEventCreate(
            event_type="session.command.rejected",
            category=AuditCategory.policy,
            action="command.reject",
            resource_type="session_recording",
            resource_id=str(recording.id),
            session_id=recording.session_id,
            severity=AuditSeverity.high,
            message="Command rejected by command-filter ACL",
            metadata={
                "reason_code": decision.reason_code,
                "matched_acl_id": decision.matched_acl_id,
                "matched_command_group_id": decision.matched_command_group_id,
                "command_sha256": hashlib.sha256(data.command.encode("utf-8")).hexdigest(),
                "sequence": data.sequence,
                "policy_audit_event_id": decision.audit_event_id,
            },
        ),
        user,
    )


async def _get_scoped_recording(
    *, db: AsyncSession, user: dict[str, Any], recording_id: int
) -> SessionRecording:
    tenant_id = str(user.get("tenant_id") or "default")
    result = await db.execute(
        select(SessionRecording)
        .where(SessionRecording.id == recording_id)
        .where(SessionRecording.tenant_id == tenant_id, *recording_scope(user))
    )
    recording = result.scalar_one_or_none()
    if recording is None:
        raise HTTPException(status_code=404, detail="SESSION_RECORDING_NOT_FOUND")
    return recording


async def _get_active_scoped_connector(
    *, db: AsyncSession, user: dict[str, Any], connector_id: int
) -> Connector:
    tenant_id = str(user.get("tenant_id") or "default")
    result = await db.execute(
        select(Connector)
        .where(Connector.id == connector_id)
        .where(Connector.tenant_id == tenant_id)
    )
    connector = result.scalar_one_or_none()
    if connector is None:
        raise HTTPException(status_code=404, detail="CONNECTOR_NOT_FOUND")
    if connector.status != "active":
        raise HTTPException(status_code=403, detail="CONNECTOR_NOT_ACTIVE")
    return connector


def _require_recording_permission(user: dict[str, Any], permission: str) -> None:
    require_permission_or_403(user, permission)


def _ensure_recording_is_open(recording: SessionRecording) -> None:
    if recording.status != "recording" or recording.recording_format == FORMAT:
        raise HTTPException(status_code=404, detail="SESSION_RECORDING_NOT_FOUND")


def _build_command_search_filter(*, query: str, dialect_name: str) -> ColumnElement[bool]:
    if dialect_name == "postgresql":
        document = func.to_tsvector(
            "simple",
            func.concat(SessionCommandEvent.command, " ", SessionCommandEvent.output_excerpt),
        )
        return document.bool_op("@@")(func.plainto_tsquery("simple", query))

    pattern = f"%{query}%"
    return or_(
        SessionCommandEvent.command.ilike(pattern),
        SessionCommandEvent.output_excerpt.ilike(pattern),
    )


def _recording_response(recording: SessionRecording) -> SessionRecordingResponse:
    return SessionRecordingResponse(
        id=recording.id,
        tenant_id=recording.tenant_id,
        session_id=recording.session_id,
        subject_id=recording.subject_id,
        asset_id=recording.asset_id,
        account_id=recording.account_id,
        protocol=recording.protocol,
        status=recording.status,
        storage_uri=recording.storage_uri,
        content_sha256=recording.content_sha256,
        byte_count=recording.byte_count,
        failure_reason=recording.failure_reason,
        started_at=_as_utc(recording.started_at),
        ended_at=_as_utc(recording.ended_at),
    )


class _RiskFields(TypedDict):
    risk_level: RiskLevel
    blocked: bool


def _risk_fields(
    command: str, output_excerpt: str, exit_code: int | None, protocol: str
) -> _RiskFields:
    blocked = is_blocked(command, output_excerpt, exit_code)
    return {"risk_level": risk_level(command, blocked=blocked, protocol=protocol), "blocked": blocked}


def _audit_mark(mark: GraphicalCommandMark, protocol: str) -> GraphicalAuditMark:
    command = _redact_command_excerpt(mark.command)
    risk = _risk_fields(mark.command, mark.output_excerpt, mark.exit_code, protocol)
    if risk["blocked"]:
        summary = "命令已拦截"
    else:
        summary = "高危命令" if risk["risk_level"] == "high" else "命令执行"
    return GraphicalAuditMark(
        offset_ms=mark.offset_ms,
        label=command[:80],
        severity=risk["risk_level"],
        summary=summary,
    )


def _command_response(event: SessionCommandEvent, protocol: str) -> SessionCommandEventResponse:
    return SessionCommandEventResponse(
        **_risk_fields(event.command, event.output_excerpt, event.exit_code, protocol),
        id=event.id,
        tenant_id=event.tenant_id,
        recording_id=event.recording_id,
        session_id=event.session_id,
        sequence=event.sequence,
        command=_redact_command_excerpt(event.command),
        exit_code=event.exit_code,
        output_excerpt=_redact_command_excerpt(event.output_excerpt),
        occurred_at=_as_utc(event.occurred_at),
    )


def _redact_command_excerpt(value: str) -> str:
    return _SECRET_ASSIGNMENT_PATTERN.sub(lambda match: f"{match.group(1)}=[REDACTED]", value)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def recording_scope(user: dict[str, Any]) -> list[ColumnElement[bool]]:
    tenant = str(user.get("tenant_id") or "default")
    conditions: list[ColumnElement[bool]] = [SessionRecording.tenant_id == tenant]
    if org := scoped_organization(user):
        conditions.append(
            org_condition(
                org,
                tenant,
                SessionRecording.subject_id.expression,
                SessionRecording.session_id.expression,
            )
        )
    return conditions


async def readable_recording(
    db: AsyncSession, user: dict[str, Any], recording_id: int
) -> SessionRecording:
    rec = await _get_scoped_recording(db=db, user=user, recording_id=recording_id)
    if rec.subject_id != str(user["id"]):
        require_any_permission_or_403(
            user, "session-recordings:read", "audit:read", "sessions:manage"
        )
    return rec


async def authorize_graphical(
    coordinator: GraphicalRecordingCoordinator, user: dict[str, Any], recording_id: int
) -> None:
    if scoped_organization(user) or not has_any_permission(
        user.get("permissions", ()), "session-recordings:read", "audit:read"
    ):
        async with coordinator.session_factory() as db:
            await readable_recording(db, user, recording_id)


@router.get("/sessions/{session_id}/recordings")
async def recordings_for_session(
    session_id: str,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> list[SessionRecordingResponse]:
    session = await load_session(db, user, session_id)
    records = await db.scalars(
        select(SessionRecording)
        .where(
            *recording_scope(user),
            SessionRecording.session_id == session_id,
            SessionRecording.subject_id == session.subject_id,
        )
        .order_by(SessionRecording.id.desc())
    )
    return [_recording_response(rec).model_copy(update={"storage_uri": ""}) for rec in records]


@router.get("/session-recordings/{recording_id}")
async def recording_detail(
    recording_id: int,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> SessionRecordingResponse:
    return _recording_response(await readable_recording(db, user, recording_id)).model_copy(
        update={"storage_uri": ""}
    )


@router.get(
    "/session-recordings/{recording_id}/cast",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/x-asciicast": {}}}},
)
async def cast_recording(
    recording_id: int,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> StreamingResponse:
    rec = await readable_recording(db, user, recording_id)
    if rec.protocol not in {"ssh", "k8s", "kubernetes"}:
        raise HTTPException(404, "CAST_UNAVAILABLE")

    if rec.recording_format == FORMAT:
        if rec.status != "closed":
            raise HTTPException(409, "CAST_UNAVAILABLE")
        try:
            data = await verified_cast(db, rec, recording_store(terminal=True))
        except (RecordingError, GraphicalRecordingError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(409, "CAST_INTEGRITY_ERROR") from exc
        return StreamingResponse(
            iter([data]), media_type="application/x-asciicast",
            headers={"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="recording-{rec.id}.cast"'},
        )

    # Never open storage_uri: it may have been supplied by an external recorder.
    async def frames() -> AsyncIterator[str]:
        started = _as_utc(rec.started_at) or datetime.now(UTC)
        yield (
            json.dumps(
                {
                    "version": 2,
                    "width": 100,
                    "height": 30,
                    "timestamp": int(started.timestamp()),
                    "mode": "commands",
                }
            )
            + "\n"
        )
        events = await db.stream_scalars(
            select(SessionCommandEvent)
            .where(
                SessionCommandEvent.recording_id == rec.id,
                SessionCommandEvent.tenant_id == rec.tenant_id,
                SessionCommandEvent.session_id == rec.session_id,
            )
            .order_by(SessionCommandEvent.occurred_at, SessionCommandEvent.id)
            .execution_options(yield_per=200)
        )
        async for event in events:
            seconds = max(0, ((_as_utc(event.occurred_at) or started) - started).total_seconds())
            text = f"$ {event.command}\r\n{event.output_excerpt}\r\n"
            yield json.dumps([seconds, "o", _redact_command_excerpt(text)]) + "\n"

    return StreamingResponse(
        frames(),
        media_type="application/x-asciicast",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="recording-{rec.id}.cast"',
        },
    )
