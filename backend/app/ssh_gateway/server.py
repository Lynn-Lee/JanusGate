"""AsyncSSH 监听器：只做协议适配，授权与生命周期都在 access / session 里。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any, cast

import asyncssh
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.sessions.service import SessionGatewayService
from app.connectors.session_runtime import ConnectorRuntimeScheduler
from app.connectors.ssh_channel import (
    MODERN_ENCRYPTION_ALGS,
    MODERN_KEX_ALGS,
    MODERN_MAC_ALGS,
    SshChannel,
)
from app.core.config import Settings
from app.core.database import AsyncSessionLocal
from app.core.redis import create_redis_client
from app.services.gateway_coordination import GatewayRuntime
from app.services.session_observation import SessionObservationBroker
from app.ssh_gateway.access import AccessDeniedError, open_access
from app.ssh_gateway.identity import Authenticator, AuthRejectedError
from app.ssh_gateway.process import ProcessPump, scp_transfer
from app.ssh_gateway.session import GatewayDeps, LiveSession, SessionRefusedError, run_session
from app.ssh_gateway.sftp import GovernedSFTPServer
from app.ssh_gateway.target import LoginTarget, TargetSyntaxError, parse_login

logger = logging.getLogger(__name__)
_MAX_AUTH_FAILURES = 3
_MAX_COMMAND = 16384
_STOP_TIMEOUT_SECONDS = 10.0


def load_host_key(config: Settings) -> asyncssh.SSHKey:
    if config.SSH_GATEWAY_HOST_KEY_PATH:
        try:
            return asyncssh.read_private_key(config.SSH_GATEWAY_HOST_KEY_PATH)
        except (OSError, asyncssh.KeyImportError) as exc:
            raise RuntimeError(
                f"SSH_GATEWAY_HOST_KEY_PATH cannot be loaded: {type(exc).__name__}"
            ) from None
    if config.APP_ENV == "production":
        raise RuntimeError("SSH_GATEWAY_HOST_KEY_PATH is required in production")
    logger.warning(
        "SSH gateway uses an ephemeral host key; clients will see it change after every restart"
    )
    return asyncssh.generate_private_key("ssh-ed25519")


class _Connection(asyncssh.SSHServer):
    """一条 TCP 连接最多一条受治理会话。"""

    def __init__(self, gateway: SshGateway) -> None:
        self.gateway = gateway
        self.conn: asyncssh.SSHServerConnection
        self.login: LoginTarget | None = None
        self.auth: Authenticator | None = None
        self.user: dict[str, Any] | None = None
        self.peer_ip = ""
        self.client_version = ""
        self.failures = 0
        self.used = False
        self._pending_totp: int | None = None

    def connection_made(self, conn: asyncssh.SSHServerConnection) -> None:
        self.conn = conn
        if len(self.gateway.connections) >= self.gateway.config.SSH_GATEWAY_MAX_CONNECTIONS:
            logger.warning("SSH gateway connection limit reached")
            asyncio.get_running_loop().call_soon(conn.abort)
            return
        self.gateway.connections.add(conn)

    def connection_lost(self, exc: Exception | None) -> None:
        self.gateway.connections.discard(self.conn)

    def begin_auth(self, username: str) -> bool:
        peer = self.conn.get_extra_info("peername") or ("", 0)
        self.peer_ip = str(peer[0])
        self.client_version = str(self.conn.get_extra_info("client_version", ""))
        self.user, self._pending_totp = None, None
        if banner := self.gateway.config.SSH_GATEWAY_BANNER:
            self.conn.send_auth_banner(banner.rstrip("\n") + "\n")
        try:
            self.login = parse_login(username)
        except TargetSyntaxError as exc:
            self.login = None
            self.conn.send_auth_banner(f"JanusGate: {exc}\n")
            return True
        self.auth = Authenticator(
            self.gateway.deps.factory,
            self.gateway.redis,
            client_ip=self.peer_ip,
            client_port=int(peer[1]),
            client_version=self.client_version,
        )
        return True

    def password_auth_supported(self) -> bool:
        return self.login is not None

    def kbdint_auth_supported(self) -> bool:
        return self.login is not None

    def connection_requested(
        self, dest_host: str, dest_port: int, orig_host: str, orig_port: int
    ) -> bool:
        return False  # ssh -L / -W / -D

    def server_requested(self, listen_host: str, listen_port: int) -> bool:
        return False  # ssh -R

    def unix_connection_requested(self, dest_path: str) -> bool:
        return False

    def unix_server_requested(self, listen_path: str) -> bool:
        return False

    def get_kbdint_challenge(self, username: str, lang: str, submethods: str) -> Any:
        self._pending_totp = None
        return "", "", "", [("Password: ", False)]

    def _reject(self, exc: AuthRejectedError) -> bool:
        if exc.message:
            self.conn.send_auth_banner(f"JanusGate: {exc.message}\n")
        self.failures += 1
        if self.failures >= _MAX_AUTH_FAILURES:
            asyncio.get_running_loop().call_soon(
                self.conn.disconnect, asyncssh.DISC_NO_MORE_AUTH_METHODS_AVAILABLE,
                "Too many authentication failures",
            )
        return False

    async def validate_password(self, username: str, password: str) -> bool:
        assert self.login and self.auth  # nosec B101
        try:
            user, needs_totp = await self.auth.password(self.login, password)
            if needs_totp:
                # 口令方式没法追问第二因子；让客户端改用 keyboard-interactive。
                self.conn.send_auth_banner(
                    "JanusGate: this account needs keyboard-interactive authentication for TOTP.\n"
                )
                return False
            self.user = await self.auth.principal(user.id)
        except AuthRejectedError as exc:
            return self._reject(exc)
        except Exception:
            logger.exception("SSH gateway authentication failed closed")
            return False
        return True

    async def validate_kbdint_response(self, username: str, responses: Any) -> Any:
        if not (self.login and self.auth):
            return self._reject(AuthRejectedError())
        try:
            if len(responses) != 1:
                self._pending_totp = None
                await self.auth.malformed(self.login)
            if self._pending_totp is None:
                user, needs_totp = await self.auth.password(self.login, responses[0])
                if needs_totp:
                    self._pending_totp = user.id
                    return "", "", "", [("Verification code: ", False)]
                user_id = user.id
            else:
                user_id, self._pending_totp = self._pending_totp, None
                await self.auth.totp(self.login, user_id, responses[0].strip())
            self.user = await self.auth.principal(user_id)
        except AuthRejectedError as exc:
            return self._reject(exc)
        except Exception:
            logger.exception("SSH gateway authentication failed closed")
            return False
        return True


class SshGateway:
    def __init__(
        self,
        config: Settings,
        *,
        runtime: GatewayRuntime,
        service: Callable[[], SessionGatewayService],
        broker: Callable[[], SessionObservationBroker],
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
        redis_factory: Callable[[], Redis] | None = None,
    ) -> None:
        self.config = config
        self.runtime = runtime
        self._service = service
        self._broker = broker
        self.session_factory = session_factory
        self._redis_factory = redis_factory or (lambda: create_redis_client(settings=config))
        self.redis: Redis
        self.deps: GatewayDeps
        self.connections: set[asyncssh.SSHServerConnection] = set()
        self._channels: set[asyncio.Task[Any]] = set()
        self._stopping = asyncio.Event()
        self._listener: asyncssh.SSHAcceptor | None = None

    @property
    def ready(self) -> bool:
        return self._listener is not None and not self._stopping.is_set()

    @property
    def port(self) -> int:
        assert self._listener is not None  # nosec B101
        return int(self._listener.get_port())

    async def start(self) -> None:
        scheduler = self._service().connector_scheduler
        if not isinstance(scheduler, ConnectorRuntimeScheduler):
            raise RuntimeError("SSH gateway requires the in-process connector runtime")
        host_key = load_host_key(self.config)
        self.deps = GatewayDeps(self.session_factory, self.runtime, scheduler, self._broker())
        self.redis = self._redis_factory()
        self._stopping = asyncio.Event()
        self._listener = await asyncssh.listen(
            self.config.SSH_GATEWAY_HOST,
            self.config.SSH_GATEWAY_PORT,
            server_factory=lambda: _Connection(self),
            server_host_keys=[host_key],
            process_factory=self._process,
            sftp_factory=self._sftp,
            encoding=None,
            line_editor=False,
            login_timeout=self.config.SSH_GATEWAY_LOGIN_GRACE_SECONDS,
            keepalive_interval=30,
            keepalive_count_max=3,
            agent_forwarding=False,
            x11_forwarding=False,
            kex_algs=MODERN_KEX_ALGS,
            encryption_algs=MODERN_ENCRYPTION_ALGS,
            mac_algs=MODERN_MAC_ALGS,
        )
        logger.info("SSH gateway listening on port %s", self.port)

    async def stop(self) -> None:
        """先停止接入，让在途会话封存录像并释放租约，再断开连接。"""

        if self._listener is None:
            return
        self._stopping.set()
        self._listener.close()
        if self._channels:
            _, pending = await asyncio.wait(self._channels, timeout=_STOP_TIMEOUT_SECONDS)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        for conn in list(self.connections):
            conn.abort()
        with suppress(TimeoutError):
            await asyncio.wait_for(self._listener.wait_closed(), _STOP_TIMEOUT_SECONDS)
        self._listener = None
        await self.redis.aclose()

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        await self.start()
        try:
            yield
        finally:
            await self.stop()

    def _claim(self, chan: Any) -> _Connection:
        owner = cast(_Connection, chan.get_connection().get_owner())
        if owner.user is None or owner.login is None:
            raise SessionRefusedError("Not authenticated.")
        if owner.used:
            raise SessionRefusedError("Only one session per connection; disable ControlMaster.")
        if self._stopping.is_set():
            raise SessionRefusedError("Gateway is shutting down.")
        owner.used = True
        return owner

    async def _serve(
        self,
        owner: _Connection,
        *,
        kind: str,
        command: str | None,
        size: tuple[int, int],
        term: str,
        open_channel: Callable[[SshChannel], Any],
        pump: Callable[[LiveSession, Any], Any],
        disconnected: Callable[[], Any],
        notice: Callable[[str], None],
    ) -> str | None:
        assert owner.user and owner.login  # nosec B101
        try:
            row = await open_access(
                owner.user,
                owner.login,
                client_ip=owner.peer_ip,
                factory=self.deps.factory,
                base=self._service(),
            )
        except AccessDeniedError as exc:
            raise SessionRefusedError(str(exc)) from exc
        return await run_session(
            self.deps,
            owner.user,
            row,
            kind=kind,
            client_version=owner.client_version,
            command=command,
            size=size,
            term=term,
            open_channel=open_channel,
            pump=pump,
            disconnected=disconnected,
            stopping=self._stopping,
            notice=notice,
        )

    def _track(self) -> None:
        task = asyncio.current_task()
        assert task is not None  # nosec B101
        self._channels.add(task)
        task.add_done_callback(self._channels.discard)

    async def _process(self, process: asyncssh.SSHServerProcess[bytes]) -> None:
        self._track()

        def notice(message: str) -> None:
            with suppress(OSError, asyncssh.Error):
                process.stderr.write(f"\r\n[JanusGate] {message}\r\n".encode())

        status = 255
        try:
            owner = self._claim(process.channel)
            command = process.command
            term = process.get_terminal_type()
            if process.subsystem:
                raise SessionRefusedError("Unsupported subsystem.")
            if command is None and term is None:
                raise SessionRefusedError("Interactive shell requires a PTY; pass a command instead.")
            if command is not None and len(command) > _MAX_COMMAND:
                raise SessionRefusedError("Command is too long.")
            user = owner.user or {}
            if command and (transfer := scp_transfer(command)):
                GovernedSFTPServer.require_transfer_permission(user, transfer[0])
            width, height, _, _ = process.get_terminal_size()
            size = (width or 80, height or 24)
            pump = ProcessPump(process, user, command)

            async def open_channel(channel: SshChannel) -> asyncssh.SSHClientProcess[bytes]:
                return await channel.start_process(command, term_type=term, term_size=size)

            forced = await self._serve(
                owner,
                kind="shell" if command is None else "exec",
                command=command,
                size=size,
                term=term or "dumb",
                open_channel=open_channel,
                pump=pump.run,
                disconnected=process.channel.wait_closed,
                notice=notice,
            )
            if forced is None:
                with suppress(OSError, asyncssh.Error):
                    pump.finish()
                return
            notice(f"session terminated: {forced}")
        except SessionRefusedError as exc:
            notice(str(exc))
        except Exception:
            logger.exception("SSH gateway session failed closed")
            notice("session failed")
        with suppress(OSError, asyncssh.Error):
            process.exit(status)

    async def _sftp(self, chan: asyncssh.SSHServerChannel[bytes]) -> GovernedSFTPServer:
        """AsyncSSH 等本协程返回后才开始处理 SFTP 请求。"""

        owner: _Connection | None = None
        ready: asyncio.Future[GovernedSFTPServer] = asyncio.get_running_loop().create_future()

        def refuse(message: str) -> None:
            with suppress(OSError, asyncssh.Error):
                chan.write_stderr(f"[JanusGate] {message}\r\n".encode())
                chan.exit(255)

        async def open_channel(channel: SshChannel) -> asyncssh.SFTPClient:
            return await channel.start_sftp()

        async def pump(live: LiveSession, upstream: asyncssh.SFTPClient) -> None:
            user = cast(_Connection, owner).user or {}
            server = GovernedSFTPServer(chan, user, live, upstream)
            ready.set_result(server)
            try:
                await server.done.wait()
            finally:
                live.ended = True
                await server.abandon()

        async def session() -> None:
            self._track()
            try:
                forced = await self._serve(
                    cast(_Connection, owner),
                    kind="sftp",
                    command=None,
                    size=(80, 24),
                    term="dumb",
                    open_channel=open_channel,
                    pump=pump,
                    disconnected=chan.wait_closed,
                    notice=lambda message: None,
                )
                if forced:
                    refuse(f"session terminated: {forced}")
                else:
                    with suppress(OSError, asyncssh.Error):
                        chan.exit(0)
            except SessionRefusedError as exc:
                refuse(str(exc))
            except Exception:
                logger.exception("SSH gateway SFTP session failed closed")
                refuse("session failed")
            finally:
                if ready.done():
                    ready.result().finalized.set()
                else:
                    ready.set_result(GovernedSFTPServer(chan, {}))

        try:
            owner = self._claim(chan)
            GovernedSFTPServer.require_transfer_permission(owner.user or {}, "download")
        except SessionRefusedError as exc:
            refuse(str(exc))
            return GovernedSFTPServer(chan, {})
        cast(asyncssh.SSHServerConnection, chan.get_connection()).create_task(session())
        return await ready
