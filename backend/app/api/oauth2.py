"""通用 OAuth2 authorization-code + PKCE 登录路由（#t76）。"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
from typing import Any, cast
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import (
    _enforce_login_acl,
    _raise_or_bypass_login_review,
    issue_login_tokens,
)
from app.api.security_keys import security_key_login_response
from app.core.auth_cookies import set_refresh_cookie
from app.core.database import get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.core.security import create_mfa_token
from app.models.user import User
from app.rbac.permissions import require_permission_or_403
from app.schemas.auth import TokenResponse
from app.schemas.oauth2 import (
    OAuth2ExchangeRequest,
    OAuth2LoginOptionResponse,
    OAuth2SettingsResponse,
    OAuth2SettingsUpdate,
)
from app.services.auth_public_error import AUTH_PUBLIC_ERROR_CODES, auth_public_error
from app.services.login_rate_limit import login_attempt_blocked
from app.services.oauth2 import (
    DEFAULT_SCOPES,
    OAUTH2_LOGIN_FAIL,
    STATE_REDIS_PREFIX,
    STATE_TTL_SECONDS,
    TICKET_REDIS_PREFIX,
    TICKET_TTL_SECONDS,
    OAuth2Service,
    oauth2_provider_service,
    safe_oauth2_next_url,
)
from app.services.safe_exception import log_redacted_exception
from app.tenancy.scope import actor_scope_from_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth/oauth2", tags=["OAuth2"])
oauth2_service = OAuth2Service()


def _require_admin(user: dict[str, Any]) -> None:
    require_permission_or_403(user, "auth-providers:manage")


def _callback_url(request: Request) -> str:
    base = str(request.base_url).rstrip("/")
    return f"{base}/api/v1/auth/oauth2/callback"


def _frontend_base_url(request: Request) -> str:
    del request
    from app.services.oidc import frontend_base_url

    return frontend_base_url()


def _settings_response(provider: Any, request: Request) -> OAuth2SettingsResponse:
    if provider is None:
        return OAuth2SettingsResponse(callback_url=_callback_url(request))
    return OAuth2SettingsResponse(
        enabled=bool(provider.enabled),
        display_name=provider.display_name or "",
        authorization_endpoint=provider.authorization_endpoint or "",
        token_endpoint=provider.token_endpoint or "",
        userinfo_endpoint=provider.userinfo_endpoint or "",
        client_id=provider.client_id or "",
        client_secret_configured=bool((provider.client_secret_encrypted or "").strip()),
        scopes=provider.scopes or DEFAULT_SCOPES,
        callback_url=_callback_url(request),
    )


def _fail_redirect(request: Request) -> RedirectResponse:
    target = f"{_frontend_base_url(request)}/login?error={quote(OAUTH2_LOGIN_FAIL)}"
    return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)


async def _consume(redis: Redis, key: str) -> str | None:
    getdel = getattr(redis, "getdel", None)
    if getdel is not None:
        value = await getdel(key)
    else:
        value = await redis.get(key)
        if value is not None:
            await redis.delete(key)
    if isinstance(value, bytes):
        return value.decode()
    return cast(str | None, value)


@router.get("/settings", response_model=OAuth2SettingsResponse)
async def get_settings(
    request: Request,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> OAuth2SettingsResponse:
    _require_admin(user)
    provider = await oauth2_provider_service.get_provider(db, actor_scope_from_user(user).tenant_id)
    return _settings_response(provider, request)


@router.put("/settings", response_model=OAuth2SettingsResponse)
async def update_settings(
    data: OAuth2SettingsUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> OAuth2SettingsResponse:
    _require_admin(user)
    try:
        provider = await oauth2_provider_service.upsert_settings(
            db,
            tenant_id=actor_scope_from_user(user).tenant_id,
            enabled=data.enabled,
            display_name=data.display_name,
            authorization_endpoint=data.authorization_endpoint,
            token_endpoint=data.token_endpoint,
            userinfo_endpoint=data.userinfo_endpoint,
            client_id=data.client_id,
            client_secret=data.client_secret,
            scopes=data.scopes,
        )
    except ValueError as exc:
        log_redacted_exception(
            logger, "oauth2 settings rejected", exc, allowlist=AUTH_PUBLIC_ERROR_CODES
        )
        raise HTTPException(status_code=400, detail=auth_public_error(exc)) from exc
    return _settings_response(provider, request)


@router.get("/login-options", response_model=OAuth2LoginOptionResponse)
async def login_options(
    db: AsyncSession = Depends(get_read_db),
    tenant_id: str = Query(default="default", max_length=64),
) -> OAuth2LoginOptionResponse:
    provider = await oauth2_provider_service.get_provider(db, tenant_id or "default")
    if provider is None or not oauth2_provider_service.is_fully_configured(provider):
        return OAuth2LoginOptionResponse()
    return OAuth2LoginOptionResponse(enabled=True, display_name=provider.display_name)


@router.get("/start")
async def start(
    request: Request,
    next_url: str = Query("/assets", alias="next", max_length=512),
    tenant_id: str = Query(default="default", max_length=64),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> RedirectResponse:
    provider = await oauth2_provider_service.get_provider(db, tenant_id or "default")
    if provider is None or not oauth2_provider_service.is_fully_configured(provider):
        return _fail_redirect(request)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(32)
    callback_url = _callback_url(request)
    payload = {
        "tenant_id": provider.tenant_id,
        "provider_id": provider.id,
        "code_verifier": verifier,
        "callback_url": callback_url,
        "next": safe_oauth2_next_url(next_url),
    }
    await redis.set(f"{STATE_REDIS_PREFIX}{state}", json.dumps(payload), ex=STATE_TTL_SECONDS)
    try:
        url = oauth2_service.build_authorization_url(
            provider=oauth2_provider_service.to_config(provider),
            redirect_uri=callback_url,
            state=state,
            code_challenge=challenge,
            next_url=safe_oauth2_next_url(next_url),
        )
    except (ValueError, TypeError) as exc:
        log_redacted_exception(logger, "oauth2 start failed", exc, allowlist=AUTH_PUBLIC_ERROR_CODES)
        return _fail_redirect(request)
    return RedirectResponse(url=url, status_code=status.HTTP_302_FOUND)


@router.get("/callback")
async def callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> RedirectResponse:
    if await login_attempt_blocked(redis, request, method="oauth2"):
        return _fail_redirect(request)
    if error or not code or not state:
        return _fail_redirect(request)
    raw_state = await _consume(redis, f"{STATE_REDIS_PREFIX}{state}")
    if not raw_state:
        return _fail_redirect(request)
    try:
        state_payload = json.loads(raw_state)
        tenant_id = str(state_payload["tenant_id"])
        provider = await oauth2_provider_service.get_provider(db, tenant_id)
        if provider is None or provider.id != state_payload.get("provider_id"):
            return _fail_redirect(request)
        exchanged = await oauth2_service.exchange_code(
            provider=oauth2_provider_service.to_config(provider),
            code=code,
            code_verifier=str(state_payload["code_verifier"]),
            redirect_uri=str(state_payload["callback_url"]),
        )
        result = await db.execute(
            select(User).where(
                User.tenant_id == tenant_id,
                User.email == exchanged.email,
                User.is_active.is_(True),
            )
        )
        user = result.scalar_one_or_none()
        if user is None:
            return _fail_redirect(request)
        review = await _enforce_login_acl(db, user, request)
        if review is not None:
            await _raise_or_bypass_login_review(db, user, review)
        security_key = security_key_login_response(user)
        if security_key is not None:
            ticket_payload = {
                "kind": "mfa",
                "mfa_method": security_key.mfa_method,
                "two_fa_token": security_key.two_fa_token,
                "next": safe_oauth2_next_url(state_payload.get("next")),
            }
        elif user.totp_enabled:
            ticket_payload = {
                "kind": "mfa",
                "two_fa_token": create_mfa_token({"sub": str(user.id), "username": user.username}),
                "next": safe_oauth2_next_url(state_payload.get("next")),
            }
        else:
            issued = await issue_login_tokens(db, user, request, "oauth2", redis)
            ticket_payload = {
                "kind": "tokens",
                "access_token": issued.access_token,
                "refresh_token": issued.refresh_token,
                "next": safe_oauth2_next_url(state_payload.get("next")),
            }
        ticket = secrets.token_urlsafe(32)
        await redis.set(
            f"{TICKET_REDIS_PREFIX}{ticket}", json.dumps(ticket_payload), ex=TICKET_TTL_SECONDS
        )
    except Exception as exc:
        log_redacted_exception(
            logger, "oauth2 callback failed", exc, allowlist=AUTH_PUBLIC_ERROR_CODES
        )
        return _fail_redirect(request)
    return RedirectResponse(
        url=f"{_frontend_base_url(request)}/login?{urlencode({'ticket': ticket, 'provider': 'oauth2'})}",
        status_code=status.HTTP_302_FOUND,
    )


@router.post("/exchange", response_model=TokenResponse)
async def exchange(
    data: OAuth2ExchangeRequest,
    response: Response,
    redis: Redis = Depends(get_redis),
) -> TokenResponse:
    raw = await _consume(redis, f"{TICKET_REDIS_PREFIX}{data.ticket}")
    if not raw:
        raise HTTPException(status_code=401, detail=OAUTH2_LOGIN_FAIL)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=401, detail=OAUTH2_LOGIN_FAIL) from None
    if payload.get("kind") == "mfa":
        return TokenResponse(
            requires_2fa=True,
            two_fa_token=str(payload.get("two_fa_token") or ""),
            mfa_method=str(payload.get("mfa_method") or ""),
        )
    if payload.get("kind") == "tokens":
        refresh_token = str(payload.get("refresh_token") or "")
        if refresh_token:
            set_refresh_cookie(response, refresh_token)
        return TokenResponse(
            access_token=str(payload.get("access_token") or ""),
            refresh_token=refresh_token,
        )
    raise HTTPException(status_code=401, detail=OAUTH2_LOGIN_FAIL)
