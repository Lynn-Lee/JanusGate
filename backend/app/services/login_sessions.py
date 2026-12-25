"""登录会话：Redis 登记、按 sid 吊销、活动日志。

不建表。会话键 ``login-session:{sid}``，租户索引 ``login-session-index:{tenant}``，
吊销键 ``jwt:revoked-sid:{sid}``。TTL 与 refresh 寿命相同。刷新成功时把会话键和
租户索引顺延到新 refresh 的寿命；键已经不在时按用户和租户补登记。刷新轮换用
``jwt:blacklist:{jti}`` 的 ``SET NX`` 原子拉黑旧 refresh；重用已拉黑的旧 refresh
按重用检测吊销整个 ``sid``。

集群模式下会话键和黑名单键不在同一个 slot，列表和吊销检查都按 key 分开 GET，
不用 MGET。单机模式把黑名单和 sid 吊销合并成一次 pipeline。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.api.audits.schemas import AuditCategory, AuditSeverity, TypedAuditLogCreate
from app.api.audits.typed import record_typed_event, write_audit_after_commit
from app.core.config import settings
from app.models.user import User

LOGIN_SESSION_PREFIX = "login-session:"
LOGIN_SESSION_INDEX_PREFIX = "login-session-index:"
REVOKED_SID_PREFIX = "jwt:revoked-sid:"
# TOTP 全局防重放键（C-8）：用户 ID + 验证码摘要，不存明文码。TTL 覆盖 ±1 时间窗。
TOTP_REPLAY_PREFIX = "totp:used:"
TOTP_REPLAY_TTL_SECONDS = 90
ATTEMPTED_USERNAME_LIMIT = 120
USER_AGENT_LIMIT = 300

_REDIS_DOWN = (ConnectionError, OSError, TimeoutError, RedisConnectionError, RedisTimeoutError, RedisError)


class LoginSessionUnavailableError(Exception):
    """Redis 不可用。调用方应返回 401 或 503，不要变成 500。"""


def session_ttl_seconds() -> int:
    return settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60


def client_ip(request: Request) -> str:
    """登录限流、活动日志和登录会话共用。

    ``TRUSTED_PROXY_CIDRS`` 为空时仍是 ``request.client.host``，不读 ``X-Forwarded-For``。
    配置后只从受信代理取转发头最右侧的非受信地址。
    """

    from app.services.client_address import resolve_client_ip

    return resolve_client_ip(request, settings.TRUSTED_PROXY_CIDRS)


def client_user_agent(request: Request) -> str:
    raw = request.headers.get("user-agent") or ""
    return raw[:USER_AGENT_LIMIT]


def session_key(sid: str) -> str:
    return f"{LOGIN_SESSION_PREFIX}{sid}"


def index_key(tenant_id: str) -> str:
    return f"{LOGIN_SESSION_INDEX_PREFIX}{tenant_id}"


def revoked_sid_key(sid: str) -> str:
    return f"{REVOKED_SID_PREFIX}{sid}"


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode()
    return str(value)


def _parse_members(raw: Any) -> list[str]:
    if raw is None:
        return []
    text = _text(raw)
    if not text or text[:1] not in "[":
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if str(item)]


async def _set_ex(redis: Redis, key: str, value: str, ttl: int) -> None:
    try:
        await redis.set(key, value, ex=ttl)
    except TypeError:
        await redis.set(key, value, ex=ttl, nx=False)


async def register_login_session(
    redis: Redis,
    *,
    sid: str,
    user: User,
    method: str,
    ip: str,
    user_agent: str,
    issued_at: datetime,
) -> None:
    tenant_id = str(getattr(user, "tenant_id", None) or "default")
    payload = {
        "sid": sid,
        "user_id": int(user.id),
        "username": str(user.username),
        "tenant_id": tenant_id,
        "method": method,
        "ip": ip,
        "user_agent": user_agent,
        "issued_at": issued_at.astimezone(UTC).isoformat(),
    }
    ttl = session_ttl_seconds()
    try:
        await _set_ex(redis, session_key(sid), json.dumps(payload), ttl)
        await _index_add(redis, tenant_id, sid, ttl)
    except _REDIS_DOWN as exc:
        raise LoginSessionUnavailableError from exc


def _payload_dict(raw: Any) -> dict[str, Any] | None:
    try:
        payload = json.loads(_text(raw))
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


async def _extend_key(redis: Redis, key: str, raw: Any, ttl: int) -> bool:
    """把已有键的 TTL 顺延到 ``ttl``。键在写入前消失时返回 False。"""

    expire = getattr(redis, "expire", None)
    if expire is not None:
        return bool(await expire(key, ttl))
    await _set_ex(redis, key, _text(raw), ttl)
    return True


async def refresh_login_session(
    redis: Redis,
    *,
    sid: str,
    user: User,
    ip: str,
    user_agent: str,
) -> None:
    """刷新成功后让这个 sid 继续覆盖新 refresh 的寿命。

    会话键还在时只顺延会话键和租户索引的 TTL，不改登记内容，也不另记一行。
    键不在，或内容不是会话记录时，按用户和租户补登记。Redis 失败抛出
    ``LoginSessionUnavailableError``，调用方不得签发新令牌。
    """

    ttl = session_ttl_seconds()
    key = session_key(sid)
    try:
        raw = await redis.get(key)
        payload = _payload_dict(raw) if raw is not None else None
        if payload is not None:
            extended = await _extend_key(redis, key, raw, ttl)
            if extended:
                tenant_id = str(
                    payload.get("tenant_id") or getattr(user, "tenant_id", None) or "default"
                )
                await _index_add(redis, tenant_id, sid, ttl)
                return
        await register_login_session(
            redis,
            sid=sid,
            user=user,
            method="",
            ip=ip,
            user_agent=user_agent,
            issued_at=datetime.now(UTC),
        )
    except LoginSessionUnavailableError:
        raise
    except _REDIS_DOWN as exc:
        raise LoginSessionUnavailableError from exc


async def _index_add(redis: Redis, tenant_id: str, sid: str, ttl: int) -> None:
    key = index_key(tenant_id)
    sadd = getattr(redis, "sadd", None)
    if sadd is not None:
        await sadd(key, sid)
        expire = getattr(redis, "expire", None)
        if expire is not None:
            await expire(key, ttl)
        return
    members = _parse_members(await redis.get(key))
    if sid not in members:
        members.append(sid)
    await _set_ex(redis, key, json.dumps(members), ttl)


async def _index_members(redis: Redis, tenant_id: str) -> list[str]:
    key = index_key(tenant_id)
    smembers = getattr(redis, "smembers", None)
    if smembers is not None:
        raw_members = await smembers(key)
        return [_text(item) for item in raw_members]
    return _parse_members(await redis.get(key))


async def _index_remove(redis: Redis, tenant_id: str, sid: str) -> None:
    key = index_key(tenant_id)
    srem = getattr(redis, "srem", None)
    if srem is not None:
        await srem(key, sid)
        return
    members = [item for item in _parse_members(await redis.get(key)) if item != sid]
    await _set_ex(redis, key, json.dumps(members), session_ttl_seconds())


async def load_login_session(redis: Redis, sid: str) -> dict[str, Any] | None:
    try:
        raw = await redis.get(session_key(sid))
    except _REDIS_DOWN as exc:
        raise LoginSessionUnavailableError from exc
    if raw is None:
        return None
    try:
        payload = json.loads(_text(raw))
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


async def list_login_sessions(redis: Redis, *, tenant_id: str) -> list[dict[str, Any]]:
    try:
        members = await _index_members(redis, tenant_id)
    except _REDIS_DOWN as exc:
        raise LoginSessionUnavailableError from exc
    found: list[dict[str, Any]] = []
    for sid in members:
        try:
            session = await load_login_session(redis, sid)
        except LoginSessionUnavailableError:
            raise
        if session is None or str(session.get("tenant_id") or "") != tenant_id:
            try:
                await _index_remove(redis, tenant_id, sid)
            except _REDIS_DOWN as exc:
                raise LoginSessionUnavailableError from exc
            continue
        found.append(session)
    found.sort(key=lambda item: str(item.get("issued_at") or ""), reverse=True)
    return found


async def revoke_login_sid(redis: Redis, sid: str) -> dict[str, Any] | None:
    """写吊销键并删掉会话记录。会话已经不在时仍写吊销键，避免漏放行。"""

    try:
        session = await load_login_session(redis, sid)
        await _set_ex(redis, revoked_sid_key(sid), "1", session_ttl_seconds())
        delete = getattr(redis, "delete", None)
        if delete is not None:
            await delete(session_key(sid))
        if session is not None:
            await _index_remove(redis, str(session.get("tenant_id") or "default"), sid)
    except _REDIS_DOWN as exc:
        raise LoginSessionUnavailableError from exc
    return session


async def read_token_block_flags(redis: Redis, *, jti: str, sid: str | None) -> tuple[bool, bool]:
    """返回 (jti 在黑名单, sid 已吊销)。Redis 故障时抛出 LoginSessionUnavailableError。"""

    blacklist_key = f"jwt:blacklist:{jti}"
    sid_key = revoked_sid_key(sid) if sid else None
    try:
        pipeline = getattr(redis, "pipeline", None)
        if pipeline is not None and sid_key and settings.REDIS_MODE != "cluster":
            pipe = pipeline(transaction=False)
            pipe.get(blacklist_key)
            pipe.get(sid_key)
            blacklisted, revoked = await pipe.execute()
        else:
            blacklisted = await redis.get(blacklist_key)
            revoked = await redis.get(sid_key) if sid_key else None
    except _REDIS_DOWN as exc:
        raise LoginSessionUnavailableError from exc
    return blacklisted is not None, revoked is not None


async def consume_refresh_jti(redis: Redis, *, jti: str) -> bool:
    """原子拉黑一枚 refresh 的 ``jti``（``SET NX``，TTL 与 refresh 寿命相同）。

    首次消费返回 True；键已存在（已轮换或已拉黑）返回 False，调用方按重用处理。
    单键写入，集群模式下不跨 slot。Redis 故障抛出 ``LoginSessionUnavailableError``，
    调用方不得签发新令牌。
    """

    try:
        consumed = await redis.set(f"jwt:blacklist:{jti}", "1", ex=session_ttl_seconds(), nx=True)
    except _REDIS_DOWN as exc:
        raise LoginSessionUnavailableError from exc
    return bool(consumed)


def _anonymous_actor(*, username: str, tenant_id: str) -> dict[str, Any]:
    return {
        "id": "anonymous",
        "username": username[:ATTEMPTED_USERNAME_LIMIT],
        "tenant_id": tenant_id or "default",
    }


def _user_actor(user: User) -> dict[str, Any]:
    return {
        "id": str(user.id),
        "username": str(user.username),
        "tenant_id": str(getattr(user, "tenant_id", None) or "default"),
    }


async def record_login_succeeded(
    *,
    user: User,
    method: str,
    sid: str,
    ip: str,
    user_agent: str,
) -> None:
    await write_audit_after_commit(
        record_typed_event(
            category=AuditCategory.activity,
            payload=TypedAuditLogCreate(
                event_type="auth.login.succeeded",
                action="auth.login.succeeded",
                resource_type="user",
                resource_id=str(user.id),
                session_id=sid,
                severity=AuditSeverity.low,
                message="登录成功",
                metadata={
                    "method": method,
                    "sid": sid,
                    "ip": ip,
                    "user_agent": user_agent,
                    "status": "completed",
                },
            ),
            actor=_user_actor(user),
        ),
        message_id=sid,
        job_type="auth.login.succeeded",
    )


async def record_login_failed(
    *,
    username: str,
    method: str,
    ip: str,
    tenant_id: str,
    claimed_tenant_id: str | None = None,
) -> None:
    """登录失败。不接收密码或验证码，metadata 里也不写失败原因。"""

    attempted = username[:ATTEMPTED_USERNAME_LIMIT]
    await write_audit_after_commit(
        record_typed_event(
            category=AuditCategory.activity,
            payload=TypedAuditLogCreate(
                event_type="auth.login.failed",
                action="auth.login.failed",
                resource_type="user",
                resource_id="anonymous",
                severity=AuditSeverity.low,
                message="登录失败",
                metadata={
                    "method": method,
                    "attempted_username": attempted,
                    **({"claimed_tenant_id": claimed_tenant_id} if claimed_tenant_id is not None else {}),
                    "ip": ip,
                    "status": "failed",
                },
            ),
            actor=_anonymous_actor(username=attempted, tenant_id=tenant_id),
        ),
        message_id="",
        job_type="auth.login.failed",
    )


async def record_logout(*, actor: dict[str, Any], sid: str, ip: str) -> None:
    await write_audit_after_commit(
        record_typed_event(
            category=AuditCategory.activity,
            payload=TypedAuditLogCreate(
                event_type="auth.logout",
                action="auth.logout",
                resource_type="user",
                resource_id=str(actor.get("id") or "anonymous"),
                session_id=sid,
                severity=AuditSeverity.low,
                message="登出",
                metadata={"sid": sid, "ip": ip, "status": "completed"},
            ),
            actor=actor,
        ),
        message_id=sid,
        job_type="auth.logout",
    )


async def record_session_revoked(
    *,
    actor: dict[str, Any],
    sid: str,
    target_user_id: str,
    target_username: str,
) -> None:
    await write_audit_after_commit(
        record_typed_event(
            category=AuditCategory.activity,
            payload=TypedAuditLogCreate(
                event_type="auth.session.revoked",
                action="auth.session.revoked",
                resource_type="user",
                resource_id=target_user_id or "anonymous",
                session_id=sid,
                severity=AuditSeverity.medium,
                message="强制下线",
                metadata={
                    "sid": sid,
                    "target_user_id": target_user_id,
                    "target_username": target_username,
                    "operator_username": str(actor.get("username") or ""),
                    "status": "completed",
                },
            ),
            actor=actor,
        ),
        message_id=sid,
        job_type="auth.session.revoked",
    )


async def record_refresh_reused(*, actor: dict[str, Any], sid: str, ip: str) -> None:
    """refresh 重用检测审计（activity）。不记令牌原文；审计写失败不影响 401 拒绝。

    ``sid`` 为空（不带 sid 的旧 refresh）时不写 ``session_id``，metadata 的 sid 留空。
    """

    await write_audit_after_commit(
        record_typed_event(
            category=AuditCategory.activity,
            payload=TypedAuditLogCreate(
                event_type="auth.refresh.reused",
                action="auth.refresh.reused",
                resource_type="user",
                resource_id=str(actor.get("id") or "anonymous"),
                session_id=sid or None,
                severity=AuditSeverity.medium,
                message="检测到 refresh token 重用",
                metadata={"sid": sid, "ip": ip, "status": "failed"},
            ),
            actor=actor,
        ),
        message_id=sid,
        job_type="auth.refresh.reused",
    )


async def consume_totp_replay(redis: Redis, *, user_id: int, code: str) -> bool:
    """TOTP 全局防重放（C-8，基线 S-12 第 43 条剩余）。

    仅在数学校验通过后调用：以 ``SET NX EX`` 原子标记「用户 + 验证码摘要」，
    TTL 覆盖 ±1 时间窗（90 秒）。首次使用返回 True；窗口内重放/并发返回 False。
    键不含明文验证码。Redis 不可用抛 ``LoginSessionUnavailableError``，调用方
    fail-closed 不签发/不放行。失败码不调用本函数（可重试）。
    """

    digest = hashlib.sha256(f"{user_id}:{code}".encode()).hexdigest()
    key = f"{TOTP_REPLAY_PREFIX}{user_id}:{digest}"
    try:
        first = await redis.set(key, "1", ex=TOTP_REPLAY_TTL_SECONDS, nx=True)
    except _REDIS_DOWN as exc:
        raise LoginSessionUnavailableError from exc
    return bool(first)


async def revoke_other_user_sessions(
    redis: Redis, *, user_id: int, tenant_id: str, keep_sid: str
) -> int:
    """清理该用户其它登录会话键并从租户索引移除，保留 ``keep_sid``（C-8 第 30 条）。

    只删 ``user_id`` 与 ``tenant_id`` 都匹配的会话，不误删其它用户/租户。仅在 DB
    提交成功后调用；Redis 失败抛 ``LoginSessionUnavailableError``，由调用方记日志，
    不破坏截止线与登记成功语义。返回清理掉的会话数。
    """

    members = await _index_members(redis, tenant_id)
    removed = 0
    for sid in members:
        if sid == keep_sid:
            continue
        session = await load_login_session(redis, sid)
        if session is None:
            await _index_remove(redis, tenant_id, sid)
            continue
        if str(session.get("user_id")) != str(user_id):
            continue
        if str(session.get("tenant_id") or "") != tenant_id:
            continue
        delete = getattr(redis, "delete", None)
        if delete is not None:
            await delete(session_key(sid))
        await _index_remove(redis, tenant_id, sid)
        removed += 1
    return removed
