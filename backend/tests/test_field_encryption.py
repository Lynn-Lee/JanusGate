"""C-4 字段加密密钥环：配置校验、版本化密文、legacy 兼容、轮换与 fail-closed。"""
from __future__ import annotations

import base64
import hashlib
import os
from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.core.field_encryption import (
    DEVELOPMENT_FIELD_ENCRYPTION_KEY,
    DEVELOPMENT_FIELD_ENCRYPTION_KEY_ID,
    FIELD_CIPHERTEXT_MALFORMED,
    FIELD_DECRYPTION_FAILED,
    FIELD_ENCRYPTION_ACTIVE_KEY_UNKNOWN,
    FIELD_ENCRYPTION_KEY_INVALID,
    FIELD_ENCRYPTION_KEY_REUSES_SECRET_KEY,
    FIELD_ENCRYPTION_KEY_WEAK,
    FIELD_ENCRYPTION_KEYRING_INVALID,
    FIELD_KEY_UNKNOWN,
    FIELD_LEGACY_DECRYPTION_DISABLED,
    FieldDecryptionError,
    FieldEncryptionError,
    ciphertext_key_id,
    decrypt_field,
    encrypt_field,
    needs_reencryption,
    parse_field_keyring,
    reencrypt_field,
    resolve_field_keyring,
)

KEY_A = "0123456789abcdef" * 4
KEY_B = "fedcba9876543210" * 4
PLAINTEXT = "root-password-123"


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "SECRET_KEY": "s" * 48,
        "VAULT_LOCAL_KMS_MASTER_KEY": "a" * 43 + "=",
        "AUDIT_CHAIN_HMAC_SECRET": "a" * 48,
        # C-5 起生产还要求云 KMS 签章与外部 WORM 归档；给合法值隔离字段加密断言。
        "COMPLIANCE_REPORT_SIGNER_PROVIDER": "aws-kms",
        "COMPLIANCE_REPORT_AWS_KMS_KEY_ID": "alias/janusgate-compliance-mac",
        "COMPLIANCE_REPORT_AWS_KMS_REGION": "ap-southeast-1",
        "COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER": "external-http",
        "COMPLIANCE_REPORT_WORM_ARCHIVE_URL": "https://worm.example.internal/archive",
        "COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN": "test-worm-archive-token",
        "_env_file": None,
    }
    base.update(overrides)
    return Settings(**base)


def _legacy_ciphertext(plaintext: str, *, key: bytes | None = None) -> str:
    """按存量格式（无前缀，密钥 sha256(SECRET_KEY)）造一条 legacy 密文。"""

    material = key if key is not None else hashlib.sha256(settings.SECRET_KEY.encode()).digest()
    nonce = os.urandom(12)
    sealed = nonce + AESGCM(material).encrypt(nonce, plaintext.encode(), None)
    return base64.urlsafe_b64encode(sealed).decode()


def _payload(ciphertext: str) -> bytes:
    return base64.urlsafe_b64decode(ciphertext.split(":")[2])


def _reseal(payload: bytes) -> str:
    return base64.urlsafe_b64encode(payload).decode()


@pytest.fixture
def keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_KEYS", f"alpha={KEY_A},beta={KEY_B}")
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_ACTIVE_KEY_ID", "alpha")
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_ENABLED", True)
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_KEY", "")


# ── 配置校验（生产 fail-fast，开发确定性回退）──


def test_production_requires_field_encryption_keyring() -> None:
    with pytest.raises(ValidationError, match=FIELD_ENCRYPTION_KEYRING_INVALID):
        _settings(APP_ENV="production", FIELD_ENCRYPTION_KEYS="")


@pytest.mark.parametrize("material", ["00" * 32, "ab" * 32])
def test_production_rejects_weak_key(material: str) -> None:
    with pytest.raises(ValidationError, match=FIELD_ENCRYPTION_KEY_WEAK):
        _settings(APP_ENV="production", FIELD_ENCRYPTION_KEYS=f"alpha={material}")


def test_production_rejects_secret_key_reuse() -> None:
    with pytest.raises(ValidationError, match=FIELD_ENCRYPTION_KEY_REUSES_SECRET_KEY):
        _settings(APP_ENV="production", FIELD_ENCRYPTION_KEYS="alpha=" + "s" * 48)


def test_production_rejects_secret_key_derived_key() -> None:
    derived = hashlib.sha256(("s" * 48).encode()).hexdigest()
    with pytest.raises(ValidationError, match=FIELD_ENCRYPTION_KEY_REUSES_SECRET_KEY):
        _settings(APP_ENV="production", FIELD_ENCRYPTION_KEYS=f"alpha={derived}")


@pytest.mark.parametrize(
    "raw",
    [
        KEY_A,
        "alpha=" + KEY_A + ",alpha=" + KEY_B,
        "legacy=" + KEY_A,
        "bad id=" + KEY_A,
        "k" * 33 + "=" + KEY_A,
        "alpha=",
        "alpha=not-base64!!",
        "alpha=" + "00" * 16,
        "alpha=" + base64.urlsafe_b64encode(b"short").decode(),
    ],
)
def test_production_rejects_malformed_keyring(raw: str) -> None:
    with pytest.raises(ValidationError, match="FIELD_ENCRYPTION_KEY"):
        _settings(APP_ENV="production", FIELD_ENCRYPTION_KEYS=raw)


def test_multi_key_requires_active_key_id() -> None:
    with pytest.raises(ValidationError, match=FIELD_ENCRYPTION_ACTIVE_KEY_UNKNOWN):
        _settings(
            APP_ENV="production",
            FIELD_ENCRYPTION_KEYS=f"alpha={KEY_A},beta={KEY_B}",
            FIELD_ENCRYPTION_ACTIVE_KEY_ID="",
        )


def test_active_key_id_must_exist_in_keyring() -> None:
    with pytest.raises(ValidationError, match=FIELD_ENCRYPTION_ACTIVE_KEY_UNKNOWN):
        _settings(
            APP_ENV="production",
            FIELD_ENCRYPTION_KEYS=f"alpha={KEY_A}",
            FIELD_ENCRYPTION_ACTIVE_KEY_ID="gamma",
        )


def test_production_accepts_strong_distinct_keyring() -> None:
    config = _settings(
        APP_ENV="production",
        FIELD_ENCRYPTION_KEYS=f"alpha={KEY_A},beta={KEY_B}",
        FIELD_ENCRYPTION_ACTIVE_KEY_ID="beta",
    )
    assert config.FIELD_ENCRYPTION_ACTIVE_KEY_ID == "beta"


def test_single_key_defaults_active_key_id() -> None:
    config = _settings(APP_ENV="production", FIELD_ENCRYPTION_KEYS=f"alpha={KEY_A}")
    resolved = resolve_field_keyring(
        keys_raw=config.FIELD_ENCRYPTION_KEYS,
        active_key_id=config.FIELD_ENCRYPTION_ACTIVE_KEY_ID,
        secret_key=config.SECRET_KEY,
        production=True,
        legacy_enabled=True,
        legacy_key_raw="",
    )
    assert resolved.active_key_id == "alpha"


def test_development_fallback_is_deterministic_and_not_secret_key_derived() -> None:
    config = _settings(APP_ENV="development", FIELD_ENCRYPTION_KEYS="")
    assert (
        f"{DEVELOPMENT_FIELD_ENCRYPTION_KEY_ID}={DEVELOPMENT_FIELD_ENCRYPTION_KEY}"
    ) == config.FIELD_ENCRYPTION_KEYS
    assert config.FIELD_ENCRYPTION_ACTIVE_KEY_ID == DEVELOPMENT_FIELD_ENCRYPTION_KEY_ID
    assert hashlib.sha256(config.SECRET_KEY.encode()).hexdigest() != DEVELOPMENT_FIELD_ENCRYPTION_KEY


def test_development_explicit_keyring_is_preserved() -> None:
    config = _settings(APP_ENV="development", FIELD_ENCRYPTION_KEYS=f"alpha={KEY_A}")
    assert f"alpha={KEY_A}" == config.FIELD_ENCRYPTION_KEYS


def test_legacy_key_material_must_be_32_bytes() -> None:
    with pytest.raises(ValidationError, match=FIELD_ENCRYPTION_KEY_INVALID):
        _settings(FIELD_ENCRYPTION_LEGACY_KEY="00" * 16)


def test_production_can_disable_legacy_reads() -> None:
    config = _settings(
        APP_ENV="production",
        FIELD_ENCRYPTION_KEYS=f"alpha={KEY_A}",
        FIELD_ENCRYPTION_LEGACY_ENABLED=False,
    )
    assert config.FIELD_ENCRYPTION_LEGACY_ENABLED is False


def test_keyring_error_message_has_no_key_material() -> None:
    with pytest.raises(FieldEncryptionError) as excinfo:
        parse_field_keyring(f"alpha={KEY_A},beta=not-base64!!", secret_key="s" * 48)
    message = str(excinfo.value)
    assert excinfo.value.code == FIELD_ENCRYPTION_KEY_INVALID
    assert KEY_A not in message
    assert "not-base64" not in message
    assert "FIELD_ENCRYPTION_KEYS" in message


def test_startup_validation_error_does_not_echo_secrets() -> None:
    """启动校验失败只暴露稳定码与配置项名，不回显密钥材料或 SECRET_KEY。"""

    secret_key = "s" * 48
    with pytest.raises(ValidationError) as excinfo:
        _settings(
            APP_ENV="production",
            SECRET_KEY=secret_key,
            FIELD_ENCRYPTION_KEYS=f"alpha={KEY_A},beta={'00' * 32}",
        )
    text = str(excinfo.value)
    assert FIELD_ENCRYPTION_KEY_WEAK in text or FIELD_ENCRYPTION_KEY_INVALID in text
    assert KEY_A not in text
    assert secret_key not in text
    assert "input_value" not in text


# ── 版本化密文与 fail-closed ──


def test_encrypt_uses_version_and_active_key_id(keyring: None) -> None:
    ciphertext = encrypt_field(PLAINTEXT)
    assert ciphertext.startswith("v1:alpha:")
    assert ciphertext_key_id(ciphertext) == "alpha"
    assert decrypt_field(ciphertext) == PLAINTEXT


def test_encrypt_is_randomized_and_round_trips(keyring: None) -> None:
    first = encrypt_field(PLAINTEXT)
    second = encrypt_field(PLAINTEXT)
    assert first != second
    assert decrypt_field(first) == decrypt_field(second) == PLAINTEXT


def test_empty_values_pass_through(keyring: None) -> None:
    assert encrypt_field("") == ""
    assert decrypt_field("") == ""
    assert not needs_reencryption("", active_key_id="alpha")


def test_decrypt_rejects_tampered_ciphertext(keyring: None) -> None:
    raw = bytearray(_payload(encrypt_field(PLAINTEXT)))
    raw[-1] ^= 0x01
    with pytest.raises(FieldDecryptionError) as excinfo:
        decrypt_field(f"v1:alpha:{_reseal(bytes(raw))}")
    assert excinfo.value.code == FIELD_DECRYPTION_FAILED


def test_decrypt_rejects_wrong_key(keyring: None) -> None:
    sealed = _payload(encrypt_field(PLAINTEXT))
    other = base64.urlsafe_b64encode(
        sealed[:12] + AESGCM(bytes.fromhex(KEY_B)).encrypt(sealed[:12], PLAINTEXT.encode(), None)[12:]
    ).decode()
    with pytest.raises(FieldDecryptionError) as excinfo:
        decrypt_field(f"v1:alpha:{other}")
    assert excinfo.value.code == FIELD_DECRYPTION_FAILED


def test_decrypt_rejects_unknown_key_id(keyring: None) -> None:
    payload = encrypt_field(PLAINTEXT).split(":")[2]
    with pytest.raises(FieldDecryptionError) as excinfo:
        decrypt_field(f"v1:gamma:{payload}")
    assert excinfo.value.code == FIELD_KEY_UNKNOWN


def test_decrypt_rejects_reserved_legacy_key_id(keyring: None) -> None:
    payload = encrypt_field(PLAINTEXT).split(":")[2]
    with pytest.raises(FieldDecryptionError) as excinfo:
        decrypt_field(f"v1:legacy:{payload}")
    assert excinfo.value.code == FIELD_KEY_UNKNOWN


@pytest.mark.parametrize(
    "value",
    [
        "v1:alpha:!!!not-base64!!!",
        "v1:alpha:",
        "v1:alpha:AAAA",
        "v1:alpha:part:extra",
        "v1::AAAA",
        "v1:bad id:AAAA",
    ],
)
def test_decrypt_rejects_malformed_ciphertext(keyring: None, value: str) -> None:
    with pytest.raises(FieldDecryptionError) as excinfo:
        decrypt_field(value)
    assert excinfo.value.code in {FIELD_CIPHERTEXT_MALFORMED, FIELD_KEY_UNKNOWN}


def test_decrypt_rejects_non_utf8_plaintext(keyring: None) -> None:
    key = bytes.fromhex(KEY_A)
    nonce = os.urandom(12)
    sealed = nonce + AESGCM(key).encrypt(nonce, b"\xff\xfe\xfd", None)
    with pytest.raises(FieldDecryptionError) as excinfo:
        decrypt_field(f"v1:alpha:{_reseal(sealed)}")
    assert excinfo.value.code == FIELD_DECRYPTION_FAILED


def test_decrypt_failure_never_returns_ciphertext_or_leaks_material(keyring: None) -> None:
    ciphertext = encrypt_field(PLAINTEXT)
    raw = bytearray(_payload(ciphertext))
    raw[-1] ^= 0x02
    broken = f"v1:alpha:{_reseal(bytes(raw))}"
    with pytest.raises(FieldDecryptionError) as excinfo:
        decrypt_field(broken)
    message = str(excinfo.value)
    assert message == FIELD_DECRYPTION_FAILED
    assert PLAINTEXT not in message
    assert broken not in message
    assert KEY_A not in message


def test_legacy_ciphertext_still_decrypts(keyring: None) -> None:
    legacy = _legacy_ciphertext(PLAINTEXT)
    assert not legacy.startswith("v1:")
    assert decrypt_field(legacy) == PLAINTEXT
    assert ciphertext_key_id(legacy) is None
    assert needs_reencryption(legacy, active_key_id="alpha")


def test_legacy_disabled_fails_closed(keyring: None, monkeypatch: pytest.MonkeyPatch) -> None:
    legacy = _legacy_ciphertext(PLAINTEXT)
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_ENABLED", False)
    with pytest.raises(FieldDecryptionError) as excinfo:
        decrypt_field(legacy)
    assert excinfo.value.code == FIELD_LEGACY_DECRYPTION_DISABLED
    assert legacy not in str(excinfo.value)


def test_explicit_legacy_key_is_used(keyring: None, monkeypatch: pytest.MonkeyPatch) -> None:
    explicit = bytes.fromhex(KEY_B)
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_KEY", KEY_B)
    assert decrypt_field(_legacy_ciphertext(PLAINTEXT, key=explicit)) == PLAINTEXT
    with pytest.raises(FieldDecryptionError):
        decrypt_field(_legacy_ciphertext(PLAINTEXT))


def test_plaintext_value_is_not_silently_accepted(keyring: None) -> None:
    with pytest.raises(FieldDecryptionError):
        decrypt_field("plain-secret-never-encrypted")


# ── 轮换：多密钥读写与重加密 ──


def test_rotation_reads_old_key_and_writes_new_key(
    keyring: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = encrypt_field(PLAINTEXT)
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_ACTIVE_KEY_ID", "beta")
    assert decrypt_field(old) == PLAINTEXT
    new = encrypt_field(PLAINTEXT)
    assert ciphertext_key_id(new) == "beta"
    assert decrypt_field(new) == PLAINTEXT
    assert needs_reencryption(old, active_key_id="beta")
    assert not needs_reencryption(new, active_key_id="beta")


def test_needs_reencryption_flags_corrupted_active_key_ciphertext(keyring: None) -> None:
    """P2-1：同 key 但 AEAD 校验失败的密文必须被视为需要处理，不能静默跳过。"""

    ciphertext = encrypt_field(PLAINTEXT)
    assert not needs_reencryption(ciphertext, active_key_id="alpha")
    raw = bytearray(_payload(ciphertext))
    raw[-1] ^= 0x01
    broken = f"v1:alpha:{_reseal(bytes(raw))}"
    assert needs_reencryption(broken, active_key_id="alpha")
    assert not needs_reencryption("", active_key_id="alpha")


def test_reencrypt_field_moves_to_active_key_and_is_idempotent(
    keyring: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy = _legacy_ciphertext(PLAINTEXT)
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_ACTIVE_KEY_ID", "beta")
    first = reencrypt_field(legacy)
    assert ciphertext_key_id(first) == "beta"
    assert decrypt_field(first) == PLAINTEXT
    assert not needs_reencryption(first, active_key_id="beta")
    assert reencrypt_field("") == ""


def test_reencrypt_field_failure_keeps_original_value(
    keyring: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_ENABLED", False)
    legacy = _legacy_ciphertext(PLAINTEXT)
    with pytest.raises(FieldDecryptionError):
        reencrypt_field(legacy)
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_LEGACY_ENABLED", True)
    assert decrypt_field(legacy) == PLAINTEXT


def test_removing_old_key_from_keyring_fails_closed(
    keyring: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = encrypt_field(PLAINTEXT)
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_KEYS", f"beta={KEY_B}")
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_ACTIVE_KEY_ID", "beta")
    with pytest.raises(FieldDecryptionError) as excinfo:
        decrypt_field(old)
    assert excinfo.value.code == FIELD_KEY_UNKNOWN


def test_totp_secret_ciphertext_fits_column_width(monkeypatch: pytest.MonkeyPatch) -> None:
    """users.totp_secret 是 String(200)：最长 key_id + 32 位 base32 secret 仍放得下。"""

    long_key_id = "k" * 32
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_KEYS", f"{long_key_id}={KEY_A}")
    monkeypatch.setattr(settings, "FIELD_ENCRYPTION_ACTIVE_KEY_ID", long_key_id)
    secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    assert len(secret) == 32
    ciphertext = encrypt_field(secret)
    assert len(ciphertext) <= 200
    assert decrypt_field(ciphertext) == secret
