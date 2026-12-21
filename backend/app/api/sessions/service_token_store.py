"""短时效连接令牌 store：内存与 Redis 单次消费实现（E-4a 拆分）。"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Callable
from datetime import UTC, datetime

from app.api.sessions.service_helpers import _comparable_datetime
from app.api.sessions.service_models import ConnectionToken, ConnectionTokenIssue
from app.api.sessions.service_protocols import RedisConnectionTokenClient


class InMemoryConnectionTokenStore:
    """Short-lived opaque connection token store.

    The raw token is returned only to the caller. The store indexes metadata by
    SHA-256 digest and removes entries on consume so frontend-created sessions
    cannot replay the same connection token.
    """

    def __init__(self, *, token_id_factory: Callable[[], str] | None = None) -> None:
        self._token_id_factory = token_id_factory or (lambda: f"jgt_{secrets.token_urlsafe(32)}")
        self._tokens_by_digest: dict[str, ConnectionToken] = {}

    async def issue(self, token: ConnectionToken) -> ConnectionTokenIssue:
        if len(self._tokens_by_digest) >= 1024:
            now = datetime.now(UTC)
            self._tokens_by_digest = {
                key: value
                for key, value in self._tokens_by_digest.items()
                if _comparable_datetime(value.expires_at, now) > now
            }
        raw_token = self._token_id_factory()
        token_digest = self._digest(raw_token)
        self._tokens_by_digest[token_digest] = token.model_copy(update={"token_id": token_digest})
        return ConnectionTokenIssue(
            connection_token=raw_token,
            expires_at=token.expires_at,
            subject_id=token.subject_id,
            tenant_id=token.tenant_id,
            asset_id=token.asset_id,
            account_id=token.account_id,
            protocol=token.protocol,
            action=token.action,
            jit_grant_id=token.jit_grant_id,
            workflow_request_id=token.workflow_request_id,
        )

    async def consume(self, token_id: str, now: datetime) -> ConnectionToken:
        token = self._tokens_by_digest.pop(self._digest(token_id), None)
        if token is None:
            raise ValueError("CONNECTION_TOKEN_NOT_FOUND")
        return token

    @staticmethod
    def _digest(token_id: str) -> str:
        return hashlib.sha256(token_id.encode("utf-8")).hexdigest()


class RedisConnectionTokenStore:
    """Redis-backed single-use connection token store for stateless API replicas."""

    def __init__(
        self,
        redis: RedisConnectionTokenClient,
        *,
        token_id_factory: Callable[[], str] | None = None,
        key_prefix: str = "janusgate:session:connection-token:",
    ) -> None:
        self._redis = redis
        self._token_id_factory = token_id_factory or (lambda: f"jgt_{secrets.token_urlsafe(32)}")
        self._key_prefix = key_prefix

    async def issue(
        self,
        token: ConnectionToken,
        *,
        now: datetime | None = None,
    ) -> ConnectionTokenIssue:
        current_time = now or datetime.now(UTC)
        raw_token = self._token_id_factory()
        token_digest = self._digest(raw_token)
        stored_token = token.model_copy(update={"token_id": token_digest})
        expires_in = max(
            1,
            int(
                (
                    _comparable_datetime(token.expires_at, current_time) - current_time
                ).total_seconds()
            ),
        )
        stored = await self._redis.set(
            f"{self._key_prefix}{token_digest}",
            stored_token.model_dump_json(),
            ex=expires_in,
            nx=True,
        )
        if not stored:
            raise ValueError("CONNECTION_TOKEN_COLLISION")
        return ConnectionTokenIssue(
            connection_token=raw_token,
            expires_at=token.expires_at,
            subject_id=token.subject_id,
            tenant_id=token.tenant_id,
            asset_id=token.asset_id,
            account_id=token.account_id,
            protocol=token.protocol,
            action=token.action,
            jit_grant_id=token.jit_grant_id,
            workflow_request_id=token.workflow_request_id,
        )

    async def consume(self, token_id: str, now: datetime) -> ConnectionToken:
        payload = await self._redis.getdel(f"{self._key_prefix}{self._digest(token_id)}")
        if payload is None:
            raise ValueError("CONNECTION_TOKEN_NOT_FOUND")
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8")
        token = ConnectionToken.model_validate(json.loads(payload))
        return token

    @staticmethod
    def _digest(token_id: str) -> str:
        return hashlib.sha256(token_id.encode("utf-8")).hexdigest()
