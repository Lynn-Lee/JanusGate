"""Browser PTY stream, controlled line submission and read-only observation."""

import asyncio
import codecs
import json
import logging
import secrets
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.api.session_recordings import _publish_observation_event, _redact_command_excerpt
from app.api.sessions.access import load_session, organization, visible
from app.api.sessions.routes import (
    build_connection_token_store,
    get_session_revoker,
    recording_store,
)
from app.api.sessions.service import ConnectionToken, SessionGatewayService, _session_utc
from app.api.sessions.service_models import EMPTY_ID
from app.connectors.k8s_exec import K8sChannelError
from app.connectors.k8s_interactive import K8sStreamingSession
from app.connectors.session_runtime import ConnectorRuntimeScheduler
from app.connectors.ssh_channel import SshChannelError
from app.connectors.ssh_interactive import InteractiveCommandParser, SshInteractiveSession
from app.core.config import settings
from app.core.database import get_db
from app.core.deps import current_login_user, require_ws_origin
from app.graphical.lease import GraphicalSessionLeaseService
from app.models.graphical import GraphicalSessionLease as Lease
from app.models.session import SessionModel as Session
from app.models.session_recording import SessionCommandEvent, SessionRecording
from app.models.workflow import JitGrantModel
from app.policy.schemas import TerminalMode
from app.rbac.permissions import require_permission_or_403
from app.services.session_observation import session_observation_broker
from app.services.terminal_recording import TerminalRecording, command_bytes

logger = logging.getLogger(__name__)
router = APIRouter(tags=["sessions"])
tickets = build_connection_token_store(
    redis_key_prefix=settings.SESSION_CONNECTION_TOKEN_REDIS_KEY_PREFIX + "ws:"
)
attached: set[str] = set()


class Ticket(BaseModel):
    terminal_mode: TerminalMode = "raw_pty"
    session_id: str
    ws_ticket: str
    expires_at: datetime
    lease_id: str | None = None
    mode: str = "terminal"
    simulation: bool = False


async def issue(
    db: AsyncSession, user: dict[str, Any], s: Session, observe: bool = False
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
        if s.protocol not in ("ssh", "k8s", "kubernetes") or s.status != "active" or s.closed_at:
            raise HTTPException(409, "TERMINAL_UNAVAILABLE")
        lease = None
        token = await tickets.issue(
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
) -> Ticket:
    require_permission_or_403(user, "sessions:connect")
    return await issue(db, user, await load_session(db, user, session_id, owner=True, lock=True))


@router.post("/sessions/graphical/{lease_id}/ws-ticket")
async def graphical_ticket(
    lease_id: str,
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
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
    return await session_ticket(sid, user, db)


@router.post("/session-sharing/sessions/{session_id}/admin-observe")
async def observe_ticket(
    session_id: str,
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
) -> Ticket:
    require_permission_or_403(user, "sessions:manage")
    return await issue(db, user, await load_session(db, user, session_id), True)


async def valid(db: AsyncSession, token: ConnectionToken) -> Session | None:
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
        if (
            not grant
            or grant.status not in ("active", "used")
            or _session_utc(grant.expires_at) <= datetime.now(UTC)
        ):
            return None
    return s


async def watch(ws: WebSocket, token: ConnectionToken, db: AsyncSession) -> None:
    while True:
        await asyncio.sleep(1)
        row = await valid(db, token)
        await db.commit()
        if not row or row.closed_at or row.status != "active":
            forced = row and row.failure_reason == "ADMIN_TERMINATED"
            await ws.send_json(
                {
                    "type": "terminated",
                    "reason": "ADMIN_TERMINATED" if forced else "SESSION_CLOSED",
                    "request_id": uuid4().hex,
                }
            )
            await ws.close(code=4410 if forced else 4409)
            return


async def observe(ws: WebSocket, sid: str) -> None:
    sub = await session_observation_broker.subscribe(sid)
    try:
        while True:
            try:
                event = await sub.receive(timeout=60)
            except TimeoutError:
                continue
            await ws.send_json(
                {"type": "output", "data": f"$ {event['command']}\r\n{event['output_excerpt']}\r\n"}
            )
    finally:
        await sub.aclose()


class EchoAudit:
    """Only index submitted text corroborated by PTY echo. Never index blind input."""

    def __init__(self, recording: TerminalRecording):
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
        await _publish_observation_event(event)


def _size(frame: dict[str, Any]) -> tuple[int, int]:
    cols, rows = frame.get("cols"), frame.get("rows")
    if type(cols) is not int or type(rows) is not int or not (1 <= cols <= 1000 and 1 <= rows <= 500):
        raise ValueError
    return cols, rows


async def _stream(
    ws: WebSocket, channel: SshInteractiveSession | K8sStreamingSession,
    cast: TerminalRecording, audit: EchoAudit,
) -> bool:
    await ws.send_json({"type": "ready", "terminal_mode": "raw_pty"})
    read = asyncio.create_task(channel.read_output())
    receive = asyncio.create_task(ws.receive())
    try:
        while True:
            done, _ = await asyncio.wait({read, receive}, return_when=asyncio.FIRST_COMPLETED)
            if read in done:
                chunk = read.result()
                if not chunk:
                    return True
                await cast.output(chunk)
                audit.output(chunk)
                await ws.send_bytes(chunk)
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
                    await channel.resize(cols, rows)
                elif kind == "ping" and type(frame.get("ts")) is int:
                    await ws.send_json({"type": "pong", "ts": frame["ts"]})
                elif kind == "input" and isinstance(frame.get("data"), str):
                    data = frame["data"].encode()
                else:
                    raise ValueError
            if data is not None:
                if len(data) > 65536:
                    raise ValueError
                await channel.write_stdin(data)
                await audit.input(data)
            receive = asyncio.create_task(ws.receive())
    finally:
        read.cancel()
        receive.cancel()
        await asyncio.gather(read, receive, return_exceptions=True)


async def _raw(
    ws: WebSocket, s: Session, token: ConnectionToken, db: AsyncSession,
    service: SessionGatewayService, channel: SshInteractiveSession | K8sStreamingSession,
    rec: SessionRecording,
) -> None:
    sid, connector = s.id, s.connector_session_id
    cast: TerminalRecording | None = None
    eof = False
    try:
        cast = TerminalRecording(db, rec, recording_store(terminal=True))
        await cast.begin()
        audit = EchoAudit(cast)
        try:
            eof = await _stream(ws, channel, cast, audit)
        except (WebSocketDisconnect, ValueError, asyncio.CancelledError, OSError, SshChannelError, K8sChannelError) as exc:
            # A normal client disconnect, invalid frame or policy revocation still
            # seals everything already delivered to the browser.
            interrupted: BaseException | None = exc
        else:
            interrupted = None
        await audit.flush()
        await cast.seal()
    except Exception as exc:
        logger.error(
            "closing session after terminal stream or recording failure: %s",
            type(exc.__cause__ or exc).__name__,
        )
        try:
            await service.connector_scheduler.release(connector)
        finally:
            if cast:
                await cast.abort()
            await db.rollback()
            now = datetime.now(UTC)
            await db.execute(update(Session).where(
                Session.id == sid, Session.tenant_id == token.tenant_id, Session.closed_at.is_(None),
            ).values(status="closed", closed_at=now, updated_at=now, failure_reason="RECORDING_WRITE_FAILED"))
            await db.execute(update(SessionRecording).where(
                SessionRecording.session_id == sid, SessionRecording.tenant_id == token.tenant_id,
                SessionRecording.status == "recording",
            ).values(status="failed", ended_at=now, failure_reason="RECORDING_WRITE_FAILED"))
            await db.commit()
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
) -> None:
    scheduler = service.connector_scheduler
    channel = (
        scheduler.terminal_channel(s.connector_session_id, s.id)
        if isinstance(scheduler, ConnectorRuntimeScheduler)
        else None
    )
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
    if channel and not observer:
        if s.terminal_mode == "raw_pty":
            await _raw(ws, s, token, db, service, channel, rec)
            return
        await ws.send_json({"type": "ready", "terminal_mode": "line_buffered"})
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
                        await _publish_observation_event(command)
                        output += result.replace("\r\n", "\n").replace("\n", "\r\n") + "\r\n"
                        line = ""
                    elif char.isprintable():
                        if len(line) >= 4096:
                            raise ValueError
                        line += char
                        output += char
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


@router.websocket("/sessions/{session_id}/terminal/ws", dependencies=[Depends(require_ws_origin)])
async def terminal(
    ws: WebSocket,
    session_id: str,
    ticket: str = "",
    db: AsyncSession = Depends(get_db),
    service: SessionGatewayService = Depends(get_session_revoker),
) -> None:
    await ws.accept()
    now = datetime.now(UTC)
    try:
        token = await tickets.consume(ticket, now)
    except ValueError:
        await ws.close(4401)
        return
    if (
        token.expires_at <= now
        or token.session_id != session_id
        or token.action not in {"observe", "terminal"}
    ):
        await ws.close(4401)
        return
    s = await valid(db, token)
    await db.commit()
    if not s:
        await ws.close(4403)
        return
    observer = token.action == "observe"
    if s.status != "active" or s.closed_at or (not observer and session_id in attached):
        await ws.close(4409)
        return
    if not observer:
        attached.add(session_id)
    tasks: set[asyncio.Task[None]] = set()
    try:
        async with AsyncSession(bind=db.bind, expire_on_commit=False) as monitor:
            tasks = {
                asyncio.create_task(interact(ws, s, token, db, service)),
                asyncio.create_task(watch(ws, token, monitor)),
            }
            if observer:
                tasks.add(asyncio.create_task(observe(ws, s.id)))
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except WebSocketDisconnect:
        return
    except ValueError:
        await ws.close(4400)
    except (SshChannelError, K8sChannelError, TimeoutError):
        await ws.close(1011)
    finally:
        if not observer:
            attached.discard(session_id)
