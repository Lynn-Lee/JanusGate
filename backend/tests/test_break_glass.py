"""#t50 break-glass secret access guard tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.policy.schemas import ApprovalState
from app.vault.break_glass import (
    BreakGlassAccessService,
    BreakGlassTokenRecord,
    InMemoryBreakGlassTokenStore,
    RedisBreakGlassTokenStore,
)


class FakeSecretProvider:
    def __init__(self, value: str = "break-glass-secret") -> None:
        self.value = value
        self.calls: list[str] = []

    async def unwrap(self, secret_id: str, *, tenant_id: str) -> str:
        self.calls.append(secret_id)
        return self.value


def approved(now: datetime, *, break_glass: bool = True, secret_id: str = "sec-1") -> ApprovalState:
    return ApprovalState(
        status="approved",
        expires_at=now + timedelta(minutes=5),
        grant_id="grant-1",
        workflow_request_id="workflow-1",
        constraints={"break_glass": break_glass, "vault_secret_id": secret_id},
    )


@pytest.mark.asyncio
async def test_break_glass_issues_digest_only_token_and_consumes_once() -> None:
    now = datetime(2026, 9, 30, 12, 0, tzinfo=UTC)
    audit_events: list[dict[str, object]] = []
    service = BreakGlassAccessService(
        store=InMemoryBreakGlassTokenStore(),
        now=lambda: now,
        audit=lambda event: audit_events.append(event),
    )
    actor = {"id": "admin-1", "tenant_id": "tenant-a", "permissions": ["vault:break-glass"]}
    provider = FakeSecretProvider()

    issue = await service.issue(
        actor=actor,
        secret_id="sec-1",
        approval=approved(now),
        reason="生产故障排查",
        ttl_seconds=60,
    )
    assert issue.token.startswith("bg_")
    assert issue.token not in str(service.store_records())
    assert audit_events[0]["event_type"] == "vault.break_glass.issued"
    assert issue.token not in str(audit_events)

    assert await service.consume(token=issue.token, actor=actor, provider=provider) == (
        "break-glass-secret"
    )
    assert provider.calls == ["sec-1"]
    with pytest.raises(ValueError, match="BREAK_GLASS_TOKEN_NOT_FOUND"):
        await service.consume(token=issue.token, actor=actor, provider=provider)
    assert audit_events[-1]["event_type"] == "vault.break_glass.consumed"
    assert "break-glass-secret" not in str(audit_events)


@pytest.mark.asyncio
async def test_break_glass_requires_explicit_approved_scope_and_permission() -> None:
    now = datetime(2026, 9, 30, 12, 0, tzinfo=UTC)
    service = BreakGlassAccessService(store=InMemoryBreakGlassTokenStore(), now=lambda: now)
    base = {"id": "user-1", "tenant_id": "tenant-a", "permissions": []}

    with pytest.raises(ValueError, match="BREAK_GLASS_PERMISSION_REQUIRED"):
        await service.issue(
            actor=base,
            secret_id="sec-1",
            approval=approved(now),
            reason="排障",
            ttl_seconds=60,
        )

    actor = {**base, "permissions": ["vault:break-glass"]}
    with pytest.raises(ValueError, match="BREAK_GLASS_APPROVAL_REQUIRED"):
        await service.issue(
            actor=actor,
            secret_id="sec-1",
            approval=approved(now, break_glass=False),
            reason="排障",
            ttl_seconds=60,
        )
    with pytest.raises(ValueError, match="BREAK_GLASS_REASON_REQUIRED"):
        await service.issue(
            actor=actor,
            secret_id="sec-1",
            approval=approved(now),
            reason="",
            ttl_seconds=60,
        )


@pytest.mark.asyncio
async def test_break_glass_rejects_expired_or_cross_tenant_consumption() -> None:
    now = datetime(2026, 9, 30, 12, 0, tzinfo=UTC)
    service = BreakGlassAccessService(
        store=InMemoryBreakGlassTokenStore(),
        now=lambda: now,
    )
    actor = {"id": "admin-1", "tenant_id": "tenant-a", "permissions": ["vault:break-glass"]}
    issue = await service.issue(
        actor=actor,
        secret_id="sec-1",
        approval=approved(now),
        reason="紧急恢复",
        ttl_seconds=60,
    )
    with pytest.raises(ValueError, match="BREAK_GLASS_ACTOR_MISMATCH"):
        await service.consume(
            token=issue.token,
            actor={"id": "admin-2", "tenant_id": "tenant-a", "permissions": ["vault:break-glass"]},
            provider=FakeSecretProvider(),
        )

    later = now + timedelta(minutes=2)
    expired_service = BreakGlassAccessService(
        store=service.store,
        now=lambda: later,
    )
    with pytest.raises(ValueError, match="BREAK_GLASS_TOKEN_EXPIRED"):
        await expired_service.consume(token=issue.token, actor=actor, provider=FakeSecretProvider())


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.set_calls: list[tuple[str, str, int, bool]] = []

    async def set(self, key: str, value: str, *, ex: int, nx: bool) -> bool:
        self.set_calls.append((key, value, ex, nx))
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def getdel(self, key: str) -> str | None:
        return self.values.pop(key, None)


@pytest.mark.asyncio
async def test_redis_break_glass_store_uses_ttl_and_atomic_getdel() -> None:
    redis = FakeRedis()
    store = RedisBreakGlassTokenStore(redis, key_prefix="test:break-glass:")
    record = BreakGlassTokenRecord(
        digest="d" * 64,
        tenant_id="tenant-a",
        actor_id="admin-1",
        secret_id="sec-1",
        grant_id="grant-1",
        workflow_request_id="workflow-1",
        reason="故障排查",
        expires_at=datetime.now(UTC) + timedelta(seconds=60),
        approval_constraints={"break_glass": True, "vault_secret_id": "sec-1"},
    )

    await store.put(record.digest, record)
    assert redis.set_calls[0][0] == f"test:break-glass:{record.digest}"
    assert redis.set_calls[0][2] > 0
    assert await store.get(record.digest) == record
    assert await store.pop(record.digest) == record
    assert await store.pop(record.digest) is None
