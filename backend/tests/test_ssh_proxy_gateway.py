"""W6-01：真实 /usr/bin/ssh、scp → 原生网关 → 回环 AsyncSSH 目标机，走真实授权策略。"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import shutil
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import asyncssh
import httpx
import pyotp
import pytest
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.audits.chain_verification import verify_tenant_chain
from app.api.audits.service import audit_service
from app.api.sessions import routes
from app.api.sessions.service import InMemoryConnectionTokenStore, SqlAlchemySessionStore
from app.connectors.session_runtime import (
    ConnectorRuntimeScheduler,
    ConnectorSessionMode,
    ConnectorSessionRuntime,
    InMemorySessionConnectionResolver,
    SessionConnectionSpec,
)
from app.connectors.ssh_channel import SshCredential, SshTarget
from app.core.config import Settings, settings
from app.core.security import encrypt_field, hash_password
from app.graphical.recording import LocalGraphicalRecordingStore
from app.models.account import Account
from app.models.acl import CommandFilterAclModel, CommandGroupModel
from app.models.asset import Asset, Platform
from app.models.asset_tree import AssetPermissionModel
from app.models.audit import AuditEventModel
from app.models.session import SessionModel
from app.models.session_recording import SessionCommandEvent, SessionRecording
from app.models.user import User
from app.models.workflow import JitGrantModel
from app.rbac.repository import ensure_builtin_roles
from app.services import login_rate_limit
from app.services.gateway_coordination import GatewayRuntime
from app.services.session_observation import session_observation_broker
from app.services.terminal_recording import verified_cast
from app.ssh_gateway.process import scp_transfer
from app.ssh_gateway.server import SshGateway, _Connection, load_host_key
from app.ssh_gateway.session import SessionRefusedError
from app.ssh_gateway.sftp import GovernedSFTPServer, _Handle
from app.ssh_gateway.target import LoginTarget, TargetSyntaxError, parse_login
from tests.memory_redis import MemoryRedis
from tests.ssh_client_support import SSH, OpenSsh, Terminal
from tests.test_compliance_config_guardrails import _production

PASSWORD = "Gateway-Passw0rd!"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("alice@web", LoginTarget(None, "alice", None, "web")),
        ("alice@root@web", LoginTarget(None, "alice", "root", "web")),
        ("acme/alice@web", LoginTarget("acme", "alice", None, "web")),
        ("acme/alice@root@10.0.0.5", LoginTarget("acme", "alice", "root", "10.0.0.5")),
        ("alice@Web Server 1", LoginTarget(None, "alice", None, "Web Server 1")),
        ("alice@17", LoginTarget(None, "alice", None, "17")),
    ],
)
def test_target_formats(value, expected):
    assert parse_login(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "alice", "@web", "alice@", "alice@@web", "a@b@c@d", "/alice@web", "a b/alice@web",
        "acme/@web", "acme/x/alice@web", "al ice@web", "alice@ web", "alice@web\n",
        "x" * 31 + "@web", "alice@" + "y" * 201,
    ],
)
def test_target_rejects_bad_syntax(value):
    with pytest.raises(TargetSyntaxError):
        parse_login(value)


# ── 回环目标机 ──


class Target:
    """真实 SSH 服务端：可观察收到的命令与仍然打开的连接。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.commands: list[str] = []
        self.open: set[object] = set()
        self.host_key = asyncssh.generate_private_key("ssh-ed25519")
        self.client_key = asyncssh.generate_private_key("ssh-ed25519")
        self.listener = None

    async def process(self, process):
        command = process.command
        if command is None:
            await self.shell(process)
            return
        self.commands.append(command)
        if command == "cat":
            while data := await process.stdin.read(4096):
                process.stdout.write(data)
        elif command == "fail":
            process.stderr.write(b"boom\n")
            process.exit(3)
            return
        elif command == "hang":
            process.stdout.write(b"started\n")
            await process.channel.wait_closed()
        else:
            process.stdout.write(f"ran:{command}\n".encode())
        process.exit(0)

    async def shell(self, process):
        process.stdout.write(b"ready$ ")
        line = b""
        while True:
            try:
                data = await process.stdin.read(1024)
            except asyncssh.TerminalSizeChanged as exc:
                process.stdout.write(f"\r\nwinch {exc.width}x{exc.height}\r\nready$ ".encode())
                continue
            except asyncssh.Error:
                return
            if not data:
                break
            for byte in data:
                char = bytes([byte])
                if char != b"\r":
                    line += char
                    process.stdout.write(char)
                    continue
                self.commands.append(line.decode())
                if line == b"exit":
                    process.exit(0)
                    return
                width, height, _, _ = process.get_terminal_size()
                reply = f"{height} {width}" if line == b"size" else f"ran:{line.decode()}"
                process.stdout.write(f"\r\n{reply}\r\nready$ ".encode())
                line = b""
        process.exit(0)

    async def start(self):
        target = self

        class Server(asyncssh.SSHServer):
            def connection_made(self, conn):
                self.conn = conn
                target.open.add(conn)

            def connection_lost(self, exc):
                target.open.discard(self.conn)

        def sftp(chan):
            return asyncssh.SFTPServer(chan, chroot=os.fsencode(self.root))

        self.listener = await asyncssh.listen(
            "127.0.0.1",
            0,
            server_factory=Server,
            server_host_keys=[self.host_key],
            authorized_client_keys=asyncssh.import_authorized_keys(
                self.client_key.export_public_key().decode()
            ),
            process_factory=self.process,
            sftp_factory=sftp,
            allow_scp=True,
            encoding=None,
            line_editor=False,
        )

    def spec(self) -> SessionConnectionSpec:
        return SessionConnectionSpec(
            mode=ConnectorSessionMode.INTERACTIVE,
            target=SshTarget(
                host="127.0.0.1",
                port=self.listener.get_port(),
                username="root",
                trusted_host_key=self.host_key.export_public_key().decode().strip(),
            ),
            credential=SshCredential(private_key=self.client_key.export_private_key()),
        )


# ── 夹具 ──


class Env(OpenSsh):
    def __init__(self, factory, gateway, target, resolver, redis, scheduler, tmp):
        super().__init__(tmp, PASSWORD)
        self.factory = factory
        self.gateway = gateway
        self.target = target
        self.resolver = resolver
        self.redis = redis
        self.scheduler = scheduler
    @property
    def port(self):
        return self.gateway.port

    async def add(self, *rows):
        async with self.factory.begin() as db:
            db.add_all(rows)

    async def user(self, user_id, name, tenant="default", **extra):
        await self.add(
            User(
                id=user_id, username=name, tenant_id=tenant,
                password_hash=hash_password(PASSWORD), **extra,
            )
        )

    async def asset(self, asset_id, name, tenant="default", accounts=("root",), address=None):
        await self.add(
            Asset(
                id=asset_id, name=name, tenant_id=tenant, platform_id=1,
                address=address or f"10.0.0.{asset_id}",
            )
        )
        for offset, username in enumerate(accounts):
            account_id = asset_id * 10 + offset
            await self.add(
                Account(
                    id=account_id, tenant_id=tenant, asset_id=asset_id,
                    username=username, secret_id="s",
                )
            )
            for identifier in (str(account_id), username):
                self.resolver.register(
                    tenant_id=tenant, asset_id=str(asset_id), account_id=identifier,
                    protocol="ssh", spec=self.target.spec(),
                )

    async def permit(self, user_id, asset_id, tenant="default", expires_at=None):
        await self.add(
            AssetPermissionModel(
                id=uuid4().hex, tenant_id=tenant, subject_id=str(user_id),
                resource_type="asset", resource_id=str(asset_id), expires_at=expires_at,
            )
        )

    async def grant(self, user_id, asset_id, *, max_uses=1, **extra):
        """限时授权 + grant：直连判定为需要审批，只能走 JIT。"""

        expires = datetime.now(UTC) + timedelta(hours=1)
        await self.permit(user_id, asset_id, expires_at=expires)
        grant_id = uuid4().hex
        await self.add(
            JitGrantModel(
                id=grant_id, tenant_id="default", workflow_request_id=uuid4().hex,
                subject_id=str(user_id), asset_id=str(asset_id), account_id=str(asset_id * 10),
                protocol="ssh", action="session.connect", expires_at=expires,
                max_session_ttl_seconds=3600, max_uses=max_uses, **extra,
            )
        )
        return grant_id

    async def role(self, user_id):
        async with self.factory.begin() as db:
            (await db.get(User, user_id)).is_superuser = True

    async def rows(self, model, *where):
        async with self.factory() as db:
            return list(await db.scalars(select(model).where(*where)))

    async def events(self, kind):
        return await self.rows(AuditEventModel, AuditEventModel.event_type == kind)

    async def settled(self):
        """没有遗留的目标连接、租约或未结束的会话。"""

        async def closed():
            sessions = await self.rows(SessionModel)
            # 建会话被拒的行是 failed，按既有语义没有 closed_at。
            return not self.target.open and all(s.status in ("closed", "failed") for s in sessions)

        await self.until(closed)
        assert not self.scheduler._runtime.active_ids()
        for session in await self.rows(SessionModel):
            assert session.closed_at or session.status == "failed"
            assert not await self.gateway.runtime.locks.is_attached(session.id)

    async def sealed_cast(self):
        (recording,) = await self.rows(SessionRecording)
        assert recording.status == "closed"
        async with self.factory() as db:
            data = await verified_cast(
                db, recording,
                LocalGraphicalRecordingStore(settings.GRAPHICAL_RECORDING_ROOT, terminal=True),
            )
        return [json.loads(line) for line in data.splitlines()]

    async def chain_ok(self, tenant="default"):
        async with self.factory() as db:
            report = await verify_tenant_chain(db, tenant_id=tenant)
        assert report.ok, report.issues


@pytest.fixture
async def env(tmp_path, audit_schema_template, monkeypatch):
    path = tmp_path / "gateway.db"
    shutil.copyfile(audit_schema_template, path)
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}", connect_args={"timeout": 30})
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(audit_service, "_session_factory", factory)
    monkeypatch.setattr(audit_service, "_read_session_factory", factory)
    monkeypatch.setattr(settings, "GRAPHICAL_RECORDING_ROOT", str(tmp_path / "recordings"))
    # 本文件直接改库模拟撤销，不经通知路径，靠兜底轮询发现。
    monkeypatch.setattr(settings, "SESSION_STATUS_POLL_INTERVAL_SECONDS", 1.0)

    root = tmp_path / "target-root"
    root.mkdir()
    target = Target(root)
    await target.start()
    resolver = InMemorySessionConnectionResolver()
    scheduler = ConnectorRuntimeScheduler(
        ConnectorSessionRuntime(resolver, session_factory=factory)
    )
    service = routes._session_gateway_service
    monkeypatch.setattr(service, "token_store", InMemoryConnectionTokenStore())
    monkeypatch.setattr(service, "connector_scheduler", scheduler)
    monkeypatch.setattr(
        service, "session_store",
        SqlAlchemySessionStore(session_factory=factory, read_session_factory=factory),
    )
    monkeypatch.setattr(routes, "_endpoint_router", None)

    config = Settings(SSH_GATEWAY_ENABLED=True, SSH_GATEWAY_HOST="127.0.0.1", SSH_GATEWAY_PORT=0)
    redis = MemoryRedis()

    async def aclose():
        pass

    redis.aclose = aclose
    gateway = SshGateway(
        config,
        runtime=GatewayRuntime(config, factory),
        service=lambda: service,
        broker=lambda: session_observation_broker,
        session_factory=factory,
        redis_factory=lambda: redis,
    )
    value = Env(factory, gateway, target, resolver, redis, scheduler, tmp_path)
    await value.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
    # 内置角色的首次补齐没有并发保护（与 Web 登录相同），先建好。
    async with factory() as db:
        for tenant in ("default", "acme"):
            await ensure_builtin_roles(db, tenant)
    await value.user(1, "alice")
    await value.asset(1, "web")
    await gateway.start()
    try:
        yield value
    finally:
        await gateway.stop()
        target.listener.close()
        await engine.dispose()


# ── 认证 ──


async def test_standing_grant_exec_records_and_audits(env):
    await env.permit(1, 1)
    code, out, err = await env.ssh("alice@web", "uname -a")
    assert (code, out) == (0, b"ran:uname -a\n"), err
    (session,) = await env.rows(SessionModel)
    assert (session.status, session.close_reason, session.jit_grant_id) == (
        "closed", "TERMINAL_EOF", ""
    )
    assert session.client_ip == "127.0.0.1"
    frames = await env.sealed_cast()
    assert "ran:uname -a" in "".join(frame[2] for frame in frames[1:])
    (command,) = await env.rows(SessionCommandEvent)
    assert (command.command, command.exit_code) == ("uname -a", 0)
    for kind in (
        "auth.login.succeeded", "session.active", "session.native_ssh.opened",
        "session.recording.sealed", "session.closed",
    ):
        assert await env.events(kind), kind
    await env.chain_ok()
    await env.settled()


async def test_exit_status_stderr_and_stdin_are_relayed(env):
    await env.permit(1, 1)
    code, _, err = await env.ssh("alice@1", "fail")
    assert code == 3 and "boom" in err
    secret = b"stdin-secret-value\n"
    code, out, err = await env.ssh("alice@root@10.0.0.1", "cat", input=secret)
    assert (code, out) == (0, secret), err
    cat = (await env.rows(SessionCommandEvent, SessionCommandEvent.command == "cat"))[0]
    assert cat.output_excerpt.startswith(f"[stdin {len(secret)} bytes sha256=")
    await env.settled()


@pytest.mark.parametrize(
    ("spec", "password"),
    [("alice@web", "wrong-password"), ("nobody@web", PASSWORD), ("other/alice@web", PASSWORD)],
)
async def test_authentication_failure_audits_the_owning_tenant(env, spec, password):
    await env.permit(1, 1)
    code, _, err = await env.ssh(spec, "id", password=password, methods="keyboard-interactive")
    assert code == 255 and "Permission denied" in err
    (event,) = await env.events("auth.login.failed")
    assert event.tenant_id == "default"
    if spec.startswith("other/"):
        assert event.event_metadata["claimed_tenant_id"] == "other"
    assert PASSWORD not in json.dumps(event.event_metadata)
    assert not await env.rows(SessionModel)
    assert not env.target.commands
    await env.chain_ok()


async def test_disabled_user_and_unsupported_mfa_are_refused(env):
    await env.user(2, "bob", is_active=False)
    await env.user(3, "carol", security_key_mfa_enabled=True)
    assert (await env.ssh("bob@web", "id"))[0] == 255
    code, _, err = await env.ssh("carol@web", "id")
    assert code == 255 and "security_key" in err
    assert not await env.rows(SessionModel)


async def test_failed_attempts_are_rate_limited(env):
    await env.permit(1, 1)
    for _ in range(settings.RATE_LIMIT_LOGIN_PER_MINUTE):
        await env.ssh("alice@web", "id", password="bad", methods="password")
    code, _, err = await env.ssh("alice@web", "id")
    assert code == 255 and "Too many login attempts" in err


async def test_invalid_target_syntax_is_explained(env):
    code, _, err = await env.ssh("alice", "id")
    assert code == 255 and "[tenant/]user[@account]@asset" in err


async def test_totp_uses_keyboard_interactive_and_rejects_replay(env):
    secret = pyotp.random_base32()
    await env.user(2, "bob", totp_enabled=True, totp_secret=encrypt_field(secret))
    await env.permit(2, 1)
    code, _, err = await env.ssh("bob@web", "id", code="000000")
    assert code == 255, err
    valid = pyotp.TOTP(secret).now()
    code, out, err = await env.ssh("bob@web", "id", code=valid)
    assert (code, out) == (0, b"ran:id\n"), err
    assert (await env.ssh("bob@web", "id", code=valid))[0] == 255
    # 口令方式不能绕过第二因子。
    code, _, _ = await env.ssh("bob@web", "id", methods="password")
    assert code == 255
    assert env.target.commands == ["id"]


async def test_tenant_user_reaches_only_its_own_assets(env):
    await env.user(2, "bob", tenant="acme")
    await env.asset(2, "web", tenant="acme")
    await env.permit(2, 2, tenant="acme")
    await env.permit(1, 2)  # 另一个租户的授权行不能让 alice 跨过去
    code, _, err = await env.ssh("alice@2", "id")
    assert code == 255 and "not found" in err
    code, out, err = await env.ssh("acme/bob@web", "id")
    assert (code, out) == (0, b"ran:id\n"), err
    (session,) = await env.rows(SessionModel)
    assert (session.tenant_id, session.asset_id) == ("acme", "2")
    await env.chain_ok("acme")


# ── 授权 ──


async def test_without_grant_nothing_is_disclosed_or_opened(env):
    code, _, err = await env.ssh("alice@web", "id")
    missing = (await env.ssh("alice@no-such-asset", "id"))[2]
    assert code == 255 and "not found, or you are not authorized" in err
    assert err.splitlines()[-1] == missing.splitlines()[-1]
    assert not await env.rows(SessionModel) and not env.target.commands
    assert len(await env.events("session.native_ssh.denied")) == 2
    await env.chain_ok()


async def test_ambiguity_lists_only_authorized_choices(env):
    await env.asset(2, "web", accounts=("root", "deploy"))
    await env.permit(1, 1)
    code, out, err = await env.ssh("alice@web", "id")
    assert (code, out) == (0, b"ran:id\n"), err  # 无权的同名资产不参与歧义判断
    await env.permit(1, 2)
    assert "asset IDs: 1, 2" in (await env.ssh("alice@web", "id"))[2]
    assert "deploy, root" in (await env.ssh("alice@2", "id"))[2]
    code, _, err = await env.ssh("alice@deploy@2", "id")
    assert code == 0, err
    assert [s.account_id for s in await env.rows(SessionModel)][-1] == "21"


async def used(env, grant_id):
    (grant,) = await env.rows(JitGrantModel, JitGrantModel.id == grant_id)
    return grant.used_count, grant.status


async def test_jit_grant_is_consumed_once_on_channel_open(env):
    grant_id = await env.grant(1, 1)
    code, out, err = await env.ssh("alice@web", "id")
    assert (code, out) == (0, b"ran:id\n"), err
    assert await used(env, grant_id) == (1, "used")
    assert (await env.ssh("alice@web", "id"))[0] == 255
    assert await used(env, grant_id) == (1, "used")
    assert env.target.commands == ["id"]
    await env.settled()


async def test_jit_grant_untouched_when_target_is_unreachable(env):
    grant_id = await env.grant(1, 1)
    env.target.listener.close()
    await env.target.listener.wait_closed()
    code, _, err = await env.ssh("alice@web", "id")
    assert code == 255 and "Could not connect to the target" in err
    assert await used(env, grant_id) == (0, "active")
    (session,) = await env.rows(SessionModel)
    assert session.close_reason == "CONNECTOR_OPEN_FAILED"


async def test_concurrent_single_use_grant_runs_only_one_command(env):
    grant_id = await env.grant(1, 1)
    results = await asyncio.gather(env.ssh("alice@web", "one"), env.ssh("alice@web", "two"))
    assert sorted(code for code, _, _ in results) == [0, 255]
    assert len(env.target.commands) == 1
    assert await used(env, grant_id) == (1, "used")
    await env.settled()


async def test_command_policy_blocks_before_execution_and_consumption(env):
    grant_id = await env.grant(1, 1)
    await env.add(
        CommandGroupModel(
            id="g", tenant_id="default", name="destructive", patterns_json='["shutdown"]'
        ),
        CommandFilterAclModel(
            id="acl", tenant_id="default", name="deny", command_group_ids_json='["g"]'
        ),
    )
    code, _, err = await env.ssh("alice@web", "shutdown -h now")
    assert code == 255 and "[JanusGate]" in err
    assert not env.target.commands
    assert await used(env, grant_id) == (0, "active")
    assert await env.events("session.command.rejected")
    (command,) = await env.rows(SessionCommandEvent)
    assert command.output_excerpt == "[denied]"
    await env.sealed_cast()
    await env.settled()


async def test_line_buffered_obligation_refuses_native_access(env):
    await env.grant(1, 1, constraints_json='{"terminal_mode": "line_buffered"}')
    code, _, err = await env.ssh("alice@web", "id")
    assert code == 255 and "web console" in err
    assert not env.target.commands


async def test_session_refusals_for_shell_without_pty_and_subsystems(env):
    await env.permit(1, 1)
    code, _, err = await env.ssh("alice@web", flags=("-T",), input=b"id\n")
    assert code == 255 and "requires a PTY" in err
    code, _, err = await env.ssh("alice@web", "netconf", flags=("-s",))
    assert code == 255
    code, _, err = await env.ssh(
        "alice@web", flags=("-o", "ExitOnForwardFailure=yes", "-W", "127.0.0.1:22")
    )
    assert code == 255 and "prohibited" in err.lower() or "failed" in err.lower()
    assert not env.target.commands


# ── PTY ──


async def test_interactive_pty_resize_and_command_index(env):
    await env.permit(1, 1)
    async with Terminal(env, "alice@web") as term:
        await term.expect(b"ready$ ")
        term.send(b"size\r")
        await term.expect(b"30 100")
        term.resize(120, 40)
        await term.expect(b"winch 120x40")
        term.send("echo 中文\r".encode())
        await term.expect("ran:echo 中文".encode())
        term.send(b"exit\r")
        assert await asyncio.wait_for(term.process.wait(), 10) == 0
    frames = await env.sealed_cast()
    assert (frames[0]["width"], frames[0]["height"]) == (100, 30)
    assert any(frame[1:] == ["r", "120x40"] for frame in frames[1:])
    assert not any(frame[1] == "i" for frame in frames[1:])
    commands = [c.command for c in await env.rows(SessionCommandEvent)]
    assert commands[:2] == ["size", "echo 中文"]
    await env.settled()


async def terminate(env, reason="ADMIN_TERMINATED"):
    async with env.factory.begin() as db:
        await db.execute(
            update(SessionModel).values(
                status="closed", closed_at=datetime.now(UTC),
                close_reason=reason, failure_reason=reason,
            )
        )


async def test_force_terminate_disconnects_and_leaves_no_target_session(env):
    await env.permit(1, 1)
    async with Terminal(env, "alice@web") as term:
        await term.expect(b"ready$ ")
        (session,) = await env.rows(SessionModel)
        assert await env.gateway.runtime.locks.is_attached(session.id)
        assert session.owner_instance_id == env.gateway.config.INSTANCE_ID
        await terminate(env)
        await term.expect(b"session terminated: ADMIN_TERMINATED")
        assert await asyncio.wait_for(term.process.wait(), 10) == 255
    await env.sealed_cast()
    await env.settled()


async def test_idle_shell_is_disconnected(env, monkeypatch):
    async def two_seconds(db, tenant):
        return 2

    monkeypatch.setattr("app.api.sessions.timing.idle_seconds", two_seconds)
    await env.permit(1, 1)
    async with Terminal(env, "alice@web") as term:
        await term.expect(b"session terminated: IDLE_TIMEOUT")
        assert await asyncio.wait_for(term.process.wait(), 10) == 255
    await env.settled()


async def test_connection_limit(env):
    env.gateway.config.SSH_GATEWAY_MAX_CONNECTIONS = 1
    await env.permit(1, 1)
    async with Terminal(env, "alice@web") as term:
        await term.expect(b"ready$ ")
        code, _, _ = await env.ssh("alice@web", "id")
        assert code == 255
        assert env.target.commands == []


@pytest.mark.parametrize("cause", ["revoked", "disabled"])
async def test_revocation_disconnects_a_running_command(env, cause):
    grant_id = await env.grant(1, 1, max_uses=None)
    task = asyncio.create_task(env.ssh("alice@web", "hang"))

    async def running():
        return "hang" in env.target.commands

    await env.until(running)
    async with env.factory.begin() as db:
        if cause == "revoked":
            (await db.get(JitGrantModel, grant_id)).status = "revoked"
        else:
            (await db.get(User, 1)).is_active = False
    code, _, err = await asyncio.wait_for(task, 10)
    assert code == 255
    assert ("AUTHORIZATION_REVOKED" if cause == "revoked" else "USER_DISABLED") in err
    await env.settled()


async def test_client_disconnect_releases_everything(env):
    await env.permit(1, 1)
    async with Terminal(env, "alice@web") as term:
        await term.expect(b"ready$ ")
        term.process.kill()
    await env.settled()
    (session,) = await env.rows(SessionModel)
    assert session.close_reason == "CLIENT_DISCONNECTED"
    await env.sealed_cast()


async def test_shutdown_seals_and_releases_active_sessions(env):
    await env.permit(1, 1)
    async with Terminal(env, "alice@web") as term:
        await term.expect(b"ready$ ")
        await env.gateway.stop()
        assert not env.gateway.ready
        assert await asyncio.wait_for(term.process.wait(), 10) == 255
    await env.settled()
    await env.sealed_cast()


# ── 录像 fail-closed ──


async def test_recording_init_failure_refuses_without_consuming(env, monkeypatch):
    grant_id = await env.grant(1, 1)

    async def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(LocalGraphicalRecordingStore, "begin", broken)
    code, _, err = await env.ssh("alice@web", "id")
    assert code == 255 and "recording is unavailable" in err
    assert not env.target.commands
    assert await used(env, grant_id) == (0, "active")
    assert await env.events("session.recording.failed")
    await env.settled()


async def test_recording_write_failure_terminates_and_withholds_output(env, monkeypatch):
    await env.permit(1, 1)
    original = LocalGraphicalRecordingStore.write

    async def broken(self, handle, data):
        if b"ran:" in data:
            raise OSError("disk full")
        await original(self, handle, data)

    monkeypatch.setattr(LocalGraphicalRecordingStore, "write", broken)
    code, out, err = await env.ssh("alice@web", "secret-report")
    assert code == 255 and b"ran:" not in out and "RECORDING_WRITE_FAILED" in err
    (recording,) = await env.rows(SessionRecording)
    assert recording.status == "failed"
    (session,) = await env.rows(SessionModel)
    assert session.failure_reason == "RECORDING_WRITE_FAILED"
    await env.settled()


# ── scp / sftp ──


async def test_file_transfer_requires_sftp_permission(env):
    await env.permit(1, 1)
    source = env.tmp / "payload"
    source.write_bytes(b"data")
    for legacy in (False, True):
        code, _, err = await env.scp("alice@web", str(source), ":/copied", legacy=legacy)
        assert code != 0 and "sftp:read" in err
    assert not (env.target.root / "copied").exists()


@pytest.mark.parametrize("legacy", [False, True], ids=["sftp", "scp-O"])
async def test_scp_round_trip_is_audited(env, legacy):
    await env.role(1)
    await env.permit(1, 1)
    if legacy:
        # 执行前命令策略把远端 scp 视为高危，默认拒绝；要显式放行。
        code, _, err = await env.scp("alice@web", ":/etc/hosts", str(env.tmp / "no"), legacy=True)
        assert code != 0 and "[JanusGate]" in err
        await env.add(
            CommandGroupModel(id="s", tenant_id="default", name="scp", patterns_json='["scp"]'),
            CommandFilterAclModel(
                id="allow-scp", tenant_id="default", name="allow scp", action="accept",
                command_group_ids_json='["s"]',
            ),
        )
    payload = os.urandom(300_000)
    source, fetched = env.tmp / "payload", env.tmp / "fetched"
    source.write_bytes(payload)
    remote = "/copied"
    code, _, err = await env.scp("alice@web", str(source), ":" + remote, legacy=legacy)
    assert code == 0, err
    assert (env.target.root / "copied").read_bytes() == payload
    code, _, err = await env.scp("alice@web", ":" + remote, str(fetched), legacy=legacy)
    assert code == 0, err
    assert fetched.read_bytes() == payload
    events = [e.event_metadata for e in await env.events("session.file_transfer")]
    done = {e["direction"]: e for e in events if e["status"] == "success"}
    assert set(done) == {"upload", "download"}
    assert {e["protocol"] for e in done.values()} == {"scp" if legacy else "sftp"}
    if not legacy:
        import hashlib

        digest = hashlib.sha256(payload).hexdigest()
        assert {e["sha256"] for e in done.values()} == {digest}
    assert len(await env.events("session.recording.sealed")) == (3 if legacy else 2)
    await env.chain_ok()
    await env.settled()


async def test_sftp_size_limit_is_enforced(env, monkeypatch):
    await env.role(1)
    await env.permit(1, 1)
    monkeypatch.setattr(settings, "SFTP_MAX_TRANSFER_BYTES", 1024)
    source = env.tmp / "large"
    source.write_bytes(b"x" * 5000)
    code, _, err = await env.scp("alice@web", str(source), ":/big")
    assert code != 0, err
    target = env.target.root / "big"
    assert not target.exists() or target.stat().st_size < 5000
    events = [e.event_metadata for e in await env.events("session.file_transfer")]
    assert events and all(e["status"] == "failed" for e in events), events
    await env.settled()


async def test_sftp_mutations_are_recorded(env):
    await env.role(1)
    await env.permit(1, 1)
    async with await asyncssh.connect(
        "127.0.0.1", env.gateway.port, username="alice@web", password=PASSWORD,
        known_hosts=None, client_keys=None, agent_path=None, config=None,
    ) as conn:
        async with conn.start_sftp_client() as client:
            await client.mkdir("/dir")
            async with client.open("/dir/a", "w") as handle:
                await handle.write("hello")
            await client.rename("/dir/a", "/dir/b")
            assert "b" in await client.listdir("/dir")
            assert (await client.stat("/dir/b")).size == 5
            await client.remove("/dir/b")
            await client.rmdir("/dir")
            for forbidden in (client.symlink("/x", "/y"), client.statvfs("/")):
                with pytest.raises(asyncssh.SFTPError):
                    await forbidden
        # 一条连接只承载一条受治理会话。
        with pytest.raises(asyncssh.ProcessError):
            await conn.run("id", check=True)
    await env.settled()
    commands = [c.command for c in await env.rows(SessionCommandEvent)]
    for expected in ("sftp mkdir /dir", "sftp delete /dir/b", "sftp rmdir /dir"):
        assert expected in commands
    await env.sealed_cast()


def test_sftp_proxy_never_touches_the_gateway_filesystem():
    """基类方法默认读写网关本机文件；新增的上游方法必须在代理里显式处理。"""

    inherited = {
        name
        for name, member in inspect.getmembers(asyncssh.SFTPServer, inspect.isfunction)
        if not name.startswith("_") and name not in GovernedSFTPServer.__dict__
        # 两者只做属性格式转换，不访问文件系统。
        and name not in {"format_longname", "convert_attrs"}
    }
    assert inherited == set()


# ── scp 命令分类 ──


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("scp -t /tmp/x", ("upload", "/tmp/x")),
        ('scp -t "/tmp/x"', ("upload", "/tmp/x")),
        ("scp -t '/tmp/a b;c'", ("upload", "/tmp/a b;c")),
        ("scp  -t   /tmp/x", ("upload", "/tmp/x")),
        ("scp -rt /tmp/x", ("upload", "/tmp/x")),
        ("scp -tp /tmp/x", ("upload", "/tmp/x")),
        ("scp -pf /tmp/x", ("download", "/tmp/x")),
        ("scp -fp /tmp/x", ("download", "/tmp/x")),
        ("scp -t /tmp/x  ", ("upload", "/tmp/x")),
        ("scp -t /tmp/x#comment", ("upload", "/tmp/x#comment")),
        ("/usr/bin/scp -t /tmp/x", ("upload", "/tmp/x")),
        ("./scp -f /tmp/x", ("download", "/tmp/x")),
        ("scp -v -r -p -d -t -- -x", ("upload", "-x")),
        ("scp -f /var/log/*.log", ("download", "/var/log/*.log")),
        ("uname -a", None),
        ("cat 'unterminated", None),
        ("echo scp -t /tmp/x", None),
        ("scpx -t /tmp/x", None),
    ],
)
def test_scp_command_classification(command, expected):
    assert scp_transfer(command) == expected


@pytest.mark.parametrize(
    "command",
    [
        "scp", "scp /etc/passwd host:/tmp", "scp -t", "scp -t ''", "scp -r /tmp/x",
        "scp -t -f /tmp/x", "scp -tf /tmp/x", "scp -tt /tmp/x", "scp -S sh -t /tmp/x",
        "scp -t /tmp/x /tmp/y", "scp -t /tmp/x #comment", "scp -t #x",
        "scp -t /tmp/x;id", "scp -t /tmp/x && id", "scp -t /tmp/x | sh", "scp -t /tmp/x >/tmp/y",
        "scp -t $(id)", 'scp -t "`id`"', "scp -t /tmp/x\nid", "scp;id", "scp${IFS}-t /tmp/x",
        'scp -t "/tmp/x', '"scp" -t \'/tmp/x', "/usr/bin/scp -t /tmp/x\\",
    ],
)
def test_nonstandard_scp_is_refused_not_downgraded(command):
    with pytest.raises(SessionRefusedError, match="Unsupported scp"):
        scp_transfer(command)


@pytest.mark.parametrize(
    "command",
    [
        # 赋值前缀
        "FOO=1 scp -t /tmp/x", "FOO=1 BAR=2 scp -t /tmp/x", "A=1 exec scp -t /tmp/x",
        # 包装命令
        "exec scp -t /tmp/x", "exec -a foo scp -t /tmp/x", "command scp -t /tmp/x",
        "command -p scp -t /tmp/x", "env scp -t /tmp/x", "env -i scp -t /tmp/x",
        "/usr/bin/env scp -t /tmp/x", "env -S 'scp -t /tmp/x'", "nice scp -t /tmp/x",
        "nohup scp -t /tmp/x", "timeout 5 scp -t /tmp/x", "setsid scp -t /tmp/x",
        "stdbuf -o0 scp -t /tmp/x", "busybox scp -t /tmp/x", "echo x | xargs scp -t",
        "find /tmp -exec scp -t {} +", ">/tmp/o scp -t /tmp/x", "! scp -t /tmp/x",
        "if true; then scp -t /tmp/x; fi", "f(){ scp -t /tmp/x; }; f",
        # 展开与分组
        "/usr/bin/sc? -t /tmp/x", "/usr/bin/sc* -t /tmp/x", "{scp,-t,/tmp/x}",
        "sc{p,} -t /tmp/x", "env /usr/bin/sc? -t /tmp/x", "$'scp' -t /tmp/x",
        "$'\\x73cp' -t /tmp/x", "(scp -t /tmp/x)", "{ scp -t /tmp/x; }", "echo $(scp -f /etc/hosts)",
        "x=scp; $x -t /tmp/x", "$(which scp) -t /tmp/x",
        # 解释器
        "sh -c 'scp -t /tmp/x'", 'bash -c "scp -t /tmp/x"', "bash -lc 'true;scp -t /tmp/x'",
        "eval scp -t /tmp/x", "eval 'scp -t /tmp/x'", """sh -c "sh -c 'scp -t /tmp/x'" """,
        "echo 'scp -t /tmp/x' | sh", "python3 -c 'import os; os.system(\"scp -t /tmp/x\")'",
        # 解析失败
        "(scp -t /tmp/x", "/usr/bin/sc? -t '/tmp/x",
    ],
)
def test_indirect_scp_is_refused_not_downgraded(command):
    with pytest.raises(SessionRefusedError, match="Unsupported scp"):
        scp_transfer(command)


@pytest.mark.parametrize(
    "command",
    [
        "which scp", "grep scp /etc/services", "ls /usr/bin/sc*", "env FOO=1 uname -a",
        "nohup ls * &", "timeout 5 tar cf a.tar src/{a,b}", "sh -c 'echo scp'",
        "find /tmp -name scp", "[ -f /tmp/x ]", '"$EDITOR" notes.txt',
    ],
)
def test_commands_that_do_not_run_scp_stay_plain_exec(command):
    assert scp_transfer(command) is None


async def allow_scp_commands(env):
    await env.add(
        CommandGroupModel(id="s", tenant_id="default", name="scp", patterns_json='["scp"]'),
        CommandFilterAclModel(
            id="allow-scp", tenant_id="default", name="allow scp", action="accept",
            command_group_ids_json='["s"]',
        ),
    )


@pytest.mark.parametrize(
    "command",
    [
        "scp -t /tmp/x", 'scp -t "/tmp/x"', "scp  -t /tmp/x", "scp -rt /tmp/x",
        "scp -pf /tmp/x", "scp -t /tmp/x  ", "scp -t /tmp/x#comment", "/usr/bin/scp -t /tmp/x",
        'scp -t "/tmp/x', "scp -t /tmp/x;id", "scp /etc/passwd /tmp/x",
    ],
)
async def test_scp_variants_cannot_bypass_sftp_permission(env, command):
    await env.permit(1, 1)
    await allow_scp_commands(env)  # 命令策略放行时，仍然要过 sftp 权限
    code, _, err = await env.ssh("alice@web", command, input=b"C0644 1 x\nx\0")
    assert code == 255, err
    assert "sftp:read" in err or "Unsupported scp" in err
    assert not env.target.commands and not await env.rows(SessionModel)


@pytest.mark.parametrize("command", ['scp -t "/tmp/x', "scp -t /tmp/x;id", "scp -r /tmp/x"])
async def test_nonstandard_scp_is_refused_even_with_sftp_permission(env, command):
    await env.role(1)
    await env.permit(1, 1)
    await allow_scp_commands(env)
    code, _, err = await env.ssh("alice@web", command)
    assert code == 255 and "Unsupported scp" in err
    assert not env.target.commands and not await env.rows(SessionModel)


@pytest.mark.parametrize(
    "command",
    ["FOO=1 scp -t /tmp/x", "env scp -t /tmp/x", "sh -c 'scp -t /tmp/x'", "(scp -t /tmp/x)"],
)
async def test_wrapped_scp_never_reaches_target(env, command):
    await env.permit(1, 1)
    await allow_scp_commands(env)
    code, _, err = await env.ssh("alice@web", command, input=b"C0644 1 x\nx\0")
    assert code == 255 and "Unsupported scp" in err
    assert not env.target.commands and not await env.rows(SessionModel)


# ── 端口转发 ──


async def test_tcp_and_unix_forwarding_are_refused(env):
    await env.permit(1, 1)
    reached = []
    probe = await asyncio.start_server(lambda r, w: reached.append(w), "127.0.0.1", 0)
    port = probe.sockets[0].getsockname()[1]
    try:
        async with await asyncssh.connect(
            "127.0.0.1", env.gateway.port, username="alice@web", password=PASSWORD,
            known_hosts=None, client_keys=None, agent_path=None, config=None,
        ) as conn:
            with pytest.raises(asyncssh.ChannelOpenError):
                await conn.open_connection("127.0.0.1", port)
            with pytest.raises(asyncssh.ChannelListenError):
                await conn.forward_remote_port("127.0.0.1", 0, "127.0.0.1", port)
            with pytest.raises(asyncssh.ChannelOpenError):
                await conn.open_unix_connection("/tmp/jg-none.sock")
            with pytest.raises(asyncssh.ChannelListenError):
                await conn.forward_remote_path("/tmp/jg-none.sock", "/tmp/jg-none2.sock")
    finally:
        probe.close()
    assert not reached


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_openssh_local_and_remote_forwarding_are_refused(env):
    await env.permit(1, 1)
    reached = []
    probe = await asyncio.start_server(lambda r, w: reached.append(w), "127.0.0.1", 0)
    destination = f"127.0.0.1:{probe.sockets[0].getsockname()[1]}"
    try:
        remote = free_port()
        code, _, err = await env.ssh(
            "alice@web",
            flags=("-N", "-o", "ExitOnForwardFailure=yes", "-R", f"{remote}:{destination}"),
        )
        assert code == 255 and "remote port forwarding failed" in err
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", remote)

        local = free_port()
        argv, environment = env.options()
        client = await asyncio.create_subprocess_exec(
            SSH, *argv, "-N", "-L", f"{local}:{destination}", "-p", str(env.port),
            "-l", "alice@web", "127.0.0.1", env=environment, start_new_session=True,
            stdin=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(10):
                while True:
                    try:
                        reader, writer = await asyncio.open_connection("127.0.0.1", local)
                        break
                    except OSError:
                        await asyncio.sleep(0.05)
                assert await reader.read() == b""  # 网关拒开通道，客户端立即断开
                writer.close()
        finally:
            client.kill()
            _, stderr = await client.communicate()
        assert b"open failed" in stderr
    finally:
        probe.close()
    assert not reached


# ── keyboard-interactive 应答个数 ──


@pytest.mark.parametrize("responses", [[], ["a", "b"]], ids=["none", "two"])
async def test_abnormal_kbdint_response_counts_as_a_failure(env, monkeypatch, responses):
    monkeypatch.setattr(login_rate_limit, "_now", lambda: 1_000_000.0)
    conn = Mock()
    conn.get_extra_info.side_effect = lambda name, default=None: (
        ("127.0.0.1", 1234) if name == "peername" else "SSH-2.0-test"
    )
    server = _Connection(env.gateway)
    server.conn = conn
    server.begin_auth("alice@web")

    for attempt in range(1, 4):
        assert await server.validate_kbdint_response("alice@web", responses) is False
        assert server.failures == attempt
    await asyncio.sleep(0)
    conn.disconnect.assert_called_once()
    assert await env.redis.get(login_rate_limit.username_rate_key("alice")) == "3"
    assert await env.redis.get(login_rate_limit.ip_rate_key("127.0.0.1")) == "3"
    assert len(await env.events("auth.login.failed")) == 3
    await env.chain_ok()


async def test_abnormal_kbdint_response_over_the_wire(env):
    class Client(asyncssh.SSHClient):
        def kbdint_auth_requested(self):
            return ""

        def kbdint_challenge_received(self, name, instructions, lang, prompts):
            return []

    with pytest.raises(asyncssh.PermissionDenied):
        await asyncssh.connect(
            "127.0.0.1", env.gateway.port, username="alice@web", client_factory=Client,
            preferred_auth="keyboard-interactive", known_hosts=None, client_keys=None,
            agent_path=None, config=None,
        )
    # 客户端每次被拒后重试，计满上限即被断开。
    assert len(await env.events("auth.login.failed")) == 3


# ── SFTP 属性与读取 ──


async def test_sftp_fsetstat_is_audited(env):
    await env.role(1)
    await env.permit(1, 1)
    async with await asyncssh.connect(
        "127.0.0.1", env.gateway.port, username="alice@web", password=PASSWORD,
        known_hosts=None, client_keys=None, agent_path=None, config=None,
    ) as conn, conn.start_sftp_client() as client, client.open("/f", "w") as handle:
        await handle.write("hello")
        await handle.chmod(0o600)
    await env.settled()
    (event,) = [
        e.event_metadata
        for e in await env.events("session.file_transfer")
        if e.event_metadata["direction"] == "fsetstat"
    ]
    assert (event["remote_path"], event["attrs"]) == ("/f", "permissions=0o600")
    commands = [c.command for c in await env.rows(SessionCommandEvent)]
    assert "sftp fsetstat /f permissions=0o600" in commands


async def test_sftp_read_is_capped_to_one_chunk(monkeypatch):
    monkeypatch.setattr(settings, "SFTP_TRANSFER_CHUNK_BYTES", 1024)
    server = GovernedSFTPServer(
        Mock(), {"permissions": ["sftp:read"]}, Mock(ended=False), Mock()
    )
    upstream = Mock(read=AsyncMock(return_value=b"x" * 1024))
    handle = _Handle("/f", upstream, writing=False)
    server._handles[id(handle)] = handle
    assert await server.read(handle, 0, 2**32 - 1) == b"x" * 1024
    upstream.read.assert_awaited_once_with(1024, 0)


async def test_downloads_survive_short_reads(env, monkeypatch):
    await env.role(1)
    await env.permit(1, 1)
    monkeypatch.setattr(settings, "SFTP_TRANSFER_CHUNK_BYTES", 1000)
    payload = os.urandom(100_000)
    (env.target.root / "data").write_bytes(payload)
    fetched = env.tmp / "fetched"
    code, _, err = await env.scp("alice@web", ":/data", str(fetched))
    assert code == 0, err
    assert fetched.read_bytes() == payload
    await env.settled()


# ── 配置与装配 ──


def test_production_requires_a_persistent_host_key(tmp_path):
    base = {"SSH_GATEWAY_ENABLED": True}
    with pytest.raises(ValidationError, match="SSH_GATEWAY_HOST_KEY_PATH"):
        _production(**base)
    assert _production(**base, SERVICE_ROLE="control_plane", REDIS_URL="redis://r:6379/0")
    assert _production(**base, SSH_GATEWAY_HOST_KEY_PATH="/etc/janusgate/ssh/host_key")
    assert settings.SSH_GATEWAY_ENABLED is False
    key = tmp_path / "host_key"
    asyncssh.generate_private_key("ssh-ed25519").write_private_key(str(key))
    config = Settings(SSH_GATEWAY_HOST_KEY_PATH=str(key))
    assert load_host_key(config).get_algorithm() == "ssh-ed25519"
    with pytest.raises(RuntimeError, match="cannot be loaded"):
        load_host_key(Settings(SSH_GATEWAY_HOST_KEY_PATH=str(tmp_path / "missing")))
    assert load_host_key(Settings(SSH_GATEWAY_HOST_KEY_PATH="")).get_algorithm()


async def test_app_lifespan_runs_the_listener_and_reports_readiness(monkeypatch, audit_db):
    from app import main

    async def ok():
        return True

    monkeypatch.setattr(main, "_database_ready", ok)
    monkeypatch.setattr(main, "_redis_ready", ok)
    monkeypatch.setattr(main, "engine", Mock(dispose=ok))
    assert main.create_app(Settings()).state.ssh_gateway is None
    control = Settings(
        SERVICE_ROLE="control_plane", SSH_GATEWAY_ENABLED=True,
        REDIS_URL="redis://127.0.0.1:1/0",
    )
    assert main.create_app(control).state.ssh_gateway is None

    app = main.create_app(
        Settings(SSH_GATEWAY_ENABLED=True, SSH_GATEWAY_HOST="127.0.0.1", SSH_GATEWAY_PORT=0)
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        app.state.gateway.reaper.factory = audit_db
        assert (await client.get("/health/ready")).status_code == 503
        async with app.router.lifespan_context(app):
            port = app.state.ssh_gateway.port
            response = await client.get("/health/ready")
            assert response.json()["checks"]["ssh_gateway"] == "ok"
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            assert (await reader.readline()).startswith(b"SSH-2.0-")
            writer.close()
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)
