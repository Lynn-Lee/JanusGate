"""B-6 回归：通用审计写入口收口与 SIEM 诚实投递语义（S-04 / S-07）。

审计事件只能由服务端内部钩子/内部服务写入；对外通用 POST 写入口必须不存在。
内置 SIEM 桩未配置真实外投，事件状态必须是 ``not_configured``（不写错误、不写
重试时间、尝试次数为 0），metadata 不得再影响投递行为。
"""
from __future__ import annotations

import inspect
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

from app.api.audits.routes import router as audits_router
from app.api.audits.schemas import AuditEvent, AuditEventCreate, SiemDeliveryStatus
from app.api.audits.service import (
    SiemDeliveryClient,
    SiemDeliveryError,
    audit_service,
    calculate_event_hash,
)
from app.core.deps import current_user
from app.main import app
from app.models.audit import AuditEventModel
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.audit_siem_delivery_worker import AuditSiemDeliveryWorker


async def _run_outbox_once() -> None:
    """C-3：用当前注入客户端跑一轮 outbox 投递（create_event 不再锁内外呼）。"""
    worker = AuditSiemDeliveryWorker(
        session_factory=audit_service._session_factory,
        siem_client=audit_service._siem_client,
    )
    await worker.run_due_once()

_REMOVED_WRITE_PATHS = (
    "/api/v1/audits/events",
    "/api/v1/audits/operate-logs",
    "/api/v1/audits/activity-logs",
)

_WRITE_PAYLOAD = {
    "event_type": "command.executed",
    "action": "run_command",
    "resource_type": "asset",
    "resource_id": "asset-1",
    "metadata": {"force_siem_failure": True},
}


def _user(permissions: list[str]) -> dict[str, Any]:
    return {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-a",
        "permissions": list(expand_legacy_admin_permissions(permissions)),
    }


async def _create_event(metadata: dict[str, Any] | None = None) -> AuditEvent:
    return await audit_service.create_event(
        AuditEventCreate(
            event_type="session.started",
            action="start_session",
            resource_type="asset",
            resource_id="asset-1",
            metadata=metadata or {},
        ),
        _user(["audit:write", "audit:read"]),
    )


async def test_removed_write_routes_reject_every_permission_and_inject_nothing(audit_db) -> None:
    for permissions in (
        ["audit:write", "audit:read"],
        ["admin"],
        ["audit:read"],
        [],
    ):
        app.dependency_overrides[current_user] = lambda permissions=permissions: _user(permissions)
        client = TestClient(app)
        for path in _REMOVED_WRITE_PATHS:
            response = client.post(path, json=_WRITE_PAYLOAD)
            assert response.status_code in (404, 405), (path, response.status_code)

    app.dependency_overrides[current_user] = lambda: _user(["audit:read"])
    listed = TestClient(app).get("/api/v1/audits/events")
    assert listed.status_code == 200
    assert listed.json()["total"] == 0


def test_audits_router_only_remaining_post_is_login_session_revoke() -> None:
    post_paths = {
        route.path
        for route in audits_router.routes
        if "POST" in getattr(route, "methods", set())
    }
    assert post_paths == {"/api/v1/audits/login-sessions/{sid}/revoke"}


async def test_unconfigured_siem_marks_not_configured_without_error_or_retry(audit_db) -> None:
    event = await _create_event()

    assert event.siem_delivery_status is SiemDeliveryStatus.not_configured
    assert event.siem_delivery_error is None
    assert event.siem_delivery_attempts == 0
    assert event.siem_next_retry_at is None

    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
    assert model is not None
    assert model.siem_delivery_status == "not_configured"
    assert model.siem_delivery_error is None
    assert model.siem_delivery_attempts == 0
    assert model.siem_next_retry_at is None


async def test_force_siem_failure_metadata_is_inert_data(audit_db) -> None:
    event = await _create_event(
        metadata={"force_siem_failure": True, "nested": {"force_siem_failure": True}}
    )

    assert event.siem_delivery_status is SiemDeliveryStatus.not_configured
    assert event.siem_delivery_error is None
    assert event.siem_delivery_attempts == 0
    assert event.siem_next_retry_at is None
    # 键本身不是敏感键，作为普通数据保留，但不再触发任何投递行为。
    assert event.metadata["force_siem_failure"] is True


async def test_injected_configured_client_success_marks_delivered(audit_db) -> None:
    delivered: list[AuditEvent] = []

    class SuccessClient:
        is_configured = True

        async def deliver(self, event: AuditEvent) -> None:
            delivered.append(event)

    original = audit_service._siem_client
    audit_service._siem_client = SuccessClient()
    try:
        event = await _create_event()
        # C-3：create_event 只落库 pending，投递由 outbox worker 异步完成。
        assert event.siem_delivery_status is SiemDeliveryStatus.pending
        assert delivered == []
        await _run_outbox_once()
    finally:
        audit_service._siem_client = original

    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
    assert model is not None
    assert model.siem_delivery_status == "delivered"
    assert model.siem_delivery_error is None
    assert model.siem_delivery_attempts == 1
    assert model.siem_next_retry_at is None
    assert [item.id for item in delivered] == [event.id]


async def test_injected_failing_client_marks_failed_with_stable_code(audit_db) -> None:
    class FailingClient:
        async def deliver(self, event: AuditEvent) -> None:
            raise SiemDeliveryError("SIEM_DELIVERY_FAILED")

    original = audit_service._siem_client
    audit_service._siem_client = FailingClient()
    try:
        event = await _create_event()
        assert event.siem_delivery_status is SiemDeliveryStatus.pending
        await _run_outbox_once()
    finally:
        audit_service._siem_client = original

    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
    assert model is not None
    assert model.siem_delivery_status == "failed"
    assert model.siem_delivery_error == "SIEM_DELIVERY_FAILED"
    assert model.siem_delivery_attempts == 1
    assert model.siem_next_retry_at is not None


def test_event_hash_excludes_siem_delivery_fields() -> None:
    event = AuditEvent(
        tenant_id="tenant-a",
        actor_id="user-1",
        actor_username="alice",
        event_type="session.started",
        category="session",
        action="start_session",
        resource_type="asset",
        resource_id="asset-1",
        severity="low",
        metadata={},
        sequence_number=1,
        event_hash="",
    )
    base_hash = calculate_event_hash(event)
    assert base_hash

    for status in SiemDeliveryStatus:
        changed = event.model_copy(
            update={
                "siem_delivery_status": status,
                "siem_delivery_error": "SIEM_DELIVERY_FAILED",
                "siem_delivery_attempts": 3,
                "siem_next_retry_at": datetime.now(UTC),
            }
        )
        assert calculate_event_hash(changed) == base_hash


def test_siem_status_values_fit_existing_column_without_migration() -> None:
    column = AuditEventModel.__table__.c.siem_delivery_status
    assert column.type.length == 20
    assert all(len(status.value) <= 20 for status in SiemDeliveryStatus)
    assert SiemDeliveryStatus.not_configured.value == "not_configured"


def test_production_siem_client_has_no_metadata_backdoor() -> None:
    source = inspect.getsource(SiemDeliveryClient)
    assert "force_siem_failure" not in source
    assert "metadata" not in source
    assert SiemDeliveryClient.is_configured is False