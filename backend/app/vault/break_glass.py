"""#t50 受审批约束的 break-glass secret access。

此模块只产生一次性 opaque token；token 摘要和 secret 引用可进入短期 store，secret 明文
只在 `consume()` 的调用栈中返回给连接器侧。所有审计 metadata 都不包含 token 或明文。
"""

from __future__ import annotations

import hashlib
import inspect
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from app.core.config import Settings, settings
from app.policy.schemas import ApprovalState
from app.rbac.permissions import has_permission
from app.vault.provider import _approval_scope_includes_secret


class BreakGlassTokenStore(Protocol):
    async def put(self, digest: str, record: BreakGlassTokenRecord) -> None: ...

    async def get(self, digest: str) -> BreakGlassTokenRecord | None: ...

    async def pop(self, digest: str) -> BreakGlassTokenRecord | None: ...


class BreakGlassSecretProvider(Protocol):
    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str: ...


@dataclass(frozen=True)
class BreakGlassTokenRecord:
    digest: str
    tenant_id: str
    actor_id: str
    secret_id: str
    grant_id: str
    workflow_request_id: str
    reason: str
    expires_at: datetime
    approval_constraints: dict[str, Any]


@dataclass(frozen=True)
class BreakGlassTokenIssue:
    token: str
    expires_at: datetime
    access_id: str


class InMemoryBreakGlassTokenStore:
    """短期单进程 store；生产可替换为 Redis GETDEL 实现。"""

    def __init__(self) -> None:
        self._records: dict[str, BreakGlassTokenRecord] = {}

    async def put(self, digest: str, record: BreakGlassTokenRecord) -> None:
        self._records[digest] = record

    async def get(self, digest: str) -> BreakGlassTokenRecord | None:
        return self._records.get(digest)

    async def pop(self, digest: str) -> BreakGlassTokenRecord | None:
        return self._records.pop(digest, None)

    def records(self) -> dict[str, BreakGlassTokenRecord]:
        return dict(self._records)


class RedisBreakGlassTokenStore:
    """Redis GET/GETDEL-backed break-glass token store for multi-replica use."""

    def __init__(self, redis: Any, *, key_prefix: str) -> None:
        self._redis = redis
        self._key_prefix = key_prefix.rstrip(":")

    async def put(self, digest: str, record: BreakGlassTokenRecord) -> None:
        ttl = max(1, int((record.expires_at - datetime.now(UTC)).total_seconds()))
        stored = await self._redis.set(
            self._key(digest),
            json.dumps(_record_payload(record), separators=(",", ":")),
            ex=ttl,
            nx=True,
        )
        if not stored:
            raise ValueError("BREAK_GLASS_TOKEN_COLLISION")

    async def get(self, digest: str) -> BreakGlassTokenRecord | None:
        value = await self._redis.get(self._key(digest))
        return None if value is None else _record_from_payload(value)

    async def pop(self, digest: str) -> BreakGlassTokenRecord | None:
        value = await self._redis.getdel(self._key(digest))
        return None if value is None else _record_from_payload(value)

    def _key(self, digest: str) -> str:
        return f"{self._key_prefix}:{digest}"


class BreakGlassAccessService:
    """签发和单次消费 break-glass token 的安全边界。"""

    MIN_TTL_SECONDS = 30
    MAX_TTL_SECONDS = 300

    def __init__(
        self,
        *,
        store: BreakGlassTokenStore,
        now: Any | None = None,
        audit: Any | None = None,
    ) -> None:
        self.store = store
        self._now = now or (lambda: datetime.now(UTC))
        self._audit = audit

    async def issue(
        self,
        *,
        actor: dict[str, Any],
        secret_id: str,
        approval: ApprovalState | None,
        reason: str,
        ttl_seconds: int,
    ) -> BreakGlassTokenIssue:
        now = self._now()
        self._validate_actor(actor)
        self._validate_approval(secret_id, approval, now=now)
        normalized_reason = reason.strip()
        if not normalized_reason:
            raise ValueError("BREAK_GLASS_REASON_REQUIRED")
        if len(normalized_reason) > 240:
            raise ValueError("BREAK_GLASS_REASON_TOO_LONG")
        if not self.MIN_TTL_SECONDS <= ttl_seconds <= self.MAX_TTL_SECONDS:
            raise ValueError("BREAK_GLASS_TTL_INVALID")
        if approval is None:  # pragma: no cover - 已由 _validate_approval 拒绝；显式收窄类型
            raise ValueError("BREAK_GLASS_APPROVAL_REQUIRED")
        expires_at = min(
            now + timedelta(seconds=ttl_seconds),
            approval.expires_at if approval.expires_at is not None else now,
        )
        if expires_at <= now:
            raise ValueError("BREAK_GLASS_APPROVAL_EXPIRED")
        token = f"bg_{secrets.token_urlsafe(32)}"
        access_id = f"bga_{secrets.token_urlsafe(12)}"
        record = BreakGlassTokenRecord(
            digest=self.digest(token),
            tenant_id=str(actor.get("tenant_id") or "default"),
            actor_id=str(actor.get("id") or ""),
            secret_id=secret_id,
            grant_id=approval.grant_id,
            workflow_request_id=approval.workflow_request_id,
            reason=normalized_reason,
            expires_at=expires_at,
            approval_constraints=dict(approval.constraints),
        )
        await self.store.put(record.digest, record)
        await self._audit_event(
            {
                "event_type": "vault.break_glass.issued",
                "access_id": access_id,
                "tenant_id": record.tenant_id,
                "actor_id": record.actor_id,
                "secret_id": record.secret_id,
                "grant_id": record.grant_id,
                "workflow_request_id": record.workflow_request_id,
                "reason": record.reason,
                "expires_at": record.expires_at.isoformat(),
            }
        )
        return BreakGlassTokenIssue(token=token, expires_at=expires_at, access_id=access_id)

    async def consume(
        self,
        *,
        token: str,
        actor: dict[str, Any],
        provider: BreakGlassSecretProvider,
    ) -> str:
        digest = self.digest(token)
        record = await self.store.get(digest)
        if record is None:
            raise ValueError("BREAK_GLASS_TOKEN_NOT_FOUND")
        if record.tenant_id != str(actor.get("tenant_id") or "default") or record.actor_id != str(
            actor.get("id") or ""
        ):
            raise ValueError("BREAK_GLASS_ACTOR_MISMATCH")
        consumed = await self.store.pop(digest)
        if consumed is None:
            raise ValueError("BREAK_GLASS_TOKEN_NOT_FOUND")
        if consumed.expires_at <= self._now():
            raise ValueError("BREAK_GLASS_TOKEN_EXPIRED")
        secret = await provider.unwrap(consumed.secret_id, tenant_id=consumed.tenant_id)
        await self._audit_event(
            {
                "event_type": "vault.break_glass.consumed",
                "tenant_id": consumed.tenant_id,
                "actor_id": consumed.actor_id,
                "secret_id": consumed.secret_id,
                "grant_id": consumed.grant_id,
                "workflow_request_id": consumed.workflow_request_id,
                "reason": consumed.reason,
            }
        )
        return secret

    def store_records(self) -> dict[str, BreakGlassTokenRecord]:
        records = getattr(self.store, "records", None)
        return records() if callable(records) else {}

    @staticmethod
    def digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _validate_actor(actor: dict[str, Any]) -> None:
        if not has_permission(actor.get("permissions", []), "vault:break-glass"):
            raise ValueError("BREAK_GLASS_PERMISSION_REQUIRED")

    @staticmethod
    def _validate_approval(
        secret_id: str,
        approval: ApprovalState | None,
        *,
        now: datetime,
    ) -> None:
        if approval is None or not approval.is_approved_now(now):
            raise ValueError("BREAK_GLASS_APPROVAL_REQUIRED")
        if approval.constraints.get("break_glass") is not True:
            raise ValueError("BREAK_GLASS_APPROVAL_REQUIRED")
        if not approval.grant_id or not approval.workflow_request_id:
            raise ValueError("BREAK_GLASS_APPROVAL_IDENTITY_REQUIRED")
        if not _approval_scope_includes_secret(secret_id, approval):
            raise ValueError("BREAK_GLASS_APPROVAL_SCOPE_MISMATCH")

    async def _audit_event(self, event: dict[str, Any]) -> None:
        if self._audit is None:
            return
        result = self._audit(event)
        if inspect.isawaitable(result):
            await result


def _record_payload(record: BreakGlassTokenRecord) -> dict[str, Any]:
    return {
        "digest": record.digest,
        "tenant_id": record.tenant_id,
        "actor_id": record.actor_id,
        "secret_id": record.secret_id,
        "grant_id": record.grant_id,
        "workflow_request_id": record.workflow_request_id,
        "reason": record.reason,
        "expires_at": record.expires_at.isoformat(),
        "approval_constraints": record.approval_constraints,
    }


def _record_from_payload(value: object) -> BreakGlassTokenRecord:
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    try:
        payload = json.loads(str(value))
        return BreakGlassTokenRecord(
            digest=str(payload["digest"]),
            tenant_id=str(payload["tenant_id"]),
            actor_id=str(payload["actor_id"]),
            secret_id=str(payload["secret_id"]),
            grant_id=str(payload["grant_id"]),
            workflow_request_id=str(payload["workflow_request_id"]),
            reason=str(payload["reason"]),
            expires_at=datetime.fromisoformat(str(payload["expires_at"])),
            approval_constraints=dict(payload["approval_constraints"]),
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("BREAK_GLASS_RECORD_INVALID") from exc


def build_break_glass_access_service(
    *, audit: Any | None = None, config: Settings = settings
) -> BreakGlassAccessService:
    """按配置装配 memory 或 Redis 原子单次消费 store。"""

    if config.BREAK_GLASS_TOKEN_STORE == "redis":  # nosec B105 - 存储后端名，非口令
        from app.core.redis import create_redis_client

        store: BreakGlassTokenStore = RedisBreakGlassTokenStore(
            create_redis_client(settings=config),
            key_prefix=config.BREAK_GLASS_TOKEN_REDIS_KEY_PREFIX,
        )
    else:
        store = InMemoryBreakGlassTokenStore()
    return BreakGlassAccessService(store=store, audit=audit)
