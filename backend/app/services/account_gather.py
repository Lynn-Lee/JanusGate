"""#t73 account.gather：发现远端账号名，不采集或保存远端凭据。"""
from __future__ import annotations

import re
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.account import Account, AccountRisk
from app.models.asset import Asset
from app.models.automation import AutomationJobRun
from app.services.automation_worker import JsonValue

GATHER_FAILED_COPY = "账号发现失败"
GATHER_SUCCESS_COPY = "账号发现完成"
RISK_TYPE_GATHER_FAILED = "gather_failed"
JOB_TYPE = "account.gather"
DISCOVERED_STATUS = "discovered"
_USERNAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,99}$")


@dataclass(frozen=True)
class AccountGatherTarget:
    asset_id: int
    tenant_id: str
    host: str
    port: int
    asset_name: str
    bootstrap_username: str
    protocol: str = "ssh"


class SecretUnwrapper(Protocol):
    def unwrap(self, secret_id: str) -> Awaitable[str] | str: ...


class HostKeyApprovalLookup(Protocol):
    async def approved_public_key(self, *, tenant_id: str, asset_id: str | int) -> str: ...


class RemoteAccountGatherer(Protocol):
    """在已验证 SSH 目标上返回账号名；不得返回密码、私钥或 token。"""

    def gather(
        self,
        *,
        target: AccountGatherTarget,
        bootstrap_secret_plaintext: str,
        trusted_host_key: str,
    ) -> Awaitable[list[str]]: ...


class AlwaysFailRemoteAccountGatherer:
    """未显式装配真实发现执行器时 fail-closed。"""

    async def gather(
        self,
        *,
        target: AccountGatherTarget,
        bootstrap_secret_plaintext: str,
        trusted_host_key: str,
    ) -> list[str]:
        del target, bootstrap_secret_plaintext, trusted_host_key
        raise ValueError("SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED")


class AccountGatherWorkerHandler:
    """发现账号名并创建无凭据的 discovered 记录。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        secrets: SecretUnwrapper,
        host_keys: HostKeyApprovalLookup,
        gatherer: RemoteAccountGatherer | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._secrets = secrets
        self._host_keys = host_keys
        self._gatherer = gatherer or AlwaysFailRemoteAccountGatherer()

    async def __call__(
        self,
        *,
        tenant_id: str,
        requested_by: str,
        payload: dict[str, JsonValue],
        message_id: str,
    ) -> None:
        asset_id = _payload_int(payload, "asset_id")
        async with self._session_factory() as session:
            asset_result = await session.execute(
                select(Asset).where(
                    Asset.id == asset_id,
                    Asset.tenant_id == tenant_id,
                    Asset.is_active.is_(True),
                )
            )
            asset = asset_result.scalar_one_or_none()
            bootstrap_result = await session.execute(
                select(Account)
                .where(
                    Account.asset_id == asset_id,
                    Account.tenant_id == tenant_id,
                    Account.protocol == "ssh",
                    Account.status == "active",
                )
                .order_by(Account.id.asc())
            )
            bootstrap = bootstrap_result.scalars().first()
            if asset is None or bootstrap is None:
                await _record_run(
                    session,
                    message_id=message_id,
                    tenant_id=tenant_id,
                    requested_by=requested_by,
                    status="failed",
                    error_code="ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND",
                    reason=GATHER_FAILED_COPY,
                )
                await session.commit()
                raise ValueError("ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND")
            target = AccountGatherTarget(
                asset_id=asset.id,
                tenant_id=tenant_id,
                host=asset.address,
                port=int(asset.port or 22),
                asset_name=asset.name,
                bootstrap_username=bootstrap.username,
            )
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
            bootstrap_secret = await _unwrap(self._secrets, bootstrap.secret_id)
            discovered = await self._gatherer.gather(
                target=target,
                bootstrap_secret_plaintext=bootstrap_secret,
                trusted_host_key=trusted,
            )
            usernames = _normalized_usernames(discovered)
        except Exception as exc:
            async with self._session_factory() as session:
                session.add(
                    AccountRisk(
                        tenant_id=tenant_id,
                        account_id=bootstrap.id,
                        risk_type=RISK_TYPE_GATHER_FAILED,
                        reason=GATHER_FAILED_COPY,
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
                    reason=GATHER_FAILED_COPY,
                )
                await session.commit()
            raise ValueError("ACCOUNT_GATHER_FAILED") from exc

        async with self._session_factory() as session:
            existing_result = await session.execute(
                select(Account.username).where(
                    Account.tenant_id == tenant_id,
                    Account.asset_id == target.asset_id,
                    Account.protocol == "ssh",
                )
            )
            existing = {str(username) for username in existing_result.scalars().all()}
            created = 0
            for username in usernames:
                if username in existing:
                    continue
                session.add(
                    Account(
                        tenant_id=tenant_id,
                        asset_id=target.asset_id,
                        username=username,
                        protocol="ssh",
                        secret_id="",  # nosec B106 - 新发现账号尚无托管凭据
                        status=DISCOVERED_STATUS,
                        credential_type=None,
                    )
                )
                existing.add(username)
                created += 1
            await _record_run(
                session,
                message_id=message_id,
                tenant_id=tenant_id,
                requested_by=requested_by,
                status="completed",
                error_code=None,
                reason=GATHER_SUCCESS_COPY,
                summary=f"{target.asset_name} · 新发现 {created} 个账号",
            )
            await session.commit()


def _normalized_usernames(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        username = value.strip()
        if username and _USERNAME_PATTERN.fullmatch(username) and username not in seen:
            result.append(username)
            seen.add(username)
    return result


async def _fail_run(
    session: AsyncSession,
    *,
    message_id: str,
    tenant_id: str,
    requested_by: str,
    error_code: str,
) -> None:
    await _record_run(
        session,
        message_id=message_id,
        tenant_id=tenant_id,
        requested_by=requested_by,
        status="failed",
        error_code=error_code,
        reason=GATHER_FAILED_COPY,
    )


async def _record_run(
    session: AsyncSession,
    *,
    message_id: str,
    tenant_id: str,
    requested_by: str,
    status: str,
    error_code: str | None,
    reason: str | None,
    summary: str | None = None,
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
    if summary is not None:
        run.playbook_name = summary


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
