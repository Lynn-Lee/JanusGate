"""Session metadata, monitoring and audited termination."""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import String, and_, cast, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_body_reason
from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.api.batch import MAX_BATCH_SIZE, BatchReason, BatchResult, run_batch
from app.api.sessions.access import ISSUES, OPEN, READ, TERMINATE, load_session, visible
from app.api.sessions.routes import app_service
from app.api.sessions.service import SessionGatewayService, _session_to_record
from app.api.sessions.timing import expiries, idle_seconds, session_clock
from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, current_user
from app.models.asset import Asset
from app.models.audit import AuditEventModel
from app.models.graphical import GraphicalSessionLease as Lease
from app.models.session import SessionModel as Session
from app.models.session_recording import SessionRecording
from app.models.user import User
from app.policy.schemas import TerminalMode
from app.rbac.permissions import require_any_permission_or_403
from app.services.session_events import notify_session_changed

router = APIRouter(tags=["sessions"])
MAX_OFFSET = 1_000_000


class Summary(BaseModel):
    idle_timeout_seconds: int | None = None
    grant_expires_at: str | None = None
    terminal_mode: TerminalMode = "raw_pty"
    id: str
    subject_id: str
    subject_username: str = ""
    asset_id: str
    asset_name: str = ""
    asset_address: str = ""
    account_id: str
    protocol: str
    client_ip: str
    status: str
    created_at: datetime
    updated_at: datetime
    closed_at: datetime | None
    owner_instance_id: str | None = None
    last_heartbeat_at: datetime | None = None
    close_reason: str | None = None
    recording_ids: list[int] = Field(default_factory=list)


class Detail(Summary):
    connection_url: str | None = None
    connector_id: str
    workflow_request_id: str
    jit_grant_id: str
    audit_event_ids: list[str]
    lease_id: str | None = None
    pod: str = ""
    container: str = ""
    k8s_stream_mode: str = ""
    clipboard_policy: str = "bidirectional"


class Page(BaseModel):
    items: list[Summary]
    total: int
    limit: int
    offset: int


class Terminate(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class BatchClose(BatchReason):
    ids: Annotated[list[str], Field(min_length=1, max_length=MAX_BATCH_SIZE)]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


def summary(s: Session, username: str | None, name: str | None, address: str | None) -> Summary:
    result = Summary.model_validate(s, from_attributes=True)
    result.subject_username = username or ""
    result.asset_name = name or ""
    result.asset_address = address or ""
    for field in ("created_at", "updated_at", "closed_at", "last_heartbeat_at"):
        dt = getattr(result, field)
        if dt and dt.tzinfo is None:
            setattr(result, field, dt.replace(tzinfo=UTC))
    return result


async def recordings(db: AsyncSession, tenant: str, rows: list[Summary]) -> None:
    lookup = {s.id: s for s in rows}
    if lookup:
        records = await db.execute(
            select(SessionRecording.session_id, SessionRecording.id, SessionRecording.subject_id)
            .where(
                SessionRecording.tenant_id == tenant,
                SessionRecording.session_id.in_(lookup.keys()),
                SessionRecording.status != "failed",
            )
            .order_by(SessionRecording.id.desc())
        )
        for sid, rid, subject_id in records:
            if lookup[sid].subject_id == subject_id:
                lookup[sid].recording_ids.append(rid)


@router.get("/sessions/{session_id}", response_model_exclude_unset=True)
async def session_detail(
    session_id: str,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> Detail:
    s = await load_session(db, user, session_id)
    own = s.subject_id == str(user["id"])
    name = await db.scalar(
        select(User.username).where(
            User.tenant_id == s.tenant_id, cast(User.id, String) == s.subject_id
        )
    )
    asset = (
        await db.execute(
            select(Asset.name, Asset.address, Asset.clipboard_policy).where(
                Asset.tenant_id == s.tenant_id, cast(Asset.id, String) == s.asset_id
            )
        )
    ).first()
    item = summary(s, name, asset[0] if asset else None, asset[1] if asset else None)
    await recordings(db, s.tenant_id, [item])
    ctx = (
        await db.scalar(
            select(AuditEventModel.event_metadata)
            .where(
                AuditEventModel.tenant_id == s.tenant_id,
                AuditEventModel.session_id == s.id,
                AuditEventModel.event_type.in_(ISSUES),
            )
            .limit(1)
        )
        or {}
    )
    lease = (
        await db.scalar(
            select(Lease.id).where(
                Lease.session_id == s.id,
                Lease.tenant_id == s.tenant_id,
                Lease.subject_id == s.subject_id,
            )
        )
        if own and s.protocol in ("rdp", "vnc")
        else None
    )
    timing = await session_clock(db, s.tenant_id, s.jit_grant_id)
    item.idle_timeout_seconds = timing.idle_timeout_seconds
    item.grant_expires_at = timing.grant_expires_at
    fields = item.model_dump()
    if own:
        fields["connection_url"] = s.connection_url
    return Detail(
        **fields,
        connector_id=s.connector_id,
        workflow_request_id=s.workflow_request_id,
        jit_grant_id=s.jit_grant_id,
        audit_event_ids=s.audit_event_ids,
        lease_id=lease,
        pod=ctx.get("pod", ""),
        container=ctx.get("container", ""),
        k8s_stream_mode=ctx.get("k8s_stream_mode", ""),
        clipboard_policy=asset[2] if asset else "bidirectional",
    )


@router.get("/admin/sessions/")
async def admin_sessions(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
    status: str = "",
    protocol: str = "",
    actor: str = "",
    subject_id: str = "",
    asset_id: str = "",
    q: str = Query("", max_length=200),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=MAX_OFFSET),
    page: int | None = Query(None, ge=1, le=10_000),
    page_size: int | None = Query(None, ge=1, le=200),
) -> Page:
    require_any_permission_or_403(user, *READ)
    limit = page_size or limit
    if page is not None:
        offset = (page - 1) * limit
        if offset > MAX_OFFSET:
            raise HTTPException(422, "SESSION_OFFSET_TOO_LARGE")
    stmt = (
        select(Session, User.username, Asset.name, Asset.address)
        .outerjoin(
            User,
            and_(User.tenant_id == Session.tenant_id, cast(User.id, String) == Session.subject_id),
        )
        .outerjoin(
            Asset,
            and_(Asset.tenant_id == Session.tenant_id, cast(Asset.id, String) == Session.asset_id),
        )
        .where(*visible(user))
    )
    if status == "online":
        stmt = stmt.where(Session.status.in_(OPEN))
    elif status == "history":
        stmt = stmt.where(Session.status.not_in(OPEN))
    elif status:
        stmt = stmt.where(Session.status == status)
    if protocol:
        stmt = stmt.where(Session.protocol == protocol)
    if actor:
        stmt = stmt.where(or_(User.username == actor, Session.subject_id == actor))
    if subject_id:
        stmt = stmt.where(Session.subject_id == subject_id)
    if asset_id:
        stmt = stmt.where(Session.asset_id == asset_id)
    if q:
        stmt = stmt.where(
            or_(
                *(
                    col.icontains(q, autoescape=True)
                    for col in (
                        Session.id,
                        Session.account_id,
                        Session.asset_id,
                        User.username,
                        Asset.name,
                        Asset.address,
                    )
                )
            )
        )
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    result = await db.execute(
        stmt.order_by(Session.created_at.desc(), Session.id.desc()).limit(limit).offset(offset)
    )
    rows = result.all()
    items = [summary(*row) for row in rows]
    expiry = await expiries(db, str(user["tenant_id"]), {row[0].jit_grant_id for row in rows})
    idle = await idle_seconds(db, str(user["tenant_id"]))
    for item, row in zip(items, rows, strict=True):
        item.grant_expires_at = expiry.get(row[0].jit_grant_id)
        item.idle_timeout_seconds = idle
    await recordings(db, str(user["tenant_id"]), items)
    return Page(items=items, total=total or 0, limit=limit, offset=offset)


@router.post("/sessions/{session_id}/terminate")
async def terminate_session(
    session_id: str,
    data: Terminate,
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
    service: SessionGatewayService = Depends(app_service),
) -> Summary:
    require_any_permission_or_403(user, *TERMINATE)
    return summary(await _terminate(db, service, user, session_id, data.reason), None, None, None)


@router.post("/admin/sessions/batch-close", dependencies=[Depends(audit_body_reason, scope="function")])
async def batch_close_sessions(
    data: BatchClose,
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
    service: SessionGatewayService = Depends(app_service),
) -> BatchResult[str]:
    require_any_permission_or_403(user, *TERMINATE)

    async def close(session_id: str) -> str:
        return (await _terminate(db, service, user, session_id, data.reason)).status

    return await run_batch(
        db, user, data.ids, close,
        action="session.batch_close", resource_type="session", reason=data.reason,
    )


async def _terminate(
    db: AsyncSession, service: SessionGatewayService, user: dict[str, Any], session_id: str, reason: str
) -> Session:
    """单条与批量终止共用：同一可见范围、状态校验、级联关闭与审计。"""

    s = await load_session(db, user, session_id, lock=True)
    if s.status not in OPEN or s.closed_at:
        raise HTTPException(409, "SESSION_ALREADY_CLOSED")
    now = datetime.now(UTC)
    s.status = "closed"
    s.close_reason = s.failure_reason = "ADMIN_TERMINATED"
    s.closed_at = s.updated_at = now
    await db.execute(
        update(Lease)
        .where(Lease.session_id == s.id, Lease.tenant_id == s.tenant_id, Lease.closed_at.is_(None))
        .values(status="closed", closed_at=now)
    )
    await db.execute(
        update(SessionRecording)
        .where(
            SessionRecording.session_id == s.id,
            SessionRecording.tenant_id == s.tenant_id,
            SessionRecording.protocol.in_(["ssh", "k8s", "kubernetes"]),
            SessionRecording.status == "recording",
        )
        .values(status="closed", ended_at=now)
    )
    event = await audit_service.stage_event(
        db,
        AuditEventCreate(
            event_type="session.terminated",
            category=AuditCategory.session,
            action="terminate",
            resource_type="session",
            resource_id=s.id,
            session_id=s.id,
            severity=AuditSeverity.high,
            metadata={"reason": reason, "subject_id": s.subject_id, "asset_id": s.asset_id},
        ),
        user,
    )
    s.audit_event_ids = [*s.audit_event_ids, event.id]
    await db.commit()
    await notify_session_changed(s.id)
    await service._release_connector(_session_to_record(s))
    return s
