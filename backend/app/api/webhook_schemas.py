"""Schemas for webhook endpoint, notification rule, subscription and inbox APIs."""
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema


class WebhookEndpointStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class NotificationChannelType(StrEnum):
    WEBHOOK = "webhook"
    DINGTALK = "dingtalk"
    FEISHU = "feishu"
    LARK = "lark"
    WECOM = "wecom"
    SLACK = "slack"
    SMS = "sms"
    EMAIL = "email"
    INBOX = "inbox"


class WebhookEndpointCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: str | None = Field(default=None, max_length=512)
    channel_type: NotificationChannelType = NotificationChannelType.WEBHOOK
    event_types: list[str] = Field(min_length=1)
    signing_secret: str | None = Field(default=None, min_length=16, max_length=256)
    credential: str | None = Field(default=None, min_length=1, max_length=512)
    status: WebhookEndpointStatus = WebhookEndpointStatus.ACTIVE


class WebhookEndpointResponse(BaseModel):
    id: int
    tenant_id: str
    name: str
    url: str
    channel_type: NotificationChannelType
    event_types: list[str]
    status: WebhookEndpointStatus
    signing_secret_configured: bool
    credential_configured: bool
    created_at: datetime | None
    updated_at: datetime | None


class WebhookEndpointListResponse(BaseModel):
    items: list[WebhookEndpointResponse]
    total: int


class NotificationRuleStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class NotificationRuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    event_types: list[str] = Field(min_length=1)
    webhook_endpoint_id: int
    status: NotificationRuleStatus = NotificationRuleStatus.ACTIVE


class NotificationRuleResponse(BaseModel):
    id: int
    tenant_id: str
    name: str
    event_types: list[str]
    webhook_endpoint_id: int
    webhook_endpoint_name: str
    channel_type: NotificationChannelType
    status: NotificationRuleStatus
    created_at: datetime | None
    updated_at: datetime | None


class NotificationRuleListResponse(BaseModel):
    items: list[NotificationRuleResponse]
    total: int


class NotificationDeliveryStatus(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"


class NotificationDeliveryCreate(BaseModel):
    event_type: str = Field(min_length=1, max_length=120)
    payload: dict[str, Any] = Field(default_factory=dict)
    recipient_user_id: str | None = Field(default=None, max_length=64)


class NotificationDeliveryResponse(BaseModel):
    id: int
    tenant_id: str
    notification_rule_id: int | None
    webhook_endpoint_id: int
    recipient_user_id: str | None = None
    event_type: str
    status: NotificationDeliveryStatus
    attempts: int
    next_attempt_at: datetime
    last_error: str | None
    created_at: datetime | None
    updated_at: datetime | None


class NotificationDeliveryListResponse(BaseModel):
    items: list[NotificationDeliveryResponse]
    total: int


class NotificationTemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=240)
    event_types: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(min_length=1)
    channel_types: list[Annotated[str, Field(min_length=1, max_length=32)]] = Field(min_length=1)
    title_template: str = Field(min_length=1, max_length=240)
    body_template: str = Field(min_length=1, max_length=4000)
    status: NotificationRuleStatus = NotificationRuleStatus.ACTIVE


class NotificationTemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=240)
    event_types: list[Annotated[str, Field(min_length=1, max_length=120)]] | None = Field(
        default=None, min_length=1
    )
    channel_types: list[Annotated[str, Field(min_length=1, max_length=32)]] | None = Field(
        default=None, min_length=1
    )
    title_template: str | None = Field(default=None, min_length=1, max_length=240)
    body_template: str | None = Field(default=None, min_length=1, max_length=4000)
    status: NotificationRuleStatus | None = None


class NotificationTemplateResponse(BaseModel):
    id: int
    tenant_id: str
    name: str
    description: str
    event_types: list[str]
    channel_types: list[str]
    title_template: str
    body_template: str
    status: NotificationRuleStatus
    created_at: datetime | None
    updated_at: datetime | None


class NotificationTemplateListResponse(BaseModel):
    items: list[NotificationTemplateResponse]
    total: int


class NotificationTemplatePreviewRequest(BaseModel):
    title_template: str = Field(min_length=1, max_length=240)
    body_template: str = Field(min_length=1, max_length=4000)
    event_type: str = Field(min_length=1, max_length=120)
    payload: dict[str, Any] = Field(default_factory=dict)


class NotificationTemplatePreviewResponse(BaseModel):
    title: str
    body: str


class NotificationDeliveryFailureItem(BaseModel):
    id: int
    event_type: str
    status: NotificationDeliveryStatus
    attempts: int
    last_error: str | None
    updated_at: datetime | None


class NotificationDeliveryReportResponse(BaseModel):
    total: int
    limit: int
    offset: int
    status_counts: dict[str, int]
    failed_count: int
    dead_letter_count: int
    attempts_distribution: dict[str, int]
    recent_failures: list[NotificationDeliveryFailureItem]
    items: list[NotificationDeliveryResponse]


class SystemMessageSubscriptionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    event_types: list[str] = Field(min_length=1)
    webhook_endpoint_id: int
    recipient_user_id: str | None = Field(default=None, max_length=64)
    status: NotificationRuleStatus = NotificationRuleStatus.ACTIVE


class SystemMessageSubscriptionResponse(BaseModel):
    id: int
    tenant_id: str
    name: str
    event_types: list[str]
    webhook_endpoint_id: int
    webhook_endpoint_name: str
    channel_type: NotificationChannelType
    recipient_user_id: str | None
    status: NotificationRuleStatus
    created_at: datetime | None
    updated_at: datetime | None


class SystemMessageSubscriptionListResponse(BaseModel):
    items: list[SystemMessageSubscriptionResponse]
    total: int


class NotificationEventCreate(BaseModel):
    event_type: str = Field(min_length=1, max_length=120)
    payload: dict[str, Any] = Field(default_factory=dict)
    recipient_user_id: str | None = Field(default=None, max_length=64)


class NotificationEventFanoutResponse(BaseModel):
    event_type: str
    created: int
    delivery_ids: list[int]


class InAppMessageResponse(BaseModel):
    is_read: bool
    deep_link: str | None = None
    resource_type: str | None = None
    resource_id: str | None = None
    id: int
    tenant_id: str
    recipient_user_id: str
    event_type: str
    title: str
    body: dict[str, Any]
    read_at: datetime | None
    created_at: datetime | None


class UnreadCount(BaseModel):
    unread_count: int


class InAppMessageListResponse(UnreadCount):
    items: list[InAppMessageResponse]
    total: int


_ChannelName = Annotated[str, Field(min_length=1, max_length=120, pattern=r"\S")]
_ChannelValue = Annotated[str, Field(min_length=1, max_length=512)]


class WebhookEndpointUpdate(BaseModel, extra="forbid"):
    # None represents an omitted field internally. Explicit null is an invalid update.
    name: _ChannelName | SkipJsonSchema[None] = None
    url: _ChannelValue | SkipJsonSchema[None] = None
    event_types: Annotated[list[_ChannelName], Field(min_length=1)] | SkipJsonSchema[None] = None
    signing_secret: Annotated[str, Field(min_length=16, max_length=256)] | SkipJsonSchema[None] = None
    credential: _ChannelValue | SkipJsonSchema[None] = None
    status: WebhookEndpointStatus | SkipJsonSchema[None] = None


class SubscriptionUpdate(BaseModel, extra="forbid"):
    status: NotificationRuleStatus
