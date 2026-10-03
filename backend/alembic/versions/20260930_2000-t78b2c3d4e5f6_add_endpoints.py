"""add #t78 endpoints and endpoint routing rules

Revision ID: t78b2c3d4e5f6
Revises: t78a1b2c3d4e5
Create Date: 2026-09-30 20:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t78b2c3d4e5f6"
down_revision: str | None = "t78a1b2c3d4e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "endpoints",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("connector_id", sa.Integer(), nullable=False),
        sa.Column("protocol", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["connector_id"], ["connectors.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_endpoints_tenant_name"),
    )
    op.create_index(op.f("ix_endpoints_tenant_id"), "endpoints", ["tenant_id"], unique=False)
    op.create_index(op.f("ix_endpoints_connector_id"), "endpoints", ["connector_id"], unique=False)
    op.create_index(op.f("ix_endpoints_status"), "endpoints", ["status"], unique=False)

    op.create_table(
        "endpoint_rules",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("endpoint_id", sa.String(length=64), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("protocol", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("asset_ids_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("zone_ids_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["endpoint_id"], ["endpoints.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_endpoint_rules_tenant_name"),
    )
    op.create_index(op.f("ix_endpoint_rules_tenant_id"), "endpoint_rules", ["tenant_id"], unique=False)
    op.create_index(op.f("ix_endpoint_rules_endpoint_id"), "endpoint_rules", ["endpoint_id"], unique=False)
    op.create_index(op.f("ix_endpoint_rules_priority"), "endpoint_rules", ["priority"], unique=False)
    op.create_index(op.f("ix_endpoint_rules_enabled"), "endpoint_rules", ["enabled"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_endpoint_rules_enabled"), table_name="endpoint_rules")
    op.drop_index(op.f("ix_endpoint_rules_priority"), table_name="endpoint_rules")
    op.drop_index(op.f("ix_endpoint_rules_endpoint_id"), table_name="endpoint_rules")
    op.drop_index(op.f("ix_endpoint_rules_tenant_id"), table_name="endpoint_rules")
    op.drop_table("endpoint_rules")
    op.drop_index(op.f("ix_endpoints_status"), table_name="endpoints")
    op.drop_index(op.f("ix_endpoints_connector_id"), table_name="endpoints")
    op.drop_index(op.f("ix_endpoints_tenant_id"), table_name="endpoints")
    op.drop_table("endpoints")
