"""add users active_organization_id

Revision ID: e5d1a2b3c4d5
Revises: e5b1a2b3c4d5
Create Date: 2026-12-18 16:00:00.000000

E-5d 组织切换：为 ``users`` 增加可空 ``active_organization_id`` 列，承载当前
租户内用户显式激活的组织上下文。不新增表（E-4c 表清单 81/73/8 不变）；写入时
由应用层校验目标组织属当前租户、status=active 且用户可访问。存量行无需回填，
认证边界按「存储值（仍可访问）→ 用户归属组织（可访问）→ null」解析有效激活
组织。``down_revision`` 接在当时的唯一 head ``e5b1a2b3c4d5`` 后。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5d1a2b3c4d5"
down_revision: str | None = "e5b1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("active_organization_id", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "active_organization_id")