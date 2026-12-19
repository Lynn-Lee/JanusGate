"""Session Gateway → PolicyDecisionService 适配器（E-4a 拆分）。"""

from __future__ import annotations

from typing import Any

from app.policy.decision import PolicyDecisionService
from app.policy.schemas import ApprovalState, PolicyDecisionRequest, ResourceRef, SubjectRef


class PolicyDecisionServiceClient:
    """Adapter from Session Gateway's dict contract into PolicyDecisionService."""

    def __init__(self, service: PolicyDecisionService) -> None:
        self.service = service

    async def evaluate(self, request: dict[str, Any]) -> dict[str, Any]:
        try:
            subject = request.get("subject", {})
            resource = request.get("resource", {})
            approval = request.get("approval")
            response = self.service.evaluate(
                PolicyDecisionRequest(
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
            )
            return response.model_dump(mode="json")
        except Exception:
            return {
                "decision": "deny",
                "reason_code": "POLICY_EVALUATE_FAILED",
                "explain": ["policy_evaluate_failed"],
                "ttl_seconds": 0,
                "obligations": [],
            }
