"""normalize auth_type edge whitespace beyond half-width spaces

Revision ID: t76w1a2b3c4d5
Revises: t76n1a2b3c4d5
Create Date: 2026-10-10 12:00:00.000000

数据迁移：把 ``users.auth_type`` 再规范一次。上一版 ``t76n1a2b3c4d5`` 只用
``lower(trim(auth_type))``，PostgreSQL ``trim()`` 不去制表符、回车和换行。
本版与运行时 ``normalize_auth_type`` 使用同一组字符：空格、制表符、回车、换行。
SQLite 用 ``trim(x, char(...))``，PostgreSQL 用 ``btrim(x, chr(...))``。
WHERE 只命中尚未规范的行，重复执行无变化（幂等）。
``down_revision`` 接在当时的唯一 head ``t76n1a2b3c4d5`` 后面。
"""
from collections.abc import Sequence

from alembic import op

revision: str = "t76w1a2b3c4d5"
down_revision: str | None = "t76n1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SQLITE_EXPR = "lower(trim(auth_type, char(32) || char(9) || char(13) || char(10)))"
_POSTGRES_EXPR = "lower(btrim(auth_type, chr(32) || chr(9) || chr(13) || chr(10)))"


def upgrade() -> None:
    expr = _SQLITE_EXPR if op.get_bind().dialect.name == "sqlite" else _POSTGRES_EXPR
    op.execute(f"UPDATE users SET auth_type = {expr} WHERE auth_type <> {expr}")


def downgrade() -> None:
    # 原始首尾空白无法还原。回滚后的值已经是小写且去掉了这四类空白，旧的
    # ``lower(trim(auth_type))`` 与精确 ``ldap`` 比较都能命中，故不做任何操作。
    pass
