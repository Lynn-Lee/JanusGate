"""F2-01..08. Run against the unmodified login shells in the CI OpenSSH target."""

import asyncio
import hashlib
import json
import os
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic

import pytest
from sqlalchemy import select

from app.api.sessions import routes, terminal
from app.api.sessions.service import InMemoryConnectionTokenStore
from app.connectors.host_key_trust import HostKeyTrustStore
from app.connectors.session_runtime import (
    ConnectorRuntimeScheduler,
    ConnectorSessionRuntime,
    build_production_session_resolver,
)
from app.connectors.ssh_hostkey import scan_host_key
from app.core.config import settings
from app.main import app
from app.models.asset import Asset, Platform
from app.models.audit import AuditEventModel
from app.models.session import SessionModel
from app.models.session_recording import SessionCommandEvent, SessionRecording
from tests.w4_grant_support import flow as flow

pytestmark = pytest.mark.real_targets


class Shell:
    """Drive ASGI on the connector event loop, including the actual ticket and WS routes."""

    def __init__(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.events = []

    async def emit(self, event):
        self.events.append(event)

    async def send(self, data):
        if isinstance(data, dict):
            await self.incoming.put({"type": "websocket.receive", "text": json.dumps(data)})
        else:
            await self.incoming.put({"type": "websocket.receive", "bytes": data})

    async def until(self, expected):
        output = b""
        async with asyncio.timeout(8):
            # Bash toggles bracketed paste between the submitted line and output.
            while expected not in output.replace(b"\x1b[?2004l\r", b""):
                message = await self.outgoing.get()
                assert message["type"] == "websocket.send", message.get("code")
                output += message["bytes"]
        return output

    @asynccontextmanager
    async def attach(self, flow, sid):
        path = f"sessions/{sid}"
        ticket = (await flow.client.post(path + "/ws-ticket")).json()
        assert ticket["terminal_mode"] == "raw_pty"
        scope = {
            "type": "websocket",
            "path": f"/api/v1/{path}/terminal/ws",
            "scheme": "ws",
            "headers": [],
            "query_string": b"",
            "client": ("127.0.0.1", 12345),
            "server": ("test", 80),
            "subprotocols": [],
        }
        await self.incoming.put({"type": "websocket.connect"})
        await self.send({"type": "auth", "ticket": ticket["ws_ticket"]})
        task = asyncio.create_task(app(scope, self.incoming.get, self.outgoing.put))
        try:
            assert (await asyncio.wait_for(self.outgoing.get(), 5))["type"] == "websocket.accept"
            ready = await asyncio.wait_for(self.outgoing.get(), 5)
            assert json.loads(ready["text"]) == {"type": "ready", "terminal_mode": "raw_pty", "grant_expires_at": (await flow.client.get(path)).json()["grant_expires_at"], "idle_timeout_seconds": 1800}
            yield self
        finally:
            await self.send({"type": "close"})
            await asyncio.wait_for(task, 8)


@pytest.fixture
async def target(flow, monkeypatch, tmp_path):
    host = os.getenv("JANUSGATE_REAL_SSH_HOST", "127.0.0.1")
    port = int(os.getenv("JANUSGATE_REAL_SSH_PORT", "8222"))
    key = await scan_host_key(host, port)
    assert key.public_key.split()[:2] == os.environ["JANUSGATE_REAL_SSH_HOST_KEY"].split()[:2]
    trust = HostKeyTrustStore(flow.factory)
    await trust.approve_presented(
        tenant_id="t",
        asset_id="1",
        host=host,
        port=port,
        public_key=key.public_key,
        fingerprint=key.fingerprint,
    )
    shell = Shell()
    runtime = ConnectorSessionRuntime(
        build_production_session_resolver(session_factory=flow.factory),
        command_sink=shell,
        session_factory=flow.factory,
    )
    monkeypatch.setattr(
        routes._session_gateway_service, "connector_scheduler", ConnectorRuntimeScheduler(runtime)
    )
    monkeypatch.setattr(terminal, "tickets", InMemoryConnectionTokenStore())
    monkeypatch.setattr(settings, "GRAPHICAL_RECORDING_ROOT", str(tmp_path))

    async def connect(user="jgtqa-bash", *, bad=False, unreachable=False):
        async with flow.factory.begin() as db:
            db.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
            await db.flush()
            db.add(Asset(id=1, name="QA", tenant_id="t", platform_id=1, address=host, port=port))
        flow.as_user("admin", "accounts:write")
        secret = {"private_key": Path(os.environ["JANUSGATE_REAL_SSH_KEY"]).read_text()}
        if bad or user == "jgtqa-sh":
            secret = {
                "password": "wrong-qa-password" if bad else os.environ["JANUSGATE_CI_SSH_PASSWORD"]
            }
        account = await flow.client.post(
            "accounts/",
            json={
                "asset_id": 1,
                "username": user,
                "credential_source": "inline",
                **secret,
            },
        )
        assert account.status_code == 201
        await flow.approve(1, asset="1", account=str(account.json()["id"]))
        with socket.socket() as unused:
            if unreachable:
                unused.bind(("127.0.0.1", 0))
                async with flow.factory.begin() as db:
                    asset = await db.get(Asset, 1)
                    asset.address, asset.port = unused.getsockname()
            start = monotonic()
            result = await flow.connect()
            assert monotonic() - start <= 15
        if bad or unreachable:
            assert result.status_code == 502
            reason = result.json()["detail"]
            assert reason in (
                {"SSH_AUTH_FAILED"} if bad else {"SSH_CONNECT_FAILED", "SSH_CONNECT_TIMEOUT"}
            )
            async with flow.factory() as db:
                session = await db.scalar(select(SessionModel))
                assert (session.status, session.failure_reason) == ("failed", reason)
            assert (await flow.grant()).used_count == 0
            assert not runtime.active_ids()
            return result
        assert result.status_code == 201
        data = result.json()
        assert data["status"] == "active" and data["terminal_mode"] == "raw_pty"
        return data["id"]

    yield connect, shell, runtime
    for identifier in runtime.active_ids():
        await runtime.close(identifier)


async def commands(flow):
    async with flow.factory() as db:
        return list(
            await db.scalars(select(SessionCommandEvent).order_by(SessionCommandEvent.sequence))
        )


@pytest.mark.parametrize("case", ["01-bash", "02-dash", "03-motd", "04-color"])
async def test_standard_shell(flow, target, case):
    connect, shell, runtime = target
    dash = case == "02-dash"
    sid = await connect("jgtqa-sh" if dash else "jgtqa-bash")
    async with shell.attach(flow, sid):
        banner = await shell.until(b"$ ")
        if case == "03-motd":
            assert b"JanusGate MOTD\r\nStandard shell" in banner
        if case == "04-color":
            assert b"\x1b[" in banner and b"jgtqa-bash" in banner
        await shell.send(b"echo w4-ok\r")
        await shell.until(b"\r\nw4-ok\r\n")
    events = await commands(flow)
    assert [e.command for e in events] == ["echo w4-ok"]
    assert "w4-ok" in events[0].output_excerpt and "MOTD" not in events[0].output_excerpt
    await flow.close(sid)
    assert not runtime.active_ids()


async def test_05_command_output_attribution_sequence(flow, target):
    connect, shell, _ = target
    sid = await connect()
    lines = [("pwd", "/home/jgtqa-bash"), ("id -un", "jgtqa-bash"), (r"printf 'a\nb\n'", "a\r\nb")]
    async with shell.attach(flow, sid):
        await shell.until(b"$ ")
        for command, output in lines:
            await shell.send(command.encode() + b"\r")
            await shell.until(b"\r\n" + output.encode() + b"\r\n")
    events = await commands(flow)
    assert [(e.sequence, e.command) for e in events] == [
        (i, line[0]) for i, line in enumerate(lines, 1)
    ]
    for event, (_, expected) in zip(events, lines, strict=True):
        assert expected in event.output_excerpt
    await flow.close(sid)


async def test_06_raw_pty_and_release(flow, target):
    connect, shell, runtime = target
    sid = await connect()
    async with shell.attach(flow, sid):
        await shell.until(b"$ ")
        await shell.send({"type": "resize", "cols": 113, "rows": 37})
        await shell.send(b"stty size\r")
        await shell.until(b"37 113")
        await shell.send(b"echo /etc/debian_ver\t\r")
        await shell.until(b"\r\n/etc/debian_version")
        chinese = "中文".encode()
        await shell.send(b"echo " + chinese[:1])
        await shell.send(chinese[1:] + b"\r")
        await shell.until(b"\r\n" + chinese + b"\r\n")
        await shell.send(b"sleep 30\r")
        await shell.until(b"sleep 30")
        await shell.send(b"\x03")
        await shell.until(b"$ ")
        await shell.send(b"vi -Nu NONE\r")
        await shell.until(b"\x1b[?1049h")
        await shell.send(b"\x1b:q!\r")
        await shell.until(b"\x1b[?1049l")
        await shell.send(b"top\r")
        await shell.until(b"Tasks:")
        await shell.send(b"q")
        await shell.until(b"$ ")
        await shell.send(b"sudo -k id -u\r")
        await shell.until(b"password for jgtqa-bash:")
        password = os.environ["JANUSGATE_CI_SSH_PASSWORD"].encode()
        await shell.send(password + b"\r")
        await shell.until(b"\r\n0\r\n")
    await flow.close(sid)
    assert not runtime.active_ids()
    async with flow.factory() as db:
        rec = await db.scalar(select(SessionRecording))
        digest = await db.scalar(
            select(AuditEventModel).filter_by(event_type="session.recording.sealed")
        )
        cast = await flow.client.get(f"session-recordings/{rec.id}/cast")
        assert cast.status_code == 200
        assert (
            hashlib.sha256(cast.content).hexdigest()
            == rec.content_sha256
            == digest.event_metadata["content_sha256"]
        )
        frames = [json.loads(line) for line in cast.content.splitlines()]
        assert frames[0]["version"] == 2 and any(f[1:] == ["r", "113x37"] for f in frames[1:])
        assert "\x1b[?1049h" in "".join(f[2] for f in frames[1:])
        assert password not in cast.content
        assert all(password.decode() not in e.command for e in await commands(flow))


async def test_07_unreachable_host_bounded_failure(target):
    await target[0](unreachable=True)


async def test_08_auth_failure_bounded_and_redacted(target, caplog):
    result = await target[0](bad=True)
    assert "wrong-qa-password" not in result.text + caplog.text
