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

    async def xgroup_delconsumer_if_idle(
        self, name: str, groupname: str, consumername: str, min_idle_ms: int
    ) -> int:
        """原子检查 + 删除（C-8 第 32 条）：Lua 内确认该 consumer 无 pending 才删。

        消除「XINFO 检查 pending=0」与「XGROUP DELCONSUMER」之间被分到新消息的 RTT 竞态。
        idle 阈值由调用方预筛；这里只在脚本内原子复核 pending 计数为 0。返回删除的
        pending 数（无 pending 时为 0）；仍有 pending 时不删，返回 0。
        """

        deleted = await self._redis.eval(
            _DELCONSUMER_IF_NO_PENDING, 2, name, groupname, consumername, str(min_idle_ms)
        )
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


# 原子检查 + 删除 consumer：脚本内读 XINFO CONSUMERS，仅当目标 consumer 的 pending==0
# 且 idle>=min_idle 时才 XGROUP DELCONSUMER。检查与删除在同一脚本内完成，消除 RTT 竞态。
# KEYS[1]=stream KEYS[2]=group ARGV[1]=consumer ARGV[2]=min_idle_ms。
_DELCONSUMER_IF_NO_PENDING = (
    "local consumers = redis.call('XINFO', 'CONSUMERS', KEYS[1], KEYS[2]) "
    "for i = 1, #consumers do "
    "local c = consumers[i] local name, pending, idle "
    "for j = 1, #c, 2 do "
    "if c[j] == 'name' then name = c[j + 1] "
    "elseif c[j] == 'pending' then pending = tonumber(c[j + 1]) "
    "elseif c[j] == 'idle' then idle = tonumber(c[j + 1]) end "
    "end "
    "if name == ARGV[1] then "
    "if (pending or 0) ~= 0 or (idle or 0) < tonumber(ARGV[2]) then return 0 end "
    "return redis.call('XGROUP', 'DELCONSUMER', KEYS[1], KEYS[2], ARGV[1]) "
    "end "
    "end "
    "return 0"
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
