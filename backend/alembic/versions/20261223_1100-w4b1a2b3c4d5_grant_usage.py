"""Move JIT counters out of JSON so the database can enforce concurrent limits."""

import json

import sqlalchemy as sa

from alembic import op

revision = "w4b1a2b3c4d5"
down_revision = "w4a1a2b3c4d5"
branch_labels = None
depends_on = None


def _transfer_counts(*, to_columns: bool) -> None:
    db = op.get_bind()
    grants = sa.table(
        "jit_grants", sa.column("id", sa.String), sa.column("constraints_json", sa.Text),
        sa.column("max_uses", sa.Integer), sa.column("used_count", sa.Integer),
    )
    last = ""
    while rows := db.execute(
        sa.select(grants).where(grants.c.id > last).order_by(grants.c.id).limit(500)
    ).all():
        for row in rows:
            constraints = json.loads(row.constraints_json or "{}")
            statement = grants.update().where(grants.c.id == row.id)
            if to_columns:
                # Missing limits used to default to single-use. Zero meant unlimited.
                limit = constraints.pop("max_uses", 1)
                statement = statement.values(
                    max_uses=int(limit) if limit else None,
                    used_count=int(constraints.pop("used_count", 0)),
                )
            else:
                constraints.update(max_uses=row.max_uses or 0, used_count=row.used_count)
            db.execute(statement.values(constraints_json=json.dumps(constraints, sort_keys=True)))
        last = rows[-1].id


def upgrade() -> None:
    op.add_column("approval_policies", sa.Column("approval_max_uses", sa.Integer()))
    op.add_column("jit_grants", sa.Column("max_uses", sa.Integer()))
    op.add_column("jit_grants", sa.Column("used_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("graphical_session_leases", sa.Column("asset_login_grant_id", sa.String(64)))
    _transfer_counts(to_columns=True)


def downgrade() -> None:
    _transfer_counts(to_columns=False)
    op.drop_column("graphical_session_leases", "asset_login_grant_id")
    op.drop_column("jit_grants", "used_count")
    op.drop_column("jit_grants", "max_uses")
    op.drop_column("approval_policies", "approval_max_uses")
