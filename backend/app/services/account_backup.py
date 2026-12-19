"""#t73 backup_account：Vault 明文只在内存中封存为 AES-256-GCM 密文。"""
from __future__ import annotations

import base64
import os
from collections.abc import Awaitable
from hashlib import sha256
from typing import Protocol

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.models.account import Account, AccountBackup, AccountRisk
from app.models.automation import AutomationJobRun
from app.services.automation_worker import JsonValue
from app.services.persisted_error_code import persisted_error_code

JOB_TYPE = "account.backup"
BACKUP_FAILED_COPY = "账号备份失败"
BACKUP_SUCCESS_COPY = "账号备份已封存"
RISK_TYPE_BACKUP_FAILED = "backup_failed"


class SecretUnwrapper(Protocol):
    def unwrap(self, secret_id: str, *, tenant_id: str) -> Awaitable[str] | str: ...


class AccountBackupSealer(Protocol):
    def seal(
        self,
        *,
        tenant_id: str,
        account_id: int,
        message_id: str,
        plaintext: str,
    ) -> tuple[str, str]: ...


class AesGcmAccountBackupSealer:
    """用 32 字节主密钥封存备份。AAD 绑定租户、账号和作业，防止密文被挪到别的记录。"""

    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != 32:
            raise ValueError("BACKUP_KEY_UNAVAILABLE")
        self._key = master_key

    def seal(
        self,
        *,
        tenant_id: str,
        account_id: int,
        message_id: str,
        plaintext: str,
    ) -> tuple[str, str]:
        nonce = os.urandom(12)
        ciphertext = AESGCM(self._key).encrypt(
            nonce,
            plaintext.encode(),
            _aad(tenant_id=tenant_id, account_id=account_id, message_id=message_id),
        )
        return base64.b64encode(nonce).decode(), base64.b64encode(ciphertext).decode()


def backup_sealer_from_settings() -> AesGcmAccountBackupSealer:
    """用 SECRET_KEY 派生备份密钥。密钥过短时拒绝封存，不落明文。"""

    secret = settings.SECRET_KEY.strip()
    if len(secret) < 32:
        raise ValueError("BACKUP_KEY_UNAVAILABLE")
    return AesGcmAccountBackupSealer(sha256(secret.encode()).digest())


class SecretRestorer(Protocol):
    async def store(self, *, name: str, plaintext: str, tenant_id: str) -> str: ...


class EnvelopeSecretRestorer:
    """把恢复出的明文写入信封加密的 secret_records，并返回新的 secret_id。"""

    def __init__(self, session: AsyncSession, master_key: bytes) -> None:
        from app.vault.provider import (
            AsyncEnvelopeEncryptedSecretProvider,
            LocalKmsEnvelopeKeyProvider,
            SqlAlchemySecretRecordStore,
        )

        self._provider = AsyncEnvelopeEncryptedSecretProvider(
            LocalKmsEnvelopeKeyProvider(master_key),
            SqlAlchemySecretRecordStore(session),
        )

    async def store(self, *, name: str, plaintext: str, tenant_id: str) -> str:
        record = await self._provider.create_secret(name, plaintext, tenant_id=tenant_id)
        return record.id


async def restore_account_backup(
    session: AsyncSession,
    *,
    tenant_id: str,
    account_id: int,
    backup_id: int,
    restorer: SecretRestorer | None = None,
) -> str:
    """解开封存备份并写回 Vault。返回新的 secret_id，不返回明文。"""

    result = await session.execute(
        select(AccountBackup)
        .where(AccountBackup.id == backup_id)
        .where(AccountBackup.account_id == account_id)
        .where(AccountBackup.tenant_id == tenant_id)
    )
    backup = result.scalar_one_or_none()
    account = await _load_account(session, tenant_id=tenant_id, account_id=account_id)
    if backup is None or account is None:
        raise ValueError("BACKUP_NOT_FOUND")
    message_id = backup.message_id
    plaintext = ""
    try:
        master_key = sha256(settings.SECRET_KEY.encode()).digest()
        plaintext = open_sealed_backup(
            master_key=master_key,
            tenant_id=backup.tenant_id,
            account_id=backup.account_id,
            message_id=backup.message_id,
            nonce=backup.nonce,
            ciphertext=backup.ciphertext,
        )
        writer = restorer or EnvelopeSecretRestorer(session, master_key)
        new_secret_id = await writer.store(
            name=f"account-{account_id}-restore", plaintext=plaintext, tenant_id=tenant_id
        )
        account.secret_id = new_secret_id
        await session.commit()
        return new_secret_id
    except Exception as exc:
        await session.rollback()
        if not isinstance(exc, ValueError) or str(exc) != "BACKUP_NOT_FOUND":
            session.add(
                AccountRisk(
                    tenant_id=tenant_id,
                    account_id=account_id,
                    risk_type="restore_failed",
                    reason="账号备份恢复失败",
                    job_message_id=message_id,
                )
            )
            await session.commit()
        raise ValueError("ACCOUNT_BACKUP_RESTORE_FAILED") from exc
    finally:
        plaintext = ""


def open_sealed_backup(
    *,
    master_key: bytes,
    tenant_id: str,
    account_id: int,
    message_id: str,
    nonce: str,
    ciphertext: str,
) -> str:
    """解开封存内容。调用方不得把返回值写入 HTTP 响应或日志。"""

    if len(master_key) != 32:
        raise ValueError("BACKUP_KEY_UNAVAILABLE")
    return AESGCM(master_key).decrypt(
        base64.b64decode(nonce),
        base64.b64decode(ciphertext),
        _aad(tenant_id=tenant_id, account_id=account_id, message_id=message_id),
    ).decode()


class AccountBackupWorkerHandler:
    """把账号 Vault 引用解开后立即封存。失败只记风险码，不把明文写入作业记录。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        secrets: SecretUnwrapper,
        sealer: AccountBackupSealer | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._secrets = secrets
        self._sealer = sealer

    async def __call__(
        self,
        *,
        tenant_id: str,
        requested_by: str,
        payload: dict[str, JsonValue],
        message_id: str,
    ) -> None:
        account_id = _payload_int(payload, "account_id")
        sealer = self._sealer
        if sealer is None:
            try:
                sealer = backup_sealer_from_settings()
            except ValueError as exc:
                async with self._session_factory() as session:
                    await _fail_without_account_mutation(
                        session,
                        tenant_id=tenant_id,
                        account_id=account_id,
                        requested_by=requested_by,
                        message_id=message_id,
                        error_code=_safe_error_code(exc),
                    )
                raise ValueError("ACCOUNT_BACKUP_FAILED") from exc

        async with self._session_factory() as session:
            account = await _load_account(session, tenant_id=tenant_id, account_id=account_id)
            if account is None:
                await _record_run(
                    session,
                    message_id=message_id,
                    tenant_id=tenant_id,
                    requested_by=requested_by,
                    status="failed",
                    error_code="ACCOUNT_NOT_FOUND",
                    reason=BACKUP_FAILED_COPY,
                )
                await session.commit()
                raise ValueError("ACCOUNT_NOT_FOUND")
            error_code = _configuration_error(account)
            if error_code is not None:
                await _fail(
                    session,
                    account=account,
                    tenant_id=tenant_id,
                    requested_by=requested_by,
                    message_id=message_id,
                    error_code=error_code,
                )
                raise ValueError("ACCOUNT_BACKUP_FAILED")
            secret_id = account.secret_id
            await _record_run(
                session,
                message_id=message_id,
                tenant_id=tenant_id,
                requested_by=requested_by,
                status="running",
                error_code=None,
                reason=None,
            )
            await session.commit()

        plaintext = ""
        nonce = ""
        ciphertext = ""
        try:
            plaintext = await _unwrap(self._secrets, secret_id, tenant_id=tenant_id)
            nonce, ciphertext = sealer.seal(
                tenant_id=tenant_id,
                account_id=account_id,
                message_id=message_id,
                plaintext=plaintext,
            )
        except Exception as exc:
            async with self._session_factory() as session:
                account = await session.get(Account, account_id)
                if account is not None and account.tenant_id == tenant_id:
                    await _fail(
                        session,
                        account=account,
                        tenant_id=tenant_id,
                        requested_by=requested_by,
                        message_id=message_id,
                        error_code=_safe_error_code(exc),
                    )
            raise ValueError("ACCOUNT_BACKUP_FAILED") from exc
        finally:
            plaintext = ""

        async with self._session_factory() as session:
            session.add(
                AccountBackup(
                    tenant_id=tenant_id,
                    account_id=account_id,
                    message_id=message_id,
                    secret_id=secret_id,
                    nonce=nonce,
                    ciphertext=ciphertext,
                )
            )
            await _record_run(
                session,
                message_id=message_id,
                tenant_id=tenant_id,
                requested_by=requested_by,
                status="completed",
                error_code=None,
                reason=BACKUP_SUCCESS_COPY,
            )
            await session.commit()


def _aad(*, tenant_id: str, account_id: int, message_id: str) -> bytes:
    return f"{tenant_id}:{account_id}:{message_id}".encode()


def _configuration_error(account: Account) -> str | None:
    if account.status != "active":
        return "ACCOUNT_INACTIVE"
    if not account.secret_id.strip():
        return "ACCOUNT_SECRET_REFERENCE_MISSING"
    return None


async def _load_account(
    session: AsyncSession, *, tenant_id: str, account_id: int
) -> Account | None:
    result = await session.execute(
        select(Account).where(Account.id == account_id).where(Account.tenant_id == tenant_id)
    )
    return result.scalar_one_or_none()


async def _fail(
    session: AsyncSession,
    *,
    account: Account,
    tenant_id: str,
    requested_by: str,
    message_id: str,
    error_code: str,
) -> None:
    session.add(
        AccountRisk(
            tenant_id=tenant_id,
            account_id=account.id,
            risk_type=RISK_TYPE_BACKUP_FAILED,
            reason=BACKUP_FAILED_COPY,
            job_message_id=message_id,
        )
    )
    await _record_run(
        session,
        message_id=message_id,
        tenant_id=tenant_id,
        requested_by=requested_by,
        status="failed",
        error_code=error_code,
        reason=BACKUP_FAILED_COPY,
    )
    await session.commit()


async def _fail_without_account_mutation(
    session: AsyncSession,
    *,
    tenant_id: str,
    account_id: int,
    requested_by: str,
    message_id: str,
    error_code: str,
) -> None:
    account = await _load_account(session, tenant_id=tenant_id, account_id=account_id)
    if account is None:
        await _record_run(
            session,
            message_id=message_id,
            tenant_id=tenant_id,
            requested_by=requested_by,
            status="failed",
            error_code=error_code,
            reason=BACKUP_FAILED_COPY,
        )
        await session.commit()
        return
    await _fail(
        session,
        account=account,
        tenant_id=tenant_id,
        requested_by=requested_by,
        message_id=message_id,
        error_code=error_code,
    )


async def _unwrap(secrets: SecretUnwrapper, secret_id: str, *, tenant_id: str) -> str:
    value = secrets.unwrap(secret_id, tenant_id=tenant_id)
    if isinstance(value, str):
        return value
    return await value


async def _record_run(
    session: AsyncSession,
    *,
    message_id: str,
    tenant_id: str,
    requested_by: str,
    status: str,
    error_code: str | None,
    reason: str | None,
) -> None:
    run = await session.get(AutomationJobRun, message_id)
    if run is None:
        run = AutomationJobRun(
            message_id=message_id,
            tenant_id=tenant_id,
            job_type=JOB_TYPE,
            requested_by=requested_by,
        )
        session.add(run)
    run.status = status
    run.error_code = error_code
    run.reason = reason


def _payload_int(payload: dict[str, JsonValue], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("AUTOMATION_JOB_PAYLOAD_INVALID")
    return value


def _safe_error_code(exc: Exception) -> str:
    return persisted_error_code(exc)
