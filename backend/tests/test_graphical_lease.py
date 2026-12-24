"""#t70 图形会话租约控制面测试。"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base
from app.graphical.lease import (
    GraphicalLeaseError,
    GraphicalSessionLeaseService,
)
from app.models.session import SessionModel
from app.models.workflow import JitGrantModel


async def seed_graphical_session(factory, session_id, protocol, *, limit=1, existing=False):
    now = datetime(2026, 9, 28, 12, tzinfo=UTC)
    scope = {"tenant_id": "tenant-a", "subject_id": "user-a", "asset_id": "asset-a",
             "account_id": "account-a", "protocol": protocol, "workflow_request_id": "wr"}
    async with factory.begin() as session:
        session.add(SessionModel(id=session_id, **scope, jit_grant_id="grant", status="issued"))
        if not existing:
            session.add(JitGrantModel(
                id="grant", **scope, action="session.connect", max_uses=limit,
                issued_at=now, expires_at=now + timedelta(hours=1), max_session_ttl_seconds=3600,
            ))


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
    await seed_graphical_session(session_factory, "session-a", "rdp")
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
@pytest.mark.parametrize("protocol", ["rdp", "vnc"])
@pytest.mark.parametrize("limit", [1, 2, None])
async def test_graphical_grant_charged_only_at_ready(session_factory, protocol, limit):
    service = GraphicalSessionLeaseService(
        session_factory, clock=_clock(datetime(2026, 9, 28, 12, 0, tzinfo=UTC)),
    )
    for index in range(4):
        session_id = f"session-{index}"
        await seed_graphical_session(session_factory, session_id, protocol, limit=limit, existing=index > 0)
        issue = await service.issue(
            tenant_id="tenant-a", subject_id="user-a", session_id=session_id,
            asset_id="asset-a", account_id="account-a", protocol=protocol,
        )
        lease = await service.claim_gateway_ticket(issue.lease_id, issue.ticket)
        if index == 0:
            await service.fail(lease.id, tenant_id="tenant-a", reason_code="GRAPHICAL_GATEWAY_TIMEOUT")
        elif limit and index > limit:
            with pytest.raises(GraphicalLeaseError):
                await service.activate(lease.id, tenant_id="tenant-a", gateway_session_id="ready")
        else:
            await service.activate(lease.id, tenant_id="tenant-a", gateway_session_id="ready")
            await service.close(lease.id, tenant_id="tenant-a")
        async with session_factory() as db:
            grant = await db.get(JitGrantModel, "grant")
            assert grant.used_count == min(index, limit or index)
            assert grant.status == ("used" if limit and index >= limit else "active")


@pytest.mark.parametrize("protocol", ["rdp", "vnc"])
async def test_only_one_graphical_connection_can_use_last_grant(audit_db, protocol):
    service = GraphicalSessionLeaseService(
        audit_db, clock=_clock(datetime(2026, 9, 28, 12, 0, tzinfo=UTC)),
    )
    leases = []
    for index in range(2):
        sid = f"race-{index}"
        await seed_graphical_session(audit_db, sid, protocol, existing=index > 0)
        issue = await service.issue(
            tenant_id="tenant-a", subject_id="user-a", session_id=sid,
            asset_id="asset-a", account_id="account-a", protocol=protocol,
        )
        leases.append(await service.claim_gateway_ticket(issue.lease_id, issue.ticket))
    results = await asyncio.gather(*(
        service.activate(lease.id, tenant_id="tenant-a", gateway_session_id=lease.id)
        for lease in leases
    ), return_exceptions=True)
    assert sum(isinstance(row, GraphicalLeaseError) for row in results) == 1, results
    assert sum(getattr(row, "status", "") == "active" for row in results) == 1
    async with audit_db() as db:
        assert (await db.get(JitGrantModel, "grant")).used_count == 1


async def test_graphical_revoked_review_rolls_back_jit_use(session_factory):
    service = GraphicalSessionLeaseService(
        session_factory, clock=_clock(datetime(2026, 9, 28, 12, 0, tzinfo=UTC)),
    )
    await seed_graphical_session(session_factory, "session-a", "rdp")
    issue = await service.issue(
        tenant_id="tenant-a", subject_id="user-a", session_id="session-a",
        asset_id="asset-a", account_id="account-a", protocol="rdp", asset_login_grant_id="gone",
    )
    await service.claim_gateway_ticket(issue.lease_id, issue.ticket)
    with pytest.raises(GraphicalLeaseError):
        await service.activate(issue.lease_id, tenant_id="tenant-a", gateway_session_id="ready")
    async with session_factory() as db:
        assert (await db.get(JitGrantModel, "grant")).used_count == 0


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
