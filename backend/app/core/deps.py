"""
FastAPI 公共 Depends 依赖：用户认证 + 权限校验。
使用 JWT + Redis 黑名单，恒定时间比较。
"""
import hmac
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_read_db
from app.core.redis import create_redis_client
from app.core.security import decode_token
from app.models.user import User
from app.services.user_groups import resolve_enabled_group_ids

# 登记安全密钥时保留的当前登录会话 id。值是「截止线秒:会话 id」，不是令牌。
KEPT_LOGIN_SESSION_PREFIX = "jwt:kept-session:"

security_scheme = HTTPBearer()

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="无法验证凭据",
)


async def get_redis() -> AsyncGenerator[Redis, None]:
    r = create_redis_client()
    try:
        yield r
    finally:
        await r.aclose()


async def current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security_scheme),
    db: AsyncSession = Depends(get_read_db),
    redis: Redis = Depends(get_redis),
) -> dict[str, Any]:
    token = credentials.credentials
    try:
        payload = decode_token(token)
    except Exception:
        raise _UNAUTHORIZED from None

    if payload.get("type") != "access" or payload.get("requires_2fa"):
        raise _UNAUTHORIZED

    jti = payload.get("jti")
    if not jti:
        raise _UNAUTHORIZED
    blacklisted = await redis.get(f"jwt:blacklist:{jti}")
    if blacklisted:
        raise _UNAUTHORIZED

    user_id = payload.get("sub")
    if not user_id:
        raise _UNAUTHORIZED

    result = await db.execute(select(User).where(User.id == int(user_id)))
    db_user = result.scalar_one_or_none()
    if not db_user or not db_user.is_active:
        raise _UNAUTHORIZED

    issued_at = _coerce_timestamp(payload.get("iat"))
    if await password_change_rejects_issued_token(
        redis,
        user_id=db_user.id,
        issued_at=issued_at,
        password_changed_at=getattr(db_user, "password_changed_at", None),
        session_id=login_session_id(payload),
    ):
        raise _UNAUTHORIZED

    tenant_id = getattr(db_user, "tenant_id", None) or "default"
    # 只信成员表；忽略 JWT 中可能被伪造的 group_ids。
    group_ids = await resolve_enabled_group_ids(
        db, user_id=db_user.id, tenant_id=tenant_id
    )
    return {
        "id": db_user.id,
        "username": db_user.username,
        "tenant_id": tenant_id,
        "organization_id": getattr(db_user, "organization_id", None),
        "team_id": getattr(db_user, "team_id", None),
        "project_id": getattr(db_user, "project_id", None),
        "permissions": payload.get("permissions", []),
        "group_ids": list(group_ids),
    }


def require_permission(perm: str) -> Callable[[dict[str, Any]], Any]:
    async def checker(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        if perm not in user.get("permissions", []):
            raise HTTPException(status_code=403, detail=f"缺少权限: {perm}")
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


def login_session_id(payload: dict[str, Any]) -> str | None:
    """登录会话的唯一 id。优先用会话 id ``sid``，没有时退回这枚令牌自己的 ``jti``。"""

    sid = payload.get("sid")
    if isinstance(sid, str) and sid.strip():
        return sid.strip()
    jti = payload.get("jti")
    if isinstance(jti, str) and jti.strip():
        return jti.strip()
    return None


async def password_change_rejects_issued_token(
    redis: Redis,
    *,
    user_id: int | str,
    issued_at: datetime | None,
    password_changed_at: datetime | None,
    session_id: str | None = None,
) -> bool:
    """口令变更截止线是否作废这枚登录令牌。

    早于 ``password_changed_at`` 的访问令牌和 refresh 不能再用。安全密钥登记会把
    截止线拨到下一整秒，并在 Redis 记下当前会话 id；只有截止线就是那一整秒、
    且令牌的会话 id 与保留 id 相同，才继续有效。同一秒签发的其它会话也会作废。
    没有签发时间时返回 True。Redis 没有保留记录，或截止线已被另一次口令变更替换时，
    早于截止线的令牌一律作废。
    """

    if issued_at is None:
        return True
    changed = _coerce_datetime(password_changed_at)
    if changed is None or issued_at >= changed:
        return False
    raw = await redis.get(f"{KEPT_LOGIN_SESSION_PREFIX}{user_id}")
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
    if changed.microsecond != 0 or _epoch_seconds(changed) != cutoff_epoch:
        return True
    return kept_id != session_id


async def remember_current_login_session(
    redis: Redis,
    *,
    user_id: int,
    session_id: str,
    cutoff: datetime,
) -> None:
    """记住当前登录会话 id，供截止线校验放行这一次会话的访问令牌和 refresh。

    值是截止线的 Unix 秒和会话 id，不含令牌。保留时长与 refresh 相同。
    """

    ttl = settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60
    await redis.set(
        f"{KEPT_LOGIN_SESSION_PREFIX}{user_id}",
        f"{_epoch_seconds(cutoff)}:{session_id}",
        ex=ttl,
    )


async def forget_kept_login_session(redis: Redis, *, user_id: int) -> None:
    """去掉登记时写下的会话 id。登记事务回滚时调用，避免留下无效豁免。"""

    await redis.delete(f"{KEPT_LOGIN_SESSION_PREFIX}{user_id}")
