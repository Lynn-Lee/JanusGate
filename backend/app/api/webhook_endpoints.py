"""Phase 4 / Phase 6 #t75 通知渠道管理 API。"""
import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.resource_changes import commit_change
from app.api.webhook_schemas import (
    NotificationChannelType,
    WebhookEndpointCreate,
    WebhookEndpointListResponse,
    WebhookEndpointResponse,
    WebhookEndpointStatus,
    WebhookEndpointUpdate,
)
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, current_user
from app.core.exceptions import ErrorResponse
from app.models.webhook import (
    NotificationDelivery,
    NotificationRule,
    SystemMessageSubscription,
    WebhookEndpoint,
)
from app.rbac.permissions import require_permission_or_403
from app.services.notification_channels import (
    CHANNEL_WEBHOOK,
    ChannelValidationError,
    SanitizedChannelTarget,
    encrypt_channel_credential,
    parse_event_types,
    sanitize_channel_target,
)

router = APIRouter(prefix="/webhook-endpoints", tags=["Webhook"])
_TEST_COOLDOWN_SECONDS = 30


async def _validated_target(
    channel_type: str, url: str | None, credential: str | None,
) -> SanitizedChannelTarget:
    try:
        async with asyncio.timeout(settings.NOTIFICATION_DELIVERY_TIMEOUT_SECONDS):
            return await asyncio.to_thread(
                sanitize_channel_target, channel_type=channel_type, url=url, credential=credential,
            )
    except ChannelValidationError as exc:
        raise HTTPException(400, exc.code) from None
    except TimeoutError:
        raise HTTPException(400, "INVALID_WEBHOOK_URL") from None


@router.get("/", response_model=WebhookEndpointListResponse)
async def list_webhook_endpoints(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> WebhookEndpointListResponse:
    _require_webhook_permission(user, "webhooks:read")
    tenant_id = str(user.get("tenant_id") or "default")
    result = await db.execute(
        select(WebhookEndpoint)
        .where(WebhookEndpoint.tenant_id == tenant_id)
        .order_by(WebhookEndpoint.id)
    )
    endpoints = result.scalars().all()
    items = [_webhook_endpoint_response(endpoint) for endpoint in endpoints]
    return WebhookEndpointListResponse(items=items, total=len(items))


@router.post("/", response_model=WebhookEndpointResponse, status_code=status.HTTP_201_CREATED)
async def create_webhook_endpoint(
    data: WebhookEndpointCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> WebhookEndpointResponse:
    """创建通知渠道。IM token 从 URL 剥离后 AES-256-GCM 落库，响应 URL 不含凭据。"""

    _require_webhook_permission(user, "webhooks:write")
    target = await _validated_target(data.channel_type.value, data.url, data.credential)
    endpoint = WebhookEndpoint(
        tenant_id=str(user.get("tenant_id") or "default"),
        name=data.name,
        url=target.public_url,
        channel_type=data.channel_type.value,
        event_types_json=json.dumps(data.event_types),
        signing_secret_digest=_secret_digest(data.signing_secret),
        credential_encrypted=encrypt_channel_credential(target.credential),
        status=data.status.value,
    )
    db.add(endpoint)
    await db.commit()
    await db.refresh(endpoint)
    return _webhook_endpoint_response(endpoint)


def _require_webhook_permission(user: dict[str, Any], permission: str) -> None:
    require_permission_or_403(user, permission)


def _secret_digest(value: str | None) -> str | None:
    if value is None:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _webhook_endpoint_response(endpoint: WebhookEndpoint) -> WebhookEndpointResponse:
    return WebhookEndpointResponse(
        id=endpoint.id,
        tenant_id=endpoint.tenant_id,
        name=endpoint.name,
        url=endpoint.url,
        channel_type=NotificationChannelType(endpoint.channel_type or "webhook"),
        event_types=parse_event_types(endpoint.event_types_json),
        status=WebhookEndpointStatus(endpoint.status),
        signing_secret_configured=endpoint.signing_secret_digest is not None,
        credential_configured=bool(endpoint.credential_encrypted),
        created_at=_as_utc(endpoint.created_at),
        updated_at=_as_utc(endpoint.updated_at),
    )


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


async def _locked_channel(db: AsyncSession, user: dict[str, Any], channel_id: int) -> WebhookEndpoint:
    _require_webhook_permission(user, "webhooks:write")
    channel = await db.scalar(select(WebhookEndpoint).where(
        WebhookEndpoint.tenant_id == str(user.get("tenant_id") or "default"),
        WebhookEndpoint.id == channel_id,
    ).with_for_update())
    if not channel:
        raise HTTPException(404, "WEBHOOK_ENDPOINT_NOT_FOUND")
    return channel


async def _check_pending(
    db: AsyncSession, channel: WebhookEndpoint, *, disabling: bool = False,
) -> None:
    filters = (
        NotificationDelivery.tenant_id == channel.tenant_id,
        NotificationDelivery.webhook_endpoint_id == channel.id,
        NotificationDelivery.status.in_(["pending", "failed"]),
    )
    # Also retire rows stranded before this fix, including on reactivation.
    if disabling or channel.status == WebhookEndpointStatus.DISABLED:
        await db.execute(update(NotificationDelivery).where(*filters).values(status="dead_letter"))
        return
    pending = await db.scalar(select(NotificationDelivery.id).where(*filters).limit(1))
    if pending is not None:
        raise HTTPException(409, "CHANNEL_DELIVERY_PENDING")


@router.patch("/{channel_id}")
async def edit_channel(
    channel_id: int, data: WebhookEndpointUpdate,
    db: AsyncSession = Depends(get_db), user: dict[str, Any] = Depends(current_login_user),
) -> WebhookEndpointResponse:
    row = await _locked_channel(db, user, channel_id)
    changes = data.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "EMPTY_UPDATE")
    if None in changes.values():
        raise HTTPException(422, "INVALID_UPDATE")
    disabling = data.status == WebhookEndpointStatus.DISABLED
    changing_target = data.url is not None or data.credential is not None
    if changing_target or disabling or row.status == WebhookEndpointStatus.DISABLED:
        await _check_pending(db, row, disabling=disabling)
    if changing_target:
        target = await _validated_target(row.channel_type, data.url or row.url, data.credential)
        row.url = target.public_url
        row.credential_encrypted = encrypt_channel_credential(target.credential)
    elif row.channel_type == CHANNEL_WEBHOOK and (data.status or row.status) == WebhookEndpointStatus.ACTIVE:
        await _validated_target(row.channel_type, row.url, None)
    if data.name:
        row.name = data.name.strip()
    if data.event_types:
        row.event_types_json = json.dumps(data.event_types)
    if data.status:
        row.status = data.status.value
    if data.signing_secret is not None:
        row.signing_secret_digest = _secret_digest(data.signing_secret)
    await commit_change(db, user, "webhook_endpoint", channel_id, "update")
    await db.refresh(row)
    return _webhook_endpoint_response(row)


@router.delete("/{channel_id}", status_code=204, dependencies=[Depends(audit_reason, scope="function")])
async def delete_channel(
    channel_id: int, db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> None:
    row = await _locked_channel(db, user, channel_id)
    for model in (NotificationRule, SystemMessageSubscription):
        if await db.scalar(select(model.id).where(
            model.tenant_id == row.tenant_id, model.webhook_endpoint_id == channel_id,
        ).limit(1)) is not None:
            raise HTTPException(409, "CHANNEL_IN_USE")
    await _check_pending(db, row)
    await db.delete(row)
    await commit_change(db, user, "webhook_endpoint", channel_id, "delete")


@router.post("/{channel_id}/test", status_code=202, responses={
    429: {
        "model": ErrorResponse,
        "description": f"CHANNEL_TEST_RATE_LIMITED，同一租户的同一渠道每 {_TEST_COOLDOWN_SECONDS} 秒可测试一次。",
        "headers": {"Retry-After": {"schema": {"type": "string", "const": str(_TEST_COOLDOWN_SECONDS)}}},
    },
})
async def test_channel_delivery(
    channel_id: int, db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> dict[str, int]:
    row = await _locked_channel(db, user, channel_id)
    if row.status != "active":
        raise HTTPException(409, "CHANNEL_DISABLED")
    now = datetime.now(UTC)
    recent = await db.scalar(select(NotificationDelivery.id).where(
        NotificationDelivery.tenant_id == row.tenant_id,
        NotificationDelivery.webhook_endpoint_id == row.id,
        NotificationDelivery.event_type == "notification.test",
        NotificationDelivery.created_at > now - timedelta(seconds=_TEST_COOLDOWN_SECONDS),
    ).limit(1))
    if recent is not None:
        raise HTTPException(429, "CHANNEL_TEST_RATE_LIMITED", headers={
            "Retry-After": str(_TEST_COOLDOWN_SECONDS),
        })
    delivery = NotificationDelivery(
        tenant_id=row.tenant_id, webhook_endpoint_id=row.id,
        recipient_user_id=str(user["id"]), event_type="notification.test",
        payload_json=json.dumps({"title": "JanusGate", "message": "Test notification"}),
        status="pending", attempts=0, next_attempt_at=now, created_at=now,
    )
    db.add(delivery)
    await db.flush()
    delivery_id = delivery.id
    await commit_change(db, user, "webhook_endpoint", channel_id, "test")
    return {"delivery_id": delivery_id}
