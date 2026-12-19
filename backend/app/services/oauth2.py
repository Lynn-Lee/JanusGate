"""#t76 通用 OAuth2 authorization-code + PKCE adapter。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from urllib.parse import urlencode, urlparse, urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.field_encryption import FieldDecryptionError
from app.core.security import decrypt_field, encrypt_field
from app.models.oauth2 import OAuth2Provider

DEFAULT_SCOPES = "openid profile email"
OAUTH2_LOGIN_FAIL = "无法登录"
OAUTH2_CLIENT_SECRET_UNDECRYPTABLE = "OAUTH2_CLIENT_SECRET_UNDECRYPTABLE"  # nosec B105 - 稳定错误码常量，非凭据
STATE_REDIS_PREFIX = "oauth2:state:"
TICKET_REDIS_PREFIX = "oauth2:ticket:"
STATE_TTL_SECONDS = 600
TICKET_TTL_SECONDS = 120


@dataclass
class OAuth2ProviderConfig:
    authorization_endpoint: str
    token_endpoint: str
    userinfo_endpoint: str
    client_id: str
    client_secret: str
    scopes: str = "openid profile email"


@dataclass(frozen=True)
class OAuth2Identity:
    email: str


def safe_oauth2_next_url(raw: str | None, *, default: str = "/assets") -> str:
    """只接受站内相对路径，拒绝开放重定向。"""

    if raw is None:
        return default
    value = raw.strip()
    if not value or not value.startswith("/") or value.startswith("//"):
        return default
    if "\\" in value or "://" in value:
        return default
    parsed = urlparse(value)
    return value if not parsed.scheme and not parsed.netloc else default


class OAuth2Service:
    """外部 OAuth2 provider 的 HTTPS/PKCE/token/userinfo 边界。"""

    def __init__(self, *, http_client: httpx.AsyncClient | None = None) -> None:
        self._http_client = http_client

    def build_authorization_url(
        self,
        *,
        provider: OAuth2ProviderConfig,
        redirect_uri: str,
        state: str,
        code_challenge: str,
        next_url: str,
    ) -> str:
        self._validate_provider(provider)
        if not redirect_uri.strip() or not state.strip() or not code_challenge.strip():
            raise ValueError("OAUTH2_AUTHORIZATION_ARGUMENT_MISSING")
        params = {
            "response_type": "code",
            "client_id": provider.client_id,
            "redirect_uri": redirect_uri,
            "scope": provider.scopes,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "next": safe_oauth2_next_url(next_url),
        }
        return f"{provider.authorization_endpoint}?{urlencode(params)}"

    async def exchange_code(
        self,
        *,
        provider: OAuth2ProviderConfig,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> OAuth2Identity:
        self._validate_provider(provider)
        if not code.strip() or not code_verifier.strip() or not redirect_uri.strip():
            raise ValueError("OAUTH2_TOKEN_ARGUMENT_MISSING")
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": provider.client_id,
            "client_secret": provider.client_secret,
            "code_verifier": code_verifier,
        }
        client = self._http_client or httpx.AsyncClient(timeout=15.0, verify=True)
        owns_client = self._http_client is None
        try:
            try:
                response = await client.post(
                    provider.token_endpoint,
                    data=data,
                    headers={"Accept": "application/json"},
                )
            except httpx.HTTPError as exc:
                raise ValueError("OAUTH2_TOKEN_EXCHANGE_FAILED") from exc
            if response.status_code < 200 or response.status_code >= 300:
                raise ValueError("OAUTH2_TOKEN_EXCHANGE_FAILED")
            try:
                payload = response.json()
            except (TypeError, ValueError) as exc:
                raise ValueError("OAUTH2_TOKEN_RESPONSE_INVALID") from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
                raise ValueError("OAUTH2_TOKEN_RESPONSE_INVALID")
            try:
                userinfo = await client.get(
                    provider.userinfo_endpoint,
                    headers={"Authorization": f"Bearer {payload['access_token']}"},
                )
            except httpx.HTTPError as exc:
                raise ValueError("OAUTH2_USERINFO_FAILED") from exc
            if userinfo.status_code < 200 or userinfo.status_code >= 300:
                raise ValueError("OAUTH2_USERINFO_FAILED")
            try:
                userinfo_payload = userinfo.json()
            except (TypeError, ValueError) as exc:
                raise ValueError("OAUTH2_USERINFO_RESPONSE_INVALID") from exc
            email = userinfo_payload.get("email") if isinstance(userinfo_payload, dict) else None
            if not isinstance(email, str) or not email.strip():
                raise ValueError("OAUTH2_EMAIL_MISSING")
            return OAuth2Identity(email=email.lower().strip())
        finally:
            if owns_client:
                await client.aclose()

    @staticmethod
    def _validate_provider(provider: OAuth2ProviderConfig) -> None:
        for endpoint in (
            provider.authorization_endpoint,
            provider.token_endpoint,
            provider.userinfo_endpoint,
        ):
            parsed = urlsplit(endpoint)
            if parsed.scheme != "https" or not parsed.netloc or parsed.fragment:
                raise ValueError("OAUTH2_ENDPOINT_MUST_BE_HTTPS")
        if not provider.client_id.strip() or not provider.client_secret:
            raise ValueError("OAUTH2_CLIENT_CREDENTIALS_REQUIRED")


class OAuth2ProviderService:
    """租户配置、密钥封装和一次性登录状态的持久化边界。"""

    async def get_provider(self, db: AsyncSession, tenant_id: str) -> OAuth2Provider | None:
        result = await db.execute(
            select(OAuth2Provider).where(OAuth2Provider.tenant_id == tenant_id)
        )
        return result.scalar_one_or_none()

    async def upsert_settings(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        enabled: bool,
        display_name: str,
        authorization_endpoint: str,
        token_endpoint: str,
        userinfo_endpoint: str,
        client_id: str,
        client_secret: str | None,
        scopes: str,
    ) -> OAuth2Provider:
        values = {
            "display_name": display_name.strip(),
            "authorization_endpoint": authorization_endpoint.strip(),
            "token_endpoint": token_endpoint.strip(),
            "userinfo_endpoint": userinfo_endpoint.strip(),
            "client_id": client_id.strip(),
            "scopes": scopes.strip() or DEFAULT_SCOPES,
        }
        endpoints = ("authorization_endpoint", "token_endpoint", "userinfo_endpoint")
        if enabled:
            for key in endpoints:
                parsed = urlsplit(values[key])
                if parsed.scheme != "https" or not parsed.netloc or parsed.fragment:
                    raise ValueError("OAUTH2_ENDPOINT_MUST_BE_HTTPS")
        else:
            for key in endpoints:
                if values[key]:
                    parsed = urlsplit(values[key])
                    if parsed.scheme != "https" or not parsed.netloc or parsed.fragment:
                        raise ValueError("OAUTH2_ENDPOINT_MUST_BE_HTTPS")
        encrypted_secret = None
        if client_secret is not None and client_secret.strip():
            encrypted_secret = encrypt_field(client_secret.strip())
        provider = await self.get_provider(db, tenant_id)
        if provider is None:
            if enabled and encrypted_secret is None:
                raise ValueError("Client Secret 不能为空")
            provider = OAuth2Provider(
                id=uuid.uuid4().hex,
                tenant_id=tenant_id,
                enabled=enabled,
                client_secret_encrypted=encrypted_secret or "",
                **values,
            )
            db.add(provider)
        else:
            for key, value in values.items():
                setattr(provider, key, value)
            provider.enabled = enabled
            if encrypted_secret is not None:
                provider.client_secret_encrypted = encrypted_secret
        if enabled:
            if not values["display_name"] or not values["client_id"]:
                raise ValueError("OAuth2 配置不完整")
            if not (provider.client_secret_encrypted or "").strip():
                raise ValueError("Client Secret 不能为空")
        await db.commit()
        await db.refresh(provider)
        return provider

    @staticmethod
    def is_fully_configured(provider: OAuth2Provider | None) -> bool:
        return bool(
            provider
            and provider.enabled
            and provider.display_name.strip()
            and provider.client_id.strip()
            and provider.client_secret_encrypted.strip()
            and all(
                urlsplit(value).scheme == "https" and bool(urlsplit(value).netloc)
                for value in (
                    provider.authorization_endpoint,
                    provider.token_endpoint,
                    provider.userinfo_endpoint,
                )
            )
        )

    @staticmethod
    def to_config(provider: OAuth2Provider) -> OAuth2ProviderConfig:
        """把 provider 行转成 adapter 配置（含解密后的 client_secret，仅内存使用）。

        密文不可解密时抛 ``ValueError("OAUTH2_CLIENT_SECRET_UNDECRYPTABLE")``，
        不带密文/密钥原文；调用方按登录失败处理，不用密文当 secret 继续换票。
        """

        try:
            client_secret = decrypt_field(provider.client_secret_encrypted)
        except FieldDecryptionError as exc:
            raise ValueError(OAUTH2_CLIENT_SECRET_UNDECRYPTABLE) from exc
        return OAuth2ProviderConfig(
            authorization_endpoint=provider.authorization_endpoint,
            token_endpoint=provider.token_endpoint,
            userinfo_endpoint=provider.userinfo_endpoint,
            client_id=provider.client_id,
            client_secret=client_secret,
            scopes=provider.scopes or DEFAULT_SCOPES,
        )


oauth2_provider_service = OAuth2ProviderService()
