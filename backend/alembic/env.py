"""Alembic 运行环境。

连接串优先取 Alembic `-x db_url=...` 参数，否则回落到应用 `Settings.DATABASE_URL`；
支持 async 驱动（生产 asyncpg、离线自检 aiosqlite）。导入 ``app.models`` 是为了把
全部 ORM 表注册到 ``Base.metadata``，autogenerate 才能看到完整 schema。
"""
from __future__ import annotations

import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

import app.models  # noqa: F401  注册全部 ORM 表到 Base.metadata
from alembic import context
from app.core.config import settings
from app.core.database import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _enable_regconfig_literal_rendering() -> None:
    """让 PG 编译器能渲染 ``REGCONFIG`` 字面量，供 ``alembic check`` 比对表达式索引。

    模型侧 GIN 索引 ``to_tsvector('simple', ...)`` 的 ``'simple'`` 被推断为
    ``REGCONFIG``，SQLAlchemy 默认没有该类型的字面量渲染器，``alembic check``
    在真实 PG 上比对 ``ix_session_command_events_search_vector`` 时会 CompileError。
    这里补一个 ``'value'::regconfig`` 渲染（仅作用于本迁移进程），避免 ``alembic check``
    崩溃；表达式索引反射结果与模型的括号化差异另由 ``_include_object`` 在 PG 比对时
    排除，其真实存在由迁移门禁用 ``pg_indexes`` 校验。sqlite 门禁不受影响。
    """
    from sqlalchemy.dialects.postgresql import REGCONFIG
    from sqlalchemy.dialects.postgresql.base import PGCompiler

    original = PGCompiler.render_literal_value

    def render_literal_value(self: PGCompiler, value: object, type_: object) -> str:
        if isinstance(type_, REGCONFIG):
            return f"'{value}'::regconfig"
        return original(self, value, type_)

    PGCompiler.render_literal_value = render_literal_value  # type: ignore[method-assign]


_enable_regconfig_literal_rendering()

# 手工维护的 GIN 表达式索引。autogenerate 无法可靠比对表达式索引（PG 反射结果与
# 模型表达式的括号化不同，会被误判为变更），故仅排除「模型与库两侧都存在」时的变更
# 比对（reflected=False 且 compare_to 非空）；模型侧删除（库有模型无，reflected=True）
# 与新增不排除，仍会被 alembic check 检出。其 DB 侧真实存在由 scripts/check-migrations.sh
# 的 PG 门禁用 pg_indexes 校验，模型侧存在由门禁断言 Base.metadata 仍含该索引。
# sqlite 下该索引按方言守卫不创建，模型侧 ddl_if 也不含它，比对不受影响。
_MANUAL_EXPRESSION_INDEXES = frozenset({"ix_session_command_events_search_vector"})


def _include_object(
    obj: object, name: str | None, type_: str, reflected: bool, compare_to: object
) -> bool:
    """autogenerate 比对过滤：仅排除 PG 下手工表达式索引的「两侧都在」变更比对。"""
    return not (
        type_ == "index"
        and name in _MANUAL_EXPRESSION_INDEXES
        and not reflected
        and compare_to is not None
        and context.get_bind().dialect.name == "postgresql"
    )


def _database_url() -> str:
    """解析目标数据库连接串：`-x db_url=` 优先，否则用应用配置。"""
    x_args = context.get_x_argument(as_dictionary=True)
    return x_args.get("db_url") or settings.DATABASE_URL


def run_migrations_offline() -> None:
    """离线（--sql）模式：只按 URL 生成 SQL，不建立实际连接。"""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_migrations(connection: Connection) -> None:
    """在给定同步连接上执行迁移（供 async run_sync 回调）。"""
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_object=_include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """在线模式：用 async 引擎连接目标库并执行迁移。"""
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = _database_url()
    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
