"""E-5a 通知消息模板：CRUD/校验/渲染安全/租户隔离/权限/投递路径接入。

直接 await 路由协程与服务函数（sqlite 内存库），另用 TestClient 覆盖
HTTP 层参数校验（422/上限）。无模板时 payload/渠道行为零回归。
"""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import notification_deliveries as deliveries_api
from app.api import notification_templates as templates_api
from app.api.webhook_schemas import (
    NotificationDeliveryCreate,
    NotificationTemplateCreate,
    NotificationTemplatePreviewRequest,
    NotificationTemplateUpdate,
)
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.webhook import (
    InAppMessage,
    NotificationDelivery,
    NotificationRule,
    NotificationTemplate,
    SystemMessageSubscription,
    WebhookEndpoint,
)
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.notification_channels import (
    ChannelNotificationSender,
    im_request_body,
    rendered_template_from_payload,
)
from app.services.notification_delivery_worker import (
    NotificationDeliverySender,
    NotificationDeliveryWorker,
)
from app.services.notification_fanout import enqueue_notification_event
from app.services.notification_templates import (
    TEMPLATE_BODY_MAX_LENGTH,
    TEMPLATE_VARIABLES,
    NotificationTemplateError,
    apply_notification_template,
    render_template_content,
)

ADMIN = {"id": "1", "username": "admin", "tenant_id": "tenant-a",
         "permissions": list(expand_legacy_admin_permissions(["admin"]))}
READER = {"id": "2", "username": "reader", "tenant_id": "tenant-a",
          "permissions": ["notifications:read"]}
WRITER = {"id": "3", "username": "writer", "tenant_id": "tenant-a",
          "permissions": ["notifications:write"]}
OUTSIDER = {"id": "4", "username": "bob", "tenant_id": "tenant-b",
            "permissions": list(expand_legacy_admin_permissions(["admin"]))}
NO_PERM = {"id": "5", "username": "nobody", "tenant_id": "tenant-a",
           "permissions": ["assets:read"]}


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def template_create(**overrides: Any) -> NotificationTemplateCreate:
    values: dict[str, Any] = {
        "name": "ops-template",
        "description": "运维通知",
        "event_types": ["audit.event.created"],
        "channel_types": ["*"],
        "title_template": "[{{ event_type }}] {{ resource_name }}",
        "body_template": "事件 {{ event_type }} 资源 {{ resource_name }}（{{ resource_id }}）",
    }
    values.update(overrides)
    return NotificationTemplateCreate(**values)


async def make_endpoint(
    session: AsyncSession,
    *,
    tenant_id: str = "tenant-a",
    channel_type: str = "webhook",
    name: str = "ops",
    event_types: list[str] | None = None,
) -> WebhookEndpoint:
    endpoint = WebhookEndpoint(
        tenant_id=tenant_id,
        name=name,
        url="https://hooks.example.test/x",
        channel_type=channel_type,
        event_types_json=json.dumps(event_types or ["audit.event.created"]),
        status="active",
    )
    session.add(endpoint)
    await session.commit()
    await session.refresh(endpoint)
    return endpoint


async def make_rule(session: AsyncSession, endpoint: WebhookEndpoint) -> NotificationRule:
    rule = NotificationRule(
        tenant_id=endpoint.tenant_id,
        name=f"rule-{endpoint.id}",
        event_types_json=endpoint.event_types_json,
        webhook_endpoint_id=endpoint.id,
        status="active",
    )
    session.add(rule)
    await session.commit()
    await session.refresh(rule)
    return rule


async def test_template_crud_roundtrip(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        created = await templates_api.create_notification_template(
            template_create(), db=session, user=ADMIN
        )
        assert created.tenant_id == "tenant-a"
        assert created.status.value == "active"
        listed = await templates_api.list_notification_templates(db=session, user=ADMIN)
        assert listed.total == 1
        fetched = await templates_api.get_notification_template(created.id, db=session, user=ADMIN)
        assert fetched.title_template == created.title_template
        updated = await templates_api.update_notification_template(
            created.id,
            NotificationTemplateUpdate(description="改描述", status="disabled"),
            db=session,
            user=ADMIN,
        )
        assert updated.description == "改描述"
        assert updated.status.value == "disabled"
        assert updated.title_template == created.title_template
        await templates_api.delete_notification_template(created.id, db=session, user=ADMIN)
        listed = await templates_api.list_notification_templates(db=session, user=ADMIN)
        assert listed.total == 0


async def test_template_name_conflict_within_tenant_only(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await templates_api.create_notification_template(template_create(), db=session, user=ADMIN)
        with pytest.raises(HTTPException) as exc:
            await templates_api.create_notification_template(
                template_create(), db=session, user=ADMIN
            )
        assert exc.value.status_code == 409
        assert exc.value.detail == "NOTIFICATION_TEMPLATE_NAME_CONFLICT"
        # 其它租户同名不冲突。
        other = await templates_api.create_notification_template(
            template_create(), db=session, user=OUTSIDER
        )
        assert other.tenant_id == "tenant-b"


async def test_template_update_rename_conflict_and_self_name(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        first = await templates_api.create_notification_template(
            template_create(name="a"), db=session, user=ADMIN
        )
        second = await templates_api.create_notification_template(
            template_create(name="b"), db=session, user=ADMIN
        )
        with pytest.raises(HTTPException) as exc:
            await templates_api.update_notification_template(
                second.id, NotificationTemplateUpdate(name="a"), db=session, user=ADMIN
            )
        assert exc.value.status_code == 409
        unchanged = await templates_api.update_notification_template(
            first.id, NotificationTemplateUpdate(name="a"), db=session, user=ADMIN
        )
        assert unchanged.name == "a"


@pytest.mark.parametrize(
    "content",
    [
        "{{ password }}",
        "{{ token }}",
        "{{ credential }}",
        "{{ signing_secret }}",
        "{{ event_type.attr }}",
        "{{ event_type() }}",
        "{{ __import__('os') }}",
        "{% if x %}y{% endif %}",
        "{# comment #}",
        "{{ event_type",
        "{{ {{ event_type }} }}",
        "{{ unknown_var }}",
    ],
)
async def test_template_rejects_non_whitelist_or_engine_syntax(
    session_factory: async_sessionmaker[AsyncSession], content: str
) -> None:
    async with session_factory() as session:
        with pytest.raises(HTTPException) as exc:
            await templates_api.create_notification_template(
                template_create(body_template=content), db=session, user=ADMIN
            )
        assert exc.value.status_code == 400
        assert exc.value.detail == "NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER"


def test_whitelist_has_no_secret_variables() -> None:
    for variable in TEMPLATE_VARIABLES:
        assert not any(
            part in variable for part in ("password", "secret", "token", "credential", "key")
        )


async def test_template_invalid_channel_type_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        with pytest.raises(HTTPException) as exc:
            await templates_api.create_notification_template(
                template_create(channel_types=["smtp"]), db=session, user=ADMIN
            )
        assert exc.value.status_code == 400
        assert exc.value.detail == "NOTIFICATION_TEMPLATE_INVALID_CHANNEL_TYPE"


def test_template_length_and_empty_validation() -> None:
    with pytest.raises(ValidationError):
        template_create(title_template="x" * 241)
    with pytest.raises(ValidationError):
        template_create(body_template="x" * (TEMPLATE_BODY_MAX_LENGTH + 1))
    with pytest.raises(ValidationError):
        template_create(event_types=[])
    with pytest.raises(ValidationError):
        template_create(channel_types=[])
    with pytest.raises(ValidationError):
        template_create(name="")


async def test_template_cross_tenant_404_and_permission_403(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        created = await templates_api.create_notification_template(
            template_create(), db=session, user=ADMIN
        )
        for actor in (OUTSIDER,):
            with pytest.raises(HTTPException) as exc:
                await templates_api.get_notification_template(created.id, db=session, user=actor)
            assert exc.value.status_code == 404
            assert exc.value.detail == "NOTIFICATION_TEMPLATE_NOT_FOUND"
            with pytest.raises(HTTPException) as exc:
                await templates_api.update_notification_template(
                    created.id, NotificationTemplateUpdate(name="x"), db=session, user=actor
                )
            assert exc.value.status_code == 404
            with pytest.raises(HTTPException) as exc:
                await templates_api.delete_notification_template(created.id, db=session, user=actor)
            assert exc.value.status_code == 404
        listed = await templates_api.list_notification_templates(db=session, user=OUTSIDER)
        assert listed.total == 0
        for actor in (READER, NO_PERM):
            with pytest.raises(HTTPException) as exc:
                await templates_api.create_notification_template(
                    template_create(name=f"n-{actor['id']}"), db=session, user=actor
                )
            assert exc.value.status_code == 403
        for actor in (WRITER, NO_PERM):
            with pytest.raises(HTTPException) as exc:
                await templates_api.list_notification_templates(db=session, user=actor)
            assert exc.value.status_code == 403
        with pytest.raises(HTTPException) as exc:
            await templates_api.preview_notification_template(
                NotificationTemplatePreviewRequest(
                    title_template="t", body_template="b", event_type="e"
                ),
                user=NO_PERM,
            )
        assert exc.value.status_code == 403


async def test_preview_renders_whitelist_redacts_and_truncates() -> None:
    preview = await templates_api.preview_notification_template(
        NotificationTemplatePreviewRequest(
            title_template="[{{ event_type }}] {{ resource_name }}",
            body_template="资源={{ resource_name }} 缺失={{ actor_username }} 租户={{ tenant_id }}",
            event_type="audit.event.created",
            payload={"resource_name": "bastion token=leaked-assign", "password": "plain"},
        ),
        user=READER,
    )
    assert preview.title == "[audit.event.created] bastion token=[REDACTED]"
    assert "缺失= " in preview.body
    assert "租户=tenant-a" in preview.body
    assert "plain" not in preview.body
    long_preview = await templates_api.preview_notification_template(
        NotificationTemplatePreviewRequest(
            title_template="{{ resource_name }}",
            body_template="{{ resource_name }}",
            event_type="e",
            payload={"resource_name": "x" * 9000},
        ),
        user=READER,
    )
    assert len(long_preview.title) <= 240
    assert len(long_preview.body) <= TEMPLATE_BODY_MAX_LENGTH
    with pytest.raises(HTTPException) as exc:
        await templates_api.preview_notification_template(
            NotificationTemplatePreviewRequest(
                title_template="t", body_template="{{ password }}", event_type="e"
            ),
            user=READER,
        )
    assert exc.value.status_code == 400


def test_render_missing_variable_empty_and_invalid_raises() -> None:
    title, body = render_template_content(
        title_template="{{ actor_username }}",
        body_template="{{ resource_id }}",
        event_type="e",
        tenant_id="t",
        payload={},
    )
    assert title == ""
    assert body == ""
    with pytest.raises(NotificationTemplateError) as exc:
        render_template_content(
            title_template="ok",
            body_template="{{ nope }}",
            event_type="e",
            tenant_id="t",
            payload={},
        )
    assert exc.value.code == "NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER"


async def test_fanout_without_template_keeps_payload_byte_compatible(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        endpoint = await make_endpoint(session)
        await make_rule(session, endpoint)
        payload = {"asset": "bastion", "password": "plain-secret"}
        deliveries = await enqueue_notification_event(
            db=session, tenant_id="tenant-a", event_type="audit.event.created", payload=payload
        )
        assert len(deliveries) == 1
        expected = json.dumps(
            {"asset": "bastion", "password": "[REDACTED]"}, sort_keys=True, default=str
        )
        assert deliveries[0].payload_json == expected


async def test_fanout_with_template_renders_per_channel(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        webhook = await make_endpoint(session, name="webhook")
        inbox = await make_endpoint(session, channel_type="inbox", name="inbox")
        await make_rule(session, webhook)
        # inbox 只走订阅（规则禁绑 inbox）。
        session.add(SystemMessageSubscription(
            tenant_id="tenant-a", name="inbox-sub",
            event_types_json=json.dumps(["audit.event.created"]),
            webhook_endpoint_id=inbox.id, recipient_user_id="9", status="active",
        ))
        await session.commit()
        # 仅 webhook 渠道模板：inbox 目标不受影响。
        await templates_api.create_notification_template(
            template_create(channel_types=["webhook"]), db=session, user=ADMIN
        )
        deliveries = await enqueue_notification_event(
            db=session, tenant_id="tenant-a", event_type="audit.event.created",
            payload={"resource_name": "bastion", "resource_id": 7},
            recipient_user_id="9",
        )
        by_endpoint = {item.webhook_endpoint_id: item for item in deliveries}
        webhook_payload = json.loads(by_endpoint[webhook.id].payload_json)
        rendered = webhook_payload["notification_template"]
        assert rendered["title"] == "[audit.event.created] bastion"
        assert "资源 bastion（7）" in rendered["body"]
        inbox_payload = json.loads(by_endpoint[inbox.id].payload_json)
        assert "notification_template" not in inbox_payload


async def test_fanout_disabled_and_wildcard_and_deterministic_match(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        endpoint = await make_endpoint(session)
        await make_rule(session, endpoint)
        disabled = await templates_api.create_notification_template(
            template_create(name="disabled", status="disabled"), db=session, user=ADMIN
        )
        assert disabled.status.value == "disabled"
        deliveries = await enqueue_notification_event(
            db=session, tenant_id="tenant-a", event_type="audit.event.created", payload={}
        )
        assert "notification_template" not in json.loads(deliveries[0].payload_json)
        first = await templates_api.create_notification_template(
            template_create(name="first", title_template="first"), db=session, user=ADMIN
        )
        await templates_api.create_notification_template(
            template_create(name="second", title_template="second"), db=session, user=ADMIN
        )
        deliveries = await enqueue_notification_event(
            db=session, tenant_id="tenant-a", event_type="audit.event.created", payload={}
        )
        rendered = json.loads(deliveries[0].payload_json)["notification_template"]
        assert rendered["template_id"] == first.id
        assert rendered["title"] == "first"


async def test_fanout_invalid_template_content_falls_back(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        endpoint = await make_endpoint(session)
        await make_rule(session, endpoint)
        # 绕过写入校验直接落库非法占位：渲染失败必须回退既有 payload，不阻断投递。
        session.add(NotificationTemplate(
            tenant_id="tenant-a", name="rogue",
            event_types_json=json.dumps(["*"]), channel_types_json=json.dumps(["*"]),
            title_template="{{ password }}", body_template="{{ password }}", status="active",
        ))
        await session.commit()
        deliveries = await enqueue_notification_event(
            db=session, tenant_id="tenant-a", event_type="audit.event.created",
            payload={"asset": "bastion"},
        )
        assert json.loads(deliveries[0].payload_json) == {"asset": "bastion"}


async def test_direct_enqueue_applies_template(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        endpoint = await make_endpoint(session)
        rule = await make_rule(session, endpoint)
        await templates_api.create_notification_template(template_create(), db=session, user=ADMIN)
        delivery = await deliveries_api.enqueue_notification_delivery(
            rule.id,
            NotificationDeliveryCreate(
                event_type="audit.event.created", payload={"resource_name": "bastion"}
            ),
            db=session, user=ADMIN,
        )
        stored = await session.get(NotificationDelivery, delivery.id)
        assert stored is not None
        rendered = json.loads(stored.payload_json)["notification_template"]
        assert rendered["title"] == "[audit.event.created] bastion"


def test_im_request_body_uses_rendered_text_only_when_present() -> None:
    legacy = im_request_body("dingtalk", event_type="e", payload={"a": 1})
    assert legacy == {"msgtype": "text", "text": {"content": 'e {"a": 1}'}}
    rendered_payload = {
        "a": 1,
        "notification_template": {"template_id": 1, "title": "T", "body": "渲染正文"},
    }
    body = im_request_body("dingtalk", event_type="e", payload=rendered_payload)
    assert body == {"msgtype": "text", "text": {"content": "渲染正文"}}
    assert im_request_body("slack", event_type="e", payload=rendered_payload) == {"text": "渲染正文"}
    assert rendered_template_from_payload({"notification_template": {"title": 1}}) is None
    assert rendered_template_from_payload({}) is None


async def test_inbox_delivery_uses_rendered_title(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        inbox = await make_endpoint(session, channel_type="inbox", name="inbox")
        delivery = NotificationDelivery(
            tenant_id="tenant-a", webhook_endpoint_id=inbox.id, recipient_user_id="9",
            event_type="audit.event.created",
            payload_json=json.dumps({
                "notification_template": {"template_id": 1, "title": "渲染标题", "body": "正文"},
            }),
            status="pending", attempts=0, next_attempt_at=datetime.now(UTC),
        )
        session.add(delivery)
        await session.commit()
        await session.refresh(delivery)
        sender = ChannelNotificationSender(session_factory=session_factory)
        await sender.send(
            endpoint=inbox, delivery=delivery,
            payload=json.loads(delivery.payload_json),
        )
    async with session_factory() as session:
        message = (await session.execute(select(InAppMessage))).scalar_one()
        assert message.title == "渲染标题"
        assert message.recipient_user_id == "9"


async def test_worker_delivers_templated_payload_unchanged(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    seen: list[dict[str, object]] = []

    class RecordingSender(NotificationDeliverySender):
        async def send(self, *, endpoint: WebhookEndpoint, delivery: NotificationDelivery,
                       payload: dict[str, object]) -> None:
            seen.append(payload)

    async with session_factory() as session:
        endpoint = await make_endpoint(session)
        delivery = NotificationDelivery(
            tenant_id="tenant-a", webhook_endpoint_id=endpoint.id,
            event_type="audit.event.created",
            payload_json=json.dumps({
                "resource_name": "bastion",
                "notification_template": {"template_id": 1, "title": "T", "body": "B"},
            }),
            status="pending", attempts=0, next_attempt_at=datetime.now(UTC),
        )
        session.add(delivery)
        await session.commit()
    worker = NotificationDeliveryWorker(session_factory=session_factory, sender=RecordingSender())
    result = await worker.run_due_once()
    assert result.delivered == 1
    assert seen[0]["notification_template"] == {"template_id": 1, "title": "T", "body": "B"}


async def test_apply_template_tenant_isolation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await templates_api.create_notification_template(template_create(), db=session, user=ADMIN)
        applied = await apply_notification_template(
            db=session, tenant_id="tenant-b", event_type="audit.event.created",
            channel_type="webhook", redacted_payload={"a": 1},
        )
        assert applied == {"a": 1}


async def test_template_http_validation_via_testclient(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    app.dependency_overrides[current_user] = lambda: dict(ADMIN)
    try:
        with TestClient(app) as client:
            too_long = client.post(
                "/api/v1/notification-templates/",
                json={
                    "name": "x", "event_types": ["e"], "channel_types": ["*"],
                    "title_template": "t", "body_template": "x" * 4001,
                },
            )
            assert too_long.status_code == 422
            empty_events = client.post(
                "/api/v1/notification-templates/",
                json={
                    "name": "x", "event_types": [], "channel_types": ["*"],
                    "title_template": "t", "body_template": "b",
                },
            )
            assert empty_events.status_code == 422
            missing = client.get("/api/v1/notification-templates/999")
            assert missing.status_code == 404
    finally:
        app.dependency_overrides.clear()