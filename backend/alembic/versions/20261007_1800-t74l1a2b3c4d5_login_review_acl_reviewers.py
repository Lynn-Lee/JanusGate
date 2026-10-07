"""add reviewer_subject_ids to login and login-asset ACLs for review action

Revision ID: t74l1a2b3c4d5
Revises: t79p1a2b3c4d5
Create Date: 2026-10-07 18:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t74l1a2b3c4d5"
down_revision: str | None = "t79p1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "login_acls",
        sa.Column(
            "reviewer_subject_ids_json",
            sa.Text(),
            nullable=False,
            server_default="[]",
        ),
    )
    op.add_column(
        "login_asset_acls",
        sa.Column(
            "reviewer_subject_ids_json",
            sa.Text(),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("login_asset_acls", "reviewer_subject_ids_json")
    op.drop_column("login_acls", "reviewer_subject_ids_json")
