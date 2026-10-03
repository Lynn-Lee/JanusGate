"""add #t78 session sharing and join records

Revision ID: t78a1b2c3d4e5
Revises: t70b2c3d4e5f6
Create Date: 2026-09-30 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "t78a1b2c3d4e5"
down_revision: str | None = "t70b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "session_shares",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=64), nullable=False),
        sa.Column("owner_subject_id", sa.String(length=64), nullable=False),
        sa.Column("participant_subject_id", sa.String(length=64), nullable=False),
        sa.Column("token_digest", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_digest"),
    )
    op.create_index(op.f("ix_session_shares_tenant_id"), "session_shares", ["tenant_id"], unique=False)
    op.create_index(op.f("ix_session_shares_session_id"), "session_shares", ["session_id"], unique=False)
    op.create_index(op.f("ix_session_shares_owner_subject_id"), "session_shares", ["owner_subject_id"], unique=False)
    op.create_index(
        op.f("ix_session_shares_participant_subject_id"),
        "session_shares",
        ["participant_subject_id"],
        unique=False,
    )
    op.create_index(op.f("ix_session_shares_status"), "session_shares", ["status"], unique=False)

    op.create_table(
        "session_join_records",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("share_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=64), nullable=False),
        sa.Column("participant_subject_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("client_ip", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("joined_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("left_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["share_id"], ["session_shares.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_session_join_records_tenant_id"), "session_join_records", ["tenant_id"], unique=False)
    op.create_index(op.f("ix_session_join_records_share_id"), "session_join_records", ["share_id"], unique=False)
    op.create_index(op.f("ix_session_join_records_session_id"), "session_join_records", ["session_id"], unique=False)
    op.create_index(
        op.f("ix_session_join_records_participant_subject_id"),
        "session_join_records",
        ["participant_subject_id"],
        unique=False,
    )
    op.create_index(op.f("ix_session_join_records_status"), "session_join_records", ["status"], unique=False)
    op.create_index(
        "ix_session_join_records_share_participant_status",
        "session_join_records",
        ["share_id", "participant_subject_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_session_join_records_share_participant_status", table_name="session_join_records")
    op.drop_index(op.f("ix_session_join_records_status"), table_name="session_join_records")
    op.drop_index(op.f("ix_session_join_records_participant_subject_id"), table_name="session_join_records")
    op.drop_index(op.f("ix_session_join_records_session_id"), table_name="session_join_records")
    op.drop_index(op.f("ix_session_join_records_share_id"), table_name="session_join_records")
    op.drop_index(op.f("ix_session_join_records_tenant_id"), table_name="session_join_records")
    op.drop_table("session_join_records")
    op.drop_index(op.f("ix_session_shares_status"), table_name="session_shares")
    op.drop_index(op.f("ix_session_shares_participant_subject_id"), table_name="session_shares")
    op.drop_index(op.f("ix_session_shares_owner_subject_id"), table_name="session_shares")
    op.drop_index(op.f("ix_session_shares_session_id"), table_name="session_shares")
    op.drop_index(op.f("ix_session_shares_tenant_id"), table_name="session_shares")
    op.drop_table("session_shares")
