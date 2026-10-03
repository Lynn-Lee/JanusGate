"""add users.sms_mfa_enabled for #t76 SMS MFA

Revision ID: t76d4e5f6a7b8
Revises: t76c3d4e5f6a7
Create Date: 2026-10-03 18:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t76d4e5f6a7b8"
down_revision: str | None = "t76c3d4e5f6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("sms_mfa_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("users", "sms_mfa_enabled")
