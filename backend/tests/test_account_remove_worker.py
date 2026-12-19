"""#t73 account.remove worker：远端删除成功/失败与安全边界。"""
from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base
from app.models.account import Account, AccountRisk
from app.models.asset import Asset, Platform
from app.models.automation import AutomationJobRun
from app.services.account_remove import (
    REMOVE_DENIED_COPY,
    REMOVE_FAILED_COPY,
    AccountRemoveTarget,
    AccountRemoveWorkerHandler,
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


class RecordingRemover:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[AccountRemoveTarget, str, str]] = []

    async def remove(
        self,
        *,
        target: AccountRemoveTarget,
        secret_plaintext: str,
        trusted_host_key: str,
    ) -> None:
        self.calls.append((target, secret_plaintext, trusted_host_key))
        if self.fail:
            raise ValueError("SSH_ACCOUNT_REMOVE_FAILED")


async def seed_account(
    session_factory: async_sessionmaker[AsyncSession], *, protocol: str = "ssh"
) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name="prod", address="203.0.113.10", platform_id=1, tenant_id="tenant-a"))
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol=protocol,
                secret_id="sec_deploy",
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_account_remove_marks_local_account_removed_after_remote_success(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_account(session_factory)
    secrets = FakeSecrets("admin-private-key")
    remover = RecordingRemover()
    handler = AccountRemoveWorkerHandler(
        session_factory=session_factory,
        secrets=secrets,
        host_keys=FakeHostKeys(),
        remover=remover,
    )

    await handler(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={"account_id": 1},
        message_id="remove-ok",
    )

    async with session_factory() as session:
        account = await session.get(Account, 1)
        run = await session.get(AutomationJobRun, "remove-ok")
        risks = list((await session.execute(select(AccountRisk))).scalars().all())
    assert account is not None and account.status == "removed"
    assert run is not None and run.job_type == "account.remove" and run.status == "completed"
    assert risks == []
    assert secrets.calls == ["sec_deploy"]
    assert len(remover.calls) == 1
    assert remover.calls[0][0].username == "deploy"
    assert remover.calls[0][1] == "admin-private-key"
    assert "admin-private-key" not in (run.reason or "")


@pytest.mark.asyncio
async def test_account_remove_fails_closed_and_records_risk(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_account(session_factory)
    handler = AccountRemoveWorkerHandler(
        session_factory=session_factory,
        secrets=FakeSecrets("admin-private-key"),
        host_keys=FakeHostKeys(),
        remover=RecordingRemover(fail=True),
    )

    with pytest.raises(ValueError, match="ACCOUNT_REMOVE_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="remove-fail",
        )

    async with session_factory() as session:
        account = await session.get(Account, 1)
        run = await session.get(AutomationJobRun, "remove-fail")
        risk = (await session.execute(select(AccountRisk))).scalar_one()
    assert account is not None and account.status == "active"
    assert run is not None and run.status == "failed" and run.reason == REMOVE_FAILED_COPY
    assert risk.risk_type == "remove_failed"


@pytest.mark.asyncio
async def test_account_remove_rejects_non_ssh_without_unwrapping(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_account(session_factory, protocol="mysql")
    secrets = FakeSecrets("must-not-be-read")
    handler = AccountRemoveWorkerHandler(
        session_factory=session_factory,
        secrets=secrets,
        host_keys=FakeHostKeys(),
        remover=RecordingRemover(),
    )

    with pytest.raises(ValueError, match="ACCOUNT_REMOVE_SSH_ONLY"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="remove-denied",
        )

    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "remove-denied")
        risk = (await session.execute(select(AccountRisk))).scalar_one()
    assert secrets.calls == []
    assert run is not None and run.reason == REMOVE_DENIED_COPY
    assert risk.risk_type == "remove_failed"
