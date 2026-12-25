"""Session Gateway → PolicyDecisionService 适配器（E-4a 拆分）。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.account import Account
from app.models.asset import Asset, Platform
from app.policy.decision import PolicyDecisionService
from app.policy.repository import permits_direct
from app.policy.schemas import ApprovalState, PolicyDecisionRequest, ResourceRef, SubjectRef
from app.tenancy.scope import ActorScope, scoped_select


class PolicyDecisionServiceClient:
    """Adapter from Session Gateway's dict contract into PolicyDecisionService."""

    def __init__(
        self,
        service: PolicyDecisionService,
        db: AsyncSession | None = None,
        scope: ActorScope | None = None,
    ) -> None:
        self.db = db
        self.scope = scope
        self.service = service

    async def evaluate(self, request: dict[str, Any]) -> dict[str, Any]:
        try:
            subject = request.get("subject", {})
            resource = request.get("resource", {})
            approval = request.get("approval")
            check = PolicyDecisionRequest(
                subject=SubjectRef(
                    id=str(subject.get("id", "")),
                    type=str(subject.get("type", "user")),
                    tenant_id=str(subject.get("tenant_id", "default")),
                ),
                action=str(request.get("action", "")),
                resource=ResourceRef(
                    id=str(resource.get("id") or resource.get("asset_id", "")),
                    type=str(resource.get("type", "asset")),
                    tenant_id=str(resource.get("tenant_id", "default")),
                ),
                context=dict(request.get("context", {})),
                approval=ApprovalState(**approval) if isinstance(approval, dict) else None,
                connector_trusted=bool(request.get("connector_trusted", False)),
            )
            response = self.service.evaluate(check)
            if self.db is not None and response.decision == "allow" and not approval:
                selector = str(check.context["account_id"])
                account = await self.db.scalar(
                    (scoped_select(Account, self.scope) if self.scope else select(Account))
                    .join(Asset, Asset.id == Account.asset_id)
                    .join(Platform, Platform.id == Asset.platform_id)
                    .where(
                        Account.tenant_id == check.subject.tenant_id,
                        Asset.tenant_id == check.subject.tenant_id,
                        Asset.is_active.is_(True),
                        Platform.is_active.is_(True),
                        cast(Account.asset_id, String) == check.resource.id,
                        Account.status == "active",
                        Account.protocol == check.context["protocol"],
                        cast(Account.id, String) == selector
                        if selector.isdigit()
                        else Account.username == selector,
                    )
                )
                if (
                    not account
                    or not response.obligations.get("permanent")
                    or not permits_direct(self.service, check, account)
                ):
                    return {"decision": "deny", "reason_code": "APPROVAL_REQUIRED"}
            return response.model_dump(mode="json")
        except Exception:
            return {
                "decision": "deny",
                "reason_code": "POLICY_EVALUATE_FAILED",
                "explain": ["policy_evaluate_failed"],
                "ttl_seconds": 0,
                "obligations": [],
            }
