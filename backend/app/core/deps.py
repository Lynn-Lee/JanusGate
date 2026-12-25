"""
FastAPI 公共 Depends 依赖：用户认证 + 权限校验。
使用 JWT + Redis 黑名单，恒定时间比较。
JWT 权限快照带 ``perm_ver`` 权限版本（B-3）：与用户行 ``permissions_version``
不一致时服务端实时重解析 RBAC 权限，授予/收回下一次请求即生效，不沿用旧快照。
也支持 ``X-API-Key: <key_id>:<secret>`` 请求头：API Key 路径实时解析 RBAC 权限，
不走 JWT 黑名单/截止线；只要带了 Authorization 头就只走 JWT，绝不回退 API Key。
凭据/身份管理自服务路由（API Key、MFA、安全密钥、通行密钥、改密）用
``current_login_user``，它拒绝 API Key，防止泄露的脚本凭据接管账号登录能力。
登出用 ``logout_user``：允许过期 access token，但仍校验签名与会话归属。
"""
import asyncio
import hmac
import json
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, Header, HTTPException, WebSocket, WebSocketException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal, get_read_db
from app.core.redis import create_redis_client
from app.core.security import decode_token, decode_token_allow_expired
from app.models.user import User
from app.rbac.permissions import (
    LEGACY_ADMIN_PERMISSION,
    expand_legacy_admin_permissions,
    require_permission_or_403,
)
from app.rbac.repository import ensure_default_user_binding, ensure_superuser_binding
from app.rbac.resolver import RbacResolver
from app.services.auth import AuthService
from app.services.login_sessions import (
    LoginSessionUnavailableError,
    load_login_session,
    read_token_block_flags,
)
from app.services.organization_context import (
    rbac_scope_from_user,
    resolve_organization_context,
)
from app.services.user_groups import resolve_enabled_group_ids

# 登记安全密钥时保留的当前登录会话 id。值是「截止线秒:会话 id」，不是令牌。
KEPT_LOGIN_SESSION_PREFIX = "jwt:kept-session:"

# 服务端写入的认证方式标记。JWT 路径不带此标记；current_login_user 据此拒绝 API Key。
API_KEY_AUTH_METHOD = "api_key"

security_scheme = HTTPBearer(auto_error=False)

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="无法验证凭据",
)


async def require_ws_origin(websocket: WebSocket) -> None:
    origins = websocket.headers.getlist("origin")
    if not origins:
        return
    host = websocket.headers.get("host", "").lower()
    origin = origins[0].lower()
    if len(origins) == 1 and origin.startswith(("http://", "https://")):
        if host and origin in (f"http://{host}", f"https://{host}"):
            return
        config = getattr(websocket.app.state, "gateway", None)
        origins_allowed = config.config.CORS_ORIGINS if config else settings.CORS_ORIGINS
        if any(origin == allowed.lower().rstrip("/") for allowed in origins_allowed):
            return
    raise WebSocketException(code=4403)


async def websocket_ticket(websocket: WebSocket) -> str:
    """Authenticate before handing the socket to any stream parser."""
    await websocket.accept()
    try:
        frame = await asyncio.wait_for(websocket.receive(), timeout=5)
        text = frame.get("text")
        if isinstance(text, str) and len(text) <= 1024:
            message = json.loads(text)
            if isinstance(message, dict) and message.get("type") == "auth":
                ticket = message.get("ticket")
                if isinstance(ticket, str) and 0 < len(ticket) <= 512 and ticket.isascii():
                    return ticket
    except (TimeoutError, ValueError, RecursionError):
        raise WebSocketException(code=4401) from None
    raise WebSocketException(code=4401)


async def get_redis() -> AsyncGenerator[Redis, None]:
    r = create_redis_client()
    try:
        yield r
    finally:
        await r.aclose()


async def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security_scheme),
    db: AsyncSession = Depends(get_read_db),
    redis: Redis = Depends(get_redis),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict[str, Any]:
    """通用认证：JWT 登录会话或 API Key。

    严格语义：只要带了 ``Authorization`` 头（哪怕 Basic/空/非 Bearer），就只走
    JWT 路径，绝不回退 API Key；非 Bearer 或空值直接 401。只有完全没有
    ``Authorization`` 头时才允许 ``X-API-Key``。凭据管理类自服务路由请改用
    ``current_login_user``，它拒绝 API Key。
    """

    if credentials is not None:
        return await _jwt_user(credentials.credentials, db, redis)
    # 带了 Authorization 头但不是可用 Bearer（Basic/空/畸形/纯空白）：严格不回退 API Key。
    # 缺失头时 FastAPI 给 None；存在但空/空白给 str，据此区分。
    if isinstance(authorization, str):
        raise _UNAUTHORIZED
    if isinstance(x_api_key, str) and x_api_key:
        return await _api_key_user(x_api_key)
    raise _UNAUTHORIZED


async def current_login_user(
    user: dict[str, Any] = Depends(current_user),
) -> dict[str, Any]:
    """只接受 JWT 登录会话，拒绝 API Key。

    凭据/身份管理自服务路由（API Key 管理、TOTP/短信/邮件 MFA、安全密钥、
    通行密钥、改密等）必须用本依赖：泄露的 API Key 不能铸造新 key、启用攻击者
    自有第二因子或登记/删除安全密钥来持久化接管账号。``auth_method`` 标记由
    服务端在 ``_api_key_user`` 写入，JWT 路径不带该标记，客户端无法伪造
    （``current_user`` 只从签名令牌/数据库取固定字段，不回传任意 payload 字段）。
    """

    if user.get("auth_method") == API_KEY_AUTH_METHOD:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API Key 不能管理登录凭据，请使用登录会话",
        )
    return user


async def logout_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(security_scheme),
    db: AsyncSession = Depends(get_read_db),
    redis: Redis = Depends(get_redis),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> dict[str, Any]:
    """登出专用认证：允许已过期的 access token 吊销自己的 sid。

    仍校验 JWT 签名、算法、令牌类型与用户 active 状态，只放宽 exp 检查；
    sid 取自签名令牌，Redis 会话记录还在时额外校验用户与租户归属，不匹配
    返回 401。伪造签名、无凭证、非 access 类型、已拉黑/已吊销会话、停用
    用户都返回 401，不泄露细节。口令/安全密钥截止线不阻断登出：效果只是
    吊销调用方自己的会话。API Key 路径与 current_user 一致（无 sid，安全
    空操作）。Redis 读失败返回 401。
    """

    if credentials is not None:
        return await _logout_jwt_user(credentials.credentials, db, redis)
    if isinstance(authorization, str):
        raise _UNAUTHORIZED
    if isinstance(x_api_key, str) and x_api_key:
        return await _api_key_user(x_api_key)
    raise _UNAUTHORIZED


async def _logout_jwt_user(token: str, db: AsyncSession, redis: Redis) -> dict[str, Any]:
    try:
        payload = decode_token_allow_expired(token)
    except Exception:
        raise _UNAUTHORIZED from None

    if payload.get("type") != "access" or payload.get("requires_2fa"):
        raise _UNAUTHORIZED
    jti = payload.get("jti")
    if not jti:
        raise _UNAUTHORIZED
    sid = _token_sid(payload)
    try:
        blacklisted, sid_revoked = await read_token_block_flags(redis, jti=str(jti), sid=sid)
    except LoginSessionUnavailableError:
        raise _UNAUTHORIZED from None
    if blacklisted or sid_revoked:
        raise _UNAUTHORIZED

    user_id = payload.get("sub")
    if not user_id:
        raise _UNAUTHORIZED
    try:
        numeric_user_id = int(user_id)
    except (TypeError, ValueError):
        raise _UNAUTHORIZED from None
    result = await db.execute(select(User).where(User.id == numeric_user_id))
    db_user = result.scalar_one_or_none()
    if not db_user or not db_user.is_active:
        raise _UNAUTHORIZED

    tenant_id = getattr(db_user, "tenant_id", None) or "default"
    if sid:
        try:
            session = await load_login_session(redis, sid)
        except LoginSessionUnavailableError:
            raise _UNAUTHORIZED from None
        # 会话记录还在时校验归属；记录已随 TTL 消失时，签名本身已证明 sid 属于该用户。
        if session is not None and (
            str(session.get("user_id") or "") != str(db_user.id)
            or str(session.get("tenant_id") or "") != str(tenant_id)
        ):
            raise _UNAUTHORIZED

    authenticated: dict[str, Any] = {
        "id": db_user.id,
        "username": db_user.username,
        "tenant_id": tenant_id,
        "permissions": payload.get("permissions", []),
    }
    if sid:
        authenticated["sid"] = sid
    return authenticated


async def _jwt_user(
    token: str,
    db: AsyncSession,
    redis: Redis,
) -> dict[str, Any]:
    try:
        payload = decode_token(token)
    except Exception:
        raise _UNAUTHORIZED from None

    if payload.get("type") != "access" or payload.get("requires_2fa"):
        raise _UNAUTHORIZED

    jti = payload.get("jti")
    if not jti:
        raise _UNAUTHORIZED
    sid = _token_sid(payload)
    try:
        blacklisted, sid_revoked = await read_token_block_flags(redis, jti=str(jti), sid=sid)
    except LoginSessionUnavailableError:
        raise _UNAUTHORIZED from None
    if blacklisted or sid_revoked:
        raise _UNAUTHORIZED

    user_id = payload.get("sub")
    if not user_id:
        raise _UNAUTHORIZED

    result = await db.execute(select(User).where(User.id == int(user_id)))
    db_user = result.scalar_one_or_none()
    if not db_user or not db_user.is_active:
        raise _UNAUTHORIZED

    issued_at = _coerce_timestamp(payload.get("iat"))
    if password_change_rejects_issued_token(
        issued_at=issued_at,
        password_changed_at=getattr(db_user, "password_changed_at", None),
    ):
        raise _UNAUTHORIZED
    if await session_revocation_rejects_issued_token(
        redis,
        user_id=db_user.id,
        issued_at=issued_at,
        sessions_revoked_at=getattr(db_user, "sessions_revoked_at", None),
        session_id=login_session_id(payload),
    ):
        raise _UNAUTHORIZED

    tenant_id = getattr(db_user, "tenant_id", None) or "default"
    # 只信成员表；忽略 JWT 中可能被伪造的 group_ids。
    group_ids = await resolve_enabled_group_ids(
        db, user_id=db_user.id, tenant_id=tenant_id
    )
    # E-5d：每次认证从库解析有效激活组织，不信任 JWT 中的组织声明。
    org_context = await resolve_organization_context(
        db, user=db_user, tenant_id=tenant_id, group_ids=group_ids
    )
    resolver_scope = rbac_scope_from_user(
        {
            "id": db_user.id,
            "tenant_id": tenant_id,
            "active_organization_id": org_context.active_organization_id,
            "team_id": org_context.team_id,
            "project_id": org_context.project_id,
        }
    )
    permissions = payload.get("permissions", [])
    menu_permissions = payload.get("menu_permissions")
    # B-3 权限即时性：perm_ver 与用户行版本不一致（含缺失/非法声明的旧令牌）时
    # 实时重解析当前权限，不沿用过期快照；授予与收回都在下一次请求生效。
    # 菜单键与权限同版本快照：旧令牌缺 menu_permissions 声明时同样重解析。
    # E-5d：存在激活组织时总是按当前组织上下文重解析；此外比对签发时的组织快照
    # 标记 org_ctx 与 DB 有效激活组织——缺声明（升级前旧令牌）或不一致（含组织停用/
    # 绑定撤销使激活组织回退 null）即重解析，杜绝沿用旧组织权限快照（与 B-3 处理缺
    # perm_ver/menu 声明一致）。org_ctx 仅作一致性比较，绝不信任其授权。
    token_version = payload.get("perm_ver")
    current_version = int(getattr(db_user, "permissions_version", None) or 0)
    if (
        not isinstance(token_version, int)
        or isinstance(token_version, bool)
        or token_version != current_version
        or not isinstance(menu_permissions, list)
        or org_context.active_organization_id is not None
        or "org_ctx" not in payload
        or payload.get("org_ctx") != org_context.active_organization_id
    ):
        effective = await RbacResolver.resolve(
            db,
            actor_scope=resolver_scope,
            group_ids=group_ids,
            is_superuser=bool(db_user.is_superuser),
        )
        permissions = list(effective.permissions)
        menu_permissions = list(effective.menu_permissions)
    # 兼容边界：历史 JWT 快照可能只含 legacy ``admin``（perm_ver 仍一致走快路径）。
    # 用同一集中展开补齐显式完整集合，避免升级后旧令牌管理员突然失权；保留标记。
    if LEGACY_ADMIN_PERMISSION in permissions:
        permissions = list(expand_legacy_admin_permissions(permissions))
    authenticated: dict[str, Any] = {
        "id": db_user.id,
        "username": db_user.username,
        "tenant_id": tenant_id,
        "organization_id": org_context.organization_id,
        "team_id": org_context.team_id,
        "project_id": org_context.project_id,
        "active_organization_id": org_context.active_organization_id,
        "permissions": permissions,
        "menu_permissions": list(menu_permissions),
        "group_ids": list(group_ids),
    }
    if sid:
        authenticated["sid"] = sid
    return authenticated


async def _api_key_user(raw_key: str) -> dict[str, Any]:
    """``X-API-Key: <key_id>:<secret>`` 认证。

    写 ``last_used_at`` 与补齐角色绑定都落写库，所以这里自管 writer 会话，
    不把 ``get_db`` 加进 ``current_user`` 签名（读路由的读写分离门禁依赖它）。
    权限实时解析，与登录签发同一套 RbacResolver；API Key 不受登录 ACL、
    JWT 黑名单与口令/安全密钥截止线影响，吊销靠 ``is_active``。
    """

    key_id, separator, secret = raw_key.partition(":")
    key_id = key_id.strip()
    secret = secret.strip()
    if not separator or not key_id or not secret:
        raise _UNAUTHORIZED
    async with AsyncSessionLocal() as session:
        user = await AuthService.verify_api_key(session, key_id, secret)
        if user is None:
            raise _UNAUTHORIZED
        principal = await resolve_principal(session, user)
    return {**principal, "auth_method": API_KEY_AUTH_METHOD}


async def resolve_principal(session: AsyncSession, user: User) -> dict[str, Any]:
    """按数据库当前状态解析租户、用户组、组织与 RBAC 权限。需要写库会话。"""

    tenant_id = getattr(user, "tenant_id", None) or "default"
    if user.is_superuser:
        await ensure_superuser_binding(session, tenant_id=tenant_id, user_id=str(user.id))
    else:
        await ensure_default_user_binding(session, tenant_id=tenant_id, user_id=str(user.id))
    group_ids = await resolve_enabled_group_ids(session, user_id=user.id, tenant_id=tenant_id)
    org_context = await resolve_organization_context(
        session, user=user, tenant_id=tenant_id, group_ids=group_ids
    )
    effective = await RbacResolver.resolve(
        session,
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
    return {
        "id": user.id,
        "username": user.username,
        "tenant_id": tenant_id,
        "organization_id": org_context.organization_id,
        "team_id": org_context.team_id,
        "project_id": org_context.project_id,
        "active_organization_id": org_context.active_organization_id,
        "permissions": list(effective.permissions),
        "menu_permissions": list(effective.menu_permissions),
        "group_ids": list(group_ids),
        "auth_method": API_KEY_AUTH_METHOD,
    }


def require_permission(perm: str) -> Callable[[dict[str, Any]], Any]:
    async def checker(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        require_permission_or_403(user, perm)
        return user

    return checker


def timing_safe_compare(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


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


def _epoch_seconds(value: datetime) -> int:
    coerced = _coerce_datetime(value)
    if coerced is None:
        return 0
    return int(coerced.timestamp())


def _token_sid(payload: dict[str, Any]) -> str | None:
    """令牌上的登录会话 id。没有 ``sid`` 时返回 None，不把 ``jti`` 当成会话。"""

    sid = payload.get("sid")
    if isinstance(sid, str) and sid.strip():
        return sid.strip()
    return None


def login_session_id(payload: dict[str, Any]) -> str | None:
    """登录会话的唯一 id。优先用会话 id ``sid``，没有时退回这枚令牌自己的 ``jti``。"""

    sid = payload.get("sid")
    if isinstance(sid, str) and sid.strip():
        return sid.strip()
    jti = payload.get("jti")
    if isinstance(jti, str) and jti.strip():
        return jti.strip()
    return None


def password_change_rejects_issued_token(
    *,
    issued_at: datetime | None,
    password_changed_at: datetime | None,
) -> bool:
    """口令变更截止线是否作废这枚登录令牌。

    早于 ``password_changed_at`` 的访问令牌和 refresh 不能再用。
    没有签发时间时返回 True。登记安全密钥不改这个字段。

    JWT ``iat`` 被 PyJWT 截断到整秒，而真实 PG 的 ``now()`` 带微秒；把截止线对齐到
    整秒再比较，避免建用户/改密后同一秒内签发的令牌被误拒（覆盖含微秒的存量行）。
    跨秒语义不变：早于截止线所在秒的令牌仍被拒绝。
    """

    if issued_at is None:
        return True
    changed = _coerce_datetime(password_changed_at)
    if changed is not None:
        changed = changed.replace(microsecond=0)
    return bool(changed and issued_at < changed)


async def session_revocation_rejects_issued_token(
    redis: Redis,
    *,
    user_id: int | str,
    issued_at: datetime | None,
    sessions_revoked_at: datetime | None,
    session_id: str | None,
) -> bool:
    """安全密钥登记的会话截止线是否作废这枚登录令牌。

    早于 ``sessions_revoked_at`` 的访问令牌和 refresh 默认作废。只有 Redis 里的
    保留记录对上这次截止线，且令牌的会话 id 相同，才继续有效。Redis 不可用、
    记录缺失或已过期时返回 True。记录缺失只影响截止线之前签发的令牌：当前会话
    也要重新登录，已作废的令牌不会恢复。没有登记过截止线，或令牌不早于截止线时
    返回 False。截止线对齐到整秒比较，与 JWT ``iat`` 的整秒粒度一致（正常登记写入
    的截止线本就是整秒，此处对含微秒的存量/带外写入行同样成立）。
    """

    revoked_at = _coerce_datetime(sessions_revoked_at)
    if revoked_at is not None:
        revoked_at = revoked_at.replace(microsecond=0)
    if issued_at is None or revoked_at is None or issued_at >= revoked_at:
        return False
    try:
        raw = await redis.get(f"{KEPT_LOGIN_SESSION_PREFIX}{user_id}")
    except Exception:
        return True
    if raw is None or not session_id:
        return True
    text = raw.decode() if isinstance(raw, bytes) else str(raw)
    cutoff_text, separator, kept_id = text.partition(":")
    if not separator or not kept_id:
        return True
    try:
        cutoff_epoch = int(cutoff_text)
    except ValueError:
        return True
    if revoked_at.microsecond != 0 or _epoch_seconds(revoked_at) != cutoff_epoch:
        return True
    return kept_id != session_id


def keep_record_ttl_seconds() -> int:
    """保留记录至少覆盖一枚 refresh 的完整寿命。"""

    return settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60


async def remember_current_login_session(
    redis: Redis,
    *,
    user_id: int,
    session_id: str,
    cutoff: datetime,
) -> None:
    """记住当前登录会话 id，供截止线校验放行这一次会话的访问令牌和 refresh。

    值是截止线的 Unix 秒和会话 id，不含令牌。写入失败时抛出异常，调用方仍应
    推进截止线，让当前会话也重新登录。
    """

    await redis.set(
        f"{KEPT_LOGIN_SESSION_PREFIX}{user_id}",
        f"{_epoch_seconds(cutoff)}:{session_id}",
        ex=keep_record_ttl_seconds(),
    )


async def forget_kept_login_session(redis: Redis, *, user_id: int) -> None:
    """去掉登记时写下的会话 id。登记事务回滚时调用，避免留下无效豁免。"""

    await redis.delete(f"{KEPT_LOGIN_SESSION_PREFIX}{user_id}")
