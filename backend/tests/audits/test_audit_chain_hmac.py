"""C-3 回归：审计链密钥化 HMAC（S-04 剩余项）。

新事件用带密钥 HMAC-SHA256（独立于 SECRET_KEY）；存量行按 legacy 无密钥
SHA-256 校验，不被误判篡改；错误密钥不匹配；生产缺省/弱值/复用 SECRET_KEY
在 Settings 校验即拒绝，开发/测试用确定性值，不静默降级为无密钥 SHA-256。
"""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.api.audits.schemas import AuditEvent, AuditEventCreate
from app.api.audits.service import (
    HASH_ALGORITHM_HMAC_SHA256,
    HASH_ALGORITHM_LEGACY_SHA256,
    audit_service,
    calculate_event_hash,
    calculate_legacy_event_hash,
    verify_event_hash,
)
from app.core.config import DEVELOPMENT_AUDIT_CHAIN_HMAC_SECRET, Settings, settings


def _actor() -> dict[str, Any]:
    return {"id": "user-1", "username": "alice", "tenant_id": "tenant-a"}


async def _create() -> AuditEvent:
    return await audit_service.create_event(
        AuditEventCreate(
            event_type="session.started",
            action="start_session",
            resource_type="asset",
            resource_id="asset-1",
        ),
        _actor(),
    )


def _event(**overrides: Any) -> AuditEvent:
    base: dict[str, Any] = {
        "tenant_id": "tenant-a",
        "actor_id": "user-1",
        "actor_username": "alice",
        "event_type": "session.started",
        "category": "session",
        "action": "start_session",
        "resource_type": "asset",
        "resource_id": "asset-1",
        "severity": "low",
        "metadata": {},
        "sequence_number": 1,
        "event_hash": "",
    }
    base.update(overrides)
    return AuditEvent(**base)


async def test_new_events_use_keyed_hmac_algorithm(audit_db) -> None:
    event = await _create()
    assert event.hash_algorithm == HASH_ALGORITHM_HMAC_SHA256
    assert verify_event_hash(event)
    # 与无密钥 SHA-256 结果不同：确实密钥化，不是静默沿用旧算法。
    assert event.event_hash != calculate_legacy_event_hash(event)


async def test_hmac_key_is_audit_secret_not_secret_key(audit_db) -> None:
    event = await _create()
    assert settings.AUDIT_CHAIN_HMAC_SECRET != settings.SECRET_KEY
    expected = hmac.new(
        settings.AUDIT_CHAIN_HMAC_SECRET.encode("utf-8"),
        _canonical(event),
        hashlib.sha256,
    ).hexdigest()
    assert event.event_hash == expected
    wrong_key_hash = hmac.new(
        settings.SECRET_KEY.encode("utf-8"), _canonical(event), hashlib.sha256
    ).hexdigest()
    assert event.event_hash != wrong_key_hash


def _canonical(event: AuditEvent) -> bytes:
    canonical = event.model_dump(
        mode="json",
        exclude={
            "event_hash",
            "hash_algorithm",
            "siem_delivery_status",
            "siem_delivery_error",
            "siem_delivery_attempts",
            "siem_next_retry_at",
        },
    )
    return json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")


def test_wrong_secret_does_not_verify() -> None:
    event = _event()
    event.event_hash = calculate_event_hash(event)
    assert verify_event_hash(event)
    assert not verify_event_hash(event, secret="another-audit-chain-secret-key-0001")


def test_legacy_sha256_rows_still_verify() -> None:
    event = _event(hash_algorithm=HASH_ALGORITHM_LEGACY_SHA256)
    event.event_hash = calculate_legacy_event_hash(event)
    assert verify_event_hash(event)
    # legacy 行不会因新密钥被误判篡改：HMAC 重算不等于 legacy 哈希。
    assert event.event_hash != calculate_event_hash(event)


def test_legacy_and_hmac_share_identical_canonical_payload() -> None:
    event = _event()
    legacy = event.model_copy(update={"hash_algorithm": HASH_ALGORITHM_LEGACY_SHA256})
    # 算法标识不参与载荷：同一事件两种算法的规范化字节串一致，存量链可原样校验。
    assert _canonical(event) == _canonical(legacy)
    assert calculate_event_hash(event) == calculate_event_hash(legacy)


def test_hash_algorithm_change_does_not_change_hmac_payload() -> None:
    event = _event()
    base = calculate_event_hash(event)
    changed = event.model_copy(update={"hash_algorithm": "sha256"})
    assert calculate_event_hash(changed) == base


def test_unknown_algorithm_fails_closed() -> None:
    event = _event(hash_algorithm="md5")
    event.event_hash = calculate_event_hash(event)
    assert not verify_event_hash(event)


def test_empty_secret_raises_not_silent_sha256_fallback() -> None:
    event = _event()
    with pytest.raises(ValueError, match="AUDIT_CHAIN_HMAC_SECRET"):
        calculate_event_hash(event, secret="")


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "SECRET_KEY": "s" * 48,
        "VAULT_LOCAL_KMS_MASTER_KEY": "a" * 43 + "=",
        "AUDIT_CHAIN_HMAC_SECRET": "a" * 48,
        # C-4 起生产还要求独立字段加密密钥环；这里给合法值，隔离审计链密钥断言。
        "FIELD_ENCRYPTION_KEYS": "alpha=" + "0123456789abcdef" * 4,
        # C-5 起生产还要求云 KMS 签章与外部 WORM 归档；给合法值隔离本文件断言。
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


def test_production_requires_audit_chain_secret() -> None:
    with pytest.raises(ValidationError, match="AUDIT_CHAIN_HMAC_SECRET"):
        _settings(APP_ENV="production", AUDIT_CHAIN_HMAC_SECRET="")


def test_production_rejects_weak_audit_chain_secret() -> None:
    with pytest.raises(ValidationError, match="AUDIT_CHAIN_HMAC_SECRET"):
        _settings(APP_ENV="production", AUDIT_CHAIN_HMAC_SECRET="short")


def test_production_rejects_reusing_secret_key() -> None:
    with pytest.raises(ValidationError, match="不得与 SECRET_KEY 相同"):
        _settings(APP_ENV="production", AUDIT_CHAIN_HMAC_SECRET="s" * 48)


def test_production_accepts_strong_distinct_secret() -> None:
    config = _settings(APP_ENV="production", AUDIT_CHAIN_HMAC_SECRET="a" * 48)
    assert config.AUDIT_CHAIN_HMAC_SECRET == "a" * 48


def test_development_empty_secret_uses_deterministic_constant() -> None:
    config = _settings(APP_ENV="development", AUDIT_CHAIN_HMAC_SECRET="")
    assert config.AUDIT_CHAIN_HMAC_SECRET == DEVELOPMENT_AUDIT_CHAIN_HMAC_SECRET
    assert len(config.AUDIT_CHAIN_HMAC_SECRET) >= 32


def test_development_explicit_secret_is_preserved() -> None:
    config = _settings(APP_ENV="development", AUDIT_CHAIN_HMAC_SECRET="dev-explicit-key")
    assert config.AUDIT_CHAIN_HMAC_SECRET == "dev-explicit-key"


def test_anchor_interval_must_be_positive() -> None:
    with pytest.raises(ValidationError, match="AUDIT_CHAIN_ANCHOR_EVERY_N_EVENTS"):
        _settings(AUDIT_CHAIN_ANCHOR_EVERY_N_EVENTS=0)


def test_siem_delivery_config_boundaries() -> None:
    for field, value in (
        ("AUDIT_SIEM_DELIVERY_INTERVAL_SECONDS", 0),
        ("AUDIT_SIEM_DELIVERY_BATCH_SIZE", 0),
        ("AUDIT_SIEM_DELIVERY_TIMEOUT_SECONDS", 0),
        ("AUDIT_SIEM_DELIVERY_MAX_ATTEMPTS", 0),
        ("AUDIT_SIEM_DELIVERY_RETRY_DELAY_SECONDS", 0),
    ):
        with pytest.raises(ValidationError, match=field):
            _settings(**{field: value})
    with pytest.raises(ValidationError, match="AUDIT_SIEM_DELIVERY_LOCK_TTL_MS"):
        _settings(
            AUDIT_SIEM_DELIVERY_BATCH_SIZE=20,
            AUDIT_SIEM_DELIVERY_TIMEOUT_SECONDS=5.0,
            AUDIT_SIEM_DELIVERY_LOCK_TTL_MS=100_000,
        )
