"""Keep bounded execution output and archive deleted job definitions."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "w3a1a2b3c4d5"
down_revision: str | None = "e6b1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    op.create_index("ix_jobs_deleted_at", "jobs", ["deleted_at"])
    for key in ("started_at", "finished_at"):
        op.add_column("job_executions", sa.Column(key, sa.DateTime(timezone=True)))
    for key in ("stdout", "stderr"):
        op.add_column("job_executions", sa.Column(key, sa.Text()))
    op.add_column("job_executions", sa.Column("exit_code", sa.Integer()))


def downgrade() -> None:
    for key in ("exit_code", "stdout", "stderr", "started_at", "finished_at"):
        op.drop_column("job_executions", key)
    op.drop_index("ix_jobs_deleted_at", table_name="jobs")
    op.drop_column("jobs", "deleted_at")
