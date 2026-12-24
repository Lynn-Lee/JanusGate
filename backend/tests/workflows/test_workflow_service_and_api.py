"""Workflow/JIT request API and state-machine tests."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.sessions.routes import get_session_gateway_service
from app.api.workflows.routes import get_read_workflow_service, get_workflow_service
from app.api.workflows.schemas import JitGrantResponse
from app.api.workflows.service import (
    InMemoryWorkflowStore,
    JitGrantRecord,
    JitGrantStatus,
    SQLAlchemyWorkflowStore,
    WorkflowRequestStatus,
    WorkflowService,
)
from app.core.database import Base, get_db
from app.core.deps import current_user
from app.main import app
from app.models.workflow import WorkflowRequestModel
from app.policy.schemas import PolicyRule
from app.workflows.repository import SQLAlchemyWorkflowRepository


class FakeAuditSink:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def publish(self, event: dict) -> None:
        self.events.append(event)


class FakeSessionRevoker:
    def __init__(self) -> None:
        self.revoked_grants: list[str] = []

    async def revoke_sessions_by_jit_grant(self, jit_grant_id: str, reason: str) -> list[str]:
        self.revoked_grants.append(f"{jit_grant_id}:{reason}")
        return ["session-1"]


@pytest.fixture
async def session_factory():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def build_workflow_service() -> tuple[WorkflowService, FakeAuditSink, FakeSessionRevoker]:
    audit = FakeAuditSink()
    revoker = FakeSessionRevoker()
    service = WorkflowService(
        store=InMemoryWorkflowStore(),
        audit_sink=audit,
        session_revoker=revoker,
        now=lambda: datetime(2026, 6, 30, 12, 0, tzinfo=UTC),
        request_id_factory=lambda: "wr-1",
        grant_id_factory=lambda: "grant-1",
    )
    return service, audit, revoker


def build_sequenced_workflow_service() -> tuple[WorkflowService, FakeAuditSink, FakeSessionRevoker]:
    audit = FakeAuditSink()
    revoker = FakeSessionRevoker()
    request_seq = iter(["wr-1", "wr-2", "wr-3", "wr-4"])
    grant_seq = iter(["grant-1", "grant-2", "grant-3", "grant-4"])
    service = WorkflowService(
        store=InMemoryWorkflowStore(),
        audit_sink=audit,
        session_revoker=revoker,
        now=lambda: datetime(2026, 6, 30, 12, 0, tzinfo=UTC),
        request_id_factory=lambda: next(request_seq),
        grant_id_factory=lambda: next(grant_seq),
    )
    return service, audit, revoker


def override_workflow_services(service: WorkflowService) -> None:
    app.dependency_overrides[get_workflow_service] = lambda: service
    app.dependency_overrides[get_read_workflow_service] = lambda: service


@pytest.mark.parametrize("sql", [False, True])
async def test_recent_grant_status_is_opt_in_and_private(session_factory, sql):
    service, _, _ = build_workflow_service()
    now = service.now()
    async with session_factory() as db:
        if sql:
            service.store = SQLAlchemyWorkflowStore(db)
        grant = JitGrantRecord(
            id="current", tenant_id="t", subject_id="me", workflow_request_id="req",
            asset_id="asset", account_id="account", protocol="ssh", action="session.connect",
            issued_at=now - timedelta(hours=1), expires_at=now + timedelta(hours=1),
            max_session_ttl_seconds=3600, constraints={"max_uses": 3, "used_count": 1},
        )
        for limit, expected in ((None, None), (0, None), (1, 0), (3, 1)):
            record = grant.model_copy(update={"constraints": {"max_uses": limit, "used_count": 2}})
            assert JitGrantResponse.from_record(record).remaining_uses == expected
        for name, changes in {
            "current": {}, "other-active": {"subject_id": "other"},
            "used": {"status": JitGrantStatus.USED, "constraints": {"max_uses": 1, "used_count": 1}},
            "expired": {"status": JitGrantStatus.EXPIRED, "expires_at": now},
            "elapsed": {"expires_at": now - timedelta(minutes=1)},
            "old": {"issued_at": now - timedelta(days=2), "expires_at": now - timedelta(hours=25)},
            "old-used": {"status": JitGrantStatus.USED, "issued_at": now - timedelta(hours=25),
                         "expires_at": now - timedelta(hours=2)},
            "late-use": {"status": JitGrantStatus.USED, "issued_at": now - timedelta(hours=25),
                         "expires_at": now - timedelta(hours=2),
                         "constraints": {"used_at": (now - timedelta(hours=3)).isoformat()}},
            "revoked": {"status": JitGrantStatus.REVOKED},
            "other-used": {"subject_id": "other", "status": JitGrantStatus.USED},
            "other-tenant": {"tenant_id": "elsewhere", "status": JitGrantStatus.USED},
        }.items():
            await service.store.save_grant(grant.model_copy(update={"id": name, **changes}))
        await service.store.commit()
        override_workflow_services(service)
        actor = {"id": "me", "tenant_id": "t", "permissions": []}
        app.dependency_overrides[current_user] = lambda: actor
        with TestClient(app) as client:
            path = "/api/v1/workflows/grants/active"
            default = client.get(path).json()
            assert default == client.get(path + "?include_recent_inactive=false").json()
            assert [g["id"] for g in default["items"]] == ["current"]
            current = default["items"][0]
            assert (current["max_uses"], current["used_count"], current["remaining_uses"]) == (3, 1, 2)
            assert current["constraints"] == grant.constraints
            actor["permissions"] = ["workflow:audit"]
            recent = client.get(path + "?include_recent_inactive=true").json()
            items = {g["id"]: g for g in recent["items"]}
            assert set(items) == {"current", "other-active", "used", "expired", "elapsed", "late-use"}
            assert items["elapsed"]["status"] == items["expired"]["status"] == "expired"
            assert items["used"]["remaining_uses"] == 0
            assert {g["id"] for g in client.get(path).json()["items"]} == {"current", "other-active"}


@pytest.mark.asyncio
async def test_workflow_submit_and_approve_creates_active_jit_grant() -> None:
    service, audit, _revoker = build_workflow_service()

    request = await service.create_request(
        actor={
            "id": "user-1",
            "username": "alice",
            "tenant_id": "tenant-1",
            "permissions": [],
        },
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        reason="数据库故障排查",
        requested_ttl_seconds=1800,
        metadata={"ticket_id": "INC-1001"},
    )
    assert request.status is WorkflowRequestStatus.DRAFT
    submitted = await service.submit_request("wr-1", actor_id="user-1", tenant_id="tenant-1")
    assert submitted.status is WorkflowRequestStatus.PENDING
    approved = await service.approve_request(
        "wr-1",
        actor={
            "id": "approver-1",
            "username": "bob",
            "tenant_id": "tenant-1",
            "permissions": ["workflow:approve"],
        },
        decision_reason="允许 30 分钟排障",
        grant_ttl_seconds=1800,
    )

    assert approved.status is WorkflowRequestStatus.APPROVED
    assert approved.grant_id == "grant-1"
    grant = await service.get_grant("grant-1", tenant_id="tenant-1")
    assert grant is not None
    assert grant.subject_id == "user-1"
    assert grant.asset_id == "asset-1"
    assert grant.account_id == "root"
    assert grant.protocol == "ssh"
    assert grant.action == "session.connect"
    assert grant.constraints == {
        "subject_id": "user-1",
        "asset_id": "asset-1",
        "account_id": "root",
        "protocol": "ssh",
        "action": "session.connect",
        "usage": "time-window",
        "max_uses": None,
        "used_count": 0,
    }
    assert [event["type"] for event in audit.events] == [
        "workflow.request.created",
        "workflow.request.submitted",
        "workflow.request.approved",
        "jit.grant.issued",
    ]


@pytest.mark.asyncio
async def test_workflow_api_persists_requests_through_sqlalchemy_dependency() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-1",
        "permissions": [],
    }
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/workflows/requests",
                json={
                    "asset_id": "asset-1",
                    "account_id": "root",
                    "protocol": "ssh",
                    "action": "session.connect",
                    "reason": "数据库故障排查",
                    "requested_ttl_seconds": 1800,
                    "metadata": {"ticket_id": "INC-1001"},
                },
            )
        assert response.status_code == 201

        async with session_factory() as session:
            result = await session.execute(select(WorkflowRequestModel))
            persisted = result.scalar_one()
            assert persisted.requester_id == "user-1"
            assert persisted.asset_id == "asset-1"
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_workflow_service_dependency_uses_sqlalchemy_store(session_factory) -> None:
    async with session_factory() as session:
        service = get_workflow_service(session)
        assert isinstance(service.store, SQLAlchemyWorkflowStore)


@pytest.mark.asyncio
async def test_session_gateway_dependency_uses_sqlalchemy_jit_client(session_factory) -> None:
    async with session_factory() as session:
        service = await get_session_gateway_service(
            session,
            {"id": "user-1", "tenant_id": "tenant-1", "permissions": []},
        )
        assert isinstance(service.jit_grant_client, WorkflowService)
        assert isinstance(service.jit_grant_client.store, SQLAlchemyWorkflowStore)


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 2, None])
async def test_grant_binding_is_atomic_for_parallel_sessions(tmp_path, limit) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'workflow.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            await SQLAlchemyWorkflowRepository(session).create_approval_policy(
                tenant_id="tenant-1", resource_selector={"asset_id": "asset-1", "account_id": "root"},
                action_selector="session.connect", approver_subject_ids=["approver-1"],
                approval_max_uses=limit,
            )
            service = WorkflowService(
                store=SQLAlchemyWorkflowStore(session),
                now=lambda: datetime(2026, 6, 30, 12, 0, tzinfo=UTC),
                request_id_factory=lambda: "wr-1",
                grant_id_factory=lambda: "grant-1",
            )
            await service.create_request(
                actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1"},
                asset_id="asset-1",
                account_id="root",
                protocol="ssh",
                action="session.connect",
                reason="数据库故障排查",
                requested_ttl_seconds=1800,
                metadata={"approval_max_uses": 99},
            )
            await service.submit_request(
                "wr-1",
                actor_id="user-1",
                tenant_id="tenant-1",
            )
            approved = await service.approve_request(
                "wr-1",
                actor={
                    "id": "approver-1",
                    "username": "bob",
                    "tenant_id": "tenant-1",
                    "permissions": ["workflow:approve"],
                },
                decision_reason="允许排障",
                grant_ttl_seconds=1800,
            )

        async def bind(session_id: str) -> object:
            async with session_factory() as session:
                service = WorkflowService(
                    store=SQLAlchemyWorkflowStore(session),
                    now=lambda: datetime(2026, 6, 30, 12, 1, tzinfo=UTC),
                )
                binding = await service.validate_for_session(
                    jit_grant_id=approved.grant_id,
                    subject_id="user-1",
                    tenant_id="tenant-1",
                    asset_id="asset-1",
                    account_id="root",
                    protocol="ssh",
                    action="session.connect",
                    now=datetime(2026, 6, 30, 12, 1, tzinfo=UTC),
                )
                await service.mark_session_bound(jit_grant_id=binding.jit_grant_id, session_id=session_id)
                return binding

        results = await asyncio.gather(bind("session-1"), bind("session-2"), return_exceptions=True)

        successes = [result for result in results if not isinstance(result, Exception)]
        failures = [result for result in results if isinstance(result, PermissionError)]
        expected = limit or 2
        assert len(successes) == expected
        assert len(failures) == 2 - expected
        async with session_factory() as session:
            store = SQLAlchemyWorkflowStore(session)
            grant = await store.get_grant(approved.grant_id)
            assert grant.constraints["used_count"] == expected
            assert grant.constraints["max_uses"] == limit
            active = await store.list_active_grants(
                tenant_id="tenant-1", now=datetime(2026, 6, 30, 12, 2, tzinfo=UTC),
            )
            assert bool(active) == (limit is None)
        assert not failures or str(failures[0]) in {
            "JIT_GRANT_NOT_ACTIVE:used",
            "JIT_GRANT_USAGE_EXHAUSTED",
            "JIT_GRANT_RESERVATION_CONFLICT",
        }
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_workflow_audit_events_use_current_actor_for_decisions() -> None:
    service, audit, _revoker = build_workflow_service()
    await service.create_request(
        actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1"},
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        reason="数据库故障排查",
        requested_ttl_seconds=1800,
        metadata={},
    )
    await service.submit_request("wr-1", actor_id="user-1", tenant_id="tenant-1")
    await service.approve_request(
        "wr-1",
        actor={
            "id": "approver-1",
            "username": "bob",
            "tenant_id": "tenant-1",
            "permissions": ["workflow:approve"],
        },
        decision_reason="允许排障",
        grant_ttl_seconds=1800,
    )

    approved_event = next(event for event in audit.events if event["type"] == "workflow.request.approved")
    issued_event = next(event for event in audit.events if event["type"] == "jit.grant.issued")
    assert approved_event["actor_id"] == "approver-1"
    assert approved_event["actor_username"] == "bob"
    assert issued_event["actor_id"] == "approver-1"


@pytest.mark.asyncio
async def test_workflow_rejects_illegal_state_transition() -> None:
    service, _audit, _revoker = build_workflow_service()
    await service.create_request(
        actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1"},
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        reason="数据库故障排查",
        requested_ttl_seconds=1800,
        metadata={},
    )

    with pytest.raises(ValueError, match="INVALID_WORKFLOW_TRANSITION:draft->approved"):
        await service.approve_request(
            "wr-1",
            actor={
                "id": "approver-1",
                "username": "bob",
                "tenant_id": "tenant-1",
                "permissions": ["workflow:approve"],
            },
            decision_reason="不能跳过提交",
            grant_ttl_seconds=1800,
        )


@pytest.mark.asyncio
async def test_workflow_blocks_self_approval_in_service_layer() -> None:
    service, _audit, _revoker = build_workflow_service()
    await service.create_request(
        actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1"},
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        reason="数据库故障排查",
        requested_ttl_seconds=1800,
        metadata={},
    )
    await service.submit_request("wr-1", actor_id="user-1", tenant_id="tenant-1")

    with pytest.raises(PermissionError, match="SELF_APPROVAL_NOT_ALLOWED"):
        await service.approve_request(
            "wr-1",
            actor={
                "id": "user-1",
                "username": "alice",
                "tenant_id": "tenant-1",
                "permissions": ["workflow:approve"],
            },
            decision_reason="自己审批自己",
            grant_ttl_seconds=1800,
        )


@pytest.mark.asyncio
async def test_workflow_revoke_approved_request_revokes_grant_and_sessions() -> None:
    service, audit, revoker = build_workflow_service()
    await service.create_request(
        actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1"},
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        reason="数据库故障排查",
        requested_ttl_seconds=1800,
        metadata={},
    )
    await service.submit_request("wr-1", actor_id="user-1", tenant_id="tenant-1")
    await service.approve_request(
        "wr-1",
        actor={
            "id": "approver-1",
            "username": "bob",
            "tenant_id": "tenant-1",
            "permissions": ["workflow:approve"],
        },
        decision_reason="允许排障",
        grant_ttl_seconds=1800,
    )

    revoked = await service.revoke_request(
        "wr-1",
        actor={
            "id": "approver-1",
            "username": "bob",
            "tenant_id": "tenant-1",
            "permissions": ["workflow:approve"],
        },
        reason="risk_changed",
    )

    assert revoked.status is WorkflowRequestStatus.REVOKED
    assert revoker.revoked_grants == ["grant-1:jit_grant_revoked"]
    grant = await service.get_grant("grant-1", tenant_id="tenant-1")
    assert grant is not None
    assert grant.status == "revoked"
    assert [event["type"] for event in audit.events][-2:] == [
        "jit.grant.revoked",
        "workflow.request.revoked",
    ]


@pytest.mark.asyncio
async def test_workflow_requester_cannot_revoke_approved_grant() -> None:
    service, _audit, revoker = build_workflow_service()
    await service.create_request(
        actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1"},
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        reason="数据库故障排查",
        requested_ttl_seconds=1800,
        metadata={},
    )
    await service.submit_request("wr-1", actor_id="user-1", tenant_id="tenant-1")
    await service.approve_request(
        "wr-1",
        actor={
            "id": "approver-1",
            "username": "bob",
            "tenant_id": "tenant-1",
            "permissions": ["workflow:approve"],
        },
        decision_reason="允许排障",
        grant_ttl_seconds=1800,
    )

    with pytest.raises(PermissionError, match="WORKFLOW_REVOKE_NOT_ALLOWED"):
        await service.revoke_request(
            "wr-1",
            actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1"},
            reason="用户不能撤销已批准授权",
        )

    request = await service.get_request("wr-1", tenant_id="tenant-1")
    grant = await service.get_grant("grant-1", tenant_id="tenant-1")
    assert request is not None
    assert request.status is WorkflowRequestStatus.APPROVED
    assert grant is not None
    assert grant.status is JitGrantStatus.ACTIVE
    assert revoker.revoked_grants == []


@pytest.mark.asyncio
async def test_workflow_requester_can_revoke_own_pending_request() -> None:
    service, _audit, revoker = build_workflow_service()
    await service.create_request(
        actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1"},
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        reason="数据库故障排查",
        requested_ttl_seconds=1800,
        metadata={},
    )
    await service.submit_request("wr-1", actor_id="user-1", tenant_id="tenant-1")

    revoked = await service.revoke_request(
        "wr-1",
        actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1"},
        reason="用户取消",
    )

    assert revoked.status is WorkflowRequestStatus.REVOKED
    assert revoked.grant_id == ""
    assert revoker.revoked_grants == []


@pytest.mark.asyncio
async def test_workflow_active_grants_for_requester_are_subject_scoped() -> None:
    audit = FakeAuditSink()
    service = WorkflowService(
        store=InMemoryWorkflowStore(),
        audit_sink=audit,
        session_revoker=FakeSessionRevoker(),
        now=lambda: datetime(2026, 6, 30, 12, 0, tzinfo=UTC),
        request_id_factory=iter(["wr-1", "wr-2"]).__next__,
        grant_id_factory=iter(["grant-1", "grant-2"]).__next__,
    )
    for user_id, request_id in (("user-1", "wr-1"), ("user-2", "wr-2")):
        await service.create_request(
            actor={"id": user_id, "username": user_id, "tenant_id": "tenant-1"},
            asset_id=f"asset-{user_id}",
            account_id="root",
            protocol="ssh",
            action="session.connect",
            reason="数据库故障排查",
            requested_ttl_seconds=1800,
            metadata={},
        )
        await service.submit_request(request_id, actor_id=user_id, tenant_id="tenant-1")
        await service.approve_request(
            request_id,
            actor={
                "id": "approver-1",
                "username": "bob",
                "tenant_id": "tenant-1",
                "permissions": ["workflow:approve"],
            },
            decision_reason="允许排障",
            grant_ttl_seconds=1800,
        )

    requester_grants = await service.list_active_grants(
        actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1", "permissions": []}
    )
    approver_grants = await service.list_active_grants(
        actor={
            "id": "approver-1",
            "username": "bob",
            "tenant_id": "tenant-1",
            "permissions": ["workflow:approve"],
        }
    )

    assert [grant.id for grant in requester_grants] == ["grant-1"]
    assert [grant.id for grant in approver_grants] == ["grant-1", "grant-2"]


@pytest.mark.asyncio
async def test_workflow_single_use_grant_cannot_be_reused_for_sessions() -> None:
    service, audit, _revoker = build_workflow_service()
    service.store = InMemoryWorkflowStore(rules=[PolicyRule(
        id="strict", tenant_id="tenant-1", subject_ids=["user-1"], actions=["session.connect"],
        resource_ids=["asset-1"], require_approval=True, approval_max_uses=1,
    )])
    await service.create_request(
        actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1"},
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        reason="数据库故障排查",
        requested_ttl_seconds=1800,
        metadata={},
    )
    await service.submit_request("wr-1", actor_id="user-1", tenant_id="tenant-1")
    await service.approve_request(
        "wr-1",
        actor={
            "id": "approver-1",
            "username": "bob",
            "tenant_id": "tenant-1",
            "permissions": ["workflow:approve"],
        },
        decision_reason="允许排障",
        grant_ttl_seconds=1800,
    )

    binding = await service.validate_for_session(
        jit_grant_id="grant-1",
        subject_id="user-1",
        tenant_id="tenant-1",
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        now=datetime(2026, 6, 30, 12, 1, tzinfo=UTC),
    )
    await service.mark_session_bound(jit_grant_id=binding.jit_grant_id, session_id="session-1")

    grant = await service.get_grant("grant-1", tenant_id="tenant-1")
    assert grant is not None
    assert grant.status is JitGrantStatus.USED
    assert audit.events[-1]["type"] == "jit.grant.used"
    with pytest.raises(PermissionError, match="JIT_GRANT_NOT_ACTIVE:used"):
        await service.validate_for_session(
            jit_grant_id="grant-1",
            subject_id="user-1",
            tenant_id="tenant-1",
            asset_id="asset-1",
            account_id="root",
            protocol="ssh",
            action="session.connect",
            now=datetime(2026, 6, 30, 12, 2, tzinfo=UTC),
        )


def test_workflow_api_create_submit_approve_and_list_active_grants() -> None:
    service, _audit, _revoker = build_workflow_service()
    override_workflow_services(service)
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-1",
        "permissions": ["workflow:approve"],
    }
    try:
        with TestClient(app) as client:
            create_response = client.post(
                "/api/v1/workflows/requests",
                json={
                    "asset_id": "asset-1",
                    "account_id": "root",
                    "protocol": "ssh",
                    "action": "session.connect",
                    "reason": "数据库故障排查",
                    "requested_ttl_seconds": 1800,
                    "metadata": {"ticket_id": "INC-1001"},
                },
            )
            assert create_response.status_code == 201
            assert create_response.json()["status"] == "draft"

            submit_response = client.post("/api/v1/workflows/requests/wr-1/submit")
            assert submit_response.status_code == 200
            assert submit_response.json()["status"] == "pending"

            app.dependency_overrides[current_user] = lambda: {
                "id": "approver-1",
                "username": "bob",
                "tenant_id": "tenant-1",
                "permissions": ["workflow:approve"],
            }
            approve_response = client.post(
                "/api/v1/workflows/requests/wr-1/approve",
                json={
                    "decision_reason": "允许 30 分钟排障",
                    "grant_ttl_seconds": 1800,
                },
            )
            assert approve_response.status_code == 200
            assert approve_response.json()["grant_id"] == "grant-1"

            grants_response = client.get("/api/v1/workflows/grants/active")
            assert grants_response.status_code == 200
            assert grants_response.json()["items"][0]["id"] == "grant-1"
    finally:
        app.dependency_overrides.clear()


def test_workflow_api_detail_list_reject_and_revoke_paths() -> None:
    service, _audit, _revoker = build_workflow_service()
    override_workflow_services(service)
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-1",
        "permissions": ["workflow:approve"],
    }
    try:
        with TestClient(app) as client:
            create_response = client.post(
                "/api/v1/workflows/requests",
                json={
                    "asset_id": "asset-1",
                    "account_id": "root",
                    "protocol": "ssh",
                    "action": "session.connect",
                    "reason": "数据库故障排查",
                    "requested_ttl_seconds": 1800,
                },
            )
            assert create_response.status_code == 201
            detail_response = client.get("/api/v1/workflows/requests/wr-1")
            assert detail_response.status_code == 200
            list_response = client.get("/api/v1/workflows/requests")
            assert list_response.status_code == 200
            assert list_response.json()["total"] == 1

            submit_response = client.post("/api/v1/workflows/requests/wr-1/submit")
            assert submit_response.status_code == 200
            app.dependency_overrides[current_user] = lambda: {
                "id": "approver-1",
                "username": "bob",
                "tenant_id": "tenant-1",
                "permissions": ["workflow:approve"],
            }
            reject_response = client.post(
                "/api/v1/workflows/requests/wr-1/reject",
                json={"decision_reason": "窗口期不合适"},
            )
            assert reject_response.status_code == 200
            assert reject_response.json()["status"] == "rejected"

        service, _audit, _revoker = build_workflow_service()
        override_workflow_services(service)
        app.dependency_overrides[current_user] = lambda: {
            "id": "user-1",
            "username": "alice",
            "tenant_id": "tenant-1",
            "permissions": ["workflow:approve"],
        }
        with TestClient(app) as client:
            assert client.post(
                "/api/v1/workflows/requests",
                json={
                    "asset_id": "asset-1",
                    "account_id": "root",
                    "protocol": "ssh",
                    "action": "session.connect",
                    "reason": "数据库故障排查",
                    "requested_ttl_seconds": 1800,
                },
            ).status_code == 201
            assert client.post("/api/v1/workflows/requests/wr-1/submit").status_code == 200
            revoke_response = client.post(
                "/api/v1/workflows/requests/wr-1/revoke",
                json={"reason": "用户取消"},
            )
            assert revoke_response.status_code == 200
            assert revoke_response.json()["status"] == "revoked"
    finally:
        app.dependency_overrides.clear()



def test_workflow_api_detail_is_actor_scoped_for_requesters() -> None:
    service, _audit, _revoker = build_workflow_service()
    override_workflow_services(service)
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-1",
        "permissions": [],
    }
    try:
        with TestClient(app) as client:
            create_response = client.post(
                "/api/v1/workflows/requests",
                json={
                    "asset_id": "asset-1",
                    "account_id": "root",
                    "protocol": "ssh",
                    "action": "session.connect",
                    "reason": "数据库故障排查",
                    "requested_ttl_seconds": 1800,
                    "metadata": {"ticket_id": "INC-1001"},
                },
            )
            assert create_response.status_code == 201
            own_detail_response = client.get("/api/v1/workflows/requests/wr-1")
            assert own_detail_response.status_code == 200

            app.dependency_overrides[current_user] = lambda: {
                "id": "user-2",
                "username": "mallory",
                "tenant_id": "tenant-1",
                "permissions": [],
            }
            other_requester_response = client.get("/api/v1/workflows/requests/wr-1")
            assert other_requester_response.status_code == 404

            app.dependency_overrides[current_user] = lambda: {
                "id": "approver-1",
                "username": "bob",
                "tenant_id": "tenant-1",
                "permissions": ["workflow:approve"],
            }
            approver_response = client.get("/api/v1/workflows/requests/wr-1")
            assert approver_response.status_code == 200
            assert approver_response.json()["metadata"]["ticket_id"] == "INC-1001"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_requester_can_revoke_only_pending_request_not_approved_grant() -> None:
    service, _audit, revoker = build_sequenced_workflow_service()
    requester = {"id": "user-1", "username": "alice", "tenant_id": "tenant-1"}
    approver = {
        "id": "approver-1",
        "username": "bob",
        "tenant_id": "tenant-1",
        "permissions": ["workflow:approve"],
    }

    await service.create_request(
        actor=requester,
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        reason="取消前的排障申请",
        requested_ttl_seconds=1800,
        metadata={},
    )
    await service.submit_request("wr-1", actor_id="user-1", tenant_id="tenant-1")
    pending_revoked = await service.revoke_request(
        "wr-1",
        actor=requester,
        reason="requester_cancelled",
    )
    assert pending_revoked.status is WorkflowRequestStatus.REVOKED

    await service.create_request(
        actor=requester,
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        reason="已获批排障申请",
        requested_ttl_seconds=1800,
        metadata={},
    )
    await service.submit_request("wr-2", actor_id="user-1", tenant_id="tenant-1")
    await service.approve_request(
        "wr-2",
        actor=approver,
        decision_reason="允许排障",
        grant_ttl_seconds=1800,
    )

    with pytest.raises(PermissionError, match="WORKFLOW_REVOKE_NOT_ALLOWED"):
        await service.revoke_request("wr-2", actor=requester, reason="requester_after_approved")

    grant = await service.get_grant("grant-1", tenant_id="tenant-1")
    assert grant is not None
    assert grant.status is JitGrantStatus.ACTIVE
    assert revoker.revoked_grants == []


@pytest.mark.asyncio
async def test_expired_or_mismatched_grant_is_fail_closed_for_session_validation() -> None:
    service, _audit, _revoker = build_workflow_service()
    await service.create_request(
        actor={"id": "user-1", "username": "alice", "tenant_id": "tenant-1"},
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="session.connect",
        reason="数据库故障排查",
        requested_ttl_seconds=60,
        metadata={},
    )
    await service.submit_request("wr-1", actor_id="user-1", tenant_id="tenant-1")
    await service.approve_request(
        "wr-1",
        actor={
            "id": "approver-1",
            "username": "bob",
            "tenant_id": "tenant-1",
            "permissions": ["workflow:approve"],
        },
        decision_reason="允许 1 分钟排障",
        grant_ttl_seconds=60,
    )

    with pytest.raises(PermissionError, match="JIT_GRANT_ASSET_MISMATCH"):
        await service.validate_for_session(
            jit_grant_id="grant-1",
            subject_id="user-1",
            tenant_id="tenant-1",
            asset_id="asset-other",
            account_id="root",
            protocol="ssh",
            action="session.connect",
            now=datetime(2026, 6, 30, 12, 0, tzinfo=UTC),
        )

    with pytest.raises(PermissionError, match="JIT_GRANT_EXPIRED"):
        await service.validate_for_session(
            jit_grant_id="grant-1",
            subject_id="user-1",
            tenant_id="tenant-1",
            asset_id="asset-1",
            account_id="root",
            protocol="ssh",
            action="session.connect",
            now=datetime(2026, 6, 30, 12, 2, tzinfo=UTC),
        )
    grant = await service.get_grant("grant-1", tenant_id="tenant-1")
    assert grant is not None
    assert grant.status is JitGrantStatus.EXPIRED


def test_workflow_api_blocks_self_approval_with_stable_error_contract() -> None:
    service, _audit, _revoker = build_workflow_service()
    override_workflow_services(service)
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-1",
        "permissions": ["workflow:approve"],
    }
    try:
        with TestClient(app) as client:
            assert client.post(
                "/api/v1/workflows/requests",
                json={
                    "asset_id": "asset-1",
                    "account_id": "root",
                    "protocol": "ssh",
                    "action": "session.connect",
                    "reason": "数据库故障排查",
                    "requested_ttl_seconds": 1800,
                },
            ).status_code == 201
            assert client.post("/api/v1/workflows/requests/wr-1/submit").status_code == 200
            response = client.post(
                "/api/v1/workflows/requests/wr-1/approve",
                json={"decision_reason": "自己审批自己", "grant_ttl_seconds": 1800},
            )

        assert response.status_code == 403
        assert response.json()["detail"] == "SELF_APPROVAL_NOT_ALLOWED"
    finally:
        app.dependency_overrides.clear()


def test_workflow_api_scopes_active_grants_to_requester_unless_privileged() -> None:
    service, _audit, _revoker = build_sequenced_workflow_service()
    override_workflow_services(service)
    try:
        with TestClient(app) as client:
            for user_id, asset_id in [("user-1", "asset-1"), ("user-2", "asset-2")]:
                app.dependency_overrides[current_user] = lambda user_id=user_id: {
                    "id": user_id,
                    "username": user_id,
                    "tenant_id": "tenant-1",
                    "permissions": [],
                }
                created = client.post(
                    "/api/v1/workflows/requests",
                    json={
                        "asset_id": asset_id,
                        "account_id": "root",
                        "protocol": "ssh",
                        "action": "session.connect",
                        "reason": f"{user_id} 排障",
                        "requested_ttl_seconds": 1800,
                    },
                )
                assert created.status_code == 201
                request_id = created.json()["id"]
                assert client.post(f"/api/v1/workflows/requests/{request_id}/submit").status_code == 200
                app.dependency_overrides[current_user] = lambda: {
                    "id": "approver-1",
                    "username": "bob",
                    "tenant_id": "tenant-1",
                    "permissions": ["workflow:approve"],
                }
                assert client.post(
                    f"/api/v1/workflows/requests/{request_id}/approve",
                    json={"decision_reason": "允许排障", "grant_ttl_seconds": 1800},
                ).status_code == 200

            app.dependency_overrides[current_user] = lambda: {
                "id": "user-2",
                "username": "user-2",
                "tenant_id": "tenant-1",
                "permissions": [],
            }
            requester_response = client.get("/api/v1/workflows/grants/active")
            assert requester_response.status_code == 200
            assert [item["subject_id"] for item in requester_response.json()["items"]] == ["user-2"]

            app.dependency_overrides[current_user] = lambda: {
                "id": "auditor-1",
                "username": "auditor",
                "tenant_id": "tenant-1",
                "permissions": ["workflow:audit"],
            }
            privileged_response = client.get("/api/v1/workflows/grants/active")
            assert privileged_response.status_code == 200
            assert {item["subject_id"] for item in privileged_response.json()["items"]} == {
                "user-1",
                "user-2",
            }
    finally:
        app.dependency_overrides.clear()
