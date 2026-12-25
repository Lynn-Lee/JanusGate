"""Workflow/JIT 服务边界协议与空实现（E-4a 拆分）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from app.api.workflows.service_models import JitGrantRecord, WorkflowRequestRecord


class AuditSink(Protocol):
    async def publish(self, event: dict[str, Any]) -> None:
        """Publish workflow/JIT lifecycle events."""


class SessionRevoker(Protocol):
    async def revoke_sessions_by_jit_grant(self, jit_grant_id: str, reason: str) -> list[str]:
        """Close active sessions bound to a JIT grant."""


class NoopAuditSink:
    async def publish(self, event: dict[str, Any]) -> None:
        return None


class NoopSessionRevoker:
    async def revoke_sessions_by_jit_grant(self, jit_grant_id: str, reason: str) -> list[str]:
        return []


class WorkflowStore(Protocol):
    async def session_constraints(self, request: WorkflowRequestRecord) -> tuple[int | None, str]: ...

    async def save_request(self, request: WorkflowRequestRecord) -> WorkflowRequestRecord:
        """Persist a workflow request."""

    async def get_request(self, request_id: str) -> WorkflowRequestRecord | None:
        """Return a workflow request by id."""

    async def list_requests(
        self, *, tenant_id: str, requester_id: str | None, include_assigned: bool = False
    ) -> list[WorkflowRequestRecord]:
        """List workflow requests in scope."""

    async def save_grant(self, grant: JitGrantRecord) -> JitGrantRecord:
        """Persist a JIT grant."""

    async def get_grant(self, grant_id: str) -> JitGrantRecord | None:
        """Return a JIT grant by id."""

    async def expire_grant(self, grant_id: str, *, tenant_id: str, now: datetime) -> None: ...

    async def list_active_grants(
        self,
        *,
        tenant_id: str,
        now: datetime,
        subject_id: str | None = None,
        recent_subject_id: str | None = None,
    ) -> list[JitGrantRecord]:
        """List active grants in scope."""

    async def reserve_grant_for_session(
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
        asset_login_grant_id: str = "",
    ) -> JitGrantRecord:
        """Atomically reserve/consume a JIT grant for one session."""

    async def notify(self, event: str, request: WorkflowRequestRecord) -> None:
        ...

    async def commit(self) -> None:
        """Commit any pending persistence changes."""
