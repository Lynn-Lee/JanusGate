"""认证 API 路由。"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.core.auth_cookies import REFRESH_COOKIE_NAME, set_refresh_cookie
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import (
    _token_sid,
    current_login_user,
    current_user,
    get_redis,
    login_session_id,
    logout_user,
    password_change_rejects_issued_token,
    session_revocation_rejects_issued_token,
)
from app.core.exceptions import LOGIN_RATE_LIMITED_RESPONSES
from app.core.field_encryption import FieldDecryptionError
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
from app.rbac.constants import (
    MVP_CONSOLE_PERMISSIONS,  # noqa: F401  # 公开 re-export，测试/调用方经 auth_api 引用
)
from app.rbac.repository import ensure_default_user_binding, ensure_superuser_binding
from app.rbac.resolver import RbacResolver
from app.schemas.auth import (
    ApiKeyListResponse,
    ChangePasswordRequest,
    CreateApiKeyRequest,
    EmailMfaCodeRequest,
    Login2FARequest,
    LoginRequest,
    RefreshTokenRequest,
    TokenResponse,
    TwoFASetupResponse,
    TwoFAVerifyRequest,
    UserDirectoryItem,
    UserDirectoryListResponse,
    UserMeOrganization,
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
    LoginRateLimitError,
    guard_json_login,
    mfa_attempt_method,
    mfa_attempt_username,
    password_verification_slot,
    raise_for_login_rate_limit,
    record_username_failure_or_reject,
)
from app.services.login_sessions import (
    LoginSessionUnavailableError,
    client_ip,
    client_user_agent,
    consume_refresh_jti,
    consume_totp_replay,
    read_token_block_flags,
    record_login_failed,
    record_login_succeeded,
    record_logout,
    record_refresh_reused,
    refresh_login_session,
    register_login_session,
    revoke_login_sid,
)
from app.services.mfa_method import SECURITY_KEY, mfa_token_for, security_key_required
from app.services.organization_context import (
    rbac_scope_from_user,
    resolve_organization_context,
)
from app.services.radius_auth import RadiusAuthenticator
from app.services.safe_exception import log_redacted_exception
from app.services.sms_mfa import (
    HttpsSmsGatewaySender,
    SmsMfaSender,
    consume_sms_code,
    issue_sms_code,
)
from app.services.tenant_settings import load_setting_map
from app.services.user_groups import resolve_enabled_group_ids
from app.tenancy.scope import actor_scope_from_user, scoped_select

router = APIRouter(prefix="/auth", tags=["认证"])
users_router = APIRouter(tags=["用户"])
logger = logging.getLogger(__name__)

_MFA_CHALLENGE_CONSUMED_TTL_SECONDS = 300
_REDIS_DOWN = (ConnectionError, OSError, TimeoutError, RedisConnectionError, RedisTimeoutError, RedisError)

ldap_authenticator: LdapAuthenticator | None = None
radius_authenticator: RadiusAuthenticator = RadiusAuthenticator()
email_mfa_sender: EmailMfaSender = HttpsEmailGatewaySender()
sms_mfa_sender: SmsMfaSender = HttpsSmsGatewaySender()


@router.post("/login", response_model=TokenResponse, responses=LOGIN_RATE_LIMITED_RESPONSES)
async def login(
    data: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> TokenResponse:
    await guard_json_login(redis, request, method="password", username=data.username)
    try:
        async with password_verification_slot(redis, data.username):
            return await _login_with_password(data, request, response, db, redis)
    except LoginRateLimitError as exc:
        raise_for_login_rate_limit(exc)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            await record_username_failure_or_reject(redis, data.username)
            # Usernames are globally unique. A claimed tenant cannot select the audit chain.
            owner = await db.execute(select(User.tenant_id).where(User.username == data.username))
            await record_login_failed(
                username=data.username,
                method="password",
                ip=client_ip(request),
                tenant_id=owner.scalar_one_or_none() or "default",
                claimed_tenant_id=data.tenant_id,
            )
        raise


async def _tenant_login_user(db: AsyncSession, data: LoginRequest) -> User:
    user = await AuthService.authenticate(db, data.username, data.password, data.tenant_id)
    if user is None and settings.LDAP_ENABLED and data.tenant_id == settings.LDAP_TENANT_ID:
        user = await _ldap_login_user(db, data.username, data.password)
    if user is None:
        user = await _authenticate_radius_user(db, data.username, data.password, data.tenant_id)
    if not user or (getattr(user, "tenant_id", None) or "default") != data.tenant_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")
    return user


async def _login_with_password(
    data: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession,
    redis: Redis,
) -> TokenResponse:
    user = await _tenant_login_user(db, data)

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

    return await issue_login_tokens(db, user, request, "password", redis, response=response)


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
    user: dict[str, Any] = Depends(current_login_user),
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
    user: dict[str, Any] = Depends(current_login_user),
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
    user: dict[str, Any] = Depends(current_login_user),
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
    user: dict[str, Any] = Depends(current_login_user),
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
    user: dict[str, Any] = Depends(current_login_user),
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
    user: dict[str, Any] = Depends(current_login_user),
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


async def _authenticate_radius_user(db: AsyncSession, username: str, password: str, tenant_id: str = "default") -> User | None:
    """本地口令失败后，用租户 RADIUS 校验已有用户。不自动创建用户。

    共享密钥密文不可解密时按认证失败返回 None（fail-closed），只记稳定码日志。
    """

    result = await db.execute(
        select(User).where(User.username == username, User.tenant_id == tenant_id, User.is_active.is_(True))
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
        shared_secret = decrypt_field(provider.secret_encrypted)
    except FieldDecryptionError as exc:
        # 密文不可解密时拒绝 RADIUS 回落，只记稳定码，不把密文当共享密钥发出去。
        logger.error(
            "radius secret undecryptable tenant_id=%s code=%s", user.tenant_id, exc.code
        )
        return None
    try:
        accepted = await radius_authenticator.authenticate(
            host=provider.host,
            port=int(provider.port or 1812),
            shared_secret=shared_secret,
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
    response: Response,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> TokenResponse:
    """先验证码，验码成功后才原子消费 2FA 挑战票据（B-5，基线 S-10）。

    错误验证码不消费票据，用户可在票据 5 分钟有效期内重试，仍受登录限流约束。
    邮件/短信验证码本身在验码时一次性消费；TOTP 码不消费，票据的一次性由
    ``SET NX`` 原子消费保证。已消费/过期/伪造/方法不匹配的票据统一 401，
    不泄露细节；预检与消费之间被并发抢先时，后到请求在原子消费处被拒，
    同一票据加正确码并发提交只签发一次令牌。票据预检或消费时 Redis 读写
    失败一律 fail-closed 拒绝，不签发令牌。
    """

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
    await _reject_consumed_mfa_challenge(redis, jti)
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
        try:
            verified = await consume_email_code(redis, user_id=user.id, code=data.totp_code)
        except _REDIS_DOWN:
            raise HTTPException(status_code=503, detail="暂时无法登录") from None
        fail_detail = "验证码错误"
        fail_method = "email"
    elif method == "sms":
        try:
            verified = await consume_sms_code(redis, user_id=user.id, code=data.totp_code)
        except _REDIS_DOWN:
            raise HTTPException(status_code=503, detail="暂时无法登录") from None
        fail_detail = "验证码错误"
        fail_method = "sms"
    else:
        verified = await AuthService.verify_totp(db, user.id, data.totp_code)
        fail_detail = "TOTP 验证码错误"
        fail_method = "totp"
    if not verified:
        await record_username_failure_or_reject(redis, str(user.username))
        await _record_second_factor_failure(user, request, fail_method)
        raise HTTPException(status_code=400, detail=fail_detail)
    await _consume_mfa_challenge(redis, jti)
    if method == "totp":
        # TOTP 全局防重放（C-8）：数学校验通过且票据消费后，原子标记用户+验证码摘要。
        # 同一码在 ±1 窗口内配不同票据也只放行一次；失败码不标记（上面已拒绝）。
        try:
            first_use = await consume_totp_replay(redis, user_id=user.id, code=data.totp_code)
        except LoginSessionUnavailableError:
            raise HTTPException(status_code=503, detail="暂时无法登录") from None
        if not first_use:
            await record_username_failure_or_reject(redis, str(user.username))
            await _record_second_factor_failure(user, request, "totp")
            raise HTTPException(status_code=400, detail="TOTP 验证码错误")
    review = await _enforce_login_acl(db, user, request)
    if review is not None:
        await _raise_or_bypass_login_review(db, user, review)
    return await issue_login_tokens(
        db, user, request, method, redis, response=response, extra={"2fa_verified": True}
    )


async def _reject_consumed_mfa_challenge(redis: Redis, jti: str) -> None:
    """验码前预检票据是否已消费，已消费直接拒绝。

    预检避免重放请求白白烧掉一次性邮件/短信验证码。预检不是安全边界：
    与最终原子消费之间的并发窗口由 ``_consume_mfa_challenge`` 兜底。
    Redis 读失败时 fail-closed 抛 401，不进入验码。
    """

    try:
        consumed = await redis.get(f"mfa:challenge:consumed:{jti}")
    except _REDIS_DOWN:
        raise HTTPException(status_code=401, detail="2FA 凭证无效或已过期") from None
    if consumed:
        raise HTTPException(status_code=401, detail="2FA 凭证无效或已过期")


async def _consume_mfa_challenge(redis: Redis, jti: str) -> None:
    """验码成功后原子消费票据（``SET NX EX``，TTL 覆盖票据剩余寿命）。

    消费失败（票据已被并发请求抢先消费或重放）或 Redis 写失败时抛统一
    401，不签发令牌。调用方必须在此之前完成验证码校验。
    """

    try:
        consumed = await redis.set(
            f"mfa:challenge:consumed:{jti}",
            "1",
            ex=_MFA_CHALLENGE_CONSUMED_TTL_SECONDS,
            nx=True,
        )
    except _REDIS_DOWN:
        raise HTTPException(status_code=401, detail="2FA 凭证无效或已过期") from None
    if not consumed:
        raise HTTPException(status_code=401, detail="2FA 凭证无效或已过期")


@router.post("/token/refresh", response_model=TokenResponse)
async def refresh_token_endpoint(
    request: Request,
    response: Response,
    data: RefreshTokenRequest | None = None,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> TokenResponse:
    """沿用 sid 轮换新令牌对，并把登录会话续到新 refresh 的寿命。

    凭据来源：POST JSON body 的 ``refresh_token``（非浏览器 API 客户端兼容），
    或 body 未携带时的 HttpOnly cookie（浏览器前端，C-7）。query 参数不是有效
    凭据。cookie 路径拒绝携带非 JSON Content-Type 的请求（跨站表单/带 body 的
    no-cors 伪造）；无 body 的 no-cors POST 不带 Content-Type，跨站拦截依赖
    SameSite=Strict 与 CORS credentials 白名单。成功时原子拉黑旧
    refresh 的 ``jti`` 并重写 cookie；已轮换/已拉黑的旧 refresh 再次使用返回
    统一 401，吊销该 ``sid`` 的令牌族并写 ``auth.refresh.reused`` 审计。Redis
    读写失败不签发。失败响应由 AuthCookieHygieneMiddleware 统一清 cookie。
    """
    body_token = data.refresh_token if data is not None else None
    refresh_token = body_token or request.cookies.get(REFRESH_COOKIE_NAME)
    if not refresh_token:
        raise HTTPException(status_code=401, detail="refresh_token 无效或已过期")
    if not body_token:
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type and content_type != "application/json":
            raise HTTPException(status_code=401, detail="refresh_token 无效或已过期")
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
    if sid_revoked:
        raise HTTPException(status_code=401, detail="refresh_token 无效或已过期")
    if blacklisted:
        await _reject_refresh_reuse(redis, payload, request)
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
    try:
        consumed = await consume_refresh_jti(redis, jti=jti)
    except LoginSessionUnavailableError:
        raise HTTPException(status_code=401, detail="refresh_token 无效或已过期") from None
    if not consumed:
        # 预检之后、原子消费之前被并发请求抢先轮换：按重用吊销整个令牌族。
        await _reject_refresh_reuse(redis, payload, request)
    new_refresh = create_refresh_token(token_data)
    set_refresh_cookie(response, new_refresh)
    return TokenResponse(
        access_token=create_access_token(token_data),
        refresh_token=new_refresh,
    )


async def _reject_refresh_reuse(redis: Redis, payload: dict[str, Any], request: Request) -> None:
    """重用已拉黑的 refresh：吊销该 sid 的令牌族、写审计，然后抛统一 401。

    吊销写失败（Redis 不可用）只记日志，仍返回 401，不泄露细节。不带 sid 的旧
    refresh 没有可吊销的会话，只写审计并拒绝。审计失败不影响拒绝。
    """

    sid = _token_sid(payload)
    if sid:
        try:
            await revoke_login_sid(redis, sid)
        except LoginSessionUnavailableError:
            logger.warning("refresh 重用吊销会话失败 sid=%s (LoginSessionUnavailableError)", sid)
    await record_refresh_reused(
        actor={
            "id": str(payload.get("sub") or ""),
            "username": str(payload.get("username") or ""),
            "tenant_id": str(payload.get("tenant_id") or "default"),
        },
        sid=sid or "",
        ip=client_ip(request),
    )
    raise HTTPException(status_code=401, detail="refresh_token 无效或已过期")


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    redis: Redis = Depends(get_redis),
    user: dict[str, Any] = Depends(logout_user),
) -> None:
    """吊销当前登录会话，该 sid 的 access 与 refresh 一并失效。

    允许已过期的 access token：仍校验 JWT 签名与用户/会话归属，只放宽过期
    检查，access 过期的已登录用户仍能吊销自己的 sid。伪造签名、无凭证、
    他人 sid、已吊销会话返回 401。没有 sid 的旧令牌无法按会话吊销，仍返回
    204；API Key 无 sid，是安全空操作。Redis 写失败返回 503。无论成功还是
    异常，响应都由 AuthCookieHygieneMiddleware 清除 refresh cookie。
    """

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
    watermark = True
    try:
        watermark = bool(
            (await load_setting_map(db, str(db_user.tenant_id or "default")))[
                "terminal_watermark_enabled"
            ]
        )
    except Exception:
        watermark = True
    try:
        tenant_id = str(getattr(db_user, "tenant_id", None) or user.get("tenant_id") or "default")
        tenant = (
            await db.execute(select(Tenant).where(Tenant.id == tenant_id))
        ).scalar_one_or_none()
        if tenant is not None and str(tenant.timezone or "").strip():
            timezone = str(tenant.timezone)
    except Exception:
        timezone = DEFAULT_TENANT_TIMEZONE
    org_context = await resolve_organization_context(
        db,
        user=db_user,
        tenant_id=str(getattr(db_user, "tenant_id", None) or user.get("tenant_id") or "default"),
        group_ids=tuple(str(g) for g in user.get("group_ids", ())),
    )
    return UserMeResponse(
        id=db_user.id,
        tenant_id=str(getattr(db_user, "tenant_id", None) or user.get("tenant_id") or "default"),
        username=db_user.username,
        display_name=db_user.display_name,
        email=db_user.email,
        is_superuser=db_user.is_superuser,
        totp_enabled=db_user.totp_enabled,
        email_mfa_enabled=bool(getattr(db_user, "email_mfa_enabled", False)),
        sms_mfa_enabled=bool(getattr(db_user, "sms_mfa_enabled", False)),
        permissions=list(user.get("permissions") or []),
        menu_permissions=list(user.get("menu_permissions") or []),
        timezone=timezone,
        auth_type=db_user.auth_type or "local",
        watermark_enabled=watermark,
        active_organization_id=org_context.active_organization_id,
        organizations=[
            UserMeOrganization(id=org.id, name=org.name, status=org.status)
            for org in org_context.accessible
        ],
    )


@router.post("/2fa/setup", response_model=TwoFASetupResponse)
async def setup_2fa(
    user: dict[str, Any] = Depends(current_login_user), db: AsyncSession = Depends(get_db)
) -> TwoFASetupResponse:
    try:
        result = await AuthService.setup_totp(db, user["id"])
    except ValueError as exc:
        raise HTTPException(400, _auth_error("totp setup rejected", exc)) from exc
    return TwoFASetupResponse(**result)


@router.post("/2fa/verify", response_model=dict)
async def verify_2fa(
    data: TwoFAVerifyRequest,
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> dict[str, str]:
    try:
        await AuthService.enable_totp(db, user["id"], data.totp_code, redis=redis)
    except LoginSessionUnavailableError:
        raise HTTPException(400, "TOTP 验证码错误") from None
    except ValueError as exc:
        raise HTTPException(400, _auth_error("totp enable rejected", exc)) from exc
    return {"status": "ok", "msg": "2FA 已启用"}


@router.post("/2fa/disable", response_model=dict)
async def disable_2fa(
    data: TwoFAVerifyRequest,
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> dict[str, str]:
    try:
        await AuthService.disable_totp(db, user["id"], data.totp_code, redis=redis)
    except LoginSessionUnavailableError:
        raise HTTPException(400, "TOTP 验证码错误") from None
    except ValueError as exc:
        raise HTTPException(400, _auth_error("totp disable rejected", exc)) from exc
    return {"status": "ok", "msg": "2FA 已禁用"}


@router.post("/password/change", response_model=dict)
async def change_password(
    data: ChangePasswordRequest,
    user: dict[str, Any] = Depends(current_login_user),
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
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await AuthService.create_api_key(db, user["id"], data.name)


@router.get("/apikeys", response_model=list[ApiKeyListResponse])
async def list_api_keys(
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_read_db),
) -> list[dict[str, Any]]:
    """只列当前用户自己的 API Key。不返回 secret 或其哈希。仅限登录会话。"""

    return await AuthService.list_api_keys(db, user["id"])


@router.delete("/apikeys/{key_id}", response_model=dict, dependencies=[Depends(audit_reason, scope="function")])
async def revoke_api_key(
    key_id: str,
    user: dict[str, Any] = Depends(current_login_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """吊销当前用户自己的 API Key。他人或不存在的 key 返回 404。仅限登录会话。"""

    revoked = await AuthService.revoke_api_key(db, user["id"], key_id)
    if not revoked:
        raise HTTPException(status_code=404, detail="API Key 不存在")
    return {"status": "ok"}


@users_router.get("/users/", response_model=UserDirectoryListResponse)
async def list_tenant_users(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> UserDirectoryListResponse:
    """租户用户目录：LoginACL、资产授权、用户组、工单与通知订阅等管理面板共用。

    仅管理/配置权限可访问（默认 assets:read 不再放行），未授权统一 404 USERS_NOT_FOUND。
    只返回本租户活跃用户，不含密码哈希；按 username asc, id asc 稳定排序并分页。
    """
    _require_users_directory(user)
    actor_scope = actor_scope_from_user(user)
    base = scoped_select(User, actor_scope).where(User.is_active.is_(True))
    total = await db.scalar(select(func.count()).select_from(base.subquery())) or 0
    result = await db.execute(
        base.order_by(User.username.asc(), User.id.asc()).limit(limit).offset(offset)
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
    return UserDirectoryListResponse(items=items, total=total, limit=limit, offset=offset)


# 用户目录只服务确实需要枚举用户的管理/配置面板：LoginACL（acl:read）、用户组
# （rbac:read/rbac:manage）、工单审批（workflow:admin）、WebHook/通知订阅
# （webhooks:*、notifications:*）与资产授权（assets:write）。system_admin 经显式
# 权限集合命中这些权限；legacy ``admin`` 已在认证/resolver 边界展开，不再作通配。
# 默认 assets:read 与空权限不再放行，避免普通用户枚举同事目录。
_USERS_DIRECTORY_PERMISSIONS = frozenset(
    {
        "acl:read",
        "rbac:read",
        "rbac:manage",
        "workflow:admin",
        "webhooks:read",
        "webhooks:write",
        "notifications:read",
        "notifications:write",
        "assets:write",
    }
)


def _require_users_directory(user: dict[str, Any]) -> None:
    permissions = user.get("permissions", [])
    if any(permission in _USERS_DIRECTORY_PERMISSIONS for permission in permissions):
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
        async with password_verification_slot(redis, data.username):
            return await _create_login_request_ticket(data, request, db)
    except LoginRateLimitError as exc:
        raise_for_login_rate_limit(exc)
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

    user = await _tenant_login_user(db, data)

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
    response: Response | None = None,
    extra: dict[str, Any] | None = None,
) -> TokenResponse:
    """8 个登录签发点的唯一出口。刷新令牌不走这里。

    ``response`` 是 FastAPI 注入的响应对象：直接把令牌对交付给客户端的入口
    （口令/2FA/通行密钥/安全密钥登录）必须传，成功签发时同步写 refresh
    cookie。SSO 回调把令牌存进一次性票据、由 exchange 交付，回调不传
    response，cookie 在 exchange 响应上写。
    """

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
    if response is not None:
        set_refresh_cookie(response, refresh_token)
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

    # 先取版本再解析权限：解析期间发生的权限变更会让版本前进，旧快照在认证时
    # 因版本不一致被重解析；反过来则可能把过期快照标成最新版本。
    version_result = await db.execute(
        select(User.permissions_version).where(User.id == user.id)
    )
    perm_ver = int(version_result.scalar_one_or_none() or 0)
    group_ids = await resolve_enabled_group_ids(db, user_id=user.id, tenant_id=tenant_id)
    # E-5d：登录/refresh 按当前有效激活组织解析权限并重签上下文。
    org_context = await resolve_organization_context(
        db, user=user, tenant_id=tenant_id, group_ids=group_ids
    )
    effective = await RbacResolver.resolve(
        db,
        actor_scope=rbac_scope_from_user(
            {
                "id": user.id,
                "tenant_id": tenant_id,
                "active_organization_id": org_context.active_organization_id,
                "team_id": org_context.team_id,
                "project_id": org_context.project_id,
            }
        ),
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
        "perm_ver": perm_ver,
        # E-5d：签发时的有效激活组织快照标记，仅供认证边界做一致性比较以触发重解析，
        # 绝不作为授权依据（授权永远用 DB 解析出的有效激活组织）。组织停用/绑定撤销
        # 使有效激活组织变化（含回退 null）时，旧令牌下一次请求据此重解析，不沿用旧权限。
        "org_ctx": org_context.active_organization_id,
    }
    if extra:
        token_data.update(extra)
    return token_data
