"""F1 approval policy, expiry and reconnect acceptance."""

from datetime import UTC, datetime, timedelta

from app.api.sessions import routes
from tests.w4_grant_support import flow as flow


async def test_default_policy_grant_allows_reconnect_within_ttl(flow):
    """F1-01"""
    await flow.approve()
    for count in range(1, 4):
        result = await flow.connect()
        assert result.status_code == 201
        sid = result.json()["id"]
        await flow.close(sid)
        grant = await flow.grant()
        assert (grant.status, grant.used_count) == ("active", count)
        item, = await flow.active()
        assert item["id"] == grant.id and item["max_uses"] is item["remaining_uses"] is None
        assert item["used_count"] == item["constraints"]["used_count"] == count
        for kind in ("session.active", "jit.grant.used"):
            events = await flow.events(kind)
            assert len(events) == count and events[-1].session_id == sid


async def test_high_risk_policy_grant_single_use(flow, caplog):
    """F1-02"""
    await flow.approve(1)
    first = await flow.connect()
    assert first.status_code == 201
    await flow.close(first.json()["id"])
    denied = await flow.client.post("sessions/connection-token", json=flow.scope)
    assert denied.status_code == 403 and denied.json()["detail"] == "JIT_GRANT_NOT_ACTIVE:used"
    assert "session connect denied" in caplog.text
    grant = await flow.grant()
    assert (grant.status, grant.used_count) == ("used", 1)
    assert await flow.active() == []
    recent, = await flow.active(recent=True)
    assert recent["status"] == "used" and recent["remaining_uses"] == 0
    assert len(await flow.events("jit.grant.used")) == 1


async def test_closing_session_does_not_revoke_grant(flow):
    """F1-05"""
    await flow.approve()
    sid = (await flow.connect()).json()["id"]
    await flow.close(sid)
    assert (await flow.grant()).status == "active"
    closed, = await flow.events("session.closed")
    assert closed.session_id == sid and not await flow.events("jit.grant.revoked")
    assert (await flow.connect()).status_code == 201
    assert (await flow.grant()).used_count == 2


async def test_grant_expiry_blocks_token_issue(flow, monkeypatch, caplog):
    """F1-06"""
    await flow.approve()
    later = datetime.now(UTC) + timedelta(hours=9)
    monkeypatch.setattr(routes._session_gateway_service, "now", lambda: later)
    denied = await flow.client.post("sessions/connection-token", json=flow.scope)
    assert denied.status_code == 403 and denied.json()["detail"] == "JIT_GRANT_EXPIRED"
    assert "session connect denied" in caplog.text
    grant = await flow.grant()
    assert (grant.status, grant.used_count) == ("expired", 0)
    assert not await flow.events("jit.grant.used")
