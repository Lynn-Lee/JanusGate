"""Login request / asset login review TicketFlow + 8h allow grants."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.workflows.service import (
    InMemoryWorkflowStore,
    JitGrantStatus,
    WorkflowRequestStatus,
    WorkflowService,
)
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.acl import LoginAclModel, OverlayAclAction
from app.policy.decision import PolicyDecisionService
from app.policy.schemas import PolicyDecision
from app.workflows.login_review import (
    ASSET_LOGIN_ALLOW_ACTION,
    ASSET_LOGIN_REVIEW_ACTION,
    LOGIN_ALLOW_ACTION,
    LOGIN_REQUEST_ACTION,
    LOGIN_REVIEW_TTL_SECONDS,
    USER_MSG_LOGIN_PENDING,
)
from app.workflows.ticket_flows import ApprovalLevelSnapshot, TicketFlowSnapshot


class FakeAuditSink:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def publish(self, event: dict) -> None:
        self.events.append(event)


def _service(**kwargs) -> WorkflowService:
    return WorkflowService(
        store=InMemoryWorkflowStore(),
        audit_sink=FakeAuditSink(),
        now=lambda: datetime(2026, 10, 7, 12, 0, tzinfo=UTC),
        request_id_factory=lambda: "wr-login-1",
        grant_id_factory=lambda: "grant-login-1",
        **kwargs,
    )


def _flow(flow_type: str, levels: list[list[str]]) -> TicketFlowSnapshot:
    return TicketFlowSnapshot(
        id=f"tf-{flow_type}",
        tenant_id="tenant-1",
        name=flow_type,
        flow_type=flow_type,
        enabled=True,
        levels=[
            ApprovalLevelSnapshot(level=index, approver_user_ids=users)
            for index, users in enumerate(levels, start=1)
        ],
    )


@pytest.mark.asyncio
async def test_login_review_pending_deny_and_reuse_key() -> None:
    service = _service()
    actor = {"id": "user-1", "username": "alice", "tenant_id": "tenant-1", "permissions": []}
    first = await service.ensure_login_request_ticket(
        actor=actor, reviewer_subject_ids=["rev-1"]
    )
    service.request_id_factory = lambda: "wr-login-2"
    second = await service.ensure_login_request_ticket(
        actor=actor, reviewer_subject_ids=["rev-1"]
    )
    assert first.id == second.id == "wr-login-1"
    assert first.action == LOGIN_REQUEST_ACTION
    assert first.status is WorkflowRequestStatus.PENDING
    assert first.total_levels == 0


@pytest.mark.asyncio
async def test_login_approve_8h_multi_login_not_consumed() -> None:
    service = _service()
    actor = {"id": "user-1", "username": "alice", "tenant_id": "tenant-1", "permissions": []}
    ticket = await service.ensure_login_request_ticket(
        actor=actor, reviewer_subject_ids=["rev-1"]
    )
    approved = await service.approve_request(
        ticket.id,
        actor={"id": "rev-1", "username": "r", "tenant_id": "tenant-1", "permissions": []},
        decision_reason="ok",
        grant_ttl_seconds=600,
    )
    assert approved.status is WorkflowRequestStatus.APPROVED
    grant = await service.get_grant(approved.grant_id, tenant_id="tenant-1")
    assert grant is not None
    assert grant.action == LOGIN_ALLOW_ACTION
    assert grant.max_session_ttl_seconds == LOGIN_REVIEW_TTL_SECONDS
    assert grant.constraints["usage"] == "time-window"
    assert grant.constraints["max_uses"] == 0

    first = await service.has_login_allow_grant(tenant_id="tenant-1", subject_id="user-1")
    second = await service.has_login_allow_grant(tenant_id="tenant-1", subject_id="user-1")
    assert first is not None and second is not None
    assert first.id == second.id
    refreshed = await service.get_grant(grant.id, tenant_id="tenant-1")
    assert refreshed is not None
    assert refreshed.status is JitGrantStatus.ACTIVE
    assert int(refreshed.constraints.get("used_count", 0)) == 0


@pytest.mark.asyncio
async def test_login_reject_stays_blocked_and_expiry_reopens() -> None:
    now = datetime(2026, 10, 7, 12, 0, tzinfo=UTC)
    clock = {"t": now}

    def _now() -> datetime:
        return clock["t"]

    ids = iter(["wr-a", "wr-b"])
    service = WorkflowService(
        store=InMemoryWorkflowStore(),
        audit_sink=FakeAuditSink(),
        now=_now,
        request_id_factory=lambda: next(ids),
        grant_id_factory=lambda: "g-a",
    )
    actor = {"id": "user-1", "username": "alice", "tenant_id": "tenant-1", "permissions": []}
    ticket = await service.ensure_login_request_ticket(
        actor=actor, reviewer_subject_ids=["rev-1"]
    )
    await service.reject_request(
        ticket.id,
        actor={"id": "rev-1", "username": "r", "tenant_id": "tenant-1", "permissions": []},
        decision_reason="no",
    )
    assert await service.has_login_allow_grant(tenant_id="tenant-1", subject_id="user-1") is None

    # After reject, a new apply opens a new ticket (same key only reuses PENDING).
    fresh = await service.ensure_login_request_ticket(
        actor=actor, reviewer_subject_ids=["rev-1"]
    )
    assert fresh.id == "wr-b"
    approved = await service.approve_request(
        fresh.id,
        actor={"id": "rev-1", "username": "r", "tenant_id": "tenant-1", "permissions": []},
        decision_reason="ok",
        grant_ttl_seconds=28800,
    )
    clock["t"] = now + timedelta(seconds=LOGIN_REVIEW_TTL_SECONDS + 1)
    assert await service.has_login_allow_grant(tenant_id="tenant-1", subject_id="user-1") is None
    assert approved.grant_id


@pytest.mark.asyncio
async def test_asset_login_one_shot_consume_or_expiry() -> None:
    service = _service()
    service.request_id_factory = lambda: "wr-asset-1"
    service.grant_id_factory = lambda: "grant-asset-1"
    actor = {"id": "user-1", "username": "alice", "tenant_id": "tenant-1", "permissions": []}
    ticket = await service.ensure_asset_login_review_ticket(
        actor=actor,
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        reviewer_subject_ids=["rev-1"],
    )
    assert ticket.action == ASSET_LOGIN_REVIEW_ACTION
    service.request_id_factory = lambda: "wr-asset-2"
    reused = await service.ensure_asset_login_review_ticket(
        actor=actor,
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        reviewer_subject_ids=["rev-1"],
    )
    assert reused.id == ticket.id

    approved = await service.approve_request(
        ticket.id,
        actor={"id": "rev-1", "username": "r", "tenant_id": "tenant-1", "permissions": []},
        decision_reason="ok",
        grant_ttl_seconds=100,
    )
    grant = await service.get_grant(approved.grant_id, tenant_id="tenant-1")
    assert grant is not None
    assert grant.action == ASSET_LOGIN_ALLOW_ACTION
    assert grant.max_session_ttl_seconds == LOGIN_REVIEW_TTL_SECONDS

    peeked = await service.peek_asset_login_allow_grant(
        tenant_id="tenant-1", subject_id="user-1", asset_id="asset-1"
    )
    assert peeked is not None
    consumed = await service.consume_asset_login_allow_grant(
        tenant_id="tenant-1", subject_id="user-1", asset_id="asset-1"
    )
    assert consumed is not None
    assert consumed.status is JitGrantStatus.USED
    assert (
        await service.peek_asset_login_allow_grant(
            tenant_id="tenant-1", subject_id="user-1", asset_id="asset-1"
        )
        is None
    )


@pytest.mark.asyncio
async def test_no_flow_empty_reviewers_admin_only() -> None:
    service = _service()
    actor = {"id": "user-1", "username": "alice", "tenant_id": "tenant-1", "permissions": []}
    ticket = await service.ensure_login_request_ticket(actor=actor, reviewer_subject_ids=[])
    with pytest.raises(PermissionError, match="LOGIN_REVIEW_ADMIN_REQUIRED"):
        await service.approve_request(
            ticket.id,
            actor={
                "id": "rev-1",
                "username": "r",
                "tenant_id": "tenant-1",
                "permissions": ["workflow:approve"],
            },
            decision_reason="no",
            grant_ttl_seconds=28800,
        )
    approved = await service.approve_request(
        ticket.id,
        actor={"id": "admin-1", "username": "admin", "tenant_id": "tenant-1", "permissions": ["workflow:approve", "workflow:admin"]},
        decision_reason="ok",
        grant_ttl_seconds=28800,
    )
    assert approved.status is WorkflowRequestStatus.APPROVED


@pytest.mark.asyncio
async def test_multi_level_login_request_flow() -> None:
    service = _service()
    service.set_enabled_ticket_flow(
        "tenant-1", _flow("login_request", [["a1"], ["a2"]]), flow_type="login_request"
    )
    actor = {"id": "user-1", "username": "alice", "tenant_id": "tenant-1", "permissions": []}
    ticket = await service.ensure_login_request_ticket(
        actor=actor, reviewer_subject_ids=["ignored"]
    )
    assert ticket.total_levels == 2
    mid = await service.approve_request(
        ticket.id,
        actor={"id": "a1", "username": "l1", "tenant_id": "tenant-1", "permissions": []},
        decision_reason="L1",
        grant_ttl_seconds=28800,
    )
    assert mid.status is WorkflowRequestStatus.PENDING
    final = await service.approve_request(
        ticket.id,
        actor={"id": "a2", "username": "l2", "tenant_id": "tenant-1", "permissions": []},
        decision_reason="L2",
        grant_ttl_seconds=28800,
    )
    assert final.status is WorkflowRequestStatus.APPROVED
    grant = await service.get_grant(final.grant_id, tenant_id="tenant-1")
    assert grant is not None
    assert grant.action == LOGIN_ALLOW_ACTION


@pytest.mark.asyncio
async def test_anti_self_approval() -> None:
    service = _service()
    actor = {"id": "user-1", "username": "alice", "tenant_id": "tenant-1", "permissions": ["workflow:approve", "workflow:admin"]}
    ticket = await service.ensure_login_request_ticket(actor=actor, reviewer_subject_ids=["user-1"])
    with pytest.raises(PermissionError, match="SELF_APPROVAL_NOT_ALLOWED"):
        await service.approve_request(
            ticket.id,
            actor=actor,
            decision_reason="self",
            grant_ttl_seconds=28800,
        )


def test_policy_login_review_returns_obligations() -> None:
    acl = LoginAclModel(
        id="la-1",
        tenant_id="tenant-a",
        name="review-me",
        priority=10,
        action=OverlayAclAction.REVIEW,
        reviewer_subject_ids_json='["rev-1"]',
        subject_id="1",
    )
    service = PolicyDecisionService(login_acls=[acl])
    result = service.evaluate_login("1", "tenant-a")
    assert result.decision is PolicyDecision.DENY
    assert result.reason_code == "LOGIN_ACL_REVIEW_REQUIRED"
    assert result.obligations["reviewer_subject_ids"] == ["rev-1"]
    assert USER_MSG_LOGIN_PENDING


@pytest.mark.asyncio
async def test_ticket_flow_crud_new_types_and_cross_tenant_404() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db

    def admin_user():
        return {
            "id": "admin-1",
            "username": "admin",
            "tenant_id": "tenant-a",
            "permissions": ["workflow:approve", "workflow:admin"],
        }

    app.dependency_overrides[current_user] = admin_user
    try:
        with TestClient(app, headers={"reason": "approved maintenance"}) as client:
            created = client.post(
                "/api/v1/workflows/ticket-flows",
                json={
                    "name": "登录申请流",
                    "flow_type": "login_request",
                    "enabled": True,
                    "levels": [{"approver_user_ids": ["u1"]}],
                },
            )
            assert created.status_code == 201, created.text
            body = created.json()
            assert body["flow_type"] == "login_request"
            assert body["enabled"] is True

            asset = client.post(
                "/api/v1/workflows/ticket-flows",
                json={
                    "name": "资产登录复核流",
                    "flow_type": "asset_login_review",
                    "enabled": True,
                    "levels": [{"approver_user_ids": ["u2", "u3"]}],
                },
            )
            assert asset.status_code == 201, asset.text

            # cross-tenant: switch actor tenant, expect 404 on patch/delete
            def other_tenant():
                return {
                    "id": "admin-2",
                    "username": "admin2",
                    "tenant_id": "tenant-b",
                    "permissions": ["workflow:approve", "workflow:admin"],
                }

            app.dependency_overrides[current_user] = other_tenant
            missing = client.patch(
                f"/api/v1/workflows/ticket-flows/{body['id']}",
                json={
                    "name": "x",
                    "enabled": False,
                    "levels": [{"approver_user_ids": ["u9"]}],
                },
            )
            assert missing.status_code == 404
            deleted = client.delete(f"/api/v1/workflows/ticket-flows/{body['id']}")
            assert deleted.status_code == 404
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()
