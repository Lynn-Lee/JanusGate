"""add asset favorites

Revision ID: t80f1a2b3c4d5
Revises: t76w1a2b3c4d5
Create Date: 2026-10-10 14:00:00.000000

资产收藏。``user_id`` + ``asset_id`` 唯一。资产删除时级联删除收藏行。
``down_revision`` 接在当时的唯一 head ``t76w1a2b3c4d5`` 后面。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t80f1a2b3c4d5"
down_revision: str | None = "t76w1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "asset_favorites",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("asset_id", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name="fk_asset_favorites_asset_id_assets",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "asset_id", name="uq_asset_favorites_user_id_asset_id"),
    )
    op.create_index(op.f("ix_asset_favorites_tenant_id"), "asset_favorites", ["tenant_id"], unique=False)
    op.create_index(op.f("ix_asset_favorites_user_id"), "asset_favorites", ["user_id"], unique=False)
    op.create_index(op.f("ix_asset_favorites_asset_id"), "asset_favorites", ["asset_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_asset_favorites_asset_id"), table_name="asset_favorites")
    op.drop_index(op.f("ix_asset_favorites_user_id"), table_name="asset_favorites")
    op.drop_index(op.f("ix_asset_favorites_tenant_id"), table_name="asset_favorites")
    op.drop_table("asset_favorites")
