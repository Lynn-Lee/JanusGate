"""Integrity and fail-closed checks on the real terminal WS and cast routes."""

import asyncio
import hashlib
import json
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.api.audits.chain_verification import verify_tenant_chain
from app.api.sessions import routes
from app.connectors.session_runtime import ConnectorRuntimeScheduler
from app.connectors.ssh_channel import SshChannelError
from app.core.config import settings
from app.graphical.recording import LocalGraphicalRecordingStore
from app.models.audit import AuditEventModel
from app.models.session import SessionModel
from app.models.session_recording import SessionCommandEvent, SessionRecording
from tests.test_wave2b import SESSION
from tests.test_wave2b import client as client


@pytest.fixture
async def pty(client, audit_db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "GRAPHICAL_RECORDING_ROOT", str(tmp_path))
    async with audit_db.begin() as db:
        s = await db.get(SessionModel, "s1")
        s.connector_session_id = "test-pty"
    frames = asyncio.Queue()

    async def write(data):
        await frames.put(data + b"\n\x1b[2J\xe4")
        await frames.put(b"\xb8\xad")

    channel = AsyncMock()
    channel.read_output.side_effect = frames.get
    channel.write_stdin.side_effect = write
    scheduler = Mock(spec=ConnectorRuntimeScheduler)
    scheduler.terminal_channel.return_value = channel
    monkeypatch.setattr(routes._session_gateway_service, "connector_scheduler", scheduler)
    c, _ = client
    ticket = c.post(SESSION + "/ws-ticket").json()
    assert ticket["terminal_mode"] == "raw_pty"
    return c, ticket["ws_ticket"], scheduler


@pytest.mark.parametrize("failure", ["begin", "write", "finalize"])
async def test_recording_failure_releases_terminal(pty, audit_db, monkeypatch, failure, caplog):
    c, url, scheduler = pty
    original = LocalGraphicalRecordingStore.write

    async def broken(self, *args, **kwargs):
        if failure == "write" and args[1].startswith(b"{"):
            return await original(self, *args, **kwargs)
        raise OSError("disk full")

    monkeypatch.setattr(LocalGraphicalRecordingStore, failure, broken)
    with c.websocket_connect(SESSION + "/terminal/ws") as ws:
        ws.send_json({"type": "auth", "ticket": url})
        if failure != "begin":
            assert ws.receive_json()["type"] == "ready"
            ws.send_bytes(b"status\r")
            if failure == "finalize":
                ws.receive_bytes()
                ws.receive_bytes()
                ws.send_json({"type": "close"})
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_bytes()
                assert closed.value.code == 1011
            else:
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_bytes()
                assert closed.value.code == 1011
        else:
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()
    scheduler.release.assert_awaited_once_with("test-pty")
    async with audit_db() as db:
        s = await db.get(SessionModel, "s1")
        assert s.status == "closed" and s.failure_reason == "RECORDING_WRITE_FAILED"
        assert (await db.scalar(select(SessionRecording))).status == "failed"
    assert c.post(SESSION + "/ws-ticket").status_code == 409
    assert "closing session after terminal stream or recording failure: OSError" in caplog.text
    assert "disk full" not in caplog.text


@pytest.mark.parametrize("tamper", ["bytes", "command", "digest"])
async def test_cast_integrity_and_chain(pty, audit_db, tmp_path, tamper):
    c, url, _ = pty
    with c.websocket_connect(SESSION + "/terminal/ws") as ws:
        ws.send_json({"type": "auth", "ticket": url})
        assert ws.receive_json()["terminal_mode"] == "raw_pty"
        ws.send_bytes(b"date\r")
        assert ws.receive_bytes() + ws.receive_bytes() == "date\r\n\x1b[2J中".encode()
        ws.send_json({"type": "close"})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_bytes()
    async with audit_db.begin() as db:
        rec = await db.scalar(select(SessionRecording))
        url = f"/api/v1/session-recordings/{rec.id}/cast"
        response = c.get(url)
        assert response.status_code == 200
        assert hashlib.sha256(response.content).hexdigest() == rec.content_sha256
        assert json.loads(response.content.splitlines()[-1])[2] == "中"
        assert (await verify_tenant_chain(db, tenant_id="t")).ok
        if tamper == "bytes":
            next(tmp_path.rglob("*.cast")).write_bytes(b"changed")
        elif tamper == "command":
            (await db.scalar(select(SessionCommandEvent))).command = "changed"
        else:
            event = await db.scalar(
                select(AuditEventModel).filter_by(event_type="session.recording.sealed")
            )
            event.event_metadata = {**event.event_metadata, "content_sha256": "not-the-digest"}
            await db.flush()
            assert not (await verify_tenant_chain(db, tenant_id="t")).ok
    assert c.get(url).status_code == 409


async def test_idle_keepalive_and_timeout(pty, audit_db, monkeypatch):
    from app.api.sessions import timing
    c, url, scheduler = pty
    now = [100.0]
    monkeypatch.setattr(timing, "monotonic", lambda: now[0])
    with c.websocket_connect(SESSION + "/terminal/ws") as ws:
        ws.send_json({"type":"auth", "ticket":url})
        assert ws.receive_json()["idle_timeout_seconds"] == 1800
        now[0] += 1710
        ws.send_json({"type":"ping","ts":1})
        assert ws.receive_json()["type"] == "pong"
        assert ws.receive_json() == {"type":"idle_warning","remaining_seconds":90}
        ws.send_json({"type":"keepalive"})
        ws.send_json({"type":"ping","ts":2})
        assert ws.receive_json()["ts"] == 2
        now[0] += 1710
        assert ws.receive_json()["type"] == "idle_warning"
        now[0] += 91
        assert ws.receive_json()["reason"] == "IDLE_TIMEOUT"
        scheduler.terminal_channel.return_value.write_stdin.assert_not_awaited()
    async with audit_db() as db:
        assert (await db.get(SessionModel, "s1")).close_reason == "IDLE_TIMEOUT"


async def test_controlled_terminal_checks_complete_lines_before_forwarding(pty, audit_db):
    c, _, scheduler = pty
    async with audit_db.begin() as db:
        (await db.get(SessionModel, "s1")).terminal_mode = "line_buffered"
    ticket = c.post(SESSION + "/ws-ticket").json()
    assert ticket["terminal_mode"] == "line_buffered"
    channel = scheduler.terminal_channel.return_value
    channel.run_command.side_effect = SshChannelError("SSH_COMMAND_DENIED", "blocked")
    with c.websocket_connect(SESSION + "/terminal/ws") as ws:
        ws.send_json({"type": "auth", "ticket": ticket["ws_ticket"]})
        assert ws.receive_json() == {"type": "ready", "terminal_mode": "line_buffered", "grant_expires_at": None, "idle_timeout_seconds": 1800}
        ws.send_bytes(b"blocked")
        assert ws.receive_bytes() == b"blocked"
        channel.run_command.assert_not_awaited()
        ws.send_bytes(b"\r")
        assert b"[denied]" in ws.receive_bytes()
        channel.run_command.assert_awaited_once_with("blocked")
        channel.write_stdin.assert_not_awaited()
        ws.send_json({"type": "close"})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    async with audit_db() as db:
        assert (await db.scalar(select(SessionCommandEvent))).command == "[denied]"

async def test_grant_expired_termination(pty, audit_db):
    from datetime import UTC, datetime, timedelta

    from app.models.workflow import JitGrantModel

    c, _, _ = pty
    async with audit_db.begin() as db:
        (await db.get(SessionModel, "s1")).jit_grant_id = "grant"
        db.add(JitGrantModel(id="grant", tenant_id="t", subject_id="1",
            workflow_request_id="req", asset_id="11", account_id="dev", protocol="ssh",
            action="session.connect", max_session_ttl_seconds=900,
            expires_at=datetime.now(UTC) + timedelta(minutes=10)))
    ticket = c.post(SESSION + "/ws-ticket").json()
    with c.websocket_connect(SESSION + "/terminal/ws") as ws:
        ws.send_json({"type": "auth", "ticket": ticket["ws_ticket"]})
        assert ws.receive_json()["grant_expires_at"] != ticket["expires_at"]
        async with audit_db.begin() as db:
            (await db.get(JitGrantModel, "grant")).expires_at = datetime.now(UTC) - timedelta(seconds=1)
        assert ws.receive_json()["reason"] == "GRANT_EXPIRED"
    async with audit_db() as db:
        assert (await db.get(SessionModel, "s1")).close_reason == "GRANT_EXPIRED"

