"""C-3 回归：链头锚定与篡改/回滚检测（S-04 剩余项）。

默认每条事件同事务锚定；锚定哈希自身成链。校验入口能发现篡改某行、删除
尾部、替换链头、锚定不匹配；纯 legacy 链无锚定不误报。报告只含结构/ID。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select, update

from app.api.audits.chain_verification import verify_tenant_chain
from app.api.audits.schemas import AuditEvent, AuditEventCreate
from app.api.audits.service import (
    _to_model,
    audit_service,
    calculate_anchor_hash,
    calculate_legacy_event_hash,
)
from app.core.config import settings
from app.models.audit import AuditChainAnchor, AuditEventModel


def _actor() -> dict[str, Any]:
    return {"id": "user-1", "username": "alice", "tenant_id": "tenant-a"}


async def _create(message: str = "ok") -> AuditEvent:
    return await audit_service.create_event(
        AuditEventCreate(
            event_type="session.started",
            action="start_session",
            resource_type="asset",
            resource_id="asset-1",
            message=message,
        ),
        _actor(),
    )


async def _verify(audit_db) -> Any:
    async with audit_db() as db:
        return await verify_tenant_chain(db, tenant_id="tenant-a")


def _codes(report: Any) -> set[str]:
    return {issue.code for issue in report.issues}


async def test_every_event_is_anchored_by_default(audit_db) -> None:
    for _ in range(3):
        await _create()
    async with audit_db() as db:
        anchors = (
            (
                await db.execute(
                    select(AuditChainAnchor).order_by(AuditChainAnchor.sequence_number)
                )
            )
            .scalars()
            .all()
        )
    assert [anchor.sequence_number for anchor in anchors] == [1, 2, 3]
    assert anchors[0].previous_anchor_hash is None
    for previous, anchor in zip(anchors, anchors[1:], strict=False):
        assert anchor.previous_anchor_hash == previous.anchor_hash
    for anchor in anchors:
        assert anchor.anchor_hash == calculate_anchor_hash(
            tenant_id=anchor.tenant_id,
            sequence_number=anchor.sequence_number,
            event_hash=anchor.event_hash,
            previous_anchor_hash=anchor.previous_anchor_hash,
        )
    report = await _verify(audit_db)
    assert report.ok, report.issues
    assert report.total_events == 3
    assert report.total_anchors == 3


async def test_anchor_interval_n_skips_non_checkpoint_events(
    audit_db, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "AUDIT_CHAIN_ANCHOR_EVERY_N_EVENTS", 2)
    for _ in range(4):
        await _create()
    async with audit_db() as db:
        sequences = (
            (
                await db.execute(
                    select(AuditChainAnchor.sequence_number).order_by(
                        AuditChainAnchor.sequence_number
                    )
                )
            )
            .scalars()
            .all()
        )
    # 首条必锚定，其后每 2 条锚定：1、2、4。
    assert list(sequences) == [1, 2, 4]
    report = await _verify(audit_db)
    assert report.ok, report.issues


async def test_tampered_row_is_detected(audit_db) -> None:
    event = await _create("original message")
    await _create()
    async with audit_db() as db:
        await db.execute(
            update(AuditEventModel)
            .where(AuditEventModel.id == event.id)
            .values(message="tampered message")
        )
        await db.commit()
    report = await _verify(audit_db)
    assert not report.ok
    assert "AUDIT_CHAIN_EVENT_HASH_MISMATCH" in _codes(report)
    assert event.id in {issue.event_id for issue in report.issues}


async def test_tail_deletion_is_detected(audit_db) -> None:
    await _create()
    last = await _create()
    async with audit_db() as db:
        await db.execute(delete(AuditEventModel).where(AuditEventModel.id == last.id))
        await db.commit()
    report = await _verify(audit_db)
    assert not report.ok
    assert "AUDIT_CHAIN_TAIL_TRUNCATED" in _codes(report)
    assert "AUDIT_CHAIN_ANCHOR_EVENT_MISMATCH" in _codes(report)


async def test_head_replacement_is_detected(audit_db) -> None:
    first = await _create()
    await _create()
    async with audit_db() as db:
        await db.execute(
            update(AuditEventModel)
            .where(AuditEventModel.id == first.id)
            .values(event_hash="f" * 64)
        )
        await db.commit()
    report = await _verify(audit_db)
    assert not report.ok
    codes = _codes(report)
    assert "AUDIT_CHAIN_EVENT_HASH_MISMATCH" in codes
    assert "AUDIT_CHAIN_PREVIOUS_HASH_MISMATCH" in codes
    assert "AUDIT_CHAIN_ANCHOR_EVENT_MISMATCH" in codes


async def test_anchor_hash_tamper_is_detected(audit_db) -> None:
    await _create()
    await _create()
    async with audit_db() as db:
        anchor = (
            await db.execute(
                select(AuditChainAnchor).where(AuditChainAnchor.sequence_number == 1)
            )
        ).scalar_one()
        anchor.anchor_hash = "e" * 64
        await db.commit()
    report = await _verify(audit_db)
    assert not report.ok
    codes = _codes(report)
    assert "AUDIT_CHAIN_ANCHOR_HASH_MISMATCH" in codes
    assert "AUDIT_CHAIN_ANCHOR_LINK_MISMATCH" in codes


async def test_anchor_event_hash_tamper_is_detected(audit_db) -> None:
    await _create()
    async with audit_db() as db:
        anchor = (
            await db.execute(select(AuditChainAnchor))
        ).scalar_one()
        anchor.event_hash = "d" * 64
        await db.commit()
    report = await _verify(audit_db)
    assert not report.ok
    codes = _codes(report)
    assert "AUDIT_CHAIN_ANCHOR_EVENT_MISMATCH" in codes
    assert "AUDIT_CHAIN_ANCHOR_HASH_MISMATCH" in codes


async def test_wrong_key_reports_mismatch(audit_db) -> None:
    await _create()
    async with audit_db() as db:
        report = await verify_tenant_chain(
            db, tenant_id="tenant-a", secret="wrong-audit-chain-secret-key-000001"
        )
    assert not report.ok
    codes = _codes(report)
    assert "AUDIT_CHAIN_EVENT_HASH_MISMATCH" in codes
    assert "AUDIT_CHAIN_ANCHOR_HASH_MISMATCH" in codes


async def _insert_legacy(audit_db, *, sequence: int, previous: str | None) -> AuditEvent:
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
        sequence_number=sequence,
        previous_event_hash=previous,
        event_hash="",
        hash_algorithm="sha256",
        siem_delivery_status="not_configured",
    )
    event.event_hash = calculate_legacy_event_hash(event)
    async with audit_db() as db:
        db.add(_to_model(event))
        await db.commit()
    return event


async def test_pure_legacy_chain_without_anchors_is_not_flagged(audit_db) -> None:
    first = await _insert_legacy(audit_db, sequence=1, previous=None)
    await _insert_legacy(audit_db, sequence=2, previous=first.event_hash)
    report = await _verify(audit_db)
    assert report.ok, report.issues
    assert report.total_anchors == 0


async def test_mixed_legacy_then_hmac_chain_verifies(audit_db) -> None:
    first = await _insert_legacy(audit_db, sequence=1, previous=None)
    second = await _create()
    assert second.sequence_number == 2
    assert second.previous_event_hash == first.event_hash
    report = await _verify(audit_db)
    assert report.ok, report.issues
    # 只有新事件被锚定；legacy 前缀不补锚定。
    assert report.total_anchors == 1


async def test_hmac_events_without_anchors_are_flagged(audit_db) -> None:
    await _create()
    async with audit_db() as db:
        await db.execute(delete(AuditChainAnchor))
        await db.commit()
    report = await _verify(audit_db)
    assert not report.ok
    assert "AUDIT_CHAIN_ANCHOR_MISSING" in _codes(report)


async def test_empty_tenant_verifies_ok(audit_db) -> None:
    report = await _verify(audit_db)
    assert report.ok
    assert report.total_events == 0


async def test_report_contains_no_sensitive_fields(audit_db) -> None:
    await _create("sensitive-message-content")
    async with audit_db() as db:
        await db.execute(
            update(AuditEventModel).values(message="sensitive-message-content")
        )
        await db.commit()
    report = await _verify(audit_db)
    rendered = str(report)
    assert "sensitive-message-content" not in rendered
    assert "alice" not in rendered
    assert settings.AUDIT_CHAIN_HMAC_SECRET not in rendered