"""#t78 会话观察事件 broker。

事件只携带已脱敏的命令摘要和会话元数据，不携带连接 token、URL 或目标凭据。开发环境
可用内存 broker；多副本部署通过 Redis pub/sub 共享同一租户会话的观察事件。
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from app.core.config import Settings, settings

# 每订阅者的积压上限：慢消费者超限即断开，发布方永不阻塞、内存有界。
SUBSCRIBER_QUEUE_SIZE = 1024


class SubscriptionOverflowError(Exception):
    """订阅者积压超限，已被移出广播列表。"""


class SessionObservationSubscription(Protocol):
    async def receive(self, *, timeout: float) -> dict[str, Any]: ...

    async def wait_overflow(self) -> None: ...

    async def aclose(self) -> None: ...


class SessionObservationBroker(Protocol):
    async def publish(self, session_id: str, event: Mapping[str, Any]) -> None: ...

    async def subscribe(self, session_id: str) -> SessionObservationSubscription: ...


class InMemorySessionObservationBroker:
    """单进程 broker；适用于开发和测试，不宣称跨副本可靠。"""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[_QueueSubscription]] = defaultdict(set)

    async def publish(self, session_id: str, event: Mapping[str, Any]) -> None:
        payload = dict(event)
        for subscription in tuple(self._subscribers.get(session_id, ())):
            subscription.offer(payload)

    async def subscribe(self, session_id: str) -> SessionObservationSubscription:
        def remove(subscription: _QueueSubscription) -> None:
            subscribers = self._subscribers.get(session_id)
            if subscribers is None:
                return
            subscribers.discard(subscription)
            if not subscribers:
                self._subscribers.pop(session_id, None)

        subscription = _QueueSubscription(remove)
        self._subscribers[session_id].add(subscription)
        return subscription


class _QueueSubscription:
    def __init__(self, remove: Callable[[_QueueSubscription], None]) -> None:
        # None 是溢出哨兵，用于唤醒正在等待的消费者。
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(SUBSCRIBER_QUEUE_SIZE)
        self._overflow = asyncio.Event()
        self._remove = remove
        self._closed = False

    def offer(self, payload: dict[str, Any]) -> None:
        try:
            self._queue.put_nowait(payload)
        except asyncio.QueueFull:
            self._remove(self)
            while not self._queue.empty():
                self._queue.get_nowait()
            self._queue.put_nowait(None)
            self._overflow.set()

    async def receive(self, *, timeout: float) -> dict[str, Any]:
        if self._closed:
            raise RuntimeError("SESSION_OBSERVATION_SUBSCRIPTION_CLOSED")
        if self._overflow.is_set():
            raise SubscriptionOverflowError
        item = await asyncio.wait_for(self._queue.get(), timeout=timeout)
        if item is None:
            raise SubscriptionOverflowError
        return item

    async def wait_overflow(self) -> None:
        await self._overflow.wait()

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            self._remove(self)


class RedisSessionObservationBroker:
    """Redis pub/sub broker for cross-replica session observation events."""

    def __init__(self, redis: Any, *, channel_prefix: str) -> None:
        self._redis = redis
        self._channel_prefix = channel_prefix.rstrip(":")

    async def publish(self, session_id: str, event: Mapping[str, Any]) -> None:
        await self._redis.publish(self._channel(session_id), json.dumps(dict(event), separators=(",", ":")))

    async def subscribe(self, session_id: str) -> SessionObservationSubscription:
        pubsub = self._redis.pubsub()
        channel = self._channel(session_id)
        await pubsub.subscribe(channel)
        return _RedisSubscription(pubsub, channel)

    def _channel(self, session_id: str) -> str:
        return f"{self._channel_prefix}:{session_id}"


def build_session_observation_broker(config: Settings = settings) -> SessionObservationBroker:
    """按配置装配观察 broker；Redis 模式用于多副本，memory 模式用于本地开发。"""

    if config.SESSION_OBSERVATION_BROKER == "redis":
        from app.core.redis import create_redis_client

        return RedisSessionObservationBroker(
            create_redis_client(settings=config),
            channel_prefix=config.SESSION_OBSERVATION_CHANNEL_PREFIX,
        )
    return InMemorySessionObservationBroker()


class _RedisSubscription:
    def __init__(self, pubsub: Any, channel: str) -> None:
        self._pubsub = pubsub
        self._channel = channel
        self._closed = False

    async def receive(self, *, timeout: float) -> dict[str, Any]:
        if self._closed:
            raise RuntimeError("SESSION_OBSERVATION_SUBSCRIPTION_CLOSED")

        async def next_message() -> dict[str, Any]:
            while True:
                message = await self._pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=1.0,
                )
                if message is None:
                    continue
                data = message.get("data") if isinstance(message, dict) else None
                if isinstance(data, bytes):
                    data = data.decode("utf-8")
                if not isinstance(data, str):
                    continue
                parsed = json.loads(data)
                if not isinstance(parsed, dict):
                    raise RuntimeError("SESSION_OBSERVATION_EVENT_INVALID")
                return parsed

        return await asyncio.wait_for(next_message(), timeout=timeout)

    async def wait_overflow(self) -> None:
        # Redis 侧积压由服务端 pubsub 输出缓冲上限约束，本进程不排队。
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self._pubsub.unsubscribe(self._channel)
        finally:
            await self._pubsub.aclose()


session_observation_broker = build_session_observation_broker()
