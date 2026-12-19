"""add report definitions sql_text

Revision ID: e5b1a2b3c4d5
Revises: e5a1a2b3c4d5
Create Date: 2026-12-18 14:00:00.000000

E-5b 自定义 SQL 报表：为 ``report_definitions`` 增加可空 ``sql_text`` 列，承载
租户级只读 SELECT 原文（内置模板报表该列为空）。不新增表，租户内名称唯一约束
与租户索引沿用既有定义。``down_revision`` 接在当时的唯一 head ``e5a1a2b3c4d5`` 后。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5b1a2b3c4d5"
down_revision: str | None = "e5a1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("report_definitions", sa.Column("sql_text", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("report_definitions", "sql_text")