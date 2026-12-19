"""Phase 4 automation scheduling API contract tests."""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.main import app
from app.models.account import Account
from app.models.asset import Asset, Platform
from app.models.automation import AutomationJobRun
from app.models.zone import Zone, ZoneGateway
from app.rbac.permissions import expand_legacy_admin_permissions


class RecordingRedisStream:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str], int | None]] = []
        self.groups: list[tuple[str, str, str, bool]] = []

    async def xgroup_create(
        self,
        name: str,
        groupname: str,
        *,
        id: str = "$",
        mkstream: bool = False,
    ) -> None:
        self.groups.append((name, groupname, id, mkstream))

    async def xadd(
        self,
        name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        self.calls.append((name, fields, maxlen))
        return "1700000000000-0"


def install_user(*, tenant_id: str, permissions: list[str]) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": tenant_id,
        "organization_id": None,
        "team_id": None,
        "project_id": None,
        "permissions": list(expand_legacy_admin_permissions(permissions)),
    }


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def install_db(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db


async def seed_account(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name="prod-linux", address="203.0.113.10", platform_id=1, tenant_id="tenant-a"))
        session.add(
            Account(
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol="ssh",
                secret_id="sec_tenant_a_deploy",
            )
        )
        await session.commit()


async def seed_job_runs(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add_all(
            [
                AutomationJobRun(
                    message_id="1700000000000-0",
                    tenant_id="tenant-a",
                    job_type="ansible.playbook",
                    status="completed",
                    requested_by="user-1",
                    playbook_name="linux-baseline.yml",
                    check_mode=True,
                    target_count=2,
                ),
                AutomationJobRun(
                    message_id="1700000000001-0",
                    tenant_id="tenant-b",
                    job_type="ansible.playbook",
                    status="failed",
                    requested_by="user-2",
                    playbook_name="other-tenant.yml",
                    check_mode=False,
                    target_count=1,
                    error_code="ANSIBLE_PLAYBOOK_FAILED",
                ),
            ]
        )
        await session.commit()


def test_asset_scan_scheduling_api_enqueues_tenant_scoped_job() -> None:
    stream = RecordingRedisStream()
    app.dependency_overrides[get_redis] = lambda: stream

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        response = client.post(
            "/api/v1/automation/jobs/asset-scans",
            json={"asset_id": 42, "scan_profile": "ssh-baseline"},
        )

    app.dependency_overrides.clear()

    assert response.status_code == 202
    assert response.json() == {
        "job_id": "1700000000000-0",
        "job_type": "asset.scan",
        "status": "queued",
    }
    assert len(stream.calls) == 1
    stream_name, fields, maxlen = stream.calls[0]
    assert stream_name == "janusgate:automation:jobs"
    assert maxlen == 10_000
    assert fields["tenant_id"] == "tenant-a"
    assert fields["job_type"] == "asset.scan"
    assert fields["requested_by"] == "user-1"
    assert json.loads(fields["payload_json"]) == {
        "asset_id": 42,
        "scan_profile": "ssh-baseline",
    }
    assert "secret" not in json.dumps(fields).lower()


def test_asset_scan_scheduling_api_requires_automation_write_permission() -> None:
    app.dependency_overrides[get_redis] = lambda: RecordingRedisStream()

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:read"])
        response = client.post(
            "/api/v1/automation/jobs/asset-scans",
            json={"asset_id": 42, "scan_profile": "ssh-baseline"},
        )

    app.dependency_overrides.clear()

    assert response.status_code == 403


def test_playbook_scheduling_api_enqueues_secret_free_job() -> None:
    stream = RecordingRedisStream()
    app.dependency_overrides[get_redis] = lambda: stream

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        response = client.post(
            "/api/v1/automation/jobs/playbooks",
            json={
                "playbook_name": "linux-baseline.yml",
                "target_asset_ids": [42, 43],
                "check_mode": True,
            },
        )

    app.dependency_overrides.clear()

    assert response.status_code == 202
    assert response.json() == {
        "job_id": "1700000000000-0",
        "job_type": "ansible.playbook",
        "status": "queued",
    }
    assert len(stream.calls) == 1
    _, fields, _ = stream.calls[0]
    assert fields["tenant_id"] == "tenant-a"
    assert fields["job_type"] == "ansible.playbook"
    assert fields["requested_by"] == "user-1"
    assert json.loads(fields["payload_json"]) == {
        "check_mode": True,
        "playbook_name": "linux-baseline.yml",
        "target_asset_ids": [42, 43],
    }
    assert "secret" not in json.dumps(fields).lower()


def test_playbook_scheduling_api_rejects_extra_sensitive_fields() -> None:
    stream = RecordingRedisStream()
    app.dependency_overrides[get_redis] = lambda: stream

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        response = client.post(
            "/api/v1/automation/jobs/playbooks",
            json={
                "playbook_name": "linux-baseline.yml",
                "target_asset_ids": [42],
                "extra_vars": {"password": "should-not-enter-queue"},
            },
        )

    app.dependency_overrides.clear()

    assert response.status_code == 422
    assert stream.calls == []


@pytest.mark.asyncio
async def test_credential_rotation_job_api_enqueues_scoped_account(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_account(session_factory)
    stream = RecordingRedisStream()
    app.dependency_overrides[get_redis] = lambda: stream

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        response = client.post(
            "/api/v1/automation/jobs/credential-rotations",
            json={"account_id": 1, "reason": "quarterly rotation"},
        )

    app.dependency_overrides.clear()

    assert response.status_code == 202
    assert response.json() == {
        "job_id": "1700000000000-0",
        "job_type": "credential.rotate",
        "status": "queued",
    }
    assert len(stream.calls) == 1
    _, fields, _ = stream.calls[0]
    assert fields["tenant_id"] == "tenant-a"
    assert fields["job_type"] == "credential.rotate"
    assert fields["requested_by"] == "user-1"
    assert json.loads(fields["payload_json"]) == {
        "account_id": 1,
        "reason": "quarterly rotation",
    }
    assert "secret" not in json.dumps(fields).lower()


@pytest.mark.asyncio
async def test_account_remove_job_api_enqueues_secret_free_ssh_account(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_account(session_factory)
    stream = RecordingRedisStream()
    app.dependency_overrides[get_redis] = lambda: stream

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        response = client.post(
            "/api/v1/automation/jobs/account-removes",
            json={"account_id": 1},
        )

    app.dependency_overrides.clear()

    assert response.status_code == 202
    assert response.json() == {
        "job_id": "1700000000000-0",
        "job_type": "account.remove",
        "status": "queued",
    }
    assert json.loads(stream.calls[0][1]["payload_json"]) == {"account_id": 1}
    assert "secret" not in json.dumps(stream.calls[0][1]).lower()


@pytest.mark.asyncio
async def test_account_gather_job_api_enqueues_asset_only_payload(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_account(session_factory)
    stream = RecordingRedisStream()
    app.dependency_overrides[get_redis] = lambda: stream

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        response = client.post(
            "/api/v1/automation/jobs/account-gathers",
            json={"asset_id": 1},
        )

    app.dependency_overrides.clear()

    assert response.status_code == 202
    assert response.json() == {
        "job_id": "1700000000000-0",
        "job_type": "account.gather",
        "status": "queued",
    }
    assert json.loads(stream.calls[0][1]["payload_json"]) == {"asset_id": 1}
    assert "secret" not in json.dumps(stream.calls[0][1]).lower()


@pytest.mark.asyncio
async def test_account_check_job_api_enqueues_secret_free_payload(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_account(session_factory)
    stream = RecordingRedisStream()
    app.dependency_overrides[get_redis] = lambda: stream

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        response = client.post(
            "/api/v1/automation/jobs/account-checks",
            json={"account_id": 1},
        )

    app.dependency_overrides.clear()

    assert response.status_code == 202
    assert response.json() == {
        "job_id": "1700000000000-0",
        "job_type": "account.check",
        "status": "queued",
    }
    assert len(stream.calls) == 1
    fields = stream.calls[0][1]
    assert fields["job_type"] == "account.check"
    assert json.loads(fields["payload_json"]) == {"account_id": 1}
    assert "secret" not in json.dumps(fields).lower()


@pytest.mark.asyncio
async def test_account_change_secret_job_api_uses_rotation_executor_contract(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_account(session_factory)
    stream = RecordingRedisStream()
    app.dependency_overrides[get_redis] = lambda: stream

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        response = client.post(
            "/api/v1/automation/jobs/account-change-secrets",
            json={"account_id": 1, "reason": "紧急轮换"},
        )

    app.dependency_overrides.clear()

    assert response.status_code == 202
    assert response.json() == {
        "job_id": "1700000000000-0",
        "job_type": "account.change_secret",
        "status": "queued",
    }
    assert len(stream.calls) == 1
    fields = stream.calls[0][1]
    assert fields["job_type"] == "account.change_secret"
    assert json.loads(fields["payload_json"]) == {
        "account_id": 1,
        "reason": "紧急轮换",
    }
    serialized = json.dumps(fields).lower()
    assert "secret_id" not in serialized
    assert "plaintext" not in serialized


@pytest.mark.asyncio
async def test_credential_rotation_job_api_rejects_cross_tenant_account(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_account(session_factory)
    stream = RecordingRedisStream()
    app.dependency_overrides[get_redis] = lambda: stream

    with TestClient(app) as client:
        install_user(tenant_id="tenant-b", permissions=["automation:write"])
        response = client.post(
            "/api/v1/automation/jobs/credential-rotations",
            json={"account_id": 1, "reason": "should not cross tenant"},
        )

    app.dependency_overrides.clear()

    assert response.status_code == 404
    assert response.json()["code"] == "ACCOUNT_NOT_FOUND"
    assert stream.calls == []


@pytest.mark.asyncio
async def test_job_runs_api_lists_only_current_tenant_runs_without_payload(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_job_runs(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:read"])
        response = client.get("/api/v1/automation/jobs/runs")

    app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {
                "message_id": "1700000000000-0",
                "job_type": "ansible.playbook",
                "status": "completed",
                "requested_by": "user-1",
                "playbook_name": "linux-baseline.yml",
                "check_mode": True,
                "target_count": 2,
                "error_code": None,
                "reason": None,
            }
        ],
        "total": 1,
    }
    assert "payload" not in json.dumps(response.json()).lower()
    assert "stdout" not in json.dumps(response.json()).lower()
    assert "stderr" not in json.dumps(response.json()).lower()


@pytest.mark.asyncio
async def test_job_runs_api_requires_automation_read_permission(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_job_runs(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        response = client.get("/api/v1/automation/jobs/runs")

    app.dependency_overrides.clear()

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_account_gateway_verify_job_requires_zone_gateway_membership(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_account(session_factory)
    stream = RecordingRedisStream()
    app.dependency_overrides[get_redis] = lambda: stream

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        rejected = client.post(
            "/api/v1/automation/jobs/account-gateway-verifies",
            json={"account_id": 1},
        )
    async with session_factory() as session:
        session.add(Zone(id=1, tenant_id="tenant-a", name="dmz"))
        session.add(ZoneGateway(id=1, tenant_id="tenant-a", zone_id=1, asset_id=1))
        await session.commit()
    with TestClient(app) as client:
        accepted = client.post(
            "/api/v1/automation/jobs/account-gateway-verifies",
            json={"account_id": 1},
        )

    app.dependency_overrides.clear()

    assert rejected.status_code == 400
    assert rejected.json()["detail"] == "该账号不是网关账号"
    assert accepted.status_code == 202
    assert accepted.json()["job_type"] == "account.verify_gateway"
    assert json.loads(stream.calls[0][1]["payload_json"]) == {"account_id": 1}
    assert "password" not in json.dumps(stream.calls[0][1]).lower()


@pytest.mark.asyncio
async def test_account_backup_job_api_enqueues_account_id_only(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_account(session_factory)
    stream = RecordingRedisStream()
    app.dependency_overrides[get_redis] = lambda: stream

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        response = client.post(
            "/api/v1/automation/jobs/account-backups",
            json={"account_id": 1},
        )

    app.dependency_overrides.clear()

    assert response.status_code == 202
    assert response.json()["job_type"] == "account.backup"
    assert "ciphertext" not in response.json()
    assert json.loads(stream.calls[0][1]["payload_json"]) == {"account_id": 1}


def test_asset_scan_enqueue_returns_503_when_redis_is_down() -> None:
    class _Down:
        async def xgroup_create(self, *args: object, **kwargs: object) -> None:
            del args, kwargs
            raise RedisConnectionError("redis down secret-host")

        async def xadd(self, *args: object, **kwargs: object) -> str:
            del args, kwargs
            raise AssertionError("xadd must not run")

    app.dependency_overrides[get_redis] = lambda: _Down()
    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["automation:write"])
        response = client.post(
            "/api/v1/automation/jobs/asset-scans",
            json={"asset_id": 42, "scan_profile": "ssh-baseline"},
        )
    app.dependency_overrides.clear()

    assert response.status_code == 503
    assert response.status_code != 202
    body = response.json()
    assert body["code"] == "AUTOMATION_QUEUE_UNAVAILABLE"
    assert body["detail"] == "AUTOMATION_QUEUE_UNAVAILABLE"
    assert "secret-host" not in response.text
    assert "Traceback" not in response.text
