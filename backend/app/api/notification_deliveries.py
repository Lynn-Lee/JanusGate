"""Phase 4 notification delivery queue API routes."""
import json
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.webhook_schemas import (
    NotificationChannelType,
    NotificationDeliveryCreate,
    NotificationDeliveryFailureItem,
    NotificationDeliveryListResponse,
    NotificationDeliveryReportResponse,
    NotificationDeliveryResponse,
    NotificationDeliveryStatus,
)
from app.core.database import get_db, get_read_db
from app.core.deps import current_user
from app.models.webhook import NotificationDelivery, NotificationRule, WebhookEndpoint
from app.rbac.permissions import require_permission_or_403
from app.services.notification_channels import (
    CHANNEL_INBOX,
    parse_event_types,
    redact_notification_payload,
)
from app.services.notification_templates import apply_notification_template

router = APIRouter(tags=["Notification Deliveries"])


@router.get(
    "/notification-deliveries/",
    response_model=NotificationDeliveryListResponse,
)
async def list_notification_deliveries(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> NotificationDeliveryListResponse:
    _require_notification_permission(user, "notifications:read")
    tenant_id = str(user.get("tenant_id") or "default")
    result = await db.execute(
        select(NotificationDelivery)
        .where(NotificationDelivery.tenant_id == tenant_id)
        .order_by(NotificationDelivery.id)
    )
    deliveries = result.scalars().all()
    items = [_notification_delivery_response(delivery) for delivery in deliveries]
    return NotificationDeliveryListResponse(items=items, total=len(items))


_REPORT_RECENT_FAILURE_LIMIT = 5
_REPORT_ATTEMPTS_BUCKETS = ("0", "1", "2", "3+")


@router.get(
    "/notification-deliveries/report",
    response_model=NotificationDeliveryReportResponse,
)
async def notification_delivery_report(
    status_filter: NotificationDeliveryStatus | None = Query(default=None, alias="status"),
    channel_type: NotificationChannelType | None = Query(default=None),
    event_type: str | None = Query(default=None, min_length=1, max_length=120),
    rule_id: int | None = Query(default=None, ge=1),
    created_from: datetime | None = Query(default=None),
    created_to: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> NotificationDeliveryReportResponse:
    """投递统计与筛选分页报表（E-5a）。

    状态计数/失败/死信按除 ``status`` 外的筛选统计；``total``/``items``/
    尝试次数分布按全部筛选统计。最近失败只回稳定错误码，不回显 payload、
    凭据或收件人。时间窗口颠倒返回 400 ``NOTIFICATION_REPORT_INVALID_TIME_WINDOW``。
    """

    require_permission_or_403(user, "notifications:read")
    tenant_id = str(user.get("tenant_id") or "default")
    window_from = _as_utc(created_from)
    window_to = _as_utc(created_to)
    if window_from is not None and window_to is not None and window_from > window_to:
        raise HTTPException(status_code=400, detail="NOTIFICATION_REPORT_INVALID_TIME_WINDOW")

    base_conditions: list[Any] = [NotificationDelivery.tenant_id == tenant_id]
    if event_type is not None:
        base_conditions.append(NotificationDelivery.event_type == event_type)
    if rule_id is not None:
        base_conditions.append(NotificationDelivery.notification_rule_id == rule_id)
    if window_from is not None:
        base_conditions.append(NotificationDelivery.created_at >= window_from)
    if window_to is not None:
        base_conditions.append(NotificationDelivery.created_at <= window_to)

    def _scoped(statement: Select[Any], conditions: list[Any]) -> Select[Any]:
        if channel_type is not None:
            statement = statement.join(
                WebhookEndpoint,
                (WebhookEndpoint.id == NotificationDelivery.webhook_endpoint_id)
                & (WebhookEndpoint.tenant_id == NotificationDelivery.tenant_id),
            ).where(WebhookEndpoint.channel_type == channel_type.value)
        return statement.where(*conditions)

    filtered_conditions = list(base_conditions)
    if status_filter is not None:
        filtered_conditions.append(NotificationDelivery.status == status_filter.value)

    status_counts = {item.value: 0 for item in NotificationDeliveryStatus}
    count_rows = await db.execute(
        _scoped(
            select(NotificationDelivery.status, func.count(NotificationDelivery.id)),
            base_conditions,
        ).group_by(NotificationDelivery.status)
    )
    for value, count in count_rows.all():
        if value in status_counts:
            status_counts[value] = int(count)

    total = int(
        (
            await db.execute(
                _scoped(select(func.count(NotificationDelivery.id)), filtered_conditions)
            )
        ).scalar_one()
    )

    attempts_distribution = dict.fromkeys(_REPORT_ATTEMPTS_BUCKETS, 0)
    attempt_rows = await db.execute(
        _scoped(
            select(NotificationDelivery.attempts, func.count(NotificationDelivery.id)),
            filtered_conditions,
        ).group_by(NotificationDelivery.attempts)
    )
    for attempts, count in attempt_rows.all():
        bucket = str(attempts) if attempts <= 2 else "3+"
        attempts_distribution[bucket] += int(count)

    failure_rows = await db.execute(
        _scoped(
            select(NotificationDelivery),
            [
                *base_conditions,
                NotificationDelivery.status.in_(
                    (
                        NotificationDeliveryStatus.FAILED.value,
                        NotificationDeliveryStatus.DEAD_LETTER.value,
                    )
                ),
            ],
        )
        .order_by(NotificationDelivery.updated_at.desc(), NotificationDelivery.id.desc())
        .limit(_REPORT_RECENT_FAILURE_LIMIT)
    )
    recent_failures = [
        NotificationDeliveryFailureItem(
            id=delivery.id,
            event_type=delivery.event_type,
            status=NotificationDeliveryStatus(delivery.status),
            attempts=delivery.attempts,
            last_error=delivery.last_error,
            updated_at=_as_utc(delivery.updated_at),
        )
        for delivery in failure_rows.scalars().all()
    ]

    item_rows = await db.execute(
        _scoped(select(NotificationDelivery), filtered_conditions)
        .order_by(NotificationDelivery.id.desc())
        .limit(limit)
        .offset(offset)
    )
    items = [_notification_delivery_response(delivery) for delivery in item_rows.scalars().all()]
    return NotificationDeliveryReportResponse(
        total=total,
        limit=limit,
        offset=offset,
        status_counts=status_counts,
        failed_count=status_counts[NotificationDeliveryStatus.FAILED.value],
        dead_letter_count=status_counts[NotificationDeliveryStatus.DEAD_LETTER.value],
        attempts_distribution=attempts_distribution,
        recent_failures=recent_failures,
        items=items,
    )


@router.post(
    "/notification-rules/{rule_id}/deliveries",
    response_model=NotificationDeliveryResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_notification_delivery(
    rule_id: int,
    data: NotificationDeliveryCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> NotificationDeliveryResponse:
    _require_notification_permission(user, "notifications:write")
    tenant_id = str(user.get("tenant_id") or "default")
    rule, endpoint = await _get_active_rule_and_endpoint(db=db, tenant_id=tenant_id, rule_id=rule_id)
    if endpoint.channel_type == CHANNEL_INBOX:
        raise HTTPException(status_code=400, detail="INBOX_CHANNEL_REQUIRES_SUBSCRIPTION")
    if not _event_type_allowed(data.event_type, rule=rule, endpoint=endpoint):
        raise HTTPException(status_code=400, detail="NOTIFICATION_EVENT_NOT_ALLOWED")

    now = datetime.now(UTC)
    redacted = redact_notification_payload(data.payload)
    target_payload = await apply_notification_template(
        db=db,
        tenant_id=tenant_id,
        event_type=data.event_type,
        channel_type=endpoint.channel_type or "webhook",
        redacted_payload=redacted,
    )
    delivery = NotificationDelivery(
        tenant_id=tenant_id,
        notification_rule_id=rule.id,
        webhook_endpoint_id=endpoint.id,
        recipient_user_id=data.recipient_user_id,
        event_type=data.event_type,
        payload_json=json.dumps(target_payload, sort_keys=True, default=str),
        status=NotificationDeliveryStatus.PENDING.value,
        attempts=0,
        next_attempt_at=now,
    )
    db.add(delivery)
    await db.commit()
    await db.refresh(delivery)
    return _notification_delivery_response(delivery)


def _require_notification_permission(user: dict[str, Any], permission: str) -> None:
    require_permission_or_403(user, permission)


async def _get_active_rule_and_endpoint(
    *, db: AsyncSession, tenant_id: str, rule_id: int
) -> tuple[NotificationRule, WebhookEndpoint]:
    result = await db.execute(
        select(NotificationRule, WebhookEndpoint)
        .join(
            WebhookEndpoint,
            (WebhookEndpoint.id == NotificationRule.webhook_endpoint_id)
            & (WebhookEndpoint.tenant_id == NotificationRule.tenant_id),
        )
        .where(
            NotificationRule.id == rule_id,
            NotificationRule.tenant_id == tenant_id,
            NotificationRule.status == "active",
            WebhookEndpoint.status == "active",
        )
        .with_for_update(read=True, of=WebhookEndpoint)
    )
    row = result.one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="NOTIFICATION_RULE_NOT_FOUND")
    rule, endpoint = row
    return rule, endpoint


def _event_type_allowed(
    event_type: str, *, rule: NotificationRule, endpoint: WebhookEndpoint
) -> bool:
    return event_type in parse_event_types(rule.event_types_json) and event_type in parse_event_types(
        endpoint.event_types_json
    )


def _notification_delivery_response(
    delivery: NotificationDelivery,
) -> NotificationDeliveryResponse:
    return NotificationDeliveryResponse(
        id=delivery.id,
        tenant_id=delivery.tenant_id,
        notification_rule_id=delivery.notification_rule_id,
        webhook_endpoint_id=delivery.webhook_endpoint_id,
        recipient_user_id=delivery.recipient_user_id,
        event_type=delivery.event_type,
        status=NotificationDeliveryStatus(delivery.status),
        attempts=delivery.attempts,
        next_attempt_at=_as_utc(delivery.next_attempt_at) or delivery.next_attempt_at,
        last_error=delivery.last_error,
        created_at=_as_utc(delivery.created_at),
        updated_at=_as_utc(delivery.updated_at),
    )


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)
