"""认证 API 路由。"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Request, status
from redis.asyncio import Redis
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import (
    _token_sid,
    current_user,
    get_redis,
    login_session_id,
    password_change_rejects_issued_token,
    session_revocation_rejects_issued_token,
)
from app.core.exceptions import LOGIN_RATE_LIMITED_RESPONSES
from app.core.security import (
    bind_login_session,
    create_access_token,
    create_mfa_token,
    create_refresh_token,
    decode_token,
    decrypt_field,
)
from app.models.radius import RadiusProvider
from app.models.tenancy import DEFAULT_TENANT_TIMEZONE, Tenant
from app.models.user import User
from app.rbac.repository import ensure_default_user_binding, ensure_superuser_binding
from app.rbac.resolver import RbacResolver
from app.schemas.auth import (
    ChangePasswordRequest,
    CreateApiKeyRequest,
    EmailMfaCodeRequest,
    Login2FARequest,
    LoginRequest,
    TokenResponse,
    TwoFASetupResponse,
    TwoFAVerifyRequest,
    UserDirectoryItem,
    UserDirectoryListResponse,
    UserMeResponse,
)
from app.services.auth import AuthService
from app.services.auth_type_norm import normalized_auth_type
from app.services.email_mfa import (
    EmailMfaSender,
    HttpsEmailGatewaySender,
    consume_email_code,
    issue_email_code,
)
from app.services.http_public_error import CLIENT_PUBLIC_ERROR_CODES, client_public_error
from app.services.ldap_auth import ExternalIdentity, LdapAuthenticator
from app.services.ldap_provisioning import (
    LDAP_AUTH_TYPE,
    audit_ldap_login_denied,
    resolve_or_provision_ldap_user,
)
from app.services.login_rate_limit import (
    guard_json_login,
    mfa_attempt_method,
    mfa_attempt_username,
    record_username_failure_or_reject,
)
from app.services.login_sessions import (
    LoginSessionUnavailableError,
    client_ip,
    client_user_agent,
    read_token_block_flags,
    record_login_failed,
    record_login_succeeded,
    record_logout,
    refresh_login_session,
    register_login_session,
    revoke_login_sid,
)
from app.services.mfa_method import SECURITY_KEY, mfa_token_for, security_key_required
from app.services.radius_auth import RadiusAuthenticator
from app.services.safe_exception import log_redacted_exception
from app.services.sms_mfa import (
    HttpsSmsGatewaySender,
    SmsMfaSender,
    consume_sms_code,
    issue_sms_code,
)
from app.services.user_groups import resolve_enabled_group_ids
from app.tenancy.scope import ActorScope, actor_scope_from_user, scoped_select

router = APIRouter(prefix="/auth", tags=["认证"])
users_router = APIRouter(tags=["用户"])
logger = logging.getLogger(__name__)

MVP_CONSOLE_PERMISSIONS = ("assets:read", "sessions:connect")
ADMIN_CONSOLE_PERMISSIONS = (
    "admin",
    "assets:read",
    "assets:write",
    "assets:test",
    "audit:read",
    "audit:write",
    "sessions:connect",
    "workflow:approve",
    "workflow:audit",
    "workflow:admin",
)

ldap_authenticator: LdapAuthenticator | None = None
radius_authenticator: RadiusAuthenticator = RadiusAuthenticator()
email_mfa_sender: EmailMfaSender = HttpsEmailGatewaySender()
sms_mfa_sender: SmsMfaSender = HttpsSmsGatewaySender()


@router.post("/login", response_model=TokenResponse, responses=LOGIN_RATE_LIMITED_RESPONSES)
async def login(
    data: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> TokenResponse:
    await guard_json_login(redis, request, method="password", username=data.username)
    try:
        return await _login_with_password(data, request, db, redis)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            await record_username_failure_or_reject(redis, data.username)
            await record_login_failed(
                username=data.username,
                method="password",
                ip=client_ip(request),
                tenant_id=await _tenant_id_for_username(db, data.username),
            )
        raise


async def _login_with_password(
    data: LoginRequest,
    request: Request,
    db: AsyncSession,
    redis: Redis,
) -> TokenResponse:
    user = await AuthService.authenticate(db, data.username, data.password)
    if user is None and settings.LDAP_ENABLED:
        user = await _ldap_login_user(db, data.username, data.password)
    if user is None:
        user = await _authenticate_radius_user(db, data.username, data.password)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")

    review = await _enforce_login_acl(db, user, request)
    if review is not None:
        await _raise_or_bypass_login_review(db, user, review)
    if security_key_required(user):
        return TokenResponse(
            requires_2fa=True,
            two_fa_token=mfa_token_for(user, SECURITY_KEY),
            mfa_method=SECURITY_KEY,
        )
    if user.totp_enabled:
        return TokenResponse(
            requires_2fa=True,
            two_fa_token=create_mfa_token(
                {"sub": str(user.id), "username": user.username, "mfa_method": "totp"}
            ),
            mfa_method="totp",
        )
    if getattr(user, "sms_mfa_enabled", False):
        async with _login_redis() as redis:
            await _send_sms_mfa_code(db, redis, user)
        return TokenResponse(
            requires_2fa=True,
            two_fa_token=create_mfa_token(
                {"sub": str(user.id), "username": user.username, "mfa_method": "sms"}
            ),
            mfa_method="sms",
        )
    if getattr(user, "email_mfa_enabled", False):
        async with _login_redis() as redis:
            await _send_email_mfa_code(db, redis, user)
        return TokenResponse(
            requires_2fa=True,
            two_fa_token=create_mfa_token(
                {"sub": str(user.id), "username": user.username, "mfa_method": "email"}
            ),
            mfa_method="email",
        )

    return await issue_login_tokens(db, user, request, "password", redis)


async def _tenant_id_for_username(db: AsyncSession, username: str) -> str:
    """失败审计落到已有用户的租户。查不到或查询失败时用 default，不改变 401 响应。"""

    try:
        result = await db.execute(select(User.tenant_id).where(User.username == username))
        tenant = result.scalar_one_or_none()
    except Exception:
        return "default"
    if not tenant:
        return "default"
    return str(tenant)


async def _authenticate_ldap(username: str, password: str) -> ExternalIdentity | None:
    global ldap_authenticator
    try:
        if ldap_authenticator is None:
            ldap_authenticator = LdapAuthenticator(
                url=settings.LDAP_URL,
                bind_dn=settings.LDAP_BIND_DN,
                bind_password=settings.LDAP_BIND_PASSWORD,
                base_dn=settings.LDAP_BASE_DN,
                user_filter=settings.LDAP_USER_FILTER,
                timeout_seconds=settings.LDAP_TIMEOUT_SECONDS,
            )
        return await ldap_authenticator.authenticate_async(username, password)
    except Exception:
        return None


@asynccontextmanager
async def _login_redis() -> AsyncIterator[Redis]:
    """只在邮件验证码路径打开 Redis，避免普通登录依赖连接。"""

    agen = get_redis()
    redis = await anext(agen)
    try:
        yield redis
    finally:
        await agen.aclose()


async def _send_sms_mfa_code(db: AsyncSession, redis: Redis, user: User) -> None:
    """签发一次性短信验证码。投递失败时不留下可用摘要，也不写入验证码。"""

    phone = (user.phone or "").strip()
    if not phone:
        raise HTTPException(status_code=400, detail="SMS_MFA_PHONE_MISSING")
    code = await issue_sms_code(redis, user_id=user.id)
    try:
        await sms_mfa_sender.send_code(
            db=db,
            tenant_id=str(user.tenant_id or "default"),
            phone=phone,
            code=code,
        )
    except Exception as exc:
        await redis.delete(f"mfa:sms:{user.id}")
        raise HTTPException(status_code=503, detail="暂时无法发送验证码") from exc


async def _send_email_mfa_code(db: AsyncSession, redis: Redis, user: User) -> None:
    """签发一次性邮件验证码。投递失败时不把验证码留在 Redis，也不写入错误详情。"""

    if not (user.email or "").strip():
        raise HTTPException(status_code=400, detail="EMAIL_MFA_ADDRESS_MISSING")
    code = await issue_email_code(redis, user_id=user.id)
    try:
        await email_mfa_sender.send_code(
            db=db,
            tenant_id=str(user.tenant_id or "default"),
            email=user.email,
            code=code,
        )
    except Exception as exc:
        await redis.delete(f"mfa:email:{user.id}")
        raise HTTPException(status_code=503, detail="暂时无法发送验证码") from exc


@router.post("/sms-mfa/challenge", status_code=status.HTTP_202_ACCEPTED)
async def sms_mfa_challenge(
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, str]:
    """给当前用户手机发送启用或关闭用的验证码。响应不含验证码。"""

    account = await _load_current_user(db, user)
    await _send_sms_mfa_code(db, redis, account)
    return {"status": "sent"}


@router.post("/sms-mfa/enable")
async def enable_sms_mfa(
    data: EmailMfaCodeRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, str]:
    account = await _load_current_user(db, user)
    if not await consume_sms_code(redis, user_id=account.id, code=data.code):
        raise HTTPException(status_code=400, detail="验证码错误")
    account.sms_mfa_enabled = True
    await db.commit()
    return {"status": "ok"}


@router.post("/sms-mfa/disable")
async def disable_sms_mfa(
    data: EmailMfaCodeRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, str]:
    account = await _load_current_user(db, user)
    if not await consume_sms_code(redis, user_id=account.id, code=data.code):
        raise HTTPException(status_code=400, detail="验证码错误")
    account.sms_mfa_enabled = False
    await db.commit()
    return {"status": "ok"}


@router.post("/email-mfa/challenge", status_code=status.HTTP_202_ACCEPTED)
async def email_mfa_challenge(
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, str]:
    """给当前用户邮箱发送启用/关闭用的验证码。响应不含验证码。"""

    account = await _load_current_user(db, user)
    await _send_email_mfa_code(db, redis, account)
    return {"status": "sent"}


@router.post("/email-mfa/enable")
async def enable_email_mfa(
    data: EmailMfaCodeRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, str]:
    account = await _load_current_user(db, user)
    if not await consume_email_code(redis, user_id=account.id, code=data.code):
        raise HTTPException(status_code=400, detail="验证码错误")
    account.email_mfa_enabled = True
    await db.commit()
    return {"status": "ok"}


@router.post("/email-mfa/disable")
async def disable_email_mfa(
    data: EmailMfaCodeRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, str]:
    account = await _load_current_user(db, user)
    if not await consume_email_code(redis, user_id=account.id, code=data.code):
        raise HTTPException(status_code=400, detail="验证码错误")
    account.email_mfa_enabled = False
    await db.commit()
    return {"status": "ok"}


async def _load_current_user(
    db: AsyncSession, user: dict[str, Any], *, for_update: bool = False
) -> User:
    statement = select(User).where(User.id == int(user["id"]))
    if for_update:
        statement = statement.with_for_update()
    result = await db.execute(statement)
    account = result.scalar_one_or_none()
    if account is None or not account.is_active:
        raise HTTPException(status_code=404, detail="用户不存在")
    return account


async def _authenticate_radius_user(db: AsyncSession, username: str, password: str) -> User | None:
    """本地口令失败后，用租户 RADIUS 校验已有用户。不自动创建用户。"""

    result = await db.execute(
        select(User).where(User.username == username).where(User.is_active.is_(True))
    )
    user = result.scalar_one_or_none()
    if user is None:
        return None
    provider_result = await db.execute(
        select(RadiusProvider)
        .where(RadiusProvider.tenant_id == user.tenant_id)
        .where(RadiusProvider.enabled.is_(True))
    )
    provider = provider_result.scalar_one_or_none()
    if provider is None or not provider.host or not provider.secret_encrypted:
        return None
    try:
        accepted = await radius_authenticator.authenticate(
            host=provider.host,
            port=int(provider.port or 1812),
            shared_secret=decrypt_field(provider.secret_encrypted),
            username=username,
            password=password,
            nas_identifier=provider.nas_identifier or "janusgate",
            timeout_seconds=float(provider.timeout_seconds or 5),
        )
    except Exception:
        return None
    if not accepted:
        return None
    return user


async def _ldap_login_user(db: AsyncSession, username: str, password: str) -> User | None:
    """LDAPS 认证后取本地用户。开户开关打开时冲突直接按登录失败拒绝，不再回落 RADIUS。"""

    identity = await _authenticate_ldap(username, password)
    if identity is None:
        return None
    if not settings.LDAP_AUTO_PROVISION:
        return await _find_ldap_user(db, identity)
    user = await resolve_or_provision_ldap_user(db, identity, tenant_id=settings.LDAP_TENANT_ID)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")
    return user


async def _find_ldap_user(db: AsyncSession, identity: ExternalIdentity) -> User | None:
    """开户开关关闭时：只绑定 LDAP 租户内 active 且 ``auth_type=ldap`` 的已有用户。

    用户名或非空 email 任一匹配即可；空值不参与匹配（避免空 email 撞上本地用户）。
    ``auth_type`` 与 Python 侧用同一组首尾空白：空格、制表符、回车、换行，再小写。
    匹配到多行视为歧义，按登录失败拒绝（401，与口令错误一致），不回落 RADIUS。
    两类拒绝都写 ``ldap.login_denied`` 审计（只记归一用户名、租户、原因码）。
    """

    tenant_id = settings.LDAP_TENANT_ID
    username = identity.username.strip()
    email = identity.email.strip()
    matchers: list[ColumnElement[bool]] = []
    if username:
        matchers.append(User.username == username)
    if email:
        matchers.append(User.email == email)
    users: list[User] = []
    if matchers:
        result = await db.execute(
            select(User)
            .where(User.tenant_id == tenant_id)
            .where(User.is_active.is_(True))
            .where(normalized_auth_type(User.auth_type) == LDAP_AUTH_TYPE)
            .where(or_(*matchers))
            .limit(2)
        )
        users = list(result.scalars().all())
    if len(users) > 1:
        await audit_ldap_login_denied(username, tenant_id, "ambiguous_match")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")
    if not users:
        await audit_ldap_login_denied(username, tenant_id, "no_local_ldap_user")
        return None
    return users[0]


@router.post("/login/2fa", response_model=TokenResponse, responses=LOGIN_RATE_LIMITED_RESPONSES)
async def login_2fa(
    data: Login2FARequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> TokenResponse:
    await guard_json_login(
        redis,
        request,
        method=mfa_attempt_method(data.two_fa_token, "2fa"),
        username=mfa_attempt_username(data.two_fa_token),
    )
    try:
        payload = decode_token(data.two_fa_token)
    except Exception:
        raise HTTPException(status_code=401, detail="2FA 凭证无效或已过期") from None
    if payload.get("type") != "mfa" or not payload.get("requires_2fa"):
        raise HTTPException(status_code=401, detail="非法的 2FA 凭证")
    jti = cast(str | None, payload.get("jti"))
    if not jti:
        raise HTTPException(status_code=401, detail="非法的 2FA 凭证")
    consumed_key = f"mfa:challenge:consumed:{jti}"
    if not await redis.set(consumed_key, "1", ex=300, nx=True):
        raise HTTPException(status_code=401, detail="2FA 凭证无效或已过期")
    user_id = int(payload["sub"])
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="用户不存在或已被禁用")
    # 以库里的安全密钥状态为准，不信票据里的 mfa_method。登记前签发的
    # TOTP/短信/邮件票据，以及用 SECRET_KEY 伪造的票据，都不能绕过安全密钥。
    if security_key_required(user):
        raise HTTPException(status_code=401, detail="无法登录")
    method = str(payload.get("mfa_method") or "totp")
    if method == SECURITY_KEY:
        raise HTTPException(status_code=401, detail="无法登录")
    if method == "email":
        if not await consume_email_code(redis, user_id=user.id, code=data.totp_code):
            await record_username_failure_or_reject(redis, str(user.username))
            await _record_second_factor_failure(user, request, "email")
            raise HTTPException(status_code=400, detail="验证码错误")
    elif method == "sms":
        if not await consume_sms_code(redis, user_id=user.id, code=data.totp_code):
            await record_username_failure_or_reject(redis, str(user.username))
            await _record_second_factor_failure(user, request, "sms")
            raise HTTPException(status_code=400, detail="验证码错误")
    elif not await AuthService.verify_totp(db, user.id, data.totp_code):
        await record_username_failure_or_reject(redis, str(user.username))
        await _record_second_factor_failure(user, request, "totp")
        raise HTTPException(status_code=400, detail="TOTP 验证码错误")
    review = await _enforce_login_acl(db, user, request)
    if review is not None:
        await _raise_or_bypass_login_review(db, user, review)
    return await issue_login_tokens(db, user, request, method, redis, extra={"2fa_verified": True})


@router.post("/token/refresh", response_model=TokenResponse)
async def refresh_token_endpoint(
    refresh_token: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> TokenResponse:
    """沿用 sid 换新令牌，并把登录会话续到新 refresh 的寿命。Redis 写失败时不签发。"""
    try:
        payload = decode_token(refresh_token)
    except Exception:
        raise HTTPException(status_code=401, detail="refresh_token 无效或已过期") from None
    if payload.get("type") != "refresh":
        raise HTTPException(status_code=401, detail="非法的 token 类型")
    jti = cast(str | None, payload.get("jti"))
    if not jti:
        raise HTTPException(status_code=401, detail="refresh_token 无效或已过期")
    try:
        blacklisted, sid_revoked = await read_token_block_flags(
            redis, jti=jti, sid=_token_sid(payload)
        )
    except LoginSessionUnavailableError:
        raise HTTPException(status_code=401, detail="refresh_token 无效或已过期") from None
    if blacklisted or sid_revoked:
        raise HTTPException(status_code=401, detail="refresh_token 无效或已过期")
    user_id = cast(str, payload.get("sub"))
    result = await db.execute(select(User).where(cast(Any, User.id) == int(user_id)))
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="用户不存在或已被禁用")
    issued_at = _coerce_timestamp(payload.get("iat"))
    if password_change_rejects_issued_token(
        issued_at=issued_at,
        password_changed_at=user.password_changed_at,
    ):
        raise HTTPException(status_code=401, detail="refresh_token 无效或已过期")
    if await session_revocation_rejects_issued_token(
        redis,
        user_id=user.id,
        issued_at=issued_at,
        sessions_revoked_at=user.sessions_revoked_at,
        session_id=login_session_id(payload),
    ):
        raise HTTPException(status_code=401, detail="refresh_token 无效或已过期")
    token_data = await _token_data_for_user(db, user)
    current_session = login_session_id(payload)
    if current_session:
        token_data["sid"] = current_session
    token_data = bind_login_session(token_data)
    sid = str(token_data["sid"])
    try:
        await refresh_login_session(
            redis,
            sid=sid,
            user=user,
            ip=client_ip(request),
            user_agent=client_user_agent(request),
        )
    except LoginSessionUnavailableError:
        raise HTTPException(status_code=401, detail="refresh_token 无效或已过期") from None
    return TokenResponse(
        access_token=create_access_token(token_data),
        refresh_token=create_refresh_token(token_data),
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(current_user),
) -> None:
    """吊销当前登录会话。没有 sid 的旧令牌无法按会话吊销，仍返回 204。"""

    sid = user.get("sid")
    if not isinstance(sid, str) or not sid:
        return None
    try:
        await revoke_login_sid(redis, sid)
    except LoginSessionUnavailableError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="暂时无法登出"
        ) from None
    await record_logout(
        actor={
            "id": str(user.get("id") or ""),
            "username": str(user.get("username") or ""),
            "tenant_id": str(user.get("tenant_id") or "default"),
            "permissions": list(user.get("permissions") or []),
        },
        sid=sid,
        ip=client_ip(request),
    )


@router.get("/me", response_model=UserMeResponse)
async def get_me(
    user: dict[str, Any] = Depends(current_user), db: AsyncSession = Depends(get_read_db)
) -> UserMeResponse:
    result = await db.execute(select(User).where(User.id == user["id"]))
    db_user = result.scalar_one_or_none()
    if not db_user:
        raise HTTPException(404, "用户不存在")
    timezone = DEFAULT_TENANT_TIMEZONE
    try:
        tenant_id = str(getattr(db_user, "tenant_id", None) or user.get("tenant_id") or "default")
        tenant = (
            await db.execute(select(Tenant).where(Tenant.id == tenant_id))
        ).scalar_one_or_none()
        if tenant is not None and str(tenant.timezone or "").strip():
            timezone = str(tenant.timezone)
    except Exception:
        timezone = DEFAULT_TENANT_TIMEZONE
    return UserMeResponse(
        id=db_user.id,
        username=db_user.username,
        display_name=db_user.display_name,
        email=db_user.email,
        is_superuser=db_user.is_superuser,
        totp_enabled=db_user.totp_enabled,
        email_mfa_enabled=bool(getattr(db_user, "email_mfa_enabled", False)),
        sms_mfa_enabled=bool(getattr(db_user, "sms_mfa_enabled", False)),
        permissions=list(user.get("permissions") or []),
        timezone=timezone,
        auth_type=db_user.auth_type or "local",
    )


@router.post("/2fa/setup", response_model=TwoFASetupResponse)
async def setup_2fa(
    user: dict[str, Any] = Depends(current_user), db: AsyncSession = Depends(get_db)
) -> TwoFASetupResponse:
    try:
        result = await AuthService.setup_totp(db, user["id"])
    except ValueError as exc:
        raise HTTPException(400, _auth_error("totp setup rejected", exc)) from exc
    return TwoFASetupResponse(**result)


@router.post("/2fa/verify", response_model=dict)
async def verify_2fa(
    data: TwoFAVerifyRequest,
    user: dict[str, Any] = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    try:
        await AuthService.enable_totp(db, user["id"], data.totp_code)
    except ValueError as exc:
        raise HTTPException(400, _auth_error("totp enable rejected", exc)) from exc
    return {"status": "ok", "msg": "2FA 已启用"}


@router.post("/2fa/disable", response_model=dict)
async def disable_2fa(
    data: TwoFAVerifyRequest,
    user: dict[str, Any] = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    try:
        await AuthService.disable_totp(db, user["id"], data.totp_code)
    except ValueError as exc:
        raise HTTPException(400, _auth_error("totp disable rejected", exc)) from exc
    return {"status": "ok", "msg": "2FA 已禁用"}


@router.post("/password/change", response_model=dict)
async def change_password(
    data: ChangePasswordRequest,
    user: dict[str, Any] = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    try:
        await AuthService.change_password(db, user["id"], data.old_password, data.new_password)
    except ValueError as exc:
        raise HTTPException(400, _auth_error("password change rejected", exc)) from exc
    from app.api.audits.typed import record_password_change

    await record_password_change(
        actor=user,
        resource_type="user",
        resource_id=str(user.get("id") or ""),
        action="password.change",
        status="completed",
        message="登录密码已修改",
        metadata={"account_username": str(user.get("username") or "")},
    )
    return {"status": "ok", "msg": "密码已修改"}


def _auth_error(message: str, exc: ValueError) -> str:
    log_redacted_exception(logger, message, exc, allowlist=CLIENT_PUBLIC_ERROR_CODES)
    return client_public_error(exc)


@router.post("/apikeys", response_model=dict)
async def create_api_key(
    data: CreateApiKeyRequest,
    user: dict[str, Any] = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await AuthService.create_api_key(db, user["id"], data.name)


@users_router.get("/users/", response_model=UserDirectoryListResponse)
async def list_tenant_users(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> UserDirectoryListResponse:
    """租户用户目录：LoginACL 与资产授权「谁能连」共用。不含密码哈希。"""
    _require_users_directory(user)
    actor_scope = actor_scope_from_user(user)
    result = await db.execute(
        scoped_select(User, actor_scope)
        .where(User.is_active.is_(True))
        .order_by(User.username.asc(), User.id.asc())
    )
    users = list(result.scalars().all())
    items = [
        UserDirectoryItem(
            id=item.id,
            username=item.username,
            display_name=item.display_name or "",
            auth_type=item.auth_type or "local",
        )
        for item in users
    ]
    return UserDirectoryListResponse(items=items, total=len(items))


def _require_users_directory(user: dict[str, Any]) -> None:
    permissions = user.get("permissions", [])
    if "admin" in permissions or "acl:read" in permissions or "assets:read" in permissions:
        return
    raise HTTPException(status_code=404, detail="USERS_NOT_FOUND")


@router.post("/login-requests", responses=LOGIN_RATE_LIMITED_RESPONSES)
async def create_login_request(
    data: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> dict[str, Any]:
    """登录页主动申请：凭账号密码开/复用 login_request 工单，不签发会话。"""

    await guard_json_login(redis, request, method="password", username=data.username)
    try:
        return await _create_login_request_ticket(data, request, db)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            await record_username_failure_or_reject(redis, data.username)
        raise


async def _create_login_request_ticket(
    data: LoginRequest,
    request: Request,
    db: AsyncSession,
) -> dict[str, Any]:
    from app.api.workflows.service import build_workflow_service
    from app.workflows.login_review import (
        USER_MSG_LOGIN_PENDING,
        USER_MSG_LOGIN_REUSE,
    )

    user = await AuthService.authenticate(db, data.username, data.password)
    if user is None and settings.LDAP_ENABLED:
        user = await _ldap_login_user(db, data.username, data.password)
    if user is None:
        user = await _authenticate_radius_user(db, data.username, data.password)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")

    review = await _enforce_login_acl(db, user, request)
    if review is None:
        # 无 review 命中：不应走申请入口；账号可用则提示无法在此申请
        raise HTTPException(status_code=400, detail="当前无需登录申请")

    tenant_id = str(getattr(user, "tenant_id", None) or "default")
    wf = build_workflow_service(db)
    grant = await wf.has_login_allow_grant(tenant_id=tenant_id, subject_id=str(user.id))
    if grant is not None:
        raise HTTPException(
            status_code=400,
            detail="登录申请已通过，请重新登录",
        )

    actor = {
        "id": str(user.id),
        "username": user.username,
        "tenant_id": tenant_id,
        "permissions": [],
    }
    before = await wf.find_pending_login_request(tenant_id=tenant_id, subject_id=str(user.id))
    ticket = await wf.ensure_login_request_ticket(
        actor=actor,
        reviewer_subject_ids=list(review.get("reviewer_subject_ids") or []),
        matched_acl_id=str(review.get("matched_acl_id") or ""),
    )
    reused = before is not None and before.id == ticket.id
    return {
        "id": ticket.id,
        "status": str(getattr(ticket.status, "value", ticket.status)),
        "message": USER_MSG_LOGIN_PENDING,
        "subtitle": USER_MSG_LOGIN_REUSE if reused else "",
        "reused": reused,
    }


LOGIN_ACL_DENIED_COPY = "当前无法登录"
LOGIN_ACL_NO_ACCOUNT_COPY = "无法登录"


async def _enforce_login_acl(
    db: AsyncSession, user: User, request: Request | None = None
) -> dict[str, Any] | None:
    """交互式登录 overlay。加载/判定失败 fail-closed。不作用于 API Key 路径。

    命中 ``review`` 时返回 review 上下文（调用方负责查 allow grant / 抛结构化错误），
    不直接签发会话。命中 ``reject`` 或加载失败抛 403。
    """

    del request  # LoginACL 无 IP 条件；保留 Request 以便后续 overlay 扩展。
    from app.policy.repository import build_tenant_policy_service
    from app.policy.schemas import PolicyDecision
    from app.tenancy.scope import ActorScope

    tenant_id = getattr(user, "tenant_id", None) or "default"
    try:
        service = await build_tenant_policy_service(
            db, ActorScope(user_id=str(user.id), tenant_id=str(tenant_id))
        )
        decision = service.evaluate_login(str(user.id), str(tenant_id))
    except Exception:
        raise HTTPException(status_code=403, detail=LOGIN_ACL_DENIED_COPY) from None
    if decision.decision != PolicyDecision.DENY:
        return None
    if decision.reason_code == "LOGIN_ACL_REVIEW_REQUIRED":
        obligations = decision.obligations or {}
        reviewers = obligations.get("reviewer_subject_ids") or []
        if not isinstance(reviewers, list):
            reviewers = []
        return {
            "reason_code": decision.reason_code,
            "matched_acl_id": str(obligations.get("matched_acl_id") or ""),
            "reviewer_subject_ids": [str(item) for item in reviewers],
        }
    raise HTTPException(status_code=403, detail=LOGIN_ACL_DENIED_COPY)


async def _raise_or_bypass_login_review(
    db: AsyncSession, user: User, review: dict[str, Any]
) -> None:
    """If an 8h login.allow grant exists, allow login; else raise structured review required."""

    from app.api.workflows.service import build_workflow_service
    from app.workflows.login_review import USER_MSG_LOGIN_PENDING

    tenant_id = str(getattr(user, "tenant_id", None) or "default")
    wf = build_workflow_service(db)
    grant = await wf.has_login_allow_grant(tenant_id=tenant_id, subject_id=str(user.id))
    if grant is not None:
        return
    pending = await wf.find_pending_login_request(tenant_id=tenant_id, subject_id=str(user.id))
    raise HTTPException(
        status_code=403,
        detail={
            "code": "LOGIN_REVIEW_REQUIRED",
            "message": USER_MSG_LOGIN_PENDING,
            "can_apply": True,
            "reused": pending is not None,
            "pending_request_id": pending.id if pending else "",
            "reviewer_subject_ids": review.get("reviewer_subject_ids") or [],
            "matched_acl_id": review.get("matched_acl_id") or "",
        },
    )


def _coerce_timestamp(value: Any) -> datetime | None:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, UTC)
    if isinstance(value, datetime):
        return _coerce_datetime(value)
    return None


def _coerce_datetime(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def _record_second_factor_failure(user: User, request: Request, method: str) -> None:
    await record_login_failed(
        username=str(user.username),
        method=method,
        ip=client_ip(request),
        tenant_id=str(getattr(user, "tenant_id", None) or "default"),
    )


async def issue_login_tokens(
    db: AsyncSession,
    user: User,
    request: Request,
    method: str,
    redis: Redis,
    *,
    extra: dict[str, Any] | None = None,
) -> TokenResponse:
    """8 个登录签发点的唯一出口。刷新令牌不走这里。"""

    token_data = bind_login_session(await _token_data_for_user(db, user, extra=extra))
    sid = str(token_data["sid"])
    issued_at = datetime.now(UTC)
    ip = client_ip(request)
    user_agent = client_user_agent(request)
    access_token = create_access_token(token_data)
    refresh_token = create_refresh_token(token_data)
    try:
        await register_login_session(
            redis,
            sid=sid,
            user=user,
            method=method,
            ip=ip,
            user_agent=user_agent,
            issued_at=issued_at,
        )
    except LoginSessionUnavailableError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="暂时无法登录"
        ) from None
    await record_login_succeeded(
        user=user,
        method=method,
        sid=sid,
        ip=ip,
        user_agent=user_agent,
    )
    return TokenResponse(access_token=access_token, refresh_token=refresh_token)


async def _token_data_for_user(
    db: AsyncSession,
    user: User,
    *,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tenant_id = getattr(user, "tenant_id", None) or "default"
    if user.is_superuser:
        await ensure_superuser_binding(db, tenant_id=tenant_id, user_id=str(user.id))
    else:
        await ensure_default_user_binding(db, tenant_id=tenant_id, user_id=str(user.id))

    actor_scope = ActorScope(user_id=str(user.id), tenant_id=tenant_id)
    group_ids = await resolve_enabled_group_ids(db, user_id=user.id, tenant_id=tenant_id)
    effective = await RbacResolver.resolve(
        db,
        actor_scope=actor_scope,
        group_ids=group_ids,
        is_superuser=user.is_superuser,
    )
    token_data: dict[str, Any] = {
        "sub": str(user.id),
        "username": user.username,
        "tenant_id": tenant_id,
        "permissions": list(effective.permissions),
        "menu_permissions": list(effective.menu_permissions),
        "role_ids": list(effective.role_ids),
    }
    if extra:
        token_data.update(extra)
    return token_data
