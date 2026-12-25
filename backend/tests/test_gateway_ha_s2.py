"""W4-08 S2 acceptance at the ASGI boundary."""

import asyncio
import json
import os
import random
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from time import monotonic
from unittest.mock import AsyncMock
from uuid import uuid4

import asyncssh
import httpx
import pytest
import redis
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy import select

from app.api.audits.chain_verification import verify_tenant_chain
from app.api.sessions import routes
from app.api.sessions.service import SqlAlchemySessionStore
from app.connectors.session_runtime import (
    ConnectorRuntimeScheduler,
    ConnectorSessionMode,
    ConnectorSessionRuntime,
    InMemorySessionConnectionResolver,
    SessionConnectionSpec,
)
from app.connectors.ssh_channel import SshChannelError, SshCredential, SshTarget
from app.connectors.ssh_interactive import SshInteractiveSession
from app.core.config import Settings, settings
from app.graphical.recording import GraphicalRecordingCoordinator, LocalGraphicalRecordingStore
from app.main import app, create_app
from app.models.audit import AuditEventModel
from app.models.session import SessionModel
from app.services import gateway_coordination
from app.services.session_lease import MemorySessionAttachLock, RedisSessionAttachLock
from tests.test_graphical_websocket_api import FakeGraphicalResolver
from tests.w4_grant_support import flow as flow


def test_roles_require_shared_redis():
    for role in ("control_plane", "gateway"):
        with pytest.raises(ValidationError, match="REDIS_URL"):
            Settings(SERVICE_ROLE=role, REDIS_URL="")
        with pytest.raises(ValidationError, match="memory"):
            Settings(SERVICE_ROLE=role, SESSION_ATTACH_LOCK_STORE="memory")
    with pytest.raises(ValidationError, match="REDIS_URL"):
        Settings(SESSION_ATTACH_LOCK_STORE="redis", REDIS_URL="http://example.org")
    with pytest.raises(ValidationError, match="RENEW"):
        Settings(SESSION_ATTACH_RENEW_INTERVAL_SECONDS=30)
    assert Settings().SESSION_ATTACH_LOCK_STORE == "memory"
    assert Settings(SESSION_CONNECTION_TOKEN_STORE="redis").SESSION_ATTACH_LOCK_STORE == "redis"


class LocalRedis:
    """Single event-loop fallback for SET NX EX/PX, GETDEL and token-checked Lua."""

    def __init__(self, shared):
        self.data = shared

    async def get(self, key):
        value, expires = self.data.get(key, (None, 0))
        return value if monotonic() < expires else None

    async def set(self, key, value, *, nx, ex=None, px=None):
        if nx and await self.get(key):
            return False
        self.data[key] = value, monotonic() + (ex or px / 1000)
        return True

    async def getdel(self, key):
        value = await self.get(key)
        self.data.pop(key, None)
        return value

    async def eval(self, script, n, key, token, *args):
        assert n == 1 and "redis.call('get', KEYS[1])" in script
        if await self.get(key) != token:
            return 0
        if "pexpire" in script:
            self.data[key] = token, monotonic() + args[0] / 1000
        else:
            assert "redis.call('del'" in script
            del self.data[key]
        return 1

    async def aclose(self):
        pass


@pytest.fixture
async def redis_url(monkeypatch):
    url = os.getenv("TEST_REDIS_URL") or os.getenv("JANUSGATE_REAL_REDIS_URL") or settings.REDIS_URL
    try:
        async with asyncio.timeout(1), Redis.from_url(url) as client:
            await client.ping()
    except (OSError, TimeoutError, ConnectionError, redis.exceptions.ConnectionError):
        if os.getenv("JANUSGATE_REQUIRE_REAL_SERVICES") == "1" or os.getenv("TEST_REDIS_URL"):
            raise
        shared = {}
        monkeypatch.setattr(
            gateway_coordination, "create_redis_client", lambda **_: LocalRedis(shared)
        )
    return url


@pytest.fixture
async def ssh_spec():
    """Exercise real PTY dispatch when the test environment permits loopback."""

    async def echo(process):
        while data := await process.stdin.read(4096):
            process.stdout.write(data)

    host = asyncssh.generate_private_key("ssh-ed25519")
    client = asyncssh.generate_private_key("ssh-ed25519")
    try:
        listener = await asyncssh.listen(
            "127.0.0.1",
            0,
            server_host_keys=[host],
            authorized_client_keys=asyncssh.import_authorized_keys(
                client.export_public_key().decode()
            ),
            process_factory=echo,
            encoding=None,
            line_editor=False,
        )
    except PermissionError:
        if os.getenv("JANUSGATE_REQUIRE_REAL_SERVICES") == "1":
            raise
        yield SessionConnectionSpec(mode=ConnectorSessionMode.INTERACTIVE)
        return
    async with listener:
        yield SessionConnectionSpec(
            mode=ConnectorSessionMode.INTERACTIVE,
            target=SshTarget(
                host="127.0.0.1",
                port=listener.get_port(),
                username="janus",
                trusted_host_key=host.export_public_key().decode().strip(),
            ),
            credential=SshCredential(private_key=client.export_private_key()),
        )


@pytest.fixture
async def cluster(flow, redis_url, ssh_spec, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "GRAPHICAL_RECORDING_ROOT", str(tmp_path))
    await flow.approve()
    prefix = uuid4().hex
    controls, gateways = [], []
    async with AsyncExitStack() as stack:
        for role in ("control_plane", "gateway"):
            for i in range(2):
                config = Settings(
                    SERVICE_ROLE=role,
                    INSTANCE_ID=f"{prefix}-{role}-{i}",
                    REDIS_URL=redis_url,
                    SESSION_CONNECTION_TOKEN_REDIS_KEY_PREFIX=prefix,
                    SESSION_ATTACH_RENEW_INTERVAL_SECONDS=1,
                )
                replica = create_app(config)
                replica.dependency_overrides.update(app.dependency_overrides)
                runtime = replica.state.gateway
                runtime.reaper.factory = flow.factory
                service = replica.state.session_service
                service.session_store = SqlAlchemySessionStore(
                    session_factory=flow.factory, read_session_factory=flow.factory
                )
                await stack.enter_async_context(replica.router.lifespan_context(replica))
                if role == "control_plane":
                    controls.append(
                        await stack.enter_async_context(
                            httpx.AsyncClient(
                                transport=httpx.ASGITransport(app=replica),
                                base_url="http://test/api/v1/",
                            )
                        )
                    )
                else:
                    resolver = InMemorySessionConnectionResolver()
                    resolver.register(
                        tenant_id="t",
                        asset_id="asset-1",
                        account_id="root",
                        protocol="ssh",
                        spec=ssh_spec,
                    )
                    connector = ConnectorSessionRuntime(
                        resolver, command_sink=AsyncMock(), session_factory=flow.factory
                    )
                    if ssh_spec.target is None:
                        monkeypatch.setattr(connector, "_open_channel", echo_pty)
                    service.connector_scheduler = ConnectorRuntimeScheduler(connector)
                    gateways.append(replica)
        assert gateways[0].state.ws_tickets is not gateways[1].state.ws_tickets
        assert gateways[0].state.gateway.redis is not gateways[1].state.gateway.redis
        yield controls, gateways


async def echo_pty(spec, request):
    frames = asyncio.Queue()
    channel = AsyncMock(spec=SshInteractiveSession)
    channel.read_output.side_effect = frames.get
    channel.write_stdin.side_effect = frames.put
    return channel


async def issue(flow, controls, i):
    result = await controls[i].post("sessions/connection-token", json=flow.scope)
    assert result.status_code == 201
    response = await controls[1 - i].post(
        "sessions/",
        json={
            **flow.scope,
            "connection_token": result.json()["connection_token"],
        },
    )
    assert response.status_code == 201 and response.json()["status"] == "issued"
    return response.json()["id"]


@asynccontextmanager
async def attach(control, gateway, sid, *, reject=None, lost=False, issued=None):
    result = issued or await control.post(f"sessions/{sid}/ws-ticket")
    assert result.status_code == 200 and not result.json()["simulation"]
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    await incoming.put({"type": "websocket.connect"})
    await incoming.put({"type": "websocket.receive", "text": json.dumps(
        {"type": "auth", "ticket": result.json()["ws_ticket"]})})
    task = asyncio.create_task(
        gateway(
            {
                "type": "websocket",
                "path": f"/api/v1/sessions/{sid}/terminal/ws",
                "scheme": "ws",
                "query_string": b"",
                "headers": [],
                "client": ("127.0.0.1", 12345),
                "server": ("test", 80),
                "subprotocols": [],
            },
            incoming.get,
            outgoing.put,
        )
    )

    async def receive():
        return await asyncio.wait_for(outgoing.get(), 5)

    async def echo(data):
        await incoming.put({"type": "websocket.receive", "bytes": data})
        message = await receive()
        assert message.get("bytes") == data, message.get("code")

    try:
        assert (await receive())["type"] == "websocket.accept"
        first = await receive()
        if reject:
            assert first.get("code") == reject
        else:
            assert first["type"] == "websocket.send", first.get("code")
            assert json.loads(first["text"])["type"] == "ready"
        yield echo
        if lost:
            assert (await receive())["code"] == 4409
        elif not reject:
            await incoming.put({"type": "websocket.receive", "text": '{"type":"close"}'})
            assert (await receive())["code"] == 1000
    finally:
        await incoming.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, 5)


async def test_random_routing_100_consecutive_connections(cluster, flow):
    controls, gateways = cluster
    rng = random.Random(408)
    pairs = set()
    for n in range(100):
        sid = await issue(flow, controls, rng.randrange(2))
        i, j = rng.randrange(2), rng.randrange(2)
        async with attach(controls[i], gateways[j], sid) as echo:
            await echo(f"connection-{n}".encode())
        pairs.add((i, j))
        assert not await gateways[1 - j].state.gateway.locks.is_attached(sid)
        response = await controls[1 - i].post(f"sessions/{sid}/close", json={})
        assert response.status_code == 200
    assert len(pairs) == 4 and (await flow.grant()).used_count == 100


async def test_concurrent_attach_renew_release_and_reconnect(cluster, flow):
    controls, gateways = cluster
    sid = await issue(flow, controls, 0)
    async with attach(controls[0], gateways[0], sid) as echo:
        async with flow.factory() as db:
            row = await db.get(SessionModel, sid)
            assert row.owner_instance_id == gateways[0].state.gateway.config.INSTANCE_ID
            heartbeat = row.last_heartbeat_at
        async with attach(controls[1], gateways[1], sid, reject=4409):
            await echo(b"still live")
        async with asyncio.timeout(5):
            while True:
                async with flow.factory() as db:
                    if (await db.get(SessionModel, sid)).last_heartbeat_at > heartbeat:
                        break
                await asyncio.sleep(0.05)
    async with flow.factory() as db:
        assert (await db.get(SessionModel, sid)).owner_instance_id is None
    async with attach(controls[0], gateways[1], sid) as echo:
        await echo(b"reconnected")
    assert (await flow.grant()).used_count == 1


async def test_dispatch_failure_does_not_charge_or_leak_lease(cluster, flow, monkeypatch):
    controls, gateways = cluster
    sid = await issue(flow, controls, 0)
    scheduler = gateways[0].state.session_service.connector_scheduler
    monkeypatch.setattr(
        scheduler,
        "dispatch",
        AsyncMock(side_effect=SshChannelError("SSH_CONNECT_FAILED", "unavailable")),
    )
    async with attach(controls[1], gateways[0], sid, reject=1011):
        pass
    assert (await flow.grant()).used_count == 0
    assert not await gateways[1].state.gateway.locks.is_attached(sid)
    async with flow.factory() as db:
        row = await db.get(SessionModel, sid)
        assert row.owner_instance_id is None and row.status == "closed"
        assert row.close_reason == "CONNECTOR_OPEN_FAILED"


async def test_renewal_loss_stops_old_stream_and_preserves_new_lease(cluster, flow):
    controls, gateways = cluster
    sid = await issue(flow, controls, 0)
    runtime = gateways[1].state.gateway
    async with attach(controls[0], gateways[0], sid, lost=True) as echo:
        await echo(b"before lease loss")
        await runtime.redis.getdel(runtime.locks.prefix + sid)
        replacement = await runtime.locks.acquire(sid, runtime.config.INSTANCE_ID, 30)
        assert replacement
    assert await runtime.locks.release(sid, replacement)
    assert not gateways[0].state.session_service.connector_scheduler._runtime.active_ids()


async def test_crash_expiry_and_stale_writer(redis_url):
    runtime = gateway_coordination.GatewayRuntime(
        Settings(SERVICE_ROLE="gateway", REDIS_URL=redis_url)
    )
    try:
        for locks in (MemorySessionAttachLock(), RedisSessionAttachLock(runtime.redis)):
            sid = uuid4().hex
            stale = await locks.acquire(sid, "lost", 1)
            assert stale and not await locks.acquire(sid, "other", 10)
            async with asyncio.timeout(4):
                while await locks.is_attached(sid):
                    await asyncio.sleep(0.05)
            new = await locks.acquire(sid, "other", 10)
            assert new and not await locks.renew(sid, stale, 10)
            assert not await locks.release(sid, stale)
            assert await locks.get_owner(sid) == {"owner_instance_id": "other"}
            assert await locks.renew(sid, new, 10)
            assert await locks.release(sid, new)
    finally:
        await runtime.redis.aclose()


async def test_startup_and_competing_reapers(redis_url, flow):
    factory = flow.factory

    def replica():
        return gateway_coordination.GatewayRuntime(
            Settings(SERVICE_ROLE="gateway", REDIS_URL=redis_url), factory
        )

    a, b, c = replica(), replica(), replica()
    dead, live, fresh, locked = [uuid4().hex for _ in range(4)]
    now = datetime.now(UTC)
    await a.registry.heartbeat()
    lease = await a.locks.acquire(locked, a.config.INSTANCE_ID, 60)
    async with factory.begin() as db:
        for sid in (dead, live, fresh, locked):
            db.add(
                SessionModel(
                    id=sid,
                    tenant_id="t",
                    subject_id="user",
                    asset_id="a",
                    account_id="root",
                    protocol="ssh",
                    status="active",
                    owner_instance_id=(b if sid == live else a).config.INSTANCE_ID,
                    last_heartbeat_at=now if sid == fresh else now - timedelta(minutes=5),
                )
            )
    await a.registry.deregister()
    async with b.lifespan(), c.lifespan():
        async with factory() as db:
            orphan = await db.get(SessionModel, dead)
            assert orphan.status == "closed" and orphan.closed_at
            assert orphan.close_reason == "gateway_instance_lost"
            for sid in (live, fresh, locked):
                assert (await db.get(SessionModel, sid)).status == "active"
        assert await a.locks.release(locked, lease)
        assert sum(await asyncio.gather(b.reaper.sweep(), c.reaper.sweep())) == 1
        async with factory() as db:
            events = (
                await db.scalars(
                    select(AuditEventModel).filter_by(event_type="session.zombie_reclaimed")
                )
            ).all()
            assert sorted(e.session_id for e in events) == sorted([dead, locked])
            assert (await verify_tenant_chain(db, tenant_id="t")).ok
    assert not await a.registry.is_alive(b.config.INSTANCE_ID)
    await a.redis.aclose()


async def test_graphical_claim_tracks_gateway_until_close(cluster, flow, tmp_path):
    controls, gateways = cluster
    await flow.approve(1, "rdp", asset="desktop")
    response = await controls[0].post("sessions/graphical-token", json=flow.scope)
    assert response.status_code == 201
    ticket = response.json()
    gateway = gateways[1]
    sid = ticket["session_id"]
    seen = []

    async def stream(websocket, *, on_ready, **kwargs):
        await on_ready("graphical-ready")
        async with flow.factory() as db:
            row = await db.get(SessionModel, sid)
            seen.append((row.status, row.owner_instance_id))
        seen.append(await gateways[0].state.gateway.locks.get_owner(sid))

    proxy = AsyncMock()
    proxy.run = stream
    gateway.dependency_overrides[routes.get_graphical_websocket_proxy] = lambda: proxy
    gateway.dependency_overrides[routes.get_graphical_resolver] = FakeGraphicalResolver
    gateway.dependency_overrides[routes.get_graphical_recording_coordinator] = lambda: (
        GraphicalRecordingCoordinator(
            session_factory=flow.factory, store=LocalGraphicalRecordingStore(tmp_path)
        )
    )
    incoming = asyncio.Queue()
    await incoming.put({"type": "websocket.connect"})
    await incoming.put({"type": "websocket.receive", "text": json.dumps(
        {"type": "auth", "ticket": ticket["ws_ticket"]})})
    await gateway(
        {
            "type": "websocket",
            "path": f"/api/v1/sessions/graphical/{ticket['lease_id']}/ws",
            "scheme": "ws",
            "headers": [],
            "query_string": b"",
            "client": ("127.0.0.1", 12345),
            "server": ("test", 80),
            "subprotocols": [],
        },
        incoming.get,
        AsyncMock(),
    )
    owner = gateway.state.gateway.config.INSTANCE_ID
    assert seen == [("active", owner), {"owner_instance_id": owner}]
    assert not await gateways[0].state.gateway.locks.is_attached(sid)
    async with flow.factory() as db:
        row = await db.get(SessionModel, sid)
        assert row.status == "closed" and row.owner_instance_id is None


async def test_role_routes(cluster):
    controls, gateways = cluster
    for target, rest, ws in [
        (app, True, True),
        (controls[0]._transport.app, True, False),
        (gateways[0], False, True),
    ]:
        paths = target.openapi()["paths"]
        assert ("/api/v1/sessions/{session_id}/ws-ticket" in paths) == rest
        assert {"/health", "/health/ready"}.issubset(paths)
        for path in (
            "sessions/s/terminal/ws",
            "sessions/s/observe",
            "sessions/graphical/g/ws",
            "session-sharing/joins/j/ws",
        ):
            scope = {"type": "websocket", "path": "/api/v1/" + path, "root_path": ""}
            assert any(route.matches(scope)[0].name == "FULL" for route in target.routes) == ws


async def test_control_save_preserves_gateway_and_concurrent_audit(cluster, flow):
    controls, _ = cluster
    sid = await issue(flow, controls, 0)
    store = SqlAlchemySessionStore(session_factory=flow.factory)
    stale = await store.get(sid)
    stamp = datetime.now(UTC)
    async with flow.factory.begin() as db:
        row = await db.get(SessionModel, sid)
        row.owner_instance_id, row.attach_id = "gw", "generation"
        row.last_heartbeat_at, row.close_reason = stamp, "gateway_instance_lost"
        row.audit_event_ids = [*row.audit_event_ids, "gateway"]
    stale.audit_event_ids.append("control")
    await store.save(stale)
    saved = await store.get(sid)
    assert (saved.owner_instance_id, saved.attach_id) == ("gw", "generation")
    assert (saved.last_heartbeat_at, saved.close_reason) == (stamp, "gateway_instance_lost")
    assert saved.audit_event_ids[-2:] == ["gateway", "control"]


async def test_redis_renewal_error_stops_stream(cluster, flow, monkeypatch):
    controls, gateways = cluster
    sid = await issue(flow, controls, 0)
    runtime = gateways[0].state.gateway
    async with attach(controls[0], gateways[0], sid, lost=True) as echo:
        await echo(b"before redis error")
        monkeypatch.setattr(runtime.locks, "renew", AsyncMock(side_effect=redis.ConnectionError()))
    assert not await runtime.locks.is_attached(sid)
    assert not gateways[0].state.session_service.connector_scheduler._runtime.active_ids()
    async with flow.factory() as db:
        assert (await db.get(SessionModel, sid)).attach_id is None


async def test_cross_replica_duplicate_ticket(cluster, flow):
    controls, gateways = cluster
    sid = await issue(flow, controls, 0)
    issued = await controls[0].post(f"sessions/{sid}/ws-ticket")
    async with (
        attach(controls[0], gateways[0], sid, issued=issued) as echo,
        attach(controls[1], gateways[1], sid, issued=issued, reject=4401),
    ):
        await echo(b"still attached")


async def test_skew_within_grace_keeps_session(cluster, flow):
    _, gateways = cluster
    runtime = gateways[0].state.gateway
    sid = uuid4().hex
    runtime.reaper.grace = 60
    async with flow.factory.begin() as db:
        db.add(SessionModel(id=sid, tenant_id="t", subject_id="1", asset_id="a", account_id="b",
                            protocol="ssh", status="active", owner_instance_id="missing",
                            last_heartbeat_at=datetime.now(UTC) - timedelta(seconds=55)))
    assert await runtime.reaper.sweep() == 0
    async with flow.factory() as db:
        assert (await db.get(SessionModel, sid)).status == "active"


async def test_first_renewal_failure_rolls_back_claim(cluster, flow, monkeypatch):
    controls, gateways = cluster
    sid = await issue(flow, controls, 0)
    runtime = gateways[0].state.gateway
    monkeypatch.setattr(runtime.locks, "renew", AsyncMock(return_value=False))
    async with attach(controls[0], gateways[0], sid, reject=4409):
        pass
    async with flow.factory() as db:
        row = await db.get(SessionModel, sid)
        assert row.owner_instance_id is None and row.attach_id is None
    assert not await runtime.locks.is_attached(sid)


async def test_parallel_control_saves_keep_both_audit_appends(audit_db):
    store = SqlAlchemySessionStore(session_factory=audit_db)
    async with audit_db.begin() as db:
        db.add(SessionModel(id="parallel", tenant_id="t", subject_id="1", asset_id="a",
                            account_id="root", protocol="ssh", status="active",
                            owner_instance_id="gateway", audit_event_ids=["original"]))
    left = await store.get("parallel")
    right = await store.get("parallel")
    left.audit_event_ids.append("left")
    right.audit_event_ids.append("right")
    await asyncio.gather(store.save(left), store.save(right))
    result = await store.get("parallel")
    assert result.owner_instance_id == "gateway"
    assert sorted(result.audit_event_ids) == ["left", "original", "right"]
