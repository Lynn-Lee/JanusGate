"""SessionGatewayService 授权路径：连接令牌签发与图形会话授权（E-4a 拆分）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.api.sessions.service_core import SessionGatewayServiceCore
from app.api.sessions.service_helpers import (
    _comparable_datetime,
    _connection_token_ttl,
    _enum_value,
)
from app.api.sessions.service_models import (
    EMPTY_ID,
    ConnectionToken,
    ConnectionTokenIssue,
    JitGrantSessionBinding,
    PolicyDeniedError,
)


class SessionAuthorizationMixin(SessionGatewayServiceCore):
    async def issue_connection_token(
        self,
        *,
        subject_id: str,
        tenant_id: str = "default",
        asset_id: str,
        account_id: str,
        protocol: str,
        jit_grant_id: str,
        action: str = "session.connect",
    ) -> ConnectionTokenIssue:
        now = self.now()
        grant = await self.jit_grant_client.get_grant(jit_grant_id, tenant_id=tenant_id)
        if grant is None:
            raise PermissionError("JIT_GRANT_NOT_FOUND")
        self._validate_grant_snapshot_for_token(
            grant,
            subject_id=subject_id,
            asset_id=asset_id,
            account_id=account_id,
            protocol=protocol,
            action=action,
            now=now,
        )
        grant_expires_at = _comparable_datetime(grant.expires_at, now)
        token_expires_at = min(now + _connection_token_ttl(), grant_expires_at)
        connector_id = str(getattr(grant, "connector_id", "default-connector"))
        if self.endpoint_router is not None:
            try:
                route = await self.endpoint_router.route(
                    tenant_id=tenant_id,
                    asset_id=asset_id,
                    protocol=protocol,
                )
            except Exception as exc:  # noqa: BLE001 - routing must fail closed
                raise PermissionError("ENDPOINT_ROUTE_UNAVAILABLE") from exc
            if route.matched:
                if route.connector_id is None:
                    raise PermissionError("ENDPOINT_ROUTE_UNAVAILABLE")
                connector_id = route.connector_id
        issue = await self.token_store.issue(
            ConnectionToken(
                token_id=EMPTY_ID,
                subject_id=subject_id,
                tenant_id=tenant_id,
                asset_id=asset_id,
                account_id=account_id,
                protocol=protocol,
                action=action,
                jit_grant_id=jit_grant_id,
                workflow_request_id=str(getattr(grant, "workflow_request_id", "")),
                connector_id=connector_id,
                expires_at=token_expires_at,
            )
        )
        await self._publish_connection_token_issued(issue)
        return issue

    async def authorize_graphical_session(
        self,
        *,
        subject_id: str,
        subject_group_ids: tuple[str, ...] = (),
        tenant_id: str = "default",
        asset_id: str,
        account_id: str,
        protocol: str,
        jit_grant_id: str,
        client_ip: str = "",
        client_ip_source: str = "direct",
    ) -> JitGrantSessionBinding:
        """复用 JIT + PolicyDecisionService 授权图形会话，不消费普通 token。"""

        now = self.now()
        binding = await self.jit_grant_client.validate_for_session(
            jit_grant_id=jit_grant_id,
            subject_id=subject_id,
            tenant_id=tenant_id,
            asset_id=asset_id,
            account_id=account_id,
            protocol=protocol,
            action="session.connect",
            now=now,
        )
        decision = await self.policy_client.evaluate(
            {
                "subject": {"id": subject_id, "type": "user", "tenant_id": tenant_id},
                "action": "session.connect",
                "resource": {
                    "id": asset_id,
                    "type": "asset",
                    "asset_id": asset_id,
                    "account_id": account_id,
                    "protocol": protocol,
                    "tenant_id": tenant_id,
                },
                "context": {
                    "client_ip": client_ip,
                    "client_ip_source": client_ip_source,
                    "account_id": account_id,
                    "protocol": protocol,
                    "jit_grant_id": jit_grant_id,
                    "workflow_request_id": binding.workflow_request_id,
                    "jit_grant_constraints": binding.constraints,
                    "group_ids": list(subject_group_ids),
                },
                "approval": {
                    "status": "approved",
                    "grant_id": binding.jit_grant_id,
                    "workflow_request_id": binding.workflow_request_id,
                    "expires_at": binding.expires_at,
                    "constraints": binding.constraints,
                },
                "connector_trusted": True,
            }
        )
        if decision.get("decision") != "allow":
            reason_code = str(decision.get("reason_code", "POLICY_DENY"))
            if (
                reason_code == "LOGIN_ASSET_ACL_REVIEW_REQUIRED"
                and await self._has_asset_login_allow(
                    tenant_id=tenant_id, subject_id=subject_id, asset_id=asset_id
                )
            ):
                await self._consume_asset_login_allow(
                    tenant_id=tenant_id, subject_id=subject_id, asset_id=asset_id
                )
                return binding
            raise PolicyDeniedError(
                reason_code,
                decision.get("obligations") or {},
            )
        return binding

    def _validate_grant_snapshot_for_token(
        self,
        grant: Any,
        *,
        subject_id: str,
        asset_id: str,
        account_id: str,
        protocol: str,
        action: str,
        now: datetime,
    ) -> None:
        status = _enum_value(getattr(grant, "status", ""))
        if status != "active":
            raise PermissionError(f"JIT_GRANT_NOT_ACTIVE:{status}")
        expires_at = _comparable_datetime(grant.expires_at, now)
        if expires_at <= now:
            raise PermissionError("JIT_GRANT_EXPIRED")
        if str(getattr(grant, "subject_id", "")) != subject_id:
            raise PermissionError("JIT_GRANT_SUBJECT_MISMATCH")
        if str(getattr(grant, "asset_id", "")) != asset_id:
            raise PermissionError("JIT_GRANT_ASSET_MISMATCH")
        if str(getattr(grant, "account_id", "")) != account_id:
            raise PermissionError("JIT_GRANT_ACCOUNT_MISMATCH")
        if str(getattr(grant, "protocol", "")) != protocol:
            raise PermissionError("JIT_GRANT_PROTOCOL_MISMATCH")
        if str(getattr(grant, "action", "")) != action:
            raise PermissionError("JIT_GRANT_ACTION_MISMATCH")
