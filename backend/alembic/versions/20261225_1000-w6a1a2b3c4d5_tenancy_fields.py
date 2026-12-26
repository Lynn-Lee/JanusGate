"""Wave 6: organization domain, team status and tenancy quotas."""

import sqlalchemy as sa

from alembic import op

revision = "w6a1a2b3c4d5"
down_revision = "w5a1a2b3c4d5"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("organizations", sa.Column("domain", sa.String(255), nullable=True)),
    ("organizations", sa.Column("quotas", sa.JSON(), nullable=True)),
    ("teams", sa.Column("status", sa.String(20), nullable=False, server_default="active")),
    ("teams", sa.Column("quotas", sa.JSON(), nullable=True)),
    ("projects", sa.Column("quotas", sa.JSON(), nullable=True)),
)


def upgrade() -> None:
    for table, column in _COLUMNS:
        op.add_column(table, column)


def downgrade() -> None:
    for table, column in reversed(_COLUMNS):
        with op.batch_alter_table(table) as batch:
            batch.drop_column(column.name)
