"""Credential rotation worker primitives."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.audits.typed import record_password_change, worker_actor, write_audit_after_commit
from app.models.account import Account, CredentialRotation
from app.models.asset import Asset
from app.models.automation import AutomationJobRun
from app.services.automation_worker import JsonValue
from app.services.persisted_error_code import persisted_error_code


@dataclass(frozen=True)
class CredentialRotationResult:
    secret_id: str


class CredentialRotator(Protocol):
    async def rotate(
        self, account: Account, rotation: CredentialRotation
    ) -> CredentialRotationResult: ...


class VaultBoundCredentialRotator:
    """按 Vault 提供者决定这次轮换能不能做。

    ``VAULT_PROVIDER=local`` 是进程内内存，立刻拒绝，错误码
    ``LOCAL_VAULT_ROTATION_REFUSED``。HTTP Vault 当前没有主机侧改密执行器，
    抛出已有约定码 ``CONNECTOR_ROTATION_FAILED``。两种失败都不读取明文，也不改账号。
    """

    def __init__(self, *, provider: str) -> None:
        self.provider = provider

    async def rotate(
        self, account: Account, rotation: CredentialRotation
    ) -> CredentialRotationResult:
        del account, rotation
        if self.provider != "http":
            raise ValueError("LOCAL_VAULT_ROTATION_REFUSED")
        raise ValueError("CONNECTOR_ROTATION_FAILED")


class CredentialRotationWorker:
    def __init__(self, *, session: AsyncSession, rotator: CredentialRotator) -> None:
        self._session = session
        self._rotator = rotator

    async def run_due_rotations(self, *, now: datetime | None = None, limit: int = 20) -> int:
        if limit <= 0:
            return 0

        cutoff = _as_utc(now or datetime.now(UTC))
        result = await self._session.execute(_due_rotation_query(cutoff, limit))
        due_rotations = result.all()

        processed = 0
        pending: list[tuple[Account, CredentialRotation]] = []
        for rotation, account in due_rotations:
            rotation.previous_secret_id = account.secret_id
            try:
                rotated = await self._rotator.rotate(account, rotation)
            except Exception as exc:
                rotation.status = "failed"
                rotation.error_code = _error_code(exc)
            else:
                account.secret_id = rotated.secret_id
                rotation.new_secret_id = rotated.secret_id
                rotation.error_code = None
                rotation.status = "completed"
            pending.append((account, rotation))
            processed += 1

        if processed:
            await self._session.commit()
            for account, rotation in pending:
                await _audit_rotation(self._session, account, rotation)
        return processed

    async def rollback_completed_rotation(self, *, rotation_id: int) -> bool:
        result = await self._session.execute(
            select(CredentialRotation, Account)
            .join(Account, CredentialRotation.account_id == Account.id)
            .where(CredentialRotation.id == rotation_id)
        )
        row = result.one_or_none()
        if row is None:
            return False

        rotation, account = row
        if (
            rotation.status != "completed"
            or rotation.previous_secret_id is None
            or account.secret_id != rotation.new_secret_id
        ):
            return False

        account.secret_id = rotation.previous_secret_id
        rotation.status = "rolled_back"
        await self._session.commit()
        return True


class CredentialRotateWorkerHandler:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        rotator: CredentialRotator,
        job_type: str = "credential.rotate",
    ) -> None:
        self._session_factory = session_factory
        self._rotator = rotator
        self._job_type = job_type

    async def __call__(
        self,
        *,
        tenant_id: str,
        requested_by: str,
        payload: dict[str, JsonValue],
        message_id: str,
    ) -> None:
        account_id = _payload_int(payload, "account_id")
        reason = _payload_optional_str(payload, "reason")

        async with self._session_factory() as session:
            account = await _get_active_account(session, tenant_id=tenant_id, account_id=account_id)
            if account is None:
                raise ValueError("ACCOUNT_NOT_FOUND")

            rotation = CredentialRotation(
                tenant_id=account.tenant_id,
                account_id=account.id,
                status="scheduled",
                reason=reason,
                requested_by=requested_by,
                scheduled_at=None,
            )
            session.add(rotation)
            await session.flush()

            run = AutomationJobRun(
                message_id=message_id,
                tenant_id=tenant_id,
                job_type=self._job_type,
                status="running",
                requested_by=requested_by,
            )
            session.add(run)

            rotation.previous_secret_id = account.secret_id
            try:
                rotated = await self._rotator.rotate(account, rotation)
            except Exception as exc:
                rotation.status = "failed"
                rotation.error_code = _error_code(exc)
                run.status = "failed"
                run.error_code = rotation.error_code
            else:
                account.secret_id = rotated.secret_id
                rotation.new_secret_id = rotated.secret_id
                rotation.error_code = None
                rotation.status = "completed"
                run.status = "completed"
                run.error_code = None
            await session.commit()
            await _audit_rotation(session, account, rotation)


async def _audit_rotation(
    session: AsyncSession, account: Account, rotation: CredentialRotation
) -> None:
    """轮换业务已提交后写一条改密日志。成功和失败都记。

    写入账号名和资产名，供删除后仍能显示「账号名 @ 资产名」。
    不读取、不写入 secret 引用、口令或失败原因原文。
    审计写入失败时不抛出，已提交的轮换结果保持成功。
    """

    await write_audit_after_commit(
        record_password_change(
            actor=worker_actor(
                requested_by=rotation.requested_by,
                tenant_id=account.tenant_id,
            ),
            resource_type="account",
            resource_id=str(account.id),
            action="credential.rotate",
            status=rotation.status,
            message="凭据轮换成功" if rotation.status == "completed" else "凭据轮换失败",
            metadata={
                "rotation_id": rotation.id,
                "protocol": account.protocol,
                "status": rotation.status,
                "account_username": account.username,
                "asset_name": await _asset_display_name(session, account.asset_id),
            },
        )
    )


async def _asset_display_name(session: AsyncSession, asset_id: int) -> str:
    """取资产名。查不到或查询失败时返回空字符串，不把已提交的轮换变成失败。"""

    try:
        asset = await session.get(Asset, asset_id)
    except Exception:
        return ""
    if asset is None:
        return ""
    return asset.name


def _due_rotation_query(
    now: datetime, limit: int
) -> Select[tuple[CredentialRotation, Account]]:
    return (
        select(CredentialRotation, Account)
        .join(Account, CredentialRotation.account_id == Account.id)
        .where(CredentialRotation.status == "scheduled")
        .where(
            or_(
                CredentialRotation.scheduled_at.is_(None),
                CredentialRotation.scheduled_at <= now,
            )
        )
        .order_by(CredentialRotation.id)
        .limit(limit)
    )


async def _get_active_account(
    session: AsyncSession,
    *,
    tenant_id: str,
    account_id: int,
) -> Account | None:
    result = await session.execute(
        select(Account)
        .where(Account.id == account_id)
        .where(Account.tenant_id == tenant_id)
        .where(Account.status == "active")
    )
    return result.scalar_one_or_none()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _error_code(exc: Exception) -> str:
    """把轮换失败收成可落库的错误码。

    只保留白名单中的精确错误码。其它情况只保存异常类名，并截断到列宽 120。
    口令、私钥、带前缀的伪造码和自定义 ``__str__`` 不会写入
    ``credential_rotations.error_code``，也不会经同一返回值写入作业运行记录。
    """

    return persisted_error_code(exc)


def _payload_int(payload: dict[str, JsonValue], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("AUTOMATION_JOB_PAYLOAD_INVALID")
    return value


def _payload_optional_str(payload: dict[str, JsonValue], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("AUTOMATION_JOB_PAYLOAD_INVALID")
    return value
