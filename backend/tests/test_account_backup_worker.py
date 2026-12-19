"""#t73 account.backup：封存密文、失败风险、API 不回显明文。"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base
from app.models.account import Account, AccountBackup, AccountRisk
from app.models.asset import Asset, Platform
from app.models.automation import AutomationJobRun
from app.services.account_backup import (
    BACKUP_FAILED_COPY,
    BACKUP_SUCCESS_COPY,
    AccountBackupWorkerHandler,
    AesGcmAccountBackupSealer,
    open_sealed_backup,
)
from app.services.automation_worker import AutomationJobQueue

MASTER_KEY = b"0123456789abcdef0123456789abcdef"


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


class FakeSecrets:
    def __init__(self, value: str = "backup-plain-secret") -> None:
        self.value = value
        self.calls: list[str] = []

    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        self.calls.append(secret_id)
        return self.value


async def seed_account(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name="prod", address="203.0.113.10", platform_id=1, tenant_id="tenant-a"))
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


@pytest.mark.asyncio
async def test_account_backup_seals_plaintext_and_can_roundtrip_only_with_key(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_account(session_factory)
    handler = AccountBackupWorkerHandler(
        session_factory=session_factory,
        secrets=FakeSecrets(),
        sealer=AesGcmAccountBackupSealer(MASTER_KEY),
    )
    await handler(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={"account_id": 1},
        message_id="bak-ok",
    )
    async with session_factory() as session:
        backup = (await session.execute(select(AccountBackup))).scalar_one()
        run = await session.get(AutomationJobRun, "bak-ok")
        risks = list((await session.execute(select(AccountRisk))).scalars().all())
    assert run is not None and run.status == "completed"
    assert run.reason == BACKUP_SUCCESS_COPY
    assert "backup-plain-secret" not in run.reason
    assert "backup-plain-secret" not in backup.ciphertext
    assert "backup-plain-secret" not in backup.nonce
    assert backup.secret_id == "sec_deploy"
    assert risks == []
    opened = open_sealed_backup(
        master_key=MASTER_KEY,
        tenant_id=backup.tenant_id,
        account_id=backup.account_id,
        message_id=backup.message_id,
        nonce=backup.nonce,
        ciphertext=backup.ciphertext,
    )
    assert opened == "backup-plain-secret"
    with pytest.raises(InvalidTag):
        open_sealed_backup(
            master_key=MASTER_KEY,
            tenant_id="other-tenant",
            account_id=backup.account_id,
            message_id=backup.message_id,
            nonce=backup.nonce,
            ciphertext=backup.ciphertext,
        )


@pytest.mark.asyncio
async def test_account_backup_unwrap_failure_records_risk_without_plaintext(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_account(session_factory)

    class BrokenSecrets:
        async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
            del secret_id, tenant_id
            raise ValueError("VAULT_SECRET_UNAVAILABLE")

    handler = AccountBackupWorkerHandler(
        session_factory=session_factory,
        secrets=BrokenSecrets(),
        sealer=AesGcmAccountBackupSealer(MASTER_KEY),
    )
    with pytest.raises(ValueError, match="ACCOUNT_BACKUP_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="bak-fail",
        )
    async with session_factory() as session:
        backups = list((await session.execute(select(AccountBackup))).scalars().all())
        run = await session.get(AutomationJobRun, "bak-fail")
        risk = (await session.execute(select(AccountRisk))).scalar_one()
    assert backups == []
    assert run is not None and run.reason == BACKUP_FAILED_COPY
    assert run.error_code == "VAULT_SECRET_UNAVAILABLE"
    assert "backup-plain-secret" not in (run.error_code or "")
    assert risk.risk_type == "backup_failed"


@pytest.mark.asyncio
async def test_account_backup_enqueue_rejects_secret_payload() -> None:
    class RecordingRedis:
        async def xadd(self, name: str, fields: dict[str, str], *, maxlen=None, approximate=True) -> str:
            del name, fields, maxlen, approximate
            return "1-0"

    queue = AutomationJobQueue(redis=RecordingRedis())
    with pytest.raises(ValueError, match="AUTOMATION_JOB_PAYLOAD_CONTAINS_SECRET"):
        await queue.enqueue(
            tenant_id="tenant-a",
            job_type="account.backup",
            requested_by="user-1",
            payload={"account_id": 1, "private_key": "nope"},
        )
