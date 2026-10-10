"""把 redis.asyncio 客户端收成 worker 使用的流接口。

测试注入假客户端，不经过本适配器。这里只做响应整形，不解析业务字段。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from redis.asyncio import Redis
from redis.typing import EncodableT, FieldT, KeyT, StreamIdT


class RedisStreamAdapter:
    """XGROUP / XREADGROUP / XAUTOCLAIM / XPENDING / XACK / XADD 的薄封装。"""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def xadd(
        self,
        name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        message_id = await self._redis.xadd(
            name,
            _string_map(fields),
            maxlen=maxlen,
            approximate=approximate,
        )
        return str(message_id)

    async def xgroup_create(
        self,
        name: str,
        groupname: str,
        *,
        id: str = "$",
        mkstream: bool = False,
    ) -> None:
        await self._redis.xgroup_create(name, groupname, id=id, mkstream=mkstream)

    async def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        *,
        count: int | None = None,
        block: int | None = None,
    ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
        raw = await self._redis.xreadgroup(
            groupname,
            consumername,
            _stream_ids(streams),
            count=count,
            block=block,
        )
        return _normalize_read(raw)

    async def xautoclaim(
        self,
        name: str,
        groupname: str,
        consumername: str,
        min_idle_time: int,
        start_id: str,
        *,
        count: int | None = None,
    ) -> list[tuple[str, dict[str, str]]]:
        raw = await self._redis.xautoclaim(
            name,
            groupname,
            consumername,
            min_idle_time,
            start_id,
            count=count,
        )
        return _normalize_claim(raw)

    async def times_delivered(self, name: str, groupname: str, message_id: str) -> int:
        rows = await self._redis.xpending_range(
            name,
            groupname,
            min=message_id,
            max=message_id,
            count=1,
        )
        if not rows:
            return 1
        first: Any = rows[0]
        if isinstance(first, Mapping):
            return int(first.get("times_delivered") or 1)
        return 1

    async def xack(self, name: str, groupname: str, message_id: str) -> int:
        acked = await self._redis.xack(name, groupname, message_id)
        return int(acked)

    async def xclaim(
        self,
        name: str,
        groupname: str,
        consumername: str,
        min_idle_time: int,
        message_ids: list[str],
        *,
        justid: bool = False,
    ) -> list[str]:
        """续约。不传 IDLE，让这次投递把空闲时间拨回 0。"""

        ids: list[StreamIdT] = []
        for message_id in message_ids:
            ids.append(message_id)
        raw = await self._redis.xclaim(
            name,
            groupname,
            consumername,
            min_idle_time,
            ids,
            justid=justid,
        )
        return _claim_ids(raw)

    async def xlen(self, name: str) -> int:
        return int(await self._redis.xlen(name))

    async def xinfo_consumers(self, name: str, groupname: str) -> list[dict[str, str | int]]:
        raw = await self._redis.xinfo_consumers(name, groupname)
        rows: list[dict[str, str | int]] = []
        if not isinstance(raw, list):
            return rows
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            rows.append(
                {
                    "name": str(item.get("name", "")),
                    "pending": int(item.get("pending") or 0),
                    "idle": int(item.get("idle") or 0),
                }
            )
        return rows

    async def xgroup_delconsumer(self, name: str, groupname: str, consumername: str) -> int:
        deleted = await self._redis.xgroup_delconsumer(name, groupname, consumername)
        return int(deleted)

    async def try_scheduler_lock(self, key: str, owner: str, ttl_ms: int) -> bool:
        """``SET NX PX`` 抢锁；已经是自己的锁就用 Lua 续期。值对不上说明别的副本持有。"""

        acquired = await self._redis.set(key, owner, nx=True, px=ttl_ms)
        if acquired:
            return True
        renewed = await self._redis.eval(_RENEW_SCHEDULER_LOCK, 1, key, owner, str(ttl_ms))
        return int(renewed) == 1


_RENEW_SCHEDULER_LOCK = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then "
    "return redis.call('pexpire', KEYS[1], ARGV[2]) else return 0 end"
)


def _string_map(fields: Mapping[str, str]) -> dict[FieldT, EncodableT]:
    """复制成 redis 存根接受的字段映射。``dict`` 的值类型不变，不能直接传窄类型。"""

    copied: dict[FieldT, EncodableT] = {}
    for key, value in fields.items():
        copied[key] = value
    return copied


def _stream_ids(streams: Mapping[str, str]) -> dict[KeyT, StreamIdT]:
    """复制成 XREADGROUP 的流偏移映射。"""

    copied: dict[KeyT, StreamIdT] = {}
    for key, value in streams.items():
        copied[key] = value
    return copied


def _normalize_read(raw: Any) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
    if not raw:
        return []
    batches: list[tuple[str, list[tuple[str, dict[str, str]]]]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        stream_name = str(item[0])
        messages = _message_pairs(item[1])
        batches.append((stream_name, messages))
    return batches


def _claim_ids(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    ids: list[str] = []
    for item in raw:
        if isinstance(item, (list, tuple)) and item:
            ids.append(str(item[0]))
        elif item is not None and not isinstance(item, (list, tuple, dict)):
            ids.append(str(item))
    return ids


def _normalize_claim(raw: Any) -> list[tuple[str, dict[str, str]]]:
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return []
    return _message_pairs(raw[1])


def _message_pairs(raw: Any) -> list[tuple[str, dict[str, str]]]:
    if not isinstance(raw, list):
        return []
    messages: list[tuple[str, dict[str, str]]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 2 or not isinstance(item[1], Mapping):
            continue
        fields = {str(key): str(value) for key, value in item[1].items()}
        messages.append((str(item[0]), fields))
    return messages
