"""PR2：调度接线、worker 库超时不落到 API 引擎、调度锁。"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.database import Base
from app.core.database import engine as api_engine
from app.services.automation_scheduler import AutomationDueScheduler
from app.services.credential_rotation import CredentialRotationWorker
from app.worker.redis_stream import RedisStreamAdapter
from app.worker.sessions import WorkerDatabase, apply_worker_db_timeouts, create_worker_database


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


class _Cursor:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement: str) -> None:
        self.statements.append(statement)

    def close(self) -> None:
        return None


class _Connection:
    def __init__(self) -> None:
        self.cursor_obj = _Cursor()

    def cursor(self) -> _Cursor:
        return self.cursor_obj


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_scheduler_lock_renews_for_the_owner_and_rejects_others() -> None:
    raw = _LockRedis()
    adapter = RedisStreamAdapter(raw)  # type: ignore[arg-type]
    assert await adapter.try_scheduler_lock("lock", "pod-a", 30_000) is True
    assert await adapter.try_scheduler_lock("lock", "pod-a", 30_000) is True
    assert await adapter.try_scheduler_lock("lock", "pod-b", 30_000) is False


@pytest.mark.asyncio
async def test_worker_timeouts_are_postgres_only_and_not_the_api_engine() -> None:
    connection = _Connection()
    apply_worker_db_timeouts(
        connection,
        dialect_name="sqlite",
        statement_timeout_ms=30_000,
        lock_timeout_ms=5_000,
    )
    assert connection.cursor_obj.statements == []
    apply_worker_db_timeouts(
        connection,
        dialect_name="postgresql",
        statement_timeout_ms=30_000,
        lock_timeout_ms=5_000,
    )
    assert connection.cursor_obj.statements == [
        "SET statement_timeout = 30000",
        "SET lock_timeout = 5000",
    ]
    settings = Settings(SECRET_KEY="x" * 32, DATABASE_URL="sqlite+aiosqlite:///:memory:")
    database = create_worker_database(
        settings=settings,
        statement_timeout_ms=1_000,
        lock_timeout_ms=500,
    )
    assert isinstance(database, WorkerDatabase)
    assert database.engine is not api_engine
    await database.close()


@pytest.mark.asyncio
async def test_due_scheduler_calls_tick_and_rotations(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def _tick(**kwargs: object) -> list[object]:
        del kwargs
        calls.append("tick")
        return []

    async def _rotate(self: CredentialRotationWorker, **kwargs: object) -> int:
        del self, kwargs
        calls.append("rotate")
        return 0

    monkeypatch.setattr("app.services.automation_scheduler.tick_due_jobs_all_tenants", _tick)
    monkeypatch.setattr(CredentialRotationWorker, "run_due_rotations", _rotate)

    class _Queue:
        pass

    class _Rotator:
        async def rotate(self, account: object, rotation: object) -> object:
            del self, account, rotation
            raise AssertionError("rotator must not run")

    scheduler = AutomationDueScheduler(
        session_factory=session_factory,
        queue=_Queue(),  # type: ignore[arg-type]
        rotator=_Rotator(),  # type: ignore[arg-type]
    )
    await scheduler.run_due()
    assert calls == ["tick", "rotate"]
