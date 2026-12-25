"""WorkflowService 核心：构造、请求创建/提交、查询与审计发布（E-4a 拆分）。"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from app.api.sessions.service import JitGrantSessionBinding
from app.api.workflows.notifications import can_decide
from app.api.workflows.service_models import (
    MAX_GRANT_TTL_SECONDS,
    WORKFLOW_TRANSITIONS,
    JitGrantRecord,
    TicketStepRecord,
    WorkflowRequestRecord,
    WorkflowRequestStatus,
)
from app.api.workflows.service_protocols import (
    AuditSink,
    NoopAuditSink,
    NoopSessionRevoker,
    SessionRevoker,
    WorkflowStore,
)
from app.api.workflows.service_store import InMemoryWorkflowStore, _validate_grant_for_session
from app.rbac.permissions import has_any_permission
from app.workflows.ticket_flows import TicketFlowSnapshot


class WorkflowServiceCore:
    def __init__(
        self,
        *,
        store: WorkflowStore | None = None,
        audit_sink: AuditSink | None = None,
        session_revoker: SessionRevoker | None = None,
        now: Callable[[], datetime] | None = None,
        request_id_factory: Callable[[], str] | None = None,
        grant_id_factory: Callable[[], str] | None = None,
        ticket_flow_loader: Callable[..., Any] | None = None,
    ) -> None:
        self.store = store or InMemoryWorkflowStore()
        self.audit_sink = audit_sink or NoopAuditSink()
        self.session_revoker = session_revoker or NoopSessionRevoker()
        self.now = now or (lambda: datetime.now(UTC))
        self.request_id_factory = request_id_factory or (lambda: f"wr_{uuid.uuid4().hex}")
        self.grant_id_factory = grant_id_factory or (lambda: f"jg_{uuid.uuid4().hex}")
        self.ticket_flow_loader = ticket_flow_loader
        self._enabled_flows: dict[str, TicketFlowSnapshot] = {}

    def set_enabled_ticket_flow(
        self, tenant_id: str, flow: TicketFlowSnapshot | None, *, flow_type: str = "asset_grant"
    ) -> None:
        """Test helper: bind an enabled TicketFlow for a tenant + type."""

        key = f"{tenant_id}:{flow_type}"
        if flow is None:
            self._enabled_flows.pop(key, None)
            # legacy key used by older tests
            if flow_type == "asset_grant":
                self._enabled_flows.pop(tenant_id, None)
        else:
            self._enabled_flows[key] = flow
            if flow_type == "asset_grant":
                self._enabled_flows[tenant_id] = flow

    async def _resolve_enabled_flow(
        self, tenant_id: str, *, flow_type: str = "asset_grant"
    ) -> TicketFlowSnapshot | None:
        if self.ticket_flow_loader is not None:
            try:
                loaded = self.ticket_flow_loader(tenant_id, flow_type)
            except TypeError:
                # backward-compatible loaders that only accept tenant_id
                loaded = self.ticket_flow_loader(tenant_id)
            flow: TicketFlowSnapshot | None
            if isinstance(loaded, TicketFlowSnapshot) or loaded is None:
                flow = loaded
            else:
                resolved = await loaded
                flow = resolved if isinstance(resolved, TicketFlowSnapshot) else None
            return flow
        return self._enabled_flows.get(f"{tenant_id}:{flow_type}") or (
            self._enabled_flows.get(tenant_id) if flow_type == "asset_grant" else None
        )

    async def create_request(
        self,
        *,
        actor: dict[str, Any],
        asset_id: str,
        account_id: str,
        protocol: str,
        action: str,
        reason: str,
        requested_ttl_seconds: int,
        metadata: dict[str, Any],
    ) -> WorkflowRequestRecord:
        self._validate_ttl(requested_ttl_seconds)
        request = WorkflowRequestRecord(
            id=self.request_id_factory(),
            tenant_id=str(actor.get("tenant_id", "default")),
            requester_id=str(actor["id"]),
            requester_username=str(actor.get("username", "")),
            asset_id=asset_id,
            account_id=account_id,
            protocol=protocol,
            action=action,
            reason=reason,
            requested_ttl_seconds=requested_ttl_seconds,
            created_at=self.now(),
            metadata=metadata,
        )
        await self.store.save_request(request)
        await self._publish("workflow.request.created", request, actor=actor)
        await self.store.commit()
        return request

    async def submit_request(
        self,
        request_id: str,
        *,
        actor_id: str,
        tenant_id: str,
        actor: dict[str, Any] | None = None,
    ) -> WorkflowRequestRecord:
        request = await self._get_request_for_tenant(request_id, tenant_id)
        if request.requester_id != actor_id:
            raise PermissionError("WORKFLOW_REQUESTER_MISMATCH")
        self._transition(request, WorkflowRequestStatus.PENDING)
        request.submitted_at = self.now()
        flow = await self._resolve_enabled_flow(tenant_id, flow_type="asset_grant")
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
        await self._publish(
            "workflow.request.submitted",
            request,
            actor=actor or {"id": actor_id, "tenant_id": tenant_id},
        )
        await self.store.commit()
        return request

    async def list_requests(
        self,
        *,
        actor: dict[str, Any],
    ) -> list[WorkflowRequestRecord]:
        requester_id = None if self._can_view_tenant_requests(actor) else str(actor["id"])
        return await self.store.list_requests(
            tenant_id=str(actor.get("tenant_id", "default")),
            requester_id=requester_id,
            include_assigned=True,
        )

    async def get_request(self, request_id: str, *, tenant_id: str) -> WorkflowRequestRecord | None:
        request = await self.store.get_request(request_id)
        if request is None or request.tenant_id != tenant_id:
            return None
        return request

    async def get_request_for_actor(
        self,
        request_id: str,
        *,
        actor: dict[str, Any],
    ) -> WorkflowRequestRecord | None:
        request = await self.get_request(
            request_id,
            tenant_id=str(actor.get("tenant_id", "default")),
        )
        if request is None:
            return None
        if self._can_view_tenant_requests(actor) or request.requester_id == str(actor["id"]) or can_decide(request, actor):
            return request
        return None

    async def get_grant(self, grant_id: str, *, tenant_id: str) -> JitGrantRecord | None:
        grant = await self.store.get_grant(grant_id)
        if grant is None or grant.tenant_id != tenant_id:
            return None
        return grant

    async def expire_grant(self, grant_id: str, *, tenant_id: str, now: datetime) -> None:
        await self.store.expire_grant(grant_id, tenant_id=tenant_id, now=now)
        await self.store.commit()

    async def list_active_grants(
        self, *, actor: dict[str, Any], include_recent_inactive: bool = False
    ) -> list[JitGrantRecord]:
        subject_id = None if self._can_view_tenant_grants(actor) else str(actor["id"])
        return await self.store.list_active_grants(
            tenant_id=str(actor.get("tenant_id", "default")),
            now=self.now(),
            subject_id=subject_id,
            recent_subject_id=str(actor["id"]) if include_recent_inactive else None,
        )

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
        grant = await self.store.get_grant(jit_grant_id)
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
        return JitGrantSessionBinding(
            jit_grant_id=grant.id,
            workflow_request_id=grant.workflow_request_id,
            expires_at=grant.expires_at,
            constraints=grant.constraints,
        )

    async def mark_session_bound(
        self, *, jit_grant_id: str, session_id: str, asset_login_grant_id: str = ""
    ) -> None:
        grant = await self.store.get_grant(jit_grant_id)
        if grant is None:
            raise PermissionError("JIT_GRANT_NOT_FOUND")
        grant = await self.store.reserve_grant_for_session(
            jit_grant_id=jit_grant_id,
            subject_id=grant.subject_id,
            tenant_id=grant.tenant_id,
            asset_id=grant.asset_id,
            account_id=grant.account_id,
            protocol=grant.protocol,
            action="session.connect",
            now=self.now(),
            asset_login_grant_id=asset_login_grant_id,
        )
        await self.store.commit()
        request = await self.store.get_request(grant.workflow_request_id)
        if request is not None:
            await self._publish_grant("jit.grant.used", grant, request, session_id=session_id)

    async def _get_request_for_tenant(
        self, request_id: str, tenant_id: str
    ) -> WorkflowRequestRecord:
        request = await self.get_request(request_id, tenant_id=tenant_id)
        if request is None:
            raise ValueError("WORKFLOW_REQUEST_NOT_FOUND")
        return request

    def _transition(
        self,
        request: WorkflowRequestRecord,
        next_status: WorkflowRequestStatus,
    ) -> None:
        if next_status not in WORKFLOW_TRANSITIONS[request.status]:
            raise ValueError(f"INVALID_WORKFLOW_TRANSITION:{request.status}->{next_status}")
        request.status = next_status

    def _validate_ttl(self, ttl_seconds: int) -> None:
        if ttl_seconds <= 0 or ttl_seconds > MAX_GRANT_TTL_SECONDS:
            raise ValueError("INVALID_GRANT_TTL")

    def _can_view_tenant_grants(self, actor: dict[str, Any]) -> bool:
        return self._has_any_permission(
            actor,
            {"workflow:approve", "workflow:audit", "workflow:admin", "audit:read"},
        )

    def _can_view_tenant_requests(self, actor: dict[str, Any]) -> bool:
        return self._has_any_permission(
            actor,
            {"workflow:approve", "workflow:audit", "workflow:admin", "audit:read"},
        )

    def _has_any_permission(self, actor: dict[str, Any], permissions: set[str]) -> bool:
        return has_any_permission(actor.get("permissions", []), *permissions)

    async def _publish(
        self,
        event_type: str,
        request: WorkflowRequestRecord,
        *,
        decision_reason: str = "",
        actor: dict[str, Any] | None = None,
    ) -> None:
        await self.store.notify(event_type, request)
        await self.audit_sink.publish(
            {
                "id": uuid.uuid4().hex,
                "type": event_type,
                "actor_id": str((actor or {}).get("id") or request.requester_id),
                "actor_username": str((actor or {}).get("username") or request.requester_username),
                "workflow_request_id": request.id,
                "jit_grant_id": request.grant_id,
                "tenant_id": request.tenant_id,
                "requester_id": request.requester_id,
                "approver_id": request.approver_id,
                "asset_id": request.asset_id,
                "account_id": request.account_id,
                "protocol": request.protocol,
                "action": request.action,
                "status": request.status.value,
                "decision_reason": decision_reason,
                **({"reason": request.reason} if event_type == "workflow.request.created" else {}),
                "occurred_at": self.now().isoformat(),
            }
        )

    async def _publish_grant(
        self,
        event_type: str,
        grant: JitGrantRecord,
        request: WorkflowRequestRecord,
        *,
        session_id: str = "",
        actor: dict[str, Any] | None = None,
    ) -> None:
        await self.audit_sink.publish(
            {
                "id": uuid.uuid4().hex,
                "type": event_type,
                "actor_id": str((actor or {}).get("id") or grant.subject_id),
                "actor_username": str((actor or {}).get("username") or request.requester_username),
                "workflow_request_id": request.id,
                "jit_grant_id": grant.id,
                "session_id": session_id,
                "tenant_id": grant.tenant_id,
                "subject_id": grant.subject_id,
                "asset_id": grant.asset_id,
                "account_id": grant.account_id,
                "protocol": grant.protocol,
                "action": grant.action,
                "status": grant.status.value,
                "occurred_at": self.now().isoformat(),
            }
        )
