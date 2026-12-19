"""#t73 account.gather：发现账号名并建立脱敏 discovered 记录。"""
from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base
from app.models.account import Account
from app.models.asset import Asset, Platform
from app.models.automation import AutomationJobRun
from app.services.account_gather import (
    AccountGatherTarget,
    AccountGatherWorkerHandler,
)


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
    def __init__(self, value: str) -> None:
        self.value = value
        self.calls: list[str] = []

    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        self.calls.append(secret_id)
        return self.value


class FakeHostKeys:
    async def approved_public_key(self, *, tenant_id: str, asset_id: str | int) -> str:
        del tenant_id, asset_id
        return "ssh-ed25519 AAAAhost"


class RecordingGatherer:
    def __init__(self, usernames: list[str] | None = None, *, fail: bool = False) -> None:
        self.usernames = usernames or []
        self.fail = fail
        self.calls: list[tuple[AccountGatherTarget, str, str]] = []

    async def gather(
        self,
        *,
        target: AccountGatherTarget,
        bootstrap_secret_plaintext: str,
        trusted_host_key: str,
    ) -> list[str]:
        self.calls.append((target, bootstrap_secret_plaintext, trusted_host_key))
        if self.fail:
            raise ValueError("SSH_ACCOUNT_GATHER_FAILED")
        return self.usernames


async def seed_asset(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name="prod", address="203.0.113.10", platform_id=1, tenant_id="tenant-a"))
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="bootstrap",
                protocol="ssh",
                secret_id="sec_bootstrap",
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_account_gather_creates_discovered_accounts_without_credentials(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_asset(session_factory)
    secrets = FakeSecrets("bootstrap-secret")
    gatherer = RecordingGatherer(["bootstrap", "ops", "ops"])
    handler = AccountGatherWorkerHandler(
        session_factory=session_factory,
        secrets=secrets,
        host_keys=FakeHostKeys(),
        gatherer=gatherer,
    )

    await handler(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={"asset_id": 1},
        message_id="gather-ok",
    )

    async with session_factory() as session:
        accounts = list((await session.execute(select(Account).order_by(Account.id))).scalars().all())
        run = await session.get(AutomationJobRun, "gather-ok")
    assert [account.username for account in accounts] == ["bootstrap", "ops"]
    discovered = accounts[1]
    assert discovered.status == "discovered"
    assert discovered.secret_id == ""
    assert run is not None and run.job_type == "account.gather" and run.status == "completed"
    assert secrets.calls == ["sec_bootstrap"]
    assert gatherer.calls[0][1] == "bootstrap-secret"
    assert "bootstrap-secret" not in (run.reason or "")


@pytest.mark.asyncio
async def test_account_gather_failure_does_not_create_records(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_asset(session_factory)
    handler = AccountGatherWorkerHandler(
        session_factory=session_factory,
        secrets=FakeSecrets("bootstrap-secret"),
        host_keys=FakeHostKeys(),
        gatherer=RecordingGatherer(fail=True),
    )

    with pytest.raises(ValueError, match="ACCOUNT_GATHER_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"asset_id": 1},
            message_id="gather-fail",
        )

    async with session_factory() as session:
        accounts = list((await session.execute(select(Account))).scalars().all())
        run = await session.get(AutomationJobRun, "gather-fail")
    assert len(accounts) == 1
    assert run is not None and run.status == "failed"
