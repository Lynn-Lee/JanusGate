"""C-3 回归：首条并发冲突限次重试（S-04 剩余项）。

租户无记录时 FOR UPDATE 无行可锁，并发首写靠唯一约束兜底；冲突后重读链尾
重试，成功得到正确 sequence/previous；耗尽抛稳定错误且不重复写入；其它
完整性错误不被吞掉。真实 PG 并发见 tests/test_real_services_integration.py。
"""
from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError

from app.api.audits.chain_verification import verify_tenant_chain
from app.api.audits.schemas import AuditEventCreate
from app.api.audits.service import (
    AuditChainAppendError,
    AuditEventRepository,
    audit_service,
)
from app.models.audit import AuditEventModel


def _actor() -> dict[str, Any]:
    return {"id": "user-1", "username": "alice", "tenant_id": "tenant-a"}


def _payload(resource_id: str = "asset-1") -> AuditEventCreate:
    return AuditEventCreate(
        event_type="session.started",
        action="start_session",
        resource_type="asset",
        resource_id=resource_id,
    )


async def _create(resource_id: str = "asset-1") -> Any:
    return await audit_service.create_event(_payload(resource_id), _actor())


async def test_stale_empty_read_retries_and_appends_correctly(audit_db, monkeypatch) -> None:
    first = await _create()
    repository = audit_service._repository
    original = repository.latest_for_update
    calls = {"count": 0}

    async def stale_once(db, *, tenant_id: str):
        calls["count"] += 1
        if calls["count"] == 1:
            # 模拟并发首条竞争：读到过期空链尾，提交时撞唯一约束。
            return None
        return await original(db, tenant_id=tenant_id)

    monkeypatch.setattr(repository, "latest_for_update", stale_once)
    second = await _create("asset-2")
    assert calls["count"] >= 2
    assert second.sequence_number == 2
    assert second.previous_event_hash == first.event_hash
    async with audit_db() as db:
        report = await verify_tenant_chain(db, tenant_id="tenant-a")
    assert report.ok, report.issues


async def test_conflict_exhaustion_raises_stable_error_without_partial_write(
    audit_db, monkeypatch
) -> None:
    await _create()
    repository = audit_service._repository

    async def always_stale(db, *, tenant_id: str):
        return None

    monkeypatch.setattr(repository, "latest_for_update", always_stale)
    with pytest.raises(AuditChainAppendError) as excinfo:
        await _create("asset-2")
    assert excinfo.value.code == "AUDIT_CHAIN_APPEND_CONFLICT"
    async with audit_db() as db:
        report = await verify_tenant_chain(db, tenant_id="tenant-a")
    assert report.ok, report.issues
    assert report.total_events == 1


async def test_other_integrity_errors_are_not_swallowed(audit_db, monkeypatch) -> None:
    first = await _create()
    repository = audit_service._repository
    original_add = repository.add
    calls = {"count": 0}

    def duplicate_pk(db, event):
        calls["count"] += 1
        event.id = first.id  # 主键冲突：不是序号唯一约束，不得重试。
        return original_add(db, event)

    monkeypatch.setattr(repository, "add", duplicate_pk)
    with pytest.raises(IntegrityError):
        await _create("asset-2")
    assert calls["count"] == 1
    async with audit_db() as db:
        report = await verify_tenant_chain(db, tenant_id="tenant-a")
    assert report.ok, report.issues
    assert report.total_events == 1


async def test_retry_reanchors_and_keeps_anchor_chain(audit_db, monkeypatch) -> None:
    await _create()
    repository = audit_service._repository
    original = repository.latest_for_update
    calls = {"count": 0}

    async def stale_once(db, *, tenant_id: str):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return await original(db, tenant_id=tenant_id)

    monkeypatch.setattr(repository, "latest_for_update", stale_once)
    second = await _create("asset-2")
    async with audit_db() as db:
        report = await verify_tenant_chain(db, tenant_id="tenant-a")
    assert report.ok, report.issues
    assert report.total_anchors == 2
    assert second.sequence_number == 2


def test_repository_contract_unchanged() -> None:
    # 注入点兼容：AuditEventRepository 仍可无参构造，latest_for_update 签名不变。
    repository = AuditEventRepository()
    assert hasattr(repository, "latest_for_update")
    assert hasattr(repository, "latest_anchor")
    assert AuditEventModel.__tablename__ == "audit_events"