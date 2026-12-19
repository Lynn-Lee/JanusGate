"""worker 进程内的 SIEM 投递 outbox 定时循环（C-3，C-5 修复持锁外呼）。

与自动化消费循环、通知投递循环并行：独立 Redis 单例锁、独立间隔。审计写入
（``AuditService.create_event``）在写事务内只落库 ``pending`` 事件，不做外部
调用；本循环持锁后异步领取投递。worker 按「短事务 claim+commit → 事务外投递 →
短事务更新」三段处理（C-5，审核 P2-1 修复）：claim 递增尝试次数并写可见性窗口
后立即提交释放行锁，外部投递期间不持有数据库行/表锁，同租户新事件追加
（``latest_for_update``）不会被慢外呼阻塞；更新只写 ``siem_delivery_*`` 列。
投递是 at-least-once：claim 已提交尝试次数，投递后、更新提交前进程退出时事件
保持 pending/failed，可见性窗口到期后重投（接收方按事件 id 去重）；系统性崩溃
也会推进尝试次数，预算耗尽的行在 claim 阶段直接进 dead_letter，不再无限重投。
单轮异常只记异常类名，不终止循环。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.audits.service import SiemDeliveryClient
from app.services.audit_siem_delivery_worker import (
    AuditSiemDeliveryWorker,
    AuditSiemDeliveryWorkerResult,
)
from app.worker.redis_stream import RedisStreamAdapter

logger = logging.getLogger(__name__)

AUDIT_SIEM_SCHEDULER_LOCK_KEY = "janusgate:audit-siem-delivery:scheduler-lock"


class AuditSiemDeliveryLoop:
    """持 Redis 单例锁周期运行 outbox 投递；停机经 ``stop`` 事件优雅退出。"""

    def __init__(
        self,
        *,
        redis: RedisStreamAdapter,
        session_factory: async_sessionmaker[AsyncSession],
        consumer_name: str,
        siem_client: SiemDeliveryClient | None = None,
        interval_seconds: float = 30.0,
        lock_ttl_ms: int = 120_000,
        max_attempts: int = 3,
        retry_delay_seconds: float = 300.0,
        batch_size: int = 20,
        timeout_seconds: float = 5.0,
    ) -> None:
        self._redis = redis
        self._consumer_name = consumer_name
        self._interval_seconds = interval_seconds
        self._lock_ttl_ms = lock_ttl_ms
        self._worker = AuditSiemDeliveryWorker(
            session_factory=session_factory,
            siem_client=siem_client or SiemDeliveryClient(),
            max_attempts=max_attempts,
            retry_delay=timedelta(seconds=retry_delay_seconds),
            batch_size=batch_size,
            timeout_seconds=timeout_seconds,
        )

    async def tick_once(self) -> AuditSiemDeliveryWorkerResult | None:
        """持锁才投递。锁被别的副本持有或本轮异常时返回 None，不抛出。"""
        try:
            held = await self._redis.try_scheduler_lock(
                AUDIT_SIEM_SCHEDULER_LOCK_KEY,
                self._consumer_name,
                self._lock_ttl_ms,
            )
            if not held:
                return None
            return await self._worker.run_due_once()
        except Exception as exc:
            logger.error("audit siem delivery tick failed (%s)", type(exc).__name__)
            return None

    async def run(self, stop: asyncio.Event) -> None:
        """周期投递直到 ``stop`` 被置位或任务被取消。"""
        while not stop.is_set():
            result = await self.tick_once()
            if result is not None and result.processed:
                logger.info(
                    "audit siem deliveries processed=%s delivered=%s "
                    "failed=%s dead_lettered=%s",
                    result.processed,
                    result.delivered,
                    result.failed,
                    result.dead_lettered,
                )
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._interval_seconds)
            except TimeoutError:
                continue