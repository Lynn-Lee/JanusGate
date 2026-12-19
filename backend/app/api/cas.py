"""#t76 CAS 登录。只绑定已有用户，回调 next 拒绝开放重定向。"""

from __future__ import annotations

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
from app.models.cas import CasProvider
from app.models.user import User
from app.rbac.permissions import require_permission_or_403
from app.schemas.auth import TokenResponse
from app.schemas.cas import (
    CasExchangeRequest,
    CasLoginOptionResponse,
    CasSettingsResponse,
    CasSettingsUpdate,
)
from app.services.auth_public_error import AUTH_PUBLIC_ERROR_CODES, auth_public_error
from app.services.cas_auth import CasServiceValidator, build_login_url, validate_cas_server_url
from app.services.login_rate_limit import login_attempt_blocked
from app.services.oidc import frontend_base_url, safe_next_url
from app.services.safe_exception import log_redacted_exception
from app.tenancy.scope import actor_scope_from_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth/cas", tags=["CAS"])
cas_validator = CasServiceValidator()
CAS_LOGIN_FAIL = "无法登录"
STATE_PREFIX = "cas:state:"
TICKET_PREFIX = "cas:ticket:"
STATE_TTL_SECONDS = 600
TICKET_TTL_SECONDS = 120


def _require_admin(user: dict[str, Any]) -> None:
    require_permission_or_403(user, "auth-providers:manage")


def _callback_url(request: Request) -> str:
    return f"{str(request.base_url).rstrip('/')}/api/v1/auth/cas/callback"


def _settings_response(provider: CasProvider | None, request: Request) -> CasSettingsResponse:
    if provider is None:
        return CasSettingsResponse(callback_url=_callback_url(request))
    return CasSettingsResponse(
        enabled=bool(provider.enabled),
        display_name=provider.display_name or "",
        server_url=provider.server_url or "",
        callback_url=_callback_url(request),
    )


def _ready(provider: CasProvider | None) -> bool:
    return bool(
        provider
        and provider.enabled
        and (provider.display_name or "").strip()
        and (provider.server_url or "").startswith("https://")
    )


def _fail_redirect(request: Request) -> RedirectResponse:
    target = f"{frontend_base_url()}/login?error={quote(CAS_LOGIN_FAIL)}"
    return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)


@router.get("/settings", response_model=CasSettingsResponse)
async def get_cas_settings(
    request: Request,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> CasSettingsResponse:
    _require_admin(user)
    provider = await _get_provider(db, actor_scope_from_user(user).tenant_id)
    return _settings_response(provider, request)


@router.put("/settings", response_model=CasSettingsResponse)
async def update_cas_settings(
    data: CasSettingsUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> CasSettingsResponse:
    _require_admin(user)
    tenant_id = actor_scope_from_user(user).tenant_id
    try:
        server_url = validate_cas_server_url(data.server_url) if data.server_url.strip() else ""
    except ValueError as exc:
        log_redacted_exception(logger, "cas settings rejected", exc, allowlist=AUTH_PUBLIC_ERROR_CODES)
        raise HTTPException(status_code=400, detail=auth_public_error(exc)) from exc
    if data.enabled and (not server_url or not data.display_name.strip()):
        raise HTTPException(status_code=400, detail="CAS_CONFIGURATION_INCOMPLETE")
    provider = await _get_provider(db, tenant_id)
    if provider is None:
        provider = CasProvider(id=secrets.token_hex(16), tenant_id=tenant_id)
        db.add(provider)
    provider.enabled = data.enabled
    provider.display_name = data.display_name.strip()
    provider.server_url = server_url
    await db.commit()
    await db.refresh(provider)
    return _settings_response(provider, request)


@router.get("/login-options", response_model=CasLoginOptionResponse)
async def login_options(
    db: AsyncSession = Depends(get_read_db),
    tenant_id: str = Query(default="default", max_length=64),
) -> CasLoginOptionResponse:
    provider = await _get_provider(db, tenant_id or "default")
    if provider is None or not _ready(provider):
        return CasLoginOptionResponse()
    return CasLoginOptionResponse(enabled=True, display_name=provider.display_name)


@router.get("/start")
async def start(
    request: Request,
    next_url: str = Query("/assets", alias="next", max_length=512),
    tenant_id: str = Query(default="default", max_length=64),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> RedirectResponse:
    provider = await _get_provider(db, tenant_id or "default")
    if provider is None or not _ready(provider):
        return _fail_redirect(request)
    state = secrets.token_urlsafe(32)
    service_url = _callback_url(request)
    await redis.set(
        f"{STATE_PREFIX}{state}",
        json.dumps(
            {
                "tenant_id": provider.tenant_id,
                "provider_id": provider.id,
                "service_url": service_url,
                "next": safe_next_url(next_url),
            }
        ),
        ex=STATE_TTL_SECONDS,
    )
    try:
        login_url = build_login_url(server_url=provider.server_url, service_url=f"{service_url}?state={state}")
    except ValueError as exc:
        log_redacted_exception(logger, "cas start failed", exc, allowlist=AUTH_PUBLIC_ERROR_CODES)
        return _fail_redirect(request)
    return RedirectResponse(url=login_url, status_code=status.HTTP_302_FOUND)


@router.get("/callback")
async def callback(
    request: Request,
    ticket: str | None = None,
    state: str | None = None,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> RedirectResponse:
    if await login_attempt_blocked(redis, request, method="cas"):
        return _fail_redirect(request)
    if not ticket or not state:
        return _fail_redirect(request)
    raw_state = await _consume(redis, f"{STATE_PREFIX}{state}")
    if not raw_state:
        return _fail_redirect(request)
    try:
        state_payload = json.loads(raw_state)
        tenant_id = str(state_payload["tenant_id"])
        provider = await _get_provider(db, tenant_id)
        if provider is None or provider.id != state_payload.get("provider_id"):
            return _fail_redirect(request)
        username = await cas_validator.validate(
            server_url=provider.server_url,
            service_url=str(state_payload["service_url"]) + f"?state={state}",
            ticket=ticket,
        )
        result = await db.execute(
            select(User).where(
                User.tenant_id == tenant_id,
                User.username == username,
                User.is_active.is_(True),
            )
        )
        user = result.scalar_one_or_none()
        if user is None:
            return _fail_redirect(request)
        review = await _enforce_login_acl(db, user, request)
        if review is not None:
            await _raise_or_bypass_login_review(db, user, review)
        next_path = safe_next_url(str(state_payload.get("next") or "/assets"))
        security_key = security_key_login_response(user)
        if security_key is not None:
            method = security_key.mfa_method
            issued_mfa = security_key.two_fa_token
        elif user.totp_enabled or getattr(user, "sms_mfa_enabled", False) or getattr(user, "email_mfa_enabled", False):
            method = "totp" if user.totp_enabled else "sms" if getattr(user, "sms_mfa_enabled", False) else "email"
            issued_mfa = create_mfa_token(
                {"sub": str(user.id), "username": user.username, "mfa_method": method}
            )
        else:
            method = ""
            issued_mfa = None
        if method and issued_mfa:
            ticket_payload = {
                "kind": "mfa",
                "mfa_method": method,
                "two_fa_token": issued_mfa,
                "next": next_path,
            }
        else:
            issued = await issue_login_tokens(db, user, request, "cas", redis)
            ticket_payload = {
                "kind": "tokens",
                "access_token": issued.access_token,
                "refresh_token": issued.refresh_token,
                "next": next_path,
            }
        frontend_ticket = secrets.token_urlsafe(32)
        await redis.set(f"{TICKET_PREFIX}{frontend_ticket}", json.dumps(ticket_payload), ex=TICKET_TTL_SECONDS)
    except Exception as exc:
        log_redacted_exception(logger, "cas callback failed", exc, allowlist=AUTH_PUBLIC_ERROR_CODES)
        return _fail_redirect(request)
    return RedirectResponse(
        url=f"{frontend_base_url()}/login?{urlencode({'ticket': frontend_ticket, 'provider': 'cas'})}",
        status_code=status.HTTP_302_FOUND,
    )


@router.post("/exchange", response_model=TokenResponse)
async def exchange(
    data: CasExchangeRequest,
    response: Response,
    redis: Redis = Depends(get_redis),
) -> TokenResponse:
    raw = await _consume(redis, f"{TICKET_PREFIX}{data.ticket}")
    if not raw:
        raise HTTPException(status_code=401, detail=CAS_LOGIN_FAIL)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=401, detail=CAS_LOGIN_FAIL) from None
    if payload.get("kind") == "mfa":
        return TokenResponse(
            requires_2fa=True,
            two_fa_token=str(payload.get("two_fa_token") or ""),
            mfa_method=str(payload.get("mfa_method") or "totp"),
        )
    if payload.get("kind") == "tokens":
        refresh_token = str(payload.get("refresh_token") or "")
        if refresh_token:
            set_refresh_cookie(response, refresh_token)
        return TokenResponse(
            access_token=str(payload.get("access_token") or ""),
            refresh_token=refresh_token,
        )
    raise HTTPException(status_code=401, detail=CAS_LOGIN_FAIL)


async def _get_provider(db: AsyncSession, tenant_id: str) -> CasProvider | None:
    result = await db.execute(select(CasProvider).where(CasProvider.tenant_id == tenant_id))
    return result.scalar_one_or_none()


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
