"""S6. Sign a ticket, then cross the same ready boundary as the guacd callback."""

import pytest

from tests.w4_grant_support import flow as flow


@pytest.mark.parametrize(("protocol", "limit"), [
    pytest.param("rdp", 1, id="S6-01"), pytest.param("vnc", 1, id="S6-02"),
    pytest.param("rdp", None, id="S6-03-rdp"), pytest.param("vnc", None, id="S6-03-vnc"),
])
async def test_graphical_grant_usage_at_ready(flow, protocol, limit):
    await flow.approve(limit, protocol)
    sessions = []
    for count in range(1, 2 if limit else 4):
        result = await flow.client.post("sessions/graphical-token", json=flow.scope)
        assert result.status_code == 201
        ticket = result.json()
        lease = await flow.leases.claim_gateway_ticket(ticket["lease_id"], ticket["ws_ticket"])
        assert (await flow.grant()).used_count == count - 1
        await flow.leases.activate(lease.id, tenant_id="t", gateway_session_id=f"gateway-{count}")
        sessions.append(ticket["session_id"])
        grant = await flow.grant()
        assert (grant.used_count, grant.status) == (count, "used" if limit else "active")
    if limit:
        denied = await flow.client.post("sessions/graphical-token", json=flow.scope)
        assert denied.status_code == 403 and denied.json()["detail"] == "JIT_GRANT_NOT_ACTIVE:used"
    for kind in ("session.graphical.issued", "jit.grant.used"):
        assert [e.session_id for e in await flow.events(kind)] == sessions
