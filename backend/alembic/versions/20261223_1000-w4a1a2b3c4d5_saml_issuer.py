"""Require an explicit per-tenant IdP entity ID before accepting SAML logins."""

import sqlalchemy as sa

from alembic import op

revision = "w4a1a2b3c4d5"
down_revision = "w3a1a2b3c4d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "saml_providers",
        sa.Column("idp_entity_id", sa.String(512), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("saml_providers", "idp_entity_id")
