"""add cas_providers for #t76 CAS login

Revision ID: t76e5f6a7b8c9
Revises: t76d4e5f6a7b8
Create Date: 2026-10-03 20:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t76e5f6a7b8c9"
down_revision: str | None = "t76d4e5f6a7b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cas_providers",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("display_name", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("server_url", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", name="uq_cas_providers_tenant_id"),
    )
    op.create_index("ix_cas_providers_tenant_id", "cas_providers", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_cas_providers_tenant_id", table_name="cas_providers")
    op.drop_table("cas_providers")
