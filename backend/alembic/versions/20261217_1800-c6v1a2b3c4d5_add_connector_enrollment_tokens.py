"""add connector enrollment tokens

Revision ID: c6v1a2b3c4d5
Revises: c3v1a2b3c4d5
Create Date: 2026-12-17 18:00:00.000000

C-6 连接器信任模型接入：
``connector_enrollment_tokens`` 持久化一次性 enrollment token。只存 SHA-256
摘要（``token_digest`` 唯一约束），永不存明文；``used_at``/``used_by_connector_id``
记录原子消费结果；可选绑定 name/environment/公钥指纹/mTLS 证书指纹/attestation
nonce/digest。``down_revision`` 接在当时的唯一 head ``c3v1a2b3c4d5`` 后面。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c6v1a2b3c4d5"
down_revision: str | None = "c3v1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "connector_enrollment_tokens",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("token_digest", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("used_by_connector_id", sa.Integer(), nullable=True),
        sa.Column("connector_name", sa.String(length=120), nullable=True),
        sa.Column("environment", sa.String(length=64), nullable=True),
        sa.Column("public_key_fingerprint", sa.String(length=160), nullable=True),
        sa.Column("mtls_certificate_fingerprint", sa.String(length=160), nullable=True),
        sa.Column("attestation_nonce", sa.String(length=160), nullable=True),
        sa.Column("attestation_digest", sa.String(length=160), nullable=True),
        sa.Column("created_by", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_digest", name="uq_connector_enrollment_tokens_digest"),
    )
    op.create_index(
        op.f("ix_connector_enrollment_tokens_tenant_id"),
        "connector_enrollment_tokens",
        ["tenant_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_connector_enrollment_tokens_tenant_id"),
        table_name="connector_enrollment_tokens",
    )
    op.drop_table("connector_enrollment_tokens")