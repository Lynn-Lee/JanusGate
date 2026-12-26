"""Session Gateway API routes."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import AsyncExitStack, suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any, NoReturn, cast
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from app.api.audits.service import audit_service
from app.api.sessions.access import load_session, scoped_organization, visible
from app.api.sessions.schemas import (
    GraphicalSessionTokenRequest,
    GraphicalSessionTokenResponse,
    SessionCloseRequest,
    SessionConnectionTokenRequest,
    SessionConnectionTokenResponse,
    SessionCreateRequest,
    SessionListResponse,
    SessionResponse,
)
from app.api.sessions.service import (
    ConnectionTokenStore,
    ConnectorDispatchRequest,
    InMemoryConnectionTokenStore,
    PolicyDecisionServiceClient,
    RedisConnectionTokenClient,
    RedisConnectionTokenStore,
    SessionGatewayService,
    SqlAlchemySessionStore,
)
from app.api.sessions.timing import TimedGraphicalSocket, expiries, idle_seconds, session_clock
from app.connectors.asset_vault_resolver import AssetVaultSessionConnectionResolver
from app.connectors.session_runtime import build_production_session_resolver
from app.connectors.ssh_channel import SshChannelError
from app.core.config import settings
from app.core.database import AsyncSessionLocal, get_db, get_read_db
from app.core.deps import current_login_user, current_user, require_ws_origin, websocket_ticket
from app.core.redis import create_redis_client
from app.graphical.failure_reason import (
    GRAPHICAL_LOG_ALLOWLIST,
    graphical_failure_reason,
    is_allowlisted_failure_reason,
)
from app.graphical.gateway import GraphicalGatewayError
from app.graphical.lease import (
    GRAPHICAL_PROTOCOLS,
    GraphicalLeaseError,
    GraphicalSessionLeaseService,
)
from app.graphical.lifecycle import sync_graphical_session
from app.graphical.object_storage import (
    S3CompatibleGraphicalRecordingStore,
    S3CompatibleObjectStorageClient,
)
from app.graphical.proxy import GuacamoleWebSocketProxy
from app.graphical.recording import (
    GraphicalRecordingCoordinator,
    GraphicalRecordingStore,
    LocalGraphicalRecordingStore,
)
from app.models.graphical import GraphicalSessionLease
from app.models.session import SessionModel
from app.models.session_recording import SessionRecording
from app.policy.decision import PolicyDecisionService
from app.rbac.permissions import has_permission, require_permission_or_403
from app.services.endpoint_router import SqlAlchemyEndpointRouter
from app.services.gateway_coordination import AttachmentConflictError
from app.services.safe_exception import log_redacted_exception
from app.services.session_events import notify_session_changed, session_signal
from app.services.session_public_error import SESSION_LOG_ALLOWLIST, session_public_error
from app.workflows.audit import WorkflowAuditSink

if TYPE_CHECKING:
    from app.connectors.session_runtime import ConnectorRuntimeScheduler

router = APIRouter(prefix="/sessions", tags=["会话网关"])

# 无授权 / 判定失败对外一律「资产不存在」，不暴露「没有权限」。
_ASSET_CONNECT_DENY_REASONS = frozenset(
    {
        "ASSET_PERMISSION_DENIED",
        "POLICY_EVALUATE_FAILED",
        "POLICY_CLIENT_NOT_CONFIGURED",
        "NO_MATCHING_POLICY",
        "COMMAND_POLICY_STORE_UNAVAILABLE",
        "ENDPOINT_ROUTE_UNAVAILABLE",
    }
)


def build_connection_token_store(
    *,
    store: str = settings.SESSION_CONNECTION_TOKEN_STORE,
    redis_url: str = settings.REDIS_URL,
    redis_key_prefix: str = settings.SESSION_CONNECTION_TOKEN_REDIS_KEY_PREFIX,
    redis_factory: Callable[[str], RedisConnectionTokenClient] | None = None,
) -> ConnectionTokenStore:
    if store == "memory":
        return InMemoryConnectionTokenStore()
    if store == "redis":
        redis_settings = settings.model_copy(update={"REDIS_URL": redis_url})
        factory = redis_factory or (
            lambda _url: cast(RedisConnectionTokenClient, create_redis_client(settings=redis_settings))
        )
        return RedisConnectionTokenStore(factory(redis_url), key_prefix=redis_key_prefix)
    raise ValueError("UNSUPPORTED_SESSION_CONNECTION_TOKEN_STORE")


_OVERLAY_CONNECT_DENY_REASONS = frozenset(
    {
        "LOGIN_ASSET_ACL_REJECTED",
        "CONNECT_METHOD_ACL_REJECTED",
        "HOST_KEY_UNAPPROVED",
        "HOST_KEY_REJECTED",
        "HOST_KEY_CHANGED",
        "SSH_TRUSTED_HOST_KEY_MISSING",
        "SSH_HOST_KEY_REJECTED",
        "CONNECTOR_PROTOCOL_UNSUPPORTED",
        "CONNECTOR_TARGET_UNRESOLVED",
        "ZONE_GATEWAY_UNAVAILABLE",
        "K8S_NAMESPACE_FORBIDDEN",
        "K8S_NAMESPACE_OVERREACH",
        "K8S_NAMESPACE_MISSING",
        "K8S_TARGET_INCOMPLETE",
        "K8S_POD_REQUIRED",
        "K8S_CONTAINER_FORBIDDEN",
        "K8S_TLS_CA_INVALID",
        "K8S_CREDENTIAL_MISSING",
        "K8S_COMMAND_DENIED",
        "K8S_TLS_HANDSHAKE_FAILED",
        "K8S_EXEC_REJECTED",
        "K8S_CONNECT_TIMEOUT",
        "K8S_CONNECT_FAILED",
    }
)

_K8S_HTTPS_CA_DENY_REASONS = frozenset(
    {
        "K8S_INSECURE_TRANSPORT",
        "K8S_TLS_CA_MISSING",
        "K8S_HTTPS_CA_REQUIRED",
    }
)
K8S_HTTPS_CA_DENIED_COPY = "无法连接（需要 HTTPS 和 CA）"
logger = logging.getLogger(__name__)


def _raise_connect_denied(exc: BaseException) -> NoReturn:
    log_redacted_exception(logger, "session connect denied", exc, allowlist=SESSION_LOG_ALLOWLIST)
    reason = getattr(exc, "code", None) or str(exc)
    if reason == "APPROVAL_REQUIRED":
        raise HTTPException(403, detail={"code": reason}) from exc
    if reason in _ASSET_CONNECT_DENY_REASONS:
        raise HTTPException(status_code=404, detail="资产不存在") from exc
    if reason in _K8S_HTTPS_CA_DENY_REASONS:
        raise HTTPException(status_code=403, detail=K8S_HTTPS_CA_DENIED_COPY) from exc
    if reason == "LOGIN_ASSET_ACL_REVIEW_REQUIRED":
        from app.workflows.login_review import USER_MSG_ASSET_LOGIN_PENDING

        obligations = getattr(exc, "obligations", None) or {}
        reviewers = obligations.get("reviewer_subject_ids") or []
        if not isinstance(reviewers, list):
            reviewers = []
        raise HTTPException(
            status_code=403,
            detail={
                "code": "ASSET_LOGIN_REVIEW_REQUIRED",
                "message": USER_MSG_ASSET_LOGIN_PENDING,
                "can_apply": True,
                "reviewer_subject_ids": [str(item) for item in reviewers],
                "matched_acl_id": str(obligations.get("matched_acl_id") or ""),
            },
        ) from exc
    if reason in _OVERLAY_CONNECT_DENY_REASONS:
        raise HTTPException(status_code=403, detail="无法连接") from exc
    if "没有权限" in str(reason) or "越权" in str(reason):
        raise HTTPException(status_code=403, detail="无法连接") from exc
    raise HTTPException(status_code=403, detail=session_public_error(exc)) from exc


async def _tenant_policy_client(
    db: AsyncSession, user: dict[str, Any]
) -> PolicyDecisionServiceClient:
    """按租户装载 PolicyDecisionService（含 AssetPermission）。库失败 fail-closed。"""

    from app.policy.repository import build_tenant_policy_service
    from app.tenancy.scope import actor_scope_from_user
    from app.workflows.repository import SQLAlchemyWorkflowRepository

    scope = actor_scope_from_user(user)
    try:
        policies = await SQLAlchemyWorkflowRepository(db).list_approval_policies(tenant_id=scope.tenant_id)
        service = await build_tenant_policy_service(db, scope, approval_policies=policies)
    except Exception:
        service = PolicyDecisionService(asset_permissions=[])
    return PolicyDecisionServiceClient(service, db, scope)


def _production_connector_scheduler() -> ConnectorRuntimeScheduler:
    from app.connectors.session_runtime import build_production_connector_scheduler

    return build_production_connector_scheduler()


_session_gateway_service = SessionGatewayService(
    token_store=build_connection_token_store(),
    session_store=SqlAlchemySessionStore(),
    connector_scheduler=_production_connector_scheduler(),
)
_endpoint_router = SqlAlchemyEndpointRouter(AsyncSessionLocal)
_graphical_lease_service = GraphicalSessionLeaseService(AsyncSessionLocal)


def recording_store(*, terminal: bool = False) -> GraphicalRecordingStore:
    if settings.GRAPHICAL_RECORDING_STORE == "s3":
        client = S3CompatibleObjectStorageClient(
            endpoint=settings.GRAPHICAL_RECORDING_S3_ENDPOINT,
            region=settings.GRAPHICAL_RECORDING_S3_REGION,
            access_key=settings.GRAPHICAL_RECORDING_S3_ACCESS_KEY,
            secret_key=settings.GRAPHICAL_RECORDING_S3_SECRET_KEY,
            session_token=settings.GRAPHICAL_RECORDING_S3_SESSION_TOKEN,
            bucket=settings.GRAPHICAL_RECORDING_S3_BUCKET,
        )
        return S3CompatibleGraphicalRecordingStore(
            terminal=terminal,
            client=client,
            bucket=settings.GRAPHICAL_RECORDING_S3_BUCKET,
            key_prefix=settings.GRAPHICAL_RECORDING_S3_PREFIX,
            spool_root=settings.GRAPHICAL_RECORDING_ROOT,
        )
    return LocalGraphicalRecordingStore(settings.GRAPHICAL_RECORDING_ROOT, terminal=terminal)


def _build_graphical_recording_coordinator() -> GraphicalRecordingCoordinator:
    return GraphicalRecordingCoordinator(session_factory=AsyncSessionLocal, store=recording_store())


_graphical_recording_coordinator = _build_graphical_recording_coordinator()
_workflow_audit_sink = WorkflowAuditSink(audit_service)
_fail_closed_policy_client = PolicyDecisionServiceClient(
    PolicyDecisionService(asset_permissions=[])
)


def get_session_revoker() -> SessionGatewayService:
    return _session_gateway_service


def get_graphical_lease_service() -> GraphicalSessionLeaseService:
    return _graphical_lease_service


def get_graphical_resolver() -> AssetVaultSessionConnectionResolver:
    return build_production_session_resolver()


def get_graphical_websocket_proxy() -> GuacamoleWebSocketProxy:
    if not settings.GRAPHICAL_GATEWAY_ENABLED:
        raise GraphicalGatewayError("GRAPHICAL_GATEWAY_DISABLED")
    return GuacamoleWebSocketProxy(
        host=settings.GRAPHICAL_GATEWAY_HOST,
        port=settings.GRAPHICAL_GATEWAY_PORT,
        timeout_seconds=settings.GRAPHICAL_GATEWAY_TIMEOUT_SECONDS,
    )


def get_graphical_recording_coordinator() -> GraphicalRecordingCoordinator:
    return _graphical_recording_coordinator


def app_service(request: HTTPConnection) -> SessionGatewayService:
    return cast(SessionGatewayService, request.app.state.session_service)


async def get_session_gateway_service(
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
    base: Annotated[SessionGatewayService, Depends(app_service)] = _session_gateway_service,
) -> SessionGatewayService:
    return _build_session_gateway_service(
        db, policy_client=await _tenant_policy_client(db, user), base=base
    )


def get_read_session_gateway_service(
    db: AsyncSession = Depends(get_read_db),
) -> SessionGatewayService:
    return _build_session_gateway_service(db)


def _build_session_gateway_service(
    db: AsyncSession,
    *,
    policy_client: PolicyDecisionServiceClient | None = None,
    base: SessionGatewayService = _session_gateway_service,
) -> SessionGatewayService:
    from app.api.workflows.service import SQLAlchemyWorkflowStore, WorkflowService

    workflow_service = WorkflowService(
        store=SQLAlchemyWorkflowStore(db),
        audit_sink=_workflow_audit_sink,
        session_revoker=base,
    )

    async def _peek_allow(*, tenant_id: str, subject_id: str, asset_id: str) -> str:
        grant = await workflow_service.peek_asset_login_allow_grant(
            tenant_id=tenant_id, subject_id=subject_id, asset_id=asset_id
        )
        return grant.id if grant else ""

    service = SessionGatewayService(
        policy_client=policy_client or _fail_closed_policy_client,
        token_store=base.token_store,
        connector_scheduler=base.connector_scheduler,
        session_store=base.session_store,
        audit_sink=_workflow_audit_sink,
        jit_grant_client=workflow_service,
        now=base.now,
        session_id_factory=base.session_id_factory,
        endpoint_router=_endpoint_router,
    )
    service.asset_login_allow_checker = _peek_allow
    return service


def get_request_client_ip(request: Request) -> tuple[str, str]:
    if request.client is None:
        return "", "request.client"
    return request.client.host, "request.client"


@router.post("/connection-tokens", status_code=201)
@router.post(
    "/connection-token",
    response_model=SessionConnectionTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def issue_connection_token(
    data: SessionConnectionTokenRequest,
    user: dict[str, Any] = Depends(current_login_user),
    service: SessionGatewayService = Depends(get_session_gateway_service),
) -> SessionConnectionTokenResponse:
    require_permission_or_403(user, "sessions:connect")
    try:
        issue = await service.issue_connection_token(
            subject_id=str(user["id"]),
            tenant_id=str(user.get("tenant_id", "default")),
            asset_id=data.asset_id,
            account_id=data.account_id,
            protocol=data.protocol,
            action=data.action,
            subject_group_ids=tuple(map(str, user.get("group_ids", ()))),
            jit_grant_id=data.jit_grant_id or "",
        )
    except PermissionError as exc:
        _raise_connect_denied(exc)
    except ValueError as exc:
        log_redacted_exception(logger, "connection token rejected", exc, allowlist=SESSION_LOG_ALLOWLIST)
        raise HTTPException(status_code=400, detail=session_public_error(exc)) from exc
    return SessionConnectionTokenResponse.from_issue(issue)


@router.post(
    "/graphical-token",
    response_model=GraphicalSessionTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def issue_graphical_token(
    data: GraphicalSessionTokenRequest,
    user: dict[str, Any] = Depends(current_login_user),
    service: SessionGatewayService = Depends(get_session_gateway_service),
    lease_service: GraphicalSessionLeaseService = Depends(get_graphical_lease_service),
) -> GraphicalSessionTokenResponse:
    require_permission_or_403(user, "sessions:connect")
    protocol = data.protocol.lower()
    if protocol not in GRAPHICAL_PROTOCOLS:
        raise HTTPException(status_code=400, detail="GRAPHICAL_PROTOCOL_UNSUPPORTED")
    try:
        binding = await service.authorize_graphical_session(
            subject_id=str(user["id"]),
            subject_group_ids=tuple(str(group_id) for group_id in user.get("group_ids", ())),
            tenant_id=str(user.get("tenant_id", "default")),
            asset_id=data.asset_id,
            account_id=data.account_id,
            protocol=protocol,
            jit_grant_id=data.jit_grant_id or "",
        )
        session_id = f"graphical-{uuid4().hex}"
        await sync_graphical_session(
            lease_service.session_factory,
            session_id=session_id,
            tenant_id=str(user.get("tenant_id", "default")),
            subject_id=str(user["id"]),
            asset_id=data.asset_id,
            account_id=data.account_id,
            protocol=protocol,
            status="issued",
            organization_id=str(user.get("organization_id") or ""),
            jit_grant_id=data.jit_grant_id or "",
            workflow_request_id=binding.workflow_request_id if binding else "",
            actor_username=str(user.get("username") or ""),
            event_type="session.graphical.issued",
            message="图形会话已签发",
        )
        issue = await lease_service.issue(
            tenant_id=str(user.get("tenant_id", "default")),
            subject_id=str(user["id"]),
            session_id=session_id,
            asset_id=data.asset_id,
            account_id=data.account_id,
            protocol=protocol,
            asset_login_grant_id=binding.asset_login_grant_id if binding else "",
            ttl_seconds=30,
        )
    except PermissionError as exc:
        _raise_connect_denied(exc)
    except ValueError as exc:
        log_redacted_exception(logger, "graphical token rejected", exc, allowlist=SESSION_LOG_ALLOWLIST)
        raise HTTPException(status_code=400, detail=session_public_error(exc)) from exc
    return GraphicalSessionTokenResponse(
        lease_id=issue.lease_id,
        session_id=session_id,
        ws_ticket=issue.ticket,
        graphical_ticket=issue.ticket,
        expires_at=issue.expires_at.isoformat(),
        workflow_request_id=binding.workflow_request_id if binding else "",
        asset_id=data.asset_id,
        account_id=data.account_id,
        protocol=protocol,
    )


ws_router = APIRouter(prefix="/sessions")


@ws_router.websocket("/graphical/{lease_id}/ws", dependencies=[Depends(require_ws_origin)])
async def graphical_websocket(
    websocket: WebSocket,
    lease_id: str,
    ticket: str = Depends(websocket_ticket),
    lease_service: GraphicalSessionLeaseService = Depends(get_graphical_lease_service),
    resolver: AssetVaultSessionConnectionResolver = Depends(get_graphical_resolver),
    proxy: GuacamoleWebSocketProxy = Depends(get_graphical_websocket_proxy),
    recording: GraphicalRecordingCoordinator = Depends(get_graphical_recording_coordinator),
) -> None:
    """消费 bearer ticket，把浏览器 Guacamole 流代理到内部 guacd。"""

    lease = None
    activated = False
    recording_id: int | None = None
    recording_handle = None
    recording_finished = False
    recording_error = False
    stack = AsyncExitStack()
    renewal = None
    try:
        lease = await lease_service.claim_gateway_ticket(lease_id, ticket)
        if getattr(lease_service, "session_factory", None) and isinstance(websocket, WebSocket):
            attachment, renewal = await stack.enter_async_context(
                websocket.app.state.gateway.attach(lease.session_id, lease_service.session_factory)
            )
        request = ConnectorDispatchRequest(
            session_id=lease.session_id,
            connector_id="graphical-gateway",
            tenant_id=lease.tenant_id,
            subject_id=lease.subject_id,
            asset_id=lease.asset_id,
            account_id=lease.account_id,
            protocol=lease.protocol,
        )
        parameters = await resolver.resolve_graphical(request)
        recording_id, recording_handle = await recording.begin(
            tenant_id=lease.tenant_id,
            session_id=lease.session_id,
            subject_id=lease.subject_id,
            asset_id=lease.asset_id,
            account_id=lease.account_id,
            protocol=lease.protocol,
        )
        await lease_service.attach_recording(
            lease_id,
            tenant_id=lease.tenant_id,
            recording_id=recording_id,
        )

        async def on_ready(gateway_session_id: str) -> None:
            nonlocal activated
            await lease_service.activate(
                lease_id,
                tenant_id=lease.tenant_id,
                gateway_session_id=gateway_session_id,
            )
            activated = True
            if getattr(lease_service, "session_factory", None):
                await sync_graphical_session(
                    lease_service.session_factory,
                    session_id=lease.session_id,
                    tenant_id=lease.tenant_id,
                    subject_id=lease.subject_id,
                    asset_id=lease.asset_id,
                    account_id=lease.account_id,
                    protocol=lease.protocol,
                    status="active",
                    event_type="session.graphical.active",
                    message="Graphical session connected",
                )

        async def on_server_data(data: bytes) -> None:
            nonlocal recording_error
            if recording_handle is not None:
                try:
                    await recording.write(recording_handle, data)
                except Exception:
                    recording_error = True
                    raise

        clock = None
        if isinstance(websocket, WebSocket) and getattr(lease_service, "session_factory", None):
            async with lease_service.session_factory() as db:
                model = await db.get(SessionModel, lease.session_id)
                if model:
                    clock = await session_clock(db, lease.tenant_id, model.jit_grant_id)
        stream = asyncio.create_task(
            proxy.run(
                TimedGraphicalSocket(websocket, clock) if clock else websocket,
                protocol=lease.protocol,
                parameters=parameters,
                on_ready=on_ready,
                on_server_data=on_server_data,
            )
        )
        changed: asyncio.Task[bool] | None = None
        try:
            broker = getattr(websocket.app.state, "observation_broker", None) if clock else None
            async with session_signal(lease.session_id, broker) as signal:
                while True:
                    changed = asyncio.create_task(
                        signal.wait(
                            None if not clock else clock.seconds_until_event() if activated else 1.0
                        )
                    )
                    done, _ = await asyncio.wait(
                        {stream, changed, renewal} if renewal else {stream, changed},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if renewal in done:
                        raise GraphicalLeaseError("GRAPHICAL_LEASE_STATE_INVALID")
                    if stream in done:
                        await stream
                        break
                    if activated and clock and (frame := clock.tick()):
                        await websocket.send_json(frame)
                        if frame["type"] == "terminated":
                            await websocket.close(code=4409)
                            from app.services.gateway_terminal import close_owned_terminal

                            async with lease_service.session_factory() as db:
                                await close_owned_terminal(db, lease.session_id, attachment, str(frame["reason"]))
                            break
                    current = await lease_service.get(lease_id, tenant_id=lease.tenant_id)
                    if current.closed_at:
                        await websocket.close(code=4410)
                        break
        finally:
            for task in (stream, changed):
                if task and not task.done():
                    task.cancel()
            await asyncio.gather(*(t for t in (stream, changed) if t), return_exceptions=True)
        if activated:
            if recording_id is not None and recording_handle is not None:
                recording_error = True
                await recording.finalize(
                    recording_id,
                    tenant_id=lease.tenant_id,
                    handle=recording_handle,
                )
                recording_finished = True
                recording_error = False
            await lease_service.close(lease_id, tenant_id=lease.tenant_id)
            await _sync_graphical_terminal(lease_service, lease, status="closed")
        else:
            if recording_id is not None and recording_handle is not None:
                await recording.abort(
                    recording_id,
                    tenant_id=lease.tenant_id,
                    handle=recording_handle,
                    reason="GRAPHICAL_GATEWAY_NOT_READY",
                )
                recording_finished = True
            await lease_service.fail(
                lease_id,
                tenant_id=lease.tenant_id,
                reason_code="GRAPHICAL_GATEWAY_NOT_READY",
            )
            await _sync_graphical_terminal(lease_service, lease, status="failed")
    except Exception as exc:
        if isinstance(exc, AttachmentConflictError):
            await websocket.close(code=4409)
            return
        if isinstance(exc, GraphicalLeaseError) and lease is None:
            await websocket.close(code=4401)
            return
        disconnected = isinstance(exc, WebSocketDisconnect)
        reason = "GRAPHICAL_CLIENT_DISCONNECTED" if disconnected else graphical_failure_reason(exc)
        if isinstance(exc, GraphicalLeaseError):
            reason = exc.code
        elif not disconnected:
            log_redacted_exception(
                logger, "graphical gateway session failed", exc, allowlist=GRAPHICAL_LOG_ALLOWLIST,
            )
        if lease is not None:
            # ready 已原子扣次。即便同步或录制失败，已建立的会话也只能收敛到 closed。
            try:
                if recording_id is not None and recording_handle is not None and not recording_finished and not getattr(recording_handle, "finalized", False):
                    if activated and not recording_error:
                        await recording.finalize(recording_id, tenant_id=lease.tenant_id, handle=recording_handle)
                    else:
                        await recording.abort(recording_id, tenant_id=lease.tenant_id, handle=recording_handle, reason=reason)
            finally:
                if activated:
                    await lease_service.close(lease_id, tenant_id=lease.tenant_id)
                    await _sync_graphical_terminal(lease_service, lease, status="closed")
                else:
                    await lease_service.fail(lease_id, tenant_id=lease.tenant_id, reason_code=reason)
                    await _sync_graphical_terminal(lease_service, lease, status="failed")
        if isinstance(exc, GraphicalLeaseError):
            await websocket.close(code=4409)
        elif not disconnected and websocket.client_state.name != "DISCONNECTED":
            from app.graphical.security import (
                GRAPHICAL_CONNECT_DENIED_COPY,
                is_graphical_connect_denied,
            )

            if is_graphical_connect_denied(reason) or not is_allowlisted_failure_reason(reason):
                with suppress(Exception):
                    await websocket.send_text(GRAPHICAL_CONNECT_DENIED_COPY)
            await websocket.close(code=1011)
    finally:
        await stack.aclose()


async def _sync_graphical_terminal(
    lease_service: GraphicalSessionLeaseService,
    lease: Any,
    *,
    status: str,
) -> None:
    session_factory = getattr(lease_service, "session_factory", None)
    if session_factory is None:
        return
    event_type = "session.graphical.closed" if status == "closed" else "session.graphical.failed"
    message = "图形会话已关闭" if status == "closed" else "无法连接"
    await sync_graphical_session(
        session_factory,
        session_id=str(getattr(lease, "session_id", "") or ""),
        tenant_id=str(lease.tenant_id),
        subject_id=str(lease.subject_id),
        asset_id=str(lease.asset_id),
        account_id=str(lease.account_id),
        protocol=str(lease.protocol),
        status=status,
        event_type=event_type,
        message=message,
    )


@router.get("/", response_model=SessionListResponse)
async def list_sessions(
    user: dict[str, Any] = Depends(current_user),
    service: SessionGatewayService = Depends(get_read_session_gateway_service),
    db: AsyncSession = Depends(get_read_db),
) -> SessionListResponse:
    sessions = await service.list_sessions(
        subject_id=str(user["id"]),
        tenant_id=str(user.get("tenant_id", "default")),
    )
    if not sessions or not isinstance(service.session_store, SqlAlchemySessionStore):
        return SessionListResponse.from_records(sessions)
    if scoped_organization(user):
        allowed = set(
            await db.scalars(
                select(SessionModel.id).where(
                    *visible(user), SessionModel.subject_id == str(user["id"])
                )
            )
        )
        sessions = [s for s in sessions if s.id in allowed]
    result = SessionListResponse.from_records(sessions)
    await _add_timing(db, str(user.get("tenant_id", "default")), result.items)
    by_id = {s.id: s for s in result.items}
    records = await db.execute(
        select(SessionRecording.session_id, SessionRecording.id)
        .where(
            SessionRecording.tenant_id == user["tenant_id"],
            SessionRecording.session_id.in_(by_id.keys()),
            SessionRecording.subject_id == str(user["id"]),
            SessionRecording.status.in_(["closed", "completed"]),
        )
        .order_by(SessionRecording.id.desc())
    )
    for sid, rid in records:
        by_id[sid].recording_ids.append(rid)
    return result


async def _add_timing(db: AsyncSession, tenant: str, items: list[SessionResponse]) -> None:
    expiry = await expiries(db, tenant, {s.jit_grant_id for s in items})
    idle = await idle_seconds(db, tenant)
    for item in items:
        item.idle_timeout_seconds = idle
        item.grant_expires_at = expiry.get(item.jit_grant_id)


@router.post("/", response_model=SessionResponse, status_code=status.HTTP_201_CREATED)
async def create_session(
    data: SessionCreateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
    service: SessionGatewayService = Depends(get_session_gateway_service),
) -> SessionResponse:
    if not has_permission(user.get("permissions", ()), "sessions:connect"):
        raise HTTPException(404, "资产不存在")
    client_ip, client_ip_source = get_request_client_ip(request)
    try:
        session = await service.create_session(
            subject_id=str(user["id"]),
            subject_group_ids=tuple(str(group_id) for group_id in user.get("group_ids", ())),
            tenant_id=str(user.get("tenant_id", "default")),
            asset_id=data.asset_id,
            account_id=data.account_id,
            protocol=data.protocol,
            connection_token=data.connection_token,
            client_ip=client_ip,
            client_ip_source=client_ip_source,
            jit_grant_id=data.jit_grant_id or "",
            pod=data.pod,
            container=data.container,
            k8s_stream_mode=data.k8s_stream_mode,
            defer_terminal=request.app.state.gateway.config.SESSION_ATTACH_LOCK_STORE == "redis",
            organization_id=str(user.get("organization_id") or ""),
        )
    except PermissionError as exc:
        _raise_connect_denied(exc)
    except Exception as exc:
        code = getattr(exc, "code", "")
        if isinstance(exc, SshChannelError) and code in {"SSH_CONNECT_TIMEOUT", "SSH_CONNECT_FAILED", "SSH_AUTH_FAILED"}:
            raise HTTPException(status_code=502, detail=code) from None
        if (
            code in _OVERLAY_CONNECT_DENY_REASONS
            or code in _K8S_HTTPS_CA_DENY_REASONS
            or str(exc) in _OVERLAY_CONNECT_DENY_REASONS
            or str(exc) in _K8S_HTTPS_CA_DENY_REASONS
        ):
            _raise_connect_denied(exc)
        if isinstance(exc, ValueError):
            log_redacted_exception(
                logger, "session create rejected", exc, allowlist=SESSION_LOG_ALLOWLIST
            )
            raise HTTPException(status_code=400, detail=session_public_error(exc)) from exc
        raise
    response = SessionResponse.from_record(session)
    if isinstance(service.session_store, SqlAlchemySessionStore):
        await _add_timing(db, session.tenant_id, [response])
    return response


@router.post("/{session_id}/close", response_model=SessionResponse)
async def close_session(
    session_id: str,
    data: SessionCloseRequest,
    user: dict[str, Any] = Depends(current_login_user),
    service: SessionGatewayService = Depends(get_session_gateway_service),
    db: AsyncSession = Depends(get_db),
) -> SessionResponse:
    try:
        if isinstance(service.session_store, SqlAlchemySessionStore):
            await load_session(db, user, session_id, owner=True)
        session = await service.close_session(
            session_id=session_id,
            subject_id=str(user["id"]),
            reason=data.reason,
            tenant_id=str(user.get("tenant_id") or "default"),
        )
        if session.protocol in GRAPHICAL_PROTOCOLS:
            await db.execute(
                update(GraphicalSessionLease)
                .where(
                    GraphicalSessionLease.session_id == session.id,
                    GraphicalSessionLease.tenant_id == session.tenant_id,
                    GraphicalSessionLease.closed_at.is_(None),
                )
                .values(status="closed", closed_at=datetime.now(UTC))
            )
            await db.commit()
            # 图形监听看租约行，须在租约提交之后再通知一次。
            await notify_session_changed(session.id)
    except PermissionError as exc:
        log_redacted_exception(logger, "session close rejected", exc, allowlist=SESSION_LOG_ALLOWLIST)
        raise HTTPException(status_code=403, detail=session_public_error(exc)) from exc
    except ValueError as exc:
        log_redacted_exception(logger, "session close rejected", exc, allowlist=SESSION_LOG_ALLOWLIST)
        detail = session_public_error(exc)
        status_code = 404 if detail == "SESSION_NOT_FOUND" else 400
        raise HTTPException(status_code=status_code, detail=detail) from exc
    response = SessionResponse.from_record(session)
    if isinstance(service.session_store, SqlAlchemySessionStore):
        await _add_timing(db, session.tenant_id, [response])
    return response
