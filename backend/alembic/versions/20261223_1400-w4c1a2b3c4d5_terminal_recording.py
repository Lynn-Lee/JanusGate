"""Session policy snapshot and sealed terminal recordings."""

import sqlalchemy as sa

from alembic import op

revision = "w4c1a2b3c4d5"
down_revision = "w4b1a2b3c4d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("approval_policies", "sessions"):
        op.add_column(
            table,
            sa.Column("terminal_mode", sa.String(20), nullable=False, server_default="raw_pty"),
        )
    op.add_column(
        "session_recordings",
        sa.Column("recording_format", sa.String(24), nullable=False, server_default="legacy"),
    )
    op.add_column(
        "session_recordings",
        sa.Column("commands_sha256", sa.String(64), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("session_recordings", "commands_sha256")
    op.drop_column("session_recordings", "recording_format")
    for table in ("sessions", "approval_policies"):
        op.drop_column(table, "terminal_mode")
