"""Wave 5 Batch 3: share permission, Windows domain, RDP TLS and clipboard policy."""

import sqlalchemy as sa

from alembic import op

revision = "w5a1a2b3c4d5"
down_revision = "w4d1a2b3c4d5"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("session_shares", sa.Column("permission", sa.String(16), nullable=False, server_default="readonly")),
    ("accounts", sa.Column("domain", sa.String(120), nullable=True)),
    ("assets", sa.Column("rdp_tls_mode", sa.String(16), nullable=False, server_default="strict")),
    ("assets", sa.Column("rdp_cert_fingerprint", sa.String(120), nullable=False, server_default="")),
    ("assets", sa.Column("clipboard_policy", sa.String(16), nullable=False, server_default="bidirectional")),
)


def upgrade() -> None:
    for table, column in _COLUMNS:
        op.add_column(table, column)


def downgrade() -> None:
    for table, column in reversed(_COLUMNS):
        with op.batch_alter_table(table) as batch:
            batch.drop_column(column.name)
