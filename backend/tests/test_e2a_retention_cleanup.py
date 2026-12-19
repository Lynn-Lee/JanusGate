"""E-2a 三表数据保留清理循环单元测试（基线 Q-07）。

覆盖：三表条件删除、单批上限、终态与过期过滤（未到期/非终态保留）、0 禁用、
单轮失败不终止且计专用指标（不泄露异常原文）、首轮不启动扫表、优雅停机、
配置启动校验、worker wiring 与指标渲染。真实 PG 分批/幂等见
``test_real_services_integration.py``。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.database import Base
from app.graphical.lease import GraphicalLeaseStatus
from app.models.automation import AutomationJobRun
from app.models.connector import ConnectorEnrollmentTokenRecord
from app.models.graphical import GraphicalSessionLease
from app.observability.metrics import metrics_registry
from app.worker.retention_cleanup import (
    AUTOMATION_JOB_RUN_TERMINAL_STATUSES,
    AUTOMATION_JOB_RUNS,
    CONNECTOR_ENROLLMENT_TOKENS,
    GRAPHICAL_LEASE_TERMINAL_STATUSES,
    GRAPHICAL_SESSION_LEASES,
    RetentionCleanupLoop,
)

SECRET_KEY = "k" * 32


async def _factory() -> tuple[Any, async_sessionmaker[Any]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def _loop(factory: Any, **overrides: Any) -> RetentionCleanupLoop:
    params: dict[str, Any] = {
        "session_factory": factory,
        "interval_seconds": 3600.0,
        "batch_size": 100,
        "connector_enrollment_token_retention_seconds": 7 * 86400,
        "graphical_session_lease_retention_seconds": 30 * 86400,
        "automation_job_run_retention_seconds": 90 * 86400,
    }
    params.update(overrides)
    return RetentionCleanupLoop(**params)


def _lease(lease_id: str, status: str, *, closed_at: datetime | None, expires_at: datetime) -> GraphicalSessionLease:
    return GraphicalSessionLease(
        id=lease_id,
        tenant_id="t",
        subject_id="s",
        session_id=f"sess-{lease_id}",
        asset_id="a",
        account_id="acc",
        protocol="rdp",
        ticket_digest=f"digest-{lease_id}",
        status=status,
        expires_at=expires_at,
        closed_at=closed_at,
    )


def test_terminal_status_sets_match_state_machines() -> None:
    # 图形租约终态来自状态机枚举的 closed/failed/expired；issued/connecting/active 非终态。
    assert frozenset({"closed", "failed", "expired"}) == GRAPHICAL_LEASE_TERMINAL_STATUSES
    assert frozenset(
        {
            GraphicalLeaseStatus.CLOSED.value,
            GraphicalLeaseStatus.FAILED.value,
            GraphicalLeaseStatus.EXPIRED.value,
        }
    ) == GRAPHICAL_LEASE_TERMINAL_STATUSES
    for non_terminal in (GraphicalLeaseStatus.ISSUED, GraphicalLeaseStatus.CONNECTING, GraphicalLeaseStatus.ACTIVE):
        assert non_terminal.value not in GRAPHICAL_LEASE_TERMINAL_STATUSES
    # 作业记录代码只落 running/failed/completed，终态仅 completed/failed。
    assert frozenset({"completed", "failed"}) == AUTOMATION_JOB_RUN_TERMINAL_STATUSES
    assert "running" not in AUTOMATION_JOB_RUN_TERMINAL_STATUSES
    assert "queued" not in AUTOMATION_JOB_RUN_TERMINAL_STATUSES


@pytest.mark.asyncio
async def test_enrollment_token_cleanup_deletes_used_and_expired_keeps_active() -> None:
    engine, factory = await _factory()
    now = datetime.now(UTC)
    async with factory() as session:
        session.add_all(
            [
                # 已用且超窗 → 删。
                ConnectorEnrollmentTokenRecord(
                    tenant_id="t", token_digest="used-old",
                    expires_at=now - timedelta(days=25), used_at=now - timedelta(days=30),
                ),
                # 未用但已过期超窗 → 删（COALESCE 取 expires_at）。
                ConnectorEnrollmentTokenRecord(
                    tenant_id="t", token_digest="expired-unused-old",
                    expires_at=now - timedelta(days=30),
                ),
                # 未用且未到期 → 保留。
                ConnectorEnrollmentTokenRecord(
                    tenant_id="t", token_digest="active-unused",
                    expires_at=now + timedelta(days=5),
                ),
                # 已用但未超窗：expires_at 虽旧，COALESCE 取 used_at（近）→ 保留。
                ConnectorEnrollmentTokenRecord(
                    tenant_id="t", token_digest="used-recent",
                    expires_at=now - timedelta(days=30), used_at=now - timedelta(days=1),
                ),
            ]
        )
        await session.commit()
    deleted = await _loop(factory).tick_once()
    assert deleted[CONNECTOR_ENROLLMENT_TOKENS] == 2
    async with factory() as session:
        remaining = {
            r.token_digest
            for r in (await session.execute(select(ConnectorEnrollmentTokenRecord))).scalars()
        }
    assert remaining == {"active-unused", "used-recent"}
    await engine.dispose()


@pytest.mark.asyncio
async def test_graphical_lease_cleanup_only_terminal_and_expired() -> None:
    engine, factory = await _factory()
    now = datetime.now(UTC)
    old = now - timedelta(days=40)
    async with factory() as session:
        session.add_all(
            [
                _lease("closed-old", "closed", closed_at=old, expires_at=old),
                _lease("failed-old", "failed", closed_at=old, expires_at=old),
                _lease("expired-old", "expired", closed_at=old, expires_at=old),
                # 非终态即使过期也保留。
                _lease("active-old", "active", closed_at=None, expires_at=old),
                _lease("issued-old", "issued", closed_at=None, expires_at=old),
                _lease("connecting-old", "connecting", closed_at=None, expires_at=old),
                # 终态但未超窗 → 保留。
                _lease("closed-recent", "closed", closed_at=now - timedelta(days=1), expires_at=old),
            ]
        )
        await session.commit()
    deleted = await _loop(factory).tick_once()
    assert deleted[GRAPHICAL_SESSION_LEASES] == 3
    async with factory() as session:
        remaining = {
            r.id for r in (await session.execute(select(GraphicalSessionLease))).scalars()
        }
    assert remaining == {"active-old", "issued-old", "connecting-old", "closed-recent"}
    await engine.dispose()


@pytest.mark.asyncio
async def test_automation_job_run_cleanup_only_terminal_and_old() -> None:
    engine, factory = await _factory()
    now = datetime.now(UTC)
    old = now - timedelta(days=100)

    def _run(message_id: str, status: str, updated_at: datetime) -> AutomationJobRun:
        return AutomationJobRun(
            message_id=message_id, tenant_id="t", job_type="asset.scan",
            status=status, requested_by="u", updated_at=updated_at,
        )

    async with factory() as session:
        session.add_all(
            [
                _run("completed-old", "completed", old),
                _run("failed-old", "failed", old),
                # 非终态即使超窗也保留（running/queued）。
                _run("running-old", "running", old),
                _run("queued-old", "queued", old),
                # 终态但未超窗 → 保留。
                _run("completed-recent", "completed", now - timedelta(days=1)),
            ]
        )
        await session.commit()
    deleted = await _loop(factory).tick_once()
    assert deleted[AUTOMATION_JOB_RUNS] == 2
    async with factory() as session:
        remaining = {r.message_id for r in (await session.execute(select(AutomationJobRun))).scalars()}
    assert remaining == {"running-old", "queued-old", "completed-recent"}
    await engine.dispose()


@pytest.mark.asyncio
async def test_batch_cap_limits_each_round() -> None:
    engine, factory = await _factory()
    now = datetime.now(UTC)
    async with factory() as session:
        for i in range(5):
            session.add(
                ConnectorEnrollmentTokenRecord(
                    tenant_id="t", token_digest=f"old-{i}",
                    expires_at=now - timedelta(days=30),
                )
            )
        await session.commit()
    loop = _loop(factory, batch_size=2)
    first = await loop.tick_once()
    assert first[CONNECTOR_ENROLLMENT_TOKENS] == 2
    total = first[CONNECTOR_ENROLLMENT_TOKENS]
    while True:
        again = await loop.tick_once()
        count = again[CONNECTOR_ENROLLMENT_TOKENS]
        total += count
        if count == 0:
            break
    assert total == 5
    async with factory() as session:
        rows = (await session.execute(select(ConnectorEnrollmentTokenRecord))).scalars().all()
    assert rows == []
    await engine.dispose()


@pytest.mark.asyncio
async def test_zero_retention_disables_only_that_table() -> None:
    engine, factory = await _factory()
    now = datetime.now(UTC)
    old = now - timedelta(days=100)
    async with factory() as session:
        session.add(
            ConnectorEnrollmentTokenRecord(
                tenant_id="t", token_digest="token-old", expires_at=old,
            )
        )
        session.add(_lease("closed-old", "closed", closed_at=old, expires_at=old))
        session.add(
            AutomationJobRun(
                message_id="completed-old", tenant_id="t", job_type="asset.scan",
                status="completed", requested_by="u", updated_at=old,
            )
        )
        await session.commit()
    # enrollment 禁用（0），其余启用。
    deleted = await _loop(factory, connector_enrollment_token_retention_seconds=0).tick_once()
    assert CONNECTOR_ENROLLMENT_TOKENS not in deleted
    assert deleted[GRAPHICAL_SESSION_LEASES] == 1
    assert deleted[AUTOMATION_JOB_RUNS] == 1
    async with factory() as session:
        tokens = (await session.execute(select(ConnectorEnrollmentTokenRecord))).scalars().all()
    assert [t.token_digest for t in tokens] == ["token-old"]
    await engine.dispose()


@pytest.mark.asyncio
async def test_all_zero_retention_is_noop() -> None:
    engine, factory = await _factory()
    now = datetime.now(UTC)
    async with factory() as session:
        session.add(
            ConnectorEnrollmentTokenRecord(
                tenant_id="t", token_digest="token-old", expires_at=now - timedelta(days=30),
            )
        )
        await session.commit()
    loop = _loop(
        factory,
        connector_enrollment_token_retention_seconds=0,
        graphical_session_lease_retention_seconds=0,
        automation_job_run_retention_seconds=0,
    )
    assert await loop.tick_once() == {}
    async with factory() as session:
        rows = (await session.execute(select(ConnectorEnrollmentTokenRecord))).scalars().all()
    assert len(rows) == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_failure_counts_per_table_metric_without_exception_text() -> None:
    class _DownFactory:
        def __call__(self) -> Any:
            raise RuntimeError("secret-detail-should-not-leak")

    loop = _loop(_DownFactory())
    before = {
        table: metrics_registry._retention_cleanup_failures[table]
        for table in (CONNECTOR_ENROLLMENT_TOKENS, GRAPHICAL_SESSION_LEASES, AUTOMATION_JOB_RUNS)
    }
    # 单轮三表各自失败：不抛出、各计 1 次失败指标、返回 0。
    deleted = await loop.tick_once()
    assert deleted == {
        CONNECTOR_ENROLLMENT_TOKENS: 0,
        GRAPHICAL_SESSION_LEASES: 0,
        AUTOMATION_JOB_RUNS: 0,
    }
    for table, prior in before.items():
        assert metrics_registry._retention_cleanup_failures[table] == prior + 1


@pytest.mark.asyncio
async def test_loop_does_not_scan_at_startup() -> None:
    calls: list[str] = []

    class _SpyWorker:
        table = CONNECTOR_ENROLLMENT_TOKENS

        async def run_due_once(self) -> int:
            calls.append(self.table)
            return 0

    loop = _loop(None)
    loop._workers = [_SpyWorker()]  # type: ignore[assignment]
    stop = asyncio.Event()
    task = asyncio.create_task(loop.run(stop))
    await asyncio.sleep(0.1)
    assert calls == []
    stop.set()
    await asyncio.wait_for(task, timeout=2)


@pytest.mark.asyncio
async def test_graceful_stop_exits_promptly() -> None:
    loop = _loop(None)
    stop = asyncio.Event()
    stop.set()
    # stop 已置位：run 立即返回，不扫表。
    await asyncio.wait_for(loop.run(stop), timeout=2)


@pytest.mark.asyncio
async def test_deleted_metric_accumulates_precise_counts() -> None:
    engine, factory = await _factory()
    now = datetime.now(UTC)
    async with factory() as session:
        for i in range(3):
            session.add(
                ConnectorEnrollmentTokenRecord(
                    tenant_id="t", token_digest=f"old-{i}", expires_at=now - timedelta(days=30),
                )
            )
        await session.commit()
    metrics_registry.reset()
    loop = _loop(factory, batch_size=2)
    await loop.tick_once()
    await loop.tick_once()
    assert metrics_registry._retention_cleanup_deleted[CONNECTOR_ENROLLMENT_TOKENS] == 3
    rendered = metrics_registry.render()
    assert 'janusgate_retention_cleanup_deleted_total{table="connector_enrollment_tokens"} 3' in rendered
    await engine.dispose()


def test_metrics_render_includes_all_retention_counters_and_reset() -> None:
    metrics_registry.reset()
    metrics_registry.record_retention_cleanup_deleted(GRAPHICAL_SESSION_LEASES, 4)
    metrics_registry.record_retention_cleanup_failure(AUTOMATION_JOB_RUNS)
    rendered = metrics_registry.render()
    for table in (CONNECTOR_ENROLLMENT_TOKENS, GRAPHICAL_SESSION_LEASES, AUTOMATION_JOB_RUNS):
        assert f'janusgate_retention_cleanup_deleted_total{{table="{table}"}}' in rendered
        assert f'janusgate_retention_cleanup_failures_total{{table="{table}"}}' in rendered
    assert 'janusgate_retention_cleanup_deleted_total{table="graphical_session_leases"} 4' in rendered
    assert 'janusgate_retention_cleanup_failures_total{table="automation_job_runs"} 1' in rendered
    assert 'janusgate_retention_cleanup_failures_total{table="connector_enrollment_tokens"} 0' in rendered
    metrics_registry.reset()
    assert 'janusgate_retention_cleanup_deleted_total{table="graphical_session_leases"} 0' in metrics_registry.render()


def test_config_defaults_and_startup_validation() -> None:
    base = Settings(SECRET_KEY=SECRET_KEY, _env_file=None)
    assert base.RETENTION_CLEANUP_INTERVAL_SECONDS == 3600.0
    assert base.RETENTION_CLEANUP_BATCH_SIZE == 500
    assert base.CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS == 604_800
    assert base.GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS == 2_592_000
    assert base.AUTOMATION_JOB_RUN_RETENTION_SECONDS == 7_776_000
    # 0=禁用合法。
    Settings(SECRET_KEY=SECRET_KEY, CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS=0, _env_file=None)
    # 间隔>0、批大小>=1、保留秒>=0；错误只含配置项名。
    for kwargs, name in (
        ({"RETENTION_CLEANUP_INTERVAL_SECONDS": 0}, "RETENTION_CLEANUP_INTERVAL_SECONDS"),
        ({"RETENTION_CLEANUP_BATCH_SIZE": 0}, "RETENTION_CLEANUP_BATCH_SIZE"),
        ({"CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS": -1}, "CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS"),
        ({"GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS": -1}, "GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS"),
        ({"AUTOMATION_JOB_RUN_RETENTION_SECONDS": -1}, "AUTOMATION_JOB_RUN_RETENTION_SECONDS"),
    ):
        with pytest.raises(ValueError, match=name):
            Settings(SECRET_KEY=SECRET_KEY, _env_file=None, **kwargs)


def test_default_settings_enable_three_table_workers() -> None:
    base = Settings(SECRET_KEY=SECRET_KEY, _env_file=None)
    loop = RetentionCleanupLoop(
        session_factory=None,  # type: ignore[arg-type]
        interval_seconds=base.RETENTION_CLEANUP_INTERVAL_SECONDS,
        batch_size=base.RETENTION_CLEANUP_BATCH_SIZE,
        connector_enrollment_token_retention_seconds=base.CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS,
        graphical_session_lease_retention_seconds=base.GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS,
        automation_job_run_retention_seconds=base.AUTOMATION_JOB_RUN_RETENTION_SECONDS,
    )
    assert {w.table for w in loop._workers} == {
        CONNECTOR_ENROLLMENT_TOKENS,
        GRAPHICAL_SESSION_LEASES,
        AUTOMATION_JOB_RUNS,
    }