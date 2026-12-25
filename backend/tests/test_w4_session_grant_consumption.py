"""F1 dispatch timing and CONC limits on the HTTP session creation path."""

import asyncio

import pytest
from sqlalchemy import event, select

from app.connectors.ssh_channel import SshChannelError
from app.models.session import SessionModel
from tests.w4_grant_support import flow as flow


@pytest.mark.parametrize("code", ["SSH_CONNECT_TIMEOUT", "SSH_CONNECT_FAILED"])
async def test_failed_dispatch_does_not_consume_grant(flow, monkeypatch, code):
    """F1-03"""
    await flow.approve(1)

    async def unavailable(request):
        raise SshChannelError(code, "test-channel-detail")

    with monkeypatch.context() as patch:
        patch.setattr(flow.scheduler, "dispatch", unavailable)
        failed = await flow.connect()
    assert failed.status_code == 502 and failed.json()["detail"] == code
    assert "test-channel-detail" not in failed.text
    grant = await flow.grant()
    assert (grant.status, grant.used_count) == ("active", 0)
    event, = await flow.events("session.failed")
    assert event.event_metadata["reason_code"] == code
    assert not await flow.events("jit.grant.used")
    assert (await flow.connect()).status_code == 201
    assert (await flow.grant()).used_count == 1
    assert len(await flow.events("jit.grant.used")) == 1


async def test_consumption_happens_after_channel_active(flow, monkeypatch):
    """F1-04"""
    await flow.approve(1)
    dispatch = flow.scheduler.dispatch

    async def open_channel(request):
        assert (await flow.grant()).used_count == 0
        assert not await flow.events("jit.grant.used")
        return await dispatch(request)

    monkeypatch.setattr(flow.scheduler, "dispatch", open_channel)
    result = await flow.connect()
    assert result.status_code == 201
    sid = result.json()["id"]
    async with flow.factory() as db:
        assert (await db.get(SessionModel, sid)).status == "active"
    assert (await flow.grant()).used_count == 1
    active, = await flow.events("session.active")
    used, = await flow.events("jit.grant.used")
    assert active.session_id == used.session_id == sid
    assert active.sequence_number < used.sequence_number


async def test_failed_active_session_insert_preserves_grant(flow):
    await flow.approve(1)

    def reject_active(mapper, connection, session):
        if session.status == "active":
            raise ValueError("test insert failure")

    event.listen(SessionModel, "before_insert", reject_active)
    try:
        failed = await flow.connect()
    finally:
        event.remove(SessionModel, "before_insert", reject_active)
    assert failed.status_code == 400
    grant = await flow.grant()
    assert (grant.status, grant.used_count) == ("active", 0)
    assert not await flow.events("session.active")
    assert not await flow.events("jit.grant.used")
    failure, = await flow.events("session.failed")
    assert flow.scheduler.released == [f"connector-{failure.session_id}"]
    assert (await flow.connect()).status_code == 201


@pytest.mark.parametrize(("limit", "n"), [(1, 8), (3, 10)], ids=["CONC-01", "CONC-02"])
async def test_concurrent_grant_no_overuse(flow, monkeypatch, limit, n):
    await flow.approve(limit)
    tokens = [await flow.token() for _ in range(n)]
    assert len(set(tokens)) == n
    barrier = asyncio.Barrier(n)
    dispatch = flow.scheduler.dispatch

    async def dispatch_together(request):
        await asyncio.wait_for(barrier.wait(), timeout=15)
        return await dispatch(request)

    monkeypatch.setattr(flow.scheduler, "dispatch", dispatch_together)
    results = await asyncio.gather(*(flow.connect(token) for token in tokens))
    winners = {r.json()["id"] for r in results if r.status_code == 201}
    denied = [r for r in results if r.status_code == 403]
    assert len(winners) == limit and len(denied) == n - limit
    assert all(r.json()["detail"] in {
        "JIT_GRANT_NOT_ACTIVE:used", "JIT_GRANT_RESERVATION_CONFLICT", "JIT_GRANT_USAGE_EXHAUSTED",
    } for r in denied)
    grant = await flow.grant()
    assert (grant.used_count, grant.status) == (limit, "used")
    async with flow.factory() as db:
        rows = (await db.scalars(select(SessionModel).where(SessionModel.jit_grant_id == grant.id))).all()
    losers = {row.id for row in rows if row.status == "failed"}
    assert {row.id for row in rows if row.status == "active"} == winners
    assert len(losers) == n - limit
    assert set(flow.scheduler.released) == {f"connector-{sid}" for sid in losers}
    for kind, expected in (("jit.grant.used", winners), ("session.active", winners), ("session.failed", losers)):
        events = await flow.events(kind)
        assert len(events) == len(expected) and {e.session_id for e in events} == expected


async def test_line_mode_is_bound_by_policy_and_visible_on_ticket(flow):
    await flow.approve(terminal_mode="line_buffered")
    result = await flow.connect()
    assert result.status_code == 201
    assert result.json()["terminal_mode"] == "line_buffered"
    path = f"sessions/{result.json()['id']}"
    assert (await flow.client.get(path)).json()["terminal_mode"] == "line_buffered"
    assert (await flow.client.post(path + "/ws-ticket")).json()["terminal_mode"] == "line_buffered"


async def test_grant_and_policy_reasons_are_signed(flow):
    from app.api.audits.chain_verification import verify_tenant_chain
    from app.models.audit import AuditEventModel

    await flow.approve(1)
    async with flow.ledger() as db:
        rows = await db.scalars(select(AuditEventModel).filter_by(tenant_id="t"))
        reasons = {e.event_type: e.event_metadata.get("reason") for e in rows}
        assert "set grant limits" in reasons.values()
        assert reasons["workflow.request.created"] == "Maintenance"
        assert reasons["workflow.request.approved"] == "Approved"
        assert reasons["jit.grant.issued"] == "Approved"
        assert (await verify_tenant_chain(db, tenant_id="t")).ok
