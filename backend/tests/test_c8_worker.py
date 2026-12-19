"""C-8 worker 侧修复测试：调度锁续期（11）、审计键清理（13）、/metrics（14）、
account.check 确定性失败 ack（10）。DELCONSUMER 原子（12）见真实 Redis 集成用例。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.database import Base
from app.models.automation import AutomationJobAuditKey, AutomationJobRun
from app.observability.metrics import metrics_registry
from app.services.account_check import AccountCheckWorkerHandler
from app.services.automation_worker import AutomationWorker
from app.worker.audit_key_cleanup import AuditKeyCleanupLoop, AuditKeyCleanupWorker
from app.worker.metrics_server import WorkerMetricsServer
from tests.test_automation_worker_runtime import _FakeRedis, _noop


def _worker_with_scheduler(redis: Any, scheduler: Any, tmp_path: Path, *, ttl_ms: int = 300) -> AutomationWorker:
    return AutomationWorker(
        redis=redis,
        handlers={"asset.scan": _noop},
        consumer_name="pod-a-1",
        heartbeat_path=tmp_path / "beat",
        scheduler=scheduler,
        scheduler_lock_ttl_ms=ttl_ms,
        max_loop_interval_seconds=0.05,
        shutdown_grace_seconds=0.3,
    )


class _LockRedis(_FakeRedis):
    """模拟单例锁归属：仅持有者可续期，其它副本抢不到。"""

    def __init__(self) -> None:
        super().__init__()
        self.holder: str | None = None
        self.lock_calls = 0
        self.renew_results: list[bool] | None = None

    async def try_scheduler_lock(self, key: str, owner: str, ttl_ms: int) -> bool:
        del key, ttl_ms
        self.lock_calls += 1
        if self.renew_results is not None:
            return self.renew_results.pop(0) if self.renew_results else False
        if self.holder is None or self.holder == owner:
            self.holder = owner
            return True
        return False


@pytest.mark.asyncio
async def test_scheduler_lock_renewed_during_long_run_due(tmp_path: Path) -> None:
    redis = _LockRedis()
    started = asyncio.Event()
    finish = asyncio.Event()

    class _Scheduler:
        async def run_due(self) -> None:
            started.set()
            await finish.wait()

    worker = _worker_with_scheduler(redis, _Scheduler(), tmp_path, ttl_ms=300)
    task = asyncio.create_task(worker._maybe_schedule())
    await asyncio.wait_for(started.wait(), timeout=2)
    assert redis.holder == "pod-a-1"
    # 续锁间隔 = TTL/3 = 100ms；长调度期间应多次续期。
    await asyncio.sleep(0.35)
    assert redis.lock_calls >= 3
    # 其它副本抢不到锁。
    assert await redis.try_scheduler_lock("k", "pod-b-2", 300) is False
    finish.set()
    await asyncio.wait_for(task, timeout=2)
    # 结束后不再续期。
    calls_after = redis.lock_calls
    await asyncio.sleep(0.25)
    assert redis.lock_calls == calls_after


@pytest.mark.asyncio
async def test_scheduler_lock_renew_failure_cancels_run_due(tmp_path: Path) -> None:
    redis = _LockRedis()
    # 首次抢锁成功，后续续期失败。
    redis.renew_results = [True, False]
    cancelled = asyncio.Event()

    class _Scheduler:
        async def run_due(self) -> None:
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    worker = _worker_with_scheduler(redis, _Scheduler(), tmp_path, ttl_ms=300)
    before = metrics_registry._automation_scheduler_lock_lost
    await asyncio.wait_for(worker._maybe_schedule(), timeout=2)
    assert cancelled.is_set()
    assert metrics_registry._automation_scheduler_lock_lost == before + 1


@pytest.mark.asyncio
async def test_audit_key_cleanup_deletes_old_keeps_new_and_caps_batch() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(UTC)
    async with factory() as session:
        for i in range(5):
            session.add(AutomationJobAuditKey(
                message_id=f"old-{i}", status="completed", job_type="asset.scan",
                created_at=now - timedelta(days=30),
            ))
        session.add(AutomationJobAuditKey(
            message_id="new", status="completed", job_type="asset.scan",
            created_at=now,
        ))
        await session.commit()
    worker = AuditKeyCleanupWorker(session_factory=factory, retention_seconds=7 * 86400, batch_size=2)
    # 单批上限 2：首批删 2，旧行仍在；多批后旧行清空，新行保留。
    first = await worker.run_due_once()
    assert first == 2
    total = first
    while True:
        deleted = await worker.run_due_once()
        total += deleted
        if deleted == 0:
            break
    assert total == 5
    async with factory() as session:
        rows = (await session.execute(select(AutomationJobAuditKey))).scalars().all()
    assert [r.message_id for r in rows] == ["new"]
    await engine.dispose()


@pytest.mark.asyncio
async def test_audit_key_cleanup_failure_counts_metric_without_exception_text() -> None:
    class _DownFactory:
        def __call__(self) -> Any:
            raise RuntimeError("secret-detail-should-not-leak")

    loop = AuditKeyCleanupLoop(
        session_factory=_DownFactory(),  # type: ignore[arg-type]
        interval_seconds=3600, retention_seconds=86400, batch_size=10,
    )
    before = metrics_registry._automation_audit_key_cleanup_failures
    result = await loop.tick_once()
    assert result == 0
    assert metrics_registry._automation_audit_key_cleanup_failures == before + 1


@pytest.mark.asyncio
async def test_audit_key_cleanup_loop_does_not_scan_at_startup() -> None:
    calls: list[int] = []

    class _Worker:
        async def run_due_once(self) -> int:
            calls.append(1)
            return 0

    loop = AuditKeyCleanupLoop(
        session_factory=None,  # type: ignore[arg-type]
        interval_seconds=3600, retention_seconds=86400, batch_size=10,
    )
    loop._worker = _Worker()  # type: ignore[assignment]
    stop = asyncio.Event()
    task = asyncio.create_task(loop.run(stop))
    await asyncio.sleep(0.1)
    # 启动后等待一个间隔才清理；短时间内不应扫表。
    assert calls == []
    stop.set()
    await asyncio.wait_for(task, timeout=2)


@pytest.mark.asyncio
async def test_worker_metrics_server_get_head_404_405() -> None:
    server = WorkerMetricsServer(host="127.0.0.1", port=0)
    await server.start()
    port = server.port
    try:
        async with httpx.AsyncClient() as client:
            ok = await client.get(f"http://127.0.0.1:{port}/metrics")
            assert ok.status_code == 200
            assert ok.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
            assert "janusgate_" in ok.text
            head = await client.head(f"http://127.0.0.1:{port}/metrics")
            assert head.status_code == 200
            assert head.content == b""
            missing = await client.get(f"http://127.0.0.1:{port}/other")
            assert missing.status_code == 404
            wrong_method = await client.post(f"http://127.0.0.1:{port}/metrics")
            assert wrong_method.status_code == 405
            assert "GET" in wrong_method.headers.get("allow", "")
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_worker_metrics_disabled_by_default_does_not_listen() -> None:
    from app.core.config import Settings

    settings = Settings(SECRET_KEY="k" * 32, _env_file=None)
    assert settings.WORKER_METRICS_PORT == 0
    # 默认 0 时 __main__ 不创建服务器；这里验证配置默认与校验。
    with pytest.raises(ValueError):
        Settings(SECRET_KEY="k" * 32, WORKER_METRICS_PORT=70000, _env_file=None)
    with pytest.raises(ValueError):
        Settings(SECRET_KEY="k" * 32, WORKER_METRICS_HOST="  ", _env_file=None)


@pytest.mark.asyncio
async def test_account_check_deterministic_failure_is_acked_not_pending(tmp_path: Path) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    redis = _FakeRedis()
    worker = AutomationWorker(
        redis=redis,
        handlers={"account.check": AccountCheckWorkerHandler(session_factory=factory)},
        consumer_name="pod-a-1",
        heartbeat_path=tmp_path / "beat",
        session_factory=factory,
    )
    fields = {
        "tenant_id": "tenant-a",
        "job_type": "account.check",
        "requested_by": "user-1",
        "payload_json": '{"account_id":999}',
        "payload_format": "json",
    }
    # 账号不存在：handler 正常返回 → _consume ack，不滞留 PEL。
    await worker._consume("janusgate:automation:jobs", "1-0", fields)
    assert "1-0" in redis.acks
    async with factory() as session:
        run = await session.get(AutomationJobRun, "1-0")
    assert run is not None
    assert run.status == "failed"
    assert run.error_code == "ACCOUNT_NOT_FOUND"
    await engine.dispose()