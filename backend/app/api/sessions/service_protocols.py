"""Session Gateway 服务边界协议与空实现（E-4a 拆分）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from app.api.sessions.service_models import (
    ConnectionToken,
    ConnectionTokenIssue,
    ConnectorDispatchRequest,
    JitGrantSessionBinding,
    SessionRecord,
)


class PolicyDecisionClient(Protocol):
    async def evaluate(self, request: dict[str, Any]) -> dict[str, Any]:
        """Return a PolicyDecisionService-compatible decision payload."""


class ConnectionTokenStore(Protocol):
    async def issue(self, token: ConnectionToken) -> ConnectionTokenIssue:
        """Store token metadata and return the raw short-lived token once."""

    async def consume(self, token_id: str, now: datetime) -> ConnectionToken:
        """Consume and return a short-lived connection token."""


class RedisConnectionTokenClient(Protocol):
    async def set(self, key: str, value: str, *, ex: int, nx: bool) -> bool | None:
        """Set a Redis key with TTL and NX semantics."""

    async def getdel(self, key: str) -> str | bytes | None:
        """Atomically read and delete a Redis key."""


class ConnectorScheduler(Protocol):
    async def dispatch(self, request: ConnectorDispatchRequest) -> dict[str, str]:
        """Dispatch the session to the selected connector and open its channel."""

    async def release(self, connector_session_id: str) -> None:
        """Release a connector-side session when the gateway session ends."""


class AuditSink(Protocol):
    async def publish(self, event: dict[str, Any]) -> None:
        """Publish session lifecycle events for the audit module."""


class SessionStore(Protocol):
    async def save(self, session: SessionRecord) -> SessionRecord:
        """Upsert a session record by id."""

    async def get(self, session_id: str) -> SessionRecord | None:
        """Return a session by id, or None."""

    async def list_by_jit_grant(self, jit_grant_id: str) -> list[SessionRecord]:
        """Return all sessions bound to a JIT grant."""

    async def list_by_subject(self, *, subject_id: str, tenant_id: str) -> list[SessionRecord]:
        """Return a subject's sessions, newest first."""


class JitGrantClient(Protocol):
    async def expire_grant(self, grant_id: str, *, tenant_id: str, now: datetime) -> None: ...

    async def get_grant(self, grant_id: str, *, tenant_id: str) -> Any | None:
        """Return a grant snapshot without consuming it."""

    async def validate_for_session(
        self,
        *,
        jit_grant_id: str,
        subject_id: str,
        tenant_id: str,
        asset_id: str,
        account_id: str,
        protocol: str,
        action: str,
        now: datetime,
    ) -> JitGrantSessionBinding:
        """Validate a grant for one session creation attempt."""

    async def mark_session_bound(
        self, *, jit_grant_id: str, session_id: str, asset_login_grant_id: str = ""
    ) -> None:
        """Consume the grant after dispatch, before exposing an active session."""


class DenyAllPolicyClient:
    async def evaluate(self, request: dict[str, Any]) -> dict[str, Any]:
        return {
            "decision": "deny",
            "reason_code": "POLICY_CLIENT_NOT_CONFIGURED",
            "explain": ["Session Gateway is fail-closed until PolicyDecisionService is bound."],
            "ttl_seconds": 0,
            "obligations": [],
        }


class EmptyConnectionTokenStore:
    async def issue(self, token: ConnectionToken) -> ConnectionTokenIssue:
        raise ValueError("CONNECTION_TOKEN_STORE_NOT_CONFIGURED")

    async def consume(self, token_id: str, now: datetime) -> ConnectionToken:
        raise ValueError("CONNECTION_TOKEN_NOT_FOUND")


class NoopConnectorScheduler:
    async def dispatch(self, request: ConnectorDispatchRequest) -> dict[str, str]:
        return {
            "connector_session_id": "",
            "connection_url": "",
        }

    async def release(self, connector_session_id: str) -> None:
        return None


class NoopAuditSink:
    async def publish(self, event: dict[str, Any]) -> None:
        return None


class NoopJitGrantClient:
    async def expire_grant(self, grant_id: str, *, tenant_id: str, now: datetime) -> None:
        raise PermissionError("JIT_GRANT_CLIENT_NOT_CONFIGURED")

    async def get_grant(self, grant_id: str, *, tenant_id: str) -> Any | None:
        return None

    async def validate_for_session(
        self,
        *,
        jit_grant_id: str,
        subject_id: str,
        tenant_id: str,
        asset_id: str,
        account_id: str,
        protocol: str,
        action: str,
        now: datetime,
    ) -> JitGrantSessionBinding:
        raise PermissionError("JIT_GRANT_CLIENT_NOT_CONFIGURED")

    async def mark_session_bound(
        self, *, jit_grant_id: str, session_id: str, asset_login_grant_id: str = ""
    ) -> None:
        raise PermissionError("JIT_GRANT_CLIENT_NOT_CONFIGURED")
