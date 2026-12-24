"""Wave 2B contracts against the real FastAPI dependencies and a per-test database."""

import csv
import io
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.api.audits.schemas import AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.api.sessions import terminal
from app.api.sessions.service import ConnectionToken, InMemoryConnectionTokenStore
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import API_KEY_AUTH_METHOD, current_user
from app.graphical.lease import GraphicalLeaseError, GraphicalSessionLeaseService
from app.main import app
from app.models.asset import Asset
from app.models.asset_tree import AssetPermissionModel
from app.models.session import SessionModel
from app.models.session_recording import SessionCommandEvent, SessionRecording
from app.models.session_sharing import SessionShare
from app.models.user import User
from app.services.session_observation import session_observation_broker

BASE = "/api/v1"
SESSION = BASE + "/sessions/s1"
ADMIN = BASE + "/admin/sessions/"
EVENTS = BASE + "/audits/events"


@pytest.fixture
async def client(audit_db):
    async def database():
        async with audit_db() as db:
            yield db

    who = {"tenant_id": "t", "id": 1, "username": "lynn", "permissions": ["sessions:connect"]}
    app.dependency_overrides[current_user] = lambda: who
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_read_db] = database
    async with audit_db.begin() as db:
        db.add(Asset(id=11, tenant_id="t", name="Host", address="example.org", platform_id=1))
        for i, tenant in enumerate(["t", "t", "other"], 1):
            db.add(
                User(
                    id=i,
                    tenant_id=tenant,
                    username=f"user{i}",
                    password_hash="",
                    organization_id=f"org{i}",
                )
            )
            db.add(
                SessionModel(
                    id=f"s{i}",
                    tenant_id=tenant,
                    subject_id=str(i),
                    asset_id="11",
                    account_id="dev",
                    protocol="ssh",
                    status="active",
                    connection_url="private",
                )
            )
    with TestClient(app, headers={"reason": "approved maintenance"}) as c:
        yield c, who


def test_scope_and_admin(client):
    c, who = client
    assert c.get(SESSION).json()["connection_url"] == "private"
    assert c.get(SESSION.replace("s1", "s2")).status_code == 403
    assert c.get(ADMIN).status_code == 403
    who["permissions"] = ["audit:read"]
    assert c.get(SESSION.replace("s1", "s3")).status_code == 404
    assert not c.get(SESSION.replace("s1", "s2")).json().get("connection_url")
    data = c.get(ADMIN, params={"protocol": "ssh", "q": "host", "page_size": 1, "page": 2}).json()
    assert data["total"] == 2 and len(data["items"]) == 1
    assert "connection_url" not in data["items"][0]
    assert c.get(ADMIN + "?actor=user2&asset_id=11&status=active").json()["total"] == 1
    assert c.get(ADMIN + "?subject_id=2&status=closed").json()["total"] == 0
    who["organization_id"] = "org1"
    assert c.get(ADMIN).json()["total"] == 1
    assert c.get(SESSION.replace("s1", "s2")).status_code == 404


def test_termination(client):
    c, who = client
    reason = {"reason": "Incident 42"}
    path = SESSION + "/terminate"
    assert c.post(path, json=reason).status_code == 403
    who.update(id=2, permissions=["audit:read", "sessions:revoke"])
    assert c.post(path, json={"reason": "  "}).status_code == 422
    assert c.post(path.replace("s1", "s3"), json=reason).status_code == 404
    result = c.post(path, json=reason)
    assert result.status_code == 200 and result.json()["closed_at"]
    assert result.json()["status"] == "closed"
    assert c.post(path, json=reason).status_code == 409
    event = c.get(EVENTS + "?session_id=s1&actor=2").json()["items"][0]
    assert event["metadata"]["reason"] == "Incident 42" and event["severity"] == "high"


def test_ticket_and_cast(client):
    c, who = client
    assert c.post(SESSION.replace("s1", "s2") + "/ws-ticket").status_code == 403
    ws = SESSION + "/terminal/ws"
    issued = c.post(SESSION + "/ws-ticket").json()
    with c.websocket_connect(ws) as socket:
        socket.send_json({"type": "auth", "ticket": issued["ws_ticket"]})
        socket.send_json({"type": "ping", "ts": 123})
        assert socket.receive_json() == {"type": "pong", "ts": 123}
        socket.send_json({"type": "resize", "cols": 90, "rows": 28})
        socket.send_json({"type": "input", "data": "hello\r"})
        message = socket.receive_json()
        assert message["type"] == "output" and "hello" in message["data"]
        socket.send_json({"type": "close"})
    with (
        pytest.raises(WebSocketDisconnect) as exc,
        c.websocket_connect(ws) as replay,
    ):
        replay.send_json({"type": "auth", "ticket": issued["ws_ticket"]})
        replay.receive_json()
    assert exc.value.code == 4401
    recording = c.get(SESSION + "/recordings").json()[0]
    path = BASE + f"/session-recordings/{recording['id']}/cast"
    cast = c.get(path)
    assert cast.headers["content-type"] == "application/x-asciicast"
    header, frame = map(json.loads, cast.text.splitlines())
    assert header["version"] == 2 and frame[1] == "o"
    who["id"] = 2
    assert c.get(path).status_code == 403
    who.update(permissions=["audit:read"], tenant_id="other")
    assert c.get(path).status_code == 404


def test_api_key_mutations_denied(client):
    c, who = client
    who.update(
        auth_method=API_KEY_AUTH_METHOD,
        permissions=["sessions:manage", "sessions:connect", "assets:write"],
    )
    for path in (
        SESSION + "/terminate",
        SESSION + "/ws-ticket",
        SESSION + "/close",
        BASE + "/sessions/graphical/lease/ws-ticket",
        BASE + "/asset-permissions/batch",
    ):
        assert c.post(path, json={"reason": "operator"}).status_code == 403


async def test_audit_filters_trends_export(client):
    c, who = client
    report = BASE + "/audits/reports/trends"
    assert c.get(report).status_code == 403
    assert c.get(EVENTS + "/export").status_code == 403
    now = datetime.now(UTC)
    for actor in ("=unsafe", "other"):
        await audit_service.create_event(
            AuditEventCreate(
                event_type="session.test",
                action="read",
                resource_type="asset",
                resource_id="11",
                session_id="s1",
                severity=AuditSeverity.high,
            ),
            {**who, "username": actor},
        )
    who["permissions"] = ["audit:read"]
    filters = {
        "session_id": "s1",
        "actor": "=unsafe",
        "q": "test",
        "start_time": (now - timedelta(days=1)).isoformat(),
    }
    assert c.get(EVENTS, params=filters).json()["total"] == 1
    assert c.get(EVENTS, params={"end_time": now.isoformat()}).json()["total"] == 0
    data = c.get(report).json()
    assert len(data["daily"]) == 30 and data["daily"][-1]["high_critical"] == 2
    assert len(data["top_actors"]) == 2
    rows = list(csv.DictReader(io.StringIO(c.get(EVENTS + "/export", params=filters).text)))
    assert len(rows) == 1 and rows[0]["actor_username"] == "'=unsafe"
    who["tenant_id"] = "another"
    assert c.get(EVENTS).json()["total"] == 0
    assert c.get(report).json()["top_actors"] == []


async def test_batch_grant_atomic(client, audit_db):
    c, who = client
    path = BASE + "/asset-permissions/batch"
    row = {
        "subject_type": "user",
        "subject_id": "1",
        "resource_type": "asset",
        "resource_id": "11",
        "protocol": "ssh",
    }
    assert c.post(path, json={"items": [row]}).status_code == 403
    who["permissions"] = ["assets:write"]
    assert c.post(path, json={"items": [row, {**row, "subject_id": "3"}]}).status_code == 404
    async with audit_db() as db:
        assert await db.scalar(select(AssetPermissionModel)) is None
    result = c.post(path, json={"items": [row, {**row, "subject_id": "2"}]})
    assert result.json()["created"] == 2
    replay = c.post(path, json={"items": [row, {**row, "subject_id": "2"}]})
    assert replay.json() == {"created": 0, "skipped": 2, "ids": []}
    async with audit_db.begin() as db:
        permissions = (await db.scalars(select(AssetPermissionModel))).all()
        assert len(permissions) == 2
        for permission in permissions:
            permission.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    again = c.post(path, json={"items": [row, row, {**row, "protocol": "sftp"}]}).json()
    assert (again["created"], again["skipped"]) == (2, 1)


@pytest.mark.parametrize(
    "change,code",
    [
        ("revoke", 4409),
        ("revoke_before_event", 4409),
        ("expire", 4409),
        ("leave", 4409),
        ("close", 4409),
        ("terminate", 4410),
    ],
)
async def test_share_observer_is_disconnected(client, audit_db, change, code):
    c, who = client
    base = BASE + "/session-sharing"
    share = c.post(base + "/sessions/s1/shares", json={"participant_user_id": 2}).json()
    path = base + "/shares/" + share["share_id"]
    who["id"] = 2
    joined = c.post(path + "/join", json={"share_token": share["share_token"]}).json()
    join = base + "/joins/" + joined["join_id"]
    with c.websocket_connect(join + "/ws") as socket:
        socket.send_json({"type": "auth", "ticket": joined["ws_ticket"]})
        assert socket.receive_json()["type"] == "session.observation.ready"
        with c.websocket_connect(join + "/ws") as replay:
            replay.send_json({"type": "auth", "ticket": joined["ws_ticket"]})
            with pytest.raises(WebSocketDisconnect) as denied:
                replay.receive_json()
            assert denied.value.code == 4401
        event = {"type": "session.command", "session_id": "s1", "command": "status"}
        c.portal.call(session_observation_broker.publish, "s1", event)
        assert socket.receive_json() == event
        who.update(id=1, permissions=["sessions:manage"])
        if change == "expire":
            async with audit_db.begin() as db:
                row = await db.get(SessionShare, share["share_id"])
                row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        elif change == "terminate":
            assert c.post(SESSION + "/terminate", json={"reason": "Incident"}).status_code == 200
        elif change == "close":
            async with audit_db.begin() as db:
                session = await db.get(SessionModel, "s1")
                session.status = "closed"
                session.closed_at = datetime.now(UTC)
        elif change == "leave":
            assert c.post(join + "/leave").status_code == 200
        else:
            assert c.post(path + "/revoke").status_code == 200
            if change == "revoke_before_event":
                c.portal.call(session_observation_broker.publish, "s1", event)
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == code


@pytest.mark.parametrize(
    "path",
    [
        "/sessions/s1/terminal/ws",
        "/sessions/graphical/lease/ws",
        "/session-sharing/joins/test/ws",
    ],
)
def test_ws_origin_rejected_before_accept(client, path):
    c, _ = client
    for origin in ("https://testserver.example", "null", "http://testserver:8081"):
        with (
            pytest.raises(WebSocketDisconnect) as closed,
            c.websocket_connect(BASE + path, headers={"origin": origin}),
        ):
            pytest.fail("accepted a cross-origin WebSocket")
        assert closed.value.code == 4403


@pytest.mark.parametrize("origin", ["http://testserver", "https://console.example"])
def test_ws_allows_same_host_or_configured_origin(client, monkeypatch, origin):
    c, _ = client
    monkeypatch.setattr(settings, "CORS_ORIGINS", ["https://console.example"])
    ticket = c.post(SESSION + "/ws-ticket").json()["ws_ticket"]
    with c.websocket_connect(
        SESSION + "/terminal/ws", headers={"origin": origin}
    ) as socket:
        socket.send_json({"type": "auth", "ticket": ticket})
        socket.send_json({"type": "ping", "ts": 1})
        assert socket.receive_json()["type"] == "pong"
        socket.send_json({"type": "close"})


async def test_sql_command_search_limits_rows_but_preserves_total(client, audit_db):
    c, who = client
    who["permissions"] = ["audit:read"]
    async with audit_db.begin() as db:
        recording = SessionRecording(
            tenant_id="t",
            session_id="s1",
            subject_id="1",
            asset_id="11",
            account_id="dev",
            protocol="ssh",
            storage_uri="memory://test",
        )
        db.add(recording)
        await db.flush()
        db.add_all(
            SessionCommandEvent(
                tenant_id="t",
                session_id="s1",
                recording_id=recording.id,
                sequence=i,
                command=f"status {i}",
                output_excerpt="",
            )
            for i in range(201)
        )
    data = c.get(BASE + "/session-recordings/commands?query=status").json()
    assert data["total"] == 201
    assert len(data["items"]) == 200
    assert data["items"][0]["command"] == "status 200"


def test_admin_observation_is_read_only(client):
    c, who = client
    path = BASE + "/session-sharing/sessions/s1/admin-observe"
    who.update(id=2, permissions=["audit:read"])
    assert c.post(path).status_code == 403
    who["permissions"].append("sessions:manage")
    data = c.post(path).json()
    assert data["mode"] == "observe"
    with c.websocket_connect(SESSION + "/terminal/ws") as socket:
        socket.send_json({"type": "auth", "ticket": data["ws_ticket"]})
        socket.send_json({"type": "ping", "ts": 5})
        assert socket.receive_json()["type"] == "pong"
        socket.send_json({"type": "input", "data": "test"})
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 4403
    assert c.get(EVENTS + "?event_type=session.observe").json()["total"] == 1


def test_live_termination_and_binding(client):
    c, who = client
    url = SESSION + "/terminal/ws"
    token = c.post(SESSION + "/ws-ticket").json()["ws_ticket"]
    with (
        pytest.raises(WebSocketDisconnect) as wrong,
        c.websocket_connect(url.replace("s1", "s2")) as wrong_socket,
    ):
        wrong_socket.send_json({"type": "auth", "ticket": token})
        wrong_socket.receive_json()
    assert wrong.value.code == 4401
    issued = c.post(SESSION + "/ws-ticket").json()
    ttl = datetime.fromisoformat(issued["expires_at"]) - datetime.now(UTC)
    assert 0 < ttl.total_seconds() <= 30
    with c.websocket_connect(url) as socket:
        socket.send_json({"type": "auth", "ticket": issued["ws_ticket"]})
        socket.send_bytes(b"status\r")
        assert b"status" in socket.receive_bytes()
        who.update(id=2, permissions=["sessions:manage"])
        assert c.post(SESSION + "/terminate", json={"reason": "Incident"}).status_code == 200
        assert socket.receive_json()["reason"] == "ADMIN_TERMINATED"
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 4410
    who.update(id=1, permissions=["sessions:connect"])
    assert c.post(SESSION + "/ws-ticket").status_code == 409


async def test_expired_ticket_and_no_production_simulation(client, monkeypatch):
    c, _ = client
    store = InMemoryConnectionTokenStore()
    monkeypatch.setattr(terminal, "tickets", store)
    issue = await store.issue(
        ConnectionToken(
            token_id="",
            subject_id="1",
            tenant_id="t",
            session_id="s1",
            connector_id="",
            asset_id="11",
            account_id="dev",
            protocol="ssh",
            action="terminal",
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
    )
    path = SESSION + "/terminal/ws"
    with (
        pytest.raises(WebSocketDisconnect) as expired,
        c.websocket_connect(path) as socket,
    ):
        socket.send_json({"type": "auth", "ticket": issue.connection_token})
        socket.receive_json()
    assert expired.value.code == 4401
    monkeypatch.setattr(settings, "APP_ENV", "production")
    ticket = c.post(SESSION + "/ws-ticket").json()
    assert not ticket["simulation"]
    with (
        pytest.raises(WebSocketDisconnect) as unavailable,
        c.websocket_connect(path) as socket,
    ):
        socket.send_json({"type": "auth", "ticket": ticket["ws_ticket"]})
        socket.receive_json()
    assert unavailable.value.code == 4501


async def test_graphical_exchange_invalidates_old_ticket(client, audit_db):
    c, who = client
    async with audit_db.begin() as db:
        row = await db.get(SessionModel, "s1")
        row.protocol = "rdp"
        row.status = "issued"
    leases = GraphicalSessionLeaseService(audit_db)
    original = await leases.issue(
        tenant_id="t",
        subject_id="1",
        session_id="s1",
        asset_id="11",
        account_id="dev",
        protocol="rdp",
    )
    path = BASE + "/sessions/graphical/" + original.lease_id + "/ws-ticket"
    who["id"] = 2
    assert c.post(path).status_code == 404
    who["id"] = 1
    data = c.post(path).json()
    assert data["lease_id"] == original.lease_id
    assert data["session_id"] == "s1"
    assert data["ws_ticket"] != original.ticket
    with pytest.raises(GraphicalLeaseError, match="INVALID"):
        await leases.claim_gateway_ticket(original.lease_id, original.ticket)
    lease = await leases.claim_gateway_ticket(original.lease_id, data["ws_ticket"])
    assert lease.status == "connecting"
    with pytest.raises(GraphicalLeaseError, match="ALREADY_CONSUMED"):
        await leases.claim_gateway_ticket(original.lease_id, data["ws_ticket"])
    assert c.post(path).status_code == 409


async def test_cast_ignores_external_paths_and_other_tenant_events(client, audit_db):
    c, who = client
    async with audit_db.begin() as db:
        rec = SessionRecording(
            tenant_id="t",
            session_id="s1",
            subject_id="1",
            asset_id="11",
            account_id="dev",
            protocol="ssh",
            storage_uri="file:///outside-root.cast",
        )
        db.add(rec)
        await db.flush()
        for i, tenant in enumerate(("t", "other")):
            db.add(
                SessionCommandEvent(
                    tenant_id=tenant,
                    session_id="s1",
                    recording_id=rec.id,
                    sequence=i,
                    command="whoami" if i == 0 else "unrelated",
                    output_excerpt="password=private",
                )
            )
    path = BASE + f"/session-recordings/{rec.id}"
    assert "outside-root" not in c.get(SESSION + "/recordings").text
    assert "outside-root" not in c.get(path).text
    result = c.get(path + "/cast")
    assert (
        "whoami" in result.text and "private" not in result.text and "unrelated" not in result.text
    )
    who.update(permissions=["audit:read"], organization_id="org2")
    for endpoint in (path, path + "/cast", path + "/commands", SESSION, SESSION + "/recordings"):
        assert c.get(endpoint).status_code == 404


def test_bad_filter_and_paging(client):
    c, who = client
    who["permissions"] = ["audit:read"]
    assert c.get(EVENTS + "?start_time=2026-01-02&end_time=2026-01-01").status_code == 422
    assert c.get(ADMIN + "?page=0").status_code == 422
    assert c.get(ADMIN + "?page=10001").status_code == 422
    assert c.get(ADMIN + "?offset=1000001").status_code == 422
    assert c.get(ADMIN + "?page=10000&page_size=200").status_code == 422
    assert c.get(ADMIN + "?page=10000&page_size=50").status_code == 200
    assert c.get(ADMIN + "?limit=1&offset=1").json()["items"][0]["id"] == "s1"
    assert c.get(ADMIN + "?status=history").json()["total"] == 0
    assert c.get(ADMIN + "?status=online").json()["total"] == 2
    assert c.get(EVENTS + "/export?format=xml").status_code == 422


@pytest.mark.parametrize("text", ["=1", " +1", "\t-3", "@run", "\rsheet", " ＋1"])
def test_csv_formula_cells(text):
    from app.api.audits.filters import neutralize

    assert neutralize(text) == "'" + text


@pytest.mark.parametrize("frame", ["{}", "bad", '{"type":"ping"}', b"raw"])
def test_ws_requires_auth_first(client, frame):
    c, _ = client
    with c.websocket_connect(SESSION + "/terminal/ws") as ws:
        if isinstance(frame, bytes):
            ws.send_bytes(frame)
        else:
            ws.send_text(frame)
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_json()
        assert error.value.code == 4401


async def test_required_reason_is_signed_for_grant_and_delete(client, audit_db):
    from urllib.parse import quote

    from app.api.audits.chain_verification import verify_tenant_chain
    from app.models.audit import AuditEventModel

    c, who = client
    who["permissions"] = ["assets:write"]
    path = BASE + "/asset-permissions/"
    grant = {"items": [{"subject_type": "user", "subject_id": "1",
                        "resource_type": "asset", "resource_id": "11", "protocol": "ssh"}]}
    del c.headers["reason"]
    assert c.post(path + "batch", json=grant).status_code == 422
    for value in ("", "%20%20", "a" * 501):
        assert c.post(path + "batch", json=grant, headers={"reason": value}).status_code == 422
    result = c.post(path + "batch", json=grant, headers={"reason": quote(" 临时授权 ")})
    [permission] = result.json()["ids"]
    assert c.delete(path + permission).status_code == 422
    assert c.delete(path + permission, headers={"reason": "retired"}).status_code == 204
    async with audit_db() as db:
        events = (await db.scalars(select(AuditEventModel).order_by(AuditEventModel.sequence_number))).all()
        assert [e.event_metadata["reason"] for e in events] == ["临时授权", "retired"]
        assert (await verify_tenant_chain(db, tenant_id="t")).ok


async def test_access_change_reasons_are_conditional_and_signed(client, audit_db):
    from urllib.parse import quote

    from app.api.audits.chain_verification import verify_tenant_chain
    from app.models.account import Account
    from app.models.audit import AuditEventModel

    c, who = client
    who["permissions"] = ["accounts:write", "users:manage"]
    async with audit_db.begin() as db:
        db.add(Account(id=7, tenant_id="t", asset_id=11, username="ops", protocol="ssh", secret_id="old"))
    account, user = BASE + "/accounts/7", BASE + "/admin/users/2"
    reset = user + "/reset-password"
    password = {"new_password": "Unique-5432!"}
    del c.headers["reason"]
    for method, path, payload in [
        ("PATCH", account, {"secret_id": "new"}),
        ("PATCH", account, {"password": "test-only"}),
        ("PATCH", account, {"private_key": "test-only"}),
        ("PATCH", account, {"credential_secret": "test-only"}),
        ("PATCH", account, {"credential_source": None}),
        ("PATCH", account, {"passphrase": None}),
        ("PATCH", account, {"credential_type": "password"}),
        ("PATCH", account, {"status": "inactive"}),
        ("PATCH", account, {"use_token_request": False}),
        ("PATCH", user, {"display_name": "Alice", "is_active": False}),
        ("PATCH", user, {"is_active": True}),
        ("POST", reset, password),
    ]:
        missing = c.request(method, path, json=payload)
        assert missing.status_code == 422, (path, payload.keys())
        assert missing.json()["detail"][0]["loc"] == ["header", "reason"]
        for reason in ("", "%20%20", "a" * 501):
            assert c.request(method, path, json=payload, headers={"reason": reason}).status_code == 422

    assert c.patch(account, json={"username": "ops2"}).status_code == 200
    assert c.patch(account, json={"username": "ops3"}, headers={"reason": "rename account"}).status_code == 200
    assert c.patch(user, json={"display_name": "Alice"}).status_code == 200
    assert c.patch(user, json={"display_name": "Bob"}, headers={"reason": "rename"}).status_code == 200
    assert c.patch(account, json={"secret_id": "new"}, headers={"reason": quote(" 换密 ")}).status_code == 200
    assert c.patch(user, json={"is_active": False}, headers={"reason": "disable"}).status_code == 200
    assert c.post(reset, json=password, headers={"reason": "recover"}).status_code == 200
    async with audit_db() as db:
        events = (await db.scalars(select(AuditEventModel).order_by(AuditEventModel.sequence_number))).all()
        assert [(e.action, e.event_metadata.get("reason")) for e in events] == [
            ("account.update", None), ("account.update", "rename account"),
            ("user.update", None), ("user.update", "rename"),
            ("account.update", "换密"), ("user.update", "disable"), ("user.reset_password", "recover"),
        ]
        assert (await verify_tenant_chain(db, tenant_id="t")).ok


def test_audited_mutation_contract():
    import re

    paths = app.openapi()["paths"]
    for path in ("/admin/users/{user_id}", "/accounts/{account_id}"):
        params = paths[BASE + path]["patch"]["parameters"]
        assert any(p["name"] == "reason" and p["in"] == "header" and not p["required"] for p in params)
    for path, methods in paths.items():
        for verb, operation in methods.items():
            deletion = verb == "delete" and not path.endswith("/favorite")
            policy = verb in {"post", "patch"} and re.search(
                r"/(roles|role-bindings|user-groups|asset-permissions|[\w-]+-acls|"
                r"workflows/(approval-policies|ticket-flows))/", path + "/"
            ) and not path.endswith("/simulate")
            reset_password = verb == "post" and path == BASE + "/admin/users/{user_id}/reset-password"
            if deletion or policy or reset_password:
                assert any(p["name"] == "reason" and p["in"] == "header" and p["required"]
                           for p in operation.get("parameters", [])), (path, verb)


def test_idle_socket_auth_timeout(client):
    c, _ = client
    with c.websocket_connect(SESSION + "/terminal/ws") as ws:
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_json()
        assert error.value.code == 4401
