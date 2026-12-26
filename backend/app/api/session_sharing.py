"""#t78 会话共享与监控联机控制面 API。

本模块只管理同租户、指定用户、短期分享邀请和 join/leave 账本；它不发放原会话
connection token，也不把 connector URL 或目标凭据暴露给观察者。实时观察流由后续
gateway adapter 复用 join 记录接入。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any, cast
from uuid import uuid4

from anyio import CancelScope
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.api.session_sharing_schemas import (
    SessionJoinIssued,
    SessionJoinListResponse,
    SessionJoinResponse,
    SessionShareCapability,
    SessionShareCreate,
    SessionShareJoinRequest,
    SessionShareListResponse,
    SessionShareResponse,
    SharePermission,
)
from app.api.sessions.access import visible
from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, current_user, require_ws_origin, websocket_ticket
from app.models.session import SessionModel
from app.models.session_sharing import SessionJoinRecord, SessionShare
from app.models.user import User
from app.rbac.permissions import has_permission
from app.services.pty_fanout import (
    SLOW_OBSERVER_CLOSE_CODE,
    SlowObserverError,
    announce,
    close_bounded,
    control_channel,
    encode,
    forward,
    output_channel,
    send_bounded,
)
from app.services.session_events import notify_session_changed, session_signal
from app.services.session_observation import SubscriptionOverflowError, session_observation_broker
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
    if session.protocol in ("rdp", "vnc"):
        raise HTTPException(status_code=409, detail="GRAPHICAL_OBSERVATION_UNAVAILABLE")
    if data.permission == "interactive":
        # 协同控制等于借出发起人的凭据会话，只允许发起人本人授予。
        if session.subject_id != _actor_id(user):
            raise HTTPException(status_code=403, detail="SESSION_SHARE_INTERACTIVE_OWNER_ONLY")
        if session.terminal_mode != "raw_pty":
            raise HTTPException(status_code=409, detail="SESSION_SHARE_INTERACTIVE_UNAVAILABLE")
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
        permission=data.permission,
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
        metadata={
            "participant_user_id": share.participant_subject_id,
            "permission": share.permission,
        },
    )
    return _share_response(share, share_token=raw_token, username=participant.username)


@router.get("/sessions/{session_id}/capability", response_model=SessionShareCapability)
async def session_share_capability(
    session_id: str,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> SessionShareCapability:
    session = await _load_session(db, session_id=session_id, tenant_id=_tenant_id(user), user=user)
    if not _can_manage_session(user, session):
        raise HTTPException(status_code=403, detail="SESSION_SHARE_FORBIDDEN")
    graphical = session.protocol in ("rdp", "vnc")
    return SessionShareCapability(
        protocol=session.protocol,
        live_observation=not graphical,
        interactive=not graphical
        and session.terminal_mode == "raw_pty"
        and session.subject_id == _actor_id(user),
        fallback="GRAPHICAL_OBSERVATION_UNAVAILABLE" if graphical else None,
    )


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
    shares = list(result.scalars().all())
    names = await _usernames(db, [share.participant_subject_id for share in shares])
    items = [
        _share_response(share, username=names.get(share.participant_subject_id, ""))
        for share in shares
    ]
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
    await notify_session_changed(share.session_id)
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
    names = await _usernames(db, [share.owner_subject_id])
    return SessionJoinIssued(
        **_join_response(join).model_dump(),
        ws_ticket=ticket,
        permission=cast(SharePermission, share.permission),
        owner_username=names.get(share.owner_subject_id, ""),
        protocol=session.protocol,
    )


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
        await notify_session_changed(join.session_id)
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
    """单次观察票据接入：实时 PTY 输出、在线名单、脱敏命令事件；按分享权限接收输入。"""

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
    identity = {
        "pid": join.id,
        "user_id": join.participant_subject_id,
        "username": (await _usernames(db, [join.participant_subject_id])).get(
            join.participant_subject_id, join.participant_subject_id
        ),
        "role": share.permission,
        "share_id": share.id,
    }
    actor = {"id": join.participant_subject_id, "tenant_id": join.tenant_id}
    bind = db.bind
    await db.close()

    async def state() -> Any:
        async with AsyncSession(bind=bind) as monitor:
            return (await monitor.execute(check)).one_or_none()

    async def denial() -> int | None:
        # 这些任务随连接关闭被 task.cancel()；asyncio.shield 让在途查询自行收尾，
        # 否则未归还的事务会持续持锁。
        row = await asyncio.shield(state())
        if (
            not row
            or row.status != "active"
            or row.closed_at
            or _utc(row.expires_at) <= datetime.now(UTC)
        ):
            return 4410 if row and row.failure_reason == "ADMIN_TERMINATED" else 4409
        return None

    broker = getattr(websocket.app.state, "observation_broker", session_observation_broker)
    events = await broker.subscribe(join.session_id)
    output = await broker.subscribe(output_channel(join.session_id))
    tasks: set[asyncio.Task[int | None]] = set()
    close_code: int | None = None

    async def watchdog() -> int:
        # 独立于任何发送：卡死的观察者也按时执行撤销/到期与积压断开。
        overflows = {
            asyncio.create_task(events.wait_overflow()),
            asyncio.create_task(output.wait_overflow()),
        }
        changed: asyncio.Task[bool] | None = None
        try:
            async with session_signal(join.session_id, broker) as signal:
                while True:
                    if code := await denial():
                        return code
                    until_expiry = (_utc(share.expires_at) - datetime.now(UTC)).total_seconds()
                    changed = asyncio.create_task(signal.wait(until_expiry))
                    done, _ = await asyncio.wait(
                        {*overflows, changed}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if done & overflows:
                        return SLOW_OBSERVER_CLOSE_CODE
        finally:
            for waiter in (*overflows, changed):
                if waiter:
                    waiter.cancel()

    async def relay_events() -> int:
        heartbeat = monotonic() + 30
        while True:
            try:
                event = await events.receive(timeout=1.0)
            except TimeoutError:
                event = None
            if event is None and monotonic() < heartbeat:
                continue
            if code := await denial():
                return code
            await send_bounded(websocket.send_json(event or {"type": "session.observation.keepalive"}))
            heartbeat = monotonic() + 30

    async def relay_input() -> int | None:
        audited: set[str] = set()
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return None
            data = message.get("bytes")
            if data is None:
                frame = json.loads(message.get("text") or "{}")
                if not isinstance(frame, dict) or frame.get("type") != "input":
                    continue
                data = str(frame.get("data", "")).encode()
            if not data or len(data) > 65536:
                continue
            if code := await denial():
                return code
            allowed = identity["role"] == "interactive"
            event_type = "session.share.input" if allowed else "session.share.input_rejected"
            if event_type not in audited:
                audited.add(event_type)
                await asyncio.shield(_emit_audit(
                    user=actor,
                    event_type=event_type,
                    action="share_input" if allowed else "reject",
                    resource_id=join.id,
                    session_id=join.session_id,
                    metadata={"share_id": share.id},
                ))
            if allowed:
                await broker.publish(
                    control_channel(join.session_id),
                    {"type": "input", "pid": join.id, "data": encode(data)},
                )
            else:
                await send_bounded(websocket.send_json({"type": "input_rejected"}))

    async def relay_output() -> None:
        await forward(websocket, output, join.id)

    async def heartbeat_presence() -> None:
        await announce(broker, join.session_id, identity)

    try:
        await send_bounded(websocket.send_json(
            {"type": "session.observation.ready", "session_id": join.session_id, "join_id": join.id}
        ))
        tasks = {
            asyncio.create_task(watchdog()),
            asyncio.create_task(relay_events()),
            asyncio.create_task(relay_input()),
            asyncio.create_task(relay_output()),
            asyncio.create_task(heartbeat_presence()),
        }
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            close_code = task.result() or close_code
    except (SlowObserverError, SubscriptionOverflowError):
        close_code = SLOW_OBSERVER_CLOSE_CODE
    except (WebSocketDisconnect, ValueError):
        return
    finally:
        with CancelScope(shield=True):
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            with suppress(RedisError):
                await broker.publish(
                    control_channel(join.session_id), {"type": "bye", "pid": join.id}
                )
            await events.aclose()
            await output.aclose()
            # 发送任务已全部结束，此时关闭不会与卡住的发送并发。
            if close_code:
                await close_bounded(websocket, close_code)


async def _usernames(db: AsyncSession, subject_ids: list[str]) -> dict[str, str]:
    ids = [int(item) for item in subject_ids if item.isdigit()]
    if not ids:
        return {}
    rows = await db.execute(select(User.id, User.username).where(User.id.in_(ids)))
    return {str(row.id): row.username for row in rows}


def _share_response(
    share: SessionShare, *, share_token: str | None = None, username: str = ""
) -> SessionShareResponse:
    return SessionShareResponse(
        permission=cast(SharePermission, share.permission),
        participant_username=username,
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
