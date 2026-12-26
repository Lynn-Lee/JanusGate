"""受治理的原生会话生命周期：租约、上游连接、录像、授权复查与收尾。

传输适配（shell / exec / SFTP）只提供 ``open``（在上游打开通道）和 ``pump``（搬运字节）。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import asyncssh
from anyio import CancelScope
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.audits.schemas import (
    AuditCategory,
    AuditEventCreate,
    AuditSeverity,
    TypedAuditLogCreate,
)
from app.api.audits.service import audit_service
from app.api.audits.typed import record_typed_event
from app.api.session_recordings import _publish_observation_event, _redact_command_excerpt
from app.api.sessions import routes
from app.api.sessions.service import ConnectionToken, ConnectorDispatchRequest
from app.api.sessions.terminal import EchoAudit, valid
from app.api.sessions.timing import SessionClock, session_clock
from app.connectors.session_runtime import ConnectorRuntimeScheduler
from app.connectors.ssh_channel import SshChannel, SshChannelError
from app.models.session import SessionModel
from app.models.session_recording import SessionCommandEvent, SessionRecording
from app.models.user import User
from app.services.gateway_coordination import AttachmentConflictError, GatewayRuntime
from app.services.gateway_terminal import activate_session, close_owned_terminal
from app.services.session_events import session_signal
from app.services.session_observation import SessionObservationBroker
from app.services.terminal_recording import RecordingError, TerminalRecording, command_bytes

logger = logging.getLogger(__name__)
_RELEASE_TIMEOUT_SECONDS = 5.0


class SessionRefusedError(Exception):
    """可安全展示给客户端的拒绝原因。"""


@dataclass
class GatewayDeps:
    factory: async_sessionmaker[AsyncSession]
    runtime: GatewayRuntime
    scheduler: ConnectorRuntimeScheduler
    broker: SessionObservationBroker


async def uncancellable[T](work: Awaitable[T]) -> T:
    """录像写入和提交一旦开始就做完，否则文件内容与摘要会对不上。"""

    task = asyncio.ensure_future(work)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        with suppress(Exception):
            await task
        raise


class LiveSession:
    def __init__(
        self,
        row: SessionModel,
        cast: TerminalRecording,
        clock: SessionClock,
        channel: SshChannel,
        broker: SessionObservationBroker,
    ) -> None:
        self.row = row
        self.cast = cast
        self.clock = clock
        self.channel = channel
        self.broker = broker
        self.echo = EchoAudit(cast, broker)
        self.lock = asyncio.Lock()
        self.recording_failed = False
        self.ended = False

    async def _record(self, work: Callable[[], Awaitable[object]]) -> None:
        async def locked() -> None:
            async with self.lock:
                try:
                    await work()
                except Exception as exc:
                    self.recording_failed = True
                    raise RecordingError from exc

        await uncancellable(locked())

    async def output(self, data: bytes) -> None:
        """先落录像再发给客户端；写失败即终止会话。"""

        async def write() -> None:
            await self.cast.output(data)
            self.echo.output(data)

        await self._record(write)

    async def typed(self, data: bytes) -> None:
        """PTY 输入只用于旁路索引有回显的命令，从不原样落盘。"""

        await self._record(lambda: self.echo.input(data))

    async def resize(self, columns: int, rows: int) -> None:
        await self._record(lambda: self.cast.frame("r", f"{columns}x{rows}"))

    async def note(self, command: str, output: str = "", exit_code: int | None = None) -> None:
        """非 PTY 操作（exec / 文件传输）写一条命令事件。"""

        async def write() -> None:
            self.echo.sequence += 1
            event = SessionCommandEvent(
                tenant_id=self.row.tenant_id,
                session_id=self.row.id,
                recording_id=self.cast.row.id,
                sequence=self.echo.sequence,
                command=_redact_command_excerpt(command),
                output_excerpt=_redact_command_excerpt(self.channel.mask_text(output))[:4096],
                exit_code=exit_code,
                occurred_at=datetime.now(UTC),
            )
            self.cast.commands.update(command_bytes(event))
            self.cast.db.add(event)
            await self.cast.db.commit()
            await _publish_observation_event(event, self.broker)

        await self._record(write)

    async def file_event(
        self, user: dict[str, Any], direction: str, path: str, **metadata: Any
    ) -> None:
        """与 Web SFTP 同一种文件传输审计事件。"""

        await record_typed_event(
            category=AuditCategory.file_transfer,
            actor=user,
            payload=TypedAuditLogCreate(
                event_type="session.file_transfer",
                action="file." + direction,
                resource_type="asset",
                resource_id=self.row.asset_id,
                session_id=self.row.id,
                metadata={
                    "remote_path": path,
                    "direction": direction,
                    "connector_id": self.row.connector_id,
                    "account_id": self.row.account_id,
                    "transport": "native_ssh",
                    **metadata,
                },
            ),
        )


async def _watch(
    live: LiveSession,
    monitor: AsyncSession,
    notice: Callable[[str], None],
) -> str:
    """撤销、强制终止、授权到期、停用用户与空闲超时，任何一项都断开。"""

    row = live.row
    token = ConnectionToken(
        token_id="",  # nosec B106
        subject_id=row.subject_id,
        tenant_id=row.tenant_id,
        session_id=row.id,
        asset_id=row.asset_id,
        account_id=row.account_id,
        protocol=row.protocol,
        connector_id=row.connector_session_id,
        action="terminal",
        expires_at=datetime.now(UTC),
    )
    async with session_signal(row.id, live.broker) as signal:
        await signal.wait(1.0)
        while True:
            current = await valid(monitor, token, live.clock)
            active = await monitor.scalar(select(User.is_active).where(User.id == int(row.subject_id)))
            await monitor.commit()
            if not active:
                return "USER_DISABLED"
            if current is None:
                return "AUTHORIZATION_REVOKED"
            if current.closed_at or current.status != "active":
                return (
                    "ADMIN_TERMINATED"
                    if current.failure_reason == "ADMIN_TERMINATED"
                    else "SESSION_CLOSED"
                )
            if event := live.clock.tick():
                if event["type"] == "terminated":
                    return str(event["reason"])
                notice(f"idle timeout in {event['remaining_seconds']} seconds")
            await signal.wait(live.clock.seconds_until_event())


async def run_session[T](
    deps: GatewayDeps,
    user: dict[str, Any],
    row: SessionModel,
    *,
    kind: str,
    client_version: str,
    command: str | None,
    size: tuple[int, int],
    term: str,
    open_channel: Callable[[SshChannel], Awaitable[T]],
    pump: Callable[[LiveSession, T], Awaitable[None]],
    disconnected: Callable[[], Awaitable[object]],
    stopping: asyncio.Event,
    notice: Callable[[str], None],
) -> str | None:
    """跑完一条原生会话。返回强制终止原因；正常结束返回 ``None``。"""

    sid, tenant = row.id, row.tenant_id
    try:
        async with (
            deps.runtime.attach(sid, deps.factory) as (lease, renewal),
            deps.factory() as db,
            deps.factory() as record_db,
            deps.factory() as monitor,
        ):
            try:
                identifier, channel = await deps.scheduler.dispatch_ssh_transport(
                    ConnectorDispatchRequest(
                        session_id=sid,
                        connector_id=row.connector_id,
                        tenant_id=tenant,
                        subject_id=row.subject_id,
                        asset_id=row.asset_id,
                        account_id=row.account_id,
                        protocol=row.protocol,
                    )
                )
            except (SshChannelError, OSError) as exc:
                await close_owned_terminal(db, sid, lease, "CONNECTOR_OPEN_FAILED")
                code = getattr(exc, "code", "SSH_CONNECT_FAILED")
                raise SessionRefusedError(f"Could not connect to the target ({code}).") from exc

            close_reason = "CLIENT_DISCONNECTED"
            forced: str | None = None
            live: LiveSession | None = None
            cast = TerminalRecording(
                record_db,
                SessionRecording(
                    tenant_id=tenant,
                    session_id=sid,
                    subject_id=row.subject_id,
                    asset_id=row.asset_id,
                    account_id=row.account_id,
                    protocol=row.protocol,
                    storage_uri="commands://" + uuid4().hex,
                    started_at=datetime.now(UTC),
                ),
                routes.recording_store(terminal=True),
            )
            recording_failed = False
            try:
                try:
                    await cast.begin(width=size[0], height=size[1], term=term)
                except Exception as exc:
                    recording_failed = True
                    close_reason = "RECORDING_WRITE_FAILED"
                    raise SessionRefusedError("Session recording is unavailable.") from exc
                clock = await session_clock(monitor, tenant, row.jit_grant_id)
                await monitor.commit()
                live = LiveSession(row, cast, clock, channel, deps.broker)

                current = await db.get(SessionModel, sid, populate_existing=True)
                if current is None or current.terminal_mode == "line_buffered":
                    close_reason = "LINE_MODE_REQUIRED"
                    raise SessionRefusedError(
                        "Policy requires line-controlled terminal; use the web console."
                    )
                if command is not None:
                    decision = await channel.authorize(command)
                    if not decision.allowed:
                        await live.note(command, "[denied]", 126)
                        close_reason = "COMMAND_DENIED"
                        raise SessionRefusedError(decision.user_message or "Command denied by policy.")

                async def activate() -> None:
                    try:
                        await activate_session(db, current, lease)
                    except BaseException:
                        with CancelScope(shield=True):
                            await db.rollback()
                        raise

                try:
                    # 登录 shell 与 SFTP 先开通道再扣次；exec 一开即执行，必须先扣次。
                    if command is None:
                        handle = await open_channel(channel)
                        await activate()
                    else:
                        await activate()
                        handle = await open_channel(channel)
                except (PermissionError, AttachmentConflictError) as exc:
                    close_reason = "AUTHORIZATION_REVOKED"
                    raise SessionRefusedError("Authorization is no longer available.") from exc
                except (SshChannelError, asyncssh.Error, OSError) as exc:
                    close_reason = "CONNECTOR_OPEN_FAILED"
                    raise SessionRefusedError("Could not open a channel on the target.") from exc

                await audit_service.create_event(
                    AuditEventCreate(
                        event_type="session.native_ssh.opened",
                        category=AuditCategory.session,
                        action=kind,
                        resource_type="session",
                        resource_id=sid,
                        session_id=sid,
                        metadata={
                            "asset_id": row.asset_id,
                            "account_id": row.account_id,
                            "client_ip": row.client_ip,
                            "client_version": client_version[:200],
                            "recording_id": cast.row.id,
                            "command_sha256": hashlib.sha256(command.encode()).hexdigest()
                            if command
                            else "",
                        },
                    ),
                    user,
                )

                work = asyncio.ensure_future(pump(live, handle))
                watch = asyncio.create_task(_watch(live, monitor, notice))
                gone = asyncio.ensure_future(disconnected())
                stop = asyncio.create_task(stopping.wait())
                tasks: set[asyncio.Future[Any]] = {work, watch, gone, stop, renewal}
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    if work in done:
                        work.result()
                        close_reason = "TERMINAL_EOF"
                    elif watch in done:
                        forced = close_reason = watch.result()
                    elif stop in done:
                        forced = close_reason = "GATEWAY_SHUTDOWN"
                    elif renewal in done:
                        forced = close_reason = "GATEWAY_LEASE_LOST"
                except SessionRefusedError:
                    close_reason = "TRANSFER_LIMIT_EXCEEDED"
                    raise
                finally:
                    live.ended = True
                    with CancelScope(shield=True):
                        own = [work, watch, gone, stop]
                        for task in own:
                            task.cancel()
                        await asyncio.gather(*own, return_exceptions=True)
            except RecordingError:
                recording_failed = True
                forced = close_reason = "RECORDING_WRITE_FAILED"
            except (asyncssh.Error, SshChannelError, OSError) as exc:
                logger.info("native ssh stream ended: %s", type(exc).__name__)
                close_reason = "STREAM_ERROR"
            finally:
                with CancelScope(shield=True):
                    await _release(deps.scheduler, identifier, channel)
                    recording_failed = recording_failed or bool(live and live.recording_failed)
                    if not recording_failed:
                        try:
                            if live:
                                await live.echo.flush()
                            await cast.seal()
                        except Exception:
                            logger.exception("native ssh recording seal failed")
                            recording_failed = True
                    if recording_failed:
                        forced = close_reason = "RECORDING_WRITE_FAILED"
                        await _fail_recording(deps.factory, cast, user, sid, tenant, lease.attach_id)
                    if db.in_transaction():
                        await db.rollback()
                    await close_owned_terminal(db, sid, lease, close_reason)
            return forced
    except AttachmentConflictError as exc:
        raise SessionRefusedError("Session is no longer attachable.") from exc


async def _release(
    scheduler: ConnectorRuntimeScheduler, identifier: str, channel: SshChannel
) -> None:
    """断开目标连接，目标 sshd 随之回收会话进程。对端无响应时强制中止。"""

    try:
        async with asyncio.timeout(_RELEASE_TIMEOUT_SECONDS):
            await scheduler.release(identifier)
    except (TimeoutError, asyncssh.Error, OSError):
        channel.abort()


async def _fail_recording(
    factory: async_sessionmaker[AsyncSession],
    cast: TerminalRecording,
    user: dict[str, Any],
    sid: str,
    tenant: str,
    attach_id: str,
) -> None:
    await cast.abort()
    now = datetime.now(UTC)
    async with factory() as db:
        await db.execute(
            update(SessionModel)
            .where(
                SessionModel.id == sid,
                SessionModel.tenant_id == tenant,
                SessionModel.attach_id == attach_id,
                SessionModel.closed_at.is_(None),
            )
            .values(failure_reason="RECORDING_WRITE_FAILED")
        )
        await db.execute(
            update(SessionRecording)
            .where(
                SessionRecording.session_id == sid,
                SessionRecording.tenant_id == tenant,
                SessionRecording.status != "failed",
            )
            .values(status="failed", ended_at=now, failure_reason="RECORDING_WRITE_FAILED")
        )
        await audit_service.stage_event(
            db,
            AuditEventCreate(
                event_type="session.recording.failed",
                category=AuditCategory.session,
                action="terminate",
                resource_type="session",
                resource_id=sid,
                session_id=sid,
                severity=AuditSeverity.high,
            ),
            user,
        )
        await db.commit()
