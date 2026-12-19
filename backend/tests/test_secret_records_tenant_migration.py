"""B-7：secret_records tenant_id 迁移 backfill 与 downgrade（sqlite 升级链实测）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic.config import Config

from alembic import command
from app.core.config import settings

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PREVIOUS_HEAD = "b3v1a2b3c4d5"
NEW_HEAD = "b7v1a2b3c4d5"


def _config() -> Config:
    # 不加载 alembic.ini，避免 env.py 的 fileConfig 重配全局 logging 污染后续 caplog 用例。
    cfg = Config()
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    return cfg


def _insert_legacy_rows(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    # 基线迁移的 server_default now() 在 sqlite 不可求值，插入时显式给时间戳。
    stamp = "2026-12-17 00:00:00"
    try:
        for secret_id in (
            "sec_account",
            "sec_backup",
            "sec_rot_prev",
            "sec_rot_new",
            "sec_ca",
            "sec_orphan",
            "sec_conflict",
        ):
            conn.execute(
                "INSERT INTO secret_records (id, name, nonce, ciphertext, version, status, "
                "created_at, updated_at) VALUES (?, ?, 'n', 'c', 1, 'active', ?, ?)",
                (secret_id, secret_id, stamp, stamp),
            )
        conn.execute(
            "INSERT INTO accounts (tenant_id, asset_id, username, protocol, secret_id, status, "
            "rotation_policy, use_token_request, token_ttl_seconds, verify_status, "
            "gateway_verify_status, created_at, updated_at) VALUES ('tenant-a', 1, 'deploy', "
            "'ssh', 'sec_account', 'active', 'manual', 0, 900, 'unverified', 'unverified', ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO accounts (tenant_id, asset_id, username, protocol, secret_id, status, "
            "rotation_policy, use_token_request, token_ttl_seconds, verify_status, "
            "gateway_verify_status, created_at, updated_at) VALUES ('tenant-a', 2, 'deploy', "
            "'ssh', 'sec_conflict', 'active', 'manual', 0, 900, 'unverified', 'unverified', ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO account_backups (tenant_id, account_id, message_id, secret_id, nonce, "
            "ciphertext, created_at) VALUES ('tenant-b', 1, 'bak-1', 'sec_backup', 'n', 'c', ?)",
            (stamp,),
        )
        conn.execute(
            "INSERT INTO credential_rotations (tenant_id, account_id, status, requested_by, "
            "previous_secret_id, new_secret_id, created_at, updated_at) VALUES ('tenant-c', 1, "
            "'completed', 'u1', 'sec_rot_prev', 'sec_rot_new', ?, ?)",
            (stamp, stamp),
        )
        # tenant-d 只经 new_secret_id 引用 sec_rot_new；上一行 tenant-c 优先。
        conn.execute(
            "INSERT INTO credential_rotations (tenant_id, account_id, status, requested_by, "
            "previous_secret_id, new_secret_id, created_at, updated_at) VALUES ('tenant-d', 2, "
            "'completed', 'u1', NULL, 'sec_rot_new', ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO ssh_certificate_authorities (tenant_id, name, public_key, "
            "private_key_secret_id, status, validity_seconds, created_at, updated_at) "
            "VALUES ('tenant-e', 'ca-e', 'pub', 'sec_ca', 'active', 900, ?, ?)",
            (stamp, stamp),
        )
        conn.execute(
            "INSERT INTO ssh_certificate_authorities (tenant_id, name, public_key, "
            "private_key_secret_id, status, validity_seconds, created_at, updated_at) "
            "VALUES ('tenant-z', 'ca-z', 'pub', 'sec_conflict', 'active', 900, ?, ?)",
            (stamp, stamp),
        )
        conn.commit()
    finally:
        conn.close()


def test_secret_records_tenant_backfill_and_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "tenant-backfill.sqlite"
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    cfg = _config()

    command.upgrade(cfg, PREVIOUS_HEAD)
    _insert_legacy_rows(db_path)
    # 只升到 B-7 revision 本身（head 会随后续切片前移，本用例只验证 B-7 行为）。
    command.upgrade(cfg, NEW_HEAD)

    conn = sqlite3.connect(db_path)
    try:
        rows = dict(conn.execute("SELECT id, tenant_id FROM secret_records").fetchall())
        version = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    finally:
        conn.close()
    assert version == NEW_HEAD
    assert rows == {
        "sec_account": "tenant-a",
        "sec_backup": "tenant-b",
        # 同一 secret 被多租户引用时按拥有者优先级取第一个（previous 先于 new）。
        "sec_rot_prev": "tenant-c",
        "sec_rot_new": "tenant-c",
        "sec_ca": "tenant-e",
        "sec_orphan": "default",
        # accounts 当前引用优先于 SSH CA 引用。
        "sec_conflict": "tenant-a",
    }

    command.downgrade(cfg, PREVIOUS_HEAD)
    conn = sqlite3.connect(db_path)
    try:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(secret_records)").fetchall()]
        remaining = conn.execute("SELECT COUNT(*) FROM secret_records").fetchone()[0]
    finally:
        conn.close()
    assert "tenant_id" not in columns
    assert remaining == 7