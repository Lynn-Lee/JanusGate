"""Phase 4 webhook endpoint management API contract tests."""
from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import resource_changes
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.webhook import NotificationDelivery, WebhookEndpoint
from app.rbac.permissions import expand_legacy_admin_permissions

pytestmark = pytest.mark.usefixtures("webhook_dns")


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def install_db(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db


def install_user(*, tenant_id: str, permissions: list[str]) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": tenant_id,
        "organization_id": None,
        "team_id": None,
        "project_id": None,
        "permissions": list(expand_legacy_admin_permissions(permissions)),
    }


@pytest.mark.asyncio
async def test_webhook_endpoint_api_creates_and_lists_with_tenant_scope(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        create_response = client.post(
            "/api/v1/webhook-endpoints/",
            json={
                "name": "security-siem",
                "url": "https://siem.example.test/janusgate",
                "event_types": ["session.recording.closed", "audit.event.created"],
                "signing_secret": "super-secret-webhook-key",
            },
        )
        tenant_a_list = client.get("/api/v1/webhook-endpoints/")

        install_user(tenant_id="tenant-b", permissions=["admin"])
        tenant_b_list = client.get("/api/v1/webhook-endpoints/")

    assert create_response.status_code == 201
    created = create_response.json()
    assert created["tenant_id"] == "tenant-a"
    assert created["name"] == "security-siem"
    assert created["url"] == "https://siem.example.test/janusgate"
    assert created["event_types"] == ["session.recording.closed", "audit.event.created"]
    assert created["status"] == "active"
    assert created["signing_secret_configured"] is True
    assert "signing_secret" not in created
    assert "secret" not in created
    assert tenant_a_list.status_code == 200
    assert tenant_a_list.json() == {"items": [created], "total": 1}
    assert tenant_b_list.status_code == 200
    assert tenant_b_list.json() == {"items": [], "total": 0}


@pytest.mark.asyncio
async def test_webhook_endpoint_api_rejects_plaintext_http_url(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        response = client.post(
            "/api/v1/webhook-endpoints/",
            json={
                "name": "plaintext-sink",
                "url": "http://siem.example.test/janusgate",
                "event_types": ["audit.event.created"],
                "signing_secret": "super-secret-webhook-key",
            },
        )

    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_WEBHOOK_URL"


@pytest.mark.asyncio
async def test_notification_rule_api_creates_and_lists_with_tenant_scoped_webhook(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        endpoint_response = client.post(
            "/api/v1/webhook-endpoints/",
            json={
                "name": "security-siem",
                "url": "https://siem.example.test/janusgate",
                "event_types": ["session.recording.closed"],
                "signing_secret": "super-secret-webhook-key",
            },
        )
        endpoint_id = endpoint_response.json()["id"]

        create_response = client.post(
            "/api/v1/notification-rules/",
            json={
                "name": "recording-closed-to-siem",
                "event_types": ["session.recording.closed"],
                "webhook_endpoint_id": endpoint_id,
            },
        )
        tenant_a_list = client.get("/api/v1/notification-rules/")

        install_user(tenant_id="tenant-b", permissions=["admin"])
        tenant_b_list = client.get("/api/v1/notification-rules/")

    assert create_response.status_code == 201
    created = create_response.json()
    assert created["tenant_id"] == "tenant-a"
    assert created["name"] == "recording-closed-to-siem"
    assert created["event_types"] == ["session.recording.closed"]
    assert created["webhook_endpoint_id"] == endpoint_id
    assert created["webhook_endpoint_name"] == "security-siem"
    assert created["status"] == "active"
    assert "signing_secret" not in created
    assert "secret" not in created
    assert tenant_a_list.status_code == 200
    assert tenant_a_list.json() == {"items": [created], "total": 1}
    assert tenant_b_list.status_code == 200
    assert tenant_b_list.json() == {"items": [], "total": 0}


@pytest.mark.asyncio
async def test_notification_rule_api_rejects_cross_tenant_webhook_endpoint(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        endpoint_response = client.post(
            "/api/v1/webhook-endpoints/",
            json={
                "name": "security-siem",
                "url": "https://siem.example.test/janusgate",
                "event_types": ["audit.event.created"],
                "signing_secret": "super-secret-webhook-key",
            },
        )
        endpoint_id = endpoint_response.json()["id"]

        install_user(tenant_id="tenant-b", permissions=["admin"])
        response = client.post(
            "/api/v1/notification-rules/",
            json={
                "name": "cross-tenant-rule",
                "event_types": ["audit.event.created"],
                "webhook_endpoint_id": endpoint_id,
            },
        )

    assert response.status_code == 404
    assert response.json()["code"] == "WEBHOOK_ENDPOINT_NOT_FOUND"


@pytest.mark.asyncio
async def test_notification_delivery_api_enqueues_and_lists_with_tenant_scope(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        endpoint_response = client.post(
            "/api/v1/webhook-endpoints/",
            json={
                "name": "security-siem",
                "url": "https://siem.example.test/janusgate",
                "event_types": ["audit.event.created"],
                "signing_secret": "super-secret-webhook-key",
            },
        )
        endpoint_id = endpoint_response.json()["id"]
        rule_response = client.post(
            "/api/v1/notification-rules/",
            json={
                "name": "audit-created-to-siem",
                "event_types": ["audit.event.created"],
                "webhook_endpoint_id": endpoint_id,
            },
        )
        rule_id = rule_response.json()["id"]

        enqueue_response = client.post(
            f"/api/v1/notification-rules/{rule_id}/deliveries",
            json={
                "event_type": "audit.event.created",
                "payload": {"audit_event_id": "evt-1", "token": "raw-secret"},
            },
        )
        tenant_a_list = client.get("/api/v1/notification-deliveries/")

        install_user(tenant_id="tenant-b", permissions=["admin"])
        tenant_b_list = client.get("/api/v1/notification-deliveries/")

    assert enqueue_response.status_code == 202
    created = enqueue_response.json()
    assert created["tenant_id"] == "tenant-a"
    assert created["notification_rule_id"] == rule_id
    assert created["webhook_endpoint_id"] == endpoint_id
    assert created["event_type"] == "audit.event.created"
    assert created["status"] == "pending"
    assert created["attempts"] == 0
    assert created["next_attempt_at"] is not None
    assert "payload" not in created
    assert "token" not in created
    assert "secret" not in created
    assert tenant_a_list.status_code == 200
    assert tenant_a_list.json() == {"items": [created], "total": 1}
    assert tenant_b_list.status_code == 200
    assert tenant_b_list.json() == {"items": [], "total": 0}


@pytest.mark.asyncio
async def test_notification_delivery_api_rejects_unmatched_rule_event_type(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        endpoint_response = client.post(
            "/api/v1/webhook-endpoints/",
            json={
                "name": "security-siem",
                "url": "https://siem.example.test/janusgate",
                "event_types": ["session.recording.closed"],
                "signing_secret": "super-secret-webhook-key",
            },
        )
        endpoint_id = endpoint_response.json()["id"]
        rule_response = client.post(
            "/api/v1/notification-rules/",
            json={
                "name": "recording-closed-to-siem",
                "event_types": ["session.recording.closed"],
                "webhook_endpoint_id": endpoint_id,
            },
        )
        rule_id = rule_response.json()["id"]

        response = client.post(
            f"/api/v1/notification-rules/{rule_id}/deliveries",
            json={
                "event_type": "audit.event.created",
                "payload": {"audit_event_id": "evt-1"},
            },
        )

    assert response.status_code == 400
    assert response.json()["code"] == "NOTIFICATION_EVENT_NOT_ALLOWED"


async def test_channel_and_subscription_changes(session_factory):
    install_db(session_factory)
    permissions = ["webhooks:write", "notifications:write", "notifications:read"]
    install_user(tenant_id="a", permissions=permissions)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        base = "/api/v1/webhook-endpoints/"
        channel = client.post(base, json={"name": "in", "channel_type": "inbox", "event_types": ["login"]}).json()
        url = base + str(channel["id"])
        assert client.patch(url, json={"name": "inbox"}).json()["name"] == "inbox"
        assert client.post(url + "/test").status_code == 202
        subscription = client.post("/api/v1/notification-subscriptions/", json={
            "name": "notify", "event_types": ["login"], "webhook_endpoint_id": channel["id"],
            "recipient_user_id": "1",
        }).json()
        sub = f"/api/v1/notification-subscriptions/{subscription['id']}"
        assert client.delete(url).status_code == 409
        install_user(tenant_id="b", permissions=permissions)
        assert client.delete(sub).status_code == client.post(url + "/test").status_code == 404
        install_user(tenant_id="a", permissions=permissions)
        assert client.patch(sub, json={"status": "disabled"}).json()["status"] == "disabled"
        assert client.delete(sub).status_code == 204
        unused = client.post(base, json={"name": "other", "channel_type": "inbox", "event_types": ["login"]}).json()
        assert client.delete(base + str(unused["id"])).status_code == 204


async def test_channel_revalidates_target_and_audits_without_values(session_factory, monkeypatch):
    audit = AsyncMock()
    monkeypatch.setattr(resource_changes, "record_operate_after_commit", audit)
    install_db(session_factory)
    install_user(tenant_id="a", permissions=["webhooks:write"])
    with TestClient(app) as client:
        path = "/api/v1/webhook-endpoints/"
        created = client.post(path, json={
            "name": "out", "event_types": ["login"], "url": "https://example.test/hooks"
        })
        url = path + str(created.json()["id"])
        assert client.patch(url, json={"url": "http://example.test"}).status_code == 400
        assert client.patch(url, json={"tenant_id": "b"}).status_code == 422
        for field in ("name", "url", "event_types", "signing_secret", "credential", "status"):
            invalid = client.patch(url, json={"name": "renamed", field: None})
            assert invalid.status_code == 422 and invalid.json()["code"] == "INVALID_UPDATE"
        assert not audit.called
        changed = client.patch(url, json={
            "url": "https://example.test/updated", "status": "disabled",
            "event_types": ["auth"], "signing_secret": "example-secret-value",
        })
        assert changed.json()["signing_secret_configured"]
        assert "example-secret-value" not in changed.text
        assert client.post(url + "/test").status_code == 409
        audit.assert_awaited_once()
        assert audit.await_args.kwargs["action"] == "webhook_endpoint.update"
        assert "example-secret-value" not in str(audit.await_args)
        assert "https" not in str(audit.await_args)


async def test_webhook_rejects_non_public_targets_on_create_and_edit(session_factory, webhook_dns):
    install_db(session_factory)
    install_user(tenant_id="a", permissions=["webhooks:write"])
    base = "/api/v1/webhook-endpoints/"
    data = {"name": "out", "event_types": ["login"], "url": "https://example.test/"}
    with TestClient(app) as client:
        path = base + str(client.post(base, json=data).json()["id"])
        for host in (
            "127.0.0.1", "10.0.0.1", "172.16.1.2", "192.168.1.1", "169.254.169.254",
            "169.254.1.1", "0.0.0.0", "100.64.0.1", "224.0.0.1", "240.0.0.1", "192.0.2.1",
            "[::]", "[::1]", "[fe80::1]", "[fc00::1]", "[fd00::2]", "[ff02::1]",
            "[::ffff:127.0.0.1]", "[::ffff:169.254.169.254]", "[2001:db8::1]",
        ):
            target = {"url": f"https://{host}/"}
            for response in (
                client.post(base, json={**data, "name": "bad", **target}),
                client.patch(path, json=target),
            ):
                assert response.status_code == 400, host
                assert response.json()["code"] == "CHANNEL_HOST_NOT_ALLOWED"
        webhook_dns.return_value = []
        assert client.patch(path, json={"url": "https://missing.test/"}).status_code == 400
        webhook_dns.side_effect = OSError("resolver details")
        response = client.post(base, json={**data, "name": "missing"})
        assert response.status_code == 400 and "resolver details" not in response.text


def test_channel_patch_and_cooldown_openapi() -> None:
    schema = app.openapi()
    patch = schema["components"]["schemas"]["WebhookEndpointUpdate"]
    assert not patch.get("required")
    for field in patch["properties"].values():
        assert all(option.get("type") != "null" for option in field.get("anyOf", [field]))
    endpoint = schema["paths"]["/api/v1/webhook-endpoints/{channel_id}/test"]["post"]
    limited = endpoint["responses"]["429"]
    assert "CHANNEL_TEST_RATE_LIMITED" in limited["description"]
    assert limited["headers"]["Retry-After"]["schema"]["const"] == "30"


async def test_channel_test_cooldown_is_scoped_and_expires(session_factory, monkeypatch):
    audit = AsyncMock()
    monkeypatch.setattr(resource_changes, "record_operate_after_commit", audit)
    install_db(session_factory)
    install_user(tenant_id="a", permissions=["webhooks:write"])
    base = "/api/v1/webhook-endpoints/"
    with TestClient(app) as client:
        first, second = [
            base + str(client.post(base, json={
                "name": name, "channel_type": "inbox", "event_types": ["login"],
            }).json()["id"]) + "/test"
            for name in ("one", "two")
        ]
        accepted = client.post(first)
        assert accepted.status_code == 202
        limited = client.post(first)
        assert limited.status_code == 429
        assert limited.json()["code"] == "CHANNEL_TEST_RATE_LIMITED"
        assert limited.headers["retry-after"] == "30"
        audit.assert_awaited_once()
        assert audit.await_args.kwargs["action"] == "webhook_endpoint.test"
        install_user(tenant_id="b", permissions=["webhooks:write"])
        assert client.post(first).status_code == 404
        install_user(tenant_id="a", permissions=["webhooks:read"])
        assert client.post(first).status_code == 403
        install_user(tenant_id="a", permissions=["webhooks:write"])
        async with session_factory() as db:
            row = (await db.scalars(select(NotificationDelivery))).one()
            assert row.id == accepted.json()["delivery_id"]
            row.created_at = datetime.now(UTC) - timedelta(seconds=31)
            await db.commit()
        assert client.post(first).status_code == client.post(second).status_code == 202


@pytest.mark.parametrize("legacy_disabled", [False, True])
async def test_disabled_channel_cancels_stale_deliveries(session_factory, legacy_disabled):
    install_db(session_factory)
    install_user(tenant_id="a", permissions=["webhooks:write"])
    base = "/api/v1/webhook-endpoints/"
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        channel = client.post(base, json={
            "name": "out", "url": "https://old.test/", "event_types": ["login"],
            "status": "disabled" if legacy_disabled else "active",
        }).json()
        path = base + str(channel["id"])
        async with session_factory() as db:
            for state in ("pending", "failed", "delivered"):
                db.add(NotificationDelivery(
                    tenant_id="a", webhook_endpoint_id=channel["id"], event_type="login",
                    status=state, next_attempt_at=datetime.now(UTC),
                ))
            await db.commit()
        change = {"url": "https://new.test/"}
        if not legacy_disabled:
            assert client.patch(path, json=change).status_code == client.delete(path).status_code == 409
            assert client.patch(path, json={"status": "disabled"}).status_code == 200
        assert client.patch(path, json=change).status_code == 200
        assert client.patch(path, json={"status": "active"}).status_code == 200
        async with session_factory() as db:
            states = await db.scalars(select(NotificationDelivery.status).order_by(NotificationDelivery.id))
            assert list(states) == ["dead_letter", "dead_letter", "delivered"]
            row = await db.get(WebhookEndpoint, channel["id"])
            assert row.url == change["url"]
            row.status = "disabled"
            db.add(NotificationDelivery(
                tenant_id="a", webhook_endpoint_id=row.id, event_type="login",
                status="failed", next_attempt_at=datetime.now(UTC),
            ))
            await db.commit()
        assert client.delete(path).status_code == 204
