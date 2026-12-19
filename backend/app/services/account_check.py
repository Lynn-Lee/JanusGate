"""#t73 account.check：不解包凭据的账号配置健康检查。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.account import Account, AccountRisk
from app.models.asset import Asset
from app.models.automation import AutomationJobRun
from app.services.automation_worker import JsonValue

CHECK_FAILED_COPY = "账号配置检查失败"
CHECK_SUCCESS_COPY = "账号配置正常"
RISK_TYPE_CHECK_FAILED = "check_failed"


class AccountCheckWorkerHandler:
    """校验账号与资产引用完整性；不读取 Vault 明文，不建立远端连接。"""

    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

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
            result = await session.execute(
                select(Account, Asset)
                .join(Asset, Account.asset_id == Asset.id)
                .where(Account.id == account_id)
                .where(Account.tenant_id == tenant_id)
                .where(Asset.tenant_id == tenant_id)
            )
            row = result.one_or_none()
            if row is None:
                await _record_run(
                    session,
                    message_id=message_id,
                    tenant_id=tenant_id,
                    requested_by=requested_by,
                    status="failed",
                    error_code="ACCOUNT_NOT_FOUND",
                    reason=CHECK_FAILED_COPY,
                )
                await session.commit()
                # 已提交终态 failed（ACCOUNT_NOT_FOUND）是确定性失败：正常返回让 worker ack，
                # 不抛异常滞留 PEL 反复重投至死信。
                return

            account, asset = row
            error_code = _configuration_error(account, asset)
            if error_code is not None:
                session.add(
                    AccountRisk(
                        tenant_id=tenant_id,
                        account_id=account.id,
                        risk_type=RISK_TYPE_CHECK_FAILED,
                        reason=CHECK_FAILED_COPY,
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
                    reason=CHECK_FAILED_COPY,
                )
                await session.commit()
                # 配置类确定性失败已提交终态 failed + 白名单 error_code：正常返回让 worker ack。
                return

            await _record_run(
                session,
                message_id=message_id,
                tenant_id=tenant_id,
                requested_by=requested_by,
                status="completed",
                error_code=None,
                reason=CHECK_SUCCESS_COPY,
            )
            await session.commit()


def _configuration_error(account: Account, asset: Asset) -> str | None:
    if account.status != "active":
        return "ACCOUNT_INACTIVE"
    if not asset.is_active:
        return "ASSET_INACTIVE"
    if not account.username.strip():
        return "ACCOUNT_USERNAME_MISSING"
    if not account.protocol.strip():
        return "ACCOUNT_PROTOCOL_MISSING"
    if not account.secret_id.strip():
        return "ACCOUNT_SECRET_REFERENCE_MISSING"
    return None


async def _record_run(
    session: AsyncSession,
    *,
    message_id: str,
    tenant_id: str,
    requested_by: str,
    status: str,
    error_code: str | None,
    reason: str,
) -> None:
    run = await session.get(AutomationJobRun, message_id)
    if run is None:
        run = AutomationJobRun(
            message_id=message_id,
            tenant_id=tenant_id,
            job_type="account.check",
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
