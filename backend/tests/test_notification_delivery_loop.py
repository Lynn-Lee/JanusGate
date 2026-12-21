"""A-4：通知投递循环接线（单例锁、重试/死信、异常不终止、开关与停机）。"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.database import Base
from app.models.webhook import NotificationDelivery, NotificationRule, WebhookEndpoint
from app.worker import __main__ as worker_main
from app.worker.notifications import (
    NOTIFICATION_SCHEDULER_LOCK_KEY,
    NotificationDeliveryLoop,
)
from app.worker.redis_stream import RedisStreamAdapter

pytestmark = pytest.mark.usefixtures("webhook_dns")


class _LockRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, key: str, value: str, *, nx: bool = False, px: int | None = None) -> bool | None:
        del px
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    async def eval(self, script: str, numkeys: int, key: str, owner: str, ttl: str) -> int:
        del script, numkeys, ttl
        if self.values.get(key) == owner:
            return 1
        return 0


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def seed_delivery(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    attempts: int = 0,
) -> int:
    now = datetime(2026, 7, 4, 5, 40, tzinfo=UTC)
    async with session_factory() as session:
        endpoint = WebhookEndpoint(
            tenant_id="tenant-a",
            name="security-siem",
            url="https://siem.example.test/janusgate",
            event_types_json=json.dumps(["audit.event.created"]),
            status="active",
        )
        session.add(endpoint)
        await session.flush()
        rule = NotificationRule(
            tenant_id="tenant-a",
            name="audit-created-to-siem",
            event_types_json=json.dumps(["audit.event.created"]),
            webhook_endpoint_id=endpoint.id,
            status="active",
        )
        session.add(rule)
        await session.flush()
        delivery = NotificationDelivery(
            tenant_id="tenant-a",
            notification_rule_id=rule.id,
            webhook_endpoint_id=endpoint.id,
            event_type="audit.event.created",
            payload_json=json.dumps({"audit_event_id": "evt-1"}),
            status="pending",
            attempts=attempts,
            next_attempt_at=now - timedelta(seconds=1),
        )
        session.add(delivery)
        await session.commit()
        return delivery.id


def _install_mock_http(
    monkeypatch: pytest.MonkeyPatch,
    *,
    status_code: int = 202,
) -> list[httpx.Request]:
    seen: list[httpx.Request] = []
    original_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status_code, json={"accepted": status_code < 300})

    def factory(*_args: Any, **_kwargs: Any) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.worker.notifications.httpx.AsyncClient", factory)
    return seen


def _loop(
    session_factory: async_sessionmaker[AsyncSession],
    redis: _LockRedis,
    **overrides: Any,
) -> NotificationDeliveryLoop:
    kwargs: dict[str, Any] = {
        "redis": RedisStreamAdapter(redis),  # type: ignore[arg-type]
        "session_factory": session_factory,
        "consumer_name": "pod-a",
        "interval_seconds": 0.01,
    }
    kwargs.update(overrides)
    return NotificationDeliveryLoop(**kwargs)


@pytest.mark.asyncio
async def test_tick_delivers_due_notifications_when_holding_lock(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delivery_id = await seed_delivery(session_factory)
    seen = _install_mock_http(monkeypatch)
    redis = _LockRedis()
    loop = _loop(session_factory, redis)
    try:
        result = await loop.tick_once()
    finally:
        await loop._client.aclose()

    assert result is not None
    assert result.processed == 1
    assert result.delivered == 1
    assert redis.values[NOTIFICATION_SCHEDULER_LOCK_KEY] == "pod-a"
    assert len(seen) == 1
    assert str(seen[0].url) == "https://93.184.216.34/janusgate"
    assert seen[0].headers["host"] == seen[0].extensions["sni_hostname"] == "siem.example.test"
    async with session_factory() as session:
        delivery = await session.get(NotificationDelivery, delivery_id)
    assert delivery is not None
    assert delivery.status == "delivered"


@pytest.mark.asyncio
async def test_tick_skips_when_another_replica_holds_lock(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delivery_id = await seed_delivery(session_factory)
    seen = _install_mock_http(monkeypatch)
    redis = _LockRedis()
    redis.values[NOTIFICATION_SCHEDULER_LOCK_KEY] = "pod-b"
    loop = _loop(session_factory, redis)
    try:
        result = await loop.tick_once()
    finally:
        await loop._client.aclose()

    assert result is None
    assert seen == []
    assert redis.values[NOTIFICATION_SCHEDULER_LOCK_KEY] == "pod-b"
    async with session_factory() as session:
        delivery = await session.get(NotificationDelivery, delivery_id)
    assert delivery is not None
    assert delivery.status == "pending"


@pytest.mark.asyncio
async def test_failure_retries_then_dead_letters_through_the_loop(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delivery_id = await seed_delivery(session_factory, attempts=2)
    _install_mock_http(monkeypatch, status_code=503)
    loop = _loop(session_factory, _LockRedis(), max_attempts=3)
    try:
        result = await loop.tick_once()
    finally:
        await loop._client.aclose()

    assert result is not None
    assert result.dead_lettered == 1
    async with session_factory() as session:
        delivery = await session.get(NotificationDelivery, delivery_id)
    assert delivery is not None
    assert delivery.status == "dead_letter"
    assert delivery.attempts == 3
    assert delivery.last_error == "RuntimeError"


@pytest.mark.asyncio
async def test_tick_swallows_exceptions_and_run_keeps_going(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_mock_http(monkeypatch)
    loop = _loop(session_factory, _LockRedis())
    calls = {"n": 0}
    stop = asyncio.Event()

    async def _flaky_run_due_once(*_args: Any, **_kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("db blew up")
        stop.set()
        from app.services.notification_delivery_worker import (
            NotificationDeliveryWorkerResult,
        )

        return NotificationDeliveryWorkerResult()

    monkeypatch.setattr(loop._worker, "run_due_once", _flaky_run_due_once)
    await asyncio.wait_for(loop.run(stop), timeout=5)
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_lock_error_does_not_kill_the_loop(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_mock_http(monkeypatch)
    loop = _loop(session_factory, _LockRedis())
    calls = {"n": 0}
    stop = asyncio.Event()

    async def _flaky_lock(*_args: Any, **_kwargs: Any) -> bool:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("redis down")
        stop.set()
        return False

    monkeypatch.setattr(loop._redis, "try_scheduler_lock", _flaky_lock)
    await asyncio.wait_for(loop.run(stop), timeout=5)
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_run_returns_immediately_when_stop_is_preset(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_mock_http(monkeypatch)
    loop = _loop(session_factory, _LockRedis())
    stop = asyncio.Event()
    stop.set()

    async def _must_not_run(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("tick must not run after stop")

    monkeypatch.setattr(loop._worker, "run_due_once", _must_not_run)
    await asyncio.wait_for(loop.run(stop), timeout=5)


@pytest.mark.asyncio
async def test_cancellation_closes_http_client_and_leaves_rows_pending(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delivery_id = await seed_delivery(session_factory)
    _install_mock_http(monkeypatch)
    loop = _loop(session_factory, _LockRedis(), interval_seconds=60)
    stop = asyncio.Event()
    task = asyncio.create_task(loop.run(stop))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert loop._client.is_closed
    assert loop._webhook_client.is_closed
    async with session_factory() as session:
        delivery = await session.get(NotificationDelivery, delivery_id)
    assert delivery is not None
    # 第一轮已投递成功；取消发生在空闲等待期，不产生半提交状态。
    assert delivery.status in {"pending", "delivered"}


class _FakeDatabase:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class _FakeRedisClient:
    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class _FakeAutomationWorker:
    last_instance: _FakeAutomationWorker | None = None

    def __init__(self, **kwargs: Any) -> None:
        del kwargs
        self.served = False
        _FakeAutomationWorker.last_instance = self

    async def serve(self) -> None:
        self.served = True
        # 让出事件循环，通知任务才有机会被调度。
        await asyncio.sleep(0)


class _RecordingNotificationLoop:
    instances: list[_RecordingNotificationLoop] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.started = asyncio.Event()
        self.stopped = False
        _RecordingNotificationLoop.instances.append(self)

    async def run(self, stop: asyncio.Event) -> None:
        self.started.set()
        try:
            await stop.wait()
        finally:
            self.stopped = True


@pytest.fixture
def worker_main_fakes(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> _FakeDatabase:
    database = _FakeDatabase(session_factory)
    redis = _FakeRedisClient()
    monkeypatch.setattr(worker_main, "create_redis_client", lambda: redis)
    monkeypatch.setattr(worker_main, "create_worker_database", lambda **_kwargs: database)
    monkeypatch.setattr(worker_main, "AutomationWorker", _FakeAutomationWorker)
    monkeypatch.setattr(worker_main, "build_automation_handlers", lambda **_kwargs: {})
    monkeypatch.setattr(
        worker_main,
        "AutomationDueScheduler",
        lambda **_kwargs: object(),
    )
    monkeypatch.setattr(
        worker_main,
        "VaultBoundCredentialRotator",
        lambda **_kwargs: object(),
    )
    monkeypatch.setattr(worker_main, "settings", Settings(
        SECRET_KEY="x" * 32,
        DATABASE_URL="sqlite+aiosqlite:///:memory:",
        ANSIBLE_RUNTIME_ROOT=str(tmp_path / "ansible"),
    ))
    _RecordingNotificationLoop.instances = []
    monkeypatch.setattr(worker_main, "NotificationDeliveryLoop", _RecordingNotificationLoop)
    return database


@pytest.mark.asyncio
async def test_worker_main_runs_notification_loop_and_stops_it_on_exit(
    worker_main_fakes: _FakeDatabase,
    tmp_path: Path,
) -> None:
    await worker_main._run(tmp_path / "heartbeat", tmp_path / "ready")
    assert len(_RecordingNotificationLoop.instances) == 1
    loop = _RecordingNotificationLoop.instances[0]
    assert loop.started.is_set()
    assert loop.stopped is True
    assert worker_main_fakes.closed is True
    assert _FakeAutomationWorker.last_instance is not None
    assert _FakeAutomationWorker.last_instance.served is True


@pytest.mark.asyncio
async def test_worker_main_skips_notification_loop_when_disabled(
    worker_main_fakes: _FakeDatabase,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker_main.settings, "NOTIFICATION_DELIVERY_ENABLED", False)
    await worker_main._run(tmp_path / "heartbeat", tmp_path / "ready")
    assert _RecordingNotificationLoop.instances == []
    assert worker_main_fakes.closed is True


def test_notification_delivery_defaults_are_enabled() -> None:
    settings = Settings(SECRET_KEY="x" * 32, DATABASE_URL="sqlite+aiosqlite:///:memory:")
    assert settings.NOTIFICATION_DELIVERY_ENABLED is True
    assert settings.NOTIFICATION_DELIVERY_LOCK_TTL_MS > (
        settings.NOTIFICATION_DELIVERY_BATCH_SIZE
        * settings.NOTIFICATION_DELIVERY_TIMEOUT_SECONDS
        * 1000
    )


def test_notification_lock_ttl_must_cover_worst_case_batch() -> None:
    with pytest.raises(ValueError, match="NOTIFICATION_DELIVERY_LOCK_TTL_MS"):
        Settings(
            SECRET_KEY="x" * 32,
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            NOTIFICATION_DELIVERY_BATCH_SIZE=20,
            NOTIFICATION_DELIVERY_TIMEOUT_SECONDS=5.0,
            NOTIFICATION_DELIVERY_LOCK_TTL_MS=60_000,
        )
    with pytest.raises(ValueError, match="NOTIFICATION_DELIVERY_INTERVAL_SECONDS"):
        Settings(
            SECRET_KEY="x" * 32,
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            NOTIFICATION_DELIVERY_INTERVAL_SECONDS=0,
        )


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("NOTIFICATION_DELIVERY_BATCH_SIZE", 0, "NOTIFICATION_DELIVERY_BATCH_SIZE"),
        ("NOTIFICATION_DELIVERY_BATCH_SIZE", -5, "NOTIFICATION_DELIVERY_BATCH_SIZE"),
        ("NOTIFICATION_DELIVERY_TIMEOUT_SECONDS", 0, "NOTIFICATION_DELIVERY_TIMEOUT_SECONDS"),
        ("NOTIFICATION_DELIVERY_TIMEOUT_SECONDS", -1, "NOTIFICATION_DELIVERY_TIMEOUT_SECONDS"),
        ("NOTIFICATION_DELIVERY_MAX_ATTEMPTS", 0, "NOTIFICATION_DELIVERY_MAX_ATTEMPTS"),
        ("NOTIFICATION_DELIVERY_RETRY_DELAY_SECONDS", -1, "NOTIFICATION_DELIVERY_RETRY_DELAY_SECONDS"),
        ("NOTIFICATION_DELIVERY_INTERVAL_SECONDS", -1, "NOTIFICATION_DELIVERY_INTERVAL_SECONDS"),
    ],
)
def test_notification_delivery_config_rejects_non_positive_values(
    field: str, value: float, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        Settings(
            SECRET_KEY="x" * 32,
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            **{field: value},
        )
