"""#t75 系统消息订阅、事件扇出与站内信 API。"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.resource_changes import commit_change
from app.api.webhook_schemas import (
    InAppMessageListResponse,
    InAppMessageResponse,
    NotificationChannelType,
    NotificationEventCreate,
    NotificationEventFanoutResponse,
    NotificationRuleStatus,
    SubscriptionUpdate,
    SystemMessageSubscriptionCreate,
    SystemMessageSubscriptionListResponse,
    SystemMessageSubscriptionResponse,
    UnreadCount,
)
from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, current_user
from app.models.webhook import InAppMessage, SystemMessageSubscription, WebhookEndpoint
from app.rbac.permissions import require_permission_or_403
from app.services.notification_channels import CHANNEL_INBOX, parse_event_types
from app.services.notification_fanout import NotificationFanoutError, enqueue_notification_event

router = APIRouter(tags=["Notification Subscriptions"])


@router.get(
    "/notification-subscriptions/",
    response_model=SystemMessageSubscriptionListResponse,
)
async def list_notification_subscriptions(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> SystemMessageSubscriptionListResponse:
    _require_notification_permission(user, "notifications:read")
    tenant_id = str(user.get("tenant_id") or "default")
    result = await db.execute(
        select(SystemMessageSubscription, WebhookEndpoint)
        .join(
            WebhookEndpoint,
            (WebhookEndpoint.id == SystemMessageSubscription.webhook_endpoint_id)
            & (WebhookEndpoint.tenant_id == SystemMessageSubscription.tenant_id),
        )
        .where(SystemMessageSubscription.tenant_id == tenant_id)
        .order_by(SystemMessageSubscription.id)
    )
    items = [
        _subscription_response(subscription, endpoint=endpoint)
        for subscription, endpoint in result.all()
    ]
    return SystemMessageSubscriptionListResponse(items=items, total=len(items))


@router.post(
    "/notification-subscriptions/",
    response_model=SystemMessageSubscriptionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_notification_subscription(
    data: SystemMessageSubscriptionCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> SystemMessageSubscriptionResponse:
    """创建系统消息订阅。inbox 渠道必须指定 `recipient_user_id`。"""

    _require_notification_permission(user, "notifications:write")
    tenant_id = str(user.get("tenant_id") or "default")
    endpoint = await _get_active_endpoint(db=db, tenant_id=tenant_id, endpoint_id=data.webhook_endpoint_id)
    recipient = (data.recipient_user_id or "").strip() or None
    if endpoint.channel_type == CHANNEL_INBOX and not recipient:
        raise HTTPException(status_code=400, detail="INBOX_RECIPIENT_REQUIRED")
    subscription = SystemMessageSubscription(
        tenant_id=tenant_id,
        name=data.name,
        event_types_json=json.dumps(data.event_types),
        webhook_endpoint_id=endpoint.id,
        recipient_user_id=recipient,
        status=data.status.value,
    )
    db.add(subscription)
    await db.commit()
    await db.refresh(subscription)
    return _subscription_response(subscription, endpoint=endpoint)


@router.post(
    "/notification-events/",
    response_model=NotificationEventFanoutResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def fanout_notification_event(
    data: NotificationEventCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> NotificationEventFanoutResponse:
    """按当前租户规则与订阅扇出事件。响应不回显 payload。"""

    _require_notification_permission(user, "notifications:write")
    tenant_id = str(user.get("tenant_id") or "default")
    try:
        deliveries = await enqueue_notification_event(
            db=db,
            tenant_id=tenant_id,
            event_type=data.event_type,
            payload=data.payload,
            recipient_user_id=data.recipient_user_id,
        )
    except NotificationFanoutError as exc:
        raise HTTPException(status_code=400, detail=exc.code) from None
    return NotificationEventFanoutResponse(
        event_type=data.event_type,
        created=len(deliveries),
        delivery_ids=[item.id for item in deliveries],
    )


def _recipient(user: dict[str, Any]) -> tuple[Any, Any]:
    return (
        InAppMessage.tenant_id == str(user.get("tenant_id") or "default"),
        InAppMessage.recipient_user_id == str(user["id"]),
    )


async def _unread(db: AsyncSession, user: dict[str, Any]) -> int:
    return await db.scalar(select(func.count()).select_from(InAppMessage).where(
        *_recipient(user), InAppMessage.read_at.is_(None)
    )) or 0


@router.get("/in-app-messages/")
async def list_in_app_messages(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
    unread_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> InAppMessageListResponse:
    count = await _unread(db, user)
    query = select(InAppMessage).where(*_recipient(user))
    if unread_only:
        query = query.where(InAppMessage.read_at.is_(None))
    rows = await db.scalars(query.order_by(InAppMessage.id.desc()).limit(limit))
    total = count if unread_only else await db.scalar(
        select(func.count()).select_from(InAppMessage).where(*_recipient(user))
    )
    return InAppMessageListResponse(items=[_in_app_message_response(row) for row in rows],
                                    unread_count=count, total=total or 0)


@router.post("/in-app-messages/read-all")
async def read_all_messages(
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> UnreadCount:
    await db.execute(update(InAppMessage).where(
        *_recipient(user), InAppMessage.read_at.is_(None)
    ).values(read_at=datetime.now(UTC)))
    await db.commit()
    return UnreadCount(unread_count=await _unread(db, user))


@router.post("/in-app-messages/{message_id}/read")
async def read_message(
    message_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> UnreadCount:
    row = await db.scalar(select(InAppMessage).where(
        *_recipient(user), InAppMessage.id == message_id
    ).with_for_update())
    if row is None:
        raise HTTPException(404, "MESSAGE_NOT_FOUND")
    if row.read_at is None:
        row.read_at = datetime.now(UTC)
        await db.commit()
    return UnreadCount(unread_count=await _unread(db, user))


def _require_notification_permission(user: dict[str, Any], permission: str) -> None:
    require_permission_or_403(user, permission)


async def _get_active_endpoint(
    *, db: AsyncSession, tenant_id: str, endpoint_id: int
) -> WebhookEndpoint:
    result = await db.execute(
        select(WebhookEndpoint).where(
            WebhookEndpoint.id == endpoint_id,
            WebhookEndpoint.tenant_id == tenant_id,
            WebhookEndpoint.status == "active",
        ).with_for_update(read=True)
    )
    endpoint = result.scalar_one_or_none()
    if endpoint is None:
        raise HTTPException(status_code=404, detail="WEBHOOK_ENDPOINT_NOT_FOUND")
    return endpoint


def _subscription_response(
    subscription: SystemMessageSubscription, *, endpoint: WebhookEndpoint
) -> SystemMessageSubscriptionResponse:
    return SystemMessageSubscriptionResponse(
        id=subscription.id,
        tenant_id=subscription.tenant_id,
        name=subscription.name,
        event_types=parse_event_types(subscription.event_types_json),
        webhook_endpoint_id=subscription.webhook_endpoint_id,
        webhook_endpoint_name=endpoint.name,
        channel_type=NotificationChannelType(endpoint.channel_type or "webhook"),
        recipient_user_id=subscription.recipient_user_id,
        status=NotificationRuleStatus(subscription.status),
        created_at=_as_utc(subscription.created_at),
        updated_at=_as_utc(subscription.updated_at),
    )


def _in_app_message_response(message: InAppMessage) -> InAppMessageResponse:
    parsed: Any = json.loads(message.body_json or "{}")
    body = parsed if isinstance(parsed, dict) else {}
    return InAppMessageResponse(
        id=message.id,
        is_read=message.read_at is not None,
        deep_link=body.get("deep_link") if isinstance(body.get("deep_link"), str) else None,
        resource_type=body.get("resource_type") if isinstance(body.get("resource_type"), str) else None,
        resource_id=body.get("resource_id") if isinstance(body.get("resource_id"), str) else None,
        tenant_id=message.tenant_id,
        recipient_user_id=message.recipient_user_id,
        event_type=message.event_type,
        title=message.title,
        body={str(key): value for key, value in body.items()},
        read_at=_as_utc(message.read_at),
        created_at=_as_utc(message.created_at),
    )


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


async def _subscription(
    db: AsyncSession, user: dict[str, Any], key: int
) -> SystemMessageSubscription:
    _require_notification_permission(user, "notifications:write")
    row = await db.scalar(select(SystemMessageSubscription).where(
        SystemMessageSubscription.tenant_id == str(user.get("tenant_id") or "default"),
        SystemMessageSubscription.id == key,
    ).with_for_update())
    if not row:
        raise HTTPException(404, "SUBSCRIPTION_NOT_FOUND")
    return row


@router.delete("/notification-subscriptions/{key}", status_code=204, dependencies=[Depends(audit_reason, scope="function")])
async def delete_subscription(
    key: int, db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> None:
    row = await _subscription(db, user, key)
    await db.delete(row)
    await commit_change(db, user, "notification_subscription", key, "delete")


@router.patch("/notification-subscriptions/{key}")
async def edit_subscription(
    key: int, data: SubscriptionUpdate, db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> SystemMessageSubscriptionResponse:
    row = await _subscription(db, user, key)
    endpoint = await db.scalar(select(WebhookEndpoint).where(
        WebhookEndpoint.tenant_id == row.tenant_id, WebhookEndpoint.id == row.webhook_endpoint_id,
    ))
    if not endpoint:
        raise HTTPException(404, "WEBHOOK_ENDPOINT_NOT_FOUND")
    row.status = data.status.value
    await commit_change(db, user, "notification_subscription", key, "update")
    await db.refresh(row)
    await db.refresh(endpoint)
    return _subscription_response(row, endpoint=endpoint)
