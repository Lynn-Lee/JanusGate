"""Standalone gateway dispatch and attachment ownership."""

import sqlalchemy as sa

from alembic import op

revision = "w4d1a2b3c4d5"
down_revision = "w4c1a2b3c4d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("owner_instance_id", sa.String(128)))
    op.add_column("sessions", sa.Column("attach_id", sa.String(32)))
    op.add_column("sessions", sa.Column("last_heartbeat_at", sa.DateTime(timezone=True)))
    op.add_column("sessions", sa.Column("close_reason", sa.String(64)))
    op.add_column("sessions", sa.Column("gateway_context", sa.JSON()))
    op.create_index("ix_sessions_owner_instance_id", "sessions", ["owner_instance_id"])


def downgrade() -> None:
    op.drop_index("ix_sessions_owner_instance_id", table_name="sessions")
    for column in ("gateway_context", "close_reason", "last_heartbeat_at", "attach_id", "owner_instance_id"):
        op.drop_column("sessions", column)
