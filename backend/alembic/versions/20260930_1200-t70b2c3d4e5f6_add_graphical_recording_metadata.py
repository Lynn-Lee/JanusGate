"""add graphical recording content metadata

Revision ID: t70b2c3d4e5f6
Revises: t70a1b2c3d4e5
Create Date: 2026-09-30 12:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t70b2c3d4e5f6"
down_revision: str | None = "t70a1b2c3d4e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "session_recordings",
        sa.Column("content_sha256", sa.String(length=64), server_default="", nullable=False),
    )
    op.add_column(
        "session_recordings",
        sa.Column("byte_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "session_recordings",
        sa.Column("failure_reason", sa.String(length=120), server_default="", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("session_recordings", "failure_reason")
    op.drop_column("session_recordings", "byte_count")
    op.drop_column("session_recordings", "content_sha256")
