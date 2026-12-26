"""Browser PTY stream, controlled line submission and read-only observation."""

import asyncio
import codecs
import json
import logging
import secrets
from contextlib import AsyncExitStack, suppress
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from anyio import CancelScope
from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from redis.exceptions import RedisError
from sqlalchemy import String, select, update
from sqlalchemy import cast as sql_cast
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import HTTPConnection

from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.api.session_recordings import _publish_observation_event, _redact_command_excerpt
from app.api.sessions.access import load_session, organization, visible
from app.api.sessions.routes import (
    app_service,
    build_connection_token_store,
    recording_store,
)
from app.api.sessions.service import (
    ConnectionToken,
    ConnectionTokenStore,
    SessionGatewayService,
    _session_utc,
)
from app.api.sessions.service_models import EMPTY_ID
from app.api.sessions.timing import SessionClock, session_clock
from app.connectors.k8s_exec import K8sChannelError
from app.connectors.k8s_interactive import K8sStreamingSession
from app.connectors.session_runtime import ConnectorRuntimeScheduler
from app.connectors.ssh_channel import SshChannelError
from app.connectors.ssh_interactive import InteractiveCommandParser, SshInteractiveSession
from app.core.config import settings
from app.core.database import get_db
from app.core.deps import current_login_user, require_ws_origin, websocket_ticket
from app.graphical.lease import GraphicalSessionLeaseService
from app.models.graphical import GraphicalSessionLease as Lease
from app.models.session import SessionModel as Session
from app.models.session_recording import SessionCommandEvent, SessionRecording
from app.models.user import User
from app.models.workflow import JitGrantModel
from app.policy.schemas import TerminalMode
from app.rbac.permissions import require_permission_or_403
from app.services.gateway_coordination import AttachmentConflictError
from app.services.gateway_terminal import close_owned_terminal, open_terminal
from app.services.pty_fanout import (
    SLOW_OBSERVER_CLOSE_CODE,
    PtyFanout,
    SlowObserverError,
    announce,
    close_bounded,
    control_channel,
    forward,
    output_channel,
)
from app.services.session_events import SessionSignal, notify_session_changed, session_signal
from app.services.session_lease import LeaseToken
from app.services.session_observation import (
    SessionObservationBroker,
    SubscriptionOverflowError,
    session_observation_broker,
)
from app.services.terminal_recording import TerminalRecording, command_bytes

logger = logging.getLogger(__name__)
router = APIRouter(tags=["sessions"])
tickets = build_connection_token_store(
    redis_key_prefix=settings.SESSION_CONNECTION_TOKEN_REDIS_KEY_PREFIX + "ws:"
)
ws_router = APIRouter()


def ticket_store(connection: HTTPConnection) -> ConnectionTokenStore:
    return getattr(connection.app.state, "ws_tickets", tickets)


class Ticket(BaseModel):
    terminal_mode: TerminalMode = "raw_pty"
    session_id: str
    ws_ticket: str
    expires_at: datetime
    lease_id: str | None = None
    mode: str = "terminal"
    simulation: bool = False


async def issue(
    db: AsyncSession, user: dict[str, Any], s: Session, store: ConnectionTokenStore, observe: bool = False
) -> Ticket:
    now = datetime.now(UTC)
    expiry = now + timedelta(seconds=30)
    mode = "observe" if observe else "terminal"
    if s.closed_at or s.status not in ("active", "issued"):
        raise HTTPException(409, "SESSION_ALREADY_CLOSED")
    if s.jit_grant_id:
        grant = await db.scalar(
            select(JitGrantModel).where(
                JitGrantModel.id == s.jit_grant_id,
                JitGrantModel.tenant_id == s.tenant_id,
                JitGrantModel.subject_id == s.subject_id,
            )
        )
        if (
            not grant
            or grant.status not in ("active", "used")
            or (s.status == "issued" and grant.status != "active")
            or _session_utc(grant.expires_at) <= now
        ):
            raise HTTPException(403, "SESSION_AUTHORIZATION_EXPIRED")
        expiry = min(expiry, _session_utc(grant.expires_at))
    if s.protocol in ("rdp", "vnc"):
        if observe:
            raise HTTPException(409, "GRAPHICAL_OBSERVATION_UNAVAILABLE")
        lease = await db.scalar(
            select(Lease)
            .where(
                Lease.session_id == s.id,
                Lease.subject_id == s.subject_id,
                Lease.tenant_id == s.tenant_id,
                Lease.asset_id == s.asset_id,
                Lease.account_id == s.account_id,
                Lease.protocol == s.protocol,
            )
            .with_for_update()
        )
        if (
            not lease
            or lease.status != "issued"
            or s.closed_at
            or _session_utc(lease.expires_at) <= now
        ):
            raise HTTPException(409, "GRAPHICAL_LEASE_UNAVAILABLE")
        expiry = min(expiry, _session_utc(lease.expires_at))
        raw = secrets.token_urlsafe(32)
        lease.ticket_digest = GraphicalSessionLeaseService._digest(raw)
        lease.expires_at = expiry
        mode = "graphical"
    else:
        pending = s.status == "issued" and s.gateway_context is not None and not observe
        if s.protocol not in ("ssh", "k8s", "kubernetes") or (s.status != "active" and not pending):
            raise HTTPException(409, "TERMINAL_UNAVAILABLE")
        lease = None
        token = await store.issue(
            ConnectionToken(
                token_id=EMPTY_ID,
                subject_id=str(user["id"]),
                tenant_id=s.tenant_id,
                organization_id=organization(user),
                session_id=s.id,
                asset_id=s.asset_id,
                account_id=s.account_id,
                protocol=s.protocol,
                connector_id=s.connector_session_id,
                action=mode,
                expires_at=expiry,
            )
        )
        raw = token.connection_token
    await audit_service.stage_event(
        db,
        AuditEventCreate(
            event_type="session.observe" if observe else "session.ws.issued",
            category=AuditCategory.session,
            action=mode,
            resource_type="session",
            resource_id=s.id,
            session_id=s.id,
            severity=AuditSeverity.high if observe else AuditSeverity.low,
            metadata={"asset_id": s.asset_id, "organization_id": organization(user)},
        ),
        user,
    )
    await db.commit()
    return Ticket(
        session_id=s.id,
        ws_ticket=raw,
        expires_at=expiry,
        lease_id=lease.id if lease else None,
        mode=mode,
        terminal_mode=s.terminal_mode,
        simulation=mode == "terminal" and simulated(s),
    )


def simulated(s: Session) -> bool:
    return not s.connector_session_id and settings.APP_ENV == "development"


@router.post("/sessions/{session_id}/ws-ticket")
async def session_ticket(
    session_id: str,
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
    store: ConnectionTokenStore = Depends(ticket_store),
) -> Ticket:
    require_permission_or_403(user, "sessions:connect")
    return await issue(db, user, await load_session(db, user, session_id, owner=True, lock=True), store)


@router.post("/sessions/graphical/{lease_id}/ws-ticket")
async def graphical_ticket(
    lease_id: str,
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
    store: ConnectionTokenStore = Depends(ticket_store),
) -> Ticket:
    require_permission_or_403(user, "sessions:connect")
    sid = await db.scalar(
        select(Lease.session_id).where(
            Lease.id == lease_id,
            Lease.tenant_id == user["tenant_id"],
            Lease.subject_id == str(user["id"]),
        )
    )
    if not sid:
        raise HTTPException(404, "GRAPHICAL_LEASE_NOT_FOUND")
    return await session_ticket(sid, user, db, store)


@router.post("/session-sharing/sessions/{session_id}/admin-observe")
async def observe_ticket(
    session_id: str,
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
    store: ConnectionTokenStore = Depends(ticket_store),
) -> Ticket:
    require_permission_or_403(user, "sessions:manage")
    return await issue(db, user, await load_session(db, user, session_id), store, True)


async def valid(db: AsyncSession, token: ConnectionToken, clock: SessionClock | None = None) -> Session | None:
    user = {
        "id": token.subject_id,
        "tenant_id": token.tenant_id,
        "organization_id": token.organization_id,
    }
    s = await db.scalar(
        select(Session)
        .where(
            Session.id == token.session_id,
            *visible(user),
            Session.protocol == token.protocol,
            Session.connector_session_id == token.connector_id,
            Session.asset_id == token.asset_id,
            Session.account_id == token.account_id,
        )
        .execution_options(populate_existing=True)
    )
    if not s or (token.action != "observe" and s.subject_id != token.subject_id):
        return None
    if s.jit_grant_id:
        grant = await db.scalar(
            select(JitGrantModel)
            .where(
                JitGrantModel.id == s.jit_grant_id,
                JitGrantModel.tenant_id == s.tenant_id,
                JitGrantModel.subject_id == s.subject_id,
            )
            .execution_options(populate_existing=True)
        )
        if clock and grant:
            clock.grant_expires_at = _session_utc(grant.expires_at).isoformat()
        if (
            not grant
            or grant.status not in ("active", "used")
            or (s.status == "issued" and grant.status != "active")
            or _session_utc(grant.expires_at) <= datetime.now(UTC)
        ):
            return None
    return s


async def watch(ws: WebSocket, token: ConnectionToken, db: AsyncSession, clock: SessionClock,
                lease: LeaseToken | None, service: SessionGatewayService) -> None:
    async with session_signal(token.session_id, observation_broker(ws)) as signal:
        await _watch_until_closed(ws, token, db, clock, lease, service, signal)


async def _watch_until_closed(
    ws: WebSocket, token: ConnectionToken, db: AsyncSession, clock: SessionClock,
    lease: LeaseToken | None, service: SessionGatewayService, signal: SessionSignal,
) -> None:
    # 握手刚校验过。首轮稍候，避免与本连接的激活事务交错读到半新半旧的会话与授权。
    await signal.wait(1.0)
    while True:
        previous = clock.grant_expires_at
        row = await valid(db, token, clock)
        await db.commit()
        event = clock.tick() if lease else None
        if lease and getattr(ws.state, "closing", False):
            # 本连接的流处理正在自行收尾并会发送关闭码，监听不抢先关闭。
            await signal.wait()
            continue
        if row and not row.closed_at and row.status in ("issued", "active"):
            if previous != clock.grant_expires_at:
                await ws.send_json({"type":"grant_extended","grant_expires_at":clock.grant_expires_at})
            if event and event["type"] == "idle_warning":
                await ws.send_json(event)
            if not event or event["type"] == "idle_warning":
                await signal.wait(clock.seconds_until_event())
                continue
        reason = "ADMIN_TERMINATED" if row and row.failure_reason == "ADMIN_TERMINATED" else "SESSION_CLOSED"
        if lease and event and event["type"] == "terminated" and (not row or not row.closed_at):
            reason = str(event["reason"])
            await close_owned_terminal(db, token.session_id, lease, reason)
            if not token.connector_id.startswith("gateway-"):
                await service.connector_scheduler.release(token.connector_id)
        await ws.send_json({"type":"terminated", "reason":reason,"request_id":uuid4().hex})
        await ws.close(code=4410 if reason == "ADMIN_TERMINATED" else 4409)
        return


def observation_broker(ws: WebSocket) -> SessionObservationBroker:
    return getattr(ws.app.state, "observation_broker", session_observation_broker)


async def observe(ws: WebSocket, sid: str, subject_id: str, username: str) -> None:
    broker = observation_broker(ws)
    pid = "admin-" + uuid4().hex
    sub = await broker.subscribe(output_channel(sid))
    heartbeat = asyncio.create_task(announce(
        broker, sid, {"pid": pid, "user_id": subject_id, "username": username, "role": "supervisor"}
    ))
    try:
        await forward(ws, sub, pid)
    finally:
        heartbeat.cancel()
        with CancelScope(shield=True):
            await asyncio.gather(heartbeat, return_exceptions=True)
            with suppress(RedisError):
                await broker.publish(control_channel(sid), {"type": "bye", "pid": pid})
            await sub.aclose()


class EchoAudit:
    """Only index submitted text corroborated by PTY echo. Never index blind input."""

    def __init__(self, recording: TerminalRecording, broker: SessionObservationBroker):
        self.broker = broker
        self.cast = recording
        self.parser = InteractiveCommandParser()
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.tail = b""
        self.pending = ""
        self.excerpt = b""
        self.sequence = 0
        self.submitted = datetime.now(UTC)

    def output(self, data: bytes) -> None:
        self.tail = (self.tail + data)[-16384:]
        if self.pending:
            self.excerpt += data[:16384 - len(self.excerpt)]

    async def input(self, data: bytes) -> None:
        for line in self.parser.feed(self.decoder.decode(data)):
            await self.flush()
            self.pending = line
            self.submitted = datetime.now(UTC)
            self.excerpt = self.tail if line.encode() in self.tail else b""
            self.tail = b""

    async def flush(self) -> None:
        line, raw = self.pending, self.excerpt
        self.pending, self.excerpt = "", b""
        if not line or line.encode() not in raw:
            return
        rec = self.cast.row
        self.sequence += 1
        output = raw.split(line.encode(), 1)[1].decode(errors="replace").replace("\0", "")
        event = SessionCommandEvent(
            tenant_id=rec.tenant_id, session_id=rec.session_id, recording_id=rec.id,
            sequence=self.sequence, command=_redact_command_excerpt(line),
            output_excerpt=_redact_command_excerpt(output)[:4096], occurred_at=self.submitted,
        )
        self.cast.commands.update(command_bytes(event))
        self.cast.db.add(event)
        await self.cast.db.commit()
        await _publish_observation_event(event, self.broker)


def _size(frame: dict[str, Any]) -> tuple[int, int]:
    cols, rows = frame.get("cols"), frame.get("rows")
    if type(cols) is not int or type(rows) is not int or not (1 <= cols <= 1000 and 1 <= rows <= 500):
        raise ValueError
    return cols, rows


async def _stream(
    ws: WebSocket, channel: SshInteractiveSession | K8sStreamingSession,
    cast: TerminalRecording, audit: EchoAudit, clock: SessionClock,
) -> bool:
    await ws.send_json(clock.ready("raw_pty"))
    fanout: PtyFanout = ws.state.fanout
    read = asyncio.create_task(channel.read_output())
    receive = asyncio.create_task(ws.receive())
    remote = asyncio.create_task(fanout.inputs.get())
    try:
        while True:
            done, _ = await asyncio.wait({read, receive, remote}, return_when=asyncio.FIRST_COMPLETED)
            if remote in done:
                # 协同输入与发起人输入走同一串行路径，命令索引与录像保持一致。
                clock.touch()
                await channel.write_stdin(remote.result())
                await audit.input(remote.result())
                remote = asyncio.create_task(fanout.inputs.get())
            if read in done:
                chunk = read.result()
                if not chunk:
                    return True
                await cast.output(chunk)
                audit.output(chunk)
                await ws.send_bytes(chunk)
                await fanout.output(chunk)
                read = asyncio.create_task(channel.read_output())
            if receive not in done:
                continue
            message = receive.result()
            if message["type"] == "websocket.disconnect":
                return False
            data = message.get("bytes")
            if data is None:
                frame = json.loads(message["text"])
                if not isinstance(frame, dict):
                    raise ValueError
                kind = frame.get("type")
                if kind == "close":
                    return False
                if kind == "resize":
                    cols, rows = _size(frame)
                    await cast.frame("r", f"{cols}x{rows}")
                    fanout.resize(cols, rows)
                    await channel.resize(cols, rows)
                elif kind == "keepalive":
                    clock.touch()
                elif kind == "ping" and type(frame.get("ts")) is int:
                    await ws.send_json({"type": "pong", "ts": frame["ts"]})
                elif kind == "input" and isinstance(frame.get("data"), str):
                    data = frame["data"].encode()
                else:
                    raise ValueError
            if data is not None:
                if len(data) > 65536:
                    raise ValueError
                if data:
                    clock.touch()
                await channel.write_stdin(data)
                await audit.input(data)
            receive = asyncio.create_task(ws.receive())
    finally:
        read.cancel()
        receive.cancel()
        remote.cancel()
        await asyncio.gather(read, receive, remote, return_exceptions=True)


async def _raw(
    ws: WebSocket, s: Session, token: ConnectionToken, db: AsyncSession,
    service: SessionGatewayService, channel: SshInteractiveSession | K8sStreamingSession,
    rec: SessionRecording, lease: LeaseToken, clock: SessionClock,
) -> None:
    sid, connector = s.id, s.connector_session_id
    deferred = s.gateway_context is not None
    cast: TerminalRecording | None = None
    eof = False
    try:
        cast = TerminalRecording(db, rec, recording_store(terminal=True))
        await cast.begin()
        audit = EchoAudit(cast, observation_broker(ws))
        try:
            eof = await _stream(ws, channel, cast, audit, clock)
        except (WebSocketDisconnect, ValueError, asyncio.CancelledError, OSError, SshChannelError, K8sChannelError) as exc:
            # A normal client disconnect, invalid frame or policy revocation still
            # seals everything already delivered to the browser.
            interrupted: BaseException | None = exc
        else:
            interrupted = None
        await audit.flush()
        await cast.seal()
    except Exception as exc:
        ws.state.closing = True
        logger.error(
            "closing session after terminal stream or recording failure: %s",
            type(exc.__cause__ or exc).__name__,
        )
        try:
            if not deferred:
                await service.connector_scheduler.release(connector)
        finally:
            if cast:
                await cast.abort()
            recording_id = rec.id
            await db.rollback()
            now = datetime.now(UTC)
            await db.execute(update(Session).where(
                Session.id == sid, Session.tenant_id == token.tenant_id, Session.closed_at.is_(None),
                Session.attach_id == lease.attach_id,
            ).values(status="closed", closed_at=now, updated_at=now, failure_reason="RECORDING_WRITE_FAILED"))
            await db.execute(update(SessionRecording).where(
                SessionRecording.session_id == sid, SessionRecording.tenant_id == token.tenant_id,
                SessionRecording.id == recording_id, SessionRecording.status == "recording",
            ).values(status="failed", ended_at=now, failure_reason="RECORDING_WRITE_FAILED"))
            await db.commit()
            await notify_session_changed(sid)
            await audit_service.stage_event(db, AuditEventCreate(
                event_type="session.recording.failed", category=AuditCategory.session, action="terminate",
                resource_type="session", resource_id=sid, session_id=sid, severity=AuditSeverity.high,
            ), {"id": token.subject_id, "tenant_id": token.tenant_id})
            await db.commit()
        with suppress(RuntimeError, WebSocketDisconnect):
            await ws.close(1011)
        return
    if isinstance(interrupted, (OSError, SshChannelError, K8sChannelError)):
        eof = True
    elif interrupted is not None:
        raise interrupted
    if eof:
        ws.state.closing = True
        if deferred:
            await close_owned_terminal(db, sid, lease, "TERMINAL_EOF")
        else:
            await service.close_session(session_id=sid, subject_id=token.subject_id,
                                        tenant_id=token.tenant_id, reason="TERMINAL_EOF")
        await ws.close(4409)
    elif ws.client_state.name == "CONNECTED":
        await ws.close(1000)


async def interact(
    ws: WebSocket,
    s: Session,
    token: ConnectionToken,
    db: AsyncSession,
    service: SessionGatewayService,
    lease: LeaseToken | None, clock: SessionClock,
) -> None:
    scheduler = service.connector_scheduler
    if lease and s.gateway_context is not None:
        if not isinstance(scheduler, ConnectorRuntimeScheduler):
            await ws.close(1011)
            return
        async with open_terminal(db, s, lease, scheduler) as channel:
            await exchange(ws, s, token, db, service, channel, lease, clock)
        return
    if lease and ws.app.state.gateway.redis is not None:
        # A pre-upgrade in-process channel cannot be resumed by a standalone gateway.
        raise AttachmentConflictError
    local = (
        scheduler.terminal_channel(s.connector_session_id, s.id)
        if lease and isinstance(scheduler, ConnectorRuntimeScheduler)
        else None
    )
    await exchange(ws, s, token, db, service, local, lease, clock)


async def exchange(
    ws: WebSocket, s: Session, token: ConnectionToken, db: AsyncSession,
    service: SessionGatewayService, channel: SshInteractiveSession | K8sStreamingSession | None,
    lease: LeaseToken | None, clock: SessionClock,
) -> None:
    observer = token.action == "observe"
    if not channel and not simulated(s) and not observer:
        await ws.close(4501)
        return
    rec = SessionRecording(
        tenant_id=s.tenant_id,
        session_id=s.id,
        subject_id=s.subject_id,
        asset_id=s.asset_id,
        account_id=s.account_id,
        protocol=s.protocol,
        storage_uri="commands://" + uuid4().hex,
        started_at=datetime.now(UTC),
    )
    if channel and lease:
        if s.terminal_mode == "raw_pty":
            await _raw(ws, s, token, db, service, channel, rec, lease, clock)
            return
        await ws.send_json(clock.ready("line_buffered"))
    if not observer:
        db.add(rec)
        await db.commit()
    decoder = codecs.getincrementaldecoder("utf-8")()
    line = ""
    seq = 0
    try:
        while True:
            frame: dict[str, Any]
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                frame = {"type": "input", "data": decoder.decode(msg["bytes"])}
            else:
                frame = json.loads(msg["text"])
            if not isinstance(frame, dict):
                raise ValueError
            kind = frame.get("type")
            if kind == "ping" and type(frame.get("ts")) is int:
                await ws.send_json({"type": "pong", "ts": frame["ts"]})
            elif kind == "close":
                await ws.close(1000)
                break
            elif observer:
                if kind != "resize":
                    await ws.close(4403)
                    break
            elif kind == "keepalive":
                clock.touch()
            elif kind == "resize":
                cols, rows = _size(frame)
                if channel:
                    await channel.resize(cols, rows)
            elif (
                kind == "input"
                and isinstance(frame.get("data"), str)
                and len(frame["data"]) <= 65536
            ):
                data = frame["data"]
                if data:
                    clock.touch()
                output = ""
                for char in data.replace("\r\n", "\r"):
                    if char in "\b\x7f":
                        if line:
                            output += "\b \b"
                        line = line[:-1]
                    elif char == "\x03":
                        line = ""
                        output += "^C\r\n"
                    elif char in "\r\n":
                        output += "\r\n"
                        if not line.strip():
                            line = ""
                            continue
                        current = await valid(db, token)
                        await db.commit()
                        if not current or current.status != "active":
                            await ws.close(4409)
                            return
                        seq += 1
                        try:
                            event = await channel.run_command(line) if channel else None
                            result = _redact_command_excerpt(
                                event.output_excerpt if event else "[simulation] " + line
                            )
                        except (SshChannelError, K8sChannelError) as exc:
                            if exc.code not in ("SSH_COMMAND_DENIED", "K8S_COMMAND_DENIED"):
                                raise
                            result = "[denied]"
                            await audit_service.stage_event(
                                db,
                                AuditEventCreate(
                                    event_type="session.command.rejected",
                                    category=AuditCategory.policy,
                                    action="reject",
                                    resource_type="session",
                                    resource_id=s.id,
                                    session_id=s.id,
                                    severity=AuditSeverity.high,
                                ),
                                {"id": s.subject_id, "tenant_id": s.tenant_id},
                            )
                            line = "[denied]"
                        command = SessionCommandEvent(
                            tenant_id=s.tenant_id,
                            session_id=s.id,
                            recording_id=rec.id,
                            sequence=seq,
                            command=_redact_command_excerpt(line),
                            output_excerpt=result,
                            occurred_at=datetime.now(UTC),
                        )
                        db.add(command)
                        await db.commit()
                        await _publish_observation_event(command, observation_broker(ws))
                        output += result.replace("\r\n", "\n").replace("\n", "\r\n") + "\r\n"
                        line = ""
                    elif char.isprintable():
                        if len(line) >= 4096:
                            raise ValueError
                        line += char
                        output += char
                if not observer and output:
                    await ws.state.fanout.output(output.encode())
                if msg.get("bytes") is not None:
                    await ws.send_bytes(output.encode())
                else:
                    await ws.send_json({"type": "output", "data": output})
            else:
                raise ValueError
    finally:
        if not observer:
            rec.status = "closed"
            rec.ended_at = datetime.now(UTC)
            await db.commit()


@ws_router.websocket("/sessions/{session_id}/observe", dependencies=[Depends(require_ws_origin)])
@ws_router.websocket("/sessions/{session_id}/terminal", dependencies=[Depends(require_ws_origin)])
@ws_router.websocket("/sessions/{session_id}/terminal/ws", dependencies=[Depends(require_ws_origin)])
async def terminal(
    ws: WebSocket,
    session_id: str,
    ticket: str = Depends(websocket_ticket),
    db: AsyncSession = Depends(get_db),
    store: ConnectionTokenStore = Depends(ticket_store),
    service: SessionGatewayService = Depends(app_service),
) -> None:
    now = datetime.now(UTC)
    try:
        token = await store.consume(ticket, now)
    except RedisError:
        await ws.close(1013)
        return
    except ValueError:
        await ws.close(4401)
        return
    if (
        token.expires_at <= now
        or token.session_id != session_id
        or token.action not in {"observe", "terminal"}
        or (ws.url.path.endswith("/observe") and token.action != "observe")
    ):
        await ws.close(4401)
        return
    s = await valid(db, token)
    await db.commit()
    if not s:
        await ws.close(4403)
        return
    observer = token.action == "observe"
    pending = not observer and s.status == "issued" and s.gateway_context is not None
    if s.closed_at or (s.status != "active" and not pending):
        await ws.close(4409)
        return
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    try:
        async with AsyncExitStack() as stack, factory() as monitor:
            tasks: set[asyncio.Task[None]] = set()
            lease = None
            renewal = None
            if not observer:
                lease, renewal = await stack.enter_async_context(
                    ws.app.state.gateway.attach(session_id, factory)
                )
                tasks.add(renewal)
                ws.state.fanout = PtyFanout(observation_broker(ws), session_id)
                tasks.add(asyncio.create_task(ws.state.fanout.run(ws)))
            else:
                username = await monitor.scalar(
                    select(User.username).where(sql_cast(User.id, String) == token.subject_id)
                )
                tasks.add(asyncio.create_task(
                    observe(ws, session_id, token.subject_id, username or token.subject_id)
                ))
            clock = await session_clock(monitor, s.tenant_id, s.jit_grant_id)
            await monitor.commit()
            tasks.add(asyncio.create_task(interact(ws, s, token, db, service, lease, clock)))
            tasks.add(asyncio.create_task(watch(ws, token, monitor, clock, lease, service)))
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                if renewal in done:
                    raise AttachmentConflictError
            finally:
                with CancelScope(shield=True):
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    if db.in_transaction():
                        await db.rollback()
    except (RedisError, IntegrityError):
        await ws.close(1013)
    except (SlowObserverError, SubscriptionOverflowError):
        await close_bounded(ws, SLOW_OBSERVER_CLOSE_CODE)
    except AttachmentConflictError:
        await ws.close(4409)
    except PermissionError as exc:
        mismatch = str(exc) == "HOST_KEY_CHANGED"
        await ws.close(4403, reason="SSH_HOST_KEY_MISMATCH" if mismatch else None)
    except WebSocketDisconnect:
        return
    except ValueError:
        await ws.close(4400)
    except (SshChannelError, K8sChannelError, OSError):
        await ws.close(1011)
