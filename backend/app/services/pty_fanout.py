"""原始 PTY 字节扇出与在线协作者管理。

持有终端通道的网关是唯一权威方：它把输出发布到 ``{sid}:pty``，并从 ``{sid}:ctl``
接收观察者的心跳、离开与协同输入。观察者可能在另一副本上，因此只经 broker 通信
（Redis 模式跨副本，内存模式单进程）。观察者权限在发布输入前由分享端校验。
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Awaitable
from contextlib import suppress
from datetime import UTC, datetime
from time import monotonic
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from redis.exceptions import RedisError

from app.services.session_observation import SessionObservationBroker, SubscriptionOverflowError

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 3.0
STALE_SECONDS = 12.0
SNAPSHOT_BYTES = 32768
SEND_TIMEOUT_SECONDS = 10.0
SLOW_OBSERVER_CLOSE_CODE = 1013


class SlowObserverError(Exception):
    """观察者在发送超时内没有读走数据。"""


async def send_bounded(send: Awaitable[None]) -> None:
    try:
        await asyncio.wait_for(send, SEND_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        raise SlowObserverError from exc


async def close_bounded(websocket: WebSocket, code: int) -> None:
    with suppress(TimeoutError, RuntimeError, WebSocketDisconnect):
        await asyncio.wait_for(websocket.close(code=code), SEND_TIMEOUT_SECONDS)


def output_channel(session_id: str) -> str:
    return f"{session_id}:pty"


def control_channel(session_id: str) -> str:
    return f"{session_id}:ctl"


def encode(data: bytes) -> str:
    return base64.b64encode(data).decode()


class PtyFanout:
    def __init__(self, broker: SessionObservationBroker, session_id: str) -> None:
        self.broker = broker
        self.session_id = session_id
        self.inputs: asyncio.Queue[bytes] = asyncio.Queue(maxsize=256)
        self._people: dict[str, tuple[dict[str, Any], float]] = {}
        self._tail = bytearray()
        self._size: tuple[int, int] | None = None

    def participants(self) -> list[dict[str, Any]]:
        return [info for info, _ in self._people.values()]

    def resize(self, cols: int, rows: int) -> None:
        self._size = (cols, rows)

    async def output(self, data: bytes) -> None:
        self._tail.extend(data)
        del self._tail[:-SNAPSHOT_BYTES]
        if self._people:
            await self._publish({"type": "pty.output", "data": encode(data)})

    async def run(self, websocket: WebSocket) -> None:
        try:
            await self._serve(websocket)
        except Exception as exc:
            # 协作链路尽力而为：broker 不可用只停用旁观，不得中断发起人的会话。
            logger.warning("session fanout unavailable: %s", type(exc).__name__)
            await asyncio.Event().wait()

    async def _serve(self, websocket: WebSocket) -> None:
        subscription = await self.broker.subscribe(control_channel(self.session_id))
        try:
            while True:
                try:
                    message = await subscription.receive(timeout=1.0)
                except TimeoutError:
                    message = None
                except SubscriptionOverflowError:
                    # 控制通道积压只丢弃协作消息：重新订阅，名单由心跳恢复。
                    logger.warning("session control channel overflow")
                    await subscription.aclose()
                    subscription = await self.broker.subscribe(control_channel(self.session_id))
                    continue
                changed = await self._handle(message) if message else False
                expired = [
                    key for key, (_, seen) in self._people.items()
                    if monotonic() - seen > STALE_SECONDS
                ]
                for key in expired:
                    del self._people[key]
                if changed or expired:
                    frame = {"type": "participants", "items": self.participants()}
                    await self._publish(frame)
                    with suppress(RuntimeError, WebSocketDisconnect):
                        await websocket.send_json(frame)
        finally:
            await subscription.aclose()

    async def _handle(self, message: dict[str, Any]) -> bool:
        kind, key = message.get("type"), str(message.get("pid", ""))
        if kind == "hello" and key:
            known = self._people.get(key)
            info = known[0] if known else {
                "participant_id": key,
                "user_id": str(message.get("user_id", "")),
                "username": str(message.get("username", "")),
                "role": str(message.get("role", "readonly")),
                "share_id": str(message.get("share_id", "")),
                "joined_at": datetime.now(UTC).isoformat(),
            }
            self._people[key] = (info, monotonic())
            if known:
                return False
            if self._size:
                await self._publish(
                    {"type": "resize", "to": key, "cols": self._size[0], "rows": self._size[1]}
                )
            if self._tail:
                await self._publish({"type": "pty.output", "to": key, "data": encode(bytes(self._tail))})
            return True
        if kind == "bye":
            return self._people.pop(key, None) is not None
        person = self._people.get(key)
        if kind == "input" and person and person[0]["role"] == "interactive":
            data = base64.b64decode(str(message.get("data", "")), validate=True)
            if data and len(data) <= 65536:
                await self.inputs.put(data)
        return False

    async def _publish(self, frame: dict[str, Any]) -> None:
        # 旁观链路尽力而为：Redis 抖动不得中断发起人的会话或录像。
        with suppress(RedisError):
            await self.broker.publish(output_channel(self.session_id), frame)


async def announce(
    broker: SessionObservationBroker, session_id: str, identity: dict[str, str]
) -> None:
    """观察者周期性心跳；网关重连后据此恢复在线名单。"""

    while True:
        await broker.publish(control_channel(session_id), {"type": "hello", **identity})
        await asyncio.sleep(HEARTBEAT_SECONDS)


async def forward(websocket: WebSocket, subscription: Any, participant_id: str) -> None:
    """把扇出帧写给一个观察者：输出走二进制，控制帧走 JSON。"""

    while True:
        try:
            frame = await subscription.receive(timeout=60)
        except TimeoutError:
            continue
        if frame.get("to") not in (None, participant_id):
            continue
        if frame["type"] == "pty.output":
            await send_bounded(websocket.send_bytes(base64.b64decode(frame["data"])))
        else:
            await send_bounded(websocket.send_json({k: v for k, v in frame.items() if k != "to"}))
