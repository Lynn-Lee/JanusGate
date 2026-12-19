"""登录限流。计数在 Redis，按固定 60 秒窗口分桶。

用户名维度只在校验失败后加一，检查放在校验之前。IP 维度统计每一次尝试。
Redis 不可用时拒绝，不把异常变成 500。
"""

from __future__ import annotations

import hashlib
import time
import unicodedata
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, NoReturn

from fastapi import HTTPException, Request, status
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.api.audits.schemas import AuditCategory, AuditSeverity, TypedAuditLogCreate
from app.api.audits.typed import record_typed_event, write_audit_after_commit
from app.core.config import settings
from app.observability.metrics import metrics_registry
from app.services.login_sessions import ATTEMPTED_USERNAME_LIMIT, client_ip

WINDOW_SECONDS = 60
RATE_LIMIT_DETAIL = "尝试过于频繁，请稍后再试"
UNAVAILABLE_DETAIL = "暂时无法登录"

# 用户名并发口令校验预占键的短 TTL；finally 释放，进程崩溃时由 TTL 兜底清理。
INFLIGHT_TTL_SECONDS = 60

# 单条 Lua 原子完成 INCR + 首次设置 TTL，避免 INCR/EXPIRE 两条命令之间留下无 TTL 键。
_INCR_WITH_TTL_LUA = (
    "local c = redis.call('INCR', KEYS[1]) "
    "if c == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end "
    "return c"
)
# 原子递减预占计数；归零即删键，不残留。
_DECR_INFLIGHT_LUA = (
    "local c = redis.call('DECR', KEYS[1]) "
    "if c <= 0 then redis.call('DEL', KEYS[1]) end "
    "return c"
)

_REDIS_DOWN = (ConnectionError, OSError, TimeoutError, RedisConnectionError, RedisTimeoutError, RedisError)


class LoginRateLimitError(Exception):
    """限流或计数存储不可用。调用方转成 429 / 503，或 SSO 失败跳转。"""


class LoginRateLimitExceededError(LoginRateLimitError):
    """当前窗口已经超过用户名或 IP 限额。"""


class LoginRateLimitUnavailableError(LoginRateLimitError):
    """Redis 不可用。拒绝登录。"""


def normalize_login_username(username: str) -> str:
    """与 LDAP 登录同一套归一：NFKC、去首尾空白、大小写折叠。"""

    return unicodedata.normalize("NFKC", username).strip().casefold()


def mfa_attempt_username(token: str) -> str | None:
    """从尚未消费的 MFA 票据里取待验证用户名。票据无效时返回 None，不查库。"""

    payload = _mfa_payload(token)
    if payload is None:
        return None
    raw = payload.get("username")
    if isinstance(raw, str) and raw:
        return raw
    return None


def mfa_attempt_method(token: str, default: str) -> str:
    payload = _mfa_payload(token)
    if payload is None:
        return default
    method = payload.get("mfa_method")
    if isinstance(method, str) and method:
        return method
    return default


def username_rate_key(username: str) -> str:
    return _user_key(normalize_login_username(username))


def ip_rate_key(ip: str) -> str:
    return _ip_key(ip)


def raise_for_login_rate_limit(exc: LoginRateLimitError) -> NoReturn:
    """JSON 登录入口共用这一处，保证 429 的状态码、正文和 Retry-After 一致。"""

    if isinstance(exc, LoginRateLimitUnavailableError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=UNAVAILABLE_DETAIL,
        ) from None
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=RATE_LIMIT_DETAIL,
        headers={"Retry-After": str(WINDOW_SECONDS)},
    ) from None


async def guard_json_login(
    redis: Redis,
    request: Request,
    *,
    method: str,
    username: str | None,
) -> None:
    try:
        await consume_login_attempt(redis, request, method=method, username=username)
    except LoginRateLimitError as exc:
        raise_for_login_rate_limit(exc)


async def login_attempt_blocked(
    redis: Redis,
    request: Request,
    *,
    method: str,
) -> bool:
    """SSO 回调。超限或 Redis 不可用都视为登录失败，由调用方跳回登录页。"""

    try:
        await consume_login_attempt(redis, request, method=method, username=None)
    except LoginRateLimitError:
        return True
    return False


async def record_username_failure_or_reject(redis: Redis, username: str) -> None:
    """校验已经失败。计数写不进去就拒绝，避免 Redis 故障时继续放行。"""

    try:
        await note_username_failure(redis, username)
    except LoginRateLimitUnavailableError as exc:
        raise_for_login_rate_limit(exc)


async def consume_login_attempt(
    redis: Redis,
    request: Request,
    *,
    method: str,
    username: str | None,
) -> None:
    """先看用户名失败桶，再把这次 IP 尝试加一。任一维度超限则拒绝。"""

    ip = client_ip(request)
    normalized: str | None = None
    user_over = False
    if username is not None:
        normalized = normalize_login_username(username)
        user_count = await _read_count(redis, _user_key(normalized))
        user_over = user_count >= _limit(settings.RATE_LIMIT_LOGIN_PER_MINUTE)
    ip_count = await _add(redis, _ip_key(ip), WINDOW_SECONDS)
    ip_over = ip_count > _limit(settings.RATE_LIMIT_LOGIN_IP_PER_MINUTE)
    if not user_over and not ip_over:
        return
    await _record_limited(
        redis,
        method=method,
        username=username or "",
        ip=ip,
        normalized=normalized,
        user_over=user_over,
        ip_over=ip_over,
    )
    raise LoginRateLimitExceededError


async def note_username_failure(redis: Redis, username: str) -> None:
    await _add(redis, _user_key(normalize_login_username(username)), WINDOW_SECONDS)


def _mfa_payload(token: str) -> dict[str, Any] | None:
    from app.core.security import decode_token

    try:
        payload = decode_token(token)
    except Exception:
        return None
    if payload.get("type") != "mfa" or not payload.get("requires_2fa"):
        return None
    return payload


def _now() -> float:
    return time.time()


def _bucket() -> int:
    return int(_now() // WINDOW_SECONDS)


def _limit(value: int) -> int:
    if value < 0:
        return 0
    return value


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _user_key(normalized: str) -> str:
    return f"login-rl:user:{_digest(normalized)}:{_bucket()}"


def _ip_key(ip: str) -> str:
    return f"login-rl:ip:{_digest(ip)}:{_bucket()}"


def _reject_key(dimension: str, identity: str) -> str:
    return f"login-rl:rej:{dimension}:{_digest(identity)}:{_bucket()}"


async def _read_count(redis: Redis, key: str) -> int:
    try:
        raw = await redis.get(key)
    except _REDIS_DOWN as exc:
        raise LoginRateLimitUnavailableError from exc
    if raw is None:
        return 0
    if isinstance(raw, bytes):
        raw = raw.decode()
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise LoginRateLimitUnavailableError from exc


async def _add(redis: Redis, key: str, ttl: int) -> int:
    # 生产 Redis 走单条 Lua 原子 INCR+EXPIRE；测试桩无 eval 时退回 incr/expire 或 get/set。
    eval_fn = getattr(redis, "eval", None)
    if eval_fn is not None:
        try:
            return int(await eval_fn(_INCR_WITH_TTL_LUA, 1, key, str(ttl)))
        except _REDIS_DOWN as exc:
            raise LoginRateLimitUnavailableError from exc
    incr = getattr(redis, "incr", None)
    try:
        if incr is None:
            return await _add_get_set(redis, key, ttl)
        count = int(await incr(key))
        if count == 1:
            expire = getattr(redis, "expire", None)
            if expire is not None:
                await expire(key, ttl)
        return count
    except LoginRateLimitUnavailableError:
        raise
    except _REDIS_DOWN as exc:
        raise LoginRateLimitUnavailableError from exc


def _inflight_key(normalized: str) -> str:
    return f"login-rl:inflight:{_digest(normalized)}"


async def _decr_inflight(redis: Redis, key: str) -> None:
    eval_fn = getattr(redis, "eval", None)
    if eval_fn is not None:
        await eval_fn(_DECR_INFLIGHT_LUA, 1, key)
        return
    decr = getattr(redis, "decr", None)
    if decr is not None:
        await decr(key)
        return
    count = await _read_count(redis, key)
    if count <= 1:
        delete = getattr(redis, "delete", None)
        if delete is not None:
            await delete(key)
        return
    await redis.set(key, str(count - 1), ex=INFLIGHT_TTL_SECONDS)


async def _release_inflight(redis: Redis, key: str) -> None:
    # 释放是最佳努力：Redis 故障时由短 TTL 兜底，不把已成功的登录变成 503。
    try:
        await _decr_inflight(redis, key)
    except (LoginRateLimitUnavailableError, *_REDIS_DOWN):
        return


@asynccontextmanager
async def password_verification_slot(redis: Redis, username: str) -> AsyncIterator[None]:
    """口令/LDAP/RADIUS 校验前对用户名做原子并发预占（C-8 第 35 条）。

    同一用户名同时在飞的口令校验数不超过 ``RATE_LIMIT_LOGIN_PER_MINUTE``，消除并发
    bcrypt 超限。预占键独立于失败桶（只计失败、成功不加的语义不变）：成功或失败都在
    finally 释放预占；失败仍由调用方计入失败桶。超限抛 ``LoginRateLimitExceededError``
    （调用方转 429），Redis 不可用抛 ``LoginRateLimitUnavailableError``（转 503）。
    """

    key = _inflight_key(normalize_login_username(username))
    count = await _add(redis, key, INFLIGHT_TTL_SECONDS)
    if count > _limit(settings.RATE_LIMIT_LOGIN_PER_MINUTE):
        await _release_inflight(redis, key)
        metrics_registry.record_login_rate_limited()
        raise LoginRateLimitExceededError
    try:
        yield
    finally:
        await _release_inflight(redis, key)


async def _add_get_set(redis: Redis, key: str, ttl: int) -> int:
    count = await _read_count(redis, key) + 1
    try:
        await redis.set(key, str(count), ex=ttl)
    except _REDIS_DOWN as exc:
        raise LoginRateLimitUnavailableError from exc
    return count


async def _record_limited(
    redis: Redis,
    *,
    method: str,
    username: str,
    ip: str,
    normalized: str | None,
    user_over: bool,
    ip_over: bool,
) -> None:
    if user_over and normalized is not None:
        await _audit_once(
            redis,
            dimension="username",
            identity=normalized,
            method=method,
            username=username,
            ip=ip,
        )
    if ip_over:
        await _audit_once(
            redis,
            dimension="ip",
            identity=ip,
            method=method,
            username=username,
            ip=ip,
        )
    metrics_registry.record_login_rate_limited()


async def _audit_once(
    redis: Redis,
    *,
    dimension: str,
    identity: str,
    method: str,
    username: str,
    ip: str,
) -> None:
    try:
        rejected = await _add(redis, _reject_key(dimension, identity), WINDOW_SECONDS)
    except LoginRateLimitUnavailableError:
        return
    if rejected != 1:
        return
    attempted = username[:ATTEMPTED_USERNAME_LIMIT]
    await write_audit_after_commit(
        record_typed_event(
            category=AuditCategory.activity,
            payload=TypedAuditLogCreate(
                event_type="auth.login.rate_limited",
                action="auth.login.rate_limited",
                resource_type="user",
                resource_id="anonymous",
                severity=AuditSeverity.low,
                message="登录被限流",
                metadata={
                    "dimension": dimension,
                    "method": method,
                    "attempted_username": attempted,
                    "ip": ip,
                    "rejected_count": rejected,
                    "status": "rate_limited",
                },
            ),
            actor={
                "id": "anonymous",
                "username": attempted,
                "tenant_id": "default",
            },
        ),
        message_id="",
        job_type="auth.login.rate_limited",
    )
