"""#t76 通行密钥登记与登录。只保存公钥，挑战码一次性消费。"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.auth import issue_login_tokens
from app.api.resource_changes import commit_change
from app.api.security_keys import security_key_login_response
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, get_redis
from app.core.exceptions import LOGIN_RATE_LIMITED_RESPONSES
from app.core.security import create_mfa_token
from app.models.passkey import PasskeyCredential
from app.models.user import User
from app.schemas.auth import TokenResponse
from app.services.http_public_error import logged_client_error
from app.services.login_rate_limit import guard_json_login
from app.services.passkey_auth import (
    b64url_decode,
    b64url_encode,
    check_registration,
    verify_assertion,
)

router = APIRouter(prefix="/auth/passkeys", tags=["通行密钥"])
logger = logging.getLogger(__name__)
PASSKEY_FAIL = "无法登录"
CHALLENGE_TTL_SECONDS = 300


class PasskeyOptionsResponse(BaseModel):
    challenge_id: str
    challenge: str
    rp_id: str


class PasskeyRegisterRequest(BaseModel):
    challenge_id: str = Field(min_length=8, max_length=255)
    credential_id: str = Field(min_length=8, max_length=512)
    client_data_json: str
    authenticator_data: str
    public_key_spki: str
    name: str = Field(default="通行密钥", max_length=100)


class PasskeyLoginOptionsRequest(BaseModel):
    tenant_id: str = Field(default="default", min_length=1, max_length=64)
    username: str = Field(min_length=1, max_length=30)


class PasskeyLoginRequest(BaseModel):
    challenge_id: str = Field(min_length=8, max_length=255)
    credential_id: str = Field(min_length=8, max_length=512)
    client_data_json: str
    authenticator_data: str
    signature: str


class PasskeyItem(BaseModel):
    created_at: datetime | None = None
    id: int
    name: str


class PasskeyListResponse(BaseModel):
    items: list[PasskeyItem]
    total: int


@router.get("/", response_model=PasskeyListResponse)
async def list_passkeys(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> PasskeyListResponse:
    result = await db.execute(
        select(PasskeyCredential)
        .where(PasskeyCredential.user_id == int(user["id"]),
               PasskeyCredential.tenant_id == str(user["tenant_id"]))
        .order_by(PasskeyCredential.id)
    )
    items = [PasskeyItem(id=row.id, name=row.name, created_at=row.created_at) for row in result.scalars().all()]
    return PasskeyListResponse(items=items, total=len(items))


@router.delete("/{key_id}", status_code=204, dependencies=[Depends(audit_reason, scope="function")])
async def remove_passkey(
    key_id: int, db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> None:
    key = await db.scalar(select(PasskeyCredential).where(
        PasskeyCredential.id == key_id, PasskeyCredential.user_id == int(user["id"]),
        PasskeyCredential.tenant_id == str(user["tenant_id"]),
    ).with_for_update())
    if key is None:
        raise HTTPException(404, "PASSKEY_NOT_FOUND")
    await db.delete(key)
    await commit_change(db, user, "passkey", key_id, "delete")


@router.post("/register/options", response_model=PasskeyOptionsResponse)
async def register_options(
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_login_user),
) -> PasskeyOptionsResponse:
    challenge = secrets.token_bytes(32)
    challenge_id = secrets.token_urlsafe(24)
    await redis.set(
        f"passkey:register:{challenge_id}",
        json.dumps({"challenge": b64url_encode(challenge), "user_id": int(user["id"])}),
        ex=CHALLENGE_TTL_SECONDS,
    )
    return PasskeyOptionsResponse(
        challenge_id=challenge_id, challenge=b64url_encode(challenge), rp_id=settings.WEBAUTHN_RP_ID
    )


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register_passkey(
    data: PasskeyRegisterRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_login_user),
) -> PasskeyItem:
    raw = await _consume(redis, f"passkey:register:{data.challenge_id}")
    if not raw:
        raise HTTPException(status_code=400, detail="PASSKEY_CHALLENGE_INVALID")
    payload = json.loads(raw)
    if int(payload["user_id"]) != int(user["id"]):
        raise HTTPException(status_code=400, detail="PASSKEY_CHALLENGE_INVALID")
    try:
        sign_count = check_registration(
            client_data_json=b64url_decode(data.client_data_json),
            authenticator_data=b64url_decode(data.authenticator_data),
            challenge=b64url_decode(str(payload["challenge"])),
            origin=settings.WEBAUTHN_ORIGIN,
            rp_id=settings.WEBAUTHN_RP_ID,
        )
        credential_id = b64url_decode(data.credential_id)
        public_key = b64url_decode(data.public_key_spki)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=logged_client_error(logger, "passkey register rejected", exc)
        ) from exc
    existing = await db.execute(
        select(PasskeyCredential).where(PasskeyCredential.credential_id == credential_id)
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="PASSKEY_ALREADY_REGISTERED")
    account = await db.get(User, int(user["id"]))
    if account is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    row = PasskeyCredential(
        user_id=account.id,
        tenant_id=str(account.tenant_id or "default"),
        credential_id=credential_id,
        public_key_spki=public_key,
        sign_count=sign_count,
        name=data.name.strip() or "通行密钥",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return PasskeyItem(id=row.id, name=row.name, created_at=row.created_at)


@router.post(
    "/login/options",
    response_model=PasskeyOptionsResponse,
    responses=LOGIN_RATE_LIMITED_RESPONSES,
)
async def login_options(
    data: PasskeyLoginOptionsRequest,
    request: Request,
    redis: Redis = Depends(get_redis),
) -> PasskeyOptionsResponse:
    """无论用户是否存在都签发挑战，避免用响应区分账号。"""

    await guard_json_login(redis, request, method="passkey", username=None)
    challenge = secrets.token_bytes(32)
    challenge_id = secrets.token_urlsafe(24)
    await redis.set(
        f"passkey:login:{challenge_id}",
        json.dumps({"challenge": b64url_encode(challenge), "username": data.username, "tenant_id": data.tenant_id}),
        ex=CHALLENGE_TTL_SECONDS,
    )
    return PasskeyOptionsResponse(
        challenge_id=challenge_id, challenge=b64url_encode(challenge), rp_id=settings.WEBAUTHN_RP_ID
    )


@router.post("/login", response_model=TokenResponse, responses=LOGIN_RATE_LIMITED_RESPONSES)
async def login_passkey(
    data: PasskeyLoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> TokenResponse:
    await guard_json_login(redis, request, method="passkey", username=None)
    raw = await _consume(redis, f"passkey:login:{data.challenge_id}")
    if not raw:
        raise HTTPException(status_code=401, detail=PASSKEY_FAIL)
    payload = json.loads(raw)
    result = await db.execute(
        select(User)
        .where(User.username == str(payload["username"]), User.tenant_id == payload.get("tenant_id", "default"))
        .where(User.is_active.is_(True))
    )
    account = result.scalar_one_or_none()
    credential_id = _safe_decode(data.credential_id)
    credential = None
    if account is not None and credential_id is not None:
        found = await db.execute(
            select(PasskeyCredential).where(
                PasskeyCredential.user_id == account.id,
                PasskeyCredential.tenant_id == str(account.tenant_id or "default"),
                PasskeyCredential.credential_id == credential_id,
            )
        )
        credential = found.scalar_one_or_none()
    if account is None or credential is None:
        raise HTTPException(status_code=401, detail=PASSKEY_FAIL)
    try:
        assertion = verify_assertion(
            public_key_spki=credential.public_key_spki,
            client_data_json=b64url_decode(data.client_data_json),
            authenticator_data=b64url_decode(data.authenticator_data),
            signature=b64url_decode(data.signature),
            challenge=b64url_decode(str(payload["challenge"])),
            origin=settings.WEBAUTHN_ORIGIN,
            rp_id=settings.WEBAUTHN_RP_ID,
            expected_type="webauthn.get",
            previous_sign_count=credential.sign_count,
        )
    except ValueError:
        raise HTTPException(status_code=401, detail=PASSKEY_FAIL) from None
    credential.sign_count = assertion.sign_count
    await db.commit()
    security_key = security_key_login_response(account)
    if security_key is not None:
        return security_key
    if account.totp_enabled or account.sms_mfa_enabled or account.email_mfa_enabled:
        method = "totp" if account.totp_enabled else "sms" if account.sms_mfa_enabled else "email"
        return TokenResponse(
            requires_2fa=True,
            mfa_method=method,
            two_fa_token=create_mfa_token(
                {"sub": str(account.id), "username": account.username, "mfa_method": method}
            ),
        )
    return await issue_login_tokens(db, account, request, "passkey", redis, response=response)


async def _consume(redis: Redis, key: str) -> str | None:
    value = await redis.get(key)
    if value is not None:
        await redis.delete(key)
    if isinstance(value, bytes):
        return value.decode()
    return value if isinstance(value, str) else None


def _safe_decode(value: str) -> bytes | None:
    try:
        return b64url_decode(value)
    except ValueError:
        return None
