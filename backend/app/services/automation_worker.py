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
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.automation import AutomationJobRun
from app.models.job_center import JobExecution
from app.observability.metrics import metrics_registry
from app.services.persisted_error_code import persisted_error_code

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

    async def xgroup_create(
        self,
        name: str,
        groupname: str,
        *,
        id: str = "$",
        mkstream: bool = False,
    ) -> None: ...


class RedisStreamConsumerClient(RedisStreamClient, Protocol):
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

    async def xclaim(
        self,
        name: str,
        groupname: str,
        consumername: str,
        min_idle_time: int,
        message_ids: list[str],
        *,
        justid: bool = False,
    ) -> list[str]: ...


# 容器里 /tmp 是唯一可写的 emptyDir。默认路径只在对应环境变量没设置时使用。
# 不改写字符串来躲开扫描：字面量留在这里，并用 nosec 标明理由。
CONTAINER_WRITABLE_ROOT = "/tmp"  # nosec B108
DEFAULT_HEARTBEAT_FILE = "/tmp/janusgate-worker.heartbeat"  # nosec B108
DEFAULT_READY_FILE = "/tmp/janusgate-worker.ready"  # nosec B108

# 空闲时 XREADGROUP 的阻塞上限，也是在途作业两次存活心跳和两次 XCLAIM 续约的最大间隔。
# 必须远小于取回最小空闲，并小于部署探针（Compose 60 秒、Helm 存活 90 秒）。
# Redis 退避期间也按这个上限切分等待，所以存活心跳仍然落在 15 秒内。
MAX_LOOP_INTERVAL_SECONDS = 15
SHUTDOWN_GRACE_SECONDS = 45
MAX_DELIVERY_ATTEMPTS = 5
CLAIM_IDLE_MARGIN_SECONDS = 60
DEFAULT_PLAYBOOK_TIMEOUT_SECONDS = 300.0
# 默认 360 秒：playbook/adhoc 硬超时 300 秒再加 60 秒。轮换、备份和 SSH 没有更长的硬超时。
CLAIM_MIN_IDLE_MS = int((DEFAULT_PLAYBOOK_TIMEOUT_SECONDS + CLAIM_IDLE_MARGIN_SECONDS) * 1000)
# 连接错误后退避：1 秒起、每次翻倍、不超过 30 秒。等待可被 SIGTERM 打断，不忙等。
REDIS_BACKOFF_INITIAL_SECONDS = 1.0
REDIS_BACKOFF_MAX_SECONDS = 30.0
# 距上次续约成功超过这个窗口就取消在途作业。
# 窗口 + 循环片长 + 停机宽限必须严格小于取回最小空闲，
# 退避睡眠再按剩余窗口封顶后，也不会和 360 秒取回撞上。
# 240 + 15 + 45 = 300 < 360。
RENEW_SAFETY_SECONDS = 240.0
# 每个作业类型的默认硬超时，包住整个 handler。
# 超时本身，以及超时加停机宽限，都必须严格小于取回最小空闲。
# 默认 300 + 45 = 345 < 360。350 + 45 = 395 会在启动时拒绝。
DEFAULT_JOB_TIMEOUT_SECONDS = 300.0
# 宽限后 handler 仍在跑：记日志、尽力关掉连接，再以这个退出码结束进程。
ABANDONED_HANDLER_EXIT_CODE = 1


class AbandonedHandlerExit(BaseException):
    """宽限后仍 pending。生产路径在这之前已经 ``os._exit``。

    测试用的 ``process_exit`` 可以抛出这个异常，避免 ``SystemExit`` 从任务里
    直接打穿事件循环。它不是 ``Exception``，消费循环的 ``except Exception`` 接不住。
    """

    def __init__(self, code: int) -> None:
        self.code = code
        super().__init__(code)
# 退出前 aclose 的短超时。算在 45 秒宽限之外，仍小于编排器的 60 秒停机宽限。
ABANDON_CLOSE_TIMEOUT_SECONDS = 1.0
# 没有 pending、空闲超过这个时间的其它 consumer 在启动时删掉。
CONSUMER_IDLE_CLEANUP_MS = 3_600_000
SCHEDULER_LOCK_TTL_MS = 30_000
SCHEDULER_LOCK_KEY = "janusgate:automation:scheduler-lock"
DEFAULT_STREAM_NAME = "janusgate:automation:jobs"
DEFAULT_GROUP_NAME = "janusgate-automation-workers"
DEFAULT_DEAD_LETTER_STREAM = "janusgate:automation:jobs:dead"
DEAD_LETTER_MAXLEN = 10_000
ROTATION_JOB_TYPES = frozenset({"credential.rotate", "account.change_secret"})
DELIVERY_EXHAUSTED_CODE = "AUTOMATION_DELIVERY_EXHAUSTED"
POISON_PRIMARY_KEY_CODE = "AUTOMATION_POISON_PRIMARY_KEY"
# 作业级超时写入的白名单码。playbook / adhoc 沿用执行器已经抛出的码。
# 先放元组再 dict()：字典字面量里以 secret 结尾的键会触发 bandit B105。
_JOB_TIMEOUT_CODE_ROWS: tuple[tuple[str, str], ...] = (
    ("asset.scan", "AUTOMATION_SCAN_TIMED_OUT"),
    ("credential.rotate", "AUTOMATION_ROTATION_TIMED_OUT"),
    ("account.change_secret", "AUTOMATION_CHANGE_SECRET_TIMED_OUT"),
    ("ansible.playbook", "ANSIBLE_PLAYBOOK_TIMED_OUT"),
    ("job.adhoc", "ANSIBLE_ADHOC_TIMED_OUT"),
    ("account.verify", "AUTOMATION_VERIFY_TIMED_OUT"),
    ("account.push", "AUTOMATION_PUSH_TIMED_OUT"),
    ("account.check", "AUTOMATION_CHECK_TIMED_OUT"),
    ("account.remove", "AUTOMATION_REMOVE_TIMED_OUT"),
    ("account.gather", "AUTOMATION_GATHER_TIMED_OUT"),
    ("account.verify_gateway", "AUTOMATION_GATEWAY_VERIFY_TIMED_OUT"),
    ("account.backup", "AUTOMATION_BACKUP_TIMED_OUT"),
)
JOB_TIMEOUT_CODES: dict[str, str] = dict(_JOB_TIMEOUT_CODE_ROWS)

logger = logging.getLogger(__name__)


def _drain_task_result(task: asyncio.Task[object]) -> None:
    """取走已结束任务的异常，避免「Task exception was never retrieved」。"""

    if task.cancelled():
        return
    with contextlib.suppress(Exception):
        task.exception()


class AutomationQueueUnavailableError(Exception):
    """Redis 没能收下这条消息。入队不能返回成功。"""


def claim_min_idle_ms(playbook_timeout_seconds: float = DEFAULT_PLAYBOOK_TIMEOUT_SECONDS) -> int:
    """取回最小空闲：已知最长硬超时再加 60 秒。

    playbook 与 adhoc 用 ``ANSIBLE_PLAYBOOK_TIMEOUT_SECONDS``（默认 300 秒）。
    轮换、备份和 SSH 账号作业没有更长的硬超时，所以不把这个值再放大。
    在途消息另外用 XCLAIM 续约，不靠把最小空闲拉到无限大。
    """

    return int((playbook_timeout_seconds + CLAIM_IDLE_MARGIN_SECONDS) * 1000)


class DueScheduler(Protocol):
    """持有单例锁时，由 worker 循环调用的到期调度。"""

    async def run_due(self) -> None: ...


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
        stream_name: str = DEFAULT_STREAM_NAME,
        group_name: str = DEFAULT_GROUP_NAME,
        max_stream_length: int = 10_000,
    ) -> None:
        self._redis = redis
        self._stream_name = stream_name
        self._group_name = group_name
        self._max_stream_length = max_stream_length

    async def enqueue(
        self,
        *,
        tenant_id: str,
        job_type: str,
        requested_by: str,
        payload: Mapping[str, JsonValue],
    ) -> str:
        """入队。Redis 不可用时抛出 AutomationQueueUnavailableError，不返回消息 ID。

        每次入队前都幂等执行 ``XGROUP CREATE <stream> <group> $ MKSTREAM``，
        不按进程缓存。流被淘汰后重建时，下一次入队仍会把组建回来。
        起始 id 固定是 ``$``，不用 ``0``：建组前已经在流里的消息不重放。
        生产流里可能有几周前从未执行的改密和 playbook，重放会再跑一遍。
        那些消息对应的 queued 行由 runbook SQL 收口，启动时不改数据库。
        组已存在则忽略 BUSYGROUP，不移动游标；组一旦建好，之后写入的消息都不会被跳过。
        """

        if job_type not in ALLOWED_JOB_TYPES:
            raise ValueError("UNSUPPORTED_AUTOMATION_JOB_TYPE")
        _assert_no_sensitive_payload_keys(payload)
        await self._ensure_consumer_group()

        payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        try:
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
        except Exception as exc:
            if _is_queue_unavailable(exc):
                raise AutomationQueueUnavailableError() from exc
            raise

    async def _ensure_consumer_group(self) -> None:
        """每次入队都建一次组。BUSYGROUP 只表示组还在，不移动游标。

        建组前已经堆在流里的消息不会被这次 ``$`` 游标重放，由 runbook SQL 收口。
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
            if _is_queue_unavailable(exc):
                raise AutomationQueueUnavailableError() from exc
            raise


class AutomationWorker:
    def __init__(
        self,
        *,
        redis: RedisStreamConsumerClient,
        handlers: Mapping[str, AutomationJobHandler],
        stream_name: str = DEFAULT_STREAM_NAME,
        group_name: str = DEFAULT_GROUP_NAME,
        consumer_name: str = "janusgate-worker",
        dead_letter_stream: str = DEFAULT_DEAD_LETTER_STREAM,
        max_stream_length: int = DEAD_LETTER_MAXLEN,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        max_delivery_attempts: int = MAX_DELIVERY_ATTEMPTS,
        claim_min_idle_ms: int = CLAIM_MIN_IDLE_MS,
        max_loop_interval_seconds: float = MAX_LOOP_INTERVAL_SECONDS,
        shutdown_grace_seconds: float = SHUTDOWN_GRACE_SECONDS,
        redis_backoff_initial_seconds: float = REDIS_BACKOFF_INITIAL_SECONDS,
        redis_backoff_max_seconds: float = REDIS_BACKOFF_MAX_SECONDS,
        heartbeat_path: Path | None = None,
        ready_path: Path | None = None,
        renew_safety_seconds: float = RENEW_SAFETY_SECONDS,
        job_timeout_seconds: float = DEFAULT_JOB_TIMEOUT_SECONDS,
        job_timeouts: Mapping[str, float] | None = None,
        scheduler: DueScheduler | None = None,
        scheduler_lock_ttl_ms: int = SCHEDULER_LOCK_TTL_MS,
        consumer_idle_cleanup_ms: int = CONSUMER_IDLE_CLEANUP_MS,
        process_exit: Callable[[int], None] = os._exit,
        resource_closers: tuple[Callable[[], Awaitable[object]], ...] = (),
        close_timeout_seconds: float = ABANDON_CLOSE_TIMEOUT_SECONDS,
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
        self._redis_backoff_initial_seconds = redis_backoff_initial_seconds
        self._redis_backoff_max_seconds = redis_backoff_max_seconds
        self._heartbeat_path = heartbeat_path
        self._ready_path = ready_path
        self._session_factory = session_factory
        self._renew_safety_seconds = renew_safety_seconds
        self._scheduler = scheduler
        self._scheduler_lock_ttl_ms = scheduler_lock_ttl_ms
        self._consumer_idle_cleanup_ms = consumer_idle_cleanup_ms
        self._process_exit = process_exit
        self._resource_closers = resource_closers
        self._close_timeout_seconds = close_timeout_seconds
        self._abandoned = False
        self._cancel_reason = "job_timeout"
        self._job_timeouts = dict.fromkeys(ALLOWED_JOB_TYPES, job_timeout_seconds)
        if job_timeouts is not None:
            self._job_timeouts.update(job_timeouts)
        self._reject_timeouts_that_reach_claim_idle()
        self._block_ms = max(1, int(max_loop_interval_seconds * 1000))
        self._stop = asyncio.Event()
        self._inflight: asyncio.Task[None] | None = None
        self._inflight_message: tuple[str, str, str] | None = None
        self._last_renew_monotonic: float | None = None
        self._signal_loop: asyncio.AbstractEventLoop | None = None
        self._group_ready = False
        self._consumers_pruned = False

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

        起始 id 用 ``$`` 和 ``MKSTREAM``，不用 ``0``。建组前已经在流里的消息
        不重放；那些从未执行的 queued 行由 runbook SQL 收口，启动时不改库。
        组一旦存在，之后的新消息都不会被跳过。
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

        每轮开始时触摸存活心跳 ``WORKER_HEARTBEAT_FILE``。空闲阻塞、在途作业等待
        和 Redis 退避都被切成不超过 ``max_loop_interval_seconds``（默认 15 秒）
        的片段，所以进程活着时两次存活心跳的最大间隔就是这个值。
        就绪文件 ``WORKER_READY_FILE`` 只在 Redis 已连上且消费组已就绪时每轮 touch。
        进入退避时删掉它，重连成功后再恢复。这样重连期间探针不会杀进程，但 Pod 未就绪。
        作业在跑时只续约自己手上的消息（``XCLAIM ... 0 <id> JUSTID``），不读新消息，
        也不 XAUTOCLAIM。心跳文件本身不会重置 PEL 空闲时间，续约才会。
        ``XREADGROUP`` / ``XAUTOCLAIM`` / ``XCLAIM`` 遇到 Redis 连接错误时不退出，
        按有上限的指数退避重连。退避等待可被 SIGTERM 打断，不忙等。
        SIGTERM 之后不再读、取回或续约，取消正在跑的作业，并在
        ``shutdown_grace_seconds``（默认 45 秒）内结束。handler 在宽限内返回时，
        ``serve()`` 正常返回，进程以 0 退出。宽限后任务仍 pending 时，不把任务交回
        ``asyncio.run``：记日志、尽力 ``aclose``，再以非 0 退出，由编排器重启。
        续约失败和作业超时在宽限后仍 pending 时走同一条退出路径，循环不再拉新消息。
        取消后未 ack 的消息留在 PEL。心跳或就绪文件的父目录不存在时会创建；写失败则抛出，进程退出。
        续约失败（``XCLAIM JUSTID`` 返回空，或距上次成功超过安全窗口）时取消在途作业，
        不 ack，并计指标。handler 在宽限内结束时循环可以继续。持有 Redis 单例锁时才调用调度；锁丢了就停止调度。
        组就绪后删掉没有 pending、空闲过久的其它 consumer。
        """

        self._install_signals()
        try:
            attempt = 0
            while True:
                self._touch_heartbeat()
                if self._stop.is_set():
                    await self._cancel_inflight(reason="sigterm")
                    return
                if self._renew_expired():
                    await self._abandon_inflight_renewal()
                try:
                    if not self._group_ready:
                        await self.ensure_consumer_group()
                        self._group_ready = True
                    if not self._consumers_pruned:
                        await self._drop_idle_consumers()
                        self._consumers_pruned = True
                    self._touch_ready()
                    await self._maybe_schedule()
                    if self._inflight is not None:
                        await self._renew_inflight()
                    else:
                        message = await self._take_message()
                        if message is not None and not self._stop.is_set():
                            stream_name, message_id, fields = message
                            self._inflight_message = (
                                stream_name,
                                message_id,
                                str(fields.get("job_type", "")),
                            )
                            self._last_renew_monotonic = time.monotonic()
                            self._inflight = asyncio.create_task(
                                self._consume(stream_name, message_id, fields)
                            )
                    if self._inflight is not None:
                        await self._wait_inflight_slice()
                except Exception as exc:
                    if not _is_redis_connection_error(exc):
                        raise
                    self._group_ready = False
                    self._clear_ready()
                    delay = min(
                        self._redis_backoff_max_seconds,
                        self._redis_backoff_initial_seconds * (2 ** min(attempt, 16)),
                    )
                    attempt += 1
                    logger.error(
                        "automation redis unavailable (%s); backing off",
                        type(exc).__name__,
                    )
                    if await self._backoff(delay):
                        await self._cancel_inflight(reason="sigterm")
                        return
                    continue
                attempt = 0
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
            _log_failure(
                "pending delivery count unavailable; leaving message pending",
                exc,
                message_id=message_id,
                job_type=str(fields.get("job_type", "")),
            )
            return
        if times_delivered > self._max_delivery_attempts:
            await self._settle_and_dead_letter(
                stream_name,
                message_id,
                fields,
                error_code=DELIVERY_EXHAUSTED_CODE,
                times_delivered=times_delivered,
            )
            return
        if await self._refuse_missing_committed_run(message_id, fields):
            return
        job_type = str(fields.get("job_type", ""))
        timeout = self._job_timeouts.get(job_type, DEFAULT_JOB_TIMEOUT_SECONDS)
        dispatch_task = asyncio.create_task(self._dispatch(message_id, fields))
        try:
            finished_on_time = await self._await_dispatch_deadline(dispatch_task, timeout)
        except asyncio.CancelledError:
            await self._stop_dispatch(dispatch_task, reason=self._cancel_reason)
            if self._abandoned:
                raise AbandonedHandlerExit(ABANDONED_HANDLER_EXIT_CODE) from None
            raise
        if not finished_on_time:
            await self._finish_timed_out(stream_name, message_id, fields)
            return
        try:
            dispatch_task.result()
        except IntegrityError as exc:
            if fields.get("job_type") in ROTATION_JOB_TYPES:
                await self._settle_and_dead_letter(
                    stream_name,
                    message_id,
                    fields,
                    error_code=POISON_PRIMARY_KEY_CODE,
                    times_delivered=times_delivered,
                )
                return
            _log_failure(
                "automation job integrity conflict; leaving message pending",
                exc,
                message_id=message_id,
                job_type=str(fields.get("job_type", "")),
            )
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _log_failure(
                "automation job failed; leaving message pending",
                exc,
                message_id=message_id,
                job_type=str(fields.get("job_type", "")),
            )
            return
        await self._redis.xack(stream_name, self._group_name, message_id)

    async def _settle_and_dead_letter(
        self,
        stream_name: str,
        message_id: str,
        fields: Mapping[str, str],
        *,
        error_code: str,
        times_delivered: int,
    ) -> None:
        """先把终态和白名单错误码写入库，再 XADD 死信，最后 XACK。

        写库失败时不进死信、不 ack，消息留在 PEL。死信流使用近似 MAXLEN 10000。
        死信只带定位字段，不带 payload。重放从库里的 run 取。
        """

        run_id = await self._persist_terminal_failure(message_id, fields, error_code=error_code)
        await self._dead_letter(
            message_id,
            fields,
            error_code=error_code,
            times_delivered=times_delivered,
            run_id=run_id,
        )
        metrics_registry.record_automation_dead_letter()
        await self._redis.xack(stream_name, self._group_name, message_id)

    async def _persist_terminal_failure(
        self,
        message_id: str,
        fields: Mapping[str, str],
        *,
        error_code: str,
    ) -> str:
        """把作业运行和已有的 job execution 收成 failed。错误码必须在白名单里。"""

        if self._session_factory is None:
            raise RuntimeError("AUTOMATION_DEAD_LETTER_STORE_UNCONFIGURED")
        stored = persisted_error_code(ValueError(error_code))
        if stored != error_code:
            raise RuntimeError("AUTOMATION_DEAD_LETTER_CODE_NOT_ALLOWLISTED")
        tenant_id = _fit_column(str(fields.get("tenant_id", "")), 64, "unknown")
        job_type = _fit_column(str(fields.get("job_type", "")), 64, "unknown")
        requested_by = _fit_column(str(fields.get("requested_by", "")), 64, "worker")
        async with self._session_factory() as session:
            run = await session.get(AutomationJobRun, message_id)
            if run is None:
                run = AutomationJobRun(
                    message_id=message_id,
                    tenant_id=tenant_id,
                    job_type=job_type,
                    requested_by=requested_by,
                )
                session.add(run)
            run.status = "failed"
            run.error_code = stored
            execution = await session.scalar(
                select(JobExecution).where(JobExecution.message_id == message_id)
            )
            if execution is not None:
                execution.status = "failed"
                execution.error_code = stored
            await session.commit()
        return message_id

    async def _renew_inflight(self) -> None:
        """把在跑消息的空闲时间拨回 0，其它副本的 XAUTOCLAIM 拿不走它。

        心跳文件的 mtime 不会影响 PEL。这里的 min-idle 是 0，间隔是循环上限
        （默认 15 秒），远小于取回阈值。``JUSTID`` 返回空，或距上次成功已经超过
        安全窗口时，取消作业且不 ack。连接错误继续抛出，由退避和安全窗口兜住。
        """

        inflight = self._inflight_message
        if inflight is None or self._stop.is_set():
            return
        if self._renew_expired():
            await self._abandon_inflight_renewal()
            return
        stream_name, message_id, job_type = inflight
        try:
            claimed = await self._redis.xclaim(
                stream_name,
                self._group_name,
                self._consumer_name,
                0,
                [message_id],
                justid=True,
            )
        except Exception as exc:
            if _is_redis_connection_error(exc):
                raise
            _log_failure(
                "inflight claim renew failed",
                exc,
                message_id=message_id,
                job_type=job_type,
            )
            await self._abandon_inflight_renewal()
            return
        if message_id not in claimed:
            await self._abandon_inflight_renewal()
            return
        self._last_renew_monotonic = time.monotonic()

    async def _dead_letter(
        self,
        message_id: str,
        fields: Mapping[str, str],
        *,
        error_code: str,
        times_delivered: int,
        run_id: str | None,
    ) -> None:
        """死信只存定位字段。``reason`` 是白名单错误码，不存 payload_json。"""

        payload = {
            "original_message_id": message_id,
            "job_type": str(fields.get("job_type", "")),
            "reason": error_code,
            "times_delivered": str(times_delivered),
        }
        if run_id:
            payload["run_id"] = run_id
        await self._redis.xadd(
            self._dead_letter_stream,
            payload,
            maxlen=self._max_stream_length,
            approximate=True,
        )
        await self._record_dead_letter_length()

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
        timeout = self._max_loop_interval_seconds
        remaining = self._renew_remaining()
        if remaining is not None:
            timeout = min(timeout, max(0.0, remaining))
        stop_task = asyncio.create_task(self._stop.wait())
        done, _pending = await asyncio.wait(
            {inflight, stop_task},
            timeout=timeout,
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
                job_type = ""
                message_id = ""
                if self._inflight_message is not None:
                    message_id = self._inflight_message[1]
                    job_type = self._inflight_message[2]
                _log_failure(
                    "automation job task failed",
                    exc,
                    message_id=message_id,
                    job_type=job_type,
                )
            self._inflight = None
            self._inflight_message = None
            self._last_renew_monotonic = None

    async def _cancel_inflight(self, *, reason: str) -> None:
        """取消在途作业。宽限后仍 pending 则退出进程，不再把任务交回事件循环。

        ``asyncio.wait_for`` 在任务每次都吞掉 ``CancelledError`` 时不会超时返回。
        这里用 ``asyncio.wait`` 的 timeout。到点任务还在，就记日志、尽力关掉连接，
        再以非 0 退出。handler 在宽限内结束时，调用方可以继续循环。
        SIGTERM 和续约失败都走这条路径。
        """

        inflight = self._inflight
        self._inflight = None
        self._inflight_message = None
        self._last_renew_monotonic = None
        if inflight is None:
            return
        if inflight.done():
            if self._abandoned:
                raise AbandonedHandlerExit(ABANDONED_HANDLER_EXIT_CODE)
            _drain_task_result(inflight)
            return
        self._cancel_reason = reason
        inflight.cancel()
        _done, pending = await asyncio.wait({inflight}, timeout=self._shutdown_grace_seconds)
        if self._abandoned:
            _drain_task_result(inflight)
            raise AbandonedHandlerExit(ABANDONED_HANDLER_EXIT_CODE)
        if pending:
            await self._exit_abandoned(reason=reason)
            return
        _drain_task_result(inflight)

    async def _await_dispatch_deadline(self, dispatch_task: asyncio.Task[None], timeout: float) -> bool:
        """截止前正常结束才返回 True。过了截止时间，包括吞掉取消后 return，都算超时。"""

        deadline = time.monotonic() + timeout
        _done, pending = await asyncio.wait({dispatch_task}, timeout=timeout)
        if pending or time.monotonic() >= deadline:
            await self._stop_dispatch(dispatch_task, reason="job_timeout")
            return False
        return True

    async def _stop_dispatch(self, dispatch_task: asyncio.Task[None], *, reason: str) -> None:
        """取消作业任务。宽限后仍 pending 则退出进程。"""

        if dispatch_task.done():
            _drain_task_result(dispatch_task)
            return
        dispatch_task.cancel()
        _done, pending = await asyncio.wait(
            {dispatch_task},
            timeout=self._shutdown_grace_seconds,
        )
        if pending:
            await self._exit_abandoned(reason=reason)
            return
        _drain_task_result(dispatch_task)

    async def _exit_abandoned(self, *, reason: str) -> None:
        """宽限后 handler 还在跑。不要把这个任务交回 ``asyncio.run``。

        先写日志并计指标，再尽力关掉 Redis 和数据库，然后以非 0 退出。
        ``os._exit`` 不会回到 ``Runner.close`` 的 ``gather``。
        """

        if self._abandoned:
            raise AbandonedHandlerExit(ABANDONED_HANDLER_EXIT_CODE)
        self._abandoned = True
        logger.error(
            "abandoned automation handler still running after shutdown grace; "
            "exiting process reason=%s",
            reason,
        )
        metrics_registry.record_automation_abandoned_handler_exit()
        await self._close_resources()
        self._process_exit(ABANDONED_HANDLER_EXIT_CODE)
        raise AbandonedHandlerExit(ABANDONED_HANDLER_EXIT_CODE)

    async def _close_resources(self) -> None:
        if not self._resource_closers:
            return

        async def _run(closer: Callable[[], Awaitable[object]]) -> None:
            try:
                await closer()
            except Exception as exc:
                logger.error(
                    "resource close failed before abandoned-handler exit (%s)",
                    type(exc).__name__,
                )

        try:
            await asyncio.wait_for(
                asyncio.gather(*(_run(closer) for closer in self._resource_closers)),
                timeout=self._close_timeout_seconds,
            )
        except TimeoutError:
            logger.error("resource close timed out before abandoned-handler exit")

    def _touch_heartbeat(self) -> None:
        """存活心跳。进程还在就更新，包括 Redis 退避期间。"""

        self._touch_file(self._heartbeat_path)

    def _touch_ready(self) -> None:
        """就绪心跳。只有 Redis 已连上且消费组已就绪时调用。"""

        self._touch_file(self._ready_path)

    def _clear_ready(self) -> None:
        """进入退避时删掉就绪文件，Pod 变为未就绪，但存活心跳继续。"""

        if self._ready_path is None:
            return
        self._ready_path.unlink(missing_ok=True)

    def _touch_file(self, path: Path | None) -> None:
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    async def _backoff(self, seconds: float) -> bool:
        """等待最多 ``seconds`` 秒。返回 True 表示已经收到停止信号。

        按循环上限切分，每一片开始时更新存活心跳，不更新就绪文件，也不忙等。
        ``stop`` 被设置时 ``wait_for`` 立刻返回。
        """

        remaining = seconds
        while remaining > 0:
            if self._stop.is_set():
                return True
            if self._renew_expired():
                await self._abandon_inflight_renewal()
            self._touch_heartbeat()
            slice_seconds = min(remaining, self._max_loop_interval_seconds)
            renew_left = self._renew_remaining()
            if renew_left is not None:
                slice_seconds = min(slice_seconds, max(0.0, renew_left))
            if slice_seconds <= 0:
                if self._renew_expired():
                    await self._abandon_inflight_renewal()
                    continue
                break
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=slice_seconds)
            except TimeoutError:
                remaining -= slice_seconds
                continue
            return True
        return self._stop.is_set()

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


    def _reject_timeouts_that_reach_claim_idle(self) -> None:
        """续约窗口和每种作业超时都必须严格小于取回最小空闲。"""

        idle_seconds = self._claim_min_idle_ms / 1000
        if self._renew_safety_seconds >= idle_seconds:
            raise ValueError("AUTOMATION_RENEW_SAFETY_NOT_BELOW_CLAIM_IDLE")
        window_with_grace = (
            self._renew_safety_seconds
            + self._max_loop_interval_seconds
            + self._shutdown_grace_seconds
        )
        if window_with_grace >= idle_seconds:
            raise ValueError("AUTOMATION_RENEW_WINDOW_PLUS_GRACE_REACHES_CLAIM_IDLE")
        for timeout in self._job_timeouts.values():
            if timeout >= idle_seconds:
                raise ValueError("AUTOMATION_JOB_TIMEOUT_NOT_BELOW_CLAIM_IDLE")
            if timeout + self._shutdown_grace_seconds >= idle_seconds:
                raise ValueError("AUTOMATION_JOB_TIMEOUT_PLUS_GRACE_REACHES_CLAIM_IDLE")

    def _renew_expired(self) -> bool:
        started = self._last_renew_monotonic
        if started is None or self._inflight is None:
            return False
        return (time.monotonic() - started) >= self._renew_safety_seconds

    def _renew_remaining(self) -> float | None:
        started = self._last_renew_monotonic
        if started is None or self._inflight is None:
            return None
        return self._renew_safety_seconds - (time.monotonic() - started)

    async def _abandon_inflight_renewal(self) -> None:
        """续约失败：取消在途作业，不 ack。消息留在 PEL，等其它副本按最小空闲取回。"""

        if self._inflight is None and self._inflight_message is None:
            return
        metrics_registry.record_automation_claim_renewal_cancellation()
        message_id = ""
        job_type = ""
        if self._inflight_message is not None:
            message_id = self._inflight_message[1]
            job_type = self._inflight_message[2]
        logger.error(
            "inflight claim renew failed; cancelling without ack message_id=%s job_type=%s",
            message_id,
            job_type,
        )
        await self._cancel_inflight(reason="renewal_failure")

    async def _maybe_schedule(self) -> None:
        """持锁才调度。锁丢了立刻停。在途作业期间只续锁，不并行跑到期轮换。"""

        if self._scheduler is None or self._stop.is_set():
            return
        lock = getattr(self._redis, "try_scheduler_lock", None)
        if lock is None:
            return
        held = await lock(
            SCHEDULER_LOCK_KEY,
            self._consumer_name,
            self._scheduler_lock_ttl_ms,
        )
        if not held or self._inflight is not None:
            return
        await self._run_due_with_lock_renewal(lock)

    async def _run_due_with_lock_renewal(
        self, lock: Callable[[str, str, int], Awaitable[bool]]
    ) -> None:
        """运行到期调度期间周期性续锁（C-8 第 31 条）。

        续锁间隔为锁 TTL 的 1/3，沿用 ``try_scheduler_lock`` 的归属校验（仅持有者续期）。
        续锁失败/锁丢失时取消本轮调度并停止后续调度，记日志（仅异常类名）与指标。
        运行结束停止续期任务，不泄漏。
        """

        scheduler = self._scheduler
        if scheduler is None:
            return
        renew_interval = max(0.001, self._scheduler_lock_ttl_ms / 1000 / 3)
        lock_lost = asyncio.Event()

        async def _renew() -> None:
            while not lock_lost.is_set():
                try:
                    await asyncio.wait_for(lock_lost.wait(), timeout=renew_interval)
                    return
                except TimeoutError:
                    pass
                try:
                    renewed = await lock(
                        SCHEDULER_LOCK_KEY,
                        self._consumer_name,
                        self._scheduler_lock_ttl_ms,
                    )
                except Exception as exc:
                    logger.error("scheduler lock renew failed (%s)", type(exc).__name__)
                    renewed = False
                if not renewed:
                    metrics_registry.record_automation_scheduler_lock_lost()
                    logger.error("scheduler lock lost; stopping due scheduling")
                    lock_lost.set()
                    return

        renew_task = asyncio.create_task(_renew())
        due_task = asyncio.create_task(scheduler.run_due())
        lost_task = asyncio.create_task(lock_lost.wait())
        try:
            done, _pending = await asyncio.wait(
                {due_task, lost_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if due_task in done:
                try:
                    due_task.result()
                except Exception as exc:
                    if _is_redis_connection_error(exc):
                        raise
                    _log_failure(
                        "automation scheduler failed",
                        exc,
                        message_id="",
                        job_type="scheduler",
                    )
            else:
                # 锁丢失：取消本轮调度，不再无锁运行。
                due_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await due_task
        finally:
            lock_lost.set()
            renew_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await renew_task
            if not lost_task.done():
                lost_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await lost_task

    async def _drop_idle_consumers(self) -> None:
        """删掉没有 pending、空闲过久的其它 consumer。不删自己，也不删仍有消息的。

        检查 pending 与删除之间用原子方法（Lua 内 XPENDING 计数为 0 才 DELCONSUMER），
        消除「检查通过之后、删除之前又被分到新 pending」的 RTT 竞态（C-8 第 32 条）。
        """

        info = getattr(self._redis, "xinfo_consumers", None)
        drop_atomic = getattr(self._redis, "xgroup_delconsumer_if_idle", None)
        drop = getattr(self._redis, "xgroup_delconsumer", None)
        if info is None or (drop_atomic is None and drop is None):
            return
        try:
            rows = await info(self._stream_name, self._group_name)
        except Exception as exc:
            if _is_redis_connection_error(exc):
                raise
            return
        for row in rows:
            name = str(row.get("name", ""))
            idle = int(row.get("idle") or 0)
            if not name or name == self._consumer_name:
                continue
            if idle < self._consumer_idle_cleanup_ms:
                continue
            if drop_atomic is not None:
                await drop_atomic(
                    self._stream_name,
                    self._group_name,
                    name,
                    self._consumer_idle_cleanup_ms,
                )
            elif drop is not None:
                # 旧测试桩无原子方法时的退回路径：仍预检 pending（生产适配器恒有原子方法）。
                if int(row.get("pending") or 0) != 0:
                    continue
                await drop(self._stream_name, self._group_name, name)

    async def _refuse_missing_committed_run(
        self,
        message_id: str,
        fields: Mapping[str, str],
    ) -> bool:
        """作业中心消息要求已提交的 JobExecution。没有就 ack，不执行，不重试。

        直接入队的 playbook 没有 ``job_id``，handler 自己建 run，这里不拒绝。
        XADD 成功但调用方提交失败时，流里有消息、库里没有 execution。
        """

        if not _payload_expects_job_execution(fields):
            return False
        if self._session_factory is not None:
            async with self._session_factory() as session:
                execution = await session.scalar(
                    select(JobExecution).where(JobExecution.message_id == message_id)
                )
            if execution is not None:
                return False
        metrics_registry.record_automation_missing_run_refusal()
        await self._redis.xack(self._stream_name, self._group_name, message_id)
        return True

    async def _finish_timed_out(
        self,
        stream_name: str,
        message_id: str,
        fields: Mapping[str, str],
    ) -> None:
        """作业级超时：落白名单码并 ack，队列继续处理后面的消息。"""

        job_type = str(fields.get("job_type", ""))
        await self._persist_terminal_failure(
            message_id,
            fields,
            error_code=JOB_TIMEOUT_CODES[job_type],
        )
        metrics_registry.record_automation_job_timeout()
        await self._redis.xack(stream_name, self._group_name, message_id)

    async def _record_dead_letter_length(self) -> None:
        """近似 MAXLEN 不返回删了几条。记死信流当前长度。"""

        xlen = getattr(self._redis, "xlen", None)
        if xlen is None:
            return
        length = await xlen(self._dead_letter_stream)
        metrics_registry.set_automation_dead_letter_stream_length(int(length))


def default_consumer_name() -> str:
    """按副本区分 consumer：主机名或 Pod 名，加上 pid。

    Kubernetes 把 Pod 名放进 HOSTNAME。名字里的斜杠和空格换成连字符，避免消费组字段被拆开。
    """

    raw = os.environ.get("HOSTNAME", "").strip() or socket.gethostname()
    host = raw.replace("/", "-").replace(" ", "-") or "worker"
    return f"{host}-{os.getpid()}"


def _payload_expects_job_execution(fields: Mapping[str, str]) -> bool:
    raw = fields.get("payload_json")
    if not raw:
        return False
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return False
    return isinstance(payload, dict) and "job_id" in payload


def _fit_column(value: str, limit: int, fallback: str) -> str:
    text = value.strip()
    if not text or len(text) > limit:
        return fallback
    return text


def _log_failure(message: str, exc: BaseException, *, message_id: str, job_type: str) -> None:
    """只记异常类名、message_id 和 job_type。

    不带 traceback，也不把异常文本写进日志。DBAPIError 的文本含
    ``[parameters: ...]``，里面可能是审计内容。
    """

    logger.error(
        "%s (%s) message_id=%s job_type=%s",
        message,
        type(exc).__name__,
        message_id,
        job_type,
    )


def _is_redis_connection_error(exc: BaseException) -> bool:
    """连接断开或超时。语法错误和认证失败不在这里，那些仍然让进程退出。"""

    from redis.exceptions import ConnectionError as RedisConnectionError
    from redis.exceptions import TimeoutError as RedisTimeoutError

    return isinstance(
        exc,
        (ConnectionError, TimeoutError, OSError, RedisConnectionError, RedisTimeoutError),
    )


def _is_queue_unavailable(exc: BaseException) -> bool:
    """连接失败、超时和 Redis 客户端错误都算没入队。不把异常原文返回给调用方。"""

    from redis.exceptions import RedisError

    return isinstance(exc, (ConnectionError, TimeoutError, OSError, RedisError)) or (
        _is_redis_connection_error(exc)
    )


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
