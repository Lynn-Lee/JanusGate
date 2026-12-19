"""Workflow/JIT 内存 store 与 grant 校验/消费辅助（E-4a 拆分）。"""

from __future__ import annotations

from datetime import datetime

from app.api.workflows.service_models import JitGrantRecord, JitGrantStatus, WorkflowRequestRecord


class InMemoryWorkflowStore:
    def __init__(self) -> None:
        self._requests: dict[str, WorkflowRequestRecord] = {}
        self._grants: dict[str, JitGrantRecord] = {}

    async def save_request(self, request: WorkflowRequestRecord) -> WorkflowRequestRecord:
        self._requests[request.id] = request
        return request

    async def get_request(self, request_id: str) -> WorkflowRequestRecord | None:
        return self._requests.get(request_id)

    async def list_requests(
        self, *, tenant_id: str, requester_id: str | None
    ) -> list[WorkflowRequestRecord]:
        return [
            request
            for request in self._requests.values()
            if request.tenant_id == tenant_id
            and (requester_id is None or request.requester_id == requester_id)
        ]

    async def save_grant(self, grant: JitGrantRecord) -> JitGrantRecord:
        self._grants[grant.id] = grant
        return grant

    async def get_grant(self, grant_id: str) -> JitGrantRecord | None:
        return self._grants.get(grant_id)

    async def list_active_grants(
        self,
        *,
        tenant_id: str,
        now: datetime,
        subject_id: str | None = None,
    ) -> list[JitGrantRecord]:
        return [
            grant
            for grant in self._grants.values()
            if grant.tenant_id == tenant_id
            and grant.status is JitGrantStatus.ACTIVE
            and grant.expires_at > now
            and (subject_id is None or grant.subject_id == subject_id)
        ]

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
    ) -> JitGrantRecord:
        grant = self._grants.get(jit_grant_id)
        if grant is None or grant.tenant_id != tenant_id:
            raise PermissionError("JIT_GRANT_NOT_FOUND")
        _validate_grant_for_session(
            grant,
            subject_id=subject_id,
            asset_id=asset_id,
            account_id=account_id,
            protocol=protocol,
            action=action,
            now=now,
        )
        _consume_grant(grant)
        self._grants[grant.id] = grant
        return grant

    async def commit(self) -> None:
        return None

    def clear(self) -> None:
        self._requests.clear()
        self._grants.clear()


def _validate_grant_for_session(
    grant: JitGrantRecord,
    *,
    subject_id: str,
    asset_id: str,
    account_id: str,
    protocol: str,
    action: str,
    now: datetime,
) -> None:
    if grant.status is not JitGrantStatus.ACTIVE:
        raise PermissionError(f"JIT_GRANT_NOT_ACTIVE:{grant.status}")
    if _comparable_datetime(grant.expires_at, now) <= now:
        grant.status = JitGrantStatus.EXPIRED
        raise PermissionError("JIT_GRANT_EXPIRED")
    if grant.subject_id != subject_id:
        raise PermissionError("JIT_GRANT_SUBJECT_MISMATCH")
    if grant.asset_id != asset_id:
        raise PermissionError("JIT_GRANT_ASSET_MISMATCH")
    if grant.account_id != account_id:
        raise PermissionError("JIT_GRANT_ACCOUNT_MISMATCH")
    if grant.protocol != protocol:
        raise PermissionError("JIT_GRANT_PROTOCOL_MISMATCH")
    if grant.action != action:
        raise PermissionError("JIT_GRANT_ACTION_MISMATCH")
    used_count = int(grant.constraints.get("used_count", 0))
    max_uses = int(grant.constraints.get("max_uses", 1))
    # max_uses <= 0 means time-window / unlimited within expiry (login.allow).
    if max_uses > 0 and used_count >= max_uses:
        raise PermissionError("JIT_GRANT_USAGE_EXHAUSTED")


def _comparable_datetime(value: datetime, reference: datetime) -> datetime:
    if value.tzinfo is None and reference.tzinfo is not None:
        return value.replace(tzinfo=reference.tzinfo)
    return value


def _consume_grant(grant: JitGrantRecord) -> None:
    used_count = int(grant.constraints.get("used_count", 0)) + 1
    grant.constraints["used_count"] = used_count
    max_uses = int(grant.constraints.get("max_uses", 1))
    if max_uses > 0 and used_count >= max_uses:
        grant.status = JitGrantStatus.USED
