"""旧授权迁移保留次数，降级兼容旧版的不限次数标记。"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from alembic.config import Config

from alembic import command
from app.core.config import settings


def test_grant_usage_roundtrip(tmp_path, monkeypatch):
    path = tmp_path / "workflow.sqlite"
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    command.upgrade(config, "w4a1a2b3c4d5")
    with closing(sqlite3.connect(path)) as db:
        for grant_id, constraints in [
            ("a", {"max_uses": 3, "used_count": 2, "protocol": "ssh"}),
            ("b", {"max_uses": 0}), ("c", {}),
        ]:
            db.execute(
                "INSERT INTO jit_grants (id, tenant_id, workflow_request_id, subject_id, asset_id,"
                " account_id, protocol, action, status, issued_at, expires_at, max_session_ttl_seconds,"
                " constraints_json) VALUES (?, 'tenant', 'wr', 'user', 'host', 'ops', 'ssh',"
                " 'session.connect', 'active', '2026-12-23', '2026-12-24', 900, ?)",
                (grant_id, json.dumps(constraints)),
            )
        db.commit()
    command.upgrade(config, "w4b1a2b3c4d5")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT max_uses, used_count FROM jit_grants ORDER BY id").fetchall() == [
            (3, 2), (None, 0), (1, 0),
        ]
        db.execute("UPDATE jit_grants SET used_count = used_count + 1 WHERE id = 'a'")
        db.commit()
    command.downgrade(config, "-1")
    with closing(sqlite3.connect(path)) as db:
        rows = dict(db.execute("SELECT id, constraints_json FROM jit_grants"))
        assert json.loads(rows["a"]) == {"max_uses": 3, "used_count": 3, "protocol": "ssh"}
        assert json.loads(rows["b"])["max_uses"] == 0
    command.upgrade(config, "w4b1a2b3c4d5")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT used_count FROM jit_grants WHERE id = 'a'").fetchone() == (3,)
