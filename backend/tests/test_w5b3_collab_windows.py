"""Wave 5 Batch 3：协作扇出、水印开关、域账号、指纹固定与图形策略。"""

import asyncio
import base64
import time
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from sqlalchemy import select
from test_wave2b import BASE, SESSION, client  # noqa: F401

from app.api.asset_security import get_host_key_scanner
from app.api.sessions import terminal
from app.api.sessions.timing import SessionClock
from app.connectors.asset_vault_resolver import (
    AssetVaultSessionConnectionResolver,
    MappingSecretUnwrapper,
)
from app.connectors.host_key_trust import HostKeyTrustStore
from app.connectors.ssh_hostkey import HostKeyScan
from app.graphical.security import (
    GraphicalSecurityError,
    apply_graphical_connect_parameters,
    clipboard_parameters,
    rdp_tls_parameters,
)
from app.main import app
from app.models.account import Account
from app.models.asset import Asset
from app.models.audit import AuditEventModel
from app.models.session import SessionModel
from app.services.pty_fanout import PtyFanout, control_channel, output_channel
from app.services.session_observation import InMemorySessionObservationBroker
from app.services.windows_account import WindowsAccountError, split_windows_account

SHARES = BASE + "/session-sharing/sessions/s1/shares"


async def audit_types(audit_db) -> list[str]:
    async with audit_db() as db:
        return list(await db.scalars(select(AuditEventModel.event_type)))


def join(c, who, permission: str) -> dict:
    who.update(id=1, permissions=["sessions:connect"])
    share = c.post(SHARES, json={"participant_user_id": 2, "permission": permission})
    assert share.status_code == 201, share.text
    assert share.json()["participant_username"] == "user2"
    who.update(id=2, permissions=[])
    joined = c.post(
        f"{BASE}/session-sharing/shares/{share.json()['share_id']}/join",
        json={"share_token": share.json()["share_token"]},
    )
    assert joined.status_code == 201, joined.text
    assert joined.json()["permission"] == permission
    assert joined.json()["owner_username"] == "user1"
    return joined.json()


def next_bytes(socket) -> bytes:
    for _ in range(10):
        message = socket.receive()
        if message.get("bytes") is not None:
            return message["bytes"]
    raise AssertionError("no PTY bytes")


def next_json(socket, kind: str) -> dict:
    import json

    for _ in range(20):
        message = socket.receive()
        if message.get("text") and (frame := json.loads(message["text"]))["type"] == kind:
            return frame
    raise AssertionError(kind)


@pytest.mark.parametrize("permission", ["readonly", "interactive"])
async def test_participant_receives_live_output_and_presence(client, audit_db, permission):  # noqa: F811
    c, who = client
    joined = join(c, who, permission)
    who.update(id=1, permissions=["sessions:connect"])
    ticket = c.post(SESSION + "/ws-ticket").json()["ws_ticket"]
    with c.websocket_connect(SESSION + "/terminal/ws") as owner:
        owner.send_json({"type": "auth", "ticket": ticket})
        with c.websocket_connect(
            f"{BASE}/session-sharing/joins/{joined['join_id']}/ws"
        ) as observer:
            observer.send_json({"type": "auth", "ticket": joined["ws_ticket"]})
            assert observer.receive_json()["type"] == "session.observation.ready"
            people = next_json(owner, "participants")["items"]
            assert [(p["username"], p["role"]) for p in people] == [("user2", permission)]
            owner.send_json({"type": "input", "data": "hi"})
            assert b"hi" in next_bytes(observer)
            observer.send_bytes(b"x")
            observer.send_json({"type": "input", "data": "y"})
            if permission == "readonly":
                assert next_json(observer, "input_rejected")
            else:
                for _ in range(100):
                    if "session.share.input" in c.portal.call(audit_types, audit_db):
                        break
                    time.sleep(0.02)
        assert next_json(owner, "participants")["items"] == []
        owner.send_json({"type": "close"})
    events = await audit_types(audit_db)
    expected = "session.share.input" if permission == "interactive" else "session.share.input_rejected"
    assert events.count(expected) == 1


def test_interactive_share_is_owner_only_and_graphical_has_fallback(client, audit_db):  # noqa: F811
    c, who = client
    who.update(id=3, tenant_id="t", permissions=["sessions:manage"])
    denied = c.post(SHARES, json={"participant_user_id": 2, "permission": "interactive"})
    assert denied.json()["detail"] == "SESSION_SHARE_INTERACTIVE_OWNER_ONLY"

    async def graphical():
        async with audit_db.begin() as db:
            (await db.get(SessionModel, "s1")).protocol = "rdp"

    c.portal.call(graphical)
    who.update(id=1, permissions=[])
    capability = c.get(BASE + "/session-sharing/sessions/s1/capability").json()
    assert capability["live_observation"] is False
    assert capability["fallback"] == "GRAPHICAL_OBSERVATION_UNAVAILABLE"
    refused = c.post(SHARES, json={"participant_user_id": 2})
    assert refused.json()["detail"] == "GRAPHICAL_OBSERVATION_UNAVAILABLE"


class Socket:
    def __init__(self):
        self.frames: list[dict] = []

    async def send_json(self, frame):
        self.frames.append(frame)


async def test_fanout_enforces_role_and_replays_tail():
    broker = InMemorySessionObservationBroker()
    fanout = PtyFanout(broker, "s")
    output = await broker.subscribe(output_channel("s"))
    socket = Socket()
    task = asyncio.create_task(fanout.run(socket))
    await asyncio.sleep(0)
    await fanout.output(b"before")
    fanout.resize(90, 30)
    for pid, role in (("a", "readonly"), ("b", "interactive")):
        await broker.publish(control_channel("s"), {"type": "hello", "pid": pid, "role": role})
    for pid in ("a", "b"):
        await broker.publish(
            control_channel("s"),
            {"type": "input", "pid": pid, "data": base64.b64encode(pid.encode()).decode()},
        )
    assert await asyncio.wait_for(fanout.inputs.get(), 1) == b"b"
    assert fanout.inputs.empty()
    seen = [await output.receive(timeout=1) for _ in range(3)]
    assert seen[0] == {"type": "resize", "to": "a", "cols": 90, "rows": 30}
    assert base64.b64decode(seen[1]["data"]) == b"before"
    await broker.publish(control_channel("s"), {"type": "bye", "pid": "a"})
    await asyncio.sleep(0.05)
    assert [p["participant_id"] for p in fanout.participants()] == ["b"]
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_broker_failure_disables_collaboration_without_ending_session():
    class Broken(InMemorySessionObservationBroker):
        async def subscribe(self, session_id):
            raise AttributeError("no pubsub")

    task = asyncio.create_task(PtyFanout(Broken(), "s").run(Socket()))
    await asyncio.sleep(0.05)
    assert not task.done()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_raw_stream_writes_collaborator_input_to_channel():
    class Channel:
        written: list[bytes] = []
        done = asyncio.Event()

        async def read_output(self):
            await self.done.wait()
            return b""

        async def write_stdin(self, data):
            self.written.append(data)
            self.done.set()

    class Audit:
        indexed: list[bytes] = []

        async def input(self, data):
            self.indexed.append(data)

        def output(self, data): ...

    class Ws:
        state = SimpleNamespace(fanout=PtyFanout(InMemorySessionObservationBroker(), "s"))

        async def send_json(self, frame): ...

        async def receive(self):
            await asyncio.sleep(60)

    Ws.state.fanout.inputs.put_nowait(b"ls\r")
    channel, audit = Channel(), Audit()
    assert await asyncio.wait_for(
        terminal._stream(Ws(), channel, None, audit, SessionClock(600, None)), 2
    )
    assert channel.written == audit.indexed == [b"ls\r"]


async def test_watermark_defaults_on_and_admin_toggle_is_audited(client, audit_db):  # noqa: F811
    c, who = client
    assert c.get(BASE + "/auth/me").json()["watermark_enabled"] is True
    path = BASE + "/governance/settings"
    body = {"items": [{"key": "terminal_watermark_enabled", "value": False}]}
    assert c.put(path, json=body).status_code == 403
    who["permissions"] = ["governance:manage"]
    assert c.put(path, json=body, headers={"reason": quote("approved")}).status_code == 200
    assert c.get(BASE + "/auth/me").json()["watermark_enabled"] is False
    assert "governance.setting.updated" in await audit_types(audit_db)


@pytest.mark.parametrize(
    "username,domain,expected",
    [
        ("CORP\\ops", None, ("ops", "CORP")),
        ("CORP\\ops", "corp", ("ops", "CORP")),
        ("ops@corp.example.com", None, ("ops@corp.example.com", "")),
        ("ops", "CORP", ("ops", "CORP")),
        ("Administrator", None, ("Administrator", "")),
    ],
)
def test_windows_account_formats(username, domain, expected):
    assert split_windows_account(username, domain) == expected


@pytest.mark.parametrize(
    "username,domain,code",
    [
        ("CORP\\ops", "OTHER", "ACCOUNT_DOMAIN_CONFLICT"),
        ("ops@corp.example.com", "OTHER", "ACCOUNT_DOMAIN_CONFLICT"),
        ("CORP\\ops@corp.com", None, "ACCOUNT_DOMAIN_INVALID"),
        ("\\ops", None, "ACCOUNT_DOMAIN_INVALID"),
        ("ops@corp", None, "ACCOUNT_DOMAIN_INVALID"),
        ("a\\b\\c", None, "ACCOUNT_DOMAIN_INVALID"),
        ("op*s", None, "ACCOUNT_DOMAIN_INVALID"),
        ("ops", "a@b", "ACCOUNT_DOMAIN_INVALID"),
    ],
)
def test_windows_account_rejects_conflicts(username, domain, code):
    with pytest.raises(WindowsAccountError, match=code):
        split_windows_account(username, domain)


def test_account_domain_validation_on_api(client):  # noqa: F811
    c, who = client
    who.update(permissions=["accounts:write", "accounts:read"])
    body = {"asset_id": 11, "username": "ops", "protocol": "rdp", "secret_id": "ref", "domain": "CORP"}
    created = c.post(BASE + "/accounts/", json=body)
    assert created.status_code == 201, created.text
    assert created.json()["domain"] == "CORP"
    path = f"{BASE}/accounts/{created.json()['id']}"
    conflict = c.patch(path, json={"username": "OTHER\\ops"})
    assert conflict.json()["detail"] == "ACCOUNT_DOMAIN_CONFLICT"
    ssh = c.post(BASE + "/accounts/", json={**body, "protocol": "ssh"})
    assert ssh.json()["detail"] == "ACCOUNT_DOMAIN_UNSUPPORTED"


class Scanner:
    key = "ssh-ed25519 AAAAFIRST"
    fingerprint = "SHA256:" + "a" * 43

    async def scan(self, host, port):
        return HostKeyScan(host, port, "ssh-ed25519", self.key, self.fingerprint)


async def test_fingerprint_pin_mismatch_and_reset(client, audit_db):  # noqa: F811
    c, who = client
    who.update(permissions=["assets:write"])
    scanner = Scanner()
    app.dependency_overrides[get_host_key_scanner] = lambda: scanner
    path = BASE + "/assets/11/fingerprint"
    assert c.get(path).json()["status"] == "unpinned"
    probed = c.post(BASE + "/assets/11/probe-fingerprint").json()
    assert probed == {"status": "unpinned", "fingerprint": None, "presented_fingerprint": Scanner.fingerprint}
    wrong = c.put(path, json={"fingerprint": "SHA256:" + "z" * 43})
    assert wrong.json()["detail"] == "HOST_KEY_FINGERPRINT_MISMATCH"
    assert c.put(path, json={"fingerprint": Scanner.fingerprint}).json()["status"] == "pinned"

    scanner.key, scanner.fingerprint = "ssh-ed25519 AAAAEVIL", "SHA256:" + "b" * 43
    async with audit_db.begin() as db:
        db.add(Account(tenant_id="t", asset_id=11, username="dev", protocol="ssh", secret_id="x"))
    resolver = AssetVaultSessionConnectionResolver(
        session_factory=audit_db,
        secrets=MappingSecretUnwrapper({"x": "pw"}),
        host_keys=HostKeyTrustStore(audit_db),
        scanner=scanner,
    )
    from app.api.sessions.service import ConnectorDispatchRequest

    with pytest.raises(PermissionError, match="HOST_KEY_CHANGED"):
        await resolver.resolve(ConnectorDispatchRequest(
            session_id="s1", connector_id="c", tenant_id="t", subject_id="1",
            asset_id="11", account_id="dev", protocol="ssh",
        ))
    state = c.get(path).json()
    assert state["status"] == "changed"
    assert state["presented_fingerprint"] == scanner.fingerprint
    assert "asset.host_key.mismatch" in await audit_types(audit_db)
    assert c.put(path, json={"fingerprint": scanner.fingerprint}).json()["status"] == "pinned"
    assert c.delete(path).json()["status"] == "unpinned"
    assert c.get(BASE + "/assets/999/fingerprint").status_code == 404


def test_graphical_policy_parameters():
    assert clipboard_parameters("copy_only") == {"disable-copy": "false", "disable-paste": "true"}
    assert clipboard_parameters("paste_only") == {"disable-copy": "true", "disable-paste": "false"}
    assert clipboard_parameters("disabled") == {"disable-copy": "true", "disable-paste": "true"}
    pinned = rdp_tls_parameters("pinned", "SHA256:" + "AB" * 32)
    assert pinned == {"cert-fingerprints": ":".join(["ab"] * 32)}
    insecure = apply_graphical_connect_parameters("rdp", rdp_tls_parameters("insecure", ""))
    assert insecure["ignore-cert"] == "true"
    # 代理层会再次应用强制项，服务端的显式放行须保持。
    assert apply_graphical_connect_parameters("rdp", insecure)["ignore-cert"] == "true"
    with pytest.raises(GraphicalSecurityError):
        apply_graphical_connect_parameters("rdp", {"ignore-cert": "true"})


def test_asset_security_settings_need_reason_and_pin_value(client):  # noqa: F811
    c, who = client
    who.update(permissions=["assets:write"])
    path = BASE + "/assets/11"
    headers = {"reason": quote("approved")}
    missing = c.patch(path, json={"rdp_tls_mode": "pinned"}, headers=headers)
    assert missing.json()["detail"] == "RDP_CERT_FINGERPRINT_REQUIRED"
    saved = c.patch(
        path,
        json={"rdp_tls_mode": "pinned", "rdp_cert_fingerprint": "SHA256:" + "ab" * 32,
              "clipboard_policy": "copy_only"},
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["clipboard_policy"] == "copy_only"
    assert c.get(SESSION).json()["clipboard_policy"] == "copy_only"
    bad = c.patch(path, json={"rdp_cert_fingerprint": "nope"}, headers=headers)
    assert bad.status_code == 422


async def test_clipboard_policy_default_reaches_session(client, audit_db):  # noqa: F811
    c, _ = client
    assert c.get(SESSION).json()["clipboard_policy"] == "bidirectional"
    async with audit_db() as db:
        assert (await db.get(Asset, 11)).rdp_tls_mode == "strict"
