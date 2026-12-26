"""会话状态变更通知。

关闭、终止、撤销等写路径提交后发一条通知，会话监听循环立即复查数据库；低频轮询只兜底
丢失的通知。通知复用观察 broker（内存或 Redis pub/sub），载荷不携带任何状态，
监听方始终以数据库为准。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import settings
from app.models.session import SessionModel
from app.services.session_observation import (
    SessionObservationBroker,
    SessionObservationSubscription,
    SubscriptionOverflowError,
    session_observation_broker,
)

logger = logging.getLogger(__name__)

_PUBLISH_TIMEOUT_SECONDS = 2.0
# 订阅不可用时退回原有的 1 秒轮询，撤销时效不因 broker 故障变差。
_DEGRADED_POLL_SECONDS = 1.0


def status_channel(session_id: str) -> str:
    return f"{session_id}:status"


async def notify_session_changed(*session_ids: str) -> None:
    """尽力通知；调用方的业务已提交，发布失败只记录类名。"""

    try:
        async with asyncio.timeout(_PUBLISH_TIMEOUT_SECONDS):
            for session_id in session_ids:
                await session_observation_broker.publish(
                    status_channel(session_id), {"type": "session.status"}
                )
    except Exception as exc:
        logger.warning("session status notify failed: %s", type(exc).__name__)


async def notify_sessions_where(db: AsyncSession, *conditions: ColumnElement[bool]) -> None:
    """通知仍打开的匹配会话；用于停用用户、撤销授权这类不直接改会话行的操作。"""

    try:
        ids = await db.scalars(
            select(SessionModel.id).where(SessionModel.closed_at.is_(None), *conditions)
        )
        await notify_session_changed(*ids)
    except Exception as exc:
        logger.warning("session status lookup failed: %s", type(exc).__name__)


class SessionSignal:
    def __init__(self, subscription: SessionObservationSubscription | None) -> None:
        self._subscription = subscription

    async def wait(self, deadline: float | None = None) -> bool:
        """等到通知、兜底轮询间隔或 ``deadline`` 秒（取最早者）。收到通知返回 True。"""

        timeout = settings.SESSION_STATUS_POLL_INTERVAL_SECONDS
        if deadline is not None:
            timeout = min(timeout, max(deadline, 0.05))
        if self._subscription is not None:
            try:
                await self._subscription.receive(timeout=timeout)
                return True
            except TimeoutError:
                return False
            except SubscriptionOverflowError:
                # 积压的通知等价于一次通知；订阅已被移除，之后走降级轮询。
                self._subscription = None
                return True
            except Exception as exc:
                logger.warning("session status wait failed: %s", type(exc).__name__)
                self._subscription = None
        await asyncio.sleep(min(timeout, _DEGRADED_POLL_SECONDS))
        return False


@asynccontextmanager
async def session_signal(
    session_id: str, broker: SessionObservationBroker | None = None
) -> AsyncIterator[SessionSignal]:
    """先订阅再查库，查询期间到达的通知留在队列里，不会丢。"""

    subscription = None
    try:
        subscription = await (broker or session_observation_broker).subscribe(
            status_channel(session_id)
        )
    except Exception as exc:
        logger.warning("session status subscribe failed: %s", type(exc).__name__)
    try:
        yield SessionSignal(subscription)
    finally:
        if subscription is not None:
            try:
                await subscription.aclose()
            except Exception as exc:
                logger.warning("session status subscription cleanup failed: %s", type(exc).__name__)
