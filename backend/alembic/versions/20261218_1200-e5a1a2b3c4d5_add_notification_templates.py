"""add notification templates

Revision ID: e5a1a2b3c4d5
Revises: c6v1a2b3c4d5
Create Date: 2026-12-18 12:00:00.000000

E-5a 通知模板与投递报表：
``notification_templates`` 租户级消息模板（名称租户内唯一，内容只允许
白名单变量占位，渲染在应用层完成）。同时为 ``notification_deliveries``
补 ``(tenant_id, created_at)`` 复合索引，支撑报表时间窗口筛选。
``down_revision`` 接在当时的唯一 head ``c6v1a2b3c4d5`` 后面。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5a1a2b3c4d5"
down_revision: str | None = "c6v1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "notification_templates",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=240), nullable=False),
        sa.Column("event_types_json", sa.Text(), nullable=False),
        sa.Column("channel_types_json", sa.Text(), nullable=False),
        sa.Column("title_template", sa.String(length=240), nullable=False),
        sa.Column("body_template", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_notification_templates_tenant_name"),
    )
    op.create_index(
        op.f("ix_notification_templates_tenant_id"),
        "notification_templates",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        "ix_notification_deliveries_tenant_created",
        "notification_deliveries",
        ["tenant_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_notification_deliveries_tenant_created",
        table_name="notification_deliveries",
    )
    op.drop_index(
        op.f("ix_notification_templates_tenant_id"),
        table_name="notification_templates",
    )
    op.drop_table("notification_templates")