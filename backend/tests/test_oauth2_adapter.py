"""#t76 OAuth2 authorization-code + PKCE adapter tests."""

from __future__ import annotations

import httpx
import pytest

from app.services.oauth2 import OAuth2ProviderConfig, OAuth2Service, safe_oauth2_next_url


def config() -> OAuth2ProviderConfig:
    return OAuth2ProviderConfig(
        authorization_endpoint="https://idp.example.test/oauth/authorize",
        token_endpoint="https://idp.example.test/oauth/token",
        userinfo_endpoint="https://idp.example.test/oauth/userinfo",
        client_id="client-1",
        client_secret="client-secret",
        scopes="openid profile email",
    )


@pytest.mark.asyncio
async def test_oauth2_adapter_builds_pkce_authorization_and_exchanges_userinfo() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/oauth/token"):
            return httpx.Response(200, json={"access_token": "access-token", "token_type": "Bearer"})
        return httpx.Response(200, json={"email": "alice@example.test"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = OAuth2Service(http_client=client)
        url = service.build_authorization_url(
            provider=config(),
            redirect_uri="https://janusgate.example.test/oauth2/callback",
            state="state-opaque",
            code_challenge="challenge",
            next_url="/sessions",
        )
        identity = await service.exchange_code(
            provider=config(),
            code="auth-code",
            code_verifier="verifier",
            redirect_uri="https://janusgate.example.test/oauth2/callback",
        )

    assert "client-secret" not in url
    assert "state=state-opaque" in url
    assert "code_challenge=challenge" in url
    assert identity.email == "alice@example.test"
    assert requests[0].url.path.endswith("/oauth/token")
    assert b"client-secret" in requests[0].content
    assert "access-token" not in str(requests[1].url)
    assert requests[1].headers["authorization"] == "Bearer access-token"


@pytest.mark.asyncio
async def test_oauth2_adapter_rejects_non_https_and_downstream_errors() -> None:
    insecure = config()
    insecure.authorization_endpoint = "http://idp.example.test/authorize"
    with pytest.raises(ValueError, match="OAUTH2_ENDPOINT_MUST_BE_HTTPS"):
        OAuth2Service().build_authorization_url(
            provider=insecure,
            redirect_uri="https://janusgate.example.test/callback",
            state="state",
            code_challenge="challenge",
            next_url="/assets",
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(503, text="secret=leak"))
    ) as client:
        service = OAuth2Service(http_client=client)
        with pytest.raises(ValueError, match="OAUTH2_TOKEN_EXCHANGE_FAILED") as exc_info:
            await service.exchange_code(
                provider=config(),
                code="code",
                code_verifier="verifier",
                redirect_uri="https://janusgate.example.test/callback",
            )
    assert "leak" not in str(exc_info.value)


def test_oauth2_next_url_is_local_only() -> None:
    assert safe_oauth2_next_url("/sessions") == "/sessions"
    assert safe_oauth2_next_url("//evil.example") == "/assets"
    assert safe_oauth2_next_url("https://evil.example") == "/assets"
