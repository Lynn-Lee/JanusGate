"""B-7：secret_records / SecretProvider 租户隔离回归。

两租户各自创建/读取/解包互不可见；跨租户用已知 secret_id 读取/轮换/撤销/覆盖
统一按 SECRET_NOT_FOUND 处理且不泄露；同租户正常读写/轮换/撤销；缺租户 fail-closed。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base
from app.models.vault import SecretRecordModel
from app.vault.provider import (
    AsyncEnvelopeEncryptedSecretProvider,
    EnvelopeEncryptedSecretProvider,
    InMemorySecretRecordStore,
    LocalEncryptedSecretProvider,
    LocalKmsEnvelopeKeyProvider,
    SecretRecord,
    SecretStatus,
    SqlAlchemySecretRecordStore,
)
from tests.vault.test_provider import RecordingKmsProvider

TENANT_A = "tenant-a"
TENANT_B = "tenant-b"


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def test_local_provider_tenant_isolation() -> None:
    provider = LocalEncryptedSecretProvider(master_key=b"0" * 32)
    secret_a = provider.create_secret(name="a", plaintext="plain-a", tenant_id=TENANT_A)
    secret_b = provider.create_secret(name="b", plaintext="plain-b", tenant_id=TENANT_B)

    assert provider.unwrap(secret_a.id, tenant_id=TENANT_A) == "plain-a"
    assert provider.unwrap(secret_b.id, tenant_id=TENANT_B) == "plain-b"
    assert secret_a.tenant_id == TENANT_A

    for operation in (
        lambda: provider.get_record(secret_a.id, tenant_id=TENANT_B),
        lambda: provider.unwrap(secret_a.id, tenant_id=TENANT_B),
        lambda: provider.rotate(secret_a.id, "evil", tenant_id=TENANT_B),
        lambda: provider.revoke(secret_a.id, tenant_id=TENANT_B),
    ):
        with pytest.raises(ValueError, match="SECRET_NOT_FOUND"):
            operation()

    # 跨租户尝试后原租户记录不受影响。
    assert provider.unwrap(secret_a.id, tenant_id=TENANT_A) == "plain-a"
    rotated = provider.rotate(secret_a.id, "rotated-a", tenant_id=TENANT_A)
    assert rotated.version == 2
    assert provider.unwrap(secret_a.id, tenant_id=TENANT_A) == "rotated-a"
    provider.revoke(secret_a.id, tenant_id=TENANT_A)
    with pytest.raises(ValueError, match="SECRET_REVOKED"):
        provider.unwrap(secret_a.id, tenant_id=TENANT_A)


def test_envelope_provider_tenant_isolation() -> None:
    store = InMemorySecretRecordStore()
    provider = EnvelopeEncryptedSecretProvider(
        kms_provider=RecordingKmsProvider(), record_store=store
    )
    secret_a = provider.create_secret(name="a", plaintext="plain-a", tenant_id=TENANT_A)
    provider.create_secret(name="b", plaintext="plain-b", tenant_id=TENANT_B)

    assert provider.unwrap(secret_a.id, tenant_id=TENANT_A) == "plain-a"
    with pytest.raises(ValueError, match="SECRET_NOT_FOUND"):
        provider.unwrap(secret_a.id, tenant_id=TENANT_B)
    with pytest.raises(ValueError, match="SECRET_NOT_FOUND"):
        provider.rotate(secret_a.id, "evil", tenant_id=TENANT_B)
    with pytest.raises(ValueError, match="SECRET_NOT_FOUND"):
        provider.revoke(secret_a.id, tenant_id=TENANT_B)
    assert provider.unwrap(secret_a.id, tenant_id=TENANT_A) == "plain-a"


def test_in_memory_store_rejects_cross_tenant_overwrite() -> None:
    store = InMemorySecretRecordStore()
    record = SecretRecord(
        id="sec_shared", name="a", nonce="n", ciphertext="c", version=1, tenant_id=TENANT_A
    )
    store.put(record)
    hostile = SecretRecord(
        id="sec_shared", name="evil", nonce="n2", ciphertext="c2", version=2, tenant_id=TENANT_B
    )
    with pytest.raises(ValueError, match="SECRET_NOT_FOUND"):
        store.put(hostile)
    assert store.get("sec_shared", tenant_id=TENANT_A) == record
    assert store.get("sec_shared", tenant_id=TENANT_B) is None


def test_providers_fail_closed_without_tenant_context() -> None:
    local = LocalEncryptedSecretProvider(master_key=b"0" * 32)
    envelope = EnvelopeEncryptedSecretProvider(kms_provider=RecordingKmsProvider())
    for provider in (local, envelope):
        with pytest.raises(ValueError, match="SECRET_TENANT_REQUIRED"):
            provider.create_secret(name="a", plaintext="p", tenant_id="")
        with pytest.raises(ValueError, match="SECRET_TENANT_REQUIRED"):
            provider.unwrap("sec_any", tenant_id="  ")


@pytest.mark.asyncio
async def test_sqlalchemy_store_tenant_isolation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    kms = RecordingKmsProvider()
    async with session_factory() as session:
        provider = AsyncEnvelopeEncryptedSecretProvider(
            kms_provider=kms, record_store=SqlAlchemySecretRecordStore(session)
        )
        secret_a = await provider.create_secret(name="a", plaintext="plain-a", tenant_id=TENANT_A)
        secret_b = await provider.create_secret(name="b", plaintext="plain-b", tenant_id=TENANT_B)
        await session.commit()

    async with session_factory() as session:
        provider = AsyncEnvelopeEncryptedSecretProvider(
            kms_provider=kms, record_store=SqlAlchemySecretRecordStore(session)
        )
        assert await provider.unwrap(secret_a.id, tenant_id=TENANT_A) == "plain-a"
        assert await provider.unwrap(secret_b.id, tenant_id=TENANT_B) == "plain-b"
        for operation in (
            provider.get_record(secret_a.id, tenant_id=TENANT_B),
            provider.unwrap(secret_a.id, tenant_id=TENANT_B),
            provider.rotate(secret_a.id, "evil", tenant_id=TENANT_B),
            provider.revoke(secret_a.id, tenant_id=TENANT_B),
        ):
            with pytest.raises(ValueError, match="SECRET_NOT_FOUND"):
                await operation
        # 同租户轮换/撤销正常。
        rotated = await provider.rotate(secret_a.id, "rotated-a", tenant_id=TENANT_A)
        assert rotated.version == 2
        assert await provider.unwrap(secret_a.id, tenant_id=TENANT_A) == "rotated-a"
        await provider.revoke(secret_a.id, tenant_id=TENANT_A)
        with pytest.raises(ValueError, match="SECRET_REVOKED"):
            await provider.unwrap(secret_a.id, tenant_id=TENANT_A)
        await session.commit()

    async with session_factory() as session:
        model = await session.scalar(
            select(SecretRecordModel).where(SecretRecordModel.id == secret_a.id)
        )
        assert model is not None
        assert model.tenant_id == TENANT_A
        assert model.status == SecretStatus.REVOKED.value


@pytest.mark.asyncio
async def test_sqlalchemy_store_rejects_cross_tenant_overwrite(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    kms = RecordingKmsProvider()
    async with session_factory() as session:
        provider = AsyncEnvelopeEncryptedSecretProvider(
            kms_provider=kms, record_store=SqlAlchemySecretRecordStore(session)
        )
        secret = await provider.create_secret(name="a", plaintext="plain-a", tenant_id=TENANT_A)
        await session.commit()

    async with session_factory() as session:
        store = SqlAlchemySecretRecordStore(session)
        hostile = SecretRecord(
            id=secret.id,
            name="evil",
            nonce="n2",
            ciphertext="c2",
            version=99,
            tenant_id=TENANT_B,
            encrypted_data_key="wrapped",
        )
        with pytest.raises(ValueError, match="SECRET_NOT_FOUND"):
            await store.put(hostile)
        await session.rollback()

    async with session_factory() as session:
        model = await session.scalar(
            select(SecretRecordModel).where(SecretRecordModel.id == secret.id)
        )
        assert model is not None
        assert model.tenant_id == TENANT_A
        assert model.version == 1
        assert model.ciphertext != "c2"
        provider = AsyncEnvelopeEncryptedSecretProvider(
            kms_provider=kms, record_store=SqlAlchemySecretRecordStore(session)
        )
        assert await provider.unwrap(secret.id, tenant_id=TENANT_A) == "plain-a"


@pytest.mark.asyncio
async def test_async_provider_fail_closed_without_tenant_context(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        provider = AsyncEnvelopeEncryptedSecretProvider(
            kms_provider=LocalKmsEnvelopeKeyProvider(b"k" * 32),
            record_store=SqlAlchemySecretRecordStore(session),
        )
        with pytest.raises(ValueError, match="SECRET_TENANT_REQUIRED"):
            await provider.create_secret(name="a", plaintext="p", tenant_id="")
        with pytest.raises(ValueError, match="SECRET_TENANT_REQUIRED"):
            await provider.unwrap("sec_any", tenant_id="")