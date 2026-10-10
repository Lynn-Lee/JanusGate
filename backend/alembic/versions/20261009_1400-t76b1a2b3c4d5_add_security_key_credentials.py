"""add security key credentials for #t76-B

Revision ID: t76b1a2b3c4d5
Revises: t74l1a2b3c4d5
Create Date: 2026-10-09 14:00:00.000000

down_revision 接在 t74l1a2b3c4d5 上。t20w1a2b3c4d5 接在 t76bs1a2b3c4d5 之后，t76n1a2b3c4d5 已改挂到 t20w1a2b3c4d5，不要改本修订。

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t76b1a2b3c4d5"
down_revision: str | None = "t74l1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "security_key_mfa_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.create_table(
        "security_key_credentials",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("credential_id", sa.LargeBinary(), nullable=False),
        sa.Column("public_key_spki", sa.LargeBinary(), nullable=False),
        sa.Column("sign_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("credential_id", name="uq_security_key_credentials_credential_id"),
    )
    op.create_index("ix_security_key_credentials_user_id", "security_key_credentials", ["user_id"])
    op.create_index("ix_security_key_credentials_tenant_id", "security_key_credentials", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_security_key_credentials_tenant_id", table_name="security_key_credentials")
    op.drop_index("ix_security_key_credentials_user_id", table_name="security_key_credentials")
    op.drop_table("security_key_credentials")
    op.drop_column("users", "security_key_mfa_enabled")
