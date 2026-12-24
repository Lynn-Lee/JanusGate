"""C-5 回归：合规报表生产默认配置护栏（基线 S-07 剩余项）。

生产（APP_ENV=production）启动 fail-fast：签章必须 aws-kms（拒绝 local-hmac/
external-hmac），WORM 归档必须 external-http（拒绝 memory），且 URL 必须 HTTPS、
token 非空、timeout 为正。开发/测试维持 local-hmac/memory 默认。报错只含配置项名
与稳定说明，不回显任何密钥/令牌材料。
"""
from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import Settings

WORM_TOKEN = "prod-worm-archive-token-do-not-echo"

_PROD_COMPLIANCE: dict[str, Any] = {
    "COMPLIANCE_REPORT_SIGNER_PROVIDER": "aws-kms",
    "COMPLIANCE_REPORT_AWS_KMS_KEY_ID": "alias/janusgate-compliance-mac",
    "COMPLIANCE_REPORT_AWS_KMS_REGION": "ap-southeast-1",
    "COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER": "external-http",
    "COMPLIANCE_REPORT_WORM_ARCHIVE_URL": "https://worm.example.internal/archive",
    "COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN": WORM_TOKEN,
}


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "SECRET_KEY": "s" * 48,
        "VAULT_LOCAL_KMS_MASTER_KEY": "a" * 43 + "=",
        "AUDIT_CHAIN_HMAC_SECRET": "a" * 48,
        "FIELD_ENCRYPTION_KEYS": "alpha=" + "0123456789abcdef" * 4,
        "_env_file": None,
    }
    base.update(overrides)
    return Settings(**base)


def _production(**overrides: Any) -> Settings:
    return _settings(APP_ENV="production", **{**_PROD_COMPLIANCE, **overrides})


@pytest.mark.parametrize("path", ["/tmp", "/tmp/a", "/var/tmp", "/var/tmp/a", "/var/lib/../tmp/a"])
def test_production_rejects_temporary_recording_root(path: str) -> None:
    with pytest.raises(ValidationError, match="GRAPHICAL_RECORDING_ROOT"):
        _production(GRAPHICAL_RECORDING_ROOT=path)
    assert path == _settings(GRAPHICAL_RECORDING_ROOT=path).GRAPHICAL_RECORDING_ROOT


def test_recording_root_resolves_symlinks_and_path_components(tmp_path) -> None:
    link = tmp_path / "recordings"
    link.symlink_to("/tmp", target_is_directory=True)
    with pytest.raises(ValidationError, match="GRAPHICAL_RECORDING_ROOT"):
        _production(GRAPHICAL_RECORDING_ROOT=str(link / "a"))
    assert _production().GRAPHICAL_RECORDING_ROOT == "/var/lib/janusgate/recordings"
    assert _production(GRAPHICAL_RECORDING_ROOT="/tmp-archive").GRAPHICAL_RECORDING_ROOT == "/tmp-archive"


# ── 生产拒绝开发/测试边界 ──


@pytest.mark.parametrize("provider", ["local-hmac", "external-hmac"])
def test_production_rejects_non_kms_signer(provider: str) -> None:
    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_SIGNER_PROVIDER"):
        _production(
            COMPLIANCE_REPORT_SIGNER_PROVIDER=provider,
            COMPLIANCE_REPORT_EXTERNAL_SIGNING_KEY_ID="dev-key",
            COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET="d" * 48,
        )


def test_production_default_signer_is_rejected() -> None:
    # 不显式配置签章 provider 时默认 local-hmac，生产必须拒绝而不是静默放行。
    overrides = {k: v for k, v in _PROD_COMPLIANCE.items() if k != "COMPLIANCE_REPORT_SIGNER_PROVIDER"}
    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_SIGNER_PROVIDER"):
        _settings(APP_ENV="production", **overrides)


def test_production_rejects_memory_worm_archive() -> None:
    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER"):
        _production(
            COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER="memory",
            COMPLIANCE_REPORT_WORM_ARCHIVE_URL="",
            COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN="",
        )


def test_production_default_worm_is_rejected() -> None:
    overrides = {
        k: v
        for k, v in _PROD_COMPLIANCE.items()
        if not k.startswith("COMPLIANCE_REPORT_WORM")
    }
    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER"):
        _settings(APP_ENV="production", **overrides)


# ── 生产 aws-kms 必填字段 ──


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("COMPLIANCE_REPORT_AWS_KMS_KEY_ID", ""),
        ("COMPLIANCE_REPORT_AWS_KMS_REGION", ""),
    ],
)
def test_production_aws_kms_requires_key_and_region(field: str, value: str) -> None:
    with pytest.raises(ValidationError, match=field):
        _production(**{field: value})


def test_production_aws_kms_endpoint_must_be_https() -> None:
    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_AWS_KMS_ENDPOINT_URL"):
        _production(COMPLIANCE_REPORT_AWS_KMS_ENDPOINT_URL="http://kms.example.internal")


def test_production_aws_kms_mac_algorithm_required() -> None:
    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_AWS_KMS_MAC_ALGORITHM"):
        _production(COMPLIANCE_REPORT_AWS_KMS_MAC_ALGORITHM="  ")


def test_production_aws_kms_falls_back_to_shared_kms_config() -> None:
    config = _production(
        COMPLIANCE_REPORT_AWS_KMS_KEY_ID="",
        COMPLIANCE_REPORT_AWS_KMS_REGION="",
        KMS_KEY_ID="alias/shared-kms",
        KMS_AWS_REGION="ap-southeast-1",
    )
    assert config.COMPLIANCE_REPORT_SIGNER_PROVIDER == "aws-kms"


# ── 生产 external-http WORM 启动校验（不再懒到构造归档存储才报错）──


@pytest.mark.parametrize("url", ["", "http://worm.example.internal/archive"])
def test_production_worm_url_must_be_https(url: str) -> None:
    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_WORM_ARCHIVE_URL"):
        _production(COMPLIANCE_REPORT_WORM_ARCHIVE_URL=url)


def test_production_worm_token_required() -> None:
    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN"):
        _production(COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN="   ")


@pytest.mark.parametrize("timeout", [0, -1.5])
def test_production_worm_timeout_must_be_positive(timeout: float) -> None:
    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS"):
        _production(COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS=timeout)


# ── 合法生产配置与开发边界 ──


def test_production_valid_aws_kms_and_external_http_passes() -> None:
    config = _production()
    assert config.COMPLIANCE_REPORT_SIGNER_PROVIDER == "aws-kms"
    assert config.COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER == "external-http"
    assert config.COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS > 0


def test_development_defaults_still_pass() -> None:
    config = _settings(APP_ENV="development")
    assert config.COMPLIANCE_REPORT_SIGNER_PROVIDER == "local-hmac"
    assert config.COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER == "memory"


def test_development_allows_explicit_dev_boundaries() -> None:
    config = _settings(
        APP_ENV="development",
        COMPLIANCE_REPORT_SIGNER_PROVIDER="external-hmac",
        COMPLIANCE_REPORT_EXTERNAL_SIGNING_KEY_ID="dev-key",
        COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET="d" * 48,
        COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER="memory",
    )
    assert config.COMPLIANCE_REPORT_SIGNER_PROVIDER == "external-hmac"


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        (
            "COMPLIANCE_REPORT_WORM_ARCHIVE_URL",
            "http://worm.example.internal/archive",
            "COMPLIANCE_REPORT_WORM_ARCHIVE_URL",
        ),
        ("COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN", "", "COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN"),
        (
            "COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS",
            0,
            "COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS",
        ),
    ],
)
def test_external_http_validation_also_applies_in_development(
    field: str, value: Any, match: str
) -> None:
    overrides: dict[str, Any] = {
        "APP_ENV": "development",
        "COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER": "external-http",
        "COMPLIANCE_REPORT_WORM_ARCHIVE_URL": "https://worm.example.internal/archive",
        "COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN": WORM_TOKEN,
    }
    overrides[field] = value
    with pytest.raises(ValidationError, match=match):
        _settings(**overrides)


# ── 环境变量加载路径与报错脱敏 ──


def test_env_var_loading_enforces_production_guardrails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("VAULT_LOCAL_KMS_MASTER_KEY", "a" * 43 + "=")
    monkeypatch.setenv("SECRET_KEY", "s" * 48)
    monkeypatch.setenv("AUDIT_CHAIN_HMAC_SECRET", "a" * 48)
    monkeypatch.setenv("FIELD_ENCRYPTION_KEYS", "alpha=" + "0123456789abcdef" * 4)
    for key in _PROD_COMPLIANCE:
        monkeypatch.delenv(key, raising=False)
    # 默认 local-hmac + memory：生产经环境变量加载同样 fail-fast。
    with pytest.raises(ValidationError, match="COMPLIANCE_REPORT_SIGNER_PROVIDER"):
        Settings(_env_file=None)
    for key, value in _PROD_COMPLIANCE.items():
        monkeypatch.setenv(key, str(value))
    config = Settings(_env_file=None)
    assert config.COMPLIANCE_REPORT_SIGNER_PROVIDER == "aws-kms"
    assert config.COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER == "external-http"


def test_error_messages_do_not_echo_secret_material() -> None:
    with pytest.raises(ValidationError) as excinfo:
        _production(COMPLIANCE_REPORT_WORM_ARCHIVE_URL="http://worm.example.internal/archive")
    text = str(excinfo.value)
    assert WORM_TOKEN not in text
    assert "s" * 48 not in text
    assert "COMPLIANCE_REPORT_WORM_ARCHIVE_URL" in text


def test_production_requires_explicit_vault_key_and_can_read_legacy():
    import base64
    import hashlib

    from app.vault.provider import (
        EnvelopeEncryptedSecretProvider,
        InMemorySecretRecordStore,
        LocalKmsEnvelopeKeyProvider,
        configured_kms,
    )

    with pytest.raises(ValidationError, match="VAULT_LOCAL_KMS_MASTER_KEY"):
        _production(VAULT_LOCAL_KMS_MASTER_KEY="")
    with pytest.raises(ValidationError, match="KMS_MASTER_KEY"):
        _production(VAULT_LOCAL_KMS_MASTER_KEY="invalid")
    old = hashlib.sha256(b"s" * 48).digest()
    with pytest.raises(ValidationError, match="independent"):
        _production(VAULT_LOCAL_KMS_MASTER_KEY=base64.urlsafe_b64encode(old).decode())
    legacy = LocalKmsEnvelopeKeyProvider(old)
    config = _production(VAULT_LOCAL_KMS_PREVIOUS_KEYS=base64.urlsafe_b64encode(old).decode())
    kms = configured_kms(config)
    store = InMemorySecretRecordStore()
    before = EnvelopeEncryptedSecretProvider(legacy, store)
    encrypted = before.create_secret("credential", "old-value", tenant_id="blue")
    after = EnvelopeEncryptedSecretProvider(kms, store)
    assert after.unwrap(encrypted.id, tenant_id="blue") == "old-value"
    after.rotate(encrypted.id, "new-value", tenant_id="blue")
    assert after.unwrap(encrypted.id, tenant_id="blue") == "new-value"
    with pytest.raises(ValueError, match="KMS_UNWRAP_DENIED"):
        before.unwrap(encrypted.id, tenant_id="blue")
    with pytest.raises(ValueError):
        legacy.unwrap_key(kms.wrap_key(b"d" * 32))
    assert _production(KMS_PROVIDER="aws-kms", KMS_AWS_REGION="test", KMS_KEY_ID="key",
                       VAULT_LOCAL_KMS_MASTER_KEY="")
