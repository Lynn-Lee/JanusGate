"""E-5a 投递报表：统计聚合/筛选分页/上限/租户隔离/旧列表契约兼容。"""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import notification_deliveries as deliveries_api
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.webhook import NotificationDelivery, WebhookEndpoint
from app.rbac.permissions import expand_legacy_admin_permissions

ADMIN = {"id": "1", "username": "admin", "tenant_id": "tenant-a",
         "permissions": list(expand_legacy_admin_permissions(["admin"]))}
OUTSIDER = {"id": "4", "username": "bob", "tenant_id": "tenant-b",
            "permissions": list(expand_legacy_admin_permissions(["admin"]))}
NO_PERM = {"id": "5", "username": "nobody", "tenant_id": "tenant-a",
           "permissions": ["assets:read"]}

NOW = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def seed_deliveries(session: AsyncSession) -> dict[str, int]:
    webhook = WebhookEndpoint(
        tenant_id="tenant-a", name="webhook", url="https://hooks.example.test/x",
        channel_type="webhook", event_types_json=json.dumps(["*"]), status="active",
    )
    inbox = WebhookEndpoint(
        tenant_id="tenant-a", name="inbox", url="", channel_type="inbox",
        event_types_json=json.dumps(["*"]), status="active",
    )
    other_tenant = WebhookEndpoint(
        tenant_id="tenant-b", name="other", url="https://hooks.example.test/y",
        channel_type="webhook", event_types_json=json.dumps(["*"]), status="active",
    )
    session.add_all([webhook, inbox, other_tenant])
    await session.commit()
    rows = [
        # tenant-a webhook：pending/sent(delivered)/failed/dead_letter 各态与尝试次数。
        ("tenant-a", webhook.id, 1, "audit.event.created", "pending", 0, NOW - timedelta(hours=5)),
        ("tenant-a", webhook.id, 1, "audit.event.created", "delivered", 1, NOW - timedelta(hours=4)),
        ("tenant-a", webhook.id, 2, "session.created", "failed", 1, NOW - timedelta(hours=3)),
        ("tenant-a", webhook.id, 2, "session.created", "dead_letter", 3, NOW - timedelta(hours=2)),
        ("tenant-a", webhook.id, None, "session.created", "failed", 2, NOW - timedelta(hours=1)),
        # tenant-a inbox 渠道。
        ("tenant-a", inbox.id, None, "audit.event.created", "delivered", 1, NOW - timedelta(hours=1)),
        # tenant-b 数据不得泄露。
        ("tenant-b", other_tenant.id, 9, "audit.event.created", "dead_letter", 3, NOW),
    ]
    ids: dict[str, int] = {}
    for index, (tenant, endpoint_id, rule_id, event, status, attempts, created) in enumerate(rows):
        delivery = NotificationDelivery(
            tenant_id=tenant, notification_rule_id=rule_id, webhook_endpoint_id=endpoint_id,
            recipient_user_id="secret-recipient" if tenant == "tenant-a" else None,
            event_type=event,
            payload_json=json.dumps({"password": "[REDACTED]", "asset": "bastion"}),
            status=status, attempts=attempts,
            next_attempt_at=created, created_at=created, updated_at=created,
            last_error="WEBHOOK_DELIVERY_HTTP_FAILED" if status in ("failed", "dead_letter") else None,
        )
        session.add(delivery)
        await session.commit()
        await session.refresh(delivery)
        ids[f"{tenant}-{index}"] = delivery.id
    return ids


async def report(session: AsyncSession, user: dict[str, Any] = ADMIN, **kwargs: Any) -> Any:
    params: dict[str, Any] = {
        "status_filter": None, "channel_type": None, "event_type": None, "rule_id": None,
        "created_from": None, "created_to": None, "limit": 50, "offset": 0,
    }
    params.update(kwargs)
    return await deliveries_api.notification_delivery_report(db=session, user=user, **params)


async def test_report_empty_tenant(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        result = await report(session)
        assert result.total == 0
        assert result.items == []
        assert result.status_counts == {"pending": 0, "delivered": 0, "failed": 0, "dead_letter": 0}
        assert result.failed_count == 0
        assert result.dead_letter_count == 0
        assert result.attempts_distribution == {"0": 0, "1": 0, "2": 0, "3+": 0}
        assert result.recent_failures == []


async def test_report_aggregates_and_tenant_isolation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await seed_deliveries(session)
        result = await report(session)
        assert result.total == 6
        assert result.status_counts == {"pending": 1, "delivered": 2, "failed": 2, "dead_letter": 1}
        assert result.failed_count == 2
        assert result.dead_letter_count == 1
        assert result.attempts_distribution == {"0": 1, "1": 3, "2": 1, "3+": 1}
        assert len(result.recent_failures) == 3
        assert all(item.last_error == "WEBHOOK_DELIVERY_HTTP_FAILED" for item in result.recent_failures)
        assert all(item.status.value in ("failed", "dead_letter") for item in result.recent_failures)
        # 最近失败按更新时间倒序。
        assert result.recent_failures[0].updated_at >= result.recent_failures[-1].updated_at
        # 最近失败不回显 payload/收件人（items 与旧列表同字段口径）。
        failures_dumped = json.dumps(
            [item.model_dump(mode="json") for item in result.recent_failures]
        )
        assert "secret-recipient" not in failures_dumped
        assert "bastion" not in failures_dumped
        assert "payload" not in result.model_dump_json()
        outsider = await report(session, user=OUTSIDER)
        assert outsider.total == 1
        assert outsider.status_counts["dead_letter"] == 1
        with pytest.raises(HTTPException) as exc:
            await report(session, user=NO_PERM)
        assert exc.value.status_code == 403


async def test_report_status_filter_keeps_counts_unfiltered(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await seed_deliveries(session)
        from app.api.webhook_schemas import NotificationDeliveryStatus
        result = await report(session, status_filter=NotificationDeliveryStatus.FAILED)
        assert result.total == 2
        assert all(item.status.value == "failed" for item in result.items)
        # 状态计数不受 status 筛选影响（供 UI 全量页签）。
        assert result.status_counts == {"pending": 1, "delivered": 2, "failed": 2, "dead_letter": 1}


async def test_report_channel_event_rule_filters(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await seed_deliveries(session)
        from app.api.webhook_schemas import NotificationChannelType
        inbox_only = await report(session, channel_type=NotificationChannelType.INBOX)
        assert inbox_only.total == 1
        assert inbox_only.status_counts["delivered"] == 1
        session_events = await report(session, event_type="session.created")
        assert session_events.total == 3
        rule_one = await report(session, rule_id=1)
        assert rule_one.total == 2
        combined = await report(
            session, channel_type=NotificationChannelType.WEBHOOK,
            event_type="session.created", rule_id=2,
        )
        assert combined.total == 2


async def test_report_time_window_and_invalid_window(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await seed_deliveries(session)
        windowed = await report(
            session, created_from=NOW - timedelta(hours=2, minutes=30), created_to=NOW
        )
        assert windowed.total == 3
        with pytest.raises(HTTPException) as exc:
            await report(
                session, created_from=NOW, created_to=NOW - timedelta(hours=1)
            )
        assert exc.value.status_code == 400
        assert exc.value.detail == "NOTIFICATION_REPORT_INVALID_TIME_WINDOW"


async def test_report_pagination_and_order(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await seed_deliveries(session)
        page1 = await report(session, limit=2, offset=0)
        page2 = await report(session, limit=2, offset=2)
        page3 = await report(session, limit=2, offset=4)
        assert page1.total == page2.total == page3.total == 6
        assert page1.limit == 2 and page1.offset == 0
        ids = [item.id for item in page1.items + page2.items + page3.items]
        assert ids == sorted(ids, reverse=True)
        assert len(set(ids)) == 6
        beyond = await report(session, limit=2, offset=100)
        assert beyond.items == []
        assert beyond.total == 6


async def test_legacy_delivery_list_contract_unchanged(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        ids = await seed_deliveries(session)
        listed = await deliveries_api.list_notification_deliveries(db=session, user=ADMIN)
        tenant_a_ids = sorted(
            value for key, value in ids.items() if key.startswith("tenant-a")
        )
        assert listed.total == 6
        assert [item.id for item in listed.items] == tenant_a_ids  # 旧契约按 id 升序
        first = listed.items[0]
        assert first.recipient_user_id == "secret-recipient"  # 旧字段保持
        assert first.status.value == "pending"
        assert not hasattr(first, "payload_json")


async def test_report_http_query_validation(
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
            assert client.get(
                "/api/v1/notification-deliveries/report", params={"limit": 201}
            ).status_code == 422
            assert client.get(
                "/api/v1/notification-deliveries/report", params={"limit": 0}
            ).status_code == 422
            assert client.get(
                "/api/v1/notification-deliveries/report", params={"offset": -1}
            ).status_code == 422
            assert client.get(
                "/api/v1/notification-deliveries/report", params={"status": "bogus"}
            ).status_code == 422
            assert client.get(
                "/api/v1/notification-deliveries/report", params={"channel_type": "smtp"}
            ).status_code == 422
            ok = client.get(
                "/api/v1/notification-deliveries/report",
                params={"status": "failed", "limit": 200, "offset": 0},
            )
            assert ok.status_code == 200
            body = ok.json()
            assert body["limit"] == 200
            assert set(body["status_counts"]) == {"pending", "delivered", "failed", "dead_letter"}
            # 旧列表端点不受新端点影响。
            legacy = client.get("/api/v1/notification-deliveries/")
            assert legacy.status_code == 200
            assert set(legacy.json()) == {"items", "total"}
    finally:
        app.dependency_overrides.clear()