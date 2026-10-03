"""#t73 verify_gateway_account：仅校验已加入网域的 SSH 网关账号。"""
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
from app.models.zone import ZoneGateway
from app.services.automation_worker import JsonValue

JOB_TYPE = "account.verify_gateway"
GATEWAY_VERIFY_FAILED_COPY = "网关账号校验失败"
GATEWAY_VERIFY_SUCCESS_COPY = "网关账号校验通过"
GATEWAY_STATUS_UNVERIFIED = "unverified"
GATEWAY_STATUS_VERIFYING = "verifying"
GATEWAY_STATUS_SUCCESS = "success"
GATEWAY_STATUS_FAILED = "failed"
RISK_TYPE_GATEWAY_VERIFY_FAILED = "gateway_verify_failed"


@dataclass(frozen=True)
class GatewayVerifyTarget:
    account_id: int
    tenant_id: str
    username: str
    protocol: str
    secret_id: str
    host: str
    port: int
    asset_id: int


class SecretUnwrapper(Protocol):
    def unwrap(self, secret_id: str) -> Awaitable[str] | str: ...


class HostKeyApprovalLookup(Protocol):
    async def approved_public_key(self, *, tenant_id: str, asset_id: str | int) -> str: ...


class GatewayAccountProbe(Protocol):
    """探测网关账号能否用已批准主机密钥登录；测试注入成功或失败实现。"""

    def probe(
        self,
        *,
        target: GatewayVerifyTarget,
        secret_plaintext: str,
        trusted_host_key: str,
    ) -> Awaitable[None]: ...


class AlwaysFailGatewayAccountProbe:
    """未装配真实探测时 fail-closed，不把凭据写入异常。"""

    async def probe(
        self,
        *,
        target: GatewayVerifyTarget,
        secret_plaintext: str,
        trusted_host_key: str,
    ) -> None:
        del target, secret_plaintext, trusted_host_key
        raise ValueError("GATEWAY_VERIFY_PROBE_FAILED")


class AccountGatewayVerifyWorkerHandler:
    """校验网关账号：必须是同租户 ZoneGateway 成员，且主机密钥已批准。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        secrets: SecretUnwrapper,
        host_keys: HostKeyApprovalLookup,
        probe: GatewayAccountProbe | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._secrets = secrets
        self._host_keys = host_keys
        self._probe = probe or AlwaysFailGatewayAccountProbe()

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
            account, asset = await _load_account_asset(
                session, tenant_id=tenant_id, account_id=account_id
            )
            if account is None or asset is None:
                await _record_run(
                    session,
                    message_id=message_id,
                    tenant_id=tenant_id,
                    requested_by=requested_by,
                    status="failed",
                    error_code="ACCOUNT_NOT_FOUND",
                    reason=GATEWAY_VERIFY_FAILED_COPY,
                )
                await session.commit()
                raise ValueError("ACCOUNT_NOT_FOUND")

            error_code = await _precheck(session, account=account, asset=asset, host_keys=self._host_keys)
            if error_code is not None:
                await _fail(
                    session,
                    account=account,
                    tenant_id=tenant_id,
                    requested_by=requested_by,
                    message_id=message_id,
                    error_code=error_code,
                )
                raise ValueError("ACCOUNT_GATEWAY_VERIFY_FAILED")

            trusted_host_key = (
                await self._host_keys.approved_public_key(tenant_id=tenant_id, asset_id=asset.id)
            ).strip()
            target = GatewayVerifyTarget(
                account_id=account.id,
                tenant_id=account.tenant_id,
                username=account.username,
                protocol=account.protocol,
                secret_id=account.secret_id,
                host=asset.address,
                port=int(asset.port or 22),
                asset_id=asset.id,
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

        plaintext = ""
        try:
            plaintext = await _unwrap(self._secrets, target.secret_id)
            await self._probe.probe(
                target=target,
                secret_plaintext=plaintext,
                trusted_host_key=trusted_host_key,
            )
        except Exception as exc:
            async with self._session_factory() as session:
                account = await session.get(Account, account_id)
                if account is not None:
                    await _fail(
                        session,
                        account=account,
                        tenant_id=tenant_id,
                        requested_by=requested_by,
                        message_id=message_id,
                        error_code=_safe_error_code(exc),
                    )
                else:
                    await session.commit()
            raise ValueError("ACCOUNT_GATEWAY_VERIFY_FAILED") from exc
        finally:
            plaintext = ""

        async with self._session_factory() as session:
            account = await session.get(Account, account_id)
            if account is not None:
                account.gateway_verify_status = GATEWAY_STATUS_SUCCESS
                account.last_gateway_verify_message_id = message_id
                account.last_gateway_verify_at = datetime.now(UTC)
            await _record_run(
                session,
                message_id=message_id,
                tenant_id=tenant_id,
                requested_by=requested_by,
                status="completed",
                error_code=None,
                reason=GATEWAY_VERIFY_SUCCESS_COPY,
            )
            await session.commit()


async def _precheck(
    session: AsyncSession,
    *,
    account: Account,
    asset: Asset,
    host_keys: HostKeyApprovalLookup,
) -> str | None:
    if account.protocol.lower() != "ssh":
        return "ACCOUNT_GATEWAY_VERIFY_SSH_ONLY"
    if account.status != "active" or not asset.is_active:
        return "ACCOUNT_INACTIVE"
    membership = await session.execute(
        select(ZoneGateway.id)
        .where(ZoneGateway.tenant_id == account.tenant_id)
        .where(ZoneGateway.asset_id == asset.id)
        .limit(1)
    )
    if membership.scalar_one_or_none() is None:
        return "ACCOUNT_NOT_ZONE_GATEWAY"
    approved = await host_keys.approved_public_key(tenant_id=account.tenant_id, asset_id=asset.id)
    if not approved.strip():
        return "HOST_KEY_UNAPPROVED"
    return None


async def _fail(
    session: AsyncSession,
    *,
    account: Account,
    tenant_id: str,
    requested_by: str,
    message_id: str,
    error_code: str,
) -> None:
    account.gateway_verify_status = GATEWAY_STATUS_FAILED
    account.last_gateway_verify_message_id = message_id
    account.last_gateway_verify_at = datetime.now(UTC)
    session.add(
        AccountRisk(
            tenant_id=tenant_id,
            account_id=account.id,
            risk_type=RISK_TYPE_GATEWAY_VERIFY_FAILED,
            reason=GATEWAY_VERIFY_FAILED_COPY,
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
        reason=GATEWAY_VERIFY_FAILED_COPY,
    )
    await session.commit()


async def _unwrap(secrets: SecretUnwrapper, secret_id: str) -> str:
    value = secrets.unwrap(secret_id)
    if isinstance(value, str):
        return value
    return await value


async def _load_account_asset(
    session: AsyncSession, *, tenant_id: str, account_id: int
) -> tuple[Account | None, Asset | None]:
    result = await session.execute(
        select(Account, Asset)
        .join(Asset, Account.asset_id == Asset.id)
        .where(Account.id == account_id)
        .where(Account.tenant_id == tenant_id)
        .where(Asset.tenant_id == tenant_id)
    )
    row = result.one_or_none()
    if row is None:
        return None, None
    return row[0], row[1]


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
    if exc.args and isinstance(exc.args[0], str) and exc.args[0]:
        return str(exc.args[0])[:120]
    message = str(exc).strip()
    if message:
        return message[:120]
    return exc.__class__.__name__[:120]
