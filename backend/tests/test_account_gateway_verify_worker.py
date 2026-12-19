"""#t73 account.verify_gateway：网关成员、已批准主机密钥、失败风险、无凭据载荷。"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base
from app.models.account import Account, AccountRisk
from app.models.asset import Asset, Platform
from app.models.automation import AutomationJobRun
from app.models.zone import Zone, ZoneGateway
from app.services.account_gateway_verify import (
    GATEWAY_VERIFY_FAILED_COPY,
    GATEWAY_VERIFY_SUCCESS_COPY,
    AccountGatewayVerifyWorkerHandler,
    GatewayVerifyTarget,
)
from app.services.automation_worker import AutomationJobQueue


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
    def __init__(self, value: str = "gateway-secret") -> None:
        self.value = value
        self.calls: list[str] = []

    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        self.calls.append(secret_id)
        return self.value


class FakeHostKeys:
    def __init__(self, approved: str = "ssh-ed25519 AAAAC3approved") -> None:
        self.approved = approved
        self.calls = 0

    async def approved_public_key(self, *, tenant_id: str, asset_id: str | int) -> str:
        del tenant_id, asset_id
        self.calls += 1
        return self.approved


class RecordingProbe:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, str, str]] = []

    async def probe(
        self,
        *,
        target: GatewayVerifyTarget,
        secret_plaintext: str,
        trusted_host_key: str,
    ) -> None:
        self.calls.append((target.username, secret_plaintext, trusted_host_key))
        if self.fail:
            raise ValueError("GATEWAY_VERIFY_PROBE_FAILED")


async def seed_gateway_account(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Zone(id=1, tenant_id="tenant-a", name="dmz"))
        session.add(Asset(id=1, name="jump", address="203.0.113.10", platform_id=1, tenant_id="tenant-a", port=22))
        session.add(ZoneGateway(id=1, tenant_id="tenant-a", zone_id=1, asset_id=1))
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="jumpuser",
                protocol="ssh",
                secret_id="sec_jump",
                gateway_verify_status="verifying",
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_gateway_verify_success_uses_approved_host_key(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_gateway_account(session_factory)
    secrets = FakeSecrets()
    host_keys = FakeHostKeys()
    probe = RecordingProbe()
    handler = AccountGatewayVerifyWorkerHandler(
        session_factory=session_factory,
        secrets=secrets,
        host_keys=host_keys,
        probe=probe,
    )
    await handler(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={"account_id": 1},
        message_id="gw-ok",
    )
    async with session_factory() as session:
        account = await session.get(Account, 1)
        run = await session.get(AutomationJobRun, "gw-ok")
        risks = list((await session.execute(select(AccountRisk))).scalars().all())
    assert account is not None and account.gateway_verify_status == "success"
    assert run is not None and run.job_type == "account.verify_gateway"
    assert run.status == "completed"
    assert run.reason == GATEWAY_VERIFY_SUCCESS_COPY
    assert risks == []
    assert secrets.calls == ["sec_jump"]
    assert probe.calls == [("jumpuser", "gateway-secret", "ssh-ed25519 AAAAC3approved")]


@pytest.mark.asyncio
async def test_gateway_verify_unapproved_host_key_does_not_probe(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_gateway_account(session_factory)
    secrets = FakeSecrets()
    probe = RecordingProbe()
    handler = AccountGatewayVerifyWorkerHandler(
        session_factory=session_factory,
        secrets=secrets,
        host_keys=FakeHostKeys(approved=""),
        probe=probe,
    )
    with pytest.raises(ValueError, match="ACCOUNT_GATEWAY_VERIFY_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 1},
            message_id="gw-unapproved",
        )
    async with session_factory() as session:
        account = await session.get(Account, 1)
        run = await session.get(AutomationJobRun, "gw-unapproved")
        risk = (await session.execute(select(AccountRisk))).scalar_one()
    assert account is not None and account.gateway_verify_status == "failed"
    assert run is not None and run.error_code == "HOST_KEY_UNAPPROVED"
    assert run.reason == GATEWAY_VERIFY_FAILED_COPY
    assert "gateway-secret" not in (run.reason or "")
    assert risk.risk_type == "gateway_verify_failed"
    assert secrets.calls == []
    assert probe.calls == []


@pytest.mark.asyncio
async def test_gateway_verify_rejects_non_gateway_asset(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=2, name="app", address="203.0.113.20", platform_id=1, tenant_id="tenant-a"))
        session.add(
            Account(
                id=2,
                tenant_id="tenant-a",
                asset_id=2,
                username="app",
                protocol="ssh",
                secret_id="sec_app",
            )
        )
        await session.commit()
    secrets = FakeSecrets()
    handler = AccountGatewayVerifyWorkerHandler(
        session_factory=session_factory,
        secrets=secrets,
        host_keys=FakeHostKeys(),
        probe=RecordingProbe(),
    )
    with pytest.raises(ValueError, match="ACCOUNT_GATEWAY_VERIFY_FAILED"):
        await handler(
            tenant_id="tenant-a",
            requested_by="user-1",
            payload={"account_id": 2},
            message_id="gw-direct",
        )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "gw-direct")
    assert run is not None and run.error_code == "ACCOUNT_NOT_ZONE_GATEWAY"
    assert secrets.calls == []


@pytest.mark.asyncio
async def test_gateway_verify_enqueue_rejects_secret_payload() -> None:
    class RecordingRedis:
        async def xadd(self, name: str, fields: dict[str, str], *, maxlen=None, approximate=True) -> str:
            del name, fields, maxlen, approximate
            return "1-0"

    queue = AutomationJobQueue(redis=RecordingRedis())
    with pytest.raises(ValueError, match="AUTOMATION_JOB_PAYLOAD_CONTAINS_SECRET"):
        await queue.enqueue(
            tenant_id="tenant-a",
            job_type="account.verify_gateway",
            requested_by="user-1",
            payload={"account_id": 1, "password": "nope"},
        )


@pytest.mark.asyncio
async def test_gateway_verify_enqueue_failure_restores_previous_status(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.api.accounts import _commit_status_then_enqueue
    from app.services.automation_worker import AutomationQueueUnavailableError

    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(
            Asset(
                id=1,
                name="gw",
                address="203.0.113.10",
                platform_id=1,
                tenant_id="tenant-a",
                port=22,
            )
        )
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="jump",
                protocol="ssh",
                secret_id="sec",
                gateway_verify_status="failed",
            )
        )
        await session.commit()
        account = await session.get(Account, 1)
        assert account is not None

        async def _down() -> str:
            raise AutomationQueueUnavailableError()

        with pytest.raises(AutomationQueueUnavailableError):
            await _commit_status_then_enqueue(
                session,
                account,
                status_attr="gateway_verify_status",
                verifying_value="verifying",
                enqueue=_down,
            )
    async with session_factory() as session:
        account = await session.get(Account, 1)
    assert account is not None
    assert account.gateway_verify_status == "failed"
