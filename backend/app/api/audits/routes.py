"""审计事件 API 路由。

B-6 起审计事件只由服务端内部钩子/内部服务写入（``AuditService.create_event``、
``record_typed_event`` 等），本路由不再暴露通用审计事件写入口；仅保留读取列表、
报表与登录会话强制下线。
"""

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.filters import Filters, export_events, trends
from app.api.audits.reason import audit_reason
from app.api.audits.schemas import (
    AuditCategory,
    AuditComplianceReport,
    AuditEventList,
    AuditReportSummary,
    AuditSeverity,
    LoginSession,
    LoginSessionList,
    OnlineSession,
    OnlineSessionList,
)
from app.api.audits.service import audit_service
from app.api.audits.typed import TYPED_LIST_CATEGORIES, actor_for_audit
from app.api.sessions.access import visible
from app.api.sessions.service import SessionStatus
from app.core.database import get_read_db
from app.core.deps import current_login_user, current_user, get_redis
from app.models.session import SessionModel
from app.rbac.permissions import require_permission_or_403
from app.services.login_sessions import (
    LoginSessionUnavailableError,
    list_login_sessions,
    load_login_session,
    record_session_revoked,
    revoke_login_sid,
)

router = APIRouter(prefix="/api/v1/audits", tags=["audits"])

router.add_api_route(
    "/events/export", export_events, methods=["GET"], responses={200: {"content": {"text/csv": {}}}}
)
router.add_api_route("/reports/trends", trends, methods=["GET"])

_ONLINE_SESSION_STATUSES = (
    "issued",
    SessionStatus.REQUESTED.value,
    SessionStatus.AUTHORIZED.value,
    SessionStatus.CONNECTING.value,
    SessionStatus.ACTIVE.value,
    SessionStatus.CLOSING.value,
)


def _require_admin(user: dict[str, Any]) -> None:
    require_permission_or_403(user, "sessions:revoke")


def _session_store_unavailable() -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="暂时无法访问登录会话")


def require_audit_permission(permission: str, user: dict[str, Any]) -> None:
    require_permission_or_403(user, permission)


@router.get("/events", response_model=AuditEventList)
async def list_audit_events(
    user: Annotated[dict[str, Any], Depends(current_user)],
    filters: Annotated[Filters, Depends()],
    event_type: Annotated[str | None, Query(min_length=3, max_length=120)] = None,
    severity: AuditSeverity | None = None,
    category: AuditCategory | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AuditEventList:
    require_audit_permission("audit:read", user)
    items, total = await audit_service.list_events(
        tenant_id=str(user["tenant_id"]),
        event_type=event_type,
        filters=filters.where(user),
        severity=severity,
        categories=[category.value] if category is not None else None,
        limit=limit,
        offset=offset,
    )
    return AuditEventList(items=items, total=total, limit=limit, offset=offset)


@router.get("/operate-logs", response_model=AuditEventList)
async def list_operate_logs(
    filters: Annotated[Filters, Depends()],
    user: Annotated[dict[str, Any], Depends(current_user)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    severity: AuditSeverity | None = None,
) -> AuditEventList:
    return await _list_typed_logs(user, filters=filters, kind="operate", severity=severity, limit=limit, offset=offset)


@router.get("/activity-logs", response_model=AuditEventList)
async def list_activity_logs(
    filters: Annotated[Filters, Depends()],
    user: Annotated[dict[str, Any], Depends(current_user)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    severity: AuditSeverity | None = None,
) -> AuditEventList:
    """活动日志按 ``sequence_number`` 降序分页。其它分类列表和合规报表仍升序。"""

    return await _list_typed_logs(
        user, filters=filters, kind="activity", severity=severity, limit=limit, offset=offset, newest_first=True
    )


@router.get("/file-transfers", response_model=AuditEventList)
async def list_file_transfers(
    filters: Annotated[Filters, Depends()],
    user: Annotated[dict[str, Any], Depends(current_user)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    severity: AuditSeverity | None = None,
) -> AuditEventList:
    return await _list_typed_logs(
        user, filters=filters, kind="file_transfer", severity=severity, limit=limit, offset=offset
    )


@router.get("/password-changes", response_model=AuditEventList)
async def list_password_changes(
    filters: Annotated[Filters, Depends()],
    user: Annotated[dict[str, Any], Depends(current_user)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    severity: AuditSeverity | None = None,
) -> AuditEventList:
    return await _list_typed_logs(
        user, filters=filters, kind="password_change", severity=severity, limit=limit, offset=offset
    )


@router.get("/job-logs", response_model=AuditEventList)
async def list_job_logs(
    filters: Annotated[Filters, Depends()],
    user: Annotated[dict[str, Any], Depends(current_user)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    severity: AuditSeverity | None = None,
) -> AuditEventList:
    return await _list_typed_logs(user, filters=filters, kind="job", severity=severity, limit=limit, offset=offset)


@router.get("/online-sessions", response_model=OnlineSessionList)
async def list_online_sessions(
    user: Annotated[dict[str, Any], Depends(current_user)],
    db: AsyncSession = Depends(get_read_db),
) -> OnlineSessionList:
    """列出当前租户未关闭的 PAM 会话；不返回 connection_url / token。"""

    require_audit_permission("audit:read", user)
    result = await db.execute(
        select(SessionModel)
        .where(*visible(user))
        .where(SessionModel.status.in_(_ONLINE_SESSION_STATUSES))
        .order_by(SessionModel.updated_at.desc())
    )
    items = [
        OnlineSession(
            id=model.id,
            subject_id=model.subject_id,
            asset_id=model.asset_id,
            account_id=model.account_id,
            protocol=model.protocol,
            status=model.status,
            client_ip=model.client_ip,
            created_at=_as_utc(model.created_at),
            updated_at=_as_utc(model.updated_at),
        )
        for model in result.scalars().all()
    ]
    return OnlineSessionList(items=items, total=len(items))


@router.get("/login-sessions", response_model=LoginSessionList)
async def list_tenant_login_sessions(
    user: Annotated[dict[str, Any], Depends(current_user)],
    redis: Redis = Depends(get_redis),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> LoginSessionList:
    """当前租户在线登录会话，按签发时间倒序，``limit``/``offset`` 分页。"""

    require_audit_permission("audit:read", user)
    return await login_session_page(user, redis, limit, offset, personal=False)


async def login_session_page(
    user: dict[str, Any], redis: Redis, limit: int, offset: int, *, personal: bool
) -> LoginSessionList:
    tenant_id = str(user["tenant_id"])
    caller_sid = user.get("sid") if isinstance(user.get("sid"), str) else None
    try:
        sessions = await list_login_sessions(redis, tenant_id=tenant_id)
    except LoginSessionUnavailableError:
        raise _session_store_unavailable() from None
    if personal:
        sessions = [s for s in sessions if str(s.get("user_id")) == str(user["id"])]
    page = sessions[offset : offset + limit]
    items = [
        LoginSession(
            sid=str(item.get("sid") or ""),
            user_id=int(item.get("user_id") or 0),
            username=str(item.get("username") or ""),
            method=str(item.get("method") or ""),
            ip=str(item.get("ip") or ""),
            issued_at=_parse_issued_at(item.get("issued_at")),
            current=bool(caller_sid and item.get("sid") == caller_sid),
        )
        for item in page
    ]
    return LoginSessionList(items=items, total=len(sessions), limit=limit, offset=offset)


@router.post("/login-sessions/{sid}/revoke", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(audit_reason, scope="function")])
async def revoke_tenant_login_session(
    sid: str,
    user: Annotated[dict[str, Any], Depends(current_login_user)],
    redis: Redis = Depends(get_redis),
) -> None:
    """管理员强制下线。其它租户或不存在都是 404。可以踢自己的当前会话。"""

    _require_admin(user)
    await revoke_session(sid, user, redis, personal=False)


async def revoke_session(
    sid: str, user: dict[str, Any], redis: Redis, *, personal: bool
) -> None:
    tenant_id = str(user["tenant_id"])
    try:
        session = await load_login_session(redis, sid)
    except LoginSessionUnavailableError:
        raise _session_store_unavailable() from None
    if (session is None or str(session.get("tenant_id") or "") != tenant_id
            or (personal and str(session.get("user_id")) != str(user["id"]))):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")
    try:
        await revoke_login_sid(redis, sid)
    except LoginSessionUnavailableError:
        raise _session_store_unavailable() from None
    await record_session_revoked(
        actor=actor_for_audit(user),
        sid=sid,
        target_user_id=str(session.get("user_id") or ""),
        target_username=str(session.get("username") or ""),
    )


@router.get("/reports/summary", response_model=AuditReportSummary)
async def get_audit_report_summary(
    user: Annotated[dict[str, Any], Depends(current_user)],
) -> AuditReportSummary:
    require_audit_permission("audit:read", user)
    return await audit_service.report_summary(
        tenant_id=str(user["tenant_id"]), filters=Filters().where(user)
    )


@router.get("/reports/compliance", response_model=AuditComplianceReport)
async def get_audit_compliance_report(
    user: Annotated[dict[str, Any], Depends(current_login_user)],
    template: Annotated[str, Query(min_length=3, max_length=80)] = "soc2-access",
) -> AuditComplianceReport:
    require_audit_permission("audit:read", user)
    return await audit_service.compliance_report(
        tenant_id=str(user["tenant_id"]), template=template, filters=Filters().where(user)
    )


async def _list_typed_logs(
    user: dict[str, Any],
    *,
    filters: Filters,
    kind: str,
    severity: AuditSeverity | None,
    limit: int,
    offset: int,
    newest_first: bool = False,
) -> AuditEventList:
    require_audit_permission("audit:read", user)
    items, total = await audit_service.list_events(
        tenant_id=str(user["tenant_id"]),
        event_type=None,
        filters=filters.where(user),
        severity=severity,
        categories=list(TYPED_LIST_CATEGORIES[kind]),
        limit=limit,
        offset=offset,
        newest_first=newest_first,
    )
    return AuditEventList(items=items, total=total, limit=limit, offset=offset)


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _parse_issued_at(value: Any) -> datetime:
    if isinstance(value, datetime):
        return _as_utc(value)
    if isinstance(value, str) and value:
        parsed = datetime.fromisoformat(value)
        return _as_utc(parsed)
    return datetime.now(UTC)
