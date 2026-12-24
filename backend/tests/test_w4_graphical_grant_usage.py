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


async def test_ready_sync_failure_closes_charged_session(flow, monkeypatch, tmp_path):
    from unittest.mock import AsyncMock

    from app.api.sessions import routes
    from app.graphical.recording import GraphicalRecordingCoordinator, LocalGraphicalRecordingStore
    from app.models.session import SessionModel
    from app.models.session_recording import SessionRecording
    from tests.test_graphical_websocket_api import (
        FakeGraphicalProxy,
        FakeGraphicalResolver,
    )

    await flow.approve(1, "rdp")
    ticket = (await flow.client.post("sessions/graphical-token", json=flow.scope)).json()
    sync = routes.sync_graphical_session

    async def fail_active(factory, **kwargs):
        if kwargs["status"] == "active":
            raise RuntimeError("sync unavailable")
        await sync(factory, **kwargs)

    monkeypatch.setattr(routes, "sync_graphical_session", fail_active)
    recorder = GraphicalRecordingCoordinator(
        session_factory=flow.factory, store=LocalGraphicalRecordingStore(tmp_path)
    )
    await routes.graphical_websocket(
        websocket=AsyncMock(), lease_id=ticket["lease_id"], ticket=ticket["ws_ticket"],
        lease_service=flow.leases, resolver=FakeGraphicalResolver(), proxy=FakeGraphicalProxy(),
        recording=recorder,
    )
    lease = await flow.leases.get(ticket["lease_id"], tenant_id="t")
    assert lease.status == "closed" and lease.closed_at
    async with flow.factory() as db:
        session = await db.get(SessionModel, ticket["session_id"])
        assert session.status == "closed" and session.closed_at
    assert (await flow.grant()).used_count == 1
    async with flow.factory() as db:
        assert (await db.get(SessionRecording, lease.recording_id)).status == "completed"
