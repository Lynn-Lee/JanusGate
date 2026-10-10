"""生产 AutomationWorker 入口：消费组、取回、死信、去重、SIGTERM 和本地 Vault。"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.audits.service import audit_service
from app.api.audits.typed import record_job_terminal
from app.core.config import Settings
from app.core.database import Base
from app.models.account import Account
from app.models.asset import Asset, Platform
from app.models.automation import AutomationJobAuditKey, AutomationJobRun
from app.services.ansible_playbook import AnsiblePlaybookWorkerHandler
from app.services.automation_worker import (
    DEFAULT_HEARTBEAT_FILE,
    MAX_DELIVERY_ATTEMPTS,
    MAX_LOOP_INTERVAL_SECONDS,
    SHUTDOWN_GRACE_SECONDS,
    AutomationWorker,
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

    async def xadd(
        self,
        name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        del name, maxlen, approximate
        self.dead.append(dict(fields))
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
        if self.new_messages:
            message = self.new_messages.pop(0)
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
        del name, groupname, consumername, min_idle_time, start_id, count
        if not self.claims:
            return []
        return [self.claims.pop(0)]

    async def times_delivered(self, name: str, groupname: str, message_id: str) -> int:
        del name, groupname
        return self.pending.get(message_id, 1)

    async def xack(self, name: str, groupname: str, message_id: str) -> int:
        del name, groupname
        self.acks.append(message_id)
        return 1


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


def _worker(
    redis: _FakeRedis,
    handler,
    *,
    heartbeat: Path,
    consumer_name: str = "pod-a-1",
) -> AutomationWorker:
    return AutomationWorker(
        redis=redis,
        handlers={"asset.scan": handler, "credential.rotate": handler, "ansible.playbook": handler},
        consumer_name=consumer_name,
        heartbeat_path=heartbeat,
        max_loop_interval_seconds=0.05,
        shutdown_grace_seconds=0.3,
        max_delivery_attempts=MAX_DELIVERY_ATTEMPTS,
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
    assert DEFAULT_HEARTBEAT_FILE == "/tmp/janusgate-worker.heartbeat"


def test_consumer_name_uses_hostname_and_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOSTNAME", "janusgate-worker-0")
    assert default_consumer_name() == f"janusgate-worker-0-{os.getpid()}"
    monkeypatch.delenv("HOSTNAME")
    assert default_consumer_name() == f"{socket.gethostname()}-{os.getpid()}"


def test_write_roots_reject_paths_outside_tmp() -> None:
    ensure_worker_write_roots(
        heartbeat_file=Path("/tmp/janusgate-worker.heartbeat"),
        ansible_runtime_root=Path("/tmp/janusgate-ansible-runtime"),
    )
    with pytest.raises(ValueError, match="ANSIBLE_RUNTIME_ROOT must stay under /tmp"):
        ensure_worker_write_roots(
            heartbeat_file=Path("/tmp/janusgate-worker.heartbeat"),
            ansible_runtime_root=Path("/var/lib/janusgate/ansible-runtime"),
        )
    with pytest.raises(ValueError, match="WORKER_HEARTBEAT_FILE must stay under /tmp"):
        ensure_worker_write_roots(
            heartbeat_file=Path("/var/lib/janusgate-worker.heartbeat"),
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
async def test_delivery_over_max_is_dead_lettered_without_handler(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.claims.append(_message("2-0"))
    redis.pending["2-0"] = MAX_DELIVERY_ATTEMPTS + 1
    seen: list[str] = []

    async def handler(**kwargs: object) -> None:
        seen.append("ran")

    worker = _worker(redis, handler, heartbeat=tmp_path / "beat")
    await _serve_one(worker, redis)
    assert seen == []
    assert redis.acks == ["2-0"]
    assert redis.dead[0]["dead_letter_reason"] == "max_retries"
    assert redis.dead[0]["original_message_id"] == "2-0"
    assert redis.dead[0]["times_delivered"] == str(MAX_DELIVERY_ATTEMPTS + 1)


@pytest.mark.asyncio
async def test_rotation_primary_key_conflict_is_poison(tmp_path: Path) -> None:
    redis = _FakeRedis()
    redis.new_messages.append(_message("3-0", "credential.rotate"))
    redis.pending["3-0"] = 1

    async def handler(**kwargs: object) -> None:
        del kwargs
        raise IntegrityError("INSERT", {}, Exception("duplicate key"))

    worker = _worker(redis, handler, heartbeat=tmp_path / "beat")
    await _serve_one(worker, redis)
    assert redis.acks == ["3-0"]
    assert redis.dead[0]["dead_letter_reason"] == "poison_primary_key"
    assert redis.dead[0]["job_type"] == "credential.rotate"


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

    worker = _worker(redis, handler, heartbeat=tmp_path / "beat")
    task = asyncio.create_task(worker.serve())
    await asyncio.wait_for(started.wait(), timeout=2)
    worker.request_stop()
    await asyncio.wait_for(task, timeout=2)
    leftover = [item for item in asyncio.all_tasks() if item is not asyncio.current_task()]
    for item in leftover:
        item.cancel()
    await asyncio.gather(*leftover, return_exceptions=True)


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
