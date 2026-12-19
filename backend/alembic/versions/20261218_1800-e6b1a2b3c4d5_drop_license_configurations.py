"""drop license_configurations

Revision ID: e6b1a2b3c4d5
Revises: e5d1a2b3c4d5
Create Date: 2026-12-18 18:00:00.000000

E-6b 下线 #t58 Edition/License 商业授权：项目按产品负责人书面决策直接开源
（Apache-2.0），删除 ``license_configurations`` 表及对应模型/路由/配置。
downgrade 按 baseline 定义重建空表，不恢复历史授权数据。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e6b1a2b3c4d5"
down_revision: str | None = "e5d1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("license_configurations")


def downgrade() -> None:
    op.create_table(
        "license_configurations",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("configured_edition", sa.String(length=32), nullable=False),
        sa.Column("license_verifier", sa.String(length=32), nullable=False),
        sa.Column("license_key", sa.Text(), nullable=False),
        sa.Column("license_signing_secret", sa.Text(), nullable=False),
        sa.Column("license_public_key", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )