"""#t70 图形会话租约控制面测试。"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base
from app.graphical.lease import (
    GraphicalLeaseError,
    GraphicalSessionLeaseService,
)


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def _clock(value: datetime):
    return lambda: value


@pytest.mark.asyncio
async def test_issue_stores_only_ticket_digest_and_claims_once(session_factory) -> None:
    now = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
    service = GraphicalSessionLeaseService(session_factory, clock=_clock(now))

    issued = await service.issue(
        tenant_id="tenant-a",
        subject_id="user-a",
        session_id="session-a",
        asset_id="asset-a",
        account_id="account-a",
        protocol="rdp",
        ttl_seconds=60,
    )

    assert issued.ticket
    assert issued.lease_id.startswith("glease_")
    assert issued.expires_at == now + timedelta(seconds=60)
    stored = await service.get(issued.lease_id, tenant_id="tenant-a")
    assert stored.ticket_digest != issued.ticket
    assert issued.ticket not in stored.ticket_digest

    claimed = await service.claim(
        issued.ticket,
        tenant_id="tenant-a",
        subject_id="user-a",
        asset_id="asset-a",
        account_id="account-a",
        protocol="rdp",
    )
    assert claimed.status == "connecting"

    with pytest.raises(GraphicalLeaseError, match="GRAPHICAL_TICKET_ALREADY_CONSUMED"):
        await service.claim(
            issued.ticket,
            tenant_id="tenant-a",
            subject_id="user-a",
            asset_id="asset-a",
            account_id="account-a",
            protocol="rdp",
        )


@pytest.mark.asyncio
async def test_claim_rejects_cross_scope_without_consuming_ticket(session_factory) -> None:
    now = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
    service = GraphicalSessionLeaseService(session_factory, clock=_clock(now))
    issued = await service.issue(
        tenant_id="tenant-a",
        subject_id="user-a",
        session_id="session-a",
        asset_id="asset-a",
        account_id="account-a",
        protocol="vnc",
    )

    with pytest.raises(GraphicalLeaseError, match="GRAPHICAL_TICKET_SCOPE_MISMATCH"):
        await service.claim(
            issued.ticket,
            tenant_id="tenant-b",
            subject_id="user-a",
            asset_id="asset-a",
            account_id="account-a",
            protocol="vnc",
        )

    claimed = await service.claim(
        issued.ticket,
        tenant_id="tenant-a",
        subject_id="user-a",
        asset_id="asset-a",
        account_id="account-a",
        protocol="vnc",
    )
    assert claimed.status == "connecting"


@pytest.mark.asyncio
async def test_gateway_claim_binds_lease_id_to_ticket(session_factory) -> None:
    now = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
    service = GraphicalSessionLeaseService(session_factory, clock=_clock(now))
    issued = await service.issue(
        tenant_id="tenant-a",
        subject_id="user-a",
        asset_id="asset-a",
        account_id="account-a",
        protocol="rdp",
    )

    claimed = await service.claim_gateway_ticket(issued.lease_id, issued.ticket)

    assert claimed.id == issued.lease_id
    assert claimed.tenant_id == "tenant-a"
    assert claimed.status == "connecting"

    with pytest.raises(GraphicalLeaseError, match="GRAPHICAL_TICKET_ALREADY_CONSUMED"):
        await service.claim_gateway_ticket(issued.lease_id, issued.ticket)


@pytest.mark.asyncio
async def test_expired_ticket_is_marked_expired_and_cannot_claim(session_factory) -> None:
    issued_at = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
    current = [issued_at]
    service = GraphicalSessionLeaseService(session_factory, clock=lambda: current[0])
    issued = await service.issue(
        tenant_id="tenant-a",
        subject_id="user-a",
        session_id="session-a",
        asset_id="asset-a",
        account_id="account-a",
        protocol="rdp",
        ttl_seconds=30,
    )
    current[0] = issued_at + timedelta(seconds=31)

    with pytest.raises(GraphicalLeaseError, match="GRAPHICAL_TICKET_EXPIRED"):
        await service.claim(
            issued.ticket,
            tenant_id="tenant-a",
            subject_id="user-a",
            asset_id="asset-a",
            account_id="account-a",
            protocol="rdp",
        )

    stored = await service.get(issued.lease_id, tenant_id="tenant-a")
    assert stored.status == "expired"


@pytest.mark.asyncio
async def test_activate_and_close_are_scoped_and_idempotent(session_factory) -> None:
    service = GraphicalSessionLeaseService(
        session_factory,
        clock=_clock(datetime(2026, 9, 28, 12, 0, tzinfo=UTC)),
    )
    issued = await service.issue(
        tenant_id="tenant-a",
        subject_id="user-a",
        session_id="session-a",
        asset_id="asset-a",
        account_id="account-a",
        protocol="rdp",
    )
    await service.claim(
        issued.ticket,
        tenant_id="tenant-a",
        subject_id="user-a",
        asset_id="asset-a",
        account_id="account-a",
        protocol="rdp",
    )

    active = await service.activate(
        issued.lease_id,
        tenant_id="tenant-a",
        gateway_session_id="gateway-a",
    )
    assert active.status == "active"
    assert active.gateway_session_id == "gateway-a"

    closed = await service.close(issued.lease_id, tenant_id="tenant-a")
    assert closed.status == "closed"
    assert (await service.close(issued.lease_id, tenant_id="tenant-a")).status == "closed"

    with pytest.raises(GraphicalLeaseError, match="GRAPHICAL_LEASE_SCOPE_MISMATCH"):
        await service.close(issued.lease_id, tenant_id="tenant-b")


@pytest.mark.asyncio
async def test_issue_rejects_non_graphical_protocol(session_factory) -> None:
    service = GraphicalSessionLeaseService(session_factory)

    with pytest.raises(GraphicalLeaseError, match="GRAPHICAL_PROTOCOL_UNSUPPORTED"):
        await service.issue(
            tenant_id="tenant-a",
            subject_id="user-a",
            session_id="session-a",
            asset_id="asset-a",
            account_id="account-a",
            protocol="ssh",
        )
