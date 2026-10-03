"""add #t70 graphical session leases

Revision ID: t70a1b2c3d4e5
Revises: b9c0d1e2f3a5
Create Date: 2026-09-28 12:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t70a1b2c3d4e5"
down_revision: str | None = "b9c0d1e2f3a5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "graphical_session_leases",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("subject_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=120), nullable=False),
        sa.Column("asset_id", sa.String(length=120), nullable=False),
        sa.Column("account_id", sa.String(length=120), nullable=False),
        sa.Column("protocol", sa.String(length=8), nullable=False),
        sa.Column("ticket_digest", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("gateway_session_id", sa.String(length=120), nullable=False),
        sa.Column("recording_id", sa.Integer(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["recording_id"], ["session_recordings.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ticket_digest", name="uq_graphical_leases_ticket_digest"),
    )
    op.create_index(
        "ix_graphical_session_leases_tenant_id",
        "graphical_session_leases",
        ["tenant_id"],
    )
    op.create_index(
        "ix_graphical_session_leases_subject_id",
        "graphical_session_leases",
        ["subject_id"],
    )
    op.create_index(
        "ix_graphical_session_leases_session_id",
        "graphical_session_leases",
        ["session_id"],
    )
    op.create_index(
        "ix_graphical_session_leases_asset_id",
        "graphical_session_leases",
        ["asset_id"],
    )
    op.create_index(
        "ix_graphical_session_leases_account_id",
        "graphical_session_leases",
        ["account_id"],
    )
    op.create_index(
        "ix_graphical_session_leases_recording_id",
        "graphical_session_leases",
        ["recording_id"],
    )
    op.create_index(
        "ix_graphical_leases_tenant_status_expiry",
        "graphical_session_leases",
        ["tenant_id", "status", "expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_graphical_leases_tenant_status_expiry", table_name="graphical_session_leases")
    op.drop_index("ix_graphical_session_leases_recording_id", table_name="graphical_session_leases")
    op.drop_index("ix_graphical_session_leases_account_id", table_name="graphical_session_leases")
    op.drop_index("ix_graphical_session_leases_asset_id", table_name="graphical_session_leases")
    op.drop_index("ix_graphical_session_leases_session_id", table_name="graphical_session_leases")
    op.drop_index("ix_graphical_session_leases_subject_id", table_name="graphical_session_leases")
    op.drop_index("ix_graphical_session_leases_tenant_id", table_name="graphical_session_leases")
    op.drop_table("graphical_session_leases")
