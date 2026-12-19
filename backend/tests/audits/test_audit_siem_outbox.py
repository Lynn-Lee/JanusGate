"""C-3 回归：SIEM 投递 outbox 解耦（S-04 锁内外部投递剩余项）。

create_event 在写事务内只落库 pending/not_configured，绝不触发 deliver；
投递只由 worker 异步完成：成功 delivered、失败稳定码+重试、超限死信、
未配置空操作、单例锁、单轮异常不终止循环、停机优雅退出、hash 链不被改写。
"""
from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.api.audits.chain_verification import verify_tenant_chain
from app.api.audits.schemas import AuditEvent, AuditEventCreate, SiemDeliveryStatus
from app.api.audits.service import SiemDeliveryClient, SiemDeliveryError, audit_service
from app.models.audit import AuditEventModel
from app.services.audit_siem_delivery_worker import AuditSiemDeliveryWorker
from app.worker.audit_siem import AUDIT_SIEM_SCHEDULER_LOCK_KEY, AuditSiemDeliveryLoop
from app.worker.redis_stream import RedisStreamAdapter


def _actor() -> dict[str, Any]:
    return {"id": "user-1", "username": "alice", "tenant_id": "tenant-a"}


async def _create() -> AuditEvent:
    return await audit_service.create_event(
        AuditEventCreate(
            event_type="session.started",
            action="start_session",
            resource_type="asset",
            resource_id="asset-1",
        ),
        _actor(),
    )


class _SuccessClient:
    is_configured = True

    def __init__(self) -> None:
        self.delivered: list[AuditEvent] = []

    async def deliver(self, event: AuditEvent) -> None:
        self.delivered.append(event)


class _FailingClient:
    is_configured = True

    def __init__(self) -> None:
        self.calls = 0

    async def deliver(self, event: AuditEvent) -> None:
        self.calls += 1
        raise SiemDeliveryError("SIEM_DELIVERY_FAILED")


def _worker(client: Any, **kwargs: Any) -> AuditSiemDeliveryWorker:
    return AuditSiemDeliveryWorker(
        session_factory=audit_service._session_factory,
        siem_client=client,
        **kwargs,
    )


async def test_create_event_never_calls_deliver_even_when_configured(audit_db) -> None:
    class ExplodingClient:
        is_configured = True

        async def deliver(self, event: AuditEvent) -> None:
            raise AssertionError("create_event 不得在写事务内触发外部投递")

    original = audit_service._siem_client
    audit_service._siem_client = ExplodingClient()
    try:
        event = await _create()
    finally:
        audit_service._siem_client = original
    assert event.siem_delivery_status is SiemDeliveryStatus.pending
    assert event.siem_delivery_attempts == 0
    assert event.siem_delivery_error is None
    assert event.siem_next_retry_at is None


async def test_unconfigured_stub_marks_not_configured_and_worker_noops(audit_db) -> None:
    event = await _create()
    assert event.siem_delivery_status is SiemDeliveryStatus.not_configured
    result = await _worker(SiemDeliveryClient()).run_due_once()
    assert result.processed == 0
    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
    assert model is not None
    assert model.siem_delivery_status == "not_configured"
    assert model.siem_delivery_attempts == 0


async def test_worker_delivers_pending_and_keeps_hash_chain(audit_db) -> None:
    client = _SuccessClient()
    original = audit_service._siem_client
    audit_service._siem_client = client
    try:
        event = await _create()
    finally:
        audit_service._siem_client = original
    result = await _worker(client).run_due_once()
    assert (result.processed, result.delivered) == (1, 1)
    assert [item.id for item in client.delivered] == [event.id]
    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
        report = await verify_tenant_chain(db, tenant_id="tenant-a")
    assert model is not None
    assert model.siem_delivery_status == "delivered"
    assert model.siem_delivery_attempts == 1
    assert model.siem_delivery_error is None
    assert model.siem_next_retry_at is None
    # 投递状态更新不得改写链字段。
    assert model.event_hash == event.event_hash
    assert model.previous_event_hash == event.previous_event_hash
    assert model.sequence_number == event.sequence_number
    assert model.hash_algorithm == event.hash_algorithm
    assert report.ok, report.issues


async def test_worker_failure_retries_then_dead_letters(audit_db) -> None:
    client = _FailingClient()
    original = audit_service._siem_client
    audit_service._siem_client = client
    try:
        event = await _create()
    finally:
        audit_service._siem_client = original
    worker = _worker(client, max_attempts=2, retry_delay=timedelta(seconds=60))
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)

    first = await worker.run_due_once(now=now)
    assert (first.failed, first.dead_lettered) == (1, 0)
    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
    assert model is not None
    assert model.siem_delivery_status == "failed"
    assert model.siem_delivery_error == "SIEM_DELIVERY_FAILED"
    assert model.siem_delivery_attempts == 1
    assert model.siem_next_retry_at is not None

    # 未到重试时间：不领取。
    early = await worker.run_due_once(now=now + timedelta(seconds=30))
    assert early.processed == 0
    # 到期重试仍失败 → 死信，不再写重试时间。
    second = await worker.run_due_once(now=now + timedelta(seconds=61))
    assert (second.failed, second.dead_lettered) == (0, 1)
    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
    assert model is not None
    assert model.siem_delivery_status == "dead_letter"
    assert model.siem_delivery_attempts == 2
    assert model.siem_next_retry_at is None
    third = await worker.run_due_once(now=now + timedelta(days=1))
    assert third.processed == 0
    assert client.calls == 2


async def test_worker_timeout_marks_failed_with_class_name(audit_db) -> None:
    class SlowClient:
        is_configured = True

        async def deliver(self, event: AuditEvent) -> None:
            await asyncio.sleep(0.5)

    original = audit_service._siem_client
    audit_service._siem_client = SlowClient()
    try:
        event = await _create()
    finally:
        audit_service._siem_client = original
    result = await _worker(SlowClient(), timeout_seconds=0.05).run_due_once()
    assert result.failed == 1
    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
    assert model is not None
    assert model.siem_delivery_status == "failed"
    assert model.siem_delivery_error == "TimeoutError"


async def test_worker_batch_limit_and_not_configured_never_claimed(audit_db) -> None:
    client = _SuccessClient()
    original = audit_service._siem_client
    audit_service._siem_client = client
    try:
        for _ in range(3):
            await _create()
    finally:
        audit_service._siem_client = original
    # 把一条改成 not_configured：永不被领取。
    async with audit_db() as db:
        models = (await db.execute(select(AuditEventModel))).scalars().all()
        models[0].siem_delivery_status = "not_configured"
        await db.commit()
    worker = _worker(client, batch_size=1)
    first = await worker.run_due_once()
    assert first.processed == 1
    second = await worker.run_due_once()
    assert second.processed == 1
    third = await worker.run_due_once()
    assert third.processed == 0
    assert len(client.delivered) == 2


class _LockRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(
        self, key: str, value: str, *, nx: bool = False, px: int | None = None
    ) -> bool | None:
        del px
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    async def eval(self, script: str, numkeys: int, key: str, owner: str, ttl: str) -> int:
        del script, numkeys, ttl
        if self.values.get(key) == owner:
            return 1
        return 0


async def test_loop_requires_singleton_lock(audit_db) -> None:
    client = _SuccessClient()
    original = audit_service._siem_client
    audit_service._siem_client = client
    try:
        await _create()
    finally:
        audit_service._siem_client = original
    redis = _LockRedis()
    # 别的副本先持锁。
    await redis.set(AUDIT_SIEM_SCHEDULER_LOCK_KEY, "other-replica", nx=True)
    loop = AuditSiemDeliveryLoop(
        redis=RedisStreamAdapter(redis),
        session_factory=audit_service._session_factory,
        consumer_name="replica-1",
        siem_client=client,
    )
    assert await loop.tick_once() is None
    assert client.delivered == []
    # 释放后本副本持锁投递。
    redis.values.clear()
    result = await loop.tick_once()
    assert result is not None
    assert result.delivered == 1


async def test_loop_tick_exception_returns_none_without_raising(audit_db) -> None:
    class BrokenFactory:
        def __call__(self) -> Any:
            raise RuntimeError("db down")

    loop = AuditSiemDeliveryLoop(
        redis=RedisStreamAdapter(_LockRedis()),
        session_factory=BrokenFactory(),
        consumer_name="replica-1",
        siem_client=_SuccessClient(),
    )
    assert await loop.tick_once() is None


async def test_loop_run_stops_gracefully_on_stop_event(audit_db) -> None:
    loop = AuditSiemDeliveryLoop(
        redis=RedisStreamAdapter(_LockRedis()),
        session_factory=audit_service._session_factory,
        consumer_name="replica-1",
        siem_client=SiemDeliveryClient(),
        interval_seconds=0.05,
    )
    stop = asyncio.Event()
    task = asyncio.create_task(loop.run(stop))
    await asyncio.sleep(0.1)
    assert not task.done()
    stop.set()
    await asyncio.wait_for(task, timeout=2)


async def test_loop_run_cancel_is_graceful(audit_db) -> None:
    loop = AuditSiemDeliveryLoop(
        redis=RedisStreamAdapter(_LockRedis()),
        session_factory=audit_service._session_factory,
        consumer_name="replica-1",
        siem_client=SiemDeliveryClient(),
        interval_seconds=30,
    )
    task = asyncio.create_task(loop.run(asyncio.Event()))
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert task.cancelled()


def test_worker_main_wires_audit_siem_loop_with_independent_stop() -> None:
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[2] / "app/worker/__main__.py"
    ).read_text(encoding="utf-8")
    assert "AuditSiemDeliveryLoop" in source
    assert "settings.AUDIT_SIEM_DELIVERY_ENABLED" in source
    assert "audit_siem_stop.set()" in source
    assert "audit_siem_task.cancel()" in source


# ── C-5：短事务 claim → 事务外投递 → 短事务更新（审核 P2-1 修复）──


async def test_worker_claim_commits_before_delivery_without_open_transaction(audit_db) -> None:
    """外呼发生时 claim 事务已提交：无未结束事务，尝试次数与可见性窗口已落库。"""
    from sqlalchemy.ext.asyncio import AsyncSession

    live_sessions: list[AsyncSession] = []
    base_factory = audit_service._session_factory

    def tracking_factory():
        session = base_factory()
        live_sessions.append(session)
        return session

    observed: dict[str, Any] = {}

    class ObservingClient:
        is_configured = True

        async def deliver(self, event: AuditEvent) -> None:
            # 投递期间 worker 不得持有任何打开的事务（行锁已随 claim commit 释放）。
            assert live_sessions, "worker 应已经过 claim 会话"
            assert all(not session.in_transaction() for session in live_sessions)
            async with audit_db() as db:
                model = await db.get(AuditEventModel, event.id)
            assert model is not None
            observed["attempts"] = model.siem_delivery_attempts
            observed["status"] = model.siem_delivery_status
            observed["retry_at"] = model.siem_next_retry_at

    original = audit_service._siem_client
    audit_service._siem_client = ObservingClient()
    try:
        event = await _create()
    finally:
        audit_service._siem_client = original
    result = await AuditSiemDeliveryWorker(
        session_factory=tracking_factory, siem_client=ObservingClient()
    ).run_due_once()
    assert (result.processed, result.delivered) == (1, 1)
    # claim 阶段已提交：尝试次数前进、状态仍 pending、可见性窗口推后。
    assert observed["attempts"] == 1
    assert observed["status"] == "pending"
    assert observed["retry_at"] is not None
    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
    assert model is not None
    assert model.siem_delivery_status == "delivered"
    assert model.siem_delivery_attempts == 1
    assert model.siem_next_retry_at is None


async def test_worker_slow_delivery_does_not_block_same_tenant_append(audit_db) -> None:
    """慢外呼期间同租户新事件追加不被阻塞（事务外投递）。"""
    delivery_started = asyncio.Event()
    release = asyncio.Event()

    class SlowClient:
        is_configured = True

        async def deliver(self, event: AuditEvent) -> None:
            delivery_started.set()
            await release.wait()

    original = audit_service._siem_client
    audit_service._siem_client = SlowClient()
    try:
        first = await _create()
        worker_task = asyncio.create_task(
            _worker(SlowClient(), timeout_seconds=10).run_due_once()
        )
        try:
            await asyncio.wait_for(delivery_started.wait(), timeout=2)
            # 外呼仍在途：同租户追加必须在外呼结束前完成。
            second = await asyncio.wait_for(_create(), timeout=2)
            assert second.sequence_number == first.sequence_number + 1
            assert second.siem_delivery_status is SiemDeliveryStatus.pending
        finally:
            release.set()
        result = await asyncio.wait_for(worker_task, timeout=2)
    finally:
        audit_service._siem_client = original
    assert result.delivered == 1
    async with audit_db() as db:
        report = await verify_tenant_chain(db, tenant_id="tenant-a")
    assert report.ok, report.issues


async def test_worker_visibility_window_prevents_reclaim_during_delivery(audit_db) -> None:
    """claim 写入可见性窗口：在途行不会被另一轮 tick 重复领取。"""
    delivery_started = asyncio.Event()
    release = asyncio.Event()

    class SlowClient:
        is_configured = True

        def __init__(self) -> None:
            self.calls = 0

        async def deliver(self, event: AuditEvent) -> None:
            self.calls += 1
            delivery_started.set()
            await release.wait()

    client = SlowClient()
    original = audit_service._siem_client
    audit_service._siem_client = client
    try:
        await _create()
    finally:
        audit_service._siem_client = original
    worker_task = asyncio.create_task(_worker(client, timeout_seconds=10).run_due_once())
    try:
        await asyncio.wait_for(delivery_started.wait(), timeout=2)
        # 在途期间另一轮（如锁过期后的其它副本）不得重复领取同一行。
        second = await _worker(client, timeout_seconds=10).run_due_once()
        assert second.processed == 0
    finally:
        release.set()
    result = await asyncio.wait_for(worker_task, timeout=2)
    assert result.delivered == 1
    assert client.calls == 1


async def test_worker_claim_dead_letters_exhausted_crash_residue(audit_db) -> None:
    """崩溃残留：尝试预算已耗尽的 pending 行在 claim 阶段直接死信，不再外呼。"""

    class ExplodingClient:
        is_configured = True

        async def deliver(self, event: AuditEvent) -> None:
            raise AssertionError("尝试预算耗尽的行不得再外呼")

    client = _SuccessClient()
    original = audit_service._siem_client
    audit_service._siem_client = client
    try:
        event = await _create()
    finally:
        audit_service._siem_client = original
    # 模拟上次 claim 已提交尝试次数、但投递/写回前进程崩溃。
    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
        assert model is not None
        model.siem_delivery_attempts = 2
        await db.commit()
    result = await _worker(ExplodingClient(), max_attempts=2).run_due_once()
    assert (result.processed, result.delivered, result.dead_lettered) == (1, 0, 1)
    async with audit_db() as db:
        model = await db.get(AuditEventModel, event.id)
    assert model is not None
    assert model.siem_delivery_status == "dead_letter"
    assert model.siem_next_retry_at is None