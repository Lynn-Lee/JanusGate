"""add saml_providers for #t76 SAML2 login

Revision ID: t76g7b8c9d0e1
Revises: t76f6a7b8c9d0
Create Date: 2026-10-03 23:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t76g7b8c9d0e1"
down_revision: str | None = "t76f6a7b8c9d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "saml_providers",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("display_name", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("sso_url", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("certificate_pem", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", name="uq_saml_providers_tenant_id"),
    )
    op.create_index("ix_saml_providers_tenant_id", "saml_providers", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_saml_providers_tenant_id", table_name="saml_providers")
    op.drop_table("saml_providers")
