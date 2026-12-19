#!/usr/bin/env bash
# 模型与 Alembic 迁移一致性门禁（#t60；C-2 增加真实 PostgreSQL 门禁）。
#
# 默认（无外部数据库依赖）：用临时 aiosqlite 文件库执行 `alembic upgrade head`，再用
# `alembic check` 断言「ORM 模型 <-> 迁移链」无漂移（新增/修改模型却漏写迁移会失败），
# 最后 `downgrade base` 验证回滚链完整。PostgreSQL 专有对象（GIN 表达式索引）按方言
# 守卫，在 sqlite 下跳过，不影响一致性判定。
#
# 真实 PostgreSQL（C-2）：设置 JANUSGATE_PG_MIGRATION_URL（或第一个位置参数）为
# postgresql(+asyncpg) 连接串时，对该真实 PG 库执行同样的 upgrade head → alembic check
# → downgrade base，并额外用 pg_indexes / information_schema 校验 PostgreSQL 专有对象
# （GIN 表达式索引、secret_records.tenant_id 及其索引、C-3 audit_events.hash_algorithm
# 与 audit_chain_anchors 表/约束/索引、C-6 connector_enrollment_tokens 表/摘要唯一约束/租户索引、
# E-5a notification_templates 表/名称唯一约束/租户索引与投递报表复合索引、
# E-5b report_definitions.sql_text 可空列）真实建/删，不因方言守卫被静默跳过。
# 该库会被升级到 head 再回滚到 base，请指向专用测试库，不要指向生产库。
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root/backend"

python_bin=".venv/bin/python"
alembic_bin=".venv/bin/alembic"
# venv 的 alembic/python 可能是失效符号链接（指向它机路径）；解释器跑不起来时回退 PATH。
if [[ ! -x "$alembic_bin" ]] || ! "$python_bin" -c '' >/dev/null 2>&1; then
  python_bin="python"
  alembic_bin="alembic"
fi

# Settings 在导入期校验，提供确定性的非生产值，避免依赖开发者 .env。
export APP_ENV="${APP_ENV:-development}"
export SECRET_KEY="${SECRET_KEY:-migration-check-secret-key-migration-check-secret-key}"
export AUDIT_CHAIN_HMAC_SECRET="${AUDIT_CHAIN_HMAC_SECRET:-migration-check-audit-chain-hmac-secret-key-0001}"
export DATABASE_URL="${DATABASE_URL:-postgresql+asyncpg://janusgate:janusgate@localhost:5432/janusgate}"
export REDIS_URL="${REDIS_URL:-redis://localhost:6379/0}"

pg_url="${JANUSGATE_PG_MIGRATION_URL:-${1:-}}"

run_chain() {
  local db_url="$1"
  printf 'Applying migrations to head...\n'
  "$alembic_bin" -x "db_url=${db_url}" upgrade head

  printf 'Checking models are in sync with migrations...\n'
  "$alembic_bin" -x "db_url=${db_url}" check

  printf 'Verifying full downgrade to base...\n'
  "$alembic_bin" -x "db_url=${db_url}" downgrade base
}

if [[ -n "$pg_url" ]]; then
  case "$pg_url" in
    postgresql+asyncpg://*) ;;
    *)
      printf 'JANUSGATE_PG_MIGRATION_URL must be a postgresql+asyncpg:// URL (async driver), got: %s\n' "$pg_url" >&2
      exit 1
      ;;
  esac
  printf 'Running migration gate against real PostgreSQL...\n'
  export JANUSGATE_PG_MIGRATION_URL="$pg_url"

  printf 'Applying migrations to head on PostgreSQL...\n'
  "$alembic_bin" -x "db_url=${pg_url}" upgrade head

  printf 'Checking models are in sync with migrations on PostgreSQL...\n'
  "$alembic_bin" -x "db_url=${pg_url}" check

  printf 'Verifying PostgreSQL-specific objects exist after upgrade...\n'
  "$python_bin" - <<'PY'
import asyncio
import os

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


async def main() -> None:
    engine = create_async_engine(os.environ["JANUSGATE_PG_MIGRATION_URL"])
    try:
        async with engine.connect() as conn:
            gin = (
                await conn.execute(
                    text(
                        "SELECT indexdef FROM pg_indexes "
                        "WHERE indexname = 'ix_session_command_events_search_vector'"
                    )
                )
            ).scalar_one_or_none()
            assert gin is not None and "USING gin" in gin, "GIN 表达式索引未真实创建"
            tenant_nullable = (
                await conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_name = 'secret_records' AND column_name = 'tenant_id'"
                    )
                )
            ).scalar_one_or_none()
            assert tenant_nullable == "NO", "secret_records.tenant_id 缺失或可空"
            tenant_index = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM pg_indexes WHERE indexname = 'ix_secret_records_tenant_id'"
                    )
                )
            ).scalar_one_or_none()
            assert tenant_index is not None, "secret_records 租户索引未创建"
            # C-3：审计链算法列与锚定表真实建。
            hash_algo_nullable = (
                await conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_name = 'audit_events' AND column_name = 'hash_algorithm'"
                    )
                )
            ).scalar_one_or_none()
            assert hash_algo_nullable == "NO", "audit_events.hash_algorithm 缺失或可空"
            anchor_unique = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM pg_indexes "
                        "WHERE indexname = 'uq_audit_chain_anchors_tenant_sequence'"
                    )
                )
            ).scalar_one_or_none()
            assert anchor_unique is not None, "audit_chain_anchors 租户序号唯一约束未创建"
            anchor_index = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM pg_indexes WHERE indexname = 'ix_audit_chain_anchors_tenant_id'"
                    )
                )
            ).scalar_one_or_none()
            assert anchor_index is not None, "audit_chain_anchors 租户索引未创建"
            # C-6：连接器 enrollment token 表/唯一摘要约束/租户索引真实建。
            enrollment_table = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.tables "
                        "WHERE table_name = 'connector_enrollment_tokens'"
                    )
                )
            ).scalar_one_or_none()
            assert enrollment_table is not None, "connector_enrollment_tokens 表未创建"
            enrollment_digest_unique = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM pg_indexes "
                        "WHERE indexname = 'uq_connector_enrollment_tokens_digest'"
                    )
                )
            ).scalar_one_or_none()
            assert enrollment_digest_unique is not None, "enrollment token 摘要唯一约束未创建"
            enrollment_tenant_index = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM pg_indexes "
                        "WHERE indexname = 'ix_connector_enrollment_tokens_tenant_id'"
                    )
                )
            ).scalar_one_or_none()
            assert enrollment_tenant_index is not None, "enrollment token 租户索引未创建"
            digest_nullable = (
                await conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_name = 'connector_enrollment_tokens' "
                        "AND column_name = 'token_digest'"
                    )
                )
            ).scalar_one_or_none()
            assert digest_nullable == "NO", "connector_enrollment_tokens.token_digest 缺失或可空"
            # E-5a：通知模板表/租户内名称唯一约束/租户索引与投递报表复合索引真实建。
            template_table = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.tables "
                        "WHERE table_name = 'notification_templates'"
                    )
                )
            ).scalar_one_or_none()
            assert template_table is not None, "notification_templates 表未创建"
            template_name_unique = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM pg_indexes "
                        "WHERE indexname = 'uq_notification_templates_tenant_name'"
                    )
                )
            ).scalar_one_or_none()
            assert template_name_unique is not None, "模板租户内名称唯一约束未创建"
            template_tenant_index = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM pg_indexes "
                        "WHERE indexname = 'ix_notification_templates_tenant_id'"
                    )
                )
            ).scalar_one_or_none()
            assert template_tenant_index is not None, "notification_templates 租户索引未创建"
            delivery_tenant_created_index = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM pg_indexes "
                        "WHERE indexname = 'ix_notification_deliveries_tenant_created'"
                    )
                )
            ).scalar_one_or_none()
            assert delivery_tenant_created_index is not None, "投递报表 (tenant_id, created_at) 复合索引未创建"
            # E-5b：自定义 SQL 报表 report_definitions.sql_text 可空列真实建。
            report_sql_text = (
                await conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_name = 'report_definitions' AND column_name = 'sql_text'"
                    )
                )
            ).scalar_one_or_none()
            assert report_sql_text == "YES", "report_definitions.sql_text 缺失或不可空"
            # 模型侧仍须定义该表达式索引：env.py 仅排除两侧都在的变更比对，
            # 模型侧删除由 alembic check 检出，这里再断言模型 metadata 仍含该索引。
            import app.models  # noqa: F401  注册全部 ORM 表
            from app.core.database import Base

            command_events = Base.metadata.tables["session_command_events"]
            assert any(
                idx.name == "ix_session_command_events_search_vector"
                for idx in command_events.indexes
            ), "模型侧缺失 GIN 表达式索引定义"
    finally:
        await engine.dispose()


asyncio.run(main())
PY

  printf 'Verifying full downgrade to base on PostgreSQL...\n'
  "$alembic_bin" -x "db_url=${pg_url}" downgrade base

  printf 'Verifying PostgreSQL-specific objects are gone after downgrade...\n'
  "$python_bin" - <<'PY'
import asyncio
import os

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


async def main() -> None:
    engine = create_async_engine(os.environ["JANUSGATE_PG_MIGRATION_URL"])
    try:
        async with engine.connect() as conn:
            gin = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM pg_indexes "
                        "WHERE indexname = 'ix_session_command_events_search_vector'"
                    )
                )
            ).scalar_one_or_none()
            assert gin is None, "downgrade 后 GIN 表达式索引仍存在"
            tenant_col = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = 'secret_records' AND column_name = 'tenant_id'"
                    )
                )
            ).scalar_one_or_none()
            assert tenant_col is None, "downgrade 后 secret_records.tenant_id 仍存在"
            hash_algo_col = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = 'audit_events' AND column_name = 'hash_algorithm'"
                    )
                )
            ).scalar_one_or_none()
            assert hash_algo_col is None, "downgrade 后 audit_events.hash_algorithm 仍存在"
            anchor_table = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.tables "
                        "WHERE table_name = 'audit_chain_anchors'"
                    )
                )
            ).scalar_one_or_none()
            assert anchor_table is None, "downgrade 后 audit_chain_anchors 仍存在"
            enrollment_table = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.tables "
                        "WHERE table_name = 'connector_enrollment_tokens'"
                    )
                )
            ).scalar_one_or_none()
            assert enrollment_table is None, "downgrade 后 connector_enrollment_tokens 仍存在"
            template_table = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.tables "
                        "WHERE table_name = 'notification_templates'"
                    )
                )
            ).scalar_one_or_none()
            assert template_table is None, "downgrade 后 notification_templates 仍存在"
            delivery_tenant_created_index = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM pg_indexes "
                        "WHERE indexname = 'ix_notification_deliveries_tenant_created'"
                    )
                )
            ).scalar_one_or_none()
            assert delivery_tenant_created_index is None, "downgrade 后投递报表复合索引仍存在"
            report_sql_text = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = 'report_definitions' AND column_name = 'sql_text'"
                    )
                )
            ).scalar_one_or_none()
            assert report_sql_text is None, "downgrade 后 report_definitions.sql_text 仍存在"
    finally:
        await engine.dispose()


asyncio.run(main())
PY

  printf 'PostgreSQL migration consistency check passed\n'
else
  tmp_db="$(mktemp -t janusgate-migrations.XXXXXX.sqlite)"
  cleanup() { rm -f "$tmp_db"; }
  trap cleanup EXIT

  run_chain "sqlite+aiosqlite:///${tmp_db}"
  printf 'Migration consistency check passed\n'
fi