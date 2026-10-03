"""add gateway verify status and sealed account backups (#t73)

Revision ID: t73c0d1e2f3a6
Revises: t76a1b2c3d4e5
Create Date: 2026-10-03 12:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t73c0d1e2f3a6"
down_revision: str | None = "t76a1b2c3d4e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "accounts",
        sa.Column(
            "gateway_verify_status",
            sa.String(length=20),
            nullable=False,
            server_default="unverified",
        ),
    )
    op.add_column(
        "accounts",
        sa.Column("last_gateway_verify_message_id", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "accounts",
        sa.Column("last_gateway_verify_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "account_backups",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("message_id", sa.String(length=120), nullable=False),
        sa.Column("secret_id", sa.String(length=120), nullable=False),
        sa.Column("nonce", sa.String(length=64), nullable=False),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("message_id", name="uq_account_backups_message_id"),
    )
    op.create_index("ix_account_backups_tenant_id", "account_backups", ["tenant_id"])
    op.create_index("ix_account_backups_account_id", "account_backups", ["account_id"])


def downgrade() -> None:
    op.drop_index("ix_account_backups_account_id", table_name="account_backups")
    op.drop_index("ix_account_backups_tenant_id", table_name="account_backups")
    op.drop_table("account_backups")
    op.drop_column("accounts", "last_gateway_verify_at")
    op.drop_column("accounts", "last_gateway_verify_message_id")
    op.drop_column("accounts", "gateway_verify_status")
