"""Automation worker queue foundation.

The Phase 4 automation worker uses a JSON-only Redis Streams style contract.
It intentionally avoids Celery/pickle-style arbitrary Python object dispatch.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import socket
from collections.abc import Awaitable, Mapping
from pathlib import Path
from typing import Protocol

from sqlalchemy.exc import IntegrityError

type JsonValue = str | int | float | bool | None | list[JsonValue] | dict[str, JsonValue]

ALLOWED_JOB_TYPES: frozenset[str] = frozenset(
    {
        "asset.scan",
        "credential.rotate",
        "ansible.playbook",
        "account.verify",
        "account.push",
        "account.check",
        "account.change_secret",
        "account.remove",
        "account.gather",
        "account.verify_gateway",
        "account.backup",
        "job.adhoc",
    }
)
SENSITIVE_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "access_token",
        "connection_string",
        "credential",
        "credential_value",
        "database_url",
        "dsn",
        "password",
        "plain_secret",
        "plaintext",
        "private_key",
        "refresh_token",
        "secret",
        "signing_secret",
        "token",
    }
)


class RedisStreamClient(Protocol):
    async def xadd(
        self,
        name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str: ...


class RedisStreamConsumerClient(RedisStreamClient, Protocol):
    async def xgroup_create(
        self,
        name: str,
        groupname: str,
        *,
        id: str = "$",
        mkstream: bool = False,
    ) -> None: ...

    async def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        *,
        count: int | None = None,
        block: int | None = None,
    ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]: ...

    async def xautoclaim(
        self,
        name: str,
        groupname: str,
        consumername: str,
        min_idle_time: int,
        start_id: str,
        *,
        count: int | None = None,
    ) -> list[tuple[str, dict[str, str]]]: ...

    async def times_delivered(self, name: str, groupname: str, message_id: str) -> int: ...

    async def xack(self, name: str, groupname: str, message_id: str) -> int: ...


def container_writable_root() -> Path:
    """容器里唯一可写的目录。

    部署约定固定这个根，不读 ``TMPDIR``。路径由分隔符和目录名拼出来，
    失败时 worker 拒绝启动，不会改到别的目录。
    """

    return Path(os.sep + "tmp")


# 空闲时 XREADGROUP 的阻塞上限，也是在途作业期间两次心跳的最大间隔。
# 必须小于部署探针（Compose 60 秒、Helm 存活 90 秒）。
MAX_LOOP_INTERVAL_SECONDS = 15
SHUTDOWN_GRACE_SECONDS = 45
MAX_DELIVERY_ATTEMPTS = 5
CLAIM_MIN_IDLE_MS = 60_000
DEFAULT_HEARTBEAT_FILE = str(container_writable_root() / "janusgate-worker.heartbeat")
DEFAULT_DEAD_LETTER_STREAM = "janusgate:automation:jobs:dead"
ROTATION_JOB_TYPES = frozenset({"credential.rotate", "account.change_secret"})

logger = logging.getLogger(__name__)


class AutomationJobHandler(Protocol):
    def __call__(
        self,
        *,
        tenant_id: str,
        requested_by: str,
        payload: dict[str, JsonValue],
        message_id: str,
    ) -> Awaitable[None]: ...


class AutomationJobQueue:
    def __init__(
        self,
        *,
        redis: RedisStreamClient,
        stream_name: str = "janusgate:automation:jobs",
        max_stream_length: int = 10_000,
    ) -> None:
        self._redis = redis
        self._stream_name = stream_name
        self._max_stream_length = max_stream_length

    async def enqueue(
        self,
        *,
        tenant_id: str,
        job_type: str,
        requested_by: str,
        payload: Mapping[str, JsonValue],
    ) -> str:
        if job_type not in ALLOWED_JOB_TYPES:
            raise ValueError("UNSUPPORTED_AUTOMATION_JOB_TYPE")
        _assert_no_sensitive_payload_keys(payload)

        payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return await self._redis.xadd(
            self._stream_name,
            {
                "tenant_id": tenant_id,
                "job_type": job_type,
                "requested_by": requested_by,
                "payload_json": payload_json,
                "payload_format": "json",
            },
            maxlen=self._max_stream_length,
            approximate=True,
        )


class AutomationWorker:
    def __init__(
        self,
        *,
        redis: RedisStreamConsumerClient,
        handlers: Mapping[str, AutomationJobHandler],
        stream_name: str = "janusgate:automation:jobs",
        group_name: str = "janusgate-automation-workers",
        consumer_name: str = "janusgate-worker",
        dead_letter_stream: str = DEFAULT_DEAD_LETTER_STREAM,
        max_stream_length: int = 10_000,
        max_delivery_attempts: int = MAX_DELIVERY_ATTEMPTS,
        claim_min_idle_ms: int = CLAIM_MIN_IDLE_MS,
        max_loop_interval_seconds: float = MAX_LOOP_INTERVAL_SECONDS,
        shutdown_grace_seconds: float = SHUTDOWN_GRACE_SECONDS,
        heartbeat_path: Path | None = None,
    ) -> None:
        self._redis = redis
        self._handlers = handlers
        self._stream_name = stream_name
        self._group_name = group_name
        self._consumer_name = consumer_name
        self._dead_letter_stream = dead_letter_stream
        self._max_stream_length = max_stream_length
        self._max_delivery_attempts = max_delivery_attempts
        self._claim_min_idle_ms = claim_min_idle_ms
        self._max_loop_interval_seconds = max_loop_interval_seconds
        self._shutdown_grace_seconds = shutdown_grace_seconds
        self._heartbeat_path = heartbeat_path
        self._block_ms = max(1, int(max_loop_interval_seconds * 1000))
        self._stop = asyncio.Event()
        self._inflight: asyncio.Task[None] | None = None
        self._signal_loop: asyncio.AbstractEventLoop | None = None

    async def run_once(self, *, count: int = 10, block_ms: int = 1000) -> int:
        batches = await self._redis.xreadgroup(
            self._group_name,
            self._consumer_name,
            {self._stream_name: ">"},
            count=count,
            block=block_ms,
        )
        processed = 0
        for stream_name, messages in batches:
            for message_id, fields in messages:
                await self._dispatch(message_id, fields)
                await self._redis.xack(stream_name, self._group_name, message_id)
                processed += 1
        return processed

    def request_stop(self) -> None:
        """标记停止。之后不再拉取新消息，正在跑的作业会被取消。"""

        self._stop.set()

    async def ensure_consumer_group(self) -> None:
        """创建消费组。组已存在（BUSYGROUP）时忽略，其它错误继续抛出。

        使用 ``$`` 和 ``MKSTREAM``：只消费创建之后的新消息，流不存在时一并建出来。
        """

        try:
            await self._redis.xgroup_create(
                self._stream_name,
                self._group_name,
                id="$",
                mkstream=True,
            )
        except Exception as exc:
            if "BUSYGROUP" in str(exc):
                return
            raise

    async def serve(self) -> None:
        """循环消费，直到收到停止信号。

        每轮开始时触摸心跳文件。空闲阻塞和在途作业的等待都不超过
        ``max_loop_interval_seconds``（默认 15 秒），因此两次心跳的最大间隔就是这个值。
        SIGTERM 之后不再 XREADGROUP / XAUTOCLAIM，取消正在跑的作业，并在
        ``shutdown_grace_seconds``（默认 45 秒）内返回。取消后未 ack 的消息留在
        PEL，交给后续取回。心跳路径的父目录不存在时会创建；写失败则抛出，进程退出。
        """

        self._install_signals()
        try:
            await self.ensure_consumer_group()
            while True:
                self._touch_heartbeat()
                if self._stop.is_set():
                    await self._cancel_inflight()
                    return
                if self._inflight is None:
                    message = await self._take_message()
                    if message is not None and not self._stop.is_set():
                        stream_name, message_id, fields = message
                        self._inflight = asyncio.create_task(
                            self._consume(stream_name, message_id, fields)
                        )
                if self._inflight is not None:
                    await self._wait_inflight_slice()
        finally:
            self._remove_signals()

    async def _dispatch(self, message_id: str, fields: dict[str, str]) -> None:
        job_type = fields["job_type"]
        if job_type not in ALLOWED_JOB_TYPES:
            raise ValueError("UNSUPPORTED_AUTOMATION_JOB_TYPE")
        handler = self._handlers.get(job_type)
        if handler is None:
            raise ValueError("AUTOMATION_JOB_HANDLER_NOT_CONFIGURED")
        if fields.get("payload_format") != "json":
            raise ValueError("UNSUPPORTED_AUTOMATION_JOB_PAYLOAD_FORMAT")
        payload = json.loads(fields["payload_json"])
        if not isinstance(payload, dict):
            raise ValueError("AUTOMATION_JOB_PAYLOAD_MUST_BE_OBJECT")
        await handler(
            tenant_id=fields["tenant_id"],
            requested_by=fields["requested_by"],
            payload=payload,
            message_id=message_id,
        )

    async def _consume(self, stream_name: str, message_id: str, fields: dict[str, str]) -> None:
        """执行一条消息。超过投递次数或轮换主键冲突时转入死信并 ack。

        其它失败不 ack，消息留在 PEL，等空闲超过阈值后被 XAUTOCLAIM 取回。
        取回后的终态审计按 message_id 与 status 去重，不会再写一条 job 日志。
        """

        try:
            times_delivered = await self._redis.times_delivered(
                stream_name, self._group_name, message_id
            )
        except Exception as exc:
            logger.error(
                "pending delivery count unavailable; leaving message pending (%s)",
                type(exc).__name__,
            )
            return
        if times_delivered > self._max_delivery_attempts:
            await self._dead_letter(
                message_id,
                fields,
                reason="max_retries",
                times_delivered=times_delivered,
            )
            await self._redis.xack(stream_name, self._group_name, message_id)
            return
        try:
            await self._dispatch(message_id, fields)
        except IntegrityError:
            if fields.get("job_type") in ROTATION_JOB_TYPES:
                await self._dead_letter(
                    message_id,
                    fields,
                    reason="poison_primary_key",
                    times_delivered=times_delivered,
                )
                await self._redis.xack(stream_name, self._group_name, message_id)
                return
            logger.error(
                "automation job integrity conflict; leaving message pending (%s)",
                fields.get("job_type", ""),
            )
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "automation job failed; leaving message pending (%s)",
                type(exc).__name__,
            )
            return
        await self._redis.xack(stream_name, self._group_name, message_id)

    async def _dead_letter(
        self,
        message_id: str,
        fields: Mapping[str, str],
        *,
        reason: str,
        times_delivered: int,
    ) -> None:
        payload = {key: value for key, value in fields.items() if isinstance(value, str)}
        payload["original_message_id"] = message_id
        payload["dead_letter_reason"] = reason
        payload["times_delivered"] = str(times_delivered)
        await self._redis.xadd(
            self._dead_letter_stream,
            payload,
            maxlen=self._max_stream_length,
            approximate=True,
        )

    async def _take_message(self) -> tuple[str, str, dict[str, str]] | None:
        """先取回卡住的消息，没有时再读新消息。停止后两者都不做。"""

        if self._stop.is_set():
            return None
        claimed = await self._redis.xautoclaim(
            self._stream_name,
            self._group_name,
            self._consumer_name,
            self._claim_min_idle_ms,
            "0-0",
            count=1,
        )
        if claimed:
            message_id, fields = claimed[0]
            return (self._stream_name, message_id, fields)
        if self._stop.is_set():
            return None
        read_task = asyncio.create_task(
            self._redis.xreadgroup(
                self._group_name,
                self._consumer_name,
                {self._stream_name: ">"},
                count=1,
                block=self._block_ms,
            )
        )
        stop_task = asyncio.create_task(self._stop.wait())
        done, _pending = await asyncio.wait(
            {read_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if read_task not in done:
            read_task.cancel()
        if stop_task not in done:
            stop_task.cancel()
        for task in (read_task, stop_task):
            if task.done() and not task.cancelled():
                continue
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if read_task not in done:
            return None
        batches = read_task.result()
        for stream_name, messages in batches:
            for message_id, fields in messages:
                return (stream_name, message_id, fields)
        return None

    async def _wait_inflight_slice(self) -> None:
        inflight = self._inflight
        if inflight is None:
            return
        stop_task = asyncio.create_task(self._stop.wait())
        done, _pending = await asyncio.wait(
            {inflight, stop_task},
            timeout=self._max_loop_interval_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if stop_task not in done:
            stop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stop_task
        if inflight in done:
            try:
                inflight.result()
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.error("automation job task failed (%s)", type(exc).__name__)
            self._inflight = None

    async def _cancel_inflight(self) -> None:
        inflight = self._inflight
        if inflight is None:
            return
        if not inflight.done():
            inflight.cancel()
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(inflight, self._shutdown_grace_seconds)
        self._inflight = None

    def _touch_heartbeat(self) -> None:
        if self._heartbeat_path is None:
            return
        self._heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
        self._heartbeat_path.touch()

    def _install_signals(self) -> None:
        try:
            loop = asyncio.get_running_loop()
            loop.add_signal_handler(signal.SIGTERM, self.request_stop)
        except (NotImplementedError, RuntimeError, ValueError):
            return
        self._signal_loop = loop

    def _remove_signals(self) -> None:
        loop = self._signal_loop
        self._signal_loop = None
        if loop is None:
            return
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.remove_signal_handler(signal.SIGTERM)


def default_consumer_name() -> str:
    """按副本区分 consumer：主机名或 Pod 名，加上 pid。

    Kubernetes 把 Pod 名放进 HOSTNAME。名字里的斜杠和空格换成连字符，避免消费组字段被拆开。
    """

    raw = os.environ.get("HOSTNAME", "").strip() or socket.gethostname()
    host = raw.replace("/", "-").replace(" ", "-") or "worker"
    return f"{host}-{os.getpid()}"


def _assert_no_sensitive_payload_keys(payload: Mapping[str, JsonValue]) -> None:
    for key, value in payload.items():
        if key.lower() in SENSITIVE_PAYLOAD_KEYS:
            raise ValueError("AUTOMATION_JOB_PAYLOAD_CONTAINS_SECRET")
        if isinstance(value, dict):
            _assert_no_sensitive_payload_keys(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    _assert_no_sensitive_payload_keys(item)
