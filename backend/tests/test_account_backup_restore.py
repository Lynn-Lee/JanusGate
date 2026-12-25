"""#t73 备份恢复：写回 Vault，响应不包含明文。"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.account import Account, AccountBackup, AccountRisk
from app.models.asset import Asset, Platform
from app.services.account_backup import AesGcmAccountBackupSealer
from app.vault.provider import (
    AsyncEnvelopeEncryptedSecretProvider,
    LocalKmsEnvelopeKeyProvider,
    SqlAlchemySecretRecordStore,
)

MASTER = sha256(settings.SECRET_KEY.encode()).digest()


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


async def _seed(session_factory: async_sessionmaker[AsyncSession], *, ciphertext_ok: bool) -> None:
    sealer = AesGcmAccountBackupSealer(MASTER)
    nonce, ciphertext = sealer.seal(
        tenant_id="tenant-a",
        account_id=1,
        message_id="bak-1",
        plaintext="restored-plain-secret",
    )
    if not ciphertext_ok:
        ciphertext = ciphertext[:-4] + "AAAA"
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
                secret_id="sec_old",
            )
        )
        session.add(
            AccountBackup(
                id=9,
                tenant_id="tenant-a",
                account_id=1,
                message_id="bak-1",
                secret_id="sec_old",
                nonce=nonce,
                ciphertext=ciphertext,
            )
        )
        await session.commit()


def _install(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "tenant_id": "tenant-a",
        "permissions": ["accounts:write", "accounts:read"],
    }


@pytest.mark.asyncio
async def test_restore_updates_secret_reference_without_returning_plaintext(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory, ciphertext_ok=True)
    _install(session_factory)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        response = client.post("/api/v1/accounts/1/backups/9/restore")
    app.dependency_overrides.clear()
    body = response.json()
    assert response.status_code == 200
    assert body["secret_id"] != "sec_old"
    assert "restored-plain-secret" not in response.text
    async with session_factory() as session:
        account = await session.get(Account, 1)
        assert account is not None and account.secret_id == body["secret_id"]
        provider = AsyncEnvelopeEncryptedSecretProvider(
            LocalKmsEnvelopeKeyProvider(MASTER),
            SqlAlchemySecretRecordStore(session),
        )
        assert await provider.unwrap(body["secret_id"], tenant_id="tenant-a") == "restored-plain-secret"


@pytest.mark.asyncio
async def test_restore_failure_records_risk_and_keeps_old_secret(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory, ciphertext_ok=False)
    _install(session_factory)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        response = client.post("/api/v1/accounts/1/backups/9/restore")
    app.dependency_overrides.clear()
    assert response.status_code == 400
    assert response.json()["detail"] == "账号备份恢复失败"
    assert "restored-plain-secret" not in response.text
    async with session_factory() as session:
        account = await session.get(Account, 1)
        risk = (await session.execute(select(AccountRisk))).scalar_one()
    assert account is not None and account.secret_id == "sec_old"
    assert risk.risk_type == "restore_failed"
