"""W6-01：系统 ssh / scp → JanusGate 原生网关 → CI ``openssh-target`` 容器。

授权、凭据解析、主机密钥固定全部走生产实现；只有 Redis 限流用内存替身。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import asyncssh
import pytest
from sqlalchemy import select, update

from app.api.audits.chain_verification import verify_tenant_chain
from app.api.sessions import routes
from app.connectors.host_key_trust import HostKeyTrustStore
from app.connectors.session_runtime import (
    ConnectorRuntimeScheduler,
    ConnectorSessionRuntime,
    build_production_session_resolver,
)
from app.connectors.ssh_hostkey import scan_host_key
from app.core.config import Settings, settings
from app.core.security import hash_password
from app.graphical.recording import LocalGraphicalRecordingStore
from app.models.asset import Asset, Platform
from app.models.asset_tree import AssetPermissionModel
from app.models.audit import AuditEventModel
from app.models.session import SessionModel
from app.models.session_recording import SessionRecording
from app.models.user import User
from app.services.gateway_coordination import GatewayRuntime
from app.services.session_observation import session_observation_broker
from app.services.terminal_recording import verified_cast
from app.ssh_gateway.server import SshGateway
from tests.memory_redis import MemoryRedis
from tests.ssh_client_support import OpenSsh, Terminal
from tests.w4_grant_support import flow as flow

pytestmark = pytest.mark.real_targets

PASSWORD = "Gateway-Passw0rd!"
SPEC = "jgtgw@jgtqa-bash@1"
REAL_POLICY_CLIENT = routes._tenant_policy_client


class Client(OpenSsh):
    def __init__(self, tmp, gateway):
        super().__init__(tmp, PASSWORD)
        self.gateway = gateway

    @property
    def port(self):
        return self.gateway.port


@pytest.fixture
async def stack(flow, monkeypatch, tmp_path):
    host = os.getenv("JANUSGATE_REAL_SSH_HOST", "127.0.0.1")
    port = int(os.getenv("JANUSGATE_REAL_SSH_PORT", "8222"))
    presented = await scan_host_key(host, port)
    expected = os.environ["JANUSGATE_REAL_SSH_HOST_KEY"].split()[:2]
    assert presented.public_key.split()[:2] == expected
    await HostKeyTrustStore(flow.factory).approve_presented(
        tenant_id="t", asset_id="1", host=host, port=port,
        public_key=presented.public_key, fingerprint=presented.fingerprint,
    )
    async with flow.factory.begin() as db:
        db.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        await db.flush()
        db.add(Asset(id=1, name="QA", tenant_id="t", platform_id=1, address=host, port=port))
        db.add(
            User(
                id=7, username="jgtgw", tenant_id="t", is_superuser=True,
                password_hash=hash_password(PASSWORD),
            )
        )
        db.add(
            AssetPermissionModel(
                id=uuid4().hex, tenant_id="t", subject_id="7",
                resource_type="asset", resource_id="1",
            )
        )
    flow.as_user("admin", "accounts:write")
    account = await flow.client.post(
        "accounts/",
        json={
            "asset_id": 1, "username": "jgtqa-bash", "credential_source": "inline",
            "private_key": Path(os.environ["JANUSGATE_REAL_SSH_KEY"]).read_text(),
        },
    )
    assert account.status_code == 201
    original = flow.as_user
    flow.as_user = lambda name, *perms: original("7" if name == "user" else name, *perms)

    async def approve(limit=None):
        await flow.approve(limit, asset="1", account=str(account.json()["id"]))

    runtime = ConnectorSessionRuntime(
        build_production_session_resolver(session_factory=flow.factory),
        session_factory=flow.factory,
    )
    service = routes._session_gateway_service
    monkeypatch.setattr(service, "connector_scheduler", ConnectorRuntimeScheduler(runtime))
    monkeypatch.setattr(routes, "_tenant_policy_client", REAL_POLICY_CLIENT)
    monkeypatch.setattr(settings, "GRAPHICAL_RECORDING_ROOT", str(tmp_path / "recordings"))
    config = Settings(SSH_GATEWAY_ENABLED=True, SSH_GATEWAY_HOST="127.0.0.1", SSH_GATEWAY_PORT=0)
    redis = MemoryRedis()

    async def aclose():
        pass

    redis.aclose = aclose
    gateway = SshGateway(
        config,
        runtime=GatewayRuntime(config, flow.factory),
        service=lambda: service,
        broker=lambda: session_observation_broker,
        session_factory=flow.factory,
        redis_factory=lambda: redis,
    )
    await gateway.start()
    try:
        yield Client(tmp_path, gateway), approve, runtime
    finally:
        await gateway.stop()
        assert not runtime.active_ids()


async def sessions(flow):
    async with flow.factory() as db:
        return list(await db.scalars(select(SessionModel).order_by(SessionModel.created_at)))


async def sealed_casts(flow):
    async with flow.factory() as db:
        recordings = list(await db.scalars(select(SessionRecording).order_by(SessionRecording.id)))
    store = LocalGraphicalRecordingStore(settings.GRAPHICAL_RECORDING_ROOT, terminal=True)
    casts = []
    for recording in recordings:
        async with flow.ledger() as db:
            data = await verified_cast(db, recording, store)
        assert hashlib.sha256(data).hexdigest() == recording.content_sha256
        casts.append(data)
    return casts


async def test_exec_scp_and_interactive_shell_are_recorded(flow, stack):
    client, approve, _ = stack
    await approve()
    code, out, err = await client.ssh(SPEC, "id -un")
    assert (code, out) == (0, b"jgtqa-bash\n"), err

    payload = os.urandom(400_000)
    source, fetched = client.tmp / "payload", client.tmp / "fetched"
    source.write_bytes(payload)
    remote = f"/tmp/jg-w601-{uuid4().hex}"
    code, _, err = await client.scp(SPEC, str(source), ":" + remote)
    assert code == 0, err
    code, _, err = await client.scp(SPEC, ":" + remote, str(fetched))
    assert code == 0, err
    assert fetched.read_bytes() == payload
    code, out, err = await client.ssh(SPEC, f"sha256sum {remote}")
    assert out.split()[0].decode() == hashlib.sha256(payload).hexdigest(), err

    async with Terminal(client, SPEC) as term:
        await term.expect(b"$ ")
        term.resize(111, 33)
        await asyncio.sleep(0.5)
        term.send(b"stty size\r")
        await term.expect(b"33 111")
        term.send(b"exit\r")
        assert await asyncio.wait_for(term.process.wait(), 10) == 0

    casts = await sealed_casts(flow)
    assert len(casts) == 5 and any(b"33 111" in cast for cast in casts)
    frames = [json.loads(line) for line in casts[-1].splitlines()]
    assert any(frame[1:] == ["r", "111x33"] for frame in frames[1:])
    async with flow.ledger() as db:
        kinds = set(await db.scalars(select(AuditEventModel.event_type)))
        report = await verify_tenant_chain(db, tenant_id="t")
    assert report.ok, report.issues
    assert {
        "auth.login.succeeded", "session.native_ssh.opened", "session.file_transfer",
        "session.recording.sealed", "session.closed",
    } <= kinds
    assert all(s.status == "closed" for s in await sessions(flow))


async def test_wrong_password_is_rejected(flow, stack):
    client, approve, _ = stack
    await approve()
    code, _, err = await client.ssh(SPEC, "id", password="wrong-qa-password")
    assert code == 255 and "Permission denied" in err
    assert not await sessions(flow)
    assert (await flow.grant()).used_count == 0


async def test_single_use_jit_grant_is_consumed(flow, stack):
    client, approve, _ = stack
    await approve(1)
    assert (await client.ssh(SPEC, "true"))[0] == 0
    assert (await flow.grant()).used_count == 1
    code, _, err = await client.ssh(SPEC, "true")
    assert code == 255 and "not found" in err
    assert (await flow.grant()).used_count == 1


async def test_force_terminate_leaves_no_target_process(flow, stack):
    client, approve, runtime = stack
    await approve()
    marker = "jgw601" + uuid4().hex[:8]
    async with Terminal(client, SPEC) as term:
        await term.expect(b"$ ")
        term.send(f"bash -c 'exec -a {marker} sleep 300'\r".encode())
        await term.expect(b"sleep 300")
        async with flow.factory.begin() as db:
            await db.execute(
                update(SessionModel).values(
                    status="closed", closed_at=datetime.now(UTC),
                    failure_reason="ADMIN_TERMINATED", close_reason="ADMIN_TERMINATED",
                )
            )
        await term.expect(b"session terminated: ADMIN_TERMINATED")
        assert await asyncio.wait_for(term.process.wait(), 10) == 255
    assert not runtime.active_ids()

    host = os.getenv("JANUSGATE_REAL_SSH_HOST", "127.0.0.1")
    port = int(os.getenv("JANUSGATE_REAL_SSH_PORT", "8222"))
    async with asyncssh.connect(
        host, port, username="jgtqa-sh", password=os.environ["JANUSGATE_CI_SSH_PASSWORD"],
        known_hosts=None, client_keys=None, agent_path=None, config=None,
    ) as observer:
        async with asyncio.timeout(10):
            # 另一个账号观察：被终止账号的 sshd 与子进程都应消失。
            while (
                await observer.run(f"pgrep -u jgtqa-bash -x sshd; pgrep -f '^{marker}'")
            ).stdout.strip():
                await asyncio.sleep(0.2)
    await sealed_casts(flow)
