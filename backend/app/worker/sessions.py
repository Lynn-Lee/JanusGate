"""Worker 专用数据库连接。

statement_timeout 和 lock_timeout 只注册在这个引擎上。API 进程继续用
``app.core.database`` 里的引擎，不会带上这两个超时。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import Settings


@dataclass
class WorkerDatabase:
    session_factory: async_sessionmaker[AsyncSession]
    engine: AsyncEngine

    async def close(self) -> None:
        await self.engine.dispose()


def create_worker_database(
    *,
    settings: Settings,
    statement_timeout_ms: int,
    lock_timeout_ms: int,
) -> WorkerDatabase:
    engine_kwargs: dict[str, object] = {"pool_pre_ping": True}
    if settings.DATABASE_URL.startswith("sqlite"):
        engine_kwargs = {"poolclass": NullPool}
    else:
        engine_kwargs.update(
            {
                "pool_size": settings.DB_POOL_SIZE,
                "max_overflow": settings.DB_MAX_OVERFLOW,
                "pool_timeout": settings.DB_POOL_TIMEOUT,
            }
        )
    engine = create_async_engine(settings.DATABASE_URL, **engine_kwargs)
    install_worker_db_timeouts(
        engine,
        statement_timeout_ms=statement_timeout_ms,
        lock_timeout_ms=lock_timeout_ms,
    )
    factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )
    return WorkerDatabase(session_factory=factory, engine=engine)


def install_worker_db_timeouts(
    engine: AsyncEngine,
    *,
    statement_timeout_ms: int,
    lock_timeout_ms: int,
) -> None:
    """连接建立后设置超时。只对 PostgreSQL 生效，SQLite 测试连接跳过。"""

    statement_ms = int(statement_timeout_ms)
    lock_ms = int(lock_timeout_ms)

    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_connection: object, connection_record: object) -> None:
        del connection_record
        apply_worker_db_timeouts(
            dbapi_connection,
            dialect_name=engine.sync_engine.dialect.name,
            statement_timeout_ms=statement_ms,
            lock_timeout_ms=lock_ms,
        )


def apply_worker_db_timeouts(
    dbapi_connection: object,
    *,
    dialect_name: str,
    statement_timeout_ms: int,
    lock_timeout_ms: int,
) -> None:
    if dialect_name != "postgresql":
        return
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    try:
        cursor.execute(f"SET statement_timeout = {int(statement_timeout_ms)}")
        cursor.execute(f"SET lock_timeout = {int(lock_timeout_ms)}")
    finally:
        cursor.close()
