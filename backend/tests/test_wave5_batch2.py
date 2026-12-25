from datetime import datetime

import pytest

from app.api.sessions.routes import _tenant_policy_client
from app.models.asset import Asset
from app.models.user import User
from tests.w4_grant_support import flow as flow


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_ticket_inbox_and_names(flow, decision):
    async with flow.factory.begin() as db:
        db.add(
            User(
                id=2,
                username="reviewer",
                display_name="Lee",
                is_superuser=True,
                tenant_id="t",
                password_hash="",
            )
        )
        db.add(Asset(id=7, name="prod-db-01", address="db.test", platform_id=1, tenant_id="t"))
    flow.as_user("1")
    client = flow.client
    created = await client.post(
        "workflows/requests",
        json={
            "asset_id": "7",
            "account_id": "ops",
            "protocol": "ssh",
            "reason": "Maintenance",
            "requested_ttl_seconds": 600,
        },
    )
    path = "workflows/requests/" + created.json()["id"]
    assert (await client.post(path + "/submit")).status_code == 200
    inbox = "in-app-messages/"
    assert (await client.get(inbox)).json()["unread_count"] == 0
    flow.as_user("2", "workflow:admin")
    tickets = (await client.get("workflows/requests")).json()
    assert tickets["pending_mine_count"] == 1
    ticket = tickets["items"][0]
    assert (
        ticket["asset_name"],
        ticket["asset_address"],
        ticket["requester_name"],
        ticket["target_account_name"],
    ) == ("prod-db-01", "db.test", "1", "ops")
    msg = (await client.get(inbox + "?unread_only=true&limit=1")).json()["items"][0]
    assert msg["deep_link"] == "/console/approvals?requestId=" + ticket["id"]
    mark = f"{inbox}{msg['id']}/read"
    assert (
        await client.post(path + "/" + decision, json={"decision_reason": "Checked"})
    ).status_code == 200
    assert (await client.get(path)).json()["approver_name"] == "Lee"
    flow.as_user("1")
    assert (await client.post(mark)).status_code == 404
    assert (await client.get(inbox)).json()["items"][0][
        "deep_link"
    ] == "/workspace/requests?requestId=" + ticket["id"]
    assert (await client.post(inbox + "read-all")).json()["unread_count"] == 0
    flow.as_user("2")
    flow.actor["tenant_id"] = "other"
    assert (await client.post(mark)).status_code == 404
    assert (await client.get(inbox)).json()["items"] == []
    flow.as_user("2")
    for _ in range(2):
        assert (await client.post(mark)).json()["unread_count"] == 0
    assert (await client.get(inbox + "?unread_only=true")).json()["items"] == []
    assert (await client.get(inbox)).json()["items"][0]["is_read"]


async def test_grant_expiry_is_not_ticket_ttl(flow):
    await flow.approve(limit=1)
    created = (await flow.connect()).json()
    detail = (await flow.client.get("sessions/" + created["id"])).json()
    grant = await flow.grant()
    for item in [created, detail, (await flow.client.get("sessions/")).json()["items"][0]]:
        assert item["idle_timeout_seconds"] == 1800
        assert datetime.fromisoformat(item["grant_expires_at"]).replace(
            tzinfo=None
        ) == grant.expires_at.replace(tzinfo=None)


async def test_permanent_requires_policy(flow, monkeypatch):
    from app.api.sessions import routes

    monkeypatch.setattr(routes, "_tenant_policy_client", _tenant_policy_client)
    from app.models.account import Account
    from app.models.asset import Platform
    from app.models.asset_tree import AssetPermissionModel

    async with flow.factory.begin() as db:
        db.add(Platform(id=1, name="Linux", protocols='["ssh"]'))
        db.add(Asset(id=7, name="web", address="web.test", platform_id=1, tenant_id="t"))
        db.add(
            Account(
                id=9,
                asset_id=7,
                username="ops",
                protocol="ssh",
                tenant_id="t",
                secret_id="ref",
                status="active",
            )
        )
        db.add(
            AssetPermissionModel(
                id="p",
                tenant_id="t",
                subject_type="user",
                subject_id="1",
                resource_type="asset",
                resource_id="7",
                account_id="9",
                protocol="ssh",
                action="connect",
            )
        )
    flow.as_user("1", "assets:read", "sessions:connect")
    flow.scope = {"asset_id": "7", "account_id": "9", "protocol": "ssh"}
    asset = (await flow.client.get("assets/?offset=0")).json()["items"][0]
    assert (asset["access_mode"], asset["default_account_id"]) == ("permanent", "9")
    assert (await flow.client.get("assets/7/connectable-accounts")).json()[
        "access_mode"
    ] == "permanent"
    result = await flow.connect()
    assert result.status_code == 201 and result.json()["grant_expires_at"] is None
    assert (await flow.client.get("workflows/requests")).json()["items"] == []
    direct_detail = (await flow.client.get("sessions/" + result.json()["id"])).json()
    assert direct_detail["grant_expires_at"] is None
    old_token = await flow.token()
    flow.as_user("admin", "workflow:admin")
    response = await flow.client.post(
        "workflows/approval-policies",
        headers={"reason": "Require approval"},
        json={
            "resource_selector": {"asset_id": "7"},
            "action_selector": "session.connect",
            "approver_subject_ids": ["2"],
            "max_grant_ttl_seconds": 1800,
        },
    )
    assert response.status_code == 201
    flow.as_user("1", "assets:read", "sessions:connect")
    denied = await flow.client.post("sessions/connection-token", json=flow.scope)
    assert denied.status_code == 403 and "APPROVAL_REQUIRED" in denied.text
    assert (await flow.connect(old_token)).status_code == 403
    flow.as_user("other", "sessions:connect")
    assert (
        await flow.client.post("sessions/connection-tokens", json=flow.scope)
    ).status_code == 404
    flow.as_user("1", "assets:read", "sessions:connect")
    assert (await flow.client.get("assets/7/connectable-accounts")).json()[
        "access_mode"
    ] == "jit_required"


async def test_expiring_notification_once(flow):
    from datetime import UTC, timedelta

    from app.api.workflows.notifications import notify_expiring
    from app.models.workflow import JitGrantModel

    await flow.approve()
    async with flow.factory.begin() as db:
        grant = await db.get(JitGrantModel, flow.scope["jit_grant_id"])
        grant.expires_at = datetime.now(UTC) + timedelta(minutes=4)
    for _ in range(2):
        async with flow.factory.begin() as db:
            await notify_expiring(db)
    response = (await flow.client.get("in-app-messages/")).json()
    assert [m["event_type"] for m in response["items"]].count("workflow.grant.expiring") == 1


async def test_multilevel_batch_labels_and_assigned_visibility(flow):
    from sqlalchemy import event

    from app.models.account import Account
    from app.models.workflow import TicketStepModel, WorkflowRequestModel

    async with flow.factory.begin() as db:
        db.add(User(id=2, username="reviewer", display_name="Lee", tenant_id="t", password_hash=""))
        db.add(Asset(id=7, name="node", address="db.test", platform_id=1, tenant_id="t"))
        await db.flush()
        db.add(
            Account(
                id=8, asset_id=7, username="ops", protocol="ssh", tenant_id="t", secret_id="ref"
            )
        )
        for i in range(12):
            db.add(
                WorkflowRequestModel(
                    id=f"r{i}",
                    tenant_id="t",
                    requester_id="1",
                    resource_type="asset",
                    asset_id="7",
                    account_id="8",
                    protocol="ssh",
                    action="session.connect",
                    reason="Maintenance",
                    requested_ttl_seconds=600,
                    status="pending",
                    ticket_flow_id="flow",
                    current_level=1,
                    total_levels=1,
                )
            )
            db.add(
                TicketStepModel(
                    id=f"step{i}",
                    tenant_id="t",
                    workflow_request_id=f"r{i}",
                    ticket_flow_id="flow",
                    level=1,
                    status="pending",
                    approver_user_ids_json='["2"]',
                )
            )
    flow.as_user("2")
    queries = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    engine = flow.factory.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        response = (await flow.client.get("workflows/requests")).json()
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(queries) <= 8
    assert response["pending_mine_count"] == 12
    assert all(
        r["steps"][0]["approver_usernames"] == ["Lee"] and r["target_account_name"] == "ops"
        for r in response["items"]
    )
    assert (await flow.client.get("workflows/requests/r1")).json()["can_decide"]
    flow.as_user("3")
    assert (await flow.client.get("workflows/requests")).json()["items"] == []
    assert (await flow.client.get("workflows/requests/r1")).status_code == 404


async def test_standing_graphical_session_does_not_charge_jit(flow):
    flow.as_user("user", "sessions:connect")
    result = await flow.client.post(
        "sessions/graphical-token",
        json={
            "asset_id": "1",
            "account_id": "11",
            "protocol": "rdp",
            "jit_grant_id": None,
        },
    )
    assert result.status_code == 201
    data = result.json()
    await flow.leases.claim_gateway_ticket(data["lease_id"], data["ws_ticket"])
    lease = await flow.leases.activate(
        data["lease_id"], tenant_id="t", gateway_session_id="gateway-1"
    )
    assert lease.status == "active"
    assert (await flow.client.get("workflows/requests")).json()["items"] == []
