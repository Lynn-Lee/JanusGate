"""#t73 account.remove：通过显式远端执行器移除 SSH 账号。"""
from __future__ import annotations

from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.account import Account, AccountRisk
from app.models.asset import Asset
from app.models.automation import AutomationJobRun
from app.services.automation_worker import JsonValue

REMOVE_FAILED_COPY = "移除失败"
REMOVE_DENIED_COPY = "无法移除"
RISK_TYPE_REMOVE_FAILED = "remove_failed"
JOB_TYPE = "account.remove"


@dataclass(frozen=True)
class AccountRemoveTarget:
    account_id: int
    tenant_id: str
    username: str
    protocol: str
    secret_id: str
    host: str
    port: int
    asset_id: int
    asset_name: str


class SecretUnwrapper(Protocol):
    def unwrap(self, secret_id: str) -> Awaitable[str] | str: ...


class HostKeyApprovalLookup(Protocol):
    async def approved_public_key(self, *, tenant_id: str, asset_id: str | int) -> str: ...


class RemoteAccountRemover(Protocol):
    """在已验证主机密钥的 SSH 目标上执行受控账号移除。"""

    def remove(
        self,
        *,
        target: AccountRemoveTarget,
        secret_plaintext: str,
        trusted_host_key: str,
    ) -> Awaitable[None]: ...


class AlwaysFailRemoteAccountRemover:
    """未显式装配真实执行器时 fail-closed，避免误删远端账号。"""

    async def remove(
        self,
        *,
        target: AccountRemoveTarget,
        secret_plaintext: str,
        trusted_host_key: str,
    ) -> None:
        del target, secret_plaintext, trusted_host_key
        raise ValueError("SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED")


class AccountRemoveWorkerHandler:
    """远端成功后才将本地账号标为 removed；失败保留 active 状态并记风险。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        secrets: SecretUnwrapper,
        host_keys: HostKeyApprovalLookup,
        remover: RemoteAccountRemover | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._secrets = secrets
        self._host_keys = host_keys
        self._remover = remover or AlwaysFailRemoteAccountRemover()

    async def __call__(
        self,
        *,
        tenant_id: str,
        requested_by: str,
        payload: dict[str, JsonValue],
        message_id: str,
    ) -> None:
        account_id = _payload_int(payload, "account_id")
        async with self._session_factory() as session:
            row = await session.execute(
                select(Account, Asset)
                .join(Asset, Account.asset_id == Asset.id)
                .where(Account.id == account_id)
                .where(Account.tenant_id == tenant_id)
                .where(Asset.tenant_id == tenant_id)
            )
            pair = row.one_or_none()
            if pair is None:
                await _record_run(
                    session,
                    message_id=message_id,
                    tenant_id=tenant_id,
                    requested_by=requested_by,
                    status="failed",
                    error_code="ACCOUNT_NOT_FOUND",
                    reason=REMOVE_FAILED_COPY,
                )
                await session.commit()
                raise ValueError("ACCOUNT_NOT_FOUND")
            account, asset = pair
            target = AccountRemoveTarget(
                account_id=account.id,
                tenant_id=account.tenant_id,
                username=account.username,
                protocol=account.protocol,
                secret_id=account.secret_id,
                host=asset.address,
                port=int(asset.port or 22),
                asset_id=asset.id,
                asset_name=asset.name,
            )
            if account.protocol.lower() != "ssh":
                await _fail_closed(
                    session,
                    account=account,
                    message_id=message_id,
                    tenant_id=tenant_id,
                    requested_by=requested_by,
                    error_code="ACCOUNT_REMOVE_SSH_ONLY",
                    reason=REMOVE_DENIED_COPY,
                )
                raise ValueError("ACCOUNT_REMOVE_SSH_ONLY")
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

        try:
            trusted = await self._host_keys.approved_public_key(
                tenant_id=tenant_id, asset_id=target.asset_id
            )
            if not trusted:
                raise ValueError("HOST_KEY_UNAPPROVED")
            plaintext = await _unwrap(self._secrets, target.secret_id)
            await self._remover.remove(
                target=target,
                secret_plaintext=plaintext,
                trusted_host_key=trusted,
            )
        except Exception as exc:
            async with self._session_factory() as session:
                failed_account = await session.get(Account, account_id)
                session.add(
                    AccountRisk(
                        tenant_id=tenant_id,
                        account_id=account_id,
                        risk_type=RISK_TYPE_REMOVE_FAILED,
                        reason=REMOVE_FAILED_COPY,
                        job_message_id=message_id,
                    )
                )
                await _record_run(
                    session,
                    message_id=message_id,
                    tenant_id=tenant_id,
                    requested_by=requested_by,
                    status="failed",
                    error_code=_safe_error_code(exc),
                    reason=REMOVE_FAILED_COPY,
                )
                if failed_account is not None:
                    failed_account.updated_at = datetime.now(UTC)
                await session.commit()
            raise ValueError("ACCOUNT_REMOVE_FAILED") from exc

        async with self._session_factory() as session:
            removed_account = await session.get(Account, account_id)
            if removed_account is not None:
                removed_account.status = "removed"
                removed_account.updated_at = datetime.now(UTC)
            await _record_run(
                session,
                message_id=message_id,
                tenant_id=tenant_id,
                requested_by=requested_by,
                status="completed",
                error_code=None,
                reason=None,
            )
            await session.commit()


async def _fail_closed(
    session: AsyncSession,
    *,
    account: Account,
    message_id: str,
    tenant_id: str,
    requested_by: str,
    error_code: str,
    reason: str,
) -> None:
    session.add(
        AccountRisk(
            tenant_id=tenant_id,
            account_id=account.id,
            risk_type=RISK_TYPE_REMOVE_FAILED,
            reason=reason,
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
        reason=reason,
    )
    await session.commit()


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


async def _unwrap(secrets: SecretUnwrapper, secret_id: str) -> str:
    value = secrets.unwrap(secret_id)
    if isinstance(value, str):
        return value
    return await value


def _payload_int(payload: dict[str, JsonValue], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("AUTOMATION_JOB_PAYLOAD_INVALID")
    return value


def _safe_error_code(exc: Exception) -> str:
    if exc.args and isinstance(exc.args[0], str) and exc.args[0]:
        return str(exc.args[0])[:120]
    message = str(exc).strip()
    return message[:120] if message else exc.__class__.__name__[:120]
