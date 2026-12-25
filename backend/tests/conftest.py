"""Test bootstrap for JanusGate backend.

The application validates SECRET_KEY at import time. Tests provide a deterministic
non-production key so local/unit test runs do not depend on a developer .env file.
"""
from __future__ import annotations

import os
import shutil
import socket
import sys
from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("SECRET_KEY", "test-secret-key-" + "x" * 48)
os.environ.setdefault("AUDIT_CHAIN_HMAC_SECRET", "test-audit-chain-hmac-secret-" + "x" * 32)
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://janusgate:janusgate@localhost:5432/janusgate",
)
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")


from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.exc import DisconnectionError  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import ConnectionPoolEntry  # noqa: E402

from app.api.audits.service import audit_service, repository  # noqa: E402
from app.core.database import Base  # noqa: E402
from app.main import app  # noqa: E402
from app.observability.metrics import metrics_registry  # noqa: E402


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    if collection_path.parent.name == "e2e_targets" and "real_targets" not in config.option.markexpr:
        if collection_path.name in ("test_real_openssh.py", "test_real_openssh_proxy_gateway.py"):
            return os.getenv("JANUSGATE_REQUIRE_REAL_SSH") != "1"
        if collection_path.name == "test_real_keycloak.py":
            return os.getenv("JANUSGATE_REQUIRE_REAL_IDP") != "1"
    return None


@pytest.fixture
def webhook_dns(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Give the reserved .test webhook fixtures a deterministic public DNS answer."""
    lookup = Mock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    return lookup


@pytest.fixture(autouse=True)
def reset_app_state() -> None:
    repository.clear()
    metrics_registry.reset()
    app.dependency_overrides.clear()
    yield
    repository.clear()
    metrics_registry.reset()
    app.dependency_overrides.clear()


@pytest.fixture(scope="session")
def audit_schema_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """会话级一次性建好 schema 模板；每测试复制文件远比每测试 create_all 便宜。"""
    template = tmp_path_factory.mktemp("audit-schema") / "audit-template.db"
    engine = create_engine(f"sqlite:///{template}")
    try:
        Base.metadata.create_all(engine)
    finally:
        engine.dispose()
    return template


@pytest.fixture(autouse=True)
async def audit_db(
    tmp_path: Path, audit_schema_template: Path
) -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    """给每个测试一套隔离的文件 sqlite 审计账本（每会话独立连接）。

    AuditService 自管读写会话，这里把它的读/写 session_factory 都换成本引擎的工厂，
    从而与各测试自己的 `get_db`/`get_read_db` 覆盖完全解耦——审计读写永远落在本引擎。

    不能用 StaticPool 内存库：并发 AsyncSession 共享同一条 DBAPI 连接时，事务状态
    互相可见，一方 commit 后的 refresh/close（含连接归还 reset ROLLBACK）会抹掉另一
    方已 flush 未 commit 的写入，令 post-commit refresh 找不到行（偶发
    InvalidRequestError）。文件库让每个会话拿独立连接，与生产 PG 语义一致；
    timeout 让并发写按 SQLite 忙等串行化而不是直接报 database is locked。
    schema 来自会话级模板文件复制，避免每测试重复 create_all 的开销。
    """
    db_path = tmp_path / "audit-ledger.db"
    shutil.copyfile(audit_schema_template, db_path)
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine.sync_engine, "checkout")
    def reject_dead_connection(_dbapi: object, record: ConnectionPoolEntry, _proxy: object) -> None:
        # TestClient cancellation can interrupt invalidation after aiosqlite starts stopping.
        driver = record.driver_connection
        if not driver._running or driver._connection is None:
            raise DisconnectionError("Audit SQLite connection is stopping or closed")

    factory = async_sessionmaker(engine, expire_on_commit=False)

    original_reaper_factory = app.state.gateway.reaper.factory
    app.state.gateway.reaper.factory = factory
    original_write = audit_service._session_factory
    original_read = audit_service._read_session_factory
    audit_service._session_factory = factory
    audit_service._read_session_factory = factory
    try:
        yield factory
    finally:
        app.state.gateway.reaper.factory = original_reaper_factory
        audit_service._session_factory = original_write
        audit_service._read_session_factory = original_read
        await engine.dispose()


def _guard_aiosqlite_close_after_worker_stop() -> None:
    """Keep aiosqlite close from waiting forever on a stopped worker thread.

    Test fixtures use file-backed aiosqlite. When a pooled connection is
    abandoned and later terminated, SQLAlchemy awaits
    ``aiosqlite.Connection.close()``. That coroutine ends by awaiting the
    future returned by ``stop()``. If the worker thread has already exited,
    or exits before it handles this stop sentinel, nobody completes the
    future. During TestClient portal shutdown the close task is cancelled
    while awaiting the sqlite close, the cancellation is delivered there,
    and the ``finally`` then waits on the stop future without being
    cancellable again, so the portal thread never joins and pytest times out.
    """
    import asyncio

    import aiosqlite

    async def close(self: aiosqlite.Connection) -> None:
        if self._connection is None:
            return
        cancelled: asyncio.CancelledError | None = None
        try:
            if self._running and self._thread.is_alive():
                try:
                    await self._execute(self._conn.close)
                except asyncio.CancelledError as exc:
                    cancelled = exc
                except Exception:
                    pass
        finally:
            self._connection = None
            if self._thread.is_alive():
                future = self.stop()
                if future is not None:
                    try:
                        await asyncio.wait_for(future, timeout=2)
                    except TimeoutError:
                        pass
                    except asyncio.CancelledError as exc:
                        cancelled = cancelled or exc
            else:
                self._running = False
        if cancelled is not None:
            raise cancelled

    aiosqlite.Connection.close = close  # type: ignore[method-assign]


_guard_aiosqlite_close_after_worker_stop()
