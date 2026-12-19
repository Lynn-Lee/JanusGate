"""worker 进程内的三表数据保留清理循环（E-2a，基线 Q-07）。

沿用 C-8 ``audit_key_cleanup.py`` 模式：周期运行、单批上限、**首轮等待一个间隔不在
启动时扫表**、多副本幂等（条件删除天然幂等，不另加单例锁）、单轮异常只记异常类名并
计专用指标且不终止循环、随 worker 优雅停机。清理三张表：

- ``connector_enrollment_tokens``：已用/已过期 token，按
  ``COALESCE(used_at, expires_at) < cutoff``（关闭 C-6 遗留「过期/已用 token 定时清理未做」）。
- ``graphical_session_leases``：仅终态（closed/failed/expired）且
  ``COALESCE(closed_at, expires_at) < cutoff`` 的租约；绝不删 issued/connecting/active。
- ``automation_job_runs``：仅终态（completed/failed）且 ``updated_at < cutoff`` 的行；
  绝不删 running/queued 等非终态。

每表独立保留窗口（秒），``0`` 表示禁用该表清理。``audit_events``/``audit_chain_anchors``
不在清理范围——删行会破坏 hash chain 连续性与锚定校验，保留靠外部归档/WORM，见
``docs/site/runbooks.md``「数据保留与容量（E-2a）」。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.functions import coalesce

from app.core.database import Base
from app.graphical.lease import GraphicalLeaseStatus
from app.models.automation import AutomationJobRun
from app.models.connector import ConnectorEnrollmentTokenRecord
from app.models.graphical import GraphicalSessionLease
from app.observability.metrics import metrics_registry

logger = logging.getLogger(__name__)

CONNECTOR_ENROLLMENT_TOKENS = "connector_enrollment_tokens"
GRAPHICAL_SESSION_LEASES = "graphical_session_leases"
AUTOMATION_JOB_RUNS = "automation_job_runs"

# 终态集合按各自状态机核实固定（见 app/graphical/lease.py 与作业服务）。
# 图形租约：close/fail/claim 过期分别落 closed/failed/expired，三者均写 closed_at。
GRAPHICAL_LEASE_TERMINAL_STATUSES = frozenset(
    {
        GraphicalLeaseStatus.CLOSED.value,
        GraphicalLeaseStatus.FAILED.value,
        GraphicalLeaseStatus.EXPIRED.value,
    }
)
# 作业记录：代码只把 running/failed/completed 落库，终态仅 completed/failed；
# queued 只是 API 响应/历史遗留值，与 running 一样属非终态，绝不删除。
AUTOMATION_JOB_RUN_TERMINAL_STATUSES = frozenset({"completed", "failed"})


def _enrollment_token_condition(cutoff: datetime) -> ColumnElement[bool]:
    return coalesce(
        ConnectorEnrollmentTokenRecord.used_at, ConnectorEnrollmentTokenRecord.expires_at
    ) < cutoff


def _graphical_lease_condition(cutoff: datetime) -> ColumnElement[bool]:
    return and_(
        GraphicalSessionLease.status.in_(GRAPHICAL_LEASE_TERMINAL_STATUSES),
        coalesce(GraphicalSessionLease.closed_at, GraphicalSessionLease.expires_at) < cutoff,
    )


def _automation_job_run_condition(cutoff: datetime) -> ColumnElement[bool]:
    return and_(
        AutomationJobRun.status.in_(AUTOMATION_JOB_RUN_TERMINAL_STATUSES),
        AutomationJobRun.updated_at < cutoff,
    )


class _TableCleanupWorker:
    """按保留窗口分批删除单表满足条件的行。每次最多删 ``batch_size`` 行。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        table: str,
        model: type[Base],
        pk: InstrumentedAttribute[Any],
        condition: Callable[[datetime], ColumnElement[bool]],
        retention_seconds: int,
        batch_size: int,
    ) -> None:
        self.table = table
        self._session_factory = session_factory
        self._model = model
        self._pk = pk
        self._condition = condition
        self._retention_seconds = retention_seconds
        self._batch_size = batch_size

    async def run_due_once(self) -> int:
        """删除一批早于截止时间的行，返回删除条数。无满足条件的行时返回 0。"""

        cutoff = datetime.now(UTC) - timedelta(seconds=self._retention_seconds)
        async with self._session_factory() as session:
            ids = list(
                (
                    await session.execute(
                        select(self._pk)
                        .where(self._condition(cutoff))
                        .order_by(self._pk)
                        .limit(self._batch_size)
                    )
                )
                .scalars()
                .all()
            )
            if not ids:
                return 0
            await session.execute(delete(self._model).where(self._pk.in_(ids)))
            await session.commit()
            return len(ids)


class RetentionCleanupLoop:
    """周期清理三表直到 ``stop`` 被置位或任务被取消。首轮等待一个间隔，不在启动时扫表。

    每表独立 try/except：单表失败只记异常类名并计该表失败指标，不影响其它表与消费主循环。
    保留窗口为 ``0`` 的表不创建清理器（禁用）。多副本同时清理幂等无害，不加单例锁。
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        interval_seconds: float,
        batch_size: int,
        connector_enrollment_token_retention_seconds: int,
        graphical_session_lease_retention_seconds: int,
        automation_job_run_retention_seconds: int,
    ) -> None:
        self._interval_seconds = interval_seconds
        self._workers: list[_TableCleanupWorker] = []
        if connector_enrollment_token_retention_seconds > 0:
            self._workers.append(
                _TableCleanupWorker(
                    session_factory=session_factory,
                    table=CONNECTOR_ENROLLMENT_TOKENS,
                    model=ConnectorEnrollmentTokenRecord,
                    pk=ConnectorEnrollmentTokenRecord.id,
                    condition=_enrollment_token_condition,
                    retention_seconds=connector_enrollment_token_retention_seconds,
                    batch_size=batch_size,
                )
            )
        if graphical_session_lease_retention_seconds > 0:
            self._workers.append(
                _TableCleanupWorker(
                    session_factory=session_factory,
                    table=GRAPHICAL_SESSION_LEASES,
                    model=GraphicalSessionLease,
                    pk=GraphicalSessionLease.id,
                    condition=_graphical_lease_condition,
                    retention_seconds=graphical_session_lease_retention_seconds,
                    batch_size=batch_size,
                )
            )
        if automation_job_run_retention_seconds > 0:
            self._workers.append(
                _TableCleanupWorker(
                    session_factory=session_factory,
                    table=AUTOMATION_JOB_RUNS,
                    model=AutomationJobRun,
                    pk=AutomationJobRun.message_id,
                    condition=_automation_job_run_condition,
                    retention_seconds=automation_job_run_retention_seconds,
                    batch_size=batch_size,
                )
            )

    async def tick_once(self) -> dict[str, int]:
        """清理各启用表一批；单表异常只记类名并计指标，返回各表删除条数，不抛出。"""

        deleted: dict[str, int] = {}
        for worker in self._workers:
            try:
                count = await worker.run_due_once()
            except Exception as exc:
                logger.error(
                    "retention cleanup failed table=%s (%s)", worker.table, type(exc).__name__
                )
                metrics_registry.record_retention_cleanup_failure(worker.table)
                deleted[worker.table] = 0
                continue
            if count:
                metrics_registry.record_retention_cleanup_deleted(worker.table, count)
                logger.info("retention cleanup table=%s deleted=%s", worker.table, count)
            deleted[worker.table] = count
        return deleted

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self._interval_seconds)
            if stop.is_set():
                return
            await self.tick_once()
