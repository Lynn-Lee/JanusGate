"""#t76 SAML2 登录。断言验签后只绑定已有用户名。"""

from __future__ import annotations

import base64
import json
import logging
import secrets
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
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
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.core.security import create_mfa_token
from app.models.saml import SamlProvider
from app.models.user import User
from app.rbac.permissions import require_permission_or_403
from app.schemas.auth import TokenResponse
from app.schemas.cas import CasExchangeRequest, CasLoginOptionResponse
from app.services.auth_public_error import AUTH_PUBLIC_ERROR_CODES, auth_public_error
from app.services.login_rate_limit import login_attempt_blocked
from app.services.oidc import frontend_base_url, safe_next_url
from app.services.safe_exception import log_redacted_exception
from app.services.saml_auth import (
    build_redirect_url,
    parse_verified_assertion,
    validate_idp_certificate,
    validate_sso_url,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth/saml", tags=["SAML2"])
SAML_LOGIN_FAIL = "无法登录"
STATE_PREFIX = "saml:state:"
TICKET_PREFIX = "saml:ticket:"
STATE_TTL_SECONDS = 600
TICKET_TTL_SECONDS = 120


class SamlSettingsResponse(BaseModel):
    enabled: bool = False
    display_name: str = ""
    sso_url: str = ""
    idp_entity_id: str = ""
    certificate_configured: bool = False
    acs_url: str = ""


class SamlSettingsUpdate(BaseModel):
    enabled: bool = False
    display_name: str = Field(default="", max_length=100)
    sso_url: str = Field(default="", max_length=512)
    idp_entity_id: str | None = Field(default=None, max_length=512)
    certificate_pem: str | None = None


def _require_admin(user: dict[str, Any]) -> None:
    require_permission_or_403(user, "auth-providers:manage")


def _acs_url(request: Request) -> str:
    return f"{str(request.base_url).rstrip('/')}/api/v1/auth/saml/acs"


def _response(provider: SamlProvider | None, request: Request) -> SamlSettingsResponse:
    if provider is None:
        return SamlSettingsResponse(acs_url=_acs_url(request))
    return SamlSettingsResponse(
        enabled=bool(provider.enabled),
        display_name=provider.display_name or "",
        sso_url=provider.sso_url or "",
        idp_entity_id=provider.idp_entity_id or "",
        certificate_configured=bool((provider.certificate_pem or "").strip()),
        acs_url=_acs_url(request),
    )


def _ready(provider: SamlProvider | None) -> bool:
    return bool(
        provider
        and provider.enabled
        and provider.idp_entity_id
        and (provider.display_name or "").strip()
        and (provider.sso_url or "").startswith("https://")
        and "BEGIN CERTIFICATE" in (provider.certificate_pem or "")
    )


def _fail_redirect() -> RedirectResponse:
    return RedirectResponse(
        url=f"{frontend_base_url()}/login?error={quote(SAML_LOGIN_FAIL)}",
        status_code=status.HTTP_302_FOUND,
    )


@router.get("/settings", response_model=SamlSettingsResponse)
async def get_saml_settings(
    request: Request,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> SamlSettingsResponse:
    _require_admin(user)
    return _response(await _get_provider(db, user_tenant(user)), request)


@router.put("/settings", response_model=SamlSettingsResponse)
async def update_saml_settings(
    data: SamlSettingsUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> SamlSettingsResponse:
    _require_admin(user)
    tenant_id = user_tenant(user)
    try:
        sso_url = validate_sso_url(data.sso_url) if data.sso_url.strip() else ""
    except ValueError as exc:
        log_redacted_exception(logger, "saml settings rejected", exc, allowlist=AUTH_PUBLIC_ERROR_CODES)
        raise HTTPException(status_code=400, detail=auth_public_error(exc)) from exc
    provider = await _get_provider(db, tenant_id)
    if provider is None:
        provider = SamlProvider(id=secrets.token_hex(16), tenant_id=tenant_id)
        db.add(provider)
    if data.certificate_pem is not None and data.certificate_pem.strip():
        try:
            provider.certificate_pem = validate_idp_certificate(data.certificate_pem)
        except ValueError as exc:
            log_redacted_exception(
                logger, "saml certificate rejected", exc, allowlist=AUTH_PUBLIC_ERROR_CODES
            )
            raise HTTPException(status_code=400, detail=auth_public_error(exc)) from exc
    if data.idp_entity_id is not None:
        provider.idp_entity_id = data.idp_entity_id.strip()
    if data.enabled and (
        not sso_url or not data.display_name.strip() or not provider.certificate_pem
        or not provider.idp_entity_id
    ):
        raise HTTPException(status_code=400, detail="SAML_CONFIGURATION_INCOMPLETE")
    provider.enabled = data.enabled
    provider.display_name = data.display_name.strip()
    provider.sso_url = sso_url
    await db.commit()
    await db.refresh(provider)
    return _response(provider, request)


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
        return _fail_redirect()
    request_id = f"_{secrets.token_hex(16)}"
    relay_state = secrets.token_urlsafe(32)
    acs_url = _acs_url(request)
    await redis.set(
        f"{STATE_PREFIX}{relay_state}",
        json.dumps(
            {
                "tenant_id": provider.tenant_id,
                "provider_id": provider.id,
                "request_id": request_id,
                "acs_url": acs_url,
                "next": safe_next_url(next_url),
            }
        ),
        ex=STATE_TTL_SECONDS,
    )
    try:
        url = build_redirect_url(
            sso_url=provider.sso_url,
            request_id=request_id,
            acs_url=acs_url,
            issuer=settings.SAML_SP_ENTITY_ID,
            relay_state=relay_state,
        )
    except ValueError as exc:
        log_redacted_exception(logger, "saml start failed", exc, allowlist=AUTH_PUBLIC_ERROR_CODES)
        return _fail_redirect()
    return RedirectResponse(url=url, status_code=status.HTTP_302_FOUND)


@router.post("/acs")
async def acs(
    request: Request,
    saml_response: str = Form(alias="SAMLResponse"),
    relay_state: str = Form(alias="RelayState"),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> RedirectResponse:
    if await login_attempt_blocked(redis, request, method="saml"):
        return _fail_redirect()
    try:
        raw_state = await _consume(redis, f"{STATE_PREFIX}{relay_state}")
        if not raw_state:
            return _fail_redirect()
        state_payload = json.loads(raw_state)
        provider = await _get_provider(db, str(state_payload["tenant_id"]))
        if provider is None or not provider.enabled or provider.id != state_payload.get("provider_id"):
            return _fail_redirect()
        xml_bytes = base64.b64decode(saml_response, validate=True)
        assertion = parse_verified_assertion(
            xml_bytes=xml_bytes,
            certificate_pem=provider.certificate_pem,
            expected_issuer=provider.idp_entity_id,
            expected_request_id=str(state_payload["request_id"]),
            audience=settings.SAML_SP_ENTITY_ID,
            recipient=str(state_payload["acs_url"]),
        )
        if not await redis.set(
            f"saml:assertion:{provider.id}:{assertion.assertion_id}", "1",
            nx=True, ex=assertion.ttl_seconds,
        ):
            return _fail_redirect()
        result = await db.execute(
            select(User).where(
                User.tenant_id == provider.tenant_id,
                User.username == assertion.username,
                User.is_active.is_(True),
            )
        )
        user = result.scalar_one_or_none()
        if user is None:
            return _fail_redirect()
        review = await _enforce_login_acl(db, user, request)
        if review is not None:
            await _raise_or_bypass_login_review(db, user, review)
        next_path = safe_next_url(str(state_payload.get("next") or "/assets"))
        security_key = security_key_login_response(user)
        if security_key is not None:
            method = security_key.mfa_method
            issued_mfa = security_key.two_fa_token
        elif user.totp_enabled or user.sms_mfa_enabled or user.email_mfa_enabled:
            method = "totp" if user.totp_enabled else "sms" if user.sms_mfa_enabled else "email"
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
            issued = await issue_login_tokens(db, user, request, "saml", redis)
            ticket_payload = {
                "kind": "tokens",
                "access_token": issued.access_token,
                "refresh_token": issued.refresh_token,
                "next": next_path,
            }
        ticket = secrets.token_urlsafe(32)
        await redis.set(f"{TICKET_PREFIX}{ticket}", json.dumps(ticket_payload), ex=TICKET_TTL_SECONDS)
    except Exception as exc:
        log_redacted_exception(logger, "saml acs failed", exc, allowlist=AUTH_PUBLIC_ERROR_CODES)
        return _fail_redirect()
    return RedirectResponse(
        url=f"{frontend_base_url()}/login?{urlencode({'ticket': ticket, 'provider': 'saml'})}",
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
        raise HTTPException(status_code=401, detail=SAML_LOGIN_FAIL)
    payload = json.loads(raw)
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
    raise HTTPException(status_code=401, detail=SAML_LOGIN_FAIL)


def user_tenant(user: dict[str, Any]) -> str:
    from app.tenancy.scope import actor_scope_from_user

    return actor_scope_from_user(user).tenant_id


async def _get_provider(db: AsyncSession, tenant_id: str) -> SamlProvider | None:
    result = await db.execute(select(SamlProvider).where(SamlProvider.tenant_id == tenant_id))
    return result.scalar_one_or_none()


async def _consume(redis: Redis, key: str) -> str | None:
    value = await redis.getdel(key)
    if isinstance(value, bytes):
        return value.decode()
    if isinstance(value, str):
        return value
    return None
