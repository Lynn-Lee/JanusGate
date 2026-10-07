"""add user_groups and memberships for directory

Revision ID: t63u1a2b3c4d5
Revises: t76g7b8c9d0e1
Create Date: 2026-10-07 12:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t63u1a2b3c4d5"
down_revision: str | None = "t76g7b8c9d0e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_groups",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_user_groups_tenant_name"),
    )
    op.create_index("ix_user_groups_tenant_id", "user_groups", ["tenant_id"])

    op.create_table(
        "user_group_memberships",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("group_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["group_id"], ["user_groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("group_id", "user_id", name="uq_user_group_memberships_group_user"),
    )
    op.create_index("ix_user_group_memberships_tenant_id", "user_group_memberships", ["tenant_id"])
    op.create_index("ix_user_group_memberships_group_id", "user_group_memberships", ["group_id"])
    op.create_index("ix_user_group_memberships_user_id", "user_group_memberships", ["user_id"])
    op.create_index(
        "ix_user_group_memberships_user_tenant",
        "user_group_memberships",
        ["user_id", "tenant_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_user_group_memberships_user_tenant", table_name="user_group_memberships")
    op.drop_index("ix_user_group_memberships_user_id", table_name="user_group_memberships")
    op.drop_index("ix_user_group_memberships_group_id", table_name="user_group_memberships")
    op.drop_index("ix_user_group_memberships_tenant_id", table_name="user_group_memberships")
    op.drop_table("user_group_memberships")
    op.drop_index("ix_user_groups_tenant_id", table_name="user_groups")
    op.drop_table("user_groups")
