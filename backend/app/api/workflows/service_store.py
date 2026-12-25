"""Workflow/JIT 内存 store 与 grant 校验/消费辅助（E-4a 拆分）。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.api.workflows.notifications import can_decide
from app.api.workflows.service_models import JitGrantRecord, JitGrantStatus, WorkflowRequestRecord
from app.policy.decision import PolicyDecisionService
from app.policy.schemas import PolicyDecisionRequest, PolicyRule, ResourceRef, SubjectRef
from app.workflows.login_review import ASSET_LOGIN_ALLOW_ACTION

RECENT_GRANT_WINDOW = timedelta(hours=24)


def _recent_inactive(grant: JitGrantRecord, now: datetime) -> JitGrantRecord | None:
    if grant.status == JitGrantStatus.USED:
        # Older grants have no exhaustion timestamp. Issuance is a conservative lower bound.
        used_at = grant.constraints.get("used_at")
        at = datetime.fromisoformat(used_at) if used_at else grant.issued_at
        if now - RECENT_GRANT_WINDOW <= _comparable_datetime(at, now) <= now:
            return grant
    elif grant.status in (JitGrantStatus.ACTIVE, JitGrantStatus.EXPIRED):
        if now - RECENT_GRANT_WINDOW <= _comparable_datetime(grant.expires_at, now) <= now:
            return grant.model_copy(update={"status": JitGrantStatus.EXPIRED})
    return None


def _approval_input(request: WorkflowRequestRecord) -> PolicyDecisionRequest:
    # Grant constraints come from tenant policies, never from applicant metadata.
    return PolicyDecisionRequest(
        subject=SubjectRef(id=request.requester_id, tenant_id=request.tenant_id),
        resource=ResourceRef(id=request.asset_id, type="asset", tenant_id=request.tenant_id),
        action=request.action,
        context={"protocol": request.protocol, "account_id": request.account_id},
    )


class InMemoryWorkflowStore:
    def __init__(self, *, rules: list[PolicyRule] | None = None) -> None:
        self._policy = PolicyDecisionService(rules=rules)
        self._requests: dict[str, WorkflowRequestRecord] = {}
        self._grants: dict[str, JitGrantRecord] = {}

    async def session_constraints(self, request: WorkflowRequestRecord) -> tuple[int | None, str]:
        return self._policy.session_constraints(_approval_input(request))

    async def save_request(self, request: WorkflowRequestRecord) -> WorkflowRequestRecord:
        self._requests[request.id] = request
        return request

    async def get_request(self, request_id: str) -> WorkflowRequestRecord | None:
        return self._requests.get(request_id)

    async def list_requests(
        self, *, tenant_id: str, requester_id: str | None, include_assigned: bool = False
    ) -> list[WorkflowRequestRecord]:
        return [
            request
            for request in self._requests.values()
            if request.tenant_id == tenant_id
            and (requester_id is None or request.requester_id == requester_id
                 or include_assigned and can_decide(request, {"id":requester_id}))
        ]

    async def save_grant(self, grant: JitGrantRecord) -> JitGrantRecord:
        self._grants[grant.id] = grant
        return grant

    async def notify(self, event: str, request: WorkflowRequestRecord) -> None:
        return None

    async def get_grant(self, grant_id: str) -> JitGrantRecord | None:
        return self._grants.get(grant_id)

    async def expire_grant(self, grant_id: str, *, tenant_id: str, now: datetime) -> None:
        grant = self._grants.get(grant_id)
        if (
            grant and grant.tenant_id == tenant_id and grant.status is JitGrantStatus.ACTIVE
            and _comparable_datetime(grant.expires_at, now) <= now
        ):
            grant.status = JitGrantStatus.EXPIRED

    async def list_active_grants(
        self,
        *,
        tenant_id: str,
        now: datetime,
        subject_id: str | None = None,
        recent_subject_id: str | None = None,
    ) -> list[JitGrantRecord]:
        items = []
        for grant in self._grants.values():
            if grant.tenant_id != tenant_id or (subject_id is not None and grant.subject_id != subject_id):
                continue
            if grant.status is JitGrantStatus.ACTIVE and not _exhausted(grant) and grant.expires_at > now:
                items.append(grant)
            elif grant.subject_id == recent_subject_id and (recent := _recent_inactive(grant, now)):
                items.append(recent)
        return items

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
        if asset_login_grant_id:
            review = self._grants.get(asset_login_grant_id)
            if review is None or review.tenant_id != tenant_id:
                raise PermissionError("JIT_GRANT_NOT_FOUND")
            _validate_grant_for_session(
                review, subject_id=subject_id, asset_id=asset_id, account_id=review.account_id,
                protocol=review.protocol, action=ASSET_LOGIN_ALLOW_ACTION, now=now,
            )
            _consume_grant(review, now)
        _consume_grant(grant, now)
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
    if _exhausted(grant):
        raise PermissionError("JIT_GRANT_USAGE_EXHAUSTED")


def _exhausted(grant: JitGrantRecord) -> bool:
    limit = grant.constraints.get("max_uses")
    return bool(limit and int(grant.constraints.get("used_count", 0)) >= int(limit))


def _comparable_datetime(value: datetime, reference: datetime) -> datetime:
    if value.tzinfo is None and reference.tzinfo is not None:
        return value.replace(tzinfo=reference.tzinfo)
    return value


def _consume_grant(grant: JitGrantRecord, now: datetime) -> None:
    used_count = int(grant.constraints.get("used_count", 0)) + 1
    grant.constraints["used_count"] = used_count
    if _exhausted(grant):
        grant.status = JitGrantStatus.USED
        grant.constraints["used_at"] = now.isoformat()
