"""normalize users.auth_type to lower(trim(auth_type))

Revision ID: t76n1a2b3c4d5
Revises: t20w1a2b3c4d5
Create Date: 2026-10-08 17:30:00.000000

数据迁移：把 ``users.auth_type`` 规范为 ``lower(trim(auth_type))``。
PostgreSQL ``trim()`` 只去掉首尾半角空格（例如 ``" LDAP "`` → ``"ldap"``）。
WHERE 只命中尚未规范的行，重复执行无变化（幂等）。
``down_revision`` 接在 dev 当前 head ``t20w1a2b3c4d5``。
"""
from collections.abc import Sequence

from alembic import op

revision: str = "t76n1a2b3c4d5"
down_revision: str | None = "t20w1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE users SET auth_type = lower(trim(auth_type)) "
        "WHERE auth_type <> lower(trim(auth_type))"
    )


def downgrade() -> None:
    # 无法还原原始大小写/空格，故不做任何操作。回滚安全：规范化后的小写值在旧代码下
    # 同样有效（旧代码按精确值 "ldap"/"local" 比较，规范化只会让更多行命中）。
    pass
