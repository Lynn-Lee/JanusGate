"""#t78a 操作日志、改密日志和作业终态写入钩子。"""
from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.audits.service import audit_service
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.account import Account, CredentialRotation
from app.models.asset import Asset, Platform
from app.models.audit import AuditEventModel
from app.observability.metrics import metrics_registry
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.ansible_adhoc import AnsibleAdhocRun, AnsibleAdhocWorkerHandler
from app.services.ansible_playbook import (
    AnsiblePlaybookRun,
    AnsiblePlaybookWorkerHandler,
)
from app.services.credential_rotation import (
    CredentialRotateWorkerHandler,
    CredentialRotationResult,
    CredentialRotationWorker,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
PRIVATE_KEY = "-----BEGIN PRIVATE KEY-----\nnot-a-real-key-material"
ACCOUNT_SECRET = "plaintext-password-do-not-log"
ROTATED_SECRET = "rotated-plaintext-password-do-not-log"
ROTATION_SECRET = "sec_do_not_log_plaintext"
ASSET_CREDENTIAL = "legacy-password-do-not-log"
SECRET_MARKERS = (
    PRIVATE_KEY,
    "not-a-real-key-material",
    "BEGIN PRIVATE KEY",
    ACCOUNT_SECRET,
    ROTATED_SECRET,
    ROTATION_SECRET,
    f"{ROTATION_SECRET}:v2",
    ASSET_CREDENTIAL,
)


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


def install_user(*, tenant_id: str) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": tenant_id,
        "permissions": list(expand_legacy_admin_permissions(
            ["assets:read", "assets:write", "admin", "audit:read"]
        )),
    }


class RecordingPlaybookRunner:
    async def run(self, playbook: AnsiblePlaybookRun) -> None:
        del playbook


class FailingPlaybookRunner:
    async def run(self, playbook: AnsiblePlaybookRun) -> None:
        del playbook
        raise ValueError("ANSIBLE_PLAYBOOK_FAILED")


class RecordingAdhocRunner:
    async def run(self, adhoc: AnsibleAdhocRun) -> None:
        del adhoc


class FailingAdhocRunner:
    async def run(self, adhoc: AnsibleAdhocRun) -> None:
        del adhoc
        raise ValueError("ANSIBLE_ADHOC_FAILED")


class RecordingRotator:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    async def rotate(self, account: Account, rotation: CredentialRotation) -> CredentialRotationResult:
        del rotation
        if self.fail:
            raise ValueError("CONNECTOR_ROTATION_FAILED")
        return CredentialRotationResult(secret_id=f"{account.secret_id}:v2")


class CommitFailingSession:
    """业务查询仍走真实会话，commit 失败，用来证明失败时不写审计。"""

    def __init__(self, inner: AsyncSession) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)

    async def commit(self) -> None:
        raise RuntimeError("business commit failed")


async def _events(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: str,
    category: str | None = None,
) -> list[AuditEventModel]:
    async with factory() as session:
        statement = select(AuditEventModel).where(AuditEventModel.tenant_id == tenant_id)
        if category is not None:
            statement = statement.where(AuditEventModel.category == category)
        statement = statement.order_by(AuditEventModel.sequence_number.asc())
        return list((await session.execute(statement)).scalars().all())


def _blob(events: list[AuditEventModel]) -> str:
    return json.dumps(
        [
            {"message": event.message, "metadata": event.event_metadata, "action": event.action}
            for event in events
        ],
        ensure_ascii=False,
    )


def _assert_no_secrets(events: list[AuditEventModel]) -> None:
    blob = _blob(events)
    for marker in SECRET_MARKERS:
        assert marker not in blob


def _assert_chain(events: list[AuditEventModel]) -> None:
    previous: str | None = None
    for index, event in enumerate(events, start=1):
        assert event.sequence_number == index
        assert event.previous_event_hash == previous
        assert event.event_hash
        previous = event.event_hash


def _audit_failure_count() -> int:
    for line in metrics_registry.render().splitlines():
        if line.startswith("janusgate_audit_write_failures_total "):
            return int(line.rsplit(" ", 1)[1])
    raise AssertionError("missing audit failure counter")


async def _seed_job_assets(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(
            Asset(
                id=1,
                tenant_id="tenant-a",
                name="prod-linux-1",
                address="203.0.113.10",
                platform_id=1,
                port=22,
                username="deploy",
                credential=ASSET_CREDENTIAL,
                is_active=True,
            )
        )
        session.add(
            Asset(
                id=2,
                tenant_id="tenant-a",
                name="prod-linux-2",
                address="203.0.113.11",
                platform_id=1,
                port=22,
                username="deploy",
                credential=ASSET_CREDENTIAL,
                is_active=True,
            )
        )
        await session.commit()


async def _seed_rotation(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    requested_by: str = "user-1",
) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name="prod-linux", address="203.0.113.10", platform_id=1))
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol="ssh",
                secret_id=ROTATION_SECRET,
                rotation_policy="manual",
            )
        )
        session.add(
            CredentialRotation(
                id=1,
                tenant_id="tenant-a",
                account_id=1,
                status="scheduled",
                reason="quarterly",
                requested_by=requested_by,
                scheduled_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
        await session.commit()


async def test_playbook_and_adhoc_terminals_write_one_job_event(
    session_factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_job_assets(session_factory)
    playbook = AnsiblePlaybookWorkerHandler(
        session_factory=session_factory,
        runner=RecordingPlaybookRunner(),
    )
    await playbook(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={
            "playbook_name": "linux-baseline.yml",
            "target_asset_ids": [1, 2],
            "check_mode": True,
        },
        message_id="playbook-1",
    )
    adhoc = AnsibleAdhocWorkerHandler(session_factory=session_factory, runner=RecordingAdhocRunner())
    await adhoc(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={
            "module": "command",
            "args": "uptime",
            "target_asset_ids": [1],
            "check_mode": False,
        },
        message_id="adhoc-1",
    )

    listed, total = await audit_service.list_events(
        tenant_id="tenant-a",
        event_type=None,
        severity=None,
        limit=20,
        offset=0,
        categories=["job"],
    )
    assert total == 2
    assert [item.metadata["job_type"] for item in listed] == ["ansible.playbook", "job.adhoc"]
    assert [item.metadata["status"] for item in listed] == ["completed", "completed"]
    assert listed[0].metadata["target_count"] == 2
    assert listed[0].metadata["playbook_name"] == "linux-baseline.yml"
    assert listed[0].metadata["check_mode"] is True
    assert listed[1].metadata["target_count"] == 1
    assert listed[0].actor_id == "user-1"
    assert listed[0].previous_event_hash is None
    assert listed[1].previous_event_hash == listed[0].event_hash

    stored = await _events(audit_db, tenant_id="tenant-a", category="job")
    assert len(stored) == 2
    _assert_no_secrets(stored)
    _assert_chain(await _events(audit_db, tenant_id="tenant-a"))
    assert await _events(audit_db, tenant_id="tenant-b", category="job") == []

    install_user(tenant_id="tenant-a")
    client = TestClient(app)
    body = client.get("/api/v1/audits/job-logs")
    assert body.status_code == 200
    assert body.json()["total"] == 2
    filtered = client.get("/api/v1/audits/events?category=job")
    assert filtered.json()["total"] == 2
    install_user(tenant_id="tenant-b")
    assert client.get("/api/v1/audits/job-logs").json()["total"] == 0


async def test_playbook_and_adhoc_failures_write_one_job_event_each(
    session_factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_job_assets(session_factory)
    playbook = AnsiblePlaybookWorkerHandler(
        session_factory=session_factory,
        runner=FailingPlaybookRunner(),
    )
    with pytest.raises(ValueError, match="ANSIBLE_PLAYBOOK_FAILED"):
        await playbook(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={
                "playbook_name": "linux-baseline.yml",
                "target_asset_ids": [1],
                "check_mode": False,
            },
            message_id="playbook-failed",
        )
    adhoc = AnsibleAdhocWorkerHandler(session_factory=session_factory, runner=FailingAdhocRunner())
    with pytest.raises(ValueError, match="ANSIBLE_ADHOC_FAILED"):
        await adhoc(
            tenant_id="tenant-a",
            requested_by="",
            payload={
                "module": "command",
                "args": "uptime",
                "target_asset_ids": [1, 2],
                "check_mode": False,
            },
            message_id="adhoc-failed",
        )

    events = await _events(audit_db, tenant_id="tenant-a", category="job")
    assert [(event.event_metadata["job_type"], event.event_metadata["status"]) for event in events] == [
        ("ansible.playbook", "failed"),
        ("job.adhoc", "failed"),
    ]
    assert events[0].event_metadata["error_code"] == "ANSIBLE_PLAYBOOK_FAILED"
    assert events[1].actor_id == "system"
    assert events[1].event_metadata["target_count"] == 2
    _assert_no_secrets(events)
    _assert_chain(events)


async def test_due_rotation_success_and_failure_write_password_changes(
    session_factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_rotation(session_factory)
    async with session_factory() as session:
        worker = CredentialRotationWorker(session=session, rotator=RecordingRotator())
        processed = await worker.run_due_rotations(now=datetime.now(UTC), limit=10)
        account = await session.get(Account, 1)
    assert processed == 1
    assert account is not None
    assert account.secret_id == f"{ROTATION_SECRET}:v2"

    async with session_factory() as session:
        again = CredentialRotation(
            tenant_id="tenant-a",
            account_id=1,
            status="scheduled",
            reason="retry",
            requested_by="user-1",
            scheduled_at=datetime.now(UTC) - timedelta(minutes=1),
        )
        session.add(again)
        await session.commit()
        worker = CredentialRotationWorker(session=session, rotator=RecordingRotator(fail=True))
        failed = await worker.run_due_rotations(now=datetime.now(UTC), limit=10)
        account = await session.get(Account, 1)
    assert failed == 1
    assert account is not None
    assert account.secret_id == f"{ROTATION_SECRET}:v2"

    events = await _events(audit_db, tenant_id="tenant-a", category="password_change")
    assert [event.action for event in events] == ["credential.rotate", "credential.rotate"]
    assert [event.event_metadata["status"] for event in events] == ["completed", "failed"]
    assert events[0].event_metadata["protocol"] == "ssh"
    assert events[0].event_metadata["account_username"] == "deploy"
    assert events[0].event_metadata["asset_name"] == "prod-linux"
    assert events[1].event_metadata["asset_name"] == "prod-linux"
    assert "CONNECTOR_ROTATION_FAILED" not in _blob(events)
    assert events[0].actor_id == "user-1"
    assert events[0].resource_type == "account"
    assert "secret_id" not in events[0].event_metadata
    _assert_no_secrets(events)
    _assert_chain(await _events(audit_db, tenant_id="tenant-a"))
    assert await _events(audit_db, tenant_id="tenant-b", category="password_change") == []

    install_user(tenant_id="tenant-a")
    client = TestClient(app)
    assert client.get("/api/v1/audits/password-changes").json()["total"] == 2
    install_user(tenant_id="tenant-b")
    assert client.get("/api/v1/audits/password-changes").json()["total"] == 0


async def test_rotate_handler_success_and_failure_write_password_changes(
    session_factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_rotation(session_factory, requested_by="scheduler")
    handler = CredentialRotateWorkerHandler(
        session_factory=session_factory,
        rotator=RecordingRotator(),
    )
    await handler(
        tenant_id="tenant-a",
        requested_by="",
        payload={"account_id": 1, "reason": "queued"},
        message_id="rotate-ok",
    )
    failing = CredentialRotateWorkerHandler(
        session_factory=session_factory,
        rotator=RecordingRotator(fail=True),
    )
    await failing(
        tenant_id="tenant-a",
        requested_by="user-2",
        payload={"account_id": 1, "reason": "queued-again"},
        message_id="rotate-failed",
    )

    events = await _events(audit_db, tenant_id="tenant-a", category="password_change")
    assert [(event.event_metadata["status"], event.actor_id) for event in events] == [
        ("completed", "system"),
        ("failed", "user-2"),
    ]
    assert all(event.action == "credential.rotate" for event in events)
    assert events[0].event_metadata["account_username"] == "deploy"
    assert events[0].event_metadata["asset_name"] == "prod-linux"
    assert "CONNECTOR_ROTATION_FAILED" not in _blob(events)
    _assert_no_secrets(events)
    assert await _events(audit_db, tenant_id="tenant-b", category="password_change") == []


async def _seed_platform(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(
            Platform(id=1, name="Linux", category="host", asset_type="host", protocols='["ssh"]')
        )
        await session.commit()


async def test_asset_and_account_operations_write_tenant_scoped_operate_logs(
    session_factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await _seed_platform(session_factory)
    install_user(tenant_id="tenant-a")
    client = TestClient(app, headers={"reason": "approved maintenance"})

    rejected = client.post(
        "/api/v1/assets/",
        json={
            "name": "db-1",
            "address": "203.0.113.30",
            "platform_id": 1,
            "asset_type": "database",
            "port": 3306,
        },
    )
    assert rejected.status_code == 400
    assert await _events(audit_db, tenant_id="tenant-a", category="operate") == []

    created = client.post(
        "/api/v1/assets/",
        json={
            "name": "web-1",
            "address": "203.0.113.20",
            "platform_id": 1,
            "asset_type": "host",
            "port": 22,
            "server_ca": PRIVATE_KEY,
        },
    )
    assert created.status_code == 200, created.text
    asset_id = created.json()["id"]
    spare = client.post(
        "/api/v1/assets/",
        json={
            "name": "spare",
            "address": "203.0.113.21",
            "platform_id": 1,
            "asset_type": "host",
            "port": 22,
        },
    )
    assert spare.status_code == 200, spare.text
    updated = client.patch(f"/api/v1/assets/{asset_id}", json={"name": "web-1-renamed"})
    assert updated.status_code == 200, updated.text
    account = client.post(
        "/api/v1/accounts/",
        json={
            "asset_id": asset_id,
            "username": "deploy",
            "protocol": "ssh",
            "secret_id": ACCOUNT_SECRET,
        },
    )
    assert account.status_code == 201, account.text
    account_id = account.json()["id"]
    changed = client.patch(
        f"/api/v1/accounts/{account_id}",
        json={"secret_id": ROTATED_SECRET, "status": "active"},
    )
    assert changed.status_code == 200, changed.text
    scheduled = client.post(
        f"/api/v1/accounts/{account_id}/rotations",
        json={"reason": "quarterly rotation"},
    )
    assert scheduled.status_code == 201, scheduled.text
    deleted = client.delete(f"/api/v1/assets/{spare.json()['id']}")
    assert deleted.status_code == 200, deleted.text

    events = await _events(audit_db, tenant_id="tenant-a", category="operate")
    assert [event.action for event in events] == [
        "asset.create",
        "asset.create",
        "asset.update",
        "account.create",
        "account.update",
        "account.rotation.schedule",
        "asset.delete",
    ]
    assert events[0].actor_id == "user-1"
    assert events[0].actor_username == "alice"
    assert events[0].tenant_id == "tenant-a"
    assert events[0].event_metadata["resource_name"] == "web-1"
    assert events[2].event_metadata["resource_name"] == "web-1-renamed"
    assert events[2].event_metadata["changed_fields"] == ["name"]
    assert events[3].message == "创建账号 deploy"
    assert events[3].event_metadata["resource_name"] == "deploy"
    assert events[4].event_metadata["resource_name"] == "deploy"
    assert events[4].event_metadata["changed_fields"] == ["secret_id", "status"]
    assert events[5].event_metadata["resource_name"] == "deploy"
    assert events[5].event_metadata["protocol"] == "ssh"
    assert events[6].action == "asset.delete"
    assert events[6].event_metadata["resource_name"] == "spare"
    assert "secret_id" not in events[3].event_metadata
    _assert_no_secrets(events)
    _assert_chain(await _events(audit_db, tenant_id="tenant-a"))

    listed = client.get("/api/v1/audits/operate-logs")
    assert listed.status_code == 200
    assert listed.json()["total"] == 7
    install_user(tenant_id="tenant-b")
    foreign = client.get("/api/v1/audits/operate-logs")
    assert foreign.status_code == 200
    assert foreign.json()["total"] == 0
    assert await _events(audit_db, tenant_id="tenant-b") == []


async def test_audit_write_failure_keeps_business_success_and_logs(
    session_factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    install_db(session_factory)
    await _seed_platform(session_factory)
    async with session_factory() as session:
        session.add(
            Asset(id=1, tenant_id="tenant-a", name="prod", address="203.0.113.10", platform_id=1)
        )
        await session.commit()

    async def broken_create(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("audit store down")

    monkeypatch.setattr(audit_service, "create_event", broken_create)
    install_user(tenant_id="tenant-a")
    caplog.set_level(logging.ERROR, logger="app.api.audits.typed")
    client = TestClient(app)
    response = client.post(
        "/api/v1/accounts/",
        json={
            "asset_id": 1,
            "username": "deploy",
            "protocol": "ssh",
            "secret_id": ACCOUNT_SECRET,
        },
    )
    assert response.status_code == 201, response.text
    async with session_factory() as session:
        stored = await session.get(Account, response.json()["id"])
    assert stored is not None
    assert stored.secret_id == ACCOUNT_SECRET
    assert await _events(audit_db, tenant_id="tenant-a") == []
    assert _audit_failure_count() == 1
    assert "分类审计写入失败，业务结果保持成功" in caplog.text


async def test_business_commit_failure_writes_no_operate_audit(
    session_factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_platform(session_factory)
    async with session_factory() as session:
        session.add(
            Asset(id=1, tenant_id="tenant-a", name="prod", address="203.0.113.10", platform_id=1)
        )
        await session.commit()

    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            async def boom() -> None:
                raise RuntimeError("business commit failed")

            session.commit = boom  # type: ignore[method-assign]
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[get_db] = override_db
    install_user(tenant_id="tenant-a")
    client = TestClient(app, headers={"reason": "approved maintenance"})
    # C-7：未处理异常由安全头中间件兜底为统一 500，不再外抛；业务失败不留审计。
    response = client.post(
        "/api/v1/accounts/",
        json={
            "asset_id": 1,
            "username": "deploy",
            "protocol": "ssh",
            "secret_id": ACCOUNT_SECRET,
        },
    )
    assert response.status_code == 500
    assert response.json()["code"] == "INTERNAL_ERROR"
    assert "business commit failed" not in response.text
    async with session_factory() as session:
        rows = list((await session.execute(select(Account))).scalars().all())
    assert rows == []
    assert await _events(audit_db, tenant_id="tenant-a") == []
    assert _audit_failure_count() == 0


async def test_due_rotation_commit_failure_writes_no_audit(
    session_factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_rotation(session_factory)
    calls: list[int] = []

    async def spy(*_args: object, **_kwargs: object) -> None:
        calls.append(1)

    monkeypatch.setattr("app.services.credential_rotation._audit_rotation", spy)
    async with session_factory() as session:
        worker = CredentialRotationWorker(session=CommitFailingSession(session), rotator=RecordingRotator())  # type: ignore[arg-type]
        with pytest.raises(RuntimeError, match="business commit failed"):
            await worker.run_due_rotations(now=datetime.now(UTC), limit=10)
    assert calls == []
    async with session_factory() as session:
        account = await session.get(Account, 1)
        rotation = await session.get(CredentialRotation, 1)
    assert account is not None and account.secret_id == ROTATION_SECRET
    assert rotation is not None and rotation.status == "scheduled"
    assert await _events(audit_db, tenant_id="tenant-a") == []


async def test_rotation_audit_failure_keeps_completed_rotation(
    session_factory: async_sessionmaker[AsyncSession],
    audit_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed_rotation(session_factory)

    async def broken_create(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("audit store down")

    monkeypatch.setattr(audit_service, "create_event", broken_create)
    caplog.set_level(logging.ERROR, logger="app.api.audits.typed")
    async with session_factory() as session:
        worker = CredentialRotationWorker(session=session, rotator=RecordingRotator())
        processed = await worker.run_due_rotations(now=datetime.now(UTC), limit=10)
        account = await session.get(Account, 1)
    assert processed == 1
    assert account is not None
    assert account.secret_id == f"{ROTATION_SECRET}:v2"
    assert await _events(audit_db, tenant_id="tenant-a") == []
    assert _audit_failure_count() == 1
    assert "分类审计写入失败，业务结果保持成功" in caplog.text


def test_slice_does_not_touch_auth_or_add_migrations() -> None:
    auth = (BACKEND_ROOT / "app/api/auth.py").read_text(encoding="utf-8")
    # 既有自助改密：一处 import，一处调用。本切片不新增第三处。
    assert auth.count("record_password_change") == 2
    assert "record_operate_after_commit" not in auth
    assert "record_job_terminal" not in auth
    versions = list((BACKEND_ROOT / "alembic/versions").glob("*.py"))
    # dev 在 t20w1a2b3c4d5 合入后是 40。t76n1a2b3c4d5 接在 t20w 之后为 41。
    # auth 空白收口增加 t76w1a2b3c4d5，接在 t76n 之后，为 42。
    # 资产收藏增加 t80f1a2b3c4d5，接在 t76w 之后，为 43。
    # B-3 权限版本增加 b3v1a2b3c4d5，接在 t80f 之后，为 44。
    # B-7 secret_records 租户列增加 b7v1a2b3c4d5，接在 b3v1 之后，为 45。
    # C-3 审计链算法列与锚定表增加 c3v1a2b3c4d5，接在 b7v1 之后，为 46。
    # C-6 连接器 enrollment token 表增加 c6v1a2b3c4d5，接在 c3v1 之后，为 47。
    # E-5a 通知模板表与投递报表复合索引增加 e5a1a2b3c4d5，接在 c6v1 之后，为 48。
    # E-5b 自定义 SQL 报表 report_definitions.sql_text 增加 e5b1a2b3c4d5，接在 e5a1 之后，为 49。
    # E-5d 组织切换 users.active_organization_id 增加 e5d1a2b3c4d5，接在 e5b1 之后，为 50。
    # E-6b 下线商业授权删 license_configurations 增加 e6b1a2b3c4d5，接在 e5d1 之后，为 51。
    # Wave 3 作业输出迁移 w3a1a2b3c4d5 接在 e6b1 后，为 52。
    # Wave 4 Batch 1 增加 IdP Entity ID 和授权次数两版迁移。
    assert len(versions) == 58
    assert any("w4d1a2b3c4d5" in path.name for path in versions)
    assert any("w5a1a2b3c4d5" in path.name for path in versions)
    assert any("w6a1a2b3c4d5" in path.name for path in versions)
    assert any("w4c1a2b3c4d5" in path.name for path in versions)
    assert any("w4a1a2b3c4d5" in path.name for path in versions)
    assert any("w4b1a2b3c4d5" in path.name for path in versions)
    assert any("w3a1a2b3c4d5" in path.name for path in versions)
    assert any("t20w1a2b3c4d5" in path.name for path in versions)
    assert any("t76n1a2b3c4d5" in path.name for path in versions)
    assert any("t76w1a2b3c4d5" in path.name for path in versions)
    assert any("t80f1a2b3c4d5" in path.name for path in versions)
    assert any("b3v1a2b3c4d5" in path.name for path in versions)
    assert any("b7v1a2b3c4d5" in path.name for path in versions)
    assert any("c3v1a2b3c4d5" in path.name for path in versions)
    assert any("c6v1a2b3c4d5" in path.name for path in versions)
    assert any("e5a1a2b3c4d5" in path.name for path in versions)
    assert any("e5b1a2b3c4d5" in path.name for path in versions)
    assert any("e5d1a2b3c4d5" in path.name for path in versions)
    assert any("e6b1a2b3c4d5" in path.name for path in versions)
    routes = (BACKEND_ROOT / "app/api/audits/routes.py").read_text(encoding="utf-8")
    # B-6：通用审计写 POST 入口已删除，operate-logs 只剩 GET 列表一处。
    assert routes.count('"/operate-logs"') == 1
    assert '@router.post("/operate-logs"' not in routes
    assert '@router.post("/activity-logs"' not in routes
    assert '@router.post("/events"' not in routes


def test_docs_record_hooks_and_partial_production_worker() -> None:
    audit_doc = (REPO_ROOT / "docs/site/audit-types.md").read_text(encoding="utf-8")
    roadmap = (REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md").read_text(
        encoding="utf-8"
    )
    assert "asset.create" in audit_doc
    assert "credential.rotate" in audit_doc
    assert "job.adhoc" in audit_doc
    assert "python -m app.worker" in audit_doc
    assert "部分实现" in audit_doc
    assert "uvicorn app.main:app" in audit_doc
    assert "tick_due_jobs" in audit_doc
    assert "cd5039b6d" in roadmap
    assert "dc81f72ab" in roadmap
    assert "部分实现" in roadmap
    assert "AutomationWorker" in roadmap
    assert "t20w1a2b3c4d5" in roadmap
