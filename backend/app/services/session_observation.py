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


class SessionObservationSubscription(Protocol):
    async def receive(self, *, timeout: float) -> dict[str, Any]: ...

    async def aclose(self) -> None: ...


class SessionObservationBroker(Protocol):
    async def publish(self, session_id: str, event: Mapping[str, Any]) -> None: ...

    async def subscribe(self, session_id: str) -> SessionObservationSubscription: ...


class InMemorySessionObservationBroker:
    """单进程 broker；适用于开发和测试，不宣称跨副本可靠。"""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    async def publish(self, session_id: str, event: Mapping[str, Any]) -> None:
        payload = dict(event)
        for queue in tuple(self._subscribers.get(session_id, ())):
            await queue.put(payload)

    async def subscribe(self, session_id: str) -> SessionObservationSubscription:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._subscribers[session_id].add(queue)

        def remove() -> None:
            subscribers = self._subscribers.get(session_id)
            if subscribers is None:
                return
            subscribers.discard(queue)
            if not subscribers:
                self._subscribers.pop(session_id, None)

        return _QueueSubscription(queue, remove)


class _QueueSubscription:
    def __init__(self, queue: asyncio.Queue[dict[str, Any]], remove: Callable[[], None]) -> None:
        self._queue = queue
        self._remove = remove
        self._closed = False

    async def receive(self, *, timeout: float) -> dict[str, Any]:
        if self._closed:
            raise RuntimeError("SESSION_OBSERVATION_SUBSCRIPTION_CLOSED")
        return await asyncio.wait_for(self._queue.get(), timeout=timeout)

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            self._remove()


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

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._pubsub.unsubscribe(self._channel)
        await self._pubsub.aclose()


session_observation_broker = build_session_observation_broker()
