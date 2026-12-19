"""worker 进程内的 ``automation_job_audit_keys`` 保留窗口清理循环（C-8 第 22 条）。

终态作业审计去重键随作业累积。本循环按可配置保留窗口周期性分批删除 ``created_at``
早于截止的行，单批有上限；**不在 worker 启动时扫表**（首轮等待一个间隔后才清理）。
删除是幂等的，多副本同时清理无害，故不另加单例锁。删除失败只记异常类名并计专用
指标 ``janusgate_automation_audit_key_cleanup_failures_total``，不终止循环、不影响
消费主循环。停机经 ``stop`` 事件优雅退出。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.automation import AutomationJobAuditKey
from app.observability.metrics import metrics_registry

logger = logging.getLogger(__name__)


class AuditKeyCleanupWorker:
    """按保留窗口分批删除去重键。每次最多删 ``batch_size`` 行。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        retention_seconds: int,
        batch_size: int,
    ) -> None:
        self._session_factory = session_factory
        self._retention_seconds = retention_seconds
        self._batch_size = batch_size

    async def run_due_once(self) -> int:
        """删除一批早于截止时间的行，返回删除条数。无过期行时返回 0。"""

        cutoff = datetime.now(UTC) - timedelta(seconds=self._retention_seconds)
        async with self._session_factory() as session:
            ids = list(
                (
                    await session.execute(
                        select(AutomationJobAuditKey.id)
                        .where(AutomationJobAuditKey.created_at < cutoff)
                        .order_by(AutomationJobAuditKey.id)
                        .limit(self._batch_size)
                    )
                )
                .scalars()
                .all()
            )
            if not ids:
                return 0
            await session.execute(
                delete(AutomationJobAuditKey).where(AutomationJobAuditKey.id.in_(ids))
            )
            await session.commit()
            return len(ids)


class AuditKeyCleanupLoop:
    """周期清理直到 ``stop`` 被置位或任务被取消。首轮等待一个间隔，不在启动时扫表。"""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        interval_seconds: float,
        retention_seconds: int,
        batch_size: int,
    ) -> None:
        self._interval_seconds = interval_seconds
        self._worker = AuditKeyCleanupWorker(
            session_factory=session_factory,
            retention_seconds=retention_seconds,
            batch_size=batch_size,
        )

    async def tick_once(self) -> int:
        """清理一批；异常只记类名并计指标，返回 0，不抛出。"""

        try:
            return await self._worker.run_due_once()
        except Exception as exc:
            logger.error("automation audit key cleanup failed (%s)", type(exc).__name__)
            metrics_registry.record_automation_audit_key_cleanup_failure()
            return 0

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self._interval_seconds)
            if stop.is_set():
                return
            deleted = await self.tick_once()
            if deleted:
                logger.info("automation audit keys cleaned=%s", deleted)