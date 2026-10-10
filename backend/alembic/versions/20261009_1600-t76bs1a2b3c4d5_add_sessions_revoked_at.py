"""add users.sessions_revoked_at for security-key session revocation

Revision ID: t76bs1a2b3c4d5
Revises: t76b1a2b3c4d5
Create Date: 2026-10-09 16:00:00.000000

跟着 t76b1a2b3c4d5。t20w1a2b3c4d5 接在本修订之后，t76n1a2b3c4d5 已改挂到 t20w1a2b3c4d5，不要把这条链改挂到 t76n。

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t76bs1a2b3c4d5"
down_revision: str | None = "t76b1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("sessions_revoked_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "sessions_revoked_at")
