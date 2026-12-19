"""#t50 Vault HTTPS KV v2 secret unwrapper 契约测试。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.policy.schemas import ApprovalState
from app.vault.provider import VaultHttpSecretUnwrapper


@pytest.mark.asyncio
async def test_vault_http_unwrapper_reads_kv_v2_value_without_putting_token_in_url() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": {"data": {"value": "secret-value"}}})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = VaultHttpSecretUnwrapper(
        address="https://vault.example.test",
        token="vault-token",
        mount="secret",
        path_prefix="janusgate",
        http_client=http_client,
    )
    try:
        assert await provider.unwrap("sec_123", tenant_id="tenant-a") == "secret-value"
    finally:
        await http_client.aclose()

    assert requests[0].url.path == "/v1/secret/data/janusgate/sec_123"
    assert "vault-token" not in str(requests[0].url)
    assert requests[0].headers["x-vault-token"] == "vault-token"


@pytest.mark.asyncio
async def test_vault_http_unwrapper_fails_closed_without_response_body_leak() -> None:
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(403, text="password=downstream-secret")
        )
    )
    provider = VaultHttpSecretUnwrapper(
        address="https://vault.example.test",
        token="vault-token",
        http_client=http_client,
    )
    try:
        with pytest.raises(ValueError, match="VAULT_SECRET_UNAVAILABLE") as exc_info:
            await provider.unwrap("sec_123", tenant_id="tenant-a")
    finally:
        await http_client.aclose()

    assert "downstream-secret" not in str(exc_info.value)


def test_vault_http_settings_require_https_and_token() -> None:
    with pytest.raises(ValidationError, match="VAULT_HTTP_ADDR"):
        Settings(
            SECRET_KEY="test-secret-key-test-secret-key-32",
            VAULT_PROVIDER="http",
            VAULT_HTTP_ADDR="http://vault.example.test",
            VAULT_TOKEN="vault-token",
            _env_file=None,
        )


@pytest.mark.asyncio
async def test_vault_http_unwrapper_reuses_approval_scope_guard() -> None:
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json={"data": {"data": {"value": "approved-secret"}}})
        )
    )
    provider = VaultHttpSecretUnwrapper(
        address="https://vault.example.test",
        token="vault-token",
        http_client=http_client,
    )
    try:
        with pytest.raises(ValueError, match="SECRET_UNWRAP_APPROVAL_REQUIRED"):
            await provider.unwrap_after_approval("sec-123", None, tenant_id="tenant-a")
        value = await provider.unwrap_after_approval(
            "sec-123",
            ApprovalState(
                status="approved",
                expires_at=datetime.now(UTC) + timedelta(minutes=1),
                grant_id="grant-1",
                workflow_request_id="workflow-1",
                constraints={"vault_secret_id": "sec-123"},
            ),
            tenant_id="tenant-a",
        )
        assert value == "approved-secret"
    finally:
        await http_client.aclose()

    with pytest.raises(ValidationError, match="VAULT_TOKEN"):
        Settings(
            SECRET_KEY="test-secret-key-test-secret-key-32",
            VAULT_PROVIDER="http",
            VAULT_HTTP_ADDR="https://vault.example.test",
            _env_file=None,
        )
