"""add users.email_mfa_enabled for #t76 email MFA

Revision ID: t76c3d4e5f6a7
Revises: t76b2c3d4e5f6
Create Date: 2026-10-03 16:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t76c3d4e5f6a7"
down_revision: str | None = "t76b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("email_mfa_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("users", "email_mfa_enabled")
