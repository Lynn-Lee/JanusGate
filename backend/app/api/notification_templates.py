"""E-5a 租户级通知消息模板管理 API。

权限复用 ``notifications:read`` / ``notifications:write``；租户隔离经
``scoped_select``，跨租户/不存在统一 404 不泄露。模板内容只允许白名单
变量占位，非法占位/渠道/名称冲突返回稳定错误码。
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.webhook_schemas import (
    NotificationRuleStatus,
    NotificationTemplateCreate,
    NotificationTemplateListResponse,
    NotificationTemplatePreviewRequest,
    NotificationTemplatePreviewResponse,
    NotificationTemplateResponse,
    NotificationTemplateUpdate,
)
from app.core.database import get_db, get_read_db
from app.core.deps import current_user
from app.models.webhook import NotificationTemplate
from app.rbac.permissions import require_permission_or_403
from app.services.notification_channels import (
    ALL_CHANNELS,
    parse_event_types,
    redact_notification_payload,
)
from app.services.notification_templates import (
    TEMPLATE_WILDCARD,
    NotificationTemplateError,
    render_template_content,
    validate_template_content,
)
from app.tenancy.scope import actor_scope_from_user, scoped_select

router = APIRouter(prefix="/notification-templates", tags=["Notification Templates"])


@router.get("/", response_model=NotificationTemplateListResponse)
async def list_notification_templates(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> NotificationTemplateListResponse:
    require_permission_or_403(user, "notifications:read")
    result = await db.execute(
        scoped_select(NotificationTemplate, actor_scope_from_user(user)).order_by(
            NotificationTemplate.id
        )
    )
    items = [_template_response(template) for template in result.scalars().all()]
    return NotificationTemplateListResponse(items=items, total=len(items))


@router.post(
    "/", response_model=NotificationTemplateResponse, status_code=status.HTTP_201_CREATED
)
async def create_notification_template(
    data: NotificationTemplateCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> NotificationTemplateResponse:
    """创建模板。名称租户内唯一；非法占位/渠道返回 400，重名 409。"""

    require_permission_or_403(user, "notifications:write")
    scope = actor_scope_from_user(user)
    _validate_channel_types(data.channel_types)
    _validate_template_contents(data.title_template, data.body_template)
    await _ensure_name_available(db=db, tenant_id=scope.tenant_id, name=data.name)
    template = NotificationTemplate(
        tenant_id=scope.tenant_id,
        name=data.name,
        description=data.description,
        event_types_json=json.dumps(data.event_types),
        channel_types_json=json.dumps(data.channel_types),
        title_template=data.title_template,
        body_template=data.body_template,
        status=data.status.value,
    )
    db.add(template)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="NOTIFICATION_TEMPLATE_NAME_CONFLICT"
        ) from None
    await db.refresh(template)
    return _template_response(template)


@router.get("/{template_id}", response_model=NotificationTemplateResponse)
async def get_notification_template(
    template_id: int,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> NotificationTemplateResponse:
    require_permission_or_403(user, "notifications:read")
    template = await _get_template(db=db, user=user, template_id=template_id)
    return _template_response(template)


@router.patch("/{template_id}", response_model=NotificationTemplateResponse)
async def update_notification_template(
    template_id: int,
    data: NotificationTemplateUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> NotificationTemplateResponse:
    """部分更新模板（含启停）。未提供字段保持原值；校验口径与创建一致。"""

    require_permission_or_403(user, "notifications:write")
    template = await _get_template(db=db, user=user, template_id=template_id)
    updates = data.model_dump(exclude_unset=True)
    if "channel_types" in updates:
        _validate_channel_types(updates["channel_types"])
    title = updates.get("title_template", template.title_template)
    body = updates.get("body_template", template.body_template)
    _validate_template_contents(title, body)
    if "name" in updates and updates["name"] != template.name:
        await _ensure_name_available(
            db=db, tenant_id=template.tenant_id, name=updates["name"], exclude_id=template.id
        )
    if "name" in updates:
        template.name = updates["name"]
    if "description" in updates:
        template.description = updates["description"]
    if "event_types" in updates:
        template.event_types_json = json.dumps(updates["event_types"])
    if "channel_types" in updates:
        template.channel_types_json = json.dumps(updates["channel_types"])
    if "title_template" in updates:
        template.title_template = updates["title_template"]
    if "body_template" in updates:
        template.body_template = updates["body_template"]
    if "status" in updates:
        template.status = updates["status"].value
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="NOTIFICATION_TEMPLATE_NAME_CONFLICT"
        ) from None
    await db.refresh(template)
    return _template_response(template)


@router.delete("/{template_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(audit_reason, scope="function")])
async def delete_notification_template(
    template_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> None:
    """删除模板。已入队投递不受影响（渲染结果已随 payload 落库）。"""

    require_permission_or_403(user, "notifications:write")
    template = await _get_template(db=db, user=user, template_id=template_id)
    await db.delete(template)
    await db.commit()


@router.post("/preview", response_model=NotificationTemplatePreviewResponse)
async def preview_notification_template(
    data: NotificationTemplatePreviewRequest,
    user: dict[str, Any] = Depends(current_user),
) -> NotificationTemplatePreviewResponse:
    """不落库的渲染预览。payload 先脱敏再替换；非法占位返回 400 稳定码。"""

    require_permission_or_403(user, "notifications:read")
    tenant_id = str(user.get("tenant_id") or "default")
    redacted = redact_notification_payload(data.payload)
    try:
        title, body = render_template_content(
            title_template=data.title_template,
            body_template=data.body_template,
            event_type=data.event_type,
            tenant_id=tenant_id,
            payload=redacted if isinstance(redacted, dict) else {},
        )
    except NotificationTemplateError as exc:
        raise HTTPException(status_code=400, detail=exc.code) from None
    return NotificationTemplatePreviewResponse(title=title, body=body)


async def _get_template(
    *, db: AsyncSession, user: dict[str, Any], template_id: int
) -> NotificationTemplate:
    result = await db.execute(
        scoped_select(NotificationTemplate, actor_scope_from_user(user)).where(
            NotificationTemplate.id == template_id
        )
    )
    template = result.scalar_one_or_none()
    if template is None:
        raise HTTPException(status_code=404, detail="NOTIFICATION_TEMPLATE_NOT_FOUND")
    return template


async def _ensure_name_available(
    *, db: AsyncSession, tenant_id: str, name: str, exclude_id: int | None = None
) -> None:
    statement = select(NotificationTemplate.id).where(
        NotificationTemplate.tenant_id == tenant_id, NotificationTemplate.name == name
    )
    if exclude_id is not None:
        statement = statement.where(NotificationTemplate.id != exclude_id)
    if (await db.execute(statement)).first() is not None:
        raise HTTPException(status_code=409, detail="NOTIFICATION_TEMPLATE_NAME_CONFLICT")


def _validate_channel_types(channel_types: list[str]) -> None:
    for channel_type in channel_types:
        if channel_type != TEMPLATE_WILDCARD and channel_type not in ALL_CHANNELS:
            raise HTTPException(
                status_code=400, detail="NOTIFICATION_TEMPLATE_INVALID_CHANNEL_TYPE"
            )


def _validate_template_contents(title: str, body: str) -> None:
    try:
        validate_template_content(title, body)
    except NotificationTemplateError as exc:
        raise HTTPException(status_code=400, detail=exc.code) from None


def _template_response(template: NotificationTemplate) -> NotificationTemplateResponse:
    return NotificationTemplateResponse(
        id=template.id,
        tenant_id=template.tenant_id,
        name=template.name,
        description=template.description,
        event_types=parse_event_types(template.event_types_json),
        channel_types=parse_event_types(template.channel_types_json),
        title_template=template.title_template,
        body_template=template.body_template,
        status=NotificationRuleStatus(template.status),
        created_at=_as_utc(template.created_at),
        updated_at=_as_utc(template.updated_at),
    )


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)
