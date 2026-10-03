"""add radius_providers for #t76 RADIUS password fallback

Revision ID: t76b2c3d4e5f6
Revises: t73c0d1e2f3a6
Create Date: 2026-10-03 14:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t76b2c3d4e5f6"
down_revision: str | None = "t73c0d1e2f3a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "radius_providers",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("host", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("port", sa.Integer(), nullable=False, server_default="1812"),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("nas_identifier", sa.String(length=64), nullable=False, server_default="janusgate"),
        sa.Column("secret_encrypted", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", name="uq_radius_providers_tenant_id"),
    )
    op.create_index("ix_radius_providers_tenant_id", "radius_providers", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_radius_providers_tenant_id", table_name="radius_providers")
    op.drop_table("radius_providers")
