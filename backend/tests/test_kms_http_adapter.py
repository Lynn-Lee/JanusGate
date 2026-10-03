"""#t50 外部 KMS/HSM HTTPS gateway adapter 契约测试。"""

from __future__ import annotations

import base64

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.vault.provider import ExternalHttpKmsKeyProvider


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii")


def test_external_kms_wrap_and_unwrap_use_https_bearer_and_never_url_secret() -> None:
    calls: list[httpx.Request] = []
    wrapped = "kms-wrapped-key"

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path.endswith("/wrap"):
            return httpx.Response(200, json={"wrapped_key": wrapped})
        return httpx.Response(200, json={"plaintext_key_b64": _b64(b"k" * 32)})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = ExternalHttpKmsKeyProvider(
        endpoint="https://kms.example.test",
        token="kms-secret-token",
        key_id="janusgate-data-key",
        http_client=client,
    )
    try:
        assert provider.wrap_key(b"p" * 32) == wrapped
        assert provider.unwrap_key(wrapped) == b"k" * 32
    finally:
        client.close()

    assert len(calls) == 2
    assert all(request.headers["authorization"] == "Bearer kms-secret-token" for request in calls)
    assert all("kms-secret-token" not in str(request.url) for request in calls)


def test_external_kms_fails_closed_on_http_error_and_invalid_key() -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _request: httpx.Response(503, text="secret=leak"))
    )
    provider = ExternalHttpKmsKeyProvider(
        endpoint="https://kms.example.test",
        token="kms-token",
        key_id="key-1",
        http_client=client,
    )
    try:
        with pytest.raises(ValueError, match="KMS_UNWRAP_DENIED"):
            provider.unwrap_key("wrapped")
        with pytest.raises(ValueError, match="SECRET_DATA_KEY_INVALID"):
            provider.wrap_key(b"short")
    finally:
        client.close()


def test_external_kms_settings_require_https_and_credentials() -> None:
    with pytest.raises(ValidationError, match="KMS_HTTP_ADDR"):
        Settings(
            SECRET_KEY="test-secret-key-test-secret-key-32",
            KMS_PROVIDER="external-http",
            KMS_HTTP_ADDR="http://kms.example.test",
            KMS_TOKEN="token",
            KMS_KEY_ID="key-1",
            _env_file=None,
        )
    with pytest.raises(ValidationError, match="KMS_TOKEN"):
        Settings(
            SECRET_KEY="test-secret-key-test-secret-key-32",
            KMS_PROVIDER="external-http",
            KMS_HTTP_ADDR="https://kms.example.test",
            KMS_KEY_ID="key-1",
            _env_file=None,
        )
