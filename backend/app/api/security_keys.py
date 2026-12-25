"""#t76-B 安全密钥：FIDO2 / WebAuthn 作为登录第二因子。

只保存 credential id 与 ES256 公钥。审计和响应都不含公钥、签名或 clientData。
"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import UTC, datetime
from typing import Any, Literal

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_der_public_key
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.api.auth import (
    _enforce_login_acl,
    _load_current_user,
    _raise_or_bypass_login_review,
    _send_email_mfa_code,
    _send_sms_mfa_code,
    issue_login_tokens,
)
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import (
    _coerce_timestamp as coerce_token_timestamp,
)
from app.core.deps import (
    current_login_user,
    forget_kept_login_session,
    get_redis,
    login_session_id,
    remember_current_login_session,
)
from app.core.exceptions import LOGIN_RATE_LIMITED_RESPONSES
from app.core.security import decode_token
from app.models.security_key import SecurityKeyCredential
from app.models.user import User
from app.rbac.permissions import require_permission_or_403
from app.schemas.auth import TokenResponse
from app.services.auth import AuthService
from app.services.email_mfa import consume_email_code
from app.services.http_public_error import CLIENT_PUBLIC_ERROR_CODES, client_public_error
from app.services.login_rate_limit import (
    LoginRateLimitUnavailableError,
    guard_json_login,
    mfa_attempt_username,
    note_username_failure,
    raise_for_login_rate_limit,
)
from app.services.login_sessions import (
    LoginSessionUnavailableError,
    consume_totp_replay,
    revoke_other_user_sessions,
)
from app.services.mfa_method import (
    SECURITY_KEY,
    mfa_token_for,
    other_mfa_configured,
    security_key_required,
)
from app.services.passkey_auth import (
    b64url_decode,
    b64url_encode,
    check_registration,
    verify_assertion,
)
from app.services.safe_exception import log_redacted_exception
from app.services.sms_mfa import consume_sms_code

router = APIRouter(prefix="/auth/security-keys", tags=["安全密钥"])
logger = logging.getLogger(__name__)
admin_router = APIRouter(prefix="/admin/users", tags=["安全密钥"])

VERIFY_FAIL = "验证失败"
REGISTER_FAIL = "登记失败"
ALREADY_REGISTERED = "这把安全密钥已登记"
LOGIN_FAIL = "无法登录"
SELF_CLEAR_FORBIDDEN = "不能清除自己的安全密钥"
CHALLENGE_TTL_SECONDS = 300
_AUDIT_DROPPED = {
    "public_key",
    "public_key_spki",
    "signature",
    "client_data",
    "client_data_json",
    "authenticator_data",
    "attestation",
    "attestation_object",
    "credential_id",
    "credential",
    "token",
    "two_fa_token",
    "step_up_token",
}


class CredentialDescriptor(BaseModel):
    id: str
    type: str = "public-key"


class SecurityKeyItem(BaseModel):
    id: int
    name: str
    created_at: datetime


class SecurityKeyListResponse(BaseModel):
    items: list[SecurityKeyItem]
    total: int


class StepUpOptionsRequest(BaseModel):
    purpose: Literal["register", "delete"]


class StepUpOptionsResponse(BaseModel):
    method: str
    challenge_id: str = ""
    challenge: str = ""
    rp_id: str = ""
    allow_credentials: list[CredentialDescriptor] = Field(default_factory=list)
    timeout_ms: int = 60_000
    user_verification: str = "discouraged"


class StepUpRequest(BaseModel):
    purpose: Literal["register", "delete"]
    code: str = ""
    challenge_id: str = ""
    credential_id: str = ""
    client_data_json: str = ""
    authenticator_data: str = ""
    signature: str = ""


class StepUpResponse(BaseModel):
    step_up_token: str


class RegisterOptionsRequest(BaseModel):
    step_up_token: str = Field(min_length=8, max_length=255)


class PubKeyCredParam(BaseModel):
    type: str = "public-key"
    alg: int = -7


class RegisterOptionsResponse(BaseModel):
    challenge_id: str
    challenge: str
    rp_id: str
    rp_name: str
    user_id: str
    user_name: str
    user_display_name: str
    exclude_credentials: list[CredentialDescriptor]
    authenticator_attachment: str = "cross-platform"
    resident_key: str = "discouraged"
    user_verification: str = "discouraged"
    attestation: str = "none"
    pub_key_cred_params: list[PubKeyCredParam] = Field(default_factory=lambda: [PubKeyCredParam()])
    timeout_ms: int = 60_000


class RegisterRequest(BaseModel):
    step_up_token: str = Field(min_length=8, max_length=255)
    name: str = Field(min_length=1, max_length=100)
    challenge_id: str = Field(min_length=8, max_length=255)
    credential_id: str = Field(min_length=8, max_length=512)
    client_data_json: str = Field(min_length=8, max_length=8192)
    authenticator_data: str = Field(min_length=8, max_length=8192)
    public_key_spki: str = Field(min_length=8, max_length=4096)


class DeleteRequest(BaseModel):
    step_up_token: str = Field(min_length=8, max_length=255)


class LoginOptionsRequest(BaseModel):
    two_fa_token: str = Field(min_length=8, max_length=4096)


class LoginOptionsResponse(BaseModel):
    challenge_id: str
    challenge: str
    rp_id: str
    allow_credentials: list[CredentialDescriptor]
    user_verification: str = "discouraged"
    timeout_ms: int = 60_000


class LoginAssertionRequest(BaseModel):
    two_fa_token: str = Field(min_length=8, max_length=4096)
    challenge_id: str = Field(min_length=8, max_length=255)
    credential_id: str = Field(min_length=8, max_length=512)
    client_data_json: str = Field(min_length=8, max_length=8192)
    authenticator_data: str = Field(min_length=8, max_length=8192)
    signature: str = Field(min_length=8, max_length=4096)


class AdminClearRequest(BaseModel):
    confirm: bool


class AdminClearResponse(BaseModel):
    cleared: int
    other_mfa_remaining: bool


def _require_admin(user: dict[str, Any]) -> None:
    require_permission_or_403(user, "security-keys:manage")


def _actor(user: dict[str, Any] | User, *, tenant_id: str | None = None) -> dict[str, Any]:
    if isinstance(user, User):
        return {
            "id": str(user.id),
            "username": user.username,
            "tenant_id": tenant_id or user.tenant_id or "default",
        }
    return {
        "id": str(user.get("id") or "anonymous"),
        "username": str(user.get("username") or ""),
        "tenant_id": str(tenant_id or user.get("tenant_id") or "default"),
    }


def _safe_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    for key, value in metadata.items():
        lowered = key.lower()
        if lowered in _AUDIT_DROPPED or any(
            part in lowered
            for part in ("public_key", "signature", "attestation", "client_data", "credential")
        ):
            continue
        if isinstance(value, (bytes, bytearray)):
            continue
        safe[key] = value
    return safe


def _bearer_access_session(request: Request) -> tuple[datetime | None, str | None]:
    header = request.headers.get("authorization") or ""
    scheme, _, credentials = header.partition(" ")
    if scheme.lower() != "bearer" or not credentials.strip():
        return None, None
    try:
        payload = decode_token(credentials.strip())
    except Exception:
        return None, None
    if payload.get("type") != "access":
        return None, None
    return coerce_token_timestamp(payload.get("iat")), login_session_id(payload)


async def _revoke_other_login_sessions(redis: Redis, account: User, request: Request) -> int | None:
    """登记成功后作废其它登录会话和 refresh，只保留当前这次会话。

    截止线写在 ``sessions_revoked_at``，不改 ``password_changed_at``。当前会话用
    访问令牌上的 ``sid``（没有则用 ``jti``）标识，同一秒的其它会话也会作废。
    同一次登录的 refresh 带同一个 ``sid``，刷新后仍属于这次会话。
    读不到当前访问令牌或会话 id 时不改截止线。Redis 写失败时仍然推进截止线，
    当前会话也要重新登录。返回保留的会话数；未撤销时返回 None。
    """

    issued_at, session_id = _bearer_access_session(request)
    if issued_at is None or not session_id:
        return None
    cutoff = datetime.fromtimestamp(int(datetime.now(UTC).timestamp()) + 1, UTC)
    account.sessions_revoked_at = cutoff
    try:
        await remember_current_login_session(
            redis,
            user_id=account.id,
            session_id=session_id,
            cutoff=cutoff,
        )
    except Exception:
        await _drop_keep_record(redis, account.id)
        return 0
    return 1


async def _drop_keep_record(redis: Redis, user_id: int) -> None:
    """保留记录写失败时尽力删掉旧记录。删不掉也继续推进截止线。"""

    try:
        await forget_kept_login_session(redis, user_id=user_id)
    except Exception:
        return


def _audit_reason(exc: BaseException, message: str) -> str:
    """审计 reason 只留白名单码；KeyError 等非 ValueError 仍用原来的固定码。"""

    log_redacted_exception(logger, message, exc, allowlist=CLIENT_PUBLIC_ERROR_CODES)
    if isinstance(exc, ValueError):
        return client_public_error(exc)
    return "PASSKEY_PAYLOAD_INVALID"


async def _audit(
    *,
    actor: dict[str, Any],
    event_type: str,
    action: str,
    resource_id: str,
    message: str,
    metadata: dict[str, Any],
    severity: AuditSeverity = AuditSeverity.low,
) -> None:
    await audit_service.create_event(
        AuditEventCreate(
            event_type=event_type,
            category=AuditCategory.auth,
            action=action,
            resource_type="security_key",
            resource_id=resource_id,
            severity=severity,
            message=message,
            metadata=_safe_metadata(metadata),
        ),
        actor,
    )


async def _consume(redis: Redis, key: str) -> str | None:
    value = await redis.get(key)
    if value is not None:
        await redis.delete(key)
    if isinstance(value, bytes):
        return value.decode()
    return value if isinstance(value, str) else None


async def _peek(redis: Redis, key: str) -> str | None:
    value = await redis.get(key)
    if isinstance(value, bytes):
        return value.decode()
    return value if isinstance(value, str) else None


def _safe_decode(value: str) -> bytes | None:
    try:
        return b64url_decode(value)
    except ValueError:
        return None


def _current_method(account: User) -> str:
    if security_key_required(account):
        return SECURITY_KEY
    if account.totp_enabled:
        return "totp"
    if account.sms_mfa_enabled:
        return "sms"
    if account.email_mfa_enabled:
        return "email"
    return "none"


async def _user_keys(db: AsyncSession, user_id: int) -> list[SecurityKeyCredential]:
    result = await db.execute(
        select(SecurityKeyCredential)
        .where(SecurityKeyCredential.user_id == user_id)
        .order_by(SecurityKeyCredential.id)
    )
    return list(result.scalars().all())


async def _sync_flag(db: AsyncSession, account: User) -> int:
    remaining = await db.scalar(
        select(func.count())
        .select_from(SecurityKeyCredential)
        .where(SecurityKeyCredential.user_id == account.id)
    )
    count = int(remaining or 0)
    account.security_key_mfa_enabled = count > 0
    return count


def _descriptors(rows: list[SecurityKeyCredential]) -> list[CredentialDescriptor]:
    return [CredentialDescriptor(id=b64url_encode(row.credential_id)) for row in rows]


async def _store_challenge(
    redis: Redis,
    kind: str,
    *,
    user_id: int,
    extra: dict[str, Any] | None = None,
) -> tuple[str, str]:
    challenge = secrets.token_bytes(32)
    challenge_id = secrets.token_urlsafe(24)
    payload: dict[str, Any] = {"challenge": b64url_encode(challenge), "user_id": user_id}
    if extra:
        payload.update(extra)
    await redis.set(
        f"security-key:{kind}:{challenge_id}",
        json.dumps(payload),
        ex=CHALLENGE_TTL_SECONDS,
    )
    return challenge_id, b64url_encode(challenge)


def _read_mfa_payload(token: str) -> dict[str, Any]:
    try:
        payload = decode_token(token)
    except Exception:
        raise HTTPException(status_code=401, detail=LOGIN_FAIL) from None
    if payload.get("type") != "mfa" or not payload.get("requires_2fa"):
        raise HTTPException(status_code=401, detail=LOGIN_FAIL)
    if str(payload.get("mfa_method") or "") != SECURITY_KEY:
        raise HTTPException(status_code=401, detail=LOGIN_FAIL)
    if not payload.get("jti") or not payload.get("sub"):
        raise HTTPException(status_code=401, detail=LOGIN_FAIL)
    return payload


def _es256_spki(encoded: str) -> bytes:
    public_key = b64url_decode(encoded)
    parsed = load_der_public_key(public_key)
    if not isinstance(parsed, ec.EllipticCurvePublicKey) or not isinstance(
        parsed.curve, ec.SECP256R1
    ):
        raise ValueError("PASSKEY_KEY_UNSUPPORTED")
    return public_key


async def _verify_owned_assertion(
    db: AsyncSession,
    redis: Redis,
    *,
    account: User,
    challenge_kind: str,
    challenge_id: str,
    credential_id: str,
    client_data_json: str,
    authenticator_data: str,
    signature: str,
) -> SecurityKeyCredential:
    raw = await _consume(redis, f"security-key:{challenge_kind}:{challenge_id}")
    if not raw:
        raise ValueError("PASSKEY_CHALLENGE_INVALID")
    payload = json.loads(raw)
    if int(payload["user_id"]) != account.id:
        raise ValueError("PASSKEY_CHALLENGE_INVALID")
    decoded_id = _safe_decode(credential_id)
    if decoded_id is None:
        raise ValueError("PASSKEY_PAYLOAD_INVALID")
    found = await db.execute(
        select(SecurityKeyCredential).where(
            SecurityKeyCredential.user_id == account.id,
            SecurityKeyCredential.credential_id == decoded_id,
        )
    )
    credential = found.scalar_one_or_none()
    if credential is None:
        raise ValueError("PASSKEY_CREDENTIAL_UNKNOWN")
    assertion = verify_assertion(
        public_key_spki=credential.public_key_spki,
        client_data_json=b64url_decode(client_data_json),
        authenticator_data=b64url_decode(authenticator_data),
        signature=b64url_decode(signature),
        challenge=b64url_decode(str(payload["challenge"])),
        origin=settings.WEBAUTHN_ORIGIN,
        rp_id=settings.WEBAUTHN_RP_ID,
        expected_type="webauthn.get",
        previous_sign_count=credential.sign_count,
    )
    credential.sign_count = assertion.sign_count
    return credential


async def _issue_step_up(redis: Redis, *, user_id: int, purpose: str) -> str:
    token = secrets.token_urlsafe(32)
    await redis.set(
        f"security-key:step-up:{token}",
        json.dumps({"user_id": user_id, "purpose": purpose}),
        ex=CHALLENGE_TTL_SECONDS,
    )
    return token


async def _peek_step_up(redis: Redis, token: str, *, user_id: int, purpose: str) -> None:
    raw = await _peek(redis, f"security-key:step-up:{token}")
    if not raw:
        raise HTTPException(
            status_code=400, detail=REGISTER_FAIL if purpose == "register" else VERIFY_FAIL
        )
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(
            status_code=400, detail=REGISTER_FAIL if purpose == "register" else VERIFY_FAIL
        ) from None
    if int(payload.get("user_id") or 0) != user_id or payload.get("purpose") != purpose:
        raise HTTPException(
            status_code=400, detail=REGISTER_FAIL if purpose == "register" else VERIFY_FAIL
        )


@router.get("/", response_model=SecurityKeyListResponse)
async def list_security_keys(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> SecurityKeyListResponse:
    rows = await _user_keys(db, int(user["id"]))
    items = [SecurityKeyItem(id=row.id, name=row.name, created_at=row.created_at) for row in rows]
    return SecurityKeyListResponse(items=items, total=len(items))


@router.post("/step-up/options", response_model=StepUpOptionsResponse)
async def step_up_options(
    data: StepUpOptionsRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_login_user),
) -> StepUpOptionsResponse:
    del data
    account = await _load_current_user(db, user)
    method = _current_method(account)
    if method != SECURITY_KEY:
        return StepUpOptionsResponse(method=method)
    rows = await _user_keys(db, account.id)
    if not rows:
        return StepUpOptionsResponse(method="none")
    challenge_id, challenge = await _store_challenge(redis, "step-up", user_id=account.id)
    return StepUpOptionsResponse(
        method=SECURITY_KEY,
        challenge_id=challenge_id,
        challenge=challenge,
        rp_id=settings.WEBAUTHN_RP_ID,
        allow_credentials=_descriptors(rows),
    )


@router.post("/step-up/send", status_code=status.HTTP_202_ACCEPTED)
async def step_up_send(
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_login_user),
) -> dict[str, str]:
    account = await _load_current_user(db, user)
    method = _current_method(account)
    if method == "sms":
        await _send_sms_mfa_code(db, redis, account)
        return {"status": "sent"}
    if method == "email":
        await _send_email_mfa_code(db, redis, account)
        return {"status": "sent"}
    raise HTTPException(status_code=400, detail=VERIFY_FAIL)


@router.post("/step-up", response_model=StepUpResponse)
async def step_up(
    data: StepUpRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_login_user),
) -> StepUpResponse:
    account = await _load_current_user(db, user)
    method = _current_method(account)
    if method == "none":
        if data.purpose != "register":
            raise HTTPException(status_code=400, detail=VERIFY_FAIL)
        token = await _issue_step_up(redis, user_id=account.id, purpose=data.purpose)
        return StepUpResponse(step_up_token=token)
    try:
        if method == "totp":
            if not await AuthService.verify_totp(db, account.id, data.code):
                raise ValueError("PASSKEY_STEP_UP_INVALID")
            # TOTP 全局防重放（C-8）：与登录 2FA 共用用户+验证码摘要标记。
            if not await consume_totp_replay(redis, user_id=account.id, code=data.code):
                raise ValueError("PASSKEY_STEP_UP_INVALID")
        elif method == "sms":
            if not await consume_sms_code(redis, user_id=account.id, code=data.code):
                raise ValueError("PASSKEY_STEP_UP_INVALID")
        elif method == "email":
            if not await consume_email_code(redis, user_id=account.id, code=data.code):
                raise ValueError("PASSKEY_STEP_UP_INVALID")
        elif method == SECURITY_KEY:
            await _verify_owned_assertion(
                db,
                redis,
                account=account,
                challenge_kind="step-up",
                challenge_id=data.challenge_id,
                credential_id=data.credential_id,
                client_data_json=data.client_data_json,
                authenticator_data=data.authenticator_data,
                signature=data.signature,
            )
            await db.commit()
        else:
            raise ValueError("PASSKEY_STEP_UP_INVALID")
    except LoginSessionUnavailableError:
        # TOTP 防重放 Redis 不可用：fail-closed，不放行 step-up，不泄露内部细节。
        raise HTTPException(status_code=400, detail=VERIFY_FAIL) from None
    except (ValueError, json.JSONDecodeError) as exc:
        await _audit(
            actor=_actor(account),
            event_type="security_key.step_up_failed",
            action="security_key.step_up",
            resource_id=str(account.id),
            message="安全密钥操作身份验证失败",
            metadata={
                "reason": _audit_reason(exc, "security key step-up failed"),
                "purpose": data.purpose,
            },
            severity=AuditSeverity.medium,
        )
        raise HTTPException(status_code=400, detail=VERIFY_FAIL) from None
    token = await _issue_step_up(redis, user_id=account.id, purpose=data.purpose)
    return StepUpResponse(step_up_token=token)


@router.post("/register/options", response_model=RegisterOptionsResponse)
async def register_options(
    data: RegisterOptionsRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_login_user),
) -> RegisterOptionsResponse:
    account = await _load_current_user(db, user)
    await _peek_step_up(redis, data.step_up_token, user_id=account.id, purpose="register")
    rows = await _user_keys(db, account.id)
    challenge_id, challenge = await _store_challenge(redis, "register", user_id=account.id)
    return RegisterOptionsResponse(
        challenge_id=challenge_id,
        challenge=challenge,
        rp_id=settings.WEBAUTHN_RP_ID,
        rp_name="JanusGate",
        user_id=b64url_encode(str(account.id).encode()),
        user_name=account.username,
        user_display_name=account.display_name or account.username,
        exclude_credentials=_descriptors(rows),
    )


@router.post("/register", response_model=SecurityKeyItem, status_code=status.HTTP_201_CREATED)
async def register_security_key(
    data: RegisterRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_login_user),
) -> SecurityKeyItem:
    account = await _load_current_user(db, user)
    await _peek_step_up(redis, data.step_up_token, user_id=account.id, purpose="register")
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail=REGISTER_FAIL)
    raw = await _consume(redis, f"security-key:register:{data.challenge_id}")
    if not raw:
        raise HTTPException(status_code=400, detail=REGISTER_FAIL)
    try:
        payload = json.loads(raw)
        if int(payload["user_id"]) != account.id:
            raise ValueError("PASSKEY_CHALLENGE_INVALID")
        sign_count = check_registration(
            client_data_json=b64url_decode(data.client_data_json),
            authenticator_data=b64url_decode(data.authenticator_data),
            challenge=b64url_decode(str(payload["challenge"])),
            origin=settings.WEBAUTHN_ORIGIN,
            rp_id=settings.WEBAUTHN_RP_ID,
        )
        credential_id = b64url_decode(data.credential_id)
        public_key = _es256_spki(data.public_key_spki)
    except (ValueError, json.JSONDecodeError, KeyError) as exc:
        reason = _audit_reason(exc, "security key register failed")
        await _audit(
            actor=_actor(account),
            event_type="security_key.register_failed",
            action="security_key.register",
            resource_id=str(account.id),
            message="安全密钥登记失败",
            metadata={"reason": reason},
            severity=AuditSeverity.medium,
        )
        raise HTTPException(status_code=400, detail=REGISTER_FAIL) from None
    existing = await db.execute(
        select(SecurityKeyCredential.id).where(SecurityKeyCredential.credential_id == credential_id)
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail=ALREADY_REGISTERED)
    row = SecurityKeyCredential(
        user_id=account.id,
        tenant_id=str(account.tenant_id or "default"),
        credential_id=credential_id,
        public_key_spki=public_key,
        sign_count=sign_count,
        name=name[:100],
        created_at=datetime.now(UTC),
    )
    db.add(row)
    account.security_key_mfa_enabled = True
    kept_sessions = await _revoke_other_login_sessions(redis, account, request)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if kept_sessions is not None:
            await forget_kept_login_session(redis, user_id=account.id)
        raise HTTPException(status_code=409, detail=ALREADY_REGISTERED) from None
    await db.refresh(row)
    if kept_sessions is not None:
        # 截止线已随 DB 提交生效；此处才清理该用户其它 login-session 键与租户索引成员，
        # 保留当前会话。提交失败不会走到这里。清理失败只记异常类名，不破坏登记成功语义。
        _, keep_sid = _bearer_access_session(request)
        if keep_sid:
            try:
                await revoke_other_user_sessions(
                    redis,
                    user_id=account.id,
                    tenant_id=str(account.tenant_id or "default"),
                    keep_sid=keep_sid,
                )
            except Exception as exc:
                logger.error(
                    "security key session cleanup failed (%s)", type(exc).__name__
                )
    await _consume(redis, f"security-key:step-up:{data.step_up_token}")
    await _audit(
        actor=_actor(account),
        event_type="security_key.registered",
        action="security_key.register",
        resource_id=str(row.id),
        message="已登记安全密钥",
        metadata={"name": row.name},
    )
    if kept_sessions is not None:
        await _audit(
            actor=_actor(account),
            event_type="security_key.sessions_revoked",
            action="security_key.revoke_sessions",
            resource_id=str(account.id),
            message="登记安全密钥后已撤销其它登录会话",
            metadata={"kept_sessions": kept_sessions},
            severity=AuditSeverity.medium,
        )
    return SecurityKeyItem(id=row.id, name=row.name, created_at=row.created_at)


@router.post("/{key_id}/delete", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(audit_reason, scope="function")])
async def delete_security_key(
    key_id: int,
    data: DeleteRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_login_user),
) -> None:
    account = await _load_current_user(db, user, for_update=True)
    await _peek_step_up(redis, data.step_up_token, user_id=account.id, purpose="delete")
    result = await db.execute(
        select(SecurityKeyCredential).where(
            SecurityKeyCredential.id == key_id,
            SecurityKeyCredential.user_id == account.id,
        )
    )
    row = result.scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail=VERIFY_FAIL)
    key_name = row.name
    await db.delete(row)
    await db.flush()
    remaining = await _sync_flag(db, account)
    await db.commit()
    await _consume(redis, f"security-key:step-up:{data.step_up_token}")
    await _audit(
        actor=_actor(account),
        event_type="security_key.deleted",
        action="security_key.delete",
        resource_id=str(key_id),
        message="已删除安全密钥",
        metadata={"name": key_name, "remaining": remaining},
    )


@router.post("/login/options", response_model=LoginOptionsResponse)
async def login_options(
    data: LoginOptionsRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> LoginOptionsResponse:
    payload = _read_mfa_payload(data.two_fa_token)
    jti = str(payload["jti"])
    if await redis.get(f"mfa:challenge:consumed:{jti}"):
        raise HTTPException(status_code=401, detail=LOGIN_FAIL)
    user_id = int(payload["sub"])
    result = await db.execute(select(User).where(User.id == user_id))
    account = result.scalar_one_or_none()
    rows = await _user_keys(db, user_id) if account is not None and account.is_active else []
    if account is None or not account.is_active or not rows:
        raise HTTPException(status_code=401, detail=LOGIN_FAIL)
    challenge_id, challenge = await _store_challenge(
        redis, "login", user_id=account.id, extra={"jti": jti}
    )
    return LoginOptionsResponse(
        challenge_id=challenge_id,
        challenge=challenge,
        rp_id=settings.WEBAUTHN_RP_ID,
        allow_credentials=_descriptors(rows),
    )


@router.post("/login", response_model=TokenResponse, responses=LOGIN_RATE_LIMITED_RESPONSES)
async def login_security_key(
    data: LoginAssertionRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> TokenResponse:
    attempted = mfa_attempt_username(data.two_fa_token)
    await guard_json_login(redis, request, method="security_key", username=attempted)
    payload = _read_mfa_payload(data.two_fa_token)
    jti = str(payload["jti"])
    if await redis.get(f"mfa:challenge:consumed:{jti}"):
        await _count_security_key_failure(redis, attempted)
        raise HTTPException(status_code=401, detail=LOGIN_FAIL)
    user_id = int(payload["sub"])
    result = await db.execute(select(User).where(User.id == user_id))
    account = result.scalar_one_or_none()
    if account is None or not account.is_active:
        await _audit(
            actor={"id": "anonymous", "username": "", "tenant_id": "default"},
            event_type="security_key.mfa_failed",
            action="security_key.login",
            resource_id=str(user_id),
            message="安全密钥二次验证失败",
            metadata={"reason": "USER_UNAVAILABLE"},
            severity=AuditSeverity.medium,
        )
        await _count_security_key_failure(redis, attempted)
        raise HTTPException(status_code=401, detail=LOGIN_FAIL)
    try:
        credential = await _verify_owned_assertion(
            db,
            redis,
            account=account,
            challenge_kind="login",
            challenge_id=data.challenge_id,
            credential_id=data.credential_id,
            client_data_json=data.client_data_json,
            authenticator_data=data.authenticator_data,
            signature=data.signature,
        )
    except (ValueError, json.JSONDecodeError, KeyError) as exc:
        reason = _audit_reason(exc, "security key login failed")
        await _audit(
            actor=_actor(account),
            event_type="security_key.mfa_failed",
            action="security_key.login",
            resource_id=str(account.id),
            message="安全密钥二次验证失败",
            metadata={"reason": reason},
            severity=AuditSeverity.medium,
        )
        await _count_security_key_failure(redis, attempted or str(account.username))
        raise HTTPException(status_code=401, detail=LOGIN_FAIL) from None
    consumed = await redis.set(
        f"mfa:challenge:consumed:{jti}", "1", ex=CHALLENGE_TTL_SECONDS, nx=True
    )
    if not consumed:
        await _count_security_key_failure(redis, attempted or str(account.username))
        raise HTTPException(status_code=401, detail=LOGIN_FAIL)
    await db.commit()
    review = await _enforce_login_acl(db, account, request)
    if review is not None:
        await _raise_or_bypass_login_review(db, account, review)
    await _audit(
        actor=_actor(account),
        event_type="security_key.mfa_succeeded",
        action="security_key.login",
        resource_id=str(credential.id),
        message="安全密钥二次验证成功",
        metadata={"key_id": credential.id},
    )
    return await issue_login_tokens(
        db, account, request, "security_key", redis, response=response, extra={"2fa_verified": True}
    )


@admin_router.post("/{user_id}/security-keys/clear", response_model=AdminClearResponse, dependencies=[Depends(audit_reason, scope="function")])
async def admin_clear_security_keys(
    user_id: int,
    data: AdminClearRequest,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> AdminClearResponse:
    """管理员清除他人的全部安全密钥。不能清除自己的。不返回公钥。"""

    _require_admin(user)
    if not data.confirm:
        raise HTTPException(status_code=400, detail="需要确认")
    if int(user["id"]) == user_id:
        raise HTTPException(status_code=403, detail=SELF_CLEAR_FORBIDDEN)
    tenant_id = str(user.get("tenant_id") or "default")
    result = await db.execute(select(User).where(User.id == user_id))
    account = result.scalar_one_or_none()
    if account is None or str(account.tenant_id or "default") != tenant_id:
        raise HTTPException(status_code=404, detail="用户不存在")
    rows = await _user_keys(db, account.id)
    for row in rows:
        await db.delete(row)
    account.security_key_mfa_enabled = False
    await db.commit()
    remaining_other = other_mfa_configured(account)
    await _audit(
        actor=_actor(user, tenant_id=tenant_id),
        event_type="security_key.admin_cleared",
        action="security_key.admin_clear",
        resource_id=str(account.id),
        message="管理员已清除安全密钥",
        metadata={
            "target_user_id": account.id,
            "cleared": len(rows),
            "other_mfa_remaining": remaining_other,
        },
        severity=AuditSeverity.medium,
    )
    return AdminClearResponse(cleared=len(rows), other_mfa_remaining=remaining_other)


async def _count_security_key_failure(redis: Redis, username: str | None) -> None:
    if not username:
        return
    try:
        await note_username_failure(redis, username)
    except LoginRateLimitUnavailableError as exc:
        raise_for_login_rate_limit(exc)


def security_key_login_response(account: User) -> TokenResponse | None:
    """已登记安全密钥时返回第二步挑战；否则返回 None，调用方走原有 MFA。"""

    if not security_key_required(account):
        return None
    return TokenResponse(
        requires_2fa=True,
        mfa_method=SECURITY_KEY,
        two_fa_token=mfa_token_for(account, SECURITY_KEY),
    )
