"""WorkflowService 审批/拒绝/撤销与多级审批、grant 签发逻辑（E-4a 拆分）。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.api.workflows.service_core import WorkflowServiceCore
from app.api.workflows.service_models import (
    JitGrantRecord,
    JitGrantStatus,
    WorkflowRequestRecord,
    WorkflowRequestStatus,
)
from app.policy.schemas import grant_usage
from app.workflows.command_review import (
    COMMAND_ALLOW_ACTION,
    COMMAND_REVIEW_TTL_SECONDS,
    command_from_request,
    is_command_review_request,
)
from app.workflows.login_review import (
    ASSET_LOGIN_ALLOW_ACTION,
    LOGIN_ALLOW_ACTION,
    LOGIN_REVIEW_TTL_SECONDS,
    is_asset_login_review_request,
    is_login_request,
)


class WorkflowApprovalMixin(WorkflowServiceCore):
    async def approve_request(
        self,
        request_id: str,
        *,
        actor: dict[str, Any],
        decision_reason: str,
        grant_ttl_seconds: int,
    ) -> WorkflowRequestRecord:
        self._validate_ttl(grant_ttl_seconds)
        request = await self._get_request_for_tenant(
            request_id, str(actor.get("tenant_id", "default"))
        )
        if request.requester_id == str(actor["id"]):
            raise PermissionError("SELF_APPROVAL_NOT_ALLOWED")
        if request.total_levels > 0 and request.ticket_flow_id:
            return await self._approve_multi_level(
                request,
                actor=actor,
                decision_reason=decision_reason,
                grant_ttl_seconds=grant_ttl_seconds,
            )
        if is_command_review_request(request):
            self._require_overlay_review_approver(
                request,
                actor,
                mismatch_code="COMMAND_REVIEW_APPROVER_MISMATCH",
                admin_code="COMMAND_REVIEW_ADMIN_REQUIRED",
            )
            ttl = min(grant_ttl_seconds, COMMAND_REVIEW_TTL_SECONDS)
            return await self._finalize_approval(
                request,
                actor=actor,
                decision_reason=decision_reason,
                grant_ttl_seconds=ttl,
            )
        if is_login_request(request) or is_asset_login_review_request(request):
            self._require_overlay_review_approver(
                request,
                actor,
                mismatch_code="LOGIN_REVIEW_APPROVER_MISMATCH",
                admin_code="LOGIN_REVIEW_ADMIN_REQUIRED",
            )
            ttl = LOGIN_REVIEW_TTL_SECONDS
            return await self._finalize_approval(
                request,
                actor=actor,
                decision_reason=decision_reason,
                grant_ttl_seconds=ttl,
            )
        self._require_approve_permission(actor)
        return await self._finalize_approval(
            request,
            actor=actor,
            decision_reason=decision_reason,
            grant_ttl_seconds=grant_ttl_seconds,
        )

    async def _approve_multi_level(
        self,
        request: WorkflowRequestRecord,
        *,
        actor: dict[str, Any],
        decision_reason: str,
        grant_ttl_seconds: int,
    ) -> WorkflowRequestRecord:
        if request.status is not WorkflowRequestStatus.PENDING:
            raise ValueError(
                f"INVALID_WORKFLOW_TRANSITION:{request.status}->{WorkflowRequestStatus.APPROVED}"
            )
        current = next(
            (step for step in request.steps if step.level == request.current_level), None
        )
        if current is None or current.status != "pending":
            raise ValueError("TICKET_STEP_NOT_PENDING")
        actor_id = str(actor["id"])
        if actor_id not in {str(uid) for uid in current.approver_user_ids}:
            raise PermissionError("TICKET_STEP_APPROVER_MISMATCH")
        now = self.now()
        current.status = "approved"
        current.decided_by_id = actor_id
        current.decided_by_username = str(actor.get("username", ""))
        current.decided_at = now
        current.decision_reason = decision_reason
        request.approver_id = actor_id
        request.approver_username = str(actor.get("username", ""))
        request.decision_reason = decision_reason
        if request.current_level < request.total_levels:
            request.current_level += 1
            nxt = next(
                (step for step in request.steps if step.level == request.current_level), None
            )
            if nxt is not None:
                nxt.status = "pending"
            await self.store.save_request(request)
            await self._publish(
                "workflow.request.step_approved",
                request,
                decision_reason=decision_reason,
                actor=actor,
            )
            await self.store.commit()
            return request
        return await self._finalize_approval(
            request,
            actor=actor,
            decision_reason=decision_reason,
            grant_ttl_seconds=grant_ttl_seconds,
        )

    async def _finalize_approval(
        self,
        request: WorkflowRequestRecord,
        *,
        actor: dict[str, Any],
        decision_reason: str,
        grant_ttl_seconds: int,
    ) -> WorkflowRequestRecord:
        self._transition(request, WorkflowRequestStatus.APPROVED)
        now = self.now()
        if is_command_review_request(request):
            command = command_from_request(request)
            session_id = str((request.metadata or {}).get("session_id") or "")
            ttl = min(grant_ttl_seconds, request.requested_ttl_seconds, COMMAND_REVIEW_TTL_SECONDS)
            grant = JitGrantRecord(
                id=self.grant_id_factory(),
                tenant_id=request.tenant_id,
                workflow_request_id=request.id,
                subject_id=request.requester_id,
                asset_id=request.asset_id,
                account_id=request.account_id,
                protocol=request.protocol,
                action=COMMAND_ALLOW_ACTION,
                issued_at=now,
                expires_at=now + timedelta(seconds=ttl),
                max_session_ttl_seconds=ttl,
                constraints={
                    "subject_id": request.requester_id,
                    "asset_id": request.asset_id,
                    "account_id": request.account_id,
                    "protocol": request.protocol,
                    "action": COMMAND_ALLOW_ACTION,
                    "command": command,
                    "session_id": session_id,
                    "usage": "single-use",
                    "max_uses": 1,
                    "used_count": 0,
                },
            )
        elif is_login_request(request):
            # 8h window: multi-login, NOT consumed by a successful login.
            ttl = LOGIN_REVIEW_TTL_SECONDS
            grant = JitGrantRecord(
                id=self.grant_id_factory(),
                tenant_id=request.tenant_id,
                workflow_request_id=request.id,
                subject_id=request.requester_id,
                asset_id=request.asset_id or "*",
                account_id=request.account_id or "*",
                protocol=request.protocol or "*",
                action=LOGIN_ALLOW_ACTION,
                issued_at=now,
                expires_at=now + timedelta(seconds=ttl),
                max_session_ttl_seconds=ttl,
                constraints={
                    "subject_id": request.requester_id,
                    "action": LOGIN_ALLOW_ACTION,
                    "usage": "time-window",
                    "max_uses": 0,
                    "used_count": 0,
                },
            )
        elif is_asset_login_review_request(request):
            # 8h window OR one successful connect (whichever first).
            ttl = LOGIN_REVIEW_TTL_SECONDS
            grant = JitGrantRecord(
                id=self.grant_id_factory(),
                tenant_id=request.tenant_id,
                workflow_request_id=request.id,
                subject_id=request.requester_id,
                asset_id=request.asset_id,
                account_id=request.account_id or "*",
                protocol=request.protocol or "*",
                action=ASSET_LOGIN_ALLOW_ACTION,
                issued_at=now,
                expires_at=now + timedelta(seconds=ttl),
                max_session_ttl_seconds=ttl,
                constraints={
                    "subject_id": request.requester_id,
                    "asset_id": request.asset_id,
                    "account_id": request.account_id or "*",
                    "protocol": request.protocol or "*",
                    "action": ASSET_LOGIN_ALLOW_ACTION,
                    "usage": "single-use",
                    "max_uses": 1,
                    "used_count": 0,
                },
            )
        else:
            limit, mode = await self.store.session_constraints(request) if request.action == "session.connect" else (1, "raw_pty")
            grant = JitGrantRecord(
                id=self.grant_id_factory(),
                tenant_id=request.tenant_id,
                workflow_request_id=request.id,
                subject_id=request.requester_id,
                asset_id=request.asset_id,
                account_id=request.account_id,
                protocol=request.protocol,
                action=request.action,
                issued_at=now,
                expires_at=now
                + timedelta(seconds=min(grant_ttl_seconds, request.requested_ttl_seconds)),
                max_session_ttl_seconds=min(grant_ttl_seconds, request.requested_ttl_seconds),
                constraints={
                    "subject_id": request.requester_id,
                    "asset_id": request.asset_id,
                    "account_id": request.account_id,
                    "protocol": request.protocol,
                    "action": request.action,
                    **({"terminal_mode": mode} if mode == "line_buffered" else {}),
                    "usage": grant_usage(limit),
                    "max_uses": limit,
                    "used_count": 0,
                },
            )
        request.decided_at = now
        request.expires_at = grant.expires_at
        request.decision_reason = decision_reason
        request.approver_id = str(actor["id"])
        request.approver_username = str(actor.get("username", ""))
        request.grant_id = grant.id
        await self.store.save_grant(grant)
        await self.store.save_request(request)
        await self._publish(
            "workflow.request.approved",
            request,
            decision_reason=decision_reason,
            actor=actor,
        )
        await self._publish_grant("jit.grant.issued", grant, request, actor=actor)
        await self.store.commit()
        return request

    async def reject_request(
        self,
        request_id: str,
        *,
        actor: dict[str, Any],
        decision_reason: str,
    ) -> WorkflowRequestRecord:
        if not decision_reason:
            raise ValueError("DECISION_REASON_REQUIRED")
        request = await self._get_request_for_tenant(
            request_id, str(actor.get("tenant_id", "default"))
        )
        if request.requester_id == str(actor["id"]):
            raise PermissionError("SELF_APPROVAL_NOT_ALLOWED")
        if request.total_levels > 0 and request.ticket_flow_id:
            if request.status is not WorkflowRequestStatus.PENDING:
                raise ValueError(
                    f"INVALID_WORKFLOW_TRANSITION:{request.status}->{WorkflowRequestStatus.REJECTED}"
                )
            current = next(
                (step for step in request.steps if step.level == request.current_level), None
            )
            if current is None or current.status != "pending":
                raise ValueError("TICKET_STEP_NOT_PENDING")
            actor_id = str(actor["id"])
            if actor_id not in {str(uid) for uid in current.approver_user_ids}:
                raise PermissionError("TICKET_STEP_APPROVER_MISMATCH")
            now = self.now()
            current.status = "rejected"
            current.decided_by_id = actor_id
            current.decided_by_username = str(actor.get("username", ""))
            current.decided_at = now
            current.decision_reason = decision_reason
            for step in request.steps:
                if step.level > request.current_level and step.status == "not_started":
                    step.status = "not_started"
        else:
            if is_command_review_request(request):
                self._require_overlay_review_approver(
                    request,
                    actor,
                    mismatch_code="COMMAND_REVIEW_APPROVER_MISMATCH",
                    admin_code="COMMAND_REVIEW_ADMIN_REQUIRED",
                )
            elif is_login_request(request) or is_asset_login_review_request(request):
                self._require_overlay_review_approver(
                    request,
                    actor,
                    mismatch_code="LOGIN_REVIEW_APPROVER_MISMATCH",
                    admin_code="LOGIN_REVIEW_ADMIN_REQUIRED",
                )
            else:
                self._require_approve_permission(actor)
        self._transition(request, WorkflowRequestStatus.REJECTED)
        request.decided_at = self.now()
        request.decision_reason = decision_reason
        request.approver_id = str(actor["id"])
        request.approver_username = str(actor.get("username", ""))
        await self.store.save_request(request)
        await self._publish(
            "workflow.request.rejected",
            request,
            decision_reason=decision_reason,
            actor=actor,
        )
        await self.store.commit()
        return request

    async def revoke_request(
        self,
        request_id: str,
        *,
        actor: dict[str, Any],
        reason: str,
    ) -> WorkflowRequestRecord:
        request = await self._get_request_for_tenant(
            request_id, str(actor.get("tenant_id", "default"))
        )
        actor_id = str(actor["id"])
        requester_can_revoke = (
            request.requester_id == actor_id and request.status is WorkflowRequestStatus.PENDING
        )
        privileged_can_revoke = self._has_any_permission(
            actor,
            {"workflow:approve", "workflow:admin"},
        )
        if not requester_can_revoke and not privileged_can_revoke:
            raise PermissionError("WORKFLOW_REVOKE_NOT_ALLOWED")
        self._transition(request, WorkflowRequestStatus.REVOKED)
        request.revoked_at = self.now()
        request.decision_reason = reason
        if request.grant_id:
            grant = await self.get_grant(request.grant_id, tenant_id=request.tenant_id)
            if grant is not None and grant.status in {JitGrantStatus.ACTIVE, JitGrantStatus.USED}:
                grant.status = JitGrantStatus.REVOKED
                grant.revoked_at = self.now()
                await self.store.save_grant(grant)
                await self.session_revoker.revoke_sessions_by_jit_grant(
                    grant.id,
                    reason="jit_grant_revoked",
                )
                await self._publish_grant("jit.grant.revoked", grant, request, actor=actor)
        await self.store.save_request(request)
        await self._publish(
            "workflow.request.revoked", request, decision_reason=reason, actor=actor
        )
        await self.store.commit()
        return request

    def _require_command_review_approver(
        self, request: WorkflowRequestRecord, actor: dict[str, Any]
    ) -> None:
        """Backward-compatible alias for command_review no-flow approver check."""

        self._require_overlay_review_approver(
            request,
            actor,
            mismatch_code="COMMAND_REVIEW_APPROVER_MISMATCH",
            admin_code="COMMAND_REVIEW_ADMIN_REQUIRED",
        )

    def _require_overlay_review_approver(
        self,
        request: WorkflowRequestRecord,
        actor: dict[str, Any],
        *,
        mismatch_code: str,
        admin_code: str,
    ) -> None:
        """No-flow overlay review: ACL reviewers, else admin-only."""

        reviewers = (request.metadata or {}).get("reviewer_subject_ids") or []
        if not isinstance(reviewers, list):
            reviewers = []
        actor_id = str(actor["id"])
        if reviewers:
            if actor_id not in {str(uid) for uid in reviewers}:
                raise PermissionError(mismatch_code)
            return
        if not self._has_any_permission(actor, {"workflow:admin"}):
            raise PermissionError(admin_code)

    def _require_approve_permission(self, actor: dict[str, Any]) -> None:
        if not self._has_any_permission(actor, {"workflow:approve", "workflow:admin"}):
            raise PermissionError("WORKFLOW_APPROVE_NOT_ALLOWED")
