"""#t78 Endpoint / EndpointRule 租户隔离与路由选择测试。"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.sessions.service import ConnectionTokenIssue, SessionGatewayService
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.asset import Asset
from app.models.connector import Connector
from app.models.endpoint import EndpointModel, EndpointRuleModel
from app.models.zone import Zone
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.endpoint_router import SqlAlchemyEndpointRouter


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def install_db(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db


def install_admin(tenant_id: str = "tenant-a") -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": 1,
        "username": "admin",
        "tenant_id": tenant_id,
        "permissions": list(expand_legacy_admin_permissions(["admin"])),
    }


async def seed_routing_data(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add_all(
            [
                Connector(
                    id=1,
                    tenant_id="tenant-a",
                    name="ssh-east",
                    environment="prod",
                    public_key_fingerprint="sha256:connector-a",
                    capabilities_json='["ssh"]',
                    status="active",
                ),
                Connector(
                    id=2,
                    tenant_id="tenant-a",
                    name="ssh-west",
                    environment="prod",
                    public_key_fingerprint="sha256:connector-b",
                    capabilities_json='["ssh"]',
                    status="active",
                ),
                Connector(
                    id=3,
                    tenant_id="tenant-b",
                    name="foreign",
                    environment="prod",
                    public_key_fingerprint="sha256:connector-c",
                    capabilities_json='["ssh"]',
                    status="active",
                ),
                Zone(id=7, tenant_id="tenant-a", name="private-zone"),
                Asset(
                    id=10,
                    tenant_id="tenant-a",
                    name="prod-host",
                    address="203.0.113.10",
                    platform_id=1,
                    zone_id=7,
                    is_active=True,
                ),
            ]
        )
        await session.commit()


@pytest.mark.asyncio
async def test_endpoint_api_scopes_connectors_and_rules_to_tenant(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_routing_data(session_factory)
    install_admin()

    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        endpoint = client.post(
            "/api/v1/endpoints/",
            json={"name": "SSH primary", "connector_id": 1, "protocol": "ssh"},
        )
        assert endpoint.status_code == 201, endpoint.text
        endpoint_id = endpoint.json()["id"]

        rule = client.post(
            "/api/v1/endpoint-rules/",
            json={
                "name": "private SSH",
                "endpoint_id": endpoint_id,
                "priority": 10,
                "protocol": "ssh",
                "asset_ids": [10],
                "zone_ids": [7],
            },
        )
        assert rule.status_code == 201, rule.text
        assert rule.json()["asset_ids"] == [10]
        assert rule.json()["zone_ids"] == [7]

        assert client.get("/api/v1/endpoints/").json()["total"] == 1
        assert client.get("/api/v1/endpoint-rules/").json()["total"] == 1

        foreign_connector = client.post(
            "/api/v1/endpoints/",
            json={"name": "foreign", "connector_id": 3, "protocol": "ssh"},
        )
        assert foreign_connector.status_code == 404
        assert foreign_connector.json()["detail"] == "CONNECTOR_NOT_FOUND"
        url = f"/api/v1/endpoints/{endpoint_id}"
        target = f"/api/v1/endpoint-rules/{rule.json()['id']}"
        assert client.patch(url, json={"connector_id": 3}).status_code == 404
        assert client.patch(url, json={"name": "east"}).json()["name"] == "east"
        assert client.patch(target, json={"asset_ids": [999]}).status_code == 404
        assert client.patch(target, json={"priority": 50}).json()["priority"] == 50
        assert client.delete(url).status_code == 409
        install_admin("tenant-b")
        assert client.delete(target).status_code == client.delete(url).status_code == 404
        install_admin()
        assert client.delete(target).status_code == 204
        assert client.delete(url).status_code == 204


@pytest.mark.asyncio
async def test_endpoint_router_chooses_lowest_priority_matching_rule_and_fail_closes(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_routing_data(session_factory)
    async with session_factory() as session:
        session.add_all(
            [
                EndpointModel(
                    id="endpoint-a",
                    tenant_id="tenant-a",
                    name="primary",
                    connector_id=1,
                    protocol="ssh",
                    status="active",
                ),
                EndpointModel(
                    id="endpoint-b",
                    tenant_id="tenant-a",
                    name="backup",
                    connector_id=2,
                    protocol="ssh",
                    status="active",
                ),
                EndpointRuleModel(
                    id="rule-low",
                    tenant_id="tenant-a",
                    name="low",
                    endpoint_id="endpoint-b",
                    priority=20,
                    protocol="ssh",
                    asset_ids_json="[10]",
                    zone_ids_json="[7]",
                    enabled=True,
                ),
                EndpointRuleModel(
                    id="rule-high",
                    tenant_id="tenant-a",
                    name="high",
                    endpoint_id="endpoint-a",
                    priority=10,
                    protocol="ssh",
                    asset_ids_json="[10]",
                    zone_ids_json="[7]",
                    enabled=True,
                ),
            ]
        )
        await session.commit()

    router = SqlAlchemyEndpointRouter(session_factory)
    selected = await router.route(tenant_id="tenant-a", asset_id="10", protocol="ssh")
    assert selected.matched is True
    assert selected.connector_id == "1"

    async with session_factory() as session:
        connector = await session.get(Connector, 1)
        assert connector is not None
        connector.status = "inactive"
        await session.commit()

    unavailable = await router.route(tenant_id="tenant-a", asset_id="10", protocol="ssh")
    assert unavailable.matched is True
    assert unavailable.connector_id is None

    no_rule = await router.route(tenant_id="tenant-a", asset_id="999", protocol="ssh")
    assert no_rule.matched is False
    assert no_rule.connector_id is None


@pytest.mark.asyncio
async def test_connection_token_uses_endpoint_route_connector(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await seed_routing_data(session_factory)
    async with session_factory() as session:
        session.add_all(
            [
                EndpointModel(
                    id="endpoint-token",
                    tenant_id="tenant-a",
                    name="token-route",
                    connector_id=2,
                    protocol="ssh",
                    status="active",
                ),
                EndpointRuleModel(
                    id="rule-token",
                    tenant_id="tenant-a",
                    name="token-route-rule",
                    endpoint_id="endpoint-token",
                    priority=1,
                    protocol="ssh",
                    asset_ids_json="[10]",
                    zone_ids_json="[7]",
                    enabled=True,
                ),
            ]
        )
        await session.commit()

    now = datetime(2026, 9, 30, tzinfo=UTC)

    class GrantClient:
        async def get_grant(self, grant_id: str, *, tenant_id: str):  # noqa: ANN001
            return SimpleNamespace(
                status="active",
                subject_id="1",
                asset_id="10",
                account_id="account-1",
                protocol="ssh",
                action="session.connect",
                expires_at=now + timedelta(minutes=5),
                workflow_request_id="workflow-1",
            )

    class TokenStore:
        def __init__(self) -> None:
            self.issued = None

        async def issue(self, token):  # noqa: ANN001
            self.issued = token
            return ConnectionTokenIssue(
                connection_token="opaque-token",
                expires_at=token.expires_at,
                subject_id=token.subject_id,
                tenant_id=token.tenant_id,
                token_id=token.token_id,
                jit_grant_id=token.jit_grant_id,
                workflow_request_id=token.workflow_request_id,
                asset_id=token.asset_id,
                account_id=token.account_id,
                protocol=token.protocol,
                action=token.action,
            )

    token_store = TokenStore()
    service = SessionGatewayService(
        jit_grant_client=GrantClient(),
        token_store=token_store,
        endpoint_router=SqlAlchemyEndpointRouter(session_factory),
        now=lambda: now,
    )
    await service.issue_connection_token(
        subject_id="1",
        tenant_id="tenant-a",
        asset_id="10",
        account_id="account-1",
        protocol="ssh",
        jit_grant_id="grant-1",
    )
    assert token_store.issued is not None
    assert token_store.issued.connector_id == "2"
