"""错误码白名单：口令、伪造码、PEM 和自定义 __str__ 不得落库或经作业 API 读出。"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.connectors.ssh_channel import SshChannelError
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.account import Account, CredentialRotation
from app.models.asset import Asset, Platform
from app.models.automation import AutomationJobRun
from app.models.job_center import Job, JobExecution
from app.models.zone import Zone, ZoneGateway
from app.services.account_backup import AccountBackupWorkerHandler
from app.services.account_gateway_verify import (
    AccountGatewayVerifyWorkerHandler,
    GatewayVerifyTarget,
)
from app.services.account_gather import AccountGatherTarget, AccountGatherWorkerHandler
from app.services.account_push import AccountPushWorkerHandler
from app.services.account_remove import AccountRemoveTarget, AccountRemoveWorkerHandler
from app.services.account_verify import AccountVerifyTarget, AccountVerifyWorkerHandler
from app.services.ansible_adhoc import AnsibleAdhocWorkerHandler
from app.services.ansible_playbook import AnsiblePlaybookRun, AnsiblePlaybookWorkerHandler
from app.services.credential_rotation import (
    CredentialRotateWorkerHandler,
    CredentialRotationResult,
    CredentialRotationWorker,
)
from app.services.persisted_error_code import (
    ERROR_CODE_MAX_LENGTH,
    PERSISTED_ERROR_CODES,
    persisted_error_code,
)

PEM = "-----BEGIN PRIVATE KEY-----\nMIIEFAKEKEY\n-----END PRIVATE KEY-----"
LONG_TEXT = "X" * 500
PREFIX_FAKES = (
    "ACCOUNT_SUP3RS3CRET",
    "VAULT_SUP3RS3CRET",
    "SSH_SUP3RS3CRET",
    "ANSIBLE_SUP3RS3CRET",
    "CONNECTOR_SUP3RS3CRET",
    "BACKUP_SUP3RS3CRET",
    "AUTOMATION_SUP3RS3CRET",
)
SECRETS = (
    "SUP3RS3CRET",
    "PASSWORD_ABC123",
    "PASSWORD=SECRET",
    *PREFIX_FAKES,
    PEM,
    LONG_TEXT,
)
_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


class PasswordStrError(Exception):
    """自定义 __str__ 返回全大写口令。"""

    def __str__(self) -> str:
        return "SUP3RS3CRET"


class PrefixedCodeError(Exception):
    """code 属性是带前缀的伪造码，__str__ 是带等号的口令。"""

    code = "ACCOUNT_SUP3RS3CRET"

    def __str__(self) -> str:
        return "PASSWORD=SECRET"


class BrokenMessageError(Exception):
    """__str__ 自身失败时仍只能留下类名。"""

    def __str__(self) -> str:
        raise RuntimeError("SUP3RS3CRET")


def _assert_class_name(value: str | None, secret: str, class_name: str) -> None:
    assert value == class_name
    assert secret not in value
    assert len(value) <= ERROR_CODE_MAX_LENGTH


def _runs_api_body(session_factory: async_sessionmaker[AsyncSession]) -> str:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-a",
        "organization_id": None,
        "team_id": None,
        "project_id": None,
        "permissions": ["automation:read"],
    }
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    try:
        with TestClient(app) as client:
            response = client.get("/api/v1/automation/jobs/runs")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200
    return response.text


def _assert_api_hides(session_factory: async_sessionmaker[AsyncSession], *secrets: str) -> str:
    body = _runs_api_body(session_factory)
    for secret in secrets:
        assert secret not in body
    return body


async def _seed_account(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    gateway: bool = False,
) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(
            Asset(
                id=1,
                name="prod",
                address="203.0.113.10",
                platform_id=1,
                tenant_id="tenant-a",
                port=22,
            )
        )
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol="ssh",
                secret_id="sec_deploy",
                credential_type="private_key",
            )
        )
        if gateway:
            session.add(Zone(id=1, tenant_id="tenant-a", name="dmz"))
            session.add(ZoneGateway(id=1, tenant_id="tenant-a", zone_id=1, asset_id=1))
        await session.commit()


async def _seed_assets_with_execution(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    kind: str,
) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(
            Asset(
                id=1,
                tenant_id="tenant-a",
                name="prod",
                address="203.0.113.10",
                platform_id=1,
                port=22,
                is_active=True,
            )
        )
        session.add(
            Job(
                id=1,
                tenant_id="tenant-a",
                name="job",
                kind=kind,
                target_asset_ids=[1],
                adhoc_module="command",
                adhoc_args="uptime",
            )
        )
        session.add(
            JobExecution(
                tenant_id="tenant-a",
                job_id=1,
                message_id="msg-1",
                status="queued",
                requested_by="user-1",
            )
        )
        await session.commit()


@pytest.mark.parametrize("code", sorted(PERSISTED_ERROR_CODES))
def test_allowlisted_code_is_kept_verbatim(code: str) -> None:
    assert persisted_error_code(ValueError(code)) == code
    assert persisted_error_code(ValueError(f"  {code}  ")) == code


@pytest.mark.parametrize("secret", SECRETS)
def test_non_allowlisted_text_becomes_class_name(secret: str) -> None:
    stored = persisted_error_code(ValueError(secret))
    assert stored == "ValueError"
    assert secret not in stored
    assert len(stored) <= ERROR_CODE_MAX_LENGTH


def test_custom_str_and_prefixed_code_attribute_are_not_stored() -> None:
    leaked = PasswordStrError()
    assert str(leaked) == "SUP3RS3CRET"
    assert persisted_error_code(leaked) == "PasswordStrError"

    prefixed = PrefixedCodeError()
    assert persisted_error_code(prefixed) == "PrefixedCodeError"
    assert "ACCOUNT_SUP3RS3CRET" not in persisted_error_code(prefixed)
    assert "PASSWORD=SECRET" not in persisted_error_code(prefixed)

    assert persisted_error_code(BrokenMessageError()) == "BrokenMessageError"
    assert persisted_error_code(ValueError("HOST_KEY_UNAPPROVED_EXTRA")) == "ValueError"


def test_message_allowlist_is_used_when_args_are_empty() -> None:
    class OnlyStrError(Exception):
        def __str__(self) -> str:
            return "HOST_KEY_UNAPPROVED"

    assert persisted_error_code(OnlyStrError()) == "HOST_KEY_UNAPPROVED"


def test_code_property_failure_falls_back_without_storing_the_raiser() -> None:
    class BoomCodeError(Exception):
        @property
        def code(self) -> str:
            raise RuntimeError("SUP3RS3CRET")

    stored = persisted_error_code(BoomCodeError("SUP3RS3CRET"))
    assert stored == "BoomCodeError"
    assert "SUP3RS3CRET" not in stored


def test_ssh_channel_error_keeps_code_and_drops_detail() -> None:
    exc = SshChannelError("SSH_AUTH_FAILED", "password=SUP3RS3CRET\n" + PEM)
    stored = persisted_error_code(exc)
    assert stored == "SSH_AUTH_FAILED"
    assert "SUP3RS3CRET" not in stored
    assert "PRIVATE KEY" not in stored


def test_long_class_name_is_truncated_to_column_width() -> None:
    long_name = "C" * (ERROR_CODE_MAX_LENGTH + 40)
    exc_type = type(long_name, (Exception,), {})
    stored = persisted_error_code(exc_type("SUP3RS3CRET"))
    assert stored == "C" * ERROR_CODE_MAX_LENGTH
    assert "SUP3RS3CRET" not in stored


def test_allowlist_members_fit_the_column_and_come_from_app_code() -> None:
    app_root = _REPO_ROOT / "backend" / "app"
    blob = "\n".join(
        path.read_text(encoding="utf-8")
        for path in app_root.rglob("*.py")
        if path.name != "persisted_error_code.py"
    )
    for code in PERSISTED_ERROR_CODES:
        assert len(code) <= ERROR_CODE_MAX_LENGTH
        assert re.fullmatch(r"[A-Z][A-Z0-9_]*", code)
        if code == "CONNECTOR_ROTATION_FAILED":
            continue
        assert f'"{code}"' in blob or f"'{code}'" in blob
    for secret in SECRETS:
        assert secret not in PERSISTED_ERROR_CODES


def test_cleanup_sql_uses_the_same_allowlist() -> None:
    lists: list[set[str]] = []
    for relative in ("docs/site/admin.md", "docs/site/runbooks.md"):
        text = (_REPO_ROOT / relative).read_text(encoding="utf-8")
        assert "!~" not in text
        assert "幂等" in text
        assert "LEGACY_ROTATION_ERROR" in text
        found = list(re.finditer(r"error_code NOT IN \(", text))
        assert len(found) == 2
        for match in found:
            end = text.find(")", match.end())
            body = text[match.end() : end]
            lists.append(set(re.findall(r"'([A-Z][A-Z0-9_]*)'", body)))
    assert lists
    assert all(codes == set(PERSISTED_ERROR_CODES) for codes in lists)


class _LeakingRotator:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    async def rotate(self, account: Account, rotation: CredentialRotation) -> CredentialRotationResult:
        del account, rotation
        raise self._exc


class _RaisingSecrets:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        del secret_id, tenant_id
        raise self._exc


class _ApprovedHostKeys:
    async def approved_public_key(self, *, tenant_id: str, asset_id: str | int) -> str:
        del tenant_id, asset_id
        return "ssh-ed25519 AAAAhost"


class _EmptyHostKeys:
    async def approved_public_key(self, *, tenant_id: str, asset_id: str | int) -> str:
        del tenant_id, asset_id
        return ""


class _PlainSecrets:
    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        del secret_id, tenant_id
        return "not-the-stored-error"


class _UnusedSealer:
    def seal(self, **kwargs: object) -> tuple[str, str]:
        del kwargs
        raise AssertionError("sealer must not run")


@pytest.mark.asyncio
async def test_due_rotation_rejects_uppercase_password(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name="prod", address="203.0.113.10", platform_id=1))
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol="ssh",
                secret_id="sec_deploy",
            )
        )
        session.add(
            CredentialRotation(
                id=1,
                tenant_id="tenant-a",
                account_id=1,
                status="scheduled",
                requested_by="user-1",
                scheduled_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
        await session.commit()

    async with session_factory() as session:
        worker = CredentialRotationWorker(
            session=session,
            rotator=_LeakingRotator(ValueError("SUP3RS3CRET")),
        )
        await worker.run_due_rotations(now=datetime.now(UTC), limit=10)
        rotation = await session.get(CredentialRotation, 1)

    assert rotation is not None
    _assert_class_name(rotation.error_code, "SUP3RS3CRET", "ValueError")


@pytest.mark.asyncio
async def test_rotation_handler_hides_custom_str_from_tables_and_api(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name="prod", address="203.0.113.10", platform_id=1))
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol="ssh",
                secret_id="sec_deploy",
            )
        )
        await session.commit()

    handler = CredentialRotateWorkerHandler(
        session_factory=session_factory,
        rotator=_LeakingRotator(PasswordStrError()),
    )
    await handler(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={"account_id": 1},
        message_id="msg-1",
    )

    async with session_factory() as session:
        rotation = (await session.execute(select(CredentialRotation))).scalar_one()
        run = await session.get(AutomationJobRun, "msg-1")
    _assert_class_name(rotation.error_code, "SUP3RS3CRET", "PasswordStrError")
    assert run is not None
    _assert_class_name(run.error_code, "SUP3RS3CRET", "PasswordStrError")
    body = _assert_api_hides(session_factory, "SUP3RS3CRET")
    assert "PasswordStrError" in body


@pytest.mark.asyncio
async def test_rotation_handler_keeps_connector_rotation_failed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name="prod", address="203.0.113.10", platform_id=1))
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol="ssh",
                secret_id="sec_deploy",
            )
        )
        await session.commit()

    handler = CredentialRotateWorkerHandler(
        session_factory=session_factory,
        rotator=_LeakingRotator(ValueError("CONNECTOR_ROTATION_FAILED")),
    )
    await handler(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={"account_id": 1},
        message_id="msg-1",
    )
    async with session_factory() as session:
        rotation = (await session.execute(select(CredentialRotation))).scalar_one()
        run = await session.get(AutomationJobRun, "msg-1")
    assert rotation.error_code == "CONNECTOR_ROTATION_FAILED"
    assert run is not None and run.error_code == "CONNECTOR_ROTATION_FAILED"


@pytest.mark.asyncio
async def test_account_push_hides_uppercase_password(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory)
    handler = AccountPushWorkerHandler(
        session_factory=session_factory,
        secrets=_RaisingSecrets(ValueError("PASSWORD_ABC123")),
        host_keys=_ApprovedHostKeys(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_PUSH_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None
    _assert_class_name(run.error_code, "PASSWORD_ABC123", "ValueError")
    _assert_api_hides(session_factory, "PASSWORD_ABC123")


@pytest.mark.asyncio
async def test_account_push_keeps_ssh_push_failed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory)
    handler = AccountPushWorkerHandler(
        session_factory=session_factory,
        secrets=_RaisingSecrets(ValueError("SSH_PUSH_FAILED")),
        host_keys=_ApprovedHostKeys(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_PUSH_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None and run.error_code == "SSH_PUSH_FAILED"


@pytest.mark.asyncio
async def test_account_verify_hides_password_assignment(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory)

    class Probe:
        async def probe(self, *, target: AccountVerifyTarget, secret_plaintext: str) -> None:
            del target, secret_plaintext
            raise ValueError("PASSWORD=SECRET")

    handler = AccountVerifyWorkerHandler(
        session_factory=session_factory,
        secrets=_PlainSecrets(),
        probe=Probe(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_VERIFY_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None
    _assert_class_name(run.error_code, "PASSWORD=SECRET", "ValueError")
    _assert_api_hides(session_factory, "PASSWORD=SECRET")


@pytest.mark.asyncio
async def test_account_verify_keeps_probe_failed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory)

    class Probe:
        async def probe(self, *, target: AccountVerifyTarget, secret_plaintext: str) -> None:
            del target, secret_plaintext
            raise ValueError("SSH_VERIFY_PROBE_FAILED")

    handler = AccountVerifyWorkerHandler(
        session_factory=session_factory,
        secrets=_PlainSecrets(),
        probe=Probe(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_VERIFY_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None and run.error_code == "SSH_VERIFY_PROBE_FAILED"


@pytest.mark.asyncio
async def test_account_backup_hides_prefixed_fake_code(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory)
    handler = AccountBackupWorkerHandler(
        session_factory=session_factory,
        secrets=_RaisingSecrets(ValueError("ACCOUNT_SUP3RS3CRET")),
        sealer=_UnusedSealer(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_BACKUP_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None
    _assert_class_name(run.error_code, "ACCOUNT_SUP3RS3CRET", "ValueError")
    _assert_api_hides(session_factory, "ACCOUNT_SUP3RS3CRET")


@pytest.mark.asyncio
async def test_account_backup_keeps_vault_unavailable(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory)
    handler = AccountBackupWorkerHandler(
        session_factory=session_factory,
        secrets=_RaisingSecrets(ValueError("VAULT_SECRET_UNAVAILABLE")),
        sealer=_UnusedSealer(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_BACKUP_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None and run.error_code == "VAULT_SECRET_UNAVAILABLE"


@pytest.mark.asyncio
async def test_account_gather_hides_pem(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory)

    class Gatherer:
        async def gather(
            self,
            *,
            target: AccountGatherTarget,
            bootstrap_secret_plaintext: str,
            trusted_host_key: str,
        ) -> list[str]:
            del target, bootstrap_secret_plaintext, trusted_host_key
            raise ValueError(PEM)

    handler = AccountGatherWorkerHandler(
        session_factory=session_factory,
        secrets=_PlainSecrets(),
        host_keys=_ApprovedHostKeys(),
        gatherer=Gatherer(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_GATHER_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"asset_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None
    _assert_class_name(run.error_code, "PRIVATE KEY", "ValueError")
    _assert_api_hides(session_factory, "BEGIN PRIVATE KEY", "MIIEFAKEKEY")


@pytest.mark.asyncio
async def test_account_gather_keeps_host_key_unapproved(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory)
    handler = AccountGatherWorkerHandler(
        session_factory=session_factory,
        secrets=_PlainSecrets(),
        host_keys=_EmptyHostKeys(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_GATHER_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"asset_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None and run.error_code == "HOST_KEY_UNAPPROVED"


@pytest.mark.asyncio
async def test_account_remove_hides_long_text(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory)

    class Remover:
        async def remove(
            self,
            *,
            target: AccountRemoveTarget,
            secret_plaintext: str,
            trusted_host_key: str,
        ) -> None:
            del target, secret_plaintext, trusted_host_key
            raise ValueError(LONG_TEXT)

    handler = AccountRemoveWorkerHandler(
        session_factory=session_factory,
        secrets=_PlainSecrets(),
        host_keys=_ApprovedHostKeys(),
        remover=Remover(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_REMOVE_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None
    _assert_class_name(run.error_code, LONG_TEXT[:120], "ValueError")
    body = _assert_api_hides(session_factory, "X" * 120)
    assert "ValueError" in body


@pytest.mark.asyncio
async def test_account_remove_keeps_host_key_unapproved(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory)
    handler = AccountRemoveWorkerHandler(
        session_factory=session_factory,
        secrets=_PlainSecrets(),
        host_keys=_EmptyHostKeys(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_REMOVE_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None and run.error_code == "HOST_KEY_UNAPPROVED"


@pytest.mark.asyncio
async def test_gateway_verify_hides_custom_str(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory, gateway=True)

    class Probe:
        async def probe(
            self,
            *,
            target: GatewayVerifyTarget,
            secret_plaintext: str,
            trusted_host_key: str,
        ) -> None:
            del target, secret_plaintext, trusted_host_key
            raise PrefixedCodeError()

    handler = AccountGatewayVerifyWorkerHandler(
        session_factory=session_factory,
        secrets=_PlainSecrets(),
        host_keys=_ApprovedHostKeys(),
        probe=Probe(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_GATEWAY_VERIFY_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None
    _assert_class_name(run.error_code, "PASSWORD=SECRET", "PrefixedCodeError")
    assert "ACCOUNT_SUP3RS3CRET" not in (run.error_code or "")
    _assert_api_hides(session_factory, "PASSWORD=SECRET", "ACCOUNT_SUP3RS3CRET")


@pytest.mark.asyncio
async def test_gateway_verify_keeps_probe_failed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_account(session_factory, gateway=True)

    class Probe:
        async def probe(
            self,
            *,
            target: GatewayVerifyTarget,
            secret_plaintext: str,
            trusted_host_key: str,
        ) -> None:
            del target, secret_plaintext, trusted_host_key
            raise ValueError("GATEWAY_VERIFY_PROBE_FAILED")

    handler = AccountGatewayVerifyWorkerHandler(
        session_factory=session_factory,
        secrets=_PlainSecrets(),
        host_keys=_ApprovedHostKeys(),
        probe=Probe(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_GATEWAY_VERIFY_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None and run.error_code == "GATEWAY_VERIFY_PROBE_FAILED"


@pytest.mark.asyncio
async def test_playbook_hides_prefixed_fake_code(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_assets_with_execution(session_factory, kind="playbook")

    class Runner:
        async def run(self, playbook: AnsiblePlaybookRun) -> None:
            del playbook
            raise ValueError("ANSIBLE_SUP3RS3CRET")

    handler = AnsiblePlaybookWorkerHandler(session_factory=session_factory, runner=Runner())
    with pytest.raises(ValueError, match="ANSIBLE_SUP3RS3CRET"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={
                "playbook_name": "linux-baseline.yml",
                "target_asset_ids": [1],
                "check_mode": False,
            },
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
        execution = (await session.execute(select(JobExecution))).scalar_one()
    assert run is not None
    _assert_class_name(run.error_code, "ANSIBLE_SUP3RS3CRET", "ValueError")
    _assert_class_name(execution.error_code, "ANSIBLE_SUP3RS3CRET", "ValueError")
    _assert_api_hides(session_factory, "ANSIBLE_SUP3RS3CRET")


@pytest.mark.asyncio
async def test_playbook_keeps_playbook_failed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_assets_with_execution(session_factory, kind="playbook")

    class Runner:
        async def run(self, playbook: AnsiblePlaybookRun) -> None:
            del playbook
            raise ValueError("ANSIBLE_PLAYBOOK_FAILED")

    handler = AnsiblePlaybookWorkerHandler(session_factory=session_factory, runner=Runner())
    with pytest.raises(ValueError, match="ANSIBLE_PLAYBOOK_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={
                "playbook_name": "linux-baseline.yml",
                "target_asset_ids": [1],
                "check_mode": False,
            },
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None and run.error_code == "ANSIBLE_PLAYBOOK_FAILED"


@pytest.mark.asyncio
async def test_adhoc_hides_password_assignment(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_assets_with_execution(session_factory, kind="adhoc")

    class Runner:
        async def run(self, adhoc: object) -> None:
            del adhoc
            raise ValueError("PASSWORD=SECRET")

    handler = AnsibleAdhocWorkerHandler(session_factory=session_factory, runner=Runner())
    with pytest.raises(ValueError, match="PASSWORD=SECRET"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"module": "command", "args": "uptime", "target_asset_ids": [1]},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
        execution = (await session.execute(select(JobExecution))).scalar_one()
    assert run is not None
    _assert_class_name(run.error_code, "PASSWORD=SECRET", "ValueError")
    _assert_class_name(execution.error_code, "PASSWORD=SECRET", "ValueError")
    _assert_api_hides(session_factory, "PASSWORD=SECRET")


@pytest.mark.asyncio
async def test_adhoc_keeps_adhoc_failed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_assets_with_execution(session_factory, kind="adhoc")

    class Runner:
        async def run(self, adhoc: object) -> None:
            del adhoc
            raise ValueError("ANSIBLE_ADHOC_FAILED")

    handler = AnsibleAdhocWorkerHandler(session_factory=session_factory, runner=Runner())
    with pytest.raises(ValueError, match="ANSIBLE_ADHOC_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"module": "command", "args": "uptime", "target_asset_ids": [1]},
            message_id="msg-1",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "msg-1")
    assert run is not None and run.error_code == "ANSIBLE_ADHOC_FAILED"
