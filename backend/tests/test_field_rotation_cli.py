"""C-4 回归：存量重加密命令 ``rotate-field-encryption``。

覆盖 dry-run 不写库、legacy/旧 key 重加密、幂等、部分失败保留原值、分批扫描、
并发值守卫、输出脱敏与 CLI 退出码。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import sqlite3
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cli.__main__ import build_parser, main
from app.cli.field_rotation import (
    ENCRYPTED_COLUMNS,
    FieldRotationReport,
    format_report,
    rotate_field_encryption,
)
from app.core.config import settings
from app.core.database import Base
from app.core.field_encryption import (
    FIELD_DECRYPTION_FAILED,
    FIELD_LEGACY_DECRYPTION_DISABLED,
    decrypt_field,
)
from app.models.oauth2 import OAuth2Provider
from app.models.oidc import OidcProvider
from app.models.radius import RadiusProvider
from app.models.user import User
from app.models.webhook import WebhookEndpoint

KEY_A = "0123456789abcdef" * 4
KEY_B = "fedcba9876543210" * 4
SECRET_TEXT = "totp-secret-value-32-chars-long!!"
PROVIDER_SECRET = "provider-client-secret"


def _versioned(key_id: str, material: str, plaintext: str) -> str:
    key = bytes.fromhex(material)
    nonce = os.urandom(12)
    sealed = nonce + AESGCM(key).encrypt(nonce, plaintext.encode(), None)
    return f"v1:{key_id}:{base64.urlsafe_b64encode(sealed).decode()}"


def _legacy(plaintext: str) -> str:
    key = hashlib.sha256(settings.SECRET_KEY.encode()).digest()
    nonce = os.urandom(12)
    sealed = nonce + AESGCM(key).encrypt(nonce, plaintext.encode(), None)
    return base64.urlsafe_b64encode(sealed).decode()


def _tampered(ciphertext: str) -> str:
    """改一个密文字节：格式合法但 AEAD 认证必然失败。"""

    head, key_id, payload = ciphertext.split(":")
    raw = bytearray(base64.urlsafe_b64decode(payload))
    raw[-1] ^= 0x01
    return f"{head}:{key_id}:{base64.urlsafe_b64encode(bytes(raw)).decode()}"


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_KEYS", f"alpha={KEY_A},beta={KEY_B}")
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_ACTIVE_KEY_ID", "beta")
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_ENABLED", True)
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_KEY", "")


async def _seed(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory() as db:
        db.add_all(
            [
                User(id=1, username="u1", password_hash="h", totp_secret=_legacy(SECRET_TEXT)),
                User(
                    id=2,
                    username="u2",
                    password_hash="h",
                    totp_secret=_versioned("alpha", KEY_A, SECRET_TEXT),
                ),
                User(
                    id=3,
                    username="u3",
                    password_hash="h",
                    totp_secret=_versioned("beta", KEY_B, SECRET_TEXT),
                ),
                User(id=4, username="u4", password_hash="h", totp_secret=None),
                User(id=5, username="u5", password_hash="h", totp_secret=""),
                User(
                    id=6,
                    username="u6",
                    password_hash="h",
                    totp_secret=_tampered(_versioned("alpha", KEY_A, SECRET_TEXT)),
                ),
                OidcProvider(
                    id="oidc-1",
                    tenant_id="default",
                    client_secret_encrypted=_legacy(PROVIDER_SECRET),
                ),
                OAuth2Provider(
                    id="oauth2-1",
                    tenant_id="default",
                    client_secret_encrypted=_versioned("alpha", KEY_A, PROVIDER_SECRET),
                ),
                RadiusProvider(
                    id="radius-1",
                    tenant_id="default",
                    secret_encrypted=_legacy(PROVIDER_SECRET),
                ),
                WebhookEndpoint(
                    id=1,
                    tenant_id="default",
                    name="hook",
                    url="https://example.test/hook",
                    credential_encrypted=_versioned("alpha", KEY_A, PROVIDER_SECRET),
                ),
                WebhookEndpoint(
                    id=2,
                    tenant_id="default",
                    name="hook-none",
                    url="https://example.test/hook2",
                    credential_encrypted=None,
                ),
            ]
        )
        await db.commit()


def _by_column(report: FieldRotationReport, label: str) -> Any:
    return next(item for item in report.columns if item.column == label)


async def _totp(factory: async_sessionmaker[AsyncSession], user_id: int) -> str | None:
    async with factory() as db:
        row = await db.execute(select(User.totp_secret).where(User.id == user_id))
        return row.scalar_one()


async def test_dry_run_counts_without_writing(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    before = await _totp(session_factory, 1)
    report = await rotate_field_encryption(session_factory, dry_run=True)
    users = _by_column(report, "users.totp_secret")
    assert report.dry_run is True
    assert users.scanned == 4
    assert users.rotated == 2
    assert users.already_current == 1
    assert users.unversioned == 1
    assert users.failed == 1
    assert report.ok is False
    assert await _totp(session_factory, 1) == before


async def test_rotation_reencrypts_legacy_and_old_key(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    report = await rotate_field_encryption(session_factory)
    users = _by_column(report, "users.totp_secret")
    assert users.rotated == 2
    assert users.failed == 1
    assert await _totp(session_factory, 1) is not None
    assert decrypt_field(await _totp(session_factory, 1) or "") == SECRET_TEXT
    assert decrypt_field(await _totp(session_factory, 2) or "") == SECRET_TEXT
    for label in (
        "oidc_providers.client_secret_encrypted",
        "oauth2_providers.client_secret_encrypted",
        "radius_providers.secret_encrypted",
        "webhook_endpoints.credential_encrypted",
    ):
        assert _by_column(report, label).rotated == 1
    async with session_factory() as db:
        for model, column in (
            (OidcProvider, "client_secret_encrypted"),
            (OAuth2Provider, "client_secret_encrypted"),
            (RadiusProvider, "secret_encrypted"),
        ):
            value = (await db.execute(select(getattr(model, column)))).scalar_one()
            assert value.startswith("v1:beta:")
            assert decrypt_field(value) == PROVIDER_SECRET
        hook = (
            await db.execute(
                select(WebhookEndpoint.credential_encrypted).where(WebhookEndpoint.id == 1)
            )
        ).scalar_one()
        assert hook.startswith("v1:beta:")
        assert decrypt_field(hook) == PROVIDER_SECRET


async def test_rotation_is_idempotent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    await rotate_field_encryption(session_factory)
    first = await _totp(session_factory, 1)
    second = await rotate_field_encryption(session_factory)
    users = _by_column(second, "users.totp_secret")
    assert users.rotated == 0
    assert users.already_current == 3
    assert users.failed == 1
    assert await _totp(session_factory, 1) == first


async def test_corrupted_row_keeps_original_value(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    before = await _totp(session_factory, 6)
    report = await rotate_field_encryption(session_factory)
    users = _by_column(report, "users.totp_secret")
    assert users.failed == 1
    assert users.failure_codes == (FIELD_DECRYPTION_FAILED,)
    assert report.ok is False
    assert await _totp(session_factory, 6) == before
    assert decrypt_field(await _totp(session_factory, 1) or "") == SECRET_TEXT


async def test_legacy_disabled_counts_stable_failure(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    await _seed(session_factory)
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_ENABLED", False)
    report = await rotate_field_encryption(session_factory)
    users = _by_column(report, "users.totp_secret")
    assert users.failed == 2
    assert FIELD_LEGACY_DECRYPTION_DISABLED in users.failure_codes
    assert report.ok is False
    async with session_factory() as db:
        value = (
            await db.execute(select(OidcProvider.client_secret_encrypted))
        ).scalar_one()
    assert not value.startswith("v1:")


async def test_batch_size_one_processes_every_row(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    report = await rotate_field_encryption(session_factory, batch_size=1)
    assert _by_column(report, "users.totp_secret").scanned == 4
    assert _by_column(report, "users.totp_secret").rotated == 2
    assert decrypt_field(await _totp(session_factory, 2) or "") == SECRET_TEXT


async def test_batch_size_must_be_positive(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    with pytest.raises(ValueError, match="batch_size"):
        await rotate_field_encryption(session_factory, batch_size=0)


async def test_report_has_no_ciphertext_or_key_material(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    report = await rotate_field_encryption(session_factory)
    rendered = format_report(report)
    assert "users.totp_secret" in rendered
    assert SECRET_TEXT not in rendered
    assert PROVIDER_SECRET not in rendered
    assert KEY_A not in rendered
    assert KEY_B not in rendered
    assert "v1:" not in rendered
    assert _legacy(SECRET_TEXT) not in rendered
    assert FIELD_DECRYPTION_FAILED in rendered


def test_concurrent_value_change_is_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """扫描后值被别的写入者改掉：乐观守卫不命中，不覆盖新值。"""

    db_path = tmp_path / "rotation.db"
    replacement = _versioned("beta", KEY_B, "changed-by-another-writer")

    async def _scenario() -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.exec_driver_sql("PRAGMA journal_mode=WAL")
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            await _seed(factory)

            def _rewrite_then_encrypt(value: str) -> str:
                with sqlite3.connect(db_path) as raw:
                    raw.execute("UPDATE users SET totp_secret=? WHERE id=1", (replacement,))
                return _versioned("beta", KEY_B, value)

            monkeypatch.setattr("app.cli.field_rotation.encrypt_field", _rewrite_then_encrypt)
            report = await rotate_field_encryption(factory, batch_size=1)
            users = _by_column(report, "users.totp_secret")
            assert users.conflicted == 1
            assert await _totp(factory, 1) == replacement
        finally:
            await engine.dispose()

    asyncio.run(_scenario())


async def test_corrupted_active_key_ciphertext_counts_failed_not_current(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """P2-1：active key 下被位翻转的密文必须计 failed，不能算 already_current。"""

    broken = _tampered(_versioned("beta", KEY_B, SECRET_TEXT))
    async with session_factory() as db:
        db.add_all(
            [
                User(
                    id=1,
                    username="ok",
                    password_hash="h",
                    totp_secret=_versioned("beta", KEY_B, SECRET_TEXT),
                ),
                User(id=2, username="bad", password_hash="h", totp_secret=broken),
            ]
        )
        await db.commit()

    dry = await rotate_field_encryption(session_factory, dry_run=True)
    dry_users = _by_column(dry, "users.totp_secret")
    assert dry_users.scanned == 2
    assert dry_users.already_current == 1
    assert dry_users.rotated == 0
    assert dry_users.failed == 1
    assert dry_users.failure_codes == (FIELD_DECRYPTION_FAILED,)
    assert dry.ok is False

    report = await rotate_field_encryption(session_factory)
    users = _by_column(report, "users.totp_secret")
    assert users.already_current == 1
    assert users.rotated == 0
    assert users.failed == 1
    assert report.ok is False
    assert await _totp(session_factory, 2) == broken
    assert decrypt_field(await _totp(session_factory, 1) or "") == SECRET_TEXT
    rendered = format_report(report)
    assert broken not in rendered
    assert KEY_B not in rendered


async def test_cli_corrupted_active_key_exits_one(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    broken = _tampered(_versioned("beta", KEY_B, SECRET_TEXT))
    async with session_factory() as db:
        db.add(User(id=1, username="bad", password_hash="h", totp_secret=broken))
        await db.commit()
    monkeypatch.setattr("app.cli.__main__.AsyncSessionLocal", session_factory)
    code = await asyncio.to_thread(main, ["rotate-field-encryption"])
    out = capsys.readouterr().out
    assert code == 1
    assert "failed=1" in out
    assert FIELD_DECRYPTION_FAILED in out
    assert broken not in out
    assert await _totp(session_factory, 1) == broken


async def test_registry_covers_all_field_encrypted_columns() -> None:
    assert {item.label for item in ENCRYPTED_COLUMNS} == {
        "users.totp_secret",
        "oidc_providers.client_secret_encrypted",
        "oauth2_providers.client_secret_encrypted",
        "radius_providers.secret_encrypted",
        "webhook_endpoints.credential_encrypted",
    }


async def test_cli_dry_run_reports_failure_exit_one(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _seed(session_factory)
    monkeypatch.setattr("app.cli.__main__.AsyncSessionLocal", session_factory)
    code = await asyncio.to_thread(main, ["rotate-field-encryption", "--dry-run"])
    out = capsys.readouterr().out
    assert code == 1  # 存在损坏行，dry-run 也如实报告失败
    assert "dry-run" in out
    assert "users.totp_secret" in out
    assert SECRET_TEXT not in out


async def test_cli_clean_dry_run_exits_zero(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("app.cli.__main__.AsyncSessionLocal", session_factory)
    code = await asyncio.to_thread(main, ["rotate-field-encryption", "--dry-run"])
    out = capsys.readouterr().out
    assert code == 0
    assert "通过" in out
    assert "scanned=0" in out


async def test_cli_invalid_batch_size_exits_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = await asyncio.to_thread(main, ["rotate-field-encryption", "--batch-size", "0"])
    assert code == 1
    assert "--batch-size" in capsys.readouterr().err


async def test_cli_parser_defaults() -> None:
    args = build_parser().parse_args(["rotate-field-encryption"])
    assert args.dry_run is False
    assert args.batch_size == 200