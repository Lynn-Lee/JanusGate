"""WorkflowService overlay 复核工单：命令复核/登录申请/资产登录复核（E-4a 拆分）。"""

from __future__ import annotations

import uuid
from typing import Any

from app.api.workflows.service_approval import WorkflowApprovalMixin
from app.api.workflows.service_models import (
    JitGrantRecord,
    TicketStepRecord,
    WorkflowRequestRecord,
    WorkflowRequestStatus,
)
from app.api.workflows.service_store import _consume_grant
from app.workflows.command_review import (
    COMMAND_ALLOW_ACTION,
    COMMAND_REVIEW_ACTION,
    COMMAND_REVIEW_TTL_SECONDS,
    build_command_review_metadata,
    command_from_request,
)
from app.workflows.login_review import (
    ASSET_LOGIN_ALLOW_ACTION,
    ASSET_LOGIN_REVIEW_ACTION,
    LOGIN_ALLOW_ACTION,
    LOGIN_REQUEST_ACTION,
    LOGIN_REVIEW_TTL_SECONDS,
    build_asset_login_review_metadata,
    build_login_request_metadata,
)


class WorkflowReviewMixin(WorkflowApprovalMixin):
    async def ensure_command_review_ticket(
        self,
        *,
        actor: dict[str, Any],
        asset_id: str,
        account_id: str,
        protocol: str,
        command: str,
        session_id: str | None = None,
        reviewer_subject_ids: list[str] | None = None,
    ) -> WorkflowRequestRecord:
        """Create or reuse in-progress command_review ticket (Design A)."""

        tenant_id = str(actor.get("tenant_id", "default"))
        subject_id = str(actor["id"])
        existing = await self.find_pending_command_review(
            tenant_id=tenant_id,
            subject_id=subject_id,
            asset_id=asset_id,
            command=command,
        )
        if existing is not None:
            return existing

        metadata = build_command_review_metadata(
            command=command,
            session_id=session_id,
            reviewer_subject_ids=reviewer_subject_ids,
            protocol=protocol,
            account_id=account_id,
        )
        request = await self.create_request(
            actor=actor,
            asset_id=asset_id,
            account_id=account_id or "*",
            protocol=protocol or "ssh",
            action=COMMAND_REVIEW_ACTION,
            reason="命令复核",
            requested_ttl_seconds=COMMAND_REVIEW_TTL_SECONDS,
            metadata=metadata,
        )
        # inline pending transition with command_review flow (not asset_grant)
        request = await self._submit_command_review(request, actor=actor)
        return request

    async def _submit_command_review(
        self, request: WorkflowRequestRecord, *, actor: dict[str, Any]
    ) -> WorkflowRequestRecord:
        if request.status is not WorkflowRequestStatus.DRAFT:
            raise ValueError(
                f"INVALID_WORKFLOW_TRANSITION:{request.status}->{WorkflowRequestStatus.PENDING}"
            )
        self._transition(request, WorkflowRequestStatus.PENDING)
        request.submitted_at = self.now()
        flow = await self._resolve_enabled_flow(request.tenant_id, flow_type="command_review")
        if flow is not None and flow.levels:
            request.ticket_flow_id = flow.id
            request.total_levels = flow.level_count
            request.current_level = 1
            request.steps = [
                TicketStepRecord(
                    id=f"ts_{uuid.uuid4().hex}",
                    level=level.level,
                    status="pending" if level.level == 1 else "not_started",
                    approver_user_ids=list(level.approver_user_ids),
                )
                for level in flow.levels
            ]
        else:
            request.ticket_flow_id = ""
            request.current_level = 0
            request.total_levels = 0
            request.steps = []
        await self.store.save_request(request)
        await self._publish("workflow.request.submitted", request, actor=actor)
        await self.store.commit()
        return request

    async def find_pending_command_review(
        self,
        *,
        tenant_id: str,
        subject_id: str,
        asset_id: str,
        command: str,
    ) -> WorkflowRequestRecord | None:
        requests = await self.store.list_requests(tenant_id=tenant_id, requester_id=subject_id)
        for request in requests:
            if request.status is not WorkflowRequestStatus.PENDING:
                continue
            if request.action != COMMAND_REVIEW_ACTION:
                continue
            if request.asset_id != asset_id:
                continue
            if command_from_request(request) != command:
                continue
            return request
        return None

    async def consume_command_allow_grant(
        self,
        *,
        tenant_id: str,
        subject_id: str,
        asset_id: str,
        command: str,
        session_id: str | None = None,
    ) -> JitGrantRecord | None:
        """Consume one-shot command allow if present and still valid."""

        now = self.now()
        grants = await self.store.list_active_grants(
            tenant_id=tenant_id, now=now, subject_id=subject_id
        )
        for grant in grants:
            if grant.action != COMMAND_ALLOW_ACTION:
                continue
            if grant.asset_id != asset_id:
                continue
            if str(grant.constraints.get("command") or "") != command:
                continue
            grant_session = str(grant.constraints.get("session_id") or "")
            # session end = grant bound to a session that no longer matches
            if grant_session and session_id and grant_session != session_id:
                continue
            if grant_session and not session_id:
                continue
            _consume_grant(grant, now)
            await self.store.save_grant(grant)
            await self.store.commit()
            return grant
        return None

    async def ensure_login_request_ticket(
        self,
        *,
        actor: dict[str, Any],
        reviewer_subject_ids: list[str] | None = None,
        matched_acl_id: str = "",
    ) -> WorkflowRequestRecord:
        """Create or reuse in-progress login_request ticket (same key: tenant+subject)."""

        tenant_id = str(actor.get("tenant_id", "default"))
        subject_id = str(actor["id"])
        existing = await self.find_pending_login_request(tenant_id=tenant_id, subject_id=subject_id)
        if existing is not None:
            return existing
        metadata = build_login_request_metadata(
            reviewer_subject_ids=reviewer_subject_ids,
            matched_acl_id=matched_acl_id,
        )
        request = await self.create_request(
            actor=actor,
            asset_id="*",
            account_id="*",
            protocol="*",
            action=LOGIN_REQUEST_ACTION,
            reason="登录申请",
            requested_ttl_seconds=LOGIN_REVIEW_TTL_SECONDS,
            metadata=metadata,
        )
        return await self._submit_typed_review(request, actor=actor, flow_type="login_request")

    async def ensure_asset_login_review_ticket(
        self,
        *,
        actor: dict[str, Any],
        asset_id: str,
        account_id: str = "",
        protocol: str = "",
        reviewer_subject_ids: list[str] | None = None,
        matched_acl_id: str = "",
    ) -> WorkflowRequestRecord:
        """Create or reuse in-progress asset_login_review ticket (key: subject+asset)."""

        tenant_id = str(actor.get("tenant_id", "default"))
        subject_id = str(actor["id"])
        existing = await self.find_pending_asset_login_review(
            tenant_id=tenant_id, subject_id=subject_id, asset_id=asset_id
        )
        if existing is not None:
            return existing
        metadata = build_asset_login_review_metadata(
            asset_id=asset_id,
            account_id=account_id,
            protocol=protocol,
            reviewer_subject_ids=reviewer_subject_ids,
            matched_acl_id=matched_acl_id,
        )
        request = await self.create_request(
            actor=actor,
            asset_id=asset_id,
            account_id=account_id or "*",
            protocol=protocol or "*",
            action=ASSET_LOGIN_REVIEW_ACTION,
            reason="资产登录复核",
            requested_ttl_seconds=LOGIN_REVIEW_TTL_SECONDS,
            metadata=metadata,
        )
        return await self._submit_typed_review(request, actor=actor, flow_type="asset_login_review")

    async def _submit_typed_review(
        self,
        request: WorkflowRequestRecord,
        *,
        actor: dict[str, Any],
        flow_type: str,
    ) -> WorkflowRequestRecord:
        if request.status is not WorkflowRequestStatus.DRAFT:
            raise ValueError(
                f"INVALID_WORKFLOW_TRANSITION:{request.status}->{WorkflowRequestStatus.PENDING}"
            )
        self._transition(request, WorkflowRequestStatus.PENDING)
        request.submitted_at = self.now()
        flow = await self._resolve_enabled_flow(request.tenant_id, flow_type=flow_type)
        if flow is not None and flow.levels:
            request.ticket_flow_id = flow.id
            request.total_levels = flow.level_count
            request.current_level = 1
            request.steps = [
                TicketStepRecord(
                    id=f"ts_{uuid.uuid4().hex}",
                    level=level.level,
                    status="pending" if level.level == 1 else "not_started",
                    approver_user_ids=list(level.approver_user_ids),
                )
                for level in flow.levels
            ]
        else:
            request.ticket_flow_id = ""
            request.current_level = 0
            request.total_levels = 0
            request.steps = []
        await self.store.save_request(request)
        await self._publish("workflow.request.submitted", request, actor=actor)
        await self.store.commit()
        return request

    async def find_pending_login_request(
        self, *, tenant_id: str, subject_id: str
    ) -> WorkflowRequestRecord | None:
        requests = await self.store.list_requests(tenant_id=tenant_id, requester_id=subject_id)
        for request in requests:
            if request.status is not WorkflowRequestStatus.PENDING:
                continue
            if request.action != LOGIN_REQUEST_ACTION:
                continue
            return request
        return None

    async def find_pending_asset_login_review(
        self, *, tenant_id: str, subject_id: str, asset_id: str
    ) -> WorkflowRequestRecord | None:
        requests = await self.store.list_requests(tenant_id=tenant_id, requester_id=subject_id)
        for request in requests:
            if request.status is not WorkflowRequestStatus.PENDING:
                continue
            if request.action != ASSET_LOGIN_REVIEW_ACTION:
                continue
            if request.asset_id != asset_id:
                continue
            return request
        return None

    async def has_login_allow_grant(
        self, *, tenant_id: str, subject_id: str
    ) -> JitGrantRecord | None:
        """Return active login.allow grant in 8h window without consuming it."""

        now = self.now()
        grants = await self.store.list_active_grants(
            tenant_id=tenant_id, now=now, subject_id=subject_id
        )
        for grant in grants:
            if grant.action != LOGIN_ALLOW_ACTION:
                continue
            if grant.subject_id != subject_id:
                continue
            return grant
        return None

    async def consume_asset_login_allow_grant(
        self, *, tenant_id: str, subject_id: str, asset_id: str
    ) -> JitGrantRecord | None:
        """Consume one-shot asset_login.allow (or return None if expired/missing)."""

        now = self.now()
        grants = await self.store.list_active_grants(
            tenant_id=tenant_id, now=now, subject_id=subject_id
        )
        for grant in grants:
            if grant.action != ASSET_LOGIN_ALLOW_ACTION:
                continue
            if grant.asset_id != asset_id:
                continue
            _consume_grant(grant, now)
            await self.store.save_grant(grant)
            await self.store.commit()
            return grant
        return None

    async def peek_asset_login_allow_grant(
        self, *, tenant_id: str, subject_id: str, asset_id: str
    ) -> JitGrantRecord | None:
        """Return active asset_login.allow without consuming (pre-connect check)."""

        now = self.now()
        grants = await self.store.list_active_grants(
            tenant_id=tenant_id, now=now, subject_id=subject_id
        )
        for grant in grants:
            if grant.action != ASSET_LOGIN_ALLOW_ACTION:
                continue
            if grant.asset_id != asset_id:
                continue
            return grant
        return None
