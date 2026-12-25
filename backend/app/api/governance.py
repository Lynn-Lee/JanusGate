"""#t79 平台治理 API：标签、动态配置、偏好、泄露密码库、报表目录。"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason, header_reason
from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.api.governance_schemas import (
    LabelBinding,
    LabelBindingUpdate,
    LabelCreate,
    LabelListResponse,
    LabelResourceBindingUpdate,
    LabelResponse,
    LabelUpdate,
    LeakPasswordCheckRequest,
    LeakPasswordCheckResponse,
    LeakPasswordCreate,
    LeakPasswordListResponse,
    LeakPasswordResponse,
    PreferenceListResponse,
    PreferenceUpdateRequest,
    ReportCreate,
    ReportListResponse,
    ReportResponse,
    ReportRunRequest,
    ReportRunResponse,
    SettingItem,
    SettingListResponse,
    SettingRevisionListResponse,
    SettingRevisionResponse,
    SettingUpdateRequest,
    SqlReportCreate,
    SqlReportUpdate,
)
from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, current_user
from app.models.account import Account
from app.models.asset import Asset
from app.models.governance import (
    LeakPassword,
    ReportDefinition,
    ResourceLabel,
    ResourceLabelBinding,
    TenantSettingRevision,
)
from app.models.session import SessionModel
from app.rbac.permissions import (
    has_permission,
    require_any_permission_or_403,
    require_permission_or_403,
)
from app.services.http_public_error import logged_client_error
from app.services.leak_passwords import (
    BUILTIN_LEAK_SHA256,
    leak_password_sha256,
    normalize_sha256,
    password_is_leaked,
)
from app.services.sql_report_guard import (
    SqlReportError,
    execute_sql_report,
    validate_sql_report,
)
from app.services.tenant_settings import (
    load_preference_map,
    load_setting_map,
    parse_setting_value,
    preference_items,
    setting_items,
    upsert_preferences,
    upsert_settings,
)
from app.tenancy.scope import ActorScope, actor_scope_from_user, scoped_select

router = APIRouter(prefix="/governance", tags=["平台治理"])
logger = logging.getLogger(__name__)

_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_ASSET_TYPE = "asset"
# E-5c：标签可绑定的租户内资源类型白名单。asset/account 为整型主键，session 为字符串主键。
# 每类映射 (模型, 资源不存在/越界稳定码)。未知类型一律 400，不泄露其它类型存在性。
_LABEL_RESOURCE_TYPES: dict[str, tuple[type[Any], str]] = {
    "asset": (Asset, "ASSET_NOT_FOUND"),
    "account": (Account, "ACCOUNT_NOT_FOUND"),
    "session": (SessionModel, "SESSION_NOT_FOUND"),
}
_LABEL_RESOURCE_TYPE_UNSUPPORTED = "LABEL_RESOURCE_TYPE_UNSUPPORTED"
_LABEL_RESOURCE_ID_INVALID = "LABEL_RESOURCE_ID_INVALID"
_REPORT_FORBIDDEN_FIELDS = ("metadata", "message", "resource_id", "session_id")
BUILTIN_REPORTS: tuple[tuple[str, str, str], ...] = (
    ("audit-summary", "审计汇总", "当前租户审计事件聚合计数，不含明细。"),
    ("soc2-access", "SOC2 访问合规", "已签名合规导出，只含事件 ID 与 hash chain 边界。"),
)
BUILTIN_TEMPLATE_KEYS = {item[0] for item in BUILTIN_REPORTS}
# E-5b：自定义 SQL 报表的 template_key 哨兵（非内置，不能经 template_key 直接运行）。
SQL_REPORT_TEMPLATE_KEY = "custom-sql"
SQL_REPORT_NAME_CONFLICT = "SQL_REPORT_NAME_CONFLICT"
REPORT_NOT_SQL = "REPORT_NOT_SQL"


def _require(user: dict[str, Any], permission: str) -> None:
    require_permission_or_403(user, permission)


def _require_any(user: dict[str, Any], *permissions: str) -> None:
    require_any_permission_or_403(user, *permissions)


def _validate_color(color: str) -> str:
    if not _COLOR_RE.fullmatch(color):
        raise HTTPException(status_code=400, detail="LABEL_COLOR_INVALID")
    return color


def _iso(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.isoformat()


def _label_response(label: ResourceLabel, bindings: list[ResourceLabelBinding]) -> LabelResponse:
    asset_ids = sorted(
        int(row.resource_id) for row in bindings if row.resource_type == _ASSET_TYPE
    )
    binding_items = [
        LabelBinding(resource_type=row.resource_type, resource_id=row.resource_id)
        for row in sorted(bindings, key=lambda row: (row.resource_type, row.resource_id))
    ]
    return LabelResponse(
        id=label.id,
        name=label.name,
        color=label.color,
        asset_ids=asset_ids,
        bindings=binding_items,
    )


async def _bindings_by_label(
    db: AsyncSession, tenant_id: str, label_ids: list[int]
) -> dict[int, list[ResourceLabelBinding]]:
    if not label_ids:
        return {}
    result = await db.execute(
        select(ResourceLabelBinding).where(
            ResourceLabelBinding.tenant_id == tenant_id,
            ResourceLabelBinding.label_id.in_(label_ids),
        )
    )
    grouped: dict[int, list[ResourceLabelBinding]] = {label_id: [] for label_id in label_ids}
    for row in result.scalars().all():
        grouped.setdefault(row.label_id, []).append(row)
    return grouped


@router.get("/labels/", response_model=LabelListResponse)
async def list_labels(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> LabelListResponse:
    _require_any(user, "assets:read", "assets:write")
    actor_scope = actor_scope_from_user(user)
    result = await db.execute(
        scoped_select(ResourceLabel, actor_scope).order_by(ResourceLabel.id.asc())
    )
    labels = list(result.scalars().all())
    grouped = await _bindings_by_label(db, actor_scope.tenant_id, [row.id for row in labels])
    items = [_label_response(row, grouped.get(row.id, [])) for row in labels]
    return LabelListResponse(items=items, total=len(items))


@router.post("/labels/", response_model=LabelResponse, status_code=status.HTTP_201_CREATED)
async def create_label(
    data: LabelCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> LabelResponse:
    _require(user, "assets:write")
    actor_scope = actor_scope_from_user(user)
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="名称不能为空")
    label = ResourceLabel(
        tenant_id=actor_scope.tenant_id,
        name=name,
        color=_validate_color(data.color),
    )
    db.add(label)
    await db.commit()
    await db.refresh(label)
    return _label_response(label, [])


@router.patch("/labels/{label_id}", response_model=LabelResponse)
async def update_label(
    label_id: int,
    data: LabelUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> LabelResponse:
    _require(user, "assets:write")
    actor_scope = actor_scope_from_user(user)
    label = await _get_label(db, actor_scope, label_id)
    payload = data.model_dump(exclude_unset=True)
    if "name" in payload:
        name = str(payload["name"] or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="名称不能为空")
        label.name = name
    if "color" in payload and payload["color"] is not None:
        label.color = _validate_color(str(payload["color"]))
    await db.commit()
    await db.refresh(label)
    grouped = await _bindings_by_label(db, actor_scope.tenant_id, [label.id])
    return _label_response(label, grouped.get(label.id, []))


@router.delete("/labels/{label_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(audit_reason, scope="function")])
async def delete_label(
    label_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> Response:
    _require(user, "assets:write")
    actor_scope = actor_scope_from_user(user)
    label = await _get_label(db, actor_scope, label_id)
    bindings = await db.execute(
        select(ResourceLabelBinding).where(
            ResourceLabelBinding.tenant_id == actor_scope.tenant_id,
            ResourceLabelBinding.label_id == label.id,
        )
    )
    for row in bindings.scalars().all():
        await db.delete(row)
    await db.delete(label)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _normalize_resource_ids(resource_type: str, resource_ids: list[str]) -> list[str]:
    """校验并规范化某资源类型的 ID 集合：去空白、去重、稳定排序。非法 ID 400 稳定码。"""

    cleaned: set[str] = set()
    for raw in resource_ids:
        value = str(raw).strip()
        if not value:
            raise HTTPException(status_code=400, detail=_LABEL_RESOURCE_ID_INVALID)
        if resource_type == "session":
            cleaned.add(value)
        else:
            if not re.fullmatch(r"[0-9]+", value):
                raise HTTPException(status_code=400, detail=_LABEL_RESOURCE_ID_INVALID)
            cleaned.add(str(int(value)))
    if resource_type == "session":
        return sorted(cleaned)
    return sorted(cleaned, key=int)


async def _replace_label_bindings(
    db: AsyncSession,
    actor_scope: ActorScope,
    label: ResourceLabel,
    resource_type: str,
    resource_ids: list[str],
) -> list[ResourceLabelBinding]:
    """按类型替换标签绑定（幂等、去重）。资源须当前租户且作用域可见，否则 404 不泄露存在性。"""

    model, not_found_code = _LABEL_RESOURCE_TYPES[resource_type]
    normalized = _normalize_resource_ids(resource_type, resource_ids)
    if normalized:
        query_ids: list[Any] = (
            list(normalized) if resource_type == "session" else [int(item) for item in normalized]
        )
        result = await db.execute(
            scoped_select(model, actor_scope).where(model.id.in_(query_ids))
        )
        found = {str(row.id) for row in result.scalars().all()}
        if found != set(normalized):
            raise HTTPException(status_code=404, detail=not_found_code)
    existing = await db.execute(
        select(ResourceLabelBinding).where(
            ResourceLabelBinding.tenant_id == actor_scope.tenant_id,
            ResourceLabelBinding.label_id == label.id,
            ResourceLabelBinding.resource_type == resource_type,
        )
    )
    for row in existing.scalars().all():
        await db.delete(row)
    # 先落 DELETE 再 INSERT，避免同集合幂等重绑时唯一约束冲突（UoW 默认先插后删）。
    await db.flush()
    for resource_id in normalized:
        db.add(
            ResourceLabelBinding(
                tenant_id=actor_scope.tenant_id,
                label_id=label.id,
                resource_type=resource_type,
                resource_id=resource_id,
            )
        )
    await db.commit()
    grouped = await _bindings_by_label(db, actor_scope.tenant_id, [label.id])
    return grouped.get(label.id, [])


@router.put("/labels/{label_id}/assets", response_model=LabelResponse)
async def replace_label_assets(
    label_id: int,
    data: LabelBindingUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> LabelResponse:
    """绑定当前租户可见资产；跨租户资产 404，避免泄露存在性。契约与行为保持不变。"""

    _require(user, "assets:write")
    actor_scope = actor_scope_from_user(user)
    label = await _get_label(db, actor_scope, label_id)
    bindings = await _replace_label_bindings(
        db, actor_scope, label, _ASSET_TYPE, [str(item) for item in data.asset_ids]
    )
    return _label_response(label, bindings)


@router.put("/labels/{label_id}/bindings/{resource_type}", response_model=LabelResponse)
async def replace_label_resource_bindings(
    label_id: int,
    resource_type: str,
    data: LabelResourceBindingUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> LabelResponse:
    """E-5c：按资源类型替换标签绑定（asset/account/session）。未知类型 400，越界/不存在 404。"""

    _require(user, "assets:write")
    if resource_type not in _LABEL_RESOURCE_TYPES:
        raise HTTPException(status_code=400, detail=_LABEL_RESOURCE_TYPE_UNSUPPORTED)
    actor_scope = actor_scope_from_user(user)
    label = await _get_label(db, actor_scope, label_id)
    bindings = await _replace_label_bindings(
        db, actor_scope, label, resource_type, data.resource_ids
    )
    return _label_response(label, bindings)


@router.get("/settings", response_model=SettingListResponse)
async def get_settings(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> SettingListResponse:
    _require(user, "governance:manage")
    actor_scope = actor_scope_from_user(user)
    values = await load_setting_map(db, actor_scope.tenant_id)
    return SettingListResponse(items=[SettingItem(**item) for item in setting_items(values)])


async def audit_watermark_change(
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
    reason: str | None = Header(
        None,
        min_length=1,
        max_length=6000,
        description="Percent-encoded UTF-8 reason required when terminal_watermark_enabled changes",
    ),
) -> AsyncIterator[None]:
    """水印开关是高危配置：值发生变化时必须带理由；其它配置保存不受影响。"""

    if reason is not None:
        async with header_reason(request, user, reason):
            yield
        return
    try:
        data = SettingUpdateRequest.model_validate(await request.json())
    except ValueError:
        data = None  # 缺失或非法请求体交给 FastAPI 常规校验。
    updates = {item.key: item.value for item in data.items} if data else {}
    key = "terminal_watermark_enabled"
    # 无权限的请求留给处理函数返回 403。
    if key in updates and has_permission(user.get("permissions", []), "governance:manage"):
        current = await load_setting_map(db, actor_scope_from_user(user).tenant_id)
        if updates[key] != current[key]:
            raise RequestValidationError([
                {"loc": ("header", "reason"), "type": "missing", "msg": "Field required"}
            ])
    yield


@router.put(
    "/settings",
    response_model=SettingListResponse,
    dependencies=[Depends(audit_watermark_change, scope="function")],
)
async def put_settings(
    data: SettingUpdateRequest,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> SettingListResponse:
    _require(user, "governance:manage")
    actor_scope = actor_scope_from_user(user)
    updates = {item.key: item.value for item in data.items}
    try:
        values = await upsert_settings(
            db,
            tenant_id=actor_scope.tenant_id,
            actor_id=actor_scope.user_id,
            updates=updates,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=logged_client_error(logger, "governance value rejected", exc)
        ) from exc
    changed = sorted(updates)
    if changed:
        await audit_service.create_event(
            AuditEventCreate(
                event_type="governance.setting.updated",
                category=AuditCategory.operate,
                action="update",
                resource_type="governance_setting",
                resource_id=",".join(changed)[:120],
                severity=AuditSeverity.high
                if "terminal_watermark_enabled" in changed
                else AuditSeverity.medium,
                metadata={"changes": {key: values[key] for key in changed}},
            ),
            user,
        )
    return SettingListResponse(items=[SettingItem(**item) for item in setting_items(values)])


@router.get("/settings/revisions", response_model=SettingRevisionListResponse)
async def list_setting_revisions(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> SettingRevisionListResponse:
    _require(user, "governance:manage")
    actor_scope = actor_scope_from_user(user)
    result = await db.execute(
        scoped_select(TenantSettingRevision, actor_scope).order_by(TenantSettingRevision.id.desc())
    )
    rows = list(result.scalars().all())
    items = [
        SettingRevisionResponse(
            id=row.id,
            key=row.key,
            old_value=parse_setting_value(row.old_value_json),
            new_value=parse_setting_value(row.new_value_json),
            actor_id=row.actor_id,
            created_at=_iso(row.created_at),
        )
        for row in rows
    ]
    return SettingRevisionListResponse(items=items, total=len(items))


@router.get("/preferences", response_model=PreferenceListResponse)
async def get_preferences(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> PreferenceListResponse:
    actor_scope = actor_scope_from_user(user)
    values = await load_preference_map(
        db, tenant_id=actor_scope.tenant_id, user_id=actor_scope.user_id
    )
    return PreferenceListResponse(items=[SettingItem(**item) for item in preference_items(values)])


@router.put("/preferences", response_model=PreferenceListResponse)
async def put_preferences(
    data: PreferenceUpdateRequest,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> PreferenceListResponse:
    actor_scope = actor_scope_from_user(user)
    updates = {item.key: item.value for item in data.items}
    try:
        values = await upsert_preferences(
            db,
            tenant_id=actor_scope.tenant_id,
            user_id=actor_scope.user_id,
            updates=updates,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=logged_client_error(logger, "governance value rejected", exc)
        ) from exc
    return PreferenceListResponse(items=[SettingItem(**item) for item in preference_items(values)])


@router.get("/leak-passwords", response_model=LeakPasswordListResponse)
async def list_leak_passwords(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> LeakPasswordListResponse:
    _require(user, "governance:manage")
    actor_scope = actor_scope_from_user(user)
    result = await db.execute(
        scoped_select(LeakPassword, actor_scope).order_by(LeakPassword.id.asc())
    )
    rows = list(result.scalars().all())
    items = [
        LeakPasswordResponse(id=row.id, sha256=row.sha256, created_at=_iso(row.created_at))
        for row in rows
    ]
    return LeakPasswordListResponse(
        items=items, total=len(items), builtin_count=len(BUILTIN_LEAK_SHA256)
    )


@router.post(
    "/leak-passwords",
    response_model=LeakPasswordResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_leak_password(
    data: LeakPasswordCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> LeakPasswordResponse:
    """写入 SHA-256。明文只用于计算哈希，响应永不回显 password。"""

    _require(user, "governance:manage")
    actor_scope = actor_scope_from_user(user)
    digest = _digest_from_create(data)
    existing = await db.execute(
        select(LeakPassword).where(
            LeakPassword.tenant_id == actor_scope.tenant_id,
            LeakPassword.sha256 == digest,
        )
    )
    row = existing.scalar_one_or_none()
    if row is None:
        row = LeakPassword(
            tenant_id=actor_scope.tenant_id,
            sha256=digest,
            created_by=actor_scope.user_id,
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
    return LeakPasswordResponse(id=row.id, sha256=row.sha256, created_at=_iso(row.created_at))


@router.post("/leak-passwords/check", response_model=LeakPasswordCheckResponse)
async def check_leak_password(
    data: LeakPasswordCheckRequest,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> LeakPasswordCheckResponse:
    _require(user, "governance:manage")
    actor_scope = actor_scope_from_user(user)
    leaked = await password_is_leaked(db, tenant_id=actor_scope.tenant_id, password=data.password)
    return LeakPasswordCheckResponse(leaked=leaked)


@router.get("/reports", response_model=ReportListResponse)
async def list_reports(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> ReportListResponse:
    _require_any(user, "audit:read", "audit:write")
    actor_scope = actor_scope_from_user(user)
    builtins = [
        ReportResponse(
            id=None,
            name=name,
            template_key=template_key,
            description=description,
            builtin=True,
        )
        for template_key, name, description in BUILTIN_REPORTS
    ]
    result = await db.execute(
        scoped_select(ReportDefinition, actor_scope).order_by(ReportDefinition.id.asc())
    )
    saved = [_report_response(row) for row in result.scalars().all()]
    items = [*builtins, *saved]
    return ReportListResponse(items=items, total=len(items))


@router.post("/reports", response_model=ReportResponse, status_code=status.HTTP_201_CREATED)
async def create_report(
    data: ReportCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> ReportResponse:
    _require(user, "audit:write")
    if data.template_key not in BUILTIN_TEMPLATE_KEYS:
        raise HTTPException(status_code=400, detail="REPORT_TEMPLATE_UNKNOWN")
    actor_scope = actor_scope_from_user(user)
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="名称不能为空")
    row = ReportDefinition(
        tenant_id=actor_scope.tenant_id,
        name=name,
        template_key=data.template_key,
        description=data.description.strip(),
        created_by=actor_scope.user_id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _report_response(row)


def _report_response(row: ReportDefinition) -> ReportResponse:
    return ReportResponse(
        id=row.id,
        name=row.name,
        template_key=row.template_key,
        description=row.description,
        builtin=False,
        sql_text=row.sql_text,
        created_by=row.created_by or None,
        created_at=_iso(row.created_at) or None,
    )


def _validate_sql_or_400(sql: str) -> None:
    try:
        validate_sql_report(sql)
    except SqlReportError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.code) from None


async def _ensure_report_name_available(
    db: AsyncSession, *, tenant_id: str, name: str, exclude_id: int | None = None
) -> None:
    query = select(ReportDefinition).where(
        ReportDefinition.tenant_id == tenant_id, ReportDefinition.name == name
    )
    if exclude_id is not None:
        query = query.where(ReportDefinition.id != exclude_id)
    if (await db.execute(query)).scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail=SQL_REPORT_NAME_CONFLICT)


async def _get_sql_report(
    db: AsyncSession, actor_scope: ActorScope, report_id: int
) -> ReportDefinition:
    result = await db.execute(
        scoped_select(ReportDefinition, actor_scope).where(ReportDefinition.id == report_id)
    )
    row = result.scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="REPORT_NOT_FOUND")
    if row.sql_text is None:
        raise HTTPException(status_code=400, detail=REPORT_NOT_SQL)
    return row


@router.post("/reports/sql", response_model=ReportResponse, status_code=status.HTTP_201_CREATED)
async def create_sql_report(
    data: SqlReportCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> ReportResponse:
    """创建自定义只读 SQL 报表。创建期即经保守守卫校验，非法 SQL 稳定码拒绝。"""

    _require(user, "audit:write")
    actor_scope = actor_scope_from_user(user)
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="名称不能为空")
    _validate_sql_or_400(data.sql)
    await _ensure_report_name_available(db=db, tenant_id=actor_scope.tenant_id, name=name)
    row = ReportDefinition(
        tenant_id=actor_scope.tenant_id,
        name=name,
        template_key=SQL_REPORT_TEMPLATE_KEY,
        description=data.description.strip(),
        sql_text=data.sql,
        created_by=actor_scope.user_id,
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail=SQL_REPORT_NAME_CONFLICT) from None
    await db.refresh(row)
    return _report_response(row)


@router.patch("/reports/{report_id}", response_model=ReportResponse)
async def update_sql_report(
    report_id: int,
    data: SqlReportUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> ReportResponse:
    """部分更新自定义 SQL 报表；改 SQL 时复校验，口径与创建一致。"""

    _require(user, "audit:write")
    actor_scope = actor_scope_from_user(user)
    row = await _get_sql_report(db, actor_scope, report_id)
    payload = data.model_dump(exclude_unset=True)
    if "name" in payload:
        name = str(payload["name"] or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="名称不能为空")
        if name != row.name:
            await _ensure_report_name_available(
                db=db, tenant_id=actor_scope.tenant_id, name=name, exclude_id=row.id
            )
        row.name = name
    if "description" in payload and payload["description"] is not None:
        row.description = str(payload["description"]).strip()
    if "sql" in payload and payload["sql"] is not None:
        _validate_sql_or_400(str(payload["sql"]))
        row.sql_text = str(payload["sql"])
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail=SQL_REPORT_NAME_CONFLICT) from None
    await db.refresh(row)
    return _report_response(row)


@router.delete("/reports/{report_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(audit_reason, scope="function")])
async def delete_sql_report(
    report_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> Response:
    _require(user, "audit:write")
    actor_scope = actor_scope_from_user(user)
    row = await _get_sql_report(db, actor_scope, report_id)
    await db.delete(row)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/reports/run", response_model=ReportRunResponse)
async def run_report(
    data: ReportRunRequest,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> ReportRunResponse:
    _require_any(user, "audit:read", "audit:write")
    actor_scope = actor_scope_from_user(user)
    template_key = data.template_key
    if data.report_id is not None:
        result = await db.execute(
            scoped_select(ReportDefinition, actor_scope).where(
                ReportDefinition.id == data.report_id
            )
        )
        saved = result.scalar_one_or_none()
        if saved is None:
            raise HTTPException(status_code=404, detail="REPORT_NOT_FOUND")
        if saved.sql_text is not None:
            # 运行期复校验 stored SQL，防绕过写入；租户值经 DB API 绑定。
            try:
                payload = await execute_sql_report(
                    db, sql=saved.sql_text, tenant_id=actor_scope.tenant_id
                )
            except SqlReportError as exc:
                raise HTTPException(status_code=exc.http_status, detail=exc.code) from None
            return ReportRunResponse(template_key=SQL_REPORT_TEMPLATE_KEY, result=payload)
        template_key = saved.template_key
    if template_key is None:
        raise HTTPException(status_code=400, detail="REPORT_TEMPLATE_REQUIRED")
    if template_key not in BUILTIN_TEMPLATE_KEYS:
        raise HTTPException(status_code=400, detail="REPORT_TEMPLATE_UNKNOWN")
    payload = await _execute_report(template_key=template_key, tenant_id=actor_scope.tenant_id)
    return ReportRunResponse(template_key=template_key, result=payload)


async def _execute_report(*, template_key: str, tenant_id: str) -> dict[str, Any]:
    if template_key == "audit-summary":
        summary = await audit_service.report_summary(tenant_id=tenant_id)
        return summary.model_dump(mode="json")
    report = await audit_service.compliance_report(tenant_id=tenant_id, template=template_key)
    dumped = report.model_dump(mode="json")
    for forbidden in _REPORT_FORBIDDEN_FIELDS:
        dumped.pop(forbidden, None)
    return dumped


async def _get_label(db: AsyncSession, actor_scope: ActorScope, label_id: int) -> ResourceLabel:
    result = await db.execute(
        scoped_select(ResourceLabel, actor_scope).where(ResourceLabel.id == label_id)
    )
    label = result.scalar_one_or_none()
    if label is None:
        raise HTTPException(status_code=404, detail="LABEL_NOT_FOUND")
    return label


def _digest_from_create(data: LeakPasswordCreate) -> str:
    if not data.password and not data.sha256:
        raise HTTPException(status_code=400, detail="LEAK_PASSWORD_INPUT_REQUIRED")
    if data.password and data.sha256:
        digest = leak_password_sha256(data.password)
        try:
            provided = normalize_sha256(data.sha256)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=logged_client_error(logger, "governance value rejected", exc),
            ) from exc
        if digest != provided:
            raise HTTPException(status_code=400, detail="LEAK_PASSWORD_HASH_MISMATCH")
        return digest
    if data.password:
        return leak_password_sha256(data.password)
    try:
        return normalize_sha256(str(data.sha256))
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=logged_client_error(logger, "governance value rejected", exc)
        ) from exc
