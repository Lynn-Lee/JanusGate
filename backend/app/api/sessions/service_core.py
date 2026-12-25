"""SessionGatewayService 核心：会话创建/关闭/撤销生命周期与审计（E-4a 拆分）。"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from app.api.sessions.service_helpers import _public_session_failure
from app.api.sessions.service_models import (
    ALLOWED_TRANSITIONS,
    EMPTY_ID,
    ConnectionToken,
    ConnectionTokenIssue,
    ConnectorDispatchRequest,
    JitGrantSessionBinding,
    PolicyDeniedError,
    SessionRecord,
    SessionStatus,
)
from app.api.sessions.service_protocols import (
    AuditSink,
    ConnectionTokenStore,
    ConnectorScheduler,
    DenyAllPolicyClient,
    EmptyConnectionTokenStore,
    JitGrantClient,
    NoopAuditSink,
    NoopConnectorScheduler,
    NoopJitGrantClient,
    PolicyDecisionClient,
    SessionStore,
)
from app.api.sessions.service_session_store import InMemorySessionStore, SqlAlchemySessionStore
from app.services.endpoint_router import SqlAlchemyEndpointRouter
from app.workflows.audit import record_grant_use_after_commit


class SessionGatewayServiceCore:
    def __init__(
        self,
        *,
        policy_client: PolicyDecisionClient | None = None,
        token_store: ConnectionTokenStore | None = None,
        connector_scheduler: ConnectorScheduler | None = None,
        session_store: SessionStore | None = None,
        audit_sink: AuditSink | None = None,
        jit_grant_client: JitGrantClient | None = None,
        now: Callable[[], datetime] | None = None,
        session_id_factory: Callable[[], str] | None = None,
        endpoint_router: SqlAlchemyEndpointRouter | None = None,
    ) -> None:
        self.policy_client = policy_client or DenyAllPolicyClient()
        self.token_store = token_store or EmptyConnectionTokenStore()
        self.connector_scheduler = connector_scheduler or NoopConnectorScheduler()
        self.session_store = session_store or InMemorySessionStore()
        self.audit_sink = audit_sink or NoopAuditSink()
        self.jit_grant_client = jit_grant_client or NoopJitGrantClient()
        self.now = now or (lambda: datetime.now(UTC))
        self.session_id_factory = session_id_factory or (lambda: uuid.uuid4().hex)
        self.endpoint_router = endpoint_router
        self.asset_login_allow_checker: Callable[..., Awaitable[str]] | None = None

    async def _asset_login_grant_id(
        self, *, tenant_id: str, subject_id: str, asset_id: str
    ) -> str:
        if self.asset_login_allow_checker is None:
            return ""
        return await self.asset_login_allow_checker(
            tenant_id=tenant_id, subject_id=subject_id, asset_id=asset_id
        )

    async def create_session(
        self,
        *,
        subject_id: str,
        subject_group_ids: tuple[str, ...] = (),
        tenant_id: str = "default",
        asset_id: str,
        account_id: str,
        protocol: str,
        connection_token: str,
        client_ip: str = "",
        client_ip_source: str = "direct",
        jit_grant_id: str = "",
        pod: str = "",
        container: str = "",
        k8s_stream_mode: str = "pty",
        organization_id: str = "",
        defer_terminal: bool = False,
    ) -> SessionRecord:
        now = self.now()
        session = SessionRecord(
            id=self.session_id_factory(),
            subject_id=subject_id,
            tenant_id=tenant_id,
            asset_id=asset_id,
            account_id=account_id,
            protocol=protocol,
            connection_token_id=EMPTY_ID,
            client_ip=client_ip,
            client_ip_source=client_ip_source,
            jit_grant_id=jit_grant_id,
            created_at=now,
            updated_at=now,
        )
        await self._publish("session.requested", session)

        grant_binding: JitGrantSessionBinding | None = None
        try:
            if jit_grant_id:
                grant_binding = await self.jit_grant_client.validate_for_session(
                    jit_grant_id=jit_grant_id,
                    subject_id=subject_id,
                    tenant_id=tenant_id,
                    asset_id=asset_id,
                    account_id=account_id,
                    protocol=protocol,
                    action="session.connect",
                    now=now,
                )
                session.workflow_request_id = grant_binding.workflow_request_id
        except Exception as exc:
            reason_code = _public_session_failure(exc, "session jit validation failed")
            self._transition(session, SessionStatus.FAILED)
            session.failure_reason = reason_code
            await self.session_store.save(session)
            await self._publish("session.failed", session, reason_code=reason_code)
            raise

        approval = None
        if grant_binding is not None:
            approval = {
                "status": "approved",
                "grant_id": grant_binding.jit_grant_id,
                "workflow_request_id": grant_binding.workflow_request_id,
                "expires_at": grant_binding.expires_at,
                "constraints": grant_binding.constraints,
            }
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
                    "workflow_request_id": session.workflow_request_id,
                    "jit_grant_constraints": grant_binding.constraints if grant_binding else {},
                    "group_ids": list(subject_group_ids),
                },
                "approval": approval,
                "connector_trusted": True,
            }
        )
        obligations = decision.get("obligations") or {}
        if (grant_binding and grant_binding.constraints.get("terminal_mode") == "line_buffered") or obligations.get("terminal_mode") == "line_buffered":
            session.terminal_mode = "line_buffered"
        asset_login_grant_id = ""
        if decision.get("decision") != "allow":
            reason_code = str(decision.get("reason_code", "POLICY_DENY"))
            if reason_code == "LOGIN_ASSET_ACL_REVIEW_REQUIRED" and jit_grant_id:
                # 8h one-shot allow may bypass review without auto-login.
                asset_login_grant_id = await self._asset_login_grant_id(
                    tenant_id=tenant_id, subject_id=subject_id, asset_id=asset_id
                )
            if not asset_login_grant_id:
                await self._publish("session.denied", session, reason_code=reason_code)
                # Attach obligations on the exception message via a typed code.
                obligations = decision.get("obligations") or {}
                raise PolicyDeniedError(reason_code, obligations)

        try:
            token = await self.token_store.consume(connection_token, now)
            self._validate_token(token, session, now)
            session.connection_token_id = token.token_id
            self._transition(session, SessionStatus.AUTHORIZED)
            session.connector_id = token.connector_id
            await self._publish(
                "session.authorized",
                session,
                context={
                    "organization_id": organization_id,
                    "pod": pod,
                    "container": container,
                    "k8s_stream_mode": k8s_stream_mode,
                },
            )

            self._transition(session, SessionStatus.CONNECTING)
            await self._publish("session.connecting", session)
            if defer_terminal and protocol in {"ssh", "k8s", "kubernetes"}:
                # The gateway opens the channel before atomically activating and charging JIT.
                session.gateway_context = {
                    "pod": pod, "container": container, "k8s_stream_mode": k8s_stream_mode,
                    "asset_login_grant_id": asset_login_grant_id,
                }
                session.connector_session_id = f"gateway-{session.id}"
                session.connection_url = f"gateway://{session.id}"
                self._transition(session, SessionStatus.ISSUED)
                await self.session_store.save(session)
                return session
            dispatch_result = await self.connector_scheduler.dispatch(
                ConnectorDispatchRequest(
                    session_id=session.id,
                    connector_id=token.connector_id,
                    tenant_id=session.tenant_id,
                    subject_id=session.subject_id,
                    asset_id=session.asset_id,
                    account_id=session.account_id,
                    protocol=session.protocol,
                    pod=pod,
                    container=container,
                    k8s_stream_mode=k8s_stream_mode,
                )
            )
            session.connector_session_id = dispatch_result.get("connector_session_id", "")
            session.connection_url = dispatch_result.get("connection_url", "")
            self._transition(session, SessionStatus.ACTIVE)
            consumed = None
            if jit_grant_id and isinstance(self.session_store, SqlAlchemySessionStore):
                consumed = await self.session_store.save_active_with_grant(session, asset_login_grant_id)
            else:
                if jit_grant_id:
                    await self.jit_grant_client.mark_session_bound(
                        jit_grant_id=jit_grant_id,
                        session_id=session.id,
                        asset_login_grant_id=asset_login_grant_id,
                    )
                await self.session_store.save(session)
            await self._publish("session.active", session)
            if consumed is not None:
                await record_grant_use_after_commit(consumed, session.id)
            return session
        except Exception as exc:
            reason_code = _public_session_failure(exc, "session connect failed")
            await self._release_connector(session)
            session.connection_url = ""
            self._transition(session, SessionStatus.FAILED)
            session.failure_reason = reason_code
            await self.session_store.save(session)
            await self._publish("session.failed", session, reason_code=reason_code)
            raise

    async def close_session(
        self, *, session_id: str, subject_id: str, reason: str, tenant_id: str | None = None
    ) -> SessionRecord:
        session = await self.session_store.get(session_id)
        if session is None or (tenant_id and tenant_id != session.tenant_id):
            raise ValueError("SESSION_NOT_FOUND")
        if session.subject_id != subject_id:
            raise PermissionError("SESSION_OWNER_MISMATCH")
        if session.status not in {
            SessionStatus.ISSUED,
            SessionStatus.AUTHORIZED,
            SessionStatus.CONNECTING,
            SessionStatus.ACTIVE,
        }:
            raise ValueError("SESSION_NOT_CLOSABLE")

        if session.status != SessionStatus.AUTHORIZED:
            self._transition(session, SessionStatus.CLOSING)
        await self._publish("session.closing", session, reason_code=reason)
        self._transition(session, SessionStatus.CLOSED)
        await self._release_connector(session)
        session.closed_at = self.now()
        await self.session_store.save(session)
        await self._publish("session.closed", session, reason_code=reason)
        return session

    async def list_sessions(self, *, subject_id: str, tenant_id: str) -> list[SessionRecord]:
        return await self.session_store.list_by_subject(subject_id=subject_id, tenant_id=tenant_id)

    async def revoke_sessions_by_jit_grant(self, jit_grant_id: str, reason: str) -> list[str]:
        sessions = await self.session_store.list_by_jit_grant(jit_grant_id)
        revoked_session_ids: list[str] = []
        for session in sessions:
            if session.status not in {
                SessionStatus.ISSUED,
                SessionStatus.AUTHORIZED,
                SessionStatus.CONNECTING,
                SessionStatus.ACTIVE,
            }:
                continue
            if session.status is SessionStatus.AUTHORIZED:
                self._transition(session, SessionStatus.CLOSED)
            else:
                self._transition(session, SessionStatus.CLOSING)
                self._transition(session, SessionStatus.CLOSED)
            await self._release_connector(session)
            session.closed_at = self.now()
            await self.session_store.save(session)
            await self._publish("session.revoked_by_jit_grant", session, reason_code=reason)
            revoked_session_ids.append(session.id)
        return revoked_session_ids

    async def _release_connector(self, session: SessionRecord) -> None:
        """尽力释放连接器侧会话；释放失败记审计事件但不阻断网关会话关闭。

        连接器侧另有心跳租约超时兜底回收，故此处对释放失败采取降级处理，避免释放
        异常反过来卡住网关状态机。
        """

        if not session.connector_session_id:
            return
        try:
            await self.connector_scheduler.release(session.connector_session_id)
        except Exception as exc:  # noqa: BLE001 - 释放失败降级为审计事件，不得阻断关闭
            await self._publish(
                "session.connector_release_failed",
                session,
                reason_code=_public_session_failure(exc, "session connector release failed"),
            )

    def _validate_token(
        self, token: ConnectionToken, session: SessionRecord, now: datetime
    ) -> None:
        if token.expires_at <= now:
            raise ValueError("CONNECTION_TOKEN_EXPIRED")
        if token.tenant_id and token.tenant_id != session.tenant_id:
            raise ValueError("CONNECTION_TOKEN_TENANT_MISMATCH")
        if token.subject_id != session.subject_id:
            raise ValueError("CONNECTION_TOKEN_SUBJECT_MISMATCH")
        if token.asset_id != session.asset_id:
            raise ValueError("CONNECTION_TOKEN_ASSET_MISMATCH")
        if token.account_id != session.account_id:
            raise ValueError("CONNECTION_TOKEN_ACCOUNT_MISMATCH")
        if token.protocol and token.protocol != session.protocol:
            raise ValueError("CONNECTION_TOKEN_PROTOCOL_MISMATCH")
        if (token.permanent or token.jit_grant_id) and token.jit_grant_id != session.jit_grant_id:
            raise ValueError("CONNECTION_TOKEN_JIT_GRANT_MISMATCH")
        if token.action and token.action != "session.connect":
            raise ValueError("CONNECTION_TOKEN_ACTION_MISMATCH")
        if not token.connector_id:
            raise ValueError("CONNECTION_TOKEN_CONNECTOR_MISSING")

    def _transition(self, session: SessionRecord, next_status: SessionStatus) -> None:
        allowed = ALLOWED_TRANSITIONS[session.status]
        if next_status not in allowed:
            raise ValueError(f"INVALID_SESSION_TRANSITION:{session.status}->{next_status}")
        session.status = next_status
        session.updated_at = self.now()

    async def _publish(
        self,
        event_type: str,
        session: SessionRecord,
        *,
        reason_code: str = "",
        context: dict[str, str] | None = None,
    ) -> None:
        event = {
            **(context or {}),
            "id": uuid.uuid4().hex,
            "type": event_type,
            "session_id": session.id,
            "subject_id": session.subject_id,
            "tenant_id": session.tenant_id,
            "asset_id": session.asset_id,
            "account_id": session.account_id,
            "connector_id": session.connector_id,
            "workflow_request_id": session.workflow_request_id,
            "jit_grant_id": session.jit_grant_id,
            "status": session.status.value,
            "reason_code": reason_code,
            "client_ip": session.client_ip,
            "client_ip_source": session.client_ip_source,
            "occurred_at": self.now().isoformat(),
        }
        session.audit_event_ids.append(event["id"])
        await self.audit_sink.publish(event)

    async def _publish_connection_token_issued(self, issue: ConnectionTokenIssue) -> None:
        await self.audit_sink.publish(
            {
                "id": uuid.uuid4().hex,
                "type": "session.connection_token.issued",
                "subject_id": issue.subject_id,
                "tenant_id": issue.tenant_id,
                "asset_id": issue.asset_id,
                "account_id": issue.account_id,
                "workflow_request_id": issue.workflow_request_id,
                "jit_grant_id": issue.jit_grant_id,
                "protocol": issue.protocol,
                "action": issue.action,
                "expires_at": issue.expires_at.isoformat(),
                "occurred_at": self.now().isoformat(),
            }
        )
