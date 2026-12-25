"""worker 进程内的通知投递定时循环。

与自动化消费循环并行，不放进 ``AutomationDueScheduler.run_due``：HTTP 投递单条
可达数秒，放进消费循环会破坏「两次存活心跳不超过 15 秒」的探针约定。
只有持有 Redis 单例锁的副本投递；锁键与自动化调度锁分开，互不抢占。
投递是 at-least-once：发出后、提交前进程退出时，同一 ``delivery_id`` 会在
重启后重投，接收方按 ``delivery_id`` 去重。单轮异常只记异常类名，不终止循环。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.notification_channels import ChannelNotificationSender
from app.services.notification_delivery_worker import (
    NotificationDeliveryWorker,
    NotificationDeliveryWorkerResult,
)
from app.services.webhook_http import webhook_http_client
from app.worker.redis_stream import RedisStreamAdapter

logger = logging.getLogger(__name__)

NOTIFICATION_SCHEDULER_LOCK_KEY = "janusgate:notification-delivery:scheduler-lock"


class NotificationDeliveryLoop:
    def __init__(
        self,
        *,
        redis: RedisStreamAdapter,
        session_factory: async_sessionmaker[AsyncSession],
        consumer_name: str,
        interval_seconds: float = 30.0,
        lock_ttl_ms: int = 120_000,
        max_attempts: int = 3,
        retry_delay_seconds: float = 300.0,
        batch_size: int = 20,
        timeout_seconds: float = 5.0,
    ) -> None:
        self._factory = session_factory
        self._redis = redis
        self._consumer_name = consumer_name
        self._interval_seconds = interval_seconds
        self._lock_ttl_ms = lock_ttl_ms
        self._client = httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=False)
        self._webhook_client = webhook_http_client(timeout_seconds)
        sender = ChannelNotificationSender(
            http_client=self._client,
            webhook_client=self._webhook_client,
            session_factory=session_factory,
        )
        self._worker = NotificationDeliveryWorker(
            session_factory=session_factory,
            sender=sender,
            max_attempts=max_attempts,
            retry_delay=timedelta(seconds=retry_delay_seconds),
            batch_size=batch_size,
        )

    async def tick_once(self) -> NotificationDeliveryWorkerResult | None:
        """持锁才投递。锁被别的副本持有或本轮异常时返回 None，不抛出。"""

        try:
            held = await self._redis.try_scheduler_lock(
                NOTIFICATION_SCHEDULER_LOCK_KEY,
                self._consumer_name,
                self._lock_ttl_ms,
            )
            if not held:
                return None
            from app.api.workflows.notifications import notify_expiring

            async with self._factory.begin() as db:
                await notify_expiring(db)
            return await self._worker.run_due_once()
        except Exception as exc:
            logger.error(
                "notification delivery tick failed (%s)", type(exc).__name__
            )
            return None

    async def run(self, stop: asyncio.Event) -> None:
        """周期投递直到 ``stop`` 被置位或任务被取消。退出前关闭 HTTP 客户端。"""

        try:
            while not stop.is_set():
                result = await self.tick_once()
                if result is not None and result.processed:
                    logger.info(
                        "notification deliveries processed=%s delivered=%s "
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
        finally:
            await self._client.aclose()
            await self._webhook_client.aclose()
