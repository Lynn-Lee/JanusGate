"""#t73 account.check worker contract tests."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base
from app.models.account import Account, AccountRisk
from app.models.asset import Asset, Platform
from app.models.automation import AutomationJobRun
from app.services.account_check import AccountCheckWorkerHandler


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def seed_account(
    session_factory: async_sessionmaker[AsyncSession], *, secret_id: str = "sec-1", active: bool = True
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
                is_active=active,
            )
        )
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol="ssh",
                secret_id=secret_id,
                status="active",
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_account_check_completes_without_unwrapping_or_remote_access(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_account(session_factory)
    handler = AccountCheckWorkerHandler(session_factory=session_factory)

    await handler(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={"account_id": 1},
        message_id="check-1",
    )

    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "check-1")
        risks = list((await session.execute(select(AccountRisk))).scalars())
    assert run is not None
    assert run.job_type == "account.check"
    assert run.status == "completed"
    assert risks == []


@pytest.mark.asyncio
async def test_account_check_records_config_risk_without_secret_leak(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_account(session_factory, secret_id="")
    handler = AccountCheckWorkerHandler(session_factory=session_factory)

    # 配置类确定性失败已提交终态：正常返回（让 worker ack），不再抛异常滞留 PEL。
    result = await handler(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={"account_id": 1},
        message_id="check-2",
    )
    assert result is None

    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "check-2")
        risk = (await session.execute(select(AccountRisk))).scalar_one()
    assert run is not None
    assert run.status == "failed"
    assert run.error_code == "ACCOUNT_SECRET_REFERENCE_MISSING"
    assert "sec-" not in str(run.reason)
    assert risk.risk_type == "check_failed"


@pytest.mark.asyncio
async def test_account_check_missing_account_returns_for_ack(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    # 账号不存在：已提交 failed + ACCOUNT_NOT_FOUND 后正常返回，worker 会 ack，不滞留 PEL。
    handler = AccountCheckWorkerHandler(session_factory=session_factory)
    result = await handler(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={"account_id": 999},
        message_id="check-missing",
    )
    assert result is None
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "check-missing")
    assert run is not None
    assert run.status == "failed"
    assert run.error_code == "ACCOUNT_NOT_FOUND"
