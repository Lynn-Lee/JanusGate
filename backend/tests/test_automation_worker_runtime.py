"""生产 AutomationWorker 入口：消费组、取回、死信、去重、SIGTERM 和本地 Vault。"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.audits.service import audit_service
from app.api.audits.typed import record_job_terminal
from app.core.config import Settings
from app.core.database import Base
from app.models.account import Account
from app.models.asset import Asset, Platform
from app.models.automation import AutomationJobAuditKey, AutomationJobRun
from app.observability.metrics import metrics_registry
from app.services.ansible_playbook import AnsiblePlaybookWorkerHandler
from app.services.automation_worker import (
    ALLOWED_JOB_TYPES,
    CLAIM_MIN_IDLE_MS,
    DEFAULT_HEARTBEAT_FILE,
    DEFAULT_READY_FILE,
    MAX_DELIVERY_ATTEMPTS,
    MAX_LOOP_INTERVAL_SECONDS,
    REDIS_BACKOFF_INITIAL_SECONDS,
    REDIS_BACKOFF_MAX_SECONDS,
    SHUTDOWN_GRACE_SECONDS,
    AbandonedHandlerExit,
    AutomationJobQueue,
    AutomationQueueUnavailableError,
    AutomationWorker,
    claim_min_idle_ms,
    default_consumer_name,
)
from app.services.credential_rotation import (
    CredentialRotateWorkerHandler,
    VaultBoundCredentialRotator,
)
from app.services.persisted_error_code import persisted_error_code
from app.worker.__main__ import ensure_worker_write_roots
from app.worker.assembly import build_automation_handlers


class _FakeRedis:
    def __init__(self) -> None:
        self.group_creates: list[tuple[str, str, str, bool]] = []
        self.reads: list[str] = []
        self.acks: list[str] = []
        self.dead: list[dict[str, str]] = []
        self.claims: list[tuple[str, dict[str, str]]] = []
        self.new_messages: list[tuple[str, dict[str, str]]] = []
        self.pending: dict[str, int] = {}
        self.busygroup = False
        self.group_error: Exception | None = None
        self.xclaims: list[dict[str, object]] = []
        self.autoclaim_calls: list[tuple[str, int]] = []
        self.read_failures = 0
        self.renew_failures = 0
        self.idle_ms: dict[str, int] = {}
        self.owner: dict[str, str] = {}
        self.bodies: dict[str, dict[str, str]] = {}
        self.dead_meta: list[tuple[int | None, bool]] = []
        self.events: list[str] = []
        self.session_factory = None
        self.claim_empty = False
        self.consumers: list[dict[str, str | int]] = []
        self.deleted_consumers: list[str] = []
        self.lock_results: list[bool] | None = None
        self.lock_calls = 0

    async def xadd(
        self,
        name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        if self.session_factory is not None and "original_message_id" in fields:
            async with self.session_factory() as session:
                run = await session.get(AutomationJobRun, fields["original_message_id"])
            assert run is not None
            assert run.status == "failed"
            assert run.error_code == fields["reason"]
            assert fields["original_message_id"] not in self.acks
        self.dead.append(dict(fields))
        self.dead_meta.append((maxlen, approximate))
        self.events.append("dead" if "original_message_id" in fields else "xadd")
        return "9-0"

    async def xgroup_create(
        self,
        name: str,
        groupname: str,
        *,
        id: str = "$",
        mkstream: bool = False,
    ) -> None:
        if self.group_error is not None:
            raise self.group_error
        if self.busygroup:
            raise RuntimeError("BUSYGROUP Consumer Group name already exists")
        self.group_creates.append((name, groupname, id, mkstream))
        self.busygroup = True

    async def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        *,
        count: int | None = None,
        block: int | None = None,
    ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
        del groupname, count
        self.reads.append(consumername)
        stream_name = next(iter(streams))
        if self.read_failures:
            self.read_failures -= 1
            raise RedisConnectionError("temporary blip")
        if self.new_messages:
            message = self.new_messages.pop(0)
            message_id, fields = message
            self.idle_ms[message_id] = 0
            self.owner[message_id] = consumername
            self.bodies[message_id] = dict(fields)
            return [(stream_name, [message])]
        await asyncio.sleep((block or 1) / 1000)
        return []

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
        del name, groupname, start_id
        self.autoclaim_calls.append((consumername, min_idle_time))
        if self.claims:
            return [self.claims.pop(0)]
        stolen: list[tuple[str, dict[str, str]]] = []
        for message_id, idle in list(self.idle_ms.items()):
            if idle >= min_idle_time and self.owner.get(message_id) != consumername:
                stolen.append((message_id, dict(self.bodies[message_id])))
                self.owner[message_id] = consumername
                self.idle_ms[message_id] = 0
        return stolen[: count or 1]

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
        del name, groupname
        self.xclaims.append(
            {
                "consumer": consumername,
                "min_idle_time": min_idle_time,
                "ids": list(message_ids),
                "justid": justid,
            }
        )
        if self.renew_failures:
            self.renew_failures -= 1
            raise RedisConnectionError("temporary blip")
        if self.claim_empty:
            return []
        for message_id in message_ids:
            self.idle_ms[message_id] = 0
            self.owner[message_id] = consumername
        return list(message_ids)

    async def times_delivered(self, name: str, groupname: str, message_id: str) -> int:
        del name, groupname
        return self.pending.get(message_id, 1)

    async def xack(self, name: str, groupname: str, message_id: str) -> int:
        del name, groupname
        self.events.append("ack")
        self.acks.append(message_id)
        return 1

    async def xlen(self, name: str) -> int:
        del name
        return len(self.dead)

    async def xinfo_consumers(self, name: str, groupname: str) -> list[dict[str, str | int]]:
        del name, groupname
        return list(self.consumers)

    async def xgroup_delconsumer(self, name: str, groupname: str, consumername: str) -> int:
        del name, groupname
        self.deleted_consumers.append(consumername)
        return 1

    async def xgroup_delconsumer_if_idle(
        self, name: str, groupname: str, consumername: str, min_idle_ms: int
    ) -> int:
        # 模拟 Lua 原子检查+删除：仅当该 consumer pending==0 且 idle>=阈值才删。
        del name, groupname
        for row in self.consumers:
            if row.get("name") == consumername:
                if int(row.get("pending") or 0) != 0:
                    return 0
                if int(row.get("idle") or 0) < min_idle_ms:
                    return 0
                break
        self.deleted_consumers.append(consumername)
        return 1

    async def try_scheduler_lock(self, key: str, owner: str, ttl_ms: int) -> bool:
        del key, owner, ttl_ms
        self.lock_calls += 1
        if not self.lock_results:
            return False
        return self.lock_results.pop(0)


def _message(message_id: str, job_type: str = "asset.scan") -> tuple[str, dict[str, str]]:
    return (
        message_id,
        {
            "tenant_id": "tenant-a",
            "job_type": job_type,
            "requested_by": "user-1",
            "payload_json": '{"asset_id":1,"scan_profile":"ssh-baseline"}',
            "payload_format": "json",
        },
    )


def _exit_raiser() -> tuple[list[int], object]:
    codes: list[int] = []

    def _exit(code: int) -> None:
        codes.append(code)
        raise AbandonedHandlerExit(code)

    return codes, _exit


def _worker(
    redis: _FakeRedis,
    handler,
    *,
    heartbeat: Path,
    consumer_name: str = "pod-a-1",
    session_factory=None,
    ready: Path | None = None,
    redis_backoff_initial_seconds: float = 0.01,
    redis_backoff_max_seconds: float = 0.05,
    renew_safety_seconds: float = 300.0,
    job_timeout_seconds: float = 300.0,
    shutdown_grace_seconds: float = 0.3,
    scheduler=None,
    process_exit=None,
    resource_closers=(),
) -> AutomationWorker:
    return AutomationWorker(
        redis=redis,
        handlers={"asset.scan": handler, "credential.rotate": handler, "ansible.playbook": handler},
        consumer_name=consumer_name,
        heartbeat_path=heartbeat,
        ready_path=ready,
        session_factory=session_factory,
        max_loop_interval_seconds=0.05,
        shutdown_grace_seconds=shutdown_grace_seconds,
        max_delivery_attempts=MAX_DELIVERY_ATTEMPTS,
        redis_backoff_initial_seconds=redis_backoff_initial_seconds,
        redis_backoff_max_seconds=redis_backoff_max_seconds,
        renew_safety_seconds=renew_safety_seconds,
        job_timeout_seconds=job_timeout_seconds,
        scheduler=scheduler,
        process_exit=os._exit if process_exit is None else process_exit,
        resource_closers=resource_closers,
    )


async def _serve_one(worker: AutomationWorker, redis: _FakeRedis) -> None:
    original = worker._consume

    async def _stop_after(stream_name: str, message_id: str, fields: dict[str, str]) -> None:
        await original(stream_name, message_id, fields)
        worker.request_stop()

    worker._consume = _stop_after  # type: ignore[method-assign]
    await worker.serve()


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def test_loop_bounds_are_inside_the_deploy_probes() -> None:
    assert MAX_LOOP_INTERVAL_SECONDS == 15
    assert SHUTDOWN_GRACE_SECONDS == 45
    assert MAX_LOOP_INTERVAL_SECONDS < 60
    assert CLAIM_MIN_IDLE_MS == 360_000
    assert claim_min_idle_ms() == 360_000
    assert REDIS_BACKOFF_INITIAL_SECONDS == 1.0
    assert REDIS_BACKOFF_MAX_SECONDS == 30.0
    assert DEFAULT_HEARTBEAT_FILE == "/tmp/janusgate-worker.heartbeat"
    assert DEFAULT_READY_FILE == "/tmp/janusgate-worker.ready"


def test_consumer_name_uses_hostname_and_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOSTNAME", "janusgate-worker-0")
    assert default_consumer_name() == f"janusgate-worker-0-{os.getpid()}"
    monkeypatch.delenv("HOSTNAME")
    assert default_consumer_name() == f"{socket.gethostname()}-{os.getpid()}"


def test_write_roots_reject_paths_outside_tmp() -> None:
    ensure_worker_write_roots(
        heartbeat_file=Path("/tmp/janusgate-worker.heartbeat"),
        ready_file=Path("/tmp/janusgate-worker.ready"),
        ansible_runtime_root=Path("/tmp/janusgate-ansible-runtime"),
    )
    with pytest.raises(ValueError, match="ANSIBLE_RUNTIME_ROOT must stay under /tmp"):
        ensure_worker_write_roots(
            heartbeat_file=Path("/tmp/janusgate-worker.heartbeat"),
            ready_file=Path("/tmp/janusgate-worker.ready"),
            ansible_runtime_root=Path("/var/lib/janusgate/ansible-runtime"),
        )
    with pytest.raises(ValueError, match="WORKER_HEARTBEAT_FILE must stay under /tmp"):
        ensure_worker_write_roots(
            heartbeat_file=Path("/var/lib/janusgate-worker.heartbeat"),
            ready_file=Path("/tmp/janusgate-worker.ready"),
            ansible_runtime_root=Path("/tmp/janusgate-ansible-runtime"),
        )
    with pytest.raises(ValueError, match="WORKER_READY_FILE must stay under /tmp"):
        ensure_worker_write_roots(
            heartbeat_file=Path("/tmp/janusgate-worker.heartbeat"),
            ready_file=Path("/var/lib/janusgate-worker.ready"),
            ansible_runtime_root=Path("/tmp/janusgate-ansible-runtime"),
        )


@pytest.mark.asyncio
async def test_group_create_uses_mkstream_and_ignores_busygroup(tmp_path: Path) -> None:
    redis = _FakeRedis()
    worker = _worker(redis, _noop, heartbeat=tmp_path / "beat")
    await worker.ensure_consumer_group()
    await worker.ensure_consumer_group()
    assert redis.group_creates == [
        ("janusgate:automation:jobs", "janusgate-automation-workers", "$", True)
    ]


@pytest.mark.asyncio
async def test_group_create_reraises_other_errors(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.group_error = RuntimeError("NOAUTH")
    worker = _worker(redis, _noop, heartbeat=tmp_path / "beat")
    with pytest.raises(RuntimeError, match="NOAUTH"):
        await worker.ensure_consumer_group()


@pytest.mark.asyncio
async def test_reclaim_runs_handler_then_acks(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.claims.append(_message("1-0"))
    redis.pending["1-0"] = 2
    seen: list[str] = []

    async def handler(**kwargs: object) -> None:
        seen.append(str(kwargs["message_id"]))

    worker = _worker(redis, handler, heartbeat=tmp_path / "beat", consumer_name="pod-a-99")
    await _serve_one(worker, redis)
    assert seen == ["1-0"]
    assert redis.acks == ["1-0"]
    assert redis.dead == []
    assert redis.reads == []
    assert (tmp_path / "beat").is_file()


@pytest.mark.asyncio
async def test_delivery_over_max_is_dead_lettered_without_handler(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = _FakeRedis()
    redis.session_factory = session_factory
    message_id, fields = _message("2-0")
    fields["payload_json"] = '{"extra_vars":{"token":"s3cret-extra"},"asset_id":1}'
    redis.claims.append((message_id, fields))
    redis.pending["2-0"] = MAX_DELIVERY_ATTEMPTS + 1
    seen: list[str] = []

    async def handler(**kwargs: object) -> None:
        seen.append("ran")

    worker = _worker(redis, handler, heartbeat=tmp_path / "beat", session_factory=session_factory)
    await _serve_one(worker, redis)
    assert seen == []
    assert redis.events == ["dead", "ack"]
    assert redis.acks == ["2-0"]
    assert set(redis.dead[0]) == {
        "original_message_id",
        "job_type",
        "reason",
        "times_delivered",
        "run_id",
    }
    assert redis.dead[0]["reason"] == "AUTOMATION_DELIVERY_EXHAUSTED"
    assert redis.dead[0]["original_message_id"] == "2-0"
    assert redis.dead[0]["run_id"] == "2-0"
    assert redis.dead[0]["times_delivered"] == str(MAX_DELIVERY_ATTEMPTS + 1)
    assert "extra_vars" not in redis.dead[0]
    assert "payload_json" not in redis.dead[0]
    assert "payload" not in redis.dead[0]
    assert "s3cret-extra" not in str(redis.dead[0])
    assert redis.dead_meta == [(10_000, True)]
    assert "janusgate_automation_dead_letters_total 1\n" in metrics_registry.render()


@pytest.mark.asyncio
async def test_rotation_primary_key_conflict_is_poison(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = _FakeRedis()
    redis.session_factory = session_factory
    redis.new_messages.append(_message("3-0", "credential.rotate"))
    redis.pending["3-0"] = 1

    async def handler(**kwargs: object) -> None:
        del kwargs
        raise IntegrityError("INSERT", {"password": "s3cret-parameter"}, Exception("duplicate key"))

    worker = _worker(redis, handler, heartbeat=tmp_path / "beat", session_factory=session_factory)
    await _serve_one(worker, redis)
    assert redis.acks == ["3-0"]
    assert redis.dead[0]["reason"] == "AUTOMATION_POISON_PRIMARY_KEY"
    assert redis.dead[0]["job_type"] == "credential.rotate"
    assert "s3cret-parameter" not in str(redis.dead[0])
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "3-0")
    assert run is not None
    assert run.status == "failed"
    assert run.error_code == "AUTOMATION_POISON_PRIMARY_KEY"


@pytest.mark.asyncio
async def test_retryable_failure_is_left_pending(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.new_messages.append(_message("4-0", "ansible.playbook"))

    async def handler(**kwargs: object) -> None:
        del kwargs
        raise ValueError("ANSIBLE_PLAYBOOK_FAILED")

    worker = _worker(redis, handler, heartbeat=tmp_path / "beat")
    await _serve_one(worker, redis)
    assert redis.acks == []
    assert redis.dead == []


@pytest.mark.asyncio
async def test_sigterm_cancels_inflight_and_stops_new_reads(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.new_messages.append(_message("5-0"))
    redis.new_messages.append(_message("6-0"))
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(**kwargs: object) -> None:
        del kwargs
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    worker = _worker(redis, handler, heartbeat=tmp_path / "beat", consumer_name="pod-b-7")
    task = asyncio.create_task(worker.serve())
    await asyncio.wait_for(started.wait(), timeout=2)
    reads_at_signal = len(redis.reads)
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.wait_for(task, timeout=2)
    assert cancelled.is_set()
    assert redis.acks == []
    assert len(redis.reads) == reads_at_signal
    assert redis.new_messages[0][0] == "6-0"
    leftover = [item for item in asyncio.all_tasks() if item is not asyncio.current_task() and not item.done()]
    for item in leftover:
        item.cancel()
    assert not any(not item.done() for item in leftover)


@pytest.mark.asyncio
async def test_shutdown_returns_when_handler_swallows_cancel(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.new_messages.append(_message("7-0"))
    started = asyncio.Event()

    async def handler(**kwargs: object) -> None:
        del kwargs
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(30)

    codes, exit_process = _exit_raiser()
    closed = asyncio.Event()

    async def _close() -> None:
        closed.set()

    worker = _worker(
        redis,
        handler,
        heartbeat=tmp_path / "beat",
        process_exit=exit_process,
        resource_closers=(_close,),
    )
    task = asyncio.create_task(worker.serve())
    await asyncio.wait_for(started.wait(), timeout=2)
    worker.request_stop()
    with pytest.raises(AbandonedHandlerExit) as raised:
        await asyncio.wait_for(task, timeout=2)
    assert raised.value.code == 1
    assert codes == [1]
    assert closed.is_set()
    assert redis.acks == []
    leftover = [item for item in asyncio.all_tasks() if item is not asyncio.current_task()]
    for item in leftover:
        item.cancel()
    await asyncio.gather(*leftover, return_exceptions=True)


@pytest.mark.asyncio
async def test_shutdown_returns_when_handler_always_swallows_cancel(tmp_path: Path) -> None:
    """每次都吞掉 CancelledError 时，宽限后走进程退出，不 ack，也不把任务交回循环。"""

    redis = _FakeRedis()
    redis.new_messages.append(_message("7b-0"))
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(**kwargs: object) -> None:
        del kwargs
        started.set()
        while True:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                if release.is_set():
                    raise
                continue

    codes, exit_process = _exit_raiser()
    worker = _worker(redis, handler, heartbeat=tmp_path / "beat", process_exit=exit_process)
    task = asyncio.create_task(worker.serve())
    await asyncio.wait_for(started.wait(), timeout=2)
    started_at = time.monotonic()
    reads_at_signal = len(redis.reads)
    worker.request_stop()
    with pytest.raises(AbandonedHandlerExit) as raised:
        await asyncio.wait_for(task, timeout=1)
    assert raised.value.code == 1
    assert codes == [1]
    assert time.monotonic() - started_at < worker._shutdown_grace_seconds + 0.5
    assert redis.acks == []
    assert len(redis.reads) == reads_at_signal
    assert "janusgate_automation_abandoned_handler_exits_total 1\n" in metrics_registry.render()
    release.set()
    leftover = [
        item
        for item in asyncio.all_tasks()
        if item is not asyncio.current_task() and not item.done()
    ]
    for item in leftover:
        item.cancel()
    if leftover:
        _done, pending = await asyncio.wait(leftover, timeout=1)
        assert not pending


def _swallowing_handler(started: asyncio.Event, seen: list[str], release: asyncio.Event):
    async def handler(**kwargs: object) -> None:
        seen.append(str(kwargs["message_id"]))
        started.set()
        while True:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                if release.is_set():
                    raise
                continue

    return handler


async def _cancel_leftovers(release: asyncio.Event) -> None:
    release.set()
    leftover = [
        item
        for item in asyncio.all_tasks()
        if item is not asyncio.current_task() and not item.done()
    ]
    for item in leftover:
        item.cancel()
    if leftover:
        await asyncio.wait(leftover, timeout=1)


@pytest.mark.asyncio
async def test_renewal_failure_exits_when_handler_swallows_cancel(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """XCLAIM 返回空且 handler 一直吞取消时，不再派发新消息，走进程退出。"""

    redis = _FakeRedis()
    redis.claim_empty = True
    redis.new_messages.append(_message("old-1"))
    redis.new_messages.append(_message("new-2"))
    started = asyncio.Event()
    release = asyncio.Event()
    seen: list[str] = []
    codes, exit_process = _exit_raiser()
    worker = _worker(
        redis,
        _swallowing_handler(started, seen, release),
        heartbeat=tmp_path / "beat",
        process_exit=exit_process,
        shutdown_grace_seconds=0.25,
    )
    caplog.set_level(logging.ERROR, logger="app.services.automation_worker")
    task = asyncio.create_task(worker.serve())
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        with pytest.raises(AbandonedHandlerExit) as raised:
            await asyncio.wait_for(task, timeout=2)
        assert raised.value.code == 1
        assert codes == [1]
        assert seen == ["old-1"]
        assert redis.acks == []
        assert len(redis.reads) == 1
        assert redis.new_messages[0][0] == "new-2"
        rendered = metrics_registry.render()
        assert "janusgate_automation_abandoned_handler_exits_total 1\n" in rendered
        assert "janusgate_automation_claim_renewal_cancellations_total 1\n" in rendered
        assert "reason=renewal_failure" in caplog.text
        assert "abandoned automation handler still running after shutdown grace" in caplog.text
    finally:
        await _cancel_leftovers(release)


@pytest.mark.asyncio
async def test_job_timeout_exits_when_handler_always_swallows_cancel(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """作业超时后仍 pending：不按超时 ack，走同一条进程退出，也不派发下一条。"""

    redis = _FakeRedis()
    redis.new_messages.append(_message("old-1", "asset.scan"))
    redis.new_messages.append(_message("new-2", "asset.scan"))
    started = asyncio.Event()
    release = asyncio.Event()
    seen: list[str] = []
    codes, exit_process = _exit_raiser()
    worker = _worker(
        redis,
        _swallowing_handler(started, seen, release),
        heartbeat=tmp_path / "beat",
        process_exit=exit_process,
        job_timeout_seconds=0.15,
        shutdown_grace_seconds=0.25,
    )
    caplog.set_level(logging.ERROR, logger="app.services.automation_worker")
    task = asyncio.create_task(worker.serve())
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        with pytest.raises(AbandonedHandlerExit) as raised:
            await asyncio.wait_for(task, timeout=2)
        assert raised.value.code == 1
        assert codes == [1]
        assert seen == ["old-1"]
        assert redis.acks == []
        assert len(redis.reads) == 1
        assert redis.new_messages[0][0] == "new-2"
        rendered = metrics_registry.render()
        assert "janusgate_automation_abandoned_handler_exits_total 1\n" in rendered
        assert "janusgate_automation_job_timeouts_total 0\n" in rendered
        assert "reason=job_timeout" in caplog.text
    finally:
        await _cancel_leftovers(release)


@pytest.mark.asyncio
async def test_job_terminal_dedups_same_message_and_status(
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    await record_job_terminal(
        tenant_id="tenant-a",
        requested_by="user-1",
        message_id="playbook-again",
        job_type="ansible.playbook",
        status="failed",
        metadata={"error_code": "ANSIBLE_PLAYBOOK_FAILED"},
    )
    await record_job_terminal(
        tenant_id="tenant-a",
        requested_by="user-1",
        message_id="playbook-again",
        job_type="ansible.playbook",
        status="failed",
        metadata={"error_code": "ANSIBLE_PLAYBOOK_FAILED"},
    )
    _listed, total = await audit_service.list_events(
        tenant_id="tenant-a",
        event_type=None,
        severity=None,
        limit=20,
        offset=0,
        categories=["job"],
    )
    assert total == 1
    async with audit_db() as session:
        rows = (await session.execute(select(AutomationJobAuditKey))).scalars().all()
    assert [(row.message_id, row.status) for row in rows] == [("playbook-again", "failed")]

    await record_job_terminal(
        tenant_id="tenant-a",
        requested_by="user-1",
        message_id="playbook-again",
        job_type="ansible.playbook",
        status="completed",
    )
    _listed, total = await audit_service.list_events(
        tenant_id="tenant-a",
        event_type=None,
        severity=None,
        limit=20,
        offset=0,
        categories=["job"],
    )
    assert total == 2


@pytest.mark.asyncio
async def test_playbook_failure_rerun_does_not_write_a_second_job_log(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(
            Asset(
                id=1,
                tenant_id="tenant-a",
                name="prod",
                address="203.0.113.10",
                platform_id=1,
                port=22,
                is_active=True,
            )
        )
        await session.commit()

    class _Fail:
        async def run(self, playbook: object) -> None:
            del playbook
            raise ValueError("ANSIBLE_PLAYBOOK_FAILED")

    handler = AnsiblePlaybookWorkerHandler(session_factory=session_factory, runner=_Fail())
    payload = {
        "playbook_name": "linux-baseline.yml",
        "target_asset_ids": [1],
        "check_mode": False,
    }
    for _ in range(2):
        with pytest.raises(ValueError, match="ANSIBLE_PLAYBOOK_FAILED"):
            await handler(
                tenant_id="tenant-a",
                requested_by="user-1",
                payload=payload,
                message_id="msg-playbook",
            )
    _listed, total = await audit_service.list_events(
        tenant_id="tenant-a",
        event_type=None,
        severity=None,
        limit=20,
        offset=0,
        categories=["job"],
    )
    assert total == 1


@pytest.mark.asyncio
async def test_local_vault_rotation_is_refused_and_allowlisted(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name="prod", address="203.0.113.10", platform_id=1))
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol="ssh",
                secret_id="sec_deploy",
            )
        )
        await session.commit()
    handler = CredentialRotateWorkerHandler(
        session_factory=session_factory,
        rotator=VaultBoundCredentialRotator(provider="local"),
    )
    await handler(
        tenant_id="tenant-a",
        requested_by="user-1",
        payload={"account_id": 1},
        message_id="rotate-local",
    )
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "rotate-local")
    assert run is not None
    assert run.status == "failed"
    assert run.error_code == "LOCAL_VAULT_ROTATION_REFUSED"
    assert persisted_error_code(ValueError("LOCAL_VAULT_ROTATION_REFUSED")) == (
        "LOCAL_VAULT_ROTATION_REFUSED"
    )
    http = VaultBoundCredentialRotator(provider="http")
    with pytest.raises(ValueError, match="CONNECTOR_ROTATION_FAILED"):
        await http.rotate(None, None)  # type: ignore[arg-type]


def test_registered_handlers_cover_allowed_job_types() -> None:
    from app.services.automation_worker import ALLOWED_JOB_TYPES

    handlers = build_automation_handlers(
        settings=Settings(SECRET_KEY="x" * 32, VAULT_PROVIDER="local")
    )
    assert set(handlers) == set(ALLOWED_JOB_TYPES)
    rotate = handlers["credential.rotate"]
    assert isinstance(rotate, CredentialRotateWorkerHandler)
    assert isinstance(rotate._rotator, VaultBoundCredentialRotator)
    assert rotate._rotator.provider == "local"
    http_handlers = build_automation_handlers(
        settings=Settings(
            SECRET_KEY="x" * 32,
            VAULT_PROVIDER="http",
            VAULT_HTTP_ADDR="https://vault.example",
            VAULT_TOKEN="token",
        )
    )
    http_rotate = http_handlers["credential.rotate"]
    assert isinstance(http_rotate, CredentialRotateWorkerHandler)
    assert http_rotate._rotator.provider == "http"


async def _noop(**kwargs: object) -> None:
    del kwargs


class _RawRedis:
    def __init__(self) -> None:
        self.pending_rows: list[dict[str, object]] = [{"times_delivered": 4}]
        self.acked = 0

    async def xadd(self, name: str, fields: dict[str, str], **kwargs: object) -> str:
        del name, fields, kwargs
        return "8-0"

    async def xgroup_create(self, *args: object, **kwargs: object) -> bool:
        del args, kwargs
        return True

    async def xreadgroup(self, *args: object, **kwargs: object) -> list[object]:
        del args, kwargs
        return [["jobs", [["4-0", {"job_type": "asset.scan"}]]]]

    async def xautoclaim(self, *args: object, **kwargs: object) -> list[object]:
        del args, kwargs
        return ["0-0", [["5-0", {"job_type": "job.adhoc"}]], []]

    async def xpending_range(self, *args: object, **kwargs: object) -> list[dict[str, object]]:
        del args, kwargs
        return self.pending_rows

    async def xack(self, *args: object, **kwargs: object) -> int:
        del args, kwargs
        self.acked += 1
        return self.acked

    async def xclaim(self, *args: object, **kwargs: object) -> list[str]:
        self.claim_args = (args, kwargs)
        message_ids = args[4]
        assert isinstance(message_ids, list)
        if kwargs.get("justid"):
            return [str(item) for item in message_ids]
        return [str(message_ids[0])]


@pytest.mark.asyncio
async def test_redis_adapter_normalizes_claim_read_and_delivery_count() -> None:
    from app.worker.redis_stream import RedisStreamAdapter

    raw = _RawRedis()
    adapter = RedisStreamAdapter(raw)  # type: ignore[arg-type]
    assert await adapter.xadd("jobs", {"a": "b"}) == "8-0"
    claimed = await adapter.xautoclaim("jobs", "group", "pod-1", 60_000, "0-0", count=1)
    assert claimed == [("5-0", {"job_type": "job.adhoc"})]
    batches = await adapter.xreadgroup("group", "pod-1", {"jobs": ">"}, count=1, block=1)
    assert batches == [("jobs", [("4-0", {"job_type": "asset.scan"})])]
    assert await adapter.times_delivered("jobs", "group", "4-0") == 4
    raw.pending_rows = []
    assert await adapter.times_delivered("jobs", "group", "missing") == 1
    assert await adapter.xack("jobs", "group", "4-0") == 1
    renewed = await adapter.xclaim("jobs", "group", "pod-1", 0, ["4-0"], justid=True)
    assert renewed == ["4-0"]
    assert raw.claim_args[1]["justid"] is True
    assert "idle" not in raw.claim_args[1]


@pytest.mark.asyncio
async def test_heartbeat_is_refreshed_while_a_job_is_running(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.new_messages.append(_message("8-0"))
    touches = 0
    started = asyncio.Event()

    async def handler(**kwargs: object) -> None:
        del kwargs
        started.set()
        while touches < 2:
            await asyncio.sleep(0.01)

    worker = _worker(redis, handler, heartbeat=tmp_path / "beat")
    original = worker._touch_heartbeat

    def _count() -> None:
        nonlocal touches
        touches += 1
        original()

    worker._touch_heartbeat = _count  # type: ignore[method-assign]
    task = asyncio.create_task(worker.serve())
    await asyncio.wait_for(started.wait(), timeout=2)
    for _ in range(50):
        if touches >= 2:
            break
        await asyncio.sleep(0.02)
    worker.request_stop()
    await asyncio.wait_for(task, timeout=2)
    assert touches >= 2
    assert (tmp_path / "beat").is_file()


@pytest.mark.asyncio
async def test_long_job_renews_claim_so_another_consumer_cannot_take_it(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.new_messages.append(_message("10-0", "ansible.playbook"))
    started = asyncio.Event()
    release = asyncio.Event()

    async def handler(**kwargs: object) -> None:
        del kwargs
        started.set()
        await release.wait()

    heartbeat = tmp_path / "beat"
    ready = tmp_path / "ready"
    worker = _worker(
        redis,
        handler,
        heartbeat=heartbeat,
        ready=ready,
        consumer_name="pod-a-1",
    )
    task = asyncio.create_task(worker.serve())
    await asyncio.wait_for(started.wait(), timeout=2)
    reads_while_running = len(redis.reads)
    claims_while_running = len(redis.autoclaim_calls)
    for _ in range(50):
        if redis.xclaims:
            break
        await asyncio.sleep(0.02)
    assert redis.xclaims
    assert redis.xclaims[0]["min_idle_time"] == 0
    assert redis.xclaims[0]["justid"] is True
    assert redis.xclaims[0]["consumer"] == "pod-a-1"
    assert redis.xclaims[0]["ids"] == ["10-0"]
    assert len(redis.reads) == reads_while_running
    assert len(redis.autoclaim_calls) == claims_while_running
    redis.idle_ms["10-0"] = 400_000
    would_steal = [
        message_id
        for message_id, idle in redis.idle_ms.items()
        if idle >= 360_000 and redis.owner.get(message_id) != "pod-b"
    ]
    assert would_steal == ["10-0"]
    await worker._renew_inflight()
    stolen = await redis.xautoclaim(
        "janusgate:automation:jobs",
        "janusgate-automation-workers",
        "pod-b",
        360_000,
        "0-0",
        count=1,
    )
    assert stolen == []
    assert ready.is_file()
    release.set()
    worker.request_stop()
    await asyncio.wait_for(task, timeout=2)


@pytest.mark.asyncio
async def test_redis_blip_backs_off_keeps_liveness_and_drops_readiness(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.read_failures = 3
    redis.new_messages.append(_message("11-0"))
    heartbeat = tmp_path / "beat"
    ready = tmp_path / "ready"
    seen: list[str] = []

    async def handler(**kwargs: object) -> None:
        seen.append(str(kwargs["message_id"]))

    worker = _worker(
        redis,
        handler,
        heartbeat=heartbeat,
        ready=ready,
        redis_backoff_initial_seconds=0.05,
        redis_backoff_max_seconds=0.12,
    )
    delays: list[float] = []
    heartbeat_updates: list[int] = []
    original = worker._backoff

    async def _spy(seconds: float) -> bool:
        delays.append(seconds)
        assert not ready.exists()
        assert heartbeat.is_file()
        before = heartbeat.stat().st_mtime_ns
        stopped = await original(seconds)
        heartbeat_updates.append(heartbeat.stat().st_mtime_ns - before)
        return stopped

    worker._backoff = _spy  # type: ignore[method-assign]
    await _serve_one(worker, redis)
    assert seen == ["11-0"]
    assert delays == [0.05, 0.10, 0.12]
    assert all(delay <= 0.12 for delay in delays)
    assert ready.is_file()
    assert heartbeat.is_file()


@pytest.mark.asyncio
async def test_sigterm_during_backoff_returns_promptly(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.read_failures = 100
    heartbeat = tmp_path / "beat"
    ready = tmp_path / "ready"
    worker = _worker(
        redis,
        _noop,
        heartbeat=heartbeat,
        ready=ready,
        redis_backoff_initial_seconds=5,
        redis_backoff_max_seconds=30,
    )
    entered = asyncio.Event()
    original = worker._backoff

    async def _spy(seconds: float) -> bool:
        assert seconds <= 30
        assert not ready.exists()
        entered.set()
        return await original(seconds)

    worker._backoff = _spy  # type: ignore[method-assign]
    task = asyncio.create_task(worker.serve())
    await asyncio.wait_for(entered.wait(), timeout=2)
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.wait_for(task, timeout=1)
    assert not ready.exists()
    assert heartbeat.is_file()


@pytest.mark.asyncio
async def test_dead_letter_is_not_written_when_the_run_cannot_be_stored(
    tmp_path: Path,
) -> None:
    redis = _FakeRedis()

    class _BoomSession:
        async def __aenter__(self) -> _BoomSession:
            return self

        async def __aexit__(self, *args: object) -> None:
            del args

        async def get(self, *args: object) -> None:
            del args
            return None

        def add(self, row: object) -> None:
            del row

        async def scalar(self, *args: object) -> None:
            del args
            return None

        async def commit(self) -> None:
            raise RuntimeError("db down")

    worker = _worker(
        redis,
        _noop,
        heartbeat=tmp_path / "beat",
        session_factory=lambda: _BoomSession(),  # type: ignore[arg-type]
    )
    with pytest.raises(RuntimeError, match="db down"):
        await worker._settle_and_dead_letter(
            "janusgate:automation:jobs",
            "12-0",
            {"tenant_id": "tenant-a", "job_type": "asset.scan", "requested_by": "user-1"},
            error_code="AUTOMATION_DELIVERY_EXHAUSTED",
            times_delivered=6,
        )
    assert redis.dead == []
    assert redis.acks == []
    assert "janusgate_automation_dead_letters_total 0\n" in metrics_registry.render()


@pytest.mark.asyncio
async def test_handler_failure_log_omits_exception_text(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    redis = _FakeRedis()
    redis.new_messages.append(_message("13-0"))

    async def handler(**kwargs: object) -> None:
        del kwargs
        raise ValueError("s3cret-in-message [parameters: audit-body]")

    worker = _worker(redis, handler, heartbeat=tmp_path / "beat")
    caplog.set_level(logging.ERROR)
    await _serve_one(worker, redis)
    assert "s3cret-in-message" not in caplog.text
    assert "parameters" not in caplog.text.lower()
    assert "ValueError" in caplog.text
    assert "13-0" in caplog.text
    assert "Traceback" not in caplog.text


@pytest.mark.asyncio
async def test_audit_write_failure_log_omits_parameters(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "audit-secret-parameter"
    release_secret = "release-secret-parameter"
    exc = DBAPIError("INSERT", {"metadata": secret}, Exception("boom"))
    release_exc = DBAPIError("DELETE", {"metadata": release_secret}, Exception("boom"))
    assert secret in str(exc)
    assert "parameters" in str(exc).lower()

    async def _boom(**kwargs: object) -> None:
        del kwargs
        raise exc

    async def _release_boom(**kwargs: object) -> None:
        del kwargs
        raise release_exc

    monkeypatch.setattr("app.api.audits.typed.record_job_log", _boom)
    monkeypatch.setattr("app.api.audits.typed._release_job_audit_key", _release_boom)
    monkeypatch.setattr("app.api.audits.typed._claim_job_audit_key", _claim_ok)
    caplog.set_level(logging.ERROR)
    await record_job_terminal(
        tenant_id="tenant-a",
        requested_by="user-1",
        message_id="playbook-secret",
        job_type="ansible.playbook",
        status="failed",
        metadata={"error_code": "ANSIBLE_PLAYBOOK_FAILED", "note": secret},
    )
    assert secret not in caplog.text
    assert release_secret not in caplog.text
    assert "parameters" not in caplog.text.lower()
    assert "DBAPIError" in caplog.text
    assert "playbook-secret" in caplog.text
    assert "ansible.playbook" in caplog.text
    assert "Traceback" not in caplog.text
    rendered = metrics_registry.render()
    assert "janusgate_automation_audit_key_release_failures_total 1\n" in rendered
    assert "janusgate_audit_write_failures_total 1\n" in rendered


async def _claim_ok(**kwargs: object) -> bool:
    del kwargs
    return True


def test_queued_backlog_sql_has_a_time_lower_bound() -> None:
    text = (Path(__file__).resolve().parents[2] / "docs/site/runbooks.md").read_text(encoding="utf-8")
    section = text.split("## 首次启用前的 queued 行", 1)[1].split("## ", 1)[0]
    assert section.count("created_at < :cutoff") == 2
    assert section.count("queued_at < :cutoff") == 2
    assert "status = 'failed'" in section
    assert "UPDATE credential_rotations" not in section
    assert "scheduled" in section
    assert "error_code NOT IN (" not in section
    assert "now() - interval '1 hour'" in section


@pytest.mark.asyncio
async def test_enqueue_creates_group_at_dollar_before_each_xadd_and_skips_history() -> None:
    redis = _CursorRedis()
    await redis.xadd(
        "janusgate:automation:jobs",
        {
            "tenant_id": "tenant-a",
            "job_type": "asset.scan",
            "requested_by": "user-1",
            "payload_json": '{"asset_id":1}',
            "payload_format": "json",
        },
    )
    queue = AutomationJobQueue(redis=redis)
    first = await queue.enqueue(
        tenant_id="tenant-a",
        job_type="asset.scan",
        requested_by="user-1",
        payload={"asset_id": 2},
    )
    second = await queue.enqueue(
        tenant_id="tenant-a",
        job_type="asset.scan",
        requested_by="user-1",
        payload={"asset_id": 3},
    )
    assert redis.group_creates == ["$", "$"]
    assert first != "1-0"
    seen: list[str] = []

    async def handler(**kwargs: object) -> None:
        seen.append(str(kwargs["message_id"]))
        if len(seen) == 2:
            worker.request_stop()

    worker = AutomationWorker(
        redis=redis,
        handlers={"asset.scan": handler},
        consumer_name="pod-a-1",
        max_loop_interval_seconds=0.05,
        shutdown_grace_seconds=0.2,
        heartbeat_path=None,
    )
    await asyncio.wait_for(worker.serve(), timeout=2)
    assert seen == [first, second]
    assert "1-0" not in seen


@pytest.mark.asyncio
async def test_enqueue_raises_when_redis_is_down() -> None:
    class _Down:
        async def xgroup_create(self, *args: object, **kwargs: object) -> None:
            del args, kwargs
            raise RedisConnectionError("redis down secret-host")

        async def xadd(self, *args: object, **kwargs: object) -> str:
            del args, kwargs
            raise AssertionError("xadd must not run")

    with pytest.raises(AutomationQueueUnavailableError):
        await AutomationJobQueue(redis=_Down()).enqueue(  # type: ignore[arg-type]
            tenant_id="tenant-a",
            job_type="asset.scan",
            requested_by="user-1",
            payload={"asset_id": 1},
        )

    class _DownAfterGroup:
        async def xgroup_create(self, *args: object, **kwargs: object) -> None:
            del args, kwargs

        async def xadd(self, *args: object, **kwargs: object) -> str:
            del args, kwargs
            raise RedisConnectionError("redis down secret-host")

    with pytest.raises(AutomationQueueUnavailableError):
        await AutomationJobQueue(redis=_DownAfterGroup()).enqueue(  # type: ignore[arg-type]
            tenant_id="tenant-a",
            job_type="asset.scan",
            requested_by="user-1",
            payload={"asset_id": 1},
        )


class _CursorRedis:
    """起始 id ``$``：建组前的条目不可见，之后的 XADD 可见。"""

    def __init__(self) -> None:
        self.entries: list[tuple[str, dict[str, str]]] = []
        self.cursor: int | None = None
        self.group_creates: list[str] = []
        self.seq = 0

    async def xgroup_create(
        self,
        name: str,
        groupname: str,
        *,
        id: str = "$",
        mkstream: bool = False,
    ) -> None:
        del name, groupname, mkstream
        self.group_creates.append(id)
        if self.cursor is not None:
            raise RuntimeError("BUSYGROUP Consumer Group name already exists")
        self.cursor = len(self.entries) if id == "$" else 0

    async def xadd(
        self,
        name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        del name, maxlen, approximate
        self.seq += 1
        message_id = f"{self.seq}-0"
        self.entries.append((message_id, dict(fields)))
        return message_id

    async def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        *,
        count: int | None = None,
        block: int | None = None,
    ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
        del groupname, consumername, count
        stream_name = next(iter(streams))
        if self.cursor is None or self.cursor >= len(self.entries):
            await asyncio.sleep((block or 1) / 1000)
            return []
        message = self.entries[self.cursor]
        self.cursor += 1
        return [(stream_name, [message])]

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
        del name, groupname, consumername, min_idle_time, start_id, count
        return []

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
        del name, groupname, consumername, min_idle_time, justid
        return list(message_ids)

    async def times_delivered(self, name: str, groupname: str, message_id: str) -> int:
        del name, groupname, message_id
        return 1

    async def xack(self, name: str, groupname: str, message_id: str) -> int:
        del name, groupname, message_id
        return 1


def test_renew_safety_and_job_timeouts_stay_under_claim_idle() -> None:
    from app.services.automation_worker import (
        DEFAULT_JOB_TIMEOUT_SECONDS,
        MAX_LOOP_INTERVAL_SECONDS,
        RENEW_SAFETY_SECONDS,
        SHUTDOWN_GRACE_SECONDS,
    )

    assert RENEW_SAFETY_SECONDS == 240
    assert Settings.model_fields["AUTOMATION_RENEW_SAFETY_SECONDS"].default == 240
    assert DEFAULT_JOB_TIMEOUT_SECONDS == 300
    idle_seconds = CLAIM_MIN_IDLE_MS / 1000
    assert idle_seconds > (
        RENEW_SAFETY_SECONDS + MAX_LOOP_INTERVAL_SECONDS + SHUTDOWN_GRACE_SECONDS
    )
    assert idle_seconds > DEFAULT_JOB_TIMEOUT_SECONDS
    with pytest.raises(ValueError, match="AUTOMATION_RENEW_SAFETY_NOT_BELOW_CLAIM_IDLE"):
        AutomationWorker(
            redis=_FakeRedis(),
            handlers={},
            renew_safety_seconds=360,
            claim_min_idle_ms=360_000,
        )
    with pytest.raises(ValueError, match="AUTOMATION_RENEW_WINDOW_PLUS_GRACE_REACHES_CLAIM_IDLE"):
        AutomationWorker(
            redis=_FakeRedis(),
            handlers={},
            renew_safety_seconds=300,
            max_loop_interval_seconds=MAX_LOOP_INTERVAL_SECONDS,
            shutdown_grace_seconds=SHUTDOWN_GRACE_SECONDS,
            claim_min_idle_ms=360_000,
        )
    with pytest.raises(ValueError, match="AUTOMATION_JOB_TIMEOUT_PLUS_GRACE_REACHES_CLAIM_IDLE"):
        AutomationWorker(
            redis=_FakeRedis(),
            handlers={},
            job_timeout_seconds=350,
            shutdown_grace_seconds=SHUTDOWN_GRACE_SECONDS,
            claim_min_idle_ms=360_000,
        )
    with pytest.raises(ValueError, match="AUTOMATION_JOB_TIMEOUT_PLUS_GRACE_REACHES_CLAIM_IDLE"):
        AutomationWorker(
            redis=_FakeRedis(),
            handlers={},
            job_timeout_seconds=300,
            job_timeouts={"ansible.playbook": 350},
            shutdown_grace_seconds=SHUTDOWN_GRACE_SECONDS,
            claim_min_idle_ms=360_000,
        )
    settings = Settings(SECRET_KEY="ci-secret-key-ci-secret-key-ci-secret-key-32")
    idle_from_settings = claim_min_idle_ms(settings.ANSIBLE_PLAYBOOK_TIMEOUT_SECONDS) / 1000
    grace = settings.AUTOMATION_SHUTDOWN_GRACE_SECONDS
    resolved = settings.automation_job_timeouts()
    assert set(resolved) == set(ALLOWED_JOB_TYPES)
    for job_type, timeout in resolved.items():
        assert timeout + grace < idle_from_settings, job_type


@pytest.mark.asyncio
async def test_empty_claim_renewal_cancels_without_ack(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.claim_empty = True
    redis.new_messages.append(_message("11-0"))
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(**kwargs: object) -> None:
        del kwargs
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    worker = _worker(redis, handler, heartbeat=tmp_path / "beat")
    task = asyncio.create_task(worker.serve())
    await asyncio.wait_for(started.wait(), timeout=2)
    await asyncio.wait_for(cancelled.wait(), timeout=2)
    assert "11-0" not in redis.acks
    rendered = metrics_registry.render()
    assert "janusgate_automation_claim_renewal_cancellations_total 1\n" in rendered
    worker.request_stop()
    await asyncio.wait_for(task, timeout=2)


@pytest.mark.asyncio
async def test_stale_renewal_window_cancels_without_ack(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.renew_failures = 20
    redis.new_messages.append(_message("12-0"))
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(**kwargs: object) -> None:
        del kwargs
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    worker = _worker(
        redis,
        handler,
        heartbeat=tmp_path / "beat",
        renew_safety_seconds=0.05,
    )
    task = asyncio.create_task(worker.serve())
    await asyncio.wait_for(started.wait(), timeout=2)
    await asyncio.wait_for(cancelled.wait(), timeout=2)
    assert "12-0" not in redis.acks
    assert "janusgate_automation_claim_renewal_cancellations_total 1\n" in metrics_registry.render()
    worker.request_stop()
    await asyncio.wait_for(task, timeout=2)


@pytest.mark.asyncio
async def test_stuck_job_times_out_and_the_queue_continues(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = _FakeRedis()
    redis.session_factory = session_factory
    redis.new_messages.append(_message("13-0", "asset.scan"))
    redis.new_messages.append(_message("14-0", "asset.scan"))
    second = asyncio.Event()

    async def handler(**kwargs: object) -> None:
        if kwargs["message_id"] == "13-0":
            await asyncio.sleep(30)
        second.set()

    worker = _worker(
        redis,
        handler,
        heartbeat=tmp_path / "beat",
        session_factory=session_factory,
        job_timeout_seconds=0.1,
    )
    task = asyncio.create_task(worker.serve())
    await asyncio.wait_for(second.wait(), timeout=2)
    worker.request_stop()
    await asyncio.wait_for(task, timeout=2)
    assert "13-0" in redis.acks
    assert "14-0" in redis.acks
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "13-0")
    assert run is not None
    assert run.status == "failed"
    assert run.error_code == "AUTOMATION_SCAN_TIMED_OUT"
    assert "janusgate_automation_job_timeouts_total 1\n" in metrics_registry.render()


@pytest.mark.asyncio
async def test_job_timeout_is_not_success_when_handler_swallows_cancel_and_returns(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = _FakeRedis()
    redis.new_messages.append(_message("13b-0", "asset.scan"))

    async def handler(**kwargs: object) -> None:
        del kwargs
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            return

    worker = _worker(
        redis,
        handler,
        heartbeat=tmp_path / "beat",
        session_factory=session_factory,
        job_timeout_seconds=0.15,
    )
    await _serve_one(worker, redis)
    assert redis.acks == ["13b-0"]
    async with session_factory() as session:
        run = await session.get(AutomationJobRun, "13b-0")
    assert run is not None
    assert run.status == "failed"
    assert run.error_code == "AUTOMATION_SCAN_TIMED_OUT"
    rendered = metrics_registry.render()
    assert "janusgate_automation_job_timeouts_total 1\n" in rendered
    assert "janusgate_automation_abandoned_handler_exits_total 0\n" in rendered


@pytest.mark.asyncio
async def test_backoff_slice_is_capped_by_renew_remaining(tmp_path: Path) -> None:
    redis = _FakeRedis()
    cancelled = asyncio.Event()

    async def handler(**kwargs: object) -> None:
        del kwargs
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    worker = AutomationWorker(
        redis=redis,
        handlers={"asset.scan": handler},
        heartbeat_path=tmp_path / "beat",
        max_loop_interval_seconds=5,
        shutdown_grace_seconds=0.2,
        renew_safety_seconds=0.3,
        claim_min_idle_ms=CLAIM_MIN_IDLE_MS,
    )
    worker._inflight = asyncio.create_task(handler())
    worker._inflight_message = ("jobs", "19-0", "asset.scan")
    worker._last_renew_monotonic = time.monotonic() - 0.25
    started = time.monotonic()
    backoff = asyncio.create_task(worker._backoff(10))
    await asyncio.wait_for(cancelled.wait(), timeout=1)
    worker.request_stop()
    await asyncio.wait_for(backoff, timeout=1)
    assert time.monotonic() - started < 1
    assert redis.acks == []


@pytest.mark.asyncio
async def test_missing_job_execution_is_acked_without_running(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = _FakeRedis()
    redis.new_messages.append(
        (
            "15-0",
            {
                "tenant_id": "tenant-a",
                "job_type": "ansible.playbook",
                "requested_by": "user-1",
                "payload_json": '{"job_id":7,"playbook_name":"site.yml"}',
                "payload_format": "json",
            },
        )
    )
    called = asyncio.Event()

    async def handler(**kwargs: object) -> None:
        del kwargs
        called.set()

    worker = _worker(
        redis,
        handler,
        heartbeat=tmp_path / "beat",
        session_factory=session_factory,
    )
    await _serve_one(worker, redis)
    assert called.is_set() is False
    assert redis.acks == ["15-0"]
    assert "janusgate_automation_missing_run_refusals_total 1\n" in metrics_registry.render()


@pytest.mark.asyncio
async def test_scheduler_stops_when_the_lock_is_lost(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.lock_results = [True, False, False, False]
    calls = 0

    class _Scheduler:
        async def run_due(self) -> None:
            nonlocal calls
            calls += 1

    worker = _worker(
        redis,
        _noop,
        heartbeat=tmp_path / "beat",
        scheduler=_Scheduler(),
    )
    task = asyncio.create_task(worker.serve())
    for _ in range(40):
        if redis.lock_calls >= 2 and calls == 1:
            break
        await asyncio.sleep(0.02)
    worker.request_stop()
    await asyncio.wait_for(task, timeout=2)
    assert calls == 1
    assert redis.lock_calls >= 2


@pytest.mark.asyncio
async def test_startup_deletes_only_idle_consumers_without_pending(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.consumers = [
        {"name": "old-worker", "pending": 0, "idle": 4_000_000},
        {"name": "busy-worker", "pending": 2, "idle": 4_000_000},
        {"name": "fresh-worker", "pending": 0, "idle": 10},
        {"name": "pod-a-1", "pending": 0, "idle": 9_000_000},
    ]
    worker = _worker(redis, _noop, heartbeat=tmp_path / "beat")
    task = asyncio.create_task(worker.serve())
    for _ in range(40):
        if redis.deleted_consumers:
            break
        await asyncio.sleep(0.02)
    worker.request_stop()
    await asyncio.wait_for(task, timeout=2)
    assert redis.deleted_consumers == ["old-worker"]


_WORKER_SUBPROCESS_SITECUSTOMIZE = '''
import asyncio
import os
from pathlib import Path

_MODE = os.environ.get("JANUSGATE_WORKER_TEST_MODE", "")
if _MODE:
    import app.core.redis as redis_mod
    import app.worker.assembly as assembly_mod
    import app.worker.redis_stream as stream_mod
    import app.worker.sessions as sessions_mod

    _STARTED = Path(os.environ["JANUSGATE_WORKER_STARTED_FILE"])
    _CLOSED = Path(os.environ["JANUSGATE_WORKER_CLOSED_FILE"])

    class _FakeRedisClient:
        async def aclose(self) -> None:
            _CLOSED.write_text("closed")

    class _FakeDatabase:
        session_factory = None

        async def close(self) -> None:
            return None

    class _FakeStream:
        def __init__(self, redis: object) -> None:
            self._redis = redis
            self._delivered = False

        async def xgroup_create(self, *args: object, **kwargs: object) -> None:
            return None

        async def xautoclaim(self, *args: object, **kwargs: object) -> list[object]:
            return []

        async def xreadgroup(
            self,
            groupname: object,
            consumername: object,
            streams: dict[str, str],
            *,
            count: object = None,
            block: object = None,
        ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
            del groupname, consumername, count
            if not self._delivered:
                self._delivered = True
                stream_name = next(iter(streams))
                fields = {
                    "tenant_id": "tenant-a",
                    "job_type": "asset.scan",
                    "requested_by": "user-1",
                    "payload_json": '{"asset_id":1,"scan_profile":"ssh-baseline"}',
                    "payload_format": "json",
                }
                return [(stream_name, [("1-0", fields)])]
            await asyncio.sleep(int(block or 50) / 1000)
            return []

        async def xclaim(self, *args: object, **kwargs: object) -> list[str]:
            ids = kwargs.get("message_ids")
            if ids is None:
                ids = args[4]
            return list(ids)

        async def times_delivered(self, *args: object, **kwargs: object) -> int:
            return 1

        async def xack(self, *args: object, **kwargs: object) -> int:
            return 1

        async def xadd(self, *args: object, **kwargs: object) -> str:
            return "0-0"

        async def xlen(self, *args: object, **kwargs: object) -> int:
            return 0

        async def xinfo_consumers(self, *args: object, **kwargs: object) -> list[object]:
            return []

        async def xgroup_delconsumer(self, *args: object, **kwargs: object) -> int:
            return 0

        async def try_scheduler_lock(self, *args: object, **kwargs: object) -> bool:
            return False

    async def _handler(**kwargs: object) -> None:
        del kwargs
        _STARTED.write_text("started")
        if _MODE == "cooperative":
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                raise
            return
        while True:
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                continue

    def _create_redis_client(*args: object, **kwargs: object) -> _FakeRedisClient:
        del args, kwargs
        return _FakeRedisClient()

    def _create_worker_database(*args: object, **kwargs: object) -> _FakeDatabase:
        del args, kwargs
        return _FakeDatabase()

    def _build_handlers(*args: object, **kwargs: object) -> dict[str, object]:
        del args, kwargs
        return {"asset.scan": _handler}

    redis_mod.create_redis_client = _create_redis_client
    sessions_mod.create_worker_database = _create_worker_database
    assembly_mod.build_automation_handlers = _build_handlers
    stream_mod.RedisStreamAdapter = _FakeStream
'''


def _run_production_worker(tmp_path: Path, *, mode: str) -> subprocess.CompletedProcess[str]:
    """走 ``python -m app.worker``。依赖由子进程里的 sitecustomize 换成假的。"""

    grace = 0.4
    # 宽限 + aclose 短超时（1 秒）+ 余量。吞取消时挂住会超过这个上限。
    limit = grace + 1.0 + 1.0
    root = Path("/tmp") / f"jg-worker-exit-{mode}-{os.getpid()}"
    root.mkdir(parents=True, exist_ok=True)
    site = tmp_path / "sitecustomize.py"
    site.write_text(_WORKER_SUBPROCESS_SITECUSTOMIZE)
    started = root / "started"
    closed = root / "closed"
    log_path = root / "worker.log"
    env = os.environ.copy()
    backend = str(Path(__file__).resolve().parents[1])
    env.update(
        {
            "PYTHONPATH": f"{tmp_path}{os.pathsep}{backend}",
            "PYTHONNOUSERSITE": "1",
            "SECRET_KEY": "ci-secret-key-ci-secret-key-ci-secret-key-32",
            "REDIS_URL": "redis://localhost:6399/0",
            "REDIS_MODE": "single",
            "DATABASE_URL": "postgresql+asyncpg://janusgate:janusgate@127.0.0.1:1/janusgate",
            "VAULT_PROVIDER": "local",
            "KMS_PROVIDER": "local",
            "LDAP_ENABLED": "false",
            "ANSIBLE_RUNTIME_ROOT": str(root / "ansible"),
            "WORKER_HEARTBEAT_FILE": str(root / "heartbeat"),
            "WORKER_READY_FILE": str(root / "ready"),
            "AUTOMATION_SHUTDOWN_GRACE_SECONDS": str(grace),
            "JANUSGATE_WORKER_TEST_MODE": mode,
            "JANUSGATE_WORKER_STARTED_FILE": str(started),
            "JANUSGATE_WORKER_CLOSED_FILE": str(closed),
        }
    )
    with log_path.open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "app.worker"],
            cwd=tmp_path,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if started.is_file():
                    break
                if proc.poll() is not None:
                    raise AssertionError(
                        f"worker exited before the handler started: {proc.returncode}\n"
                        f"{log_path.read_text(encoding='utf-8')}"
                    )
                time.sleep(0.05)
            else:
                raise AssertionError(
                    "worker did not start the handler\n" + log_path.read_text(encoding="utf-8")
                )
            signaled = time.monotonic()
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=limit)
            except subprocess.TimeoutExpired as exc:
                raise AssertionError(
                    f"{mode} handler still running {limit:.1f}s after SIGTERM\n"
                    + log_path.read_text(encoding="utf-8")
                ) from exc
            elapsed = time.monotonic() - signaled
            output = log_path.read_text(encoding="utf-8")
            return subprocess.CompletedProcess(proc.args, proc.returncode or 0, output, str(elapsed))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_process_exits_nonzero_when_handler_always_swallows_sigterm(tmp_path: Path) -> None:
    completed = _run_production_worker(tmp_path, mode="swallow")
    elapsed = float(completed.stderr or "0")
    assert completed.returncode != 0
    assert completed.returncode == 1
    assert elapsed < 2.4
    assert "abandoned automation handler still running after shutdown grace" in completed.stdout
    assert "reason=sigterm" in completed.stdout
    assert (Path("/tmp") / f"jg-worker-exit-swallow-{os.getpid()}" / "closed").is_file()


def test_process_exits_zero_when_handler_is_cooperative(tmp_path: Path) -> None:
    completed = _run_production_worker(tmp_path, mode="cooperative")
    elapsed = float(completed.stderr or "0")
    assert completed.returncode == 0, completed.stdout
    assert elapsed < 2.4

