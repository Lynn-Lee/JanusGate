"""add automation_job_audit_keys for message_id job-log dedup

Revision ID: t20w1a2b3c4d5
Revises: t76bs1a2b3c4d5
Create Date: 2026-10-09 21:00:00.000000

挂在当前 dev 唯一 head t76bs1a2b3c4d5 之后。唯一约束包含 status，
同一 message_id 的不同终态可以各占一行。

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t20w1a2b3c4d5"
down_revision: str | None = "t76bs1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "automation_job_audit_keys",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("message_id", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("job_type", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "message_id",
            "status",
            name="uq_automation_job_audit_keys_message_status",
        ),
    )


def downgrade() -> None:
    op.drop_table("automation_job_audit_keys")
