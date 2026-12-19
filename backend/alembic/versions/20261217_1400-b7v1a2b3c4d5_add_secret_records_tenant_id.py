"""add secret_records tenant_id

Revision ID: b7v1a2b3c4d5
Revises: b3v1a2b3c4d5
Create Date: 2026-12-17 14:00:00.000000

B-7 租户隔离：secret_records 增加 tenant_id（String(64) NOT NULL 带索引）。
存量行按已知拥有者回填租户：accounts.secret_id（当前引用，优先）→
account_backups.secret_id → credential_rotations.previous_secret_id /
new_secret_id → ssh_certificate_authorities.private_key_secret_id。
同一 secret_id 被多个租户引用时按上述优先级取第一个拥有者；无法推导的
孤儿行回退 'default'（与全库默认租户一致），不丢数据。回填后由存储层强制
同租户读写，跨租户按 SECRET_NOT_FOUND 处理。
``down_revision`` 接在当时的唯一 head ``b3v1a2b3c4d5`` 后面。
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b7v1a2b3c4d5"
down_revision: str | None = "b3v1a2b3c4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (表, secret 引用列)，按优先级排列；第一个拥有者决定回填租户。
_OWNER_COLUMNS: tuple[tuple[str, str], ...] = (
    ("accounts", "secret_id"),
    ("account_backups", "secret_id"),
    ("credential_rotations", "previous_secret_id"),
    ("credential_rotations", "new_secret_id"),
    ("ssh_certificate_authorities", "private_key_secret_id"),
)


def upgrade() -> None:
    op.add_column(
        "secret_records",
        sa.Column("tenant_id", sa.String(length=64), nullable=False, server_default="default"),
    )
    bind = op.get_bind()
    owners: dict[str, str] = {}
    for table, column in _OWNER_COLUMNS:
        rows = bind.execute(
            sa.text(
                f"SELECT {column} AS secret_id, tenant_id FROM {table} "
                f"WHERE {column} IS NOT NULL AND {column} != ''"
            )
        )
        for row in rows:
            owners.setdefault(row.secret_id, row.tenant_id)
    secret_ids = bind.execute(sa.text("SELECT id FROM secret_records")).all()
    for row in secret_ids:
        bind.execute(
            sa.text("UPDATE secret_records SET tenant_id = :tenant_id WHERE id = :secret_id"),
            {"tenant_id": owners.get(row.id, "default"), "secret_id": row.id},
        )
    op.create_index(op.f("ix_secret_records_tenant_id"), "secret_records", ["tenant_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_secret_records_tenant_id"), table_name="secret_records")
    op.drop_column("secret_records", "tenant_id")