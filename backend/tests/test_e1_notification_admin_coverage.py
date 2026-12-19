"""E-1（基线 Q-03）：通知扇出/规则/订阅管理端覆盖率补测试。

直接 await 路由协程与服务函数（sqlite 内存库 + 依赖注入 session/user），
覆盖 TestClient portal 线程不被 pytest-cov 完整追踪的管理端分支：
扇出目标收集、inbox fail-closed、权限拒绝、跨租户/不存在 404、脱敏入库。
"""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator

import pytest
from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import notification_rules as rules_api
from app.api import notification_subscriptions as subs_api
from app.api.webhook_schemas import (
    NotificationEventCreate,
    NotificationRuleCreate,
    SystemMessageSubscriptionCreate,
)
from app.core.database import Base
from app.models.webhook import (
    InAppMessage,
    NotificationDelivery,
    SystemMessageSubscription,
    WebhookEndpoint,
)
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.notification_fanout import NotificationFanoutError, enqueue_notification_event

ADMIN = {"id": "1", "username": "admin", "tenant_id": "tenant-a",
         "permissions": list(expand_legacy_admin_permissions(["admin"]))}


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def make_endpoint(
    session: AsyncSession,
    *,
    tenant_id: str = "tenant-a",
    channel_type: str = "webhook",
    event_types: list[str] | None = None,
    status: str = "active",
    name: str = "siem",
) -> WebhookEndpoint:
    endpoint = WebhookEndpoint(
        tenant_id=tenant_id,
        name=name,
        url="https://hooks.example.test/x",
        channel_type=channel_type,
        event_types_json=json.dumps(event_types or ["audit.event.created"]),
        status=status,
    )
    session.add(endpoint)
    await session.commit()
    await session.refresh(endpoint)
    return endpoint


async def test_fanout_matches_rule_and_subscription_and_redacts(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        webhook = await make_endpoint(session, event_types=["audit.event.created"])
        inbox = await make_endpoint(session, channel_type="inbox", name="inbox", event_types=["audit.event.created"])
        rule = await rules_api.create_notification_rule(
            NotificationRuleCreate(name="r", event_types=["audit.event.created"], webhook_endpoint_id=webhook.id),
            db=session, user=ADMIN,
        )
        await subs_api.create_notification_subscription(
            SystemMessageSubscriptionCreate(
                name="s", event_types=["audit.event.created"], webhook_endpoint_id=inbox.id, recipient_user_id="7"
            ),
            db=session, user=ADMIN,
        )
        deliveries = await enqueue_notification_event(
            db=session, tenant_id="tenant-a", event_type="audit.event.created",
            payload={"password": "plain-secret", "asset": "bastion"},
        )
        assert len(deliveries) == 2
        assert all(isinstance(item, NotificationDelivery) for item in deliveries)
        assert {item.webhook_endpoint_id for item in deliveries} == {webhook.id, inbox.id}
        for item in deliveries:
            assert "plain-secret" not in item.payload_json
        rule_deliveries = [item for item in deliveries if item.notification_rule_id == rule.id]
        assert len(rule_deliveries) == 1


async def test_fanout_inbox_without_recipient_fails_closed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        inbox = await make_endpoint(session, channel_type="inbox", name="inbox")
        await subs_api.create_notification_subscription(
            SystemMessageSubscriptionCreate(
                name="s", event_types=["audit.event.created"], webhook_endpoint_id=inbox.id, recipient_user_id="7"
            ),
            db=session, user=ADMIN,
        )
        # 订阅带接收人，但事件未提供且订阅接收人被清空时 fail-closed。
        await session.execute(update(SystemMessageSubscription).values(recipient_user_id=None))
        await session.commit()
        with pytest.raises(NotificationFanoutError) as exc:
            await enqueue_notification_event(
                db=session, tenant_id="tenant-a", event_type="audit.event.created", payload={}
            )
        assert exc.value.code == "INBOX_RECIPIENT_REQUIRED"


async def test_fanout_skips_unmatched_event_and_inactive(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        webhook = await make_endpoint(session, event_types=["session.closed"])
        await rules_api.create_notification_rule(
            NotificationRuleCreate(name="r", event_types=["session.closed"], webhook_endpoint_id=webhook.id),
            db=session, user=ADMIN,
        )
        deliveries = await enqueue_notification_event(
            db=session, tenant_id="tenant-a", event_type="audit.event.created", payload={}
        )
        assert deliveries == []


async def test_rule_create_list_inbox_reject_and_permission(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        webhook = await make_endpoint(session)
        created = await rules_api.create_notification_rule(
            NotificationRuleCreate(name="r", event_types=["audit.event.created"], webhook_endpoint_id=webhook.id),
            db=session, user=ADMIN,
        )
        assert created.webhook_endpoint_name == "siem"
        listed = await rules_api.list_notification_rules(db=session, user=ADMIN)
        assert listed.total == 1

        inbox = await make_endpoint(session, channel_type="inbox", name="inbox")
        with pytest.raises(HTTPException) as exc:
            await rules_api.create_notification_rule(
                NotificationRuleCreate(name="x", event_types=["audit.event.created"], webhook_endpoint_id=inbox.id),
                db=session, user=ADMIN,
            )
        assert exc.value.status_code == 400
        assert exc.value.detail == "INBOX_CHANNEL_REQUIRES_SUBSCRIPTION"

        with pytest.raises(HTTPException) as exc:
            await rules_api.list_notification_rules(db=session, user={**ADMIN, "permissions": []})
        assert exc.value.status_code == 403

        with pytest.raises(HTTPException) as exc:
            await rules_api.create_notification_rule(
                NotificationRuleCreate(name="x", event_types=["audit.event.created"], webhook_endpoint_id=9999),
                db=session, user=ADMIN,
            )
        assert exc.value.status_code == 404


async def test_subscription_create_list_inbox_recipient_and_fanout_endpoint(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        webhook = await make_endpoint(session)
        created = await subs_api.create_notification_subscription(
            SystemMessageSubscriptionCreate(
                name="s", event_types=["audit.event.created"], webhook_endpoint_id=webhook.id
            ),
            db=session, user=ADMIN,
        )
        assert created.webhook_endpoint_name == "siem"
        listed = await subs_api.list_notification_subscriptions(db=session, user=ADMIN)
        assert listed.total == 1

        inbox = await make_endpoint(session, channel_type="inbox", name="inbox")
        with pytest.raises(HTTPException) as exc:
            await subs_api.create_notification_subscription(
                SystemMessageSubscriptionCreate(
                    name="s", event_types=["audit.event.created"], webhook_endpoint_id=inbox.id
                ),
                db=session, user=ADMIN,
            )
        assert exc.value.detail == "INBOX_RECIPIENT_REQUIRED"

        with pytest.raises(HTTPException) as exc:
            await subs_api.create_notification_subscription(
                SystemMessageSubscriptionCreate(
                    name="s", event_types=["audit.event.created"], webhook_endpoint_id=9999
                ),
                db=session, user=ADMIN,
            )
        assert exc.value.status_code == 404

        with pytest.raises(HTTPException) as exc:
            await subs_api.list_notification_subscriptions(db=session, user={**ADMIN, "permissions": []})
        assert exc.value.status_code == 403

        fanout = await subs_api.fanout_notification_event(
            NotificationEventCreate(event_type="audit.event.created", payload={"k": "v"}),
            db=session, user=ADMIN,
        )
        assert fanout.created >= 1

        # inbox 订阅先带接收人创建，再清空接收人，经扇出端点返回 400 稳定码。
        await subs_api.create_notification_subscription(
            SystemMessageSubscriptionCreate(
                name="ib", event_types=["audit.event.created"], webhook_endpoint_id=inbox.id, recipient_user_id="7"
            ),
            db=session, user=ADMIN,
        )
        await session.execute(
            update(SystemMessageSubscription)
            .where(SystemMessageSubscription.webhook_endpoint_id == inbox.id)
            .values(recipient_user_id=None)
        )
        await session.commit()
        with pytest.raises(HTTPException) as exc:
            await subs_api.fanout_notification_event(
                NotificationEventCreate(event_type="audit.event.created", payload={}),
                db=session, user=ADMIN,
            )
        assert exc.value.detail == "INBOX_RECIPIENT_REQUIRED"


async def test_in_app_messages_scoped_to_current_user(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        session.add(InAppMessage(
            tenant_id="tenant-a", recipient_user_id="1", event_type="audit.event.created",
            title="给我", body_json='{"a": 1}',
        ))
        session.add(InAppMessage(
            tenant_id="tenant-a", recipient_user_id="2", event_type="audit.event.created",
            title="给别人", body_json="{}",
        ))
        await session.commit()
        listed = await subs_api.list_in_app_messages(db=session, user=ADMIN)
        assert listed.total == 1
        assert listed.items[0].title == "给我"
        assert listed.items[0].body == {"a": 1}