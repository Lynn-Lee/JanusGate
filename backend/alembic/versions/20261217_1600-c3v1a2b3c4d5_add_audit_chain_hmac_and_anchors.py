"""add audit chain hmac algorithm and anchors

Revision ID: c3v1a2b3c4d5
Revises: b7v1a2b3c4d5
Create Date: 2026-12-17 16:00:00.000000

C-3 审计账本加固：
1. ``audit_events.hash_algorithm``（String(32) NOT NULL，server_default 'sha256'）：
   存量行标记为 legacy 无密钥 SHA-256，新事件写入 'hmac-sha256'；校验按本列分派，
   不悄悄改旧行算法。
2. ``audit_chain_anchors`` 链头锚定表：每租户按序号递增的检查点，锚定哈希自身
   成链（HMAC），与事件同事务写入；``UNIQUE(tenant_id, sequence_number)`` 防重。
SIEM 投递 outbox 复用既有 ``siem_delivery_*`` 列，不新增表。
``down_revision`` 接在当时的唯一 head ``b7v1a2b3c4d5`` 后面。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c3v1a2b3c4d5"
down_revision: str | None = "b7v1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "audit_events",
        sa.Column(
            "hash_algorithm", sa.String(length=32), nullable=False, server_default="sha256"
        ),
    )
    op.create_table(
        "audit_chain_anchors",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("event_hash", sa.String(length=64), nullable=False),
        sa.Column("previous_anchor_hash", sa.String(length=64), nullable=True),
        sa.Column("anchor_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "sequence_number", name="uq_audit_chain_anchors_tenant_sequence"
        ),
    )
    op.create_index(
        op.f("ix_audit_chain_anchors_tenant_id"),
        "audit_chain_anchors",
        ["tenant_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_audit_chain_anchors_tenant_id"), table_name="audit_chain_anchors")
    op.drop_table("audit_chain_anchors")
    op.drop_column("audit_events", "hash_algorithm")