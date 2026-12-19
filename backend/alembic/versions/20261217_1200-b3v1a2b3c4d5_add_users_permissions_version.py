"""add users permissions_version

Revision ID: b3v1a2b3c4d5
Revises: t80f1a2b3c4d5
Create Date: 2026-12-17 12:00:00.000000

B-3 权限即时性：每用户权限版本。影响权限的 RBAC 变更在同一事务内递增；
JWT 携带 perm_ver，认证时不一致则服务端实时重解析权限。存量行从 0 开始。
``down_revision`` 接在当时的唯一 head ``t80f1a2b3c4d5`` 后面。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b3v1a2b3c4d5"
down_revision: str | None = "t80f1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "permissions_version",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "permissions_version")