"""#t78 会话共享与监控联机控制面 API。

本模块只管理同租户、指定用户、短期分享邀请和 join/leave 账本；它不发放原会话
connection token，也不把 connector URL 或目标凭据暴露给观察者。实时观察流由后续
gateway adapter 复用 join 记录接入。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.api.session_sharing_schemas import (
    SessionJoinIssued,
    SessionJoinListResponse,
    SessionJoinResponse,
    SessionShareCreate,
    SessionShareJoinRequest,
    SessionShareListResponse,
    SessionShareResponse,
)
from app.api.sessions.access import visible
from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, current_user, require_ws_origin, websocket_ticket
from app.models.session import SessionModel
from app.models.session_sharing import SessionJoinRecord, SessionShare
from app.models.user import User
from app.rbac.permissions import has_permission
from app.services.session_observation import session_observation_broker
from app.tenancy.scope import actor_scope_from_user, scoped_select

router = APIRouter(prefix="/session-sharing", tags=["会话共享"])


def _actor_id(user: dict[str, Any]) -> str:
    return str(user.get("id") or "")


def _tenant_id(user: dict[str, Any]) -> str:
    return str(user.get("tenant_id") or "default")


def _can_manage_any_session(user: dict[str, Any]) -> bool:
    return has_permission(user.get("permissions", []), "sessions:manage")


def _can_manage_session(user: dict[str, Any], session: SessionModel) -> bool:
    permissions = {str(item) for item in user.get("permissions", [])}
    return (
        _can_manage_any_session(user)
        or "sessions:share" in permissions
        or session.subject_id == _actor_id(user)
    )


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def _load_session(
    db: AsyncSession, *, session_id: str, tenant_id: str, user:dict[str,Any]|None=None
) -> SessionModel:
    result = await db.execute(
        select(SessionModel)
        .where(SessionModel.id == session_id)
        .where(SessionModel.tenant_id == tenant_id,*(visible(user) if user else []))
    )
    session = result.scalar_one_or_none()
    if session is None:
        raise HTTPException(status_code=404, detail="SESSION_NOT_FOUND")
    return session


async def _load_share(
    db: AsyncSession, *, share_id: str, tenant_id: str
) -> SessionShare:
    result = await db.execute(
        select(SessionShare)
        .where(SessionShare.id == share_id)
        .where(SessionShare.tenant_id == tenant_id)
    )
    share = result.scalar_one_or_none()
    if share is None:
        raise HTTPException(status_code=404, detail="SESSION_SHARE_NOT_FOUND")
    return share


async def _emit_audit(
    *,
    user: dict[str, Any],
    event_type: str,
    action: str,
    resource_id: str,
    session_id: str,
    metadata: dict[str, Any],
) -> None:
    await audit_service.create_event(
        AuditEventCreate(
            event_type=event_type,
            category=AuditCategory.session,
            action=action,
            resource_type="session",
            resource_id=session_id,
            session_id=session_id,
            severity=AuditSeverity.medium,
            metadata={"share_or_join_id": resource_id, **metadata},
        ),
        user,
    )


@router.post(
    "/sessions/{session_id}/shares",
    response_model=SessionShareResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_session_share(
    session_id: str,
    data: SessionShareCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> SessionShareResponse:
    """为当前租户内一个 active 会话签发指定观察者的短期分享 token。"""

    session = await _load_session(db, session_id=session_id, tenant_id=_tenant_id(user),user=user)
    if not _can_manage_session(user, session):
        raise HTTPException(status_code=403, detail="SESSION_SHARE_FORBIDDEN")
    if session.status != "active":
        raise HTTPException(status_code=409, detail="SESSION_NOT_ACTIVE")
    if str(data.participant_user_id) == session.subject_id:
        raise HTTPException(status_code=400, detail="SESSION_SHARE_PARTICIPANT_INVALID")

    participant_result = await db.execute(
        scoped_select(User,actor_scope_from_user(user))
        .where(User.id == data.participant_user_id)
        .where(User.tenant_id == _tenant_id(user))
        .where(User.is_active.is_(True))
    )
    participant = participant_result.scalar_one_or_none()
    if participant is None:
        raise HTTPException(status_code=404, detail="SESSION_SHARE_PARTICIPANT_NOT_FOUND")

    now = datetime.now(UTC)
    raw_token = secrets.token_urlsafe(32)
    share = SessionShare(
        id=uuid4().hex,
        tenant_id=_tenant_id(user),
        session_id=session.id,
        owner_subject_id=session.subject_id,
        participant_subject_id=str(participant.id),
        token_digest=hashlib.sha256(raw_token.encode("utf-8")).hexdigest(),
        status="active",
        expires_at=now + timedelta(seconds=data.expires_in_seconds),
    )
    db.add(share)
    await db.commit()
    await db.refresh(share)
    await _emit_audit(
        user=user,
        event_type="session.share.created",
        action="share",
        resource_id=share.id,
        session_id=session.id,
        metadata={"participant_user_id": share.participant_subject_id},
    )
    return _share_response(share, share_token=raw_token)


@router.get(
    "/sessions/{session_id}/shares",
    response_model=SessionShareListResponse,
)
async def list_session_shares(
    session_id: str,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> SessionShareListResponse:
    """列出会话分享元数据；永不返回原始 token。"""

    session = await _load_session(db, session_id=session_id, tenant_id=_tenant_id(user),user=user)
    if not _can_manage_session(user, session):
        raise HTTPException(status_code=403, detail="SESSION_SHARE_FORBIDDEN")
    result = await db.execute(
        select(SessionShare)
        .where(SessionShare.tenant_id == _tenant_id(user))
        .where(SessionShare.session_id == session_id)
        .order_by(SessionShare.created_at.desc())
    )
    items = [_share_response(share) for share in result.scalars().all()]
    return SessionShareListResponse(items=items, total=len(items))


@router.post("/shares/{share_id}/revoke", response_model=SessionShareResponse, dependencies=[Depends(audit_reason, scope="function")])
async def revoke_session_share(
    share_id: str,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> SessionShareResponse:
    """撤销尚未失效的分享，并结束其仍 active 的观察记录。"""

    share = await _load_share(db, share_id=share_id, tenant_id=_tenant_id(user))
    session = await _load_session(db, session_id=share.session_id, tenant_id=share.tenant_id,user=user)
    if not _can_manage_session(user, session):
        raise HTTPException(status_code=403, detail="SESSION_SHARE_FORBIDDEN")
    now = datetime.now(UTC)
    share.status = "revoked"
    share.revoked_at = now
    joins_result = await db.execute(
        select(SessionJoinRecord)
        .where(SessionJoinRecord.share_id == share.id)
        .where(SessionJoinRecord.status == "active")
    )
    for join in joins_result.scalars().all():
        join.status = "revoked"
        join.left_at = now
    await db.commit()
    await _emit_audit(
        user=user,
        event_type="session.share.revoked",
        action="share_revoke",
        resource_id=share.id,
        session_id=share.session_id,
        metadata={},
    )
    return _share_response(share)


@router.post(
    "/shares/{share_id}/join",
    response_model=SessionJoinIssued,
    status_code=status.HTTP_201_CREATED,
)
async def join_shared_session(
    share_id: str,
    data: SessionShareJoinRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> SessionJoinIssued:
    """一次性兑换分享邀请，返回独立的单次观察票据。"""

    share = await _load_share(db, share_id=share_id, tenant_id=_tenant_id(user))
    if share.participant_subject_id != _actor_id(user):
        raise HTTPException(status_code=403, detail="SESSION_SHARE_PARTICIPANT_MISMATCH")
    now = datetime.now(UTC)
    if _utc(share.expires_at) <= now:
        share.status = "expired"
        await db.commit()
        raise HTTPException(status_code=410, detail="SESSION_SHARE_EXPIRED")
    if share.status != "active":
        raise HTTPException(status_code=409, detail="SESSION_SHARE_NOT_ACTIVE")

    session = await _load_session(db, session_id=share.session_id, tenant_id=share.tenant_id,user=user)
    if session.status != "active" or session.closed_at:
        raise HTTPException(status_code=410, detail="SESSION_NOT_ACTIVE")
    existing_result = await db.execute(
        select(SessionJoinRecord)
        .where(SessionJoinRecord.share_id == share.id)
        .where(SessionJoinRecord.participant_subject_id == _actor_id(user))
        .limit(1)
    )
    if existing_result.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="SESSION_SHARE_ALREADY_JOINED")

    join = SessionJoinRecord(
        id=uuid4().hex,
        tenant_id=share.tenant_id,
        share_id=share.id,
        session_id=share.session_id,
        participant_subject_id=_actor_id(user),
        status="active",
        client_ip=request.client.host if request.client else "",
        joined_at=now,
    )
    digest = hashlib.sha256(data.share_token.encode()).hexdigest()
    if not hmac.compare_digest(share.token_digest, digest):
        raise HTTPException(status_code=403, detail="SESSION_SHARE_TOKEN_INVALID")
    ticket = secrets.token_urlsafe(32)
    if not await _rotate_digest(db, share.id, digest, _observation_digest(join.id, ticket)):
        raise HTTPException(status_code=409, detail="SESSION_SHARE_ALREADY_JOINED")
    db.add(join)
    await db.commit()
    await db.refresh(join)
    await _emit_audit(
        user=user,
        event_type="session.join.created",
        action="session_join",
        resource_id=join.id,
        session_id=join.session_id,
        metadata={"share_id": join.share_id},
    )
    return SessionJoinIssued(**_join_response(join).model_dump(), ws_ticket=ticket)


def _observation_digest(join_id: str, ticket: str) -> str:
    return hashlib.sha256(f"observe:{join_id}:{ticket}".encode()).hexdigest()


async def _rotate_digest(db: AsyncSession, share_id: str, old: str, new: str) -> bool:
    # Both exchanges use the same row as the atomic single-use boundary.
    return bool(await db.scalar(
        update(SessionShare)
        .where(SessionShare.id == share_id, SessionShare.token_digest == old,
               SessionShare.status == "active", SessionShare.expires_at > datetime.now(UTC))
        .values(token_digest=new)
        .execution_options(synchronize_session=False)
        .returning(SessionShare.id)
    ))


@router.get(
    "/sessions/{session_id}/joins",
    response_model=SessionJoinListResponse,
)
async def list_session_joins(
    session_id: str,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> SessionJoinListResponse:
    """列出当前会话的观察 join 记录，不返回连接信息。"""

    session = await _load_session(db, session_id=session_id, tenant_id=_tenant_id(user),user=user)
    if not _can_manage_session(user, session):
        raise HTTPException(status_code=403, detail="SESSION_SHARE_FORBIDDEN")
    result = await db.execute(
        select(SessionJoinRecord)
        .where(SessionJoinRecord.tenant_id == _tenant_id(user))
        .where(SessionJoinRecord.session_id == session_id)
        .order_by(SessionJoinRecord.joined_at.desc())
    )
    items = [_join_response(join) for join in result.scalars().all()]
    return SessionJoinListResponse(items=items, total=len(items))


@router.post("/joins/{join_id}/leave", response_model=SessionJoinResponse)
async def leave_shared_session(
    join_id: str,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> SessionJoinResponse:
    """结束观察 join；重复 leave 保持幂等返回。"""

    result = await db.execute(
        select(SessionJoinRecord)
        .where(SessionJoinRecord.id == join_id)
        .where(SessionJoinRecord.tenant_id == _tenant_id(user))
    )
    join = result.scalar_one_or_none()
    if join is None:
        raise HTTPException(status_code=404, detail="SESSION_JOIN_NOT_FOUND")
    share = await _load_share(db, share_id=join.share_id, tenant_id=join.tenant_id)
    session = await _load_session(db, session_id=join.session_id, tenant_id=join.tenant_id,user=user)
    if join.participant_subject_id != _actor_id(user) and not _can_manage_session(user, session):
        raise HTTPException(status_code=403, detail="SESSION_JOIN_FORBIDDEN")
    if join.status == "active":
        join.status = "left"
        join.left_at = datetime.now(UTC)
        await db.commit()
        await _emit_audit(
            user=user,
            event_type="session.join.left",
            action="session_leave",
            resource_id=join.id,
            session_id=join.session_id,
            metadata={"share_id": share.id},
        )
    return _join_response(join)


ws_router = APIRouter(prefix="/session-sharing")


@ws_router.websocket("/joins/{join_id}/ws", dependencies=[Depends(require_ws_origin)])
async def observe_shared_session(
    websocket: WebSocket,
    join_id: str,
    ticket: str = Depends(websocket_ticket),
    db: AsyncSession = Depends(get_db),
) -> None:
    """通过单次观察票据 订阅已授权 join 的脱敏命令事件。"""

    result = await db.execute(
        select(SessionJoinRecord)
        .where(SessionJoinRecord.id == join_id)
        .where(SessionJoinRecord.status == "active")
    )
    join = result.scalar_one_or_none()
    if join is None:
        await websocket.close(code=4404)
        return
    share = await _load_share(db, share_id=join.share_id, tenant_id=join.tenant_id)
    if share.status != "active" or _utc(share.expires_at) <= datetime.now(UTC):
        await websocket.close(code=4409)
        return
    session = await _load_session(db, session_id=join.session_id, tenant_id=join.tenant_id)
    if session.status != "active" or session.closed_at:
        await websocket.close(code=4409)
        return

    if not await _rotate_digest(
        db, share.id, _observation_digest(join.id, ticket), secrets.token_hex(32)
    ):
        await websocket.close(code=4401)
        return
    await db.commit()
    # Release the handshake transaction. Read the primary to avoid replica lag on revocation.
    check = (
        select(
            SessionModel.status,
            SessionModel.closed_at,
            SessionModel.failure_reason,
            SessionShare.expires_at,
        )
        .join(SessionShare, SessionShare.session_id == SessionModel.id)
        .join(SessionJoinRecord, SessionJoinRecord.share_id == SessionShare.id)
        .where(
            SessionModel.id == join.session_id,
            SessionModel.tenant_id == join.tenant_id,
            SessionShare.tenant_id == join.tenant_id,
            SessionShare.id == share.id,
            SessionShare.status == "active",
            SessionJoinRecord.id == join_id,
            SessionJoinRecord.tenant_id == join.tenant_id,
            SessionJoinRecord.session_id == join.session_id,
            SessionJoinRecord.status == "active",
        )
    )
    await db.close()
    broker = getattr(websocket.app.state, "observation_broker", session_observation_broker)
    subscription = await broker.subscribe(join.session_id)
    try:
        await websocket.send_json(
            {"type": "session.observation.ready", "session_id": join.session_id, "join_id": join.id}
        )
        heartbeat = monotonic() + 30
        while True:
            try:
                event = await subscription.receive(timeout=1.0)
            except TimeoutError:
                event = None
            async with AsyncSession(bind=db.bind) as monitor:
                row = (await monitor.execute(check)).one_or_none()
            if (
                not row
                or row.status != "active"
                or row.closed_at
                or _utc(row.expires_at) <= datetime.now(UTC)
            ):
                forced = row and row.failure_reason == "ADMIN_TERMINATED"
                await websocket.close(code=4410 if forced else 4409)
                return
            if event is None and monotonic() < heartbeat:
                continue
            await websocket.send_json(event or {"type": "session.observation.keepalive"})
            heartbeat = monotonic() + 30
    except WebSocketDisconnect:
        return
    finally:
        await subscription.aclose()


def _share_response(share: SessionShare, *, share_token: str | None = None) -> SessionShareResponse:
    return SessionShareResponse(
        share_id=share.id,
        session_id=share.session_id,
        participant_user_id=share.participant_subject_id,
        status=share.status,
        expires_at=_utc(share.expires_at),
        created_at=_utc(share.created_at),
        share_token=share_token,
    )


def _join_response(join: SessionJoinRecord) -> SessionJoinResponse:
    return SessionJoinResponse(
        join_id=join.id,
        share_id=join.share_id,
        session_id=join.session_id,
        participant_user_id=join.participant_subject_id,
        status=join.status,
        joined_at=_utc(join.joined_at),
        left_at=_utc(join.left_at) if join.left_at else None,
    )
