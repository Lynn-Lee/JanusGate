"""#t70 graphical-token API：只签发授权后的短期图形 ticket。"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.sessions.routes import get_graphical_lease_service, get_session_gateway_service
from app.api.sessions.service import JitGrantSessionBinding
from app.core.database import Base
from app.core.deps import current_user
from app.graphical.lease import GraphicalSessionLeaseService
from app.main import app
from app.models.audit import AuditEventModel
from app.models.session import SessionModel


class FakeGraphicalAuthorizationService:
    async def authorize_graphical_session(self, **kwargs: object) -> JitGrantSessionBinding:
        return JitGrantSessionBinding(
            jit_grant_id=str(kwargs["jit_grant_id"]),
            workflow_request_id="workflow-1",
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
        )


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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


@pytest.mark.asyncio
async def test_graphical_token_route_issues_scoped_ticket_without_secret(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    lease_service = GraphicalSessionLeaseService(session_factory)
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "tenant_id": "tenant-a",
        "permissions": ["sessions:connect"],
    }
    app.dependency_overrides[get_session_gateway_service] = (
        lambda: FakeGraphicalAuthorizationService()
    )
    app.dependency_overrides[get_graphical_lease_service] = lambda: lease_service
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/sessions/graphical-token",
                json={
                    "jit_grant_id": "grant-1",
                    "asset_id": "asset-1",
                    "account_id": "account-1",
                    "protocol": "rdp",
                },
            )
        assert response.status_code == 201, response.text
        payload = response.json()
        assert payload["protocol"] == "rdp"
        assert payload["lease_id"].startswith("glease_")
        assert payload["graphical_ticket"]
        assert payload["ws_ticket"] == payload["graphical_ticket"]
        assert payload["session_id"].startswith("graphical-")
        assert "password" not in response.text
        lease = await lease_service.get(payload["lease_id"], tenant_id="tenant-a")
        assert lease.status == "issued"
        assert lease.session_id.startswith("graphical-")
        async with session_factory() as db:
            session_row = await db.get(SessionModel, lease.session_id)
            audit = (await db.execute(select(AuditEventModel))).scalar_one()
        assert session_row is not None
        assert session_row.protocol == "rdp"
        assert session_row.status == "issued"
        assert session_row.jit_grant_id == "grant-1"
        assert audit.event_type == "session.graphical.issued"
        assert audit.session_id == lease.session_id
        assert payload["graphical_ticket"] not in audit.message
        assert payload["graphical_ticket"] not in str(audit.event_metadata)
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_graphical_token_route_rejects_non_graphical_protocol(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "tenant_id": "tenant-a",
        "permissions": ["sessions:connect"],
    }
    app.dependency_overrides[get_session_gateway_service] = (
        lambda: FakeGraphicalAuthorizationService()
    )
    app.dependency_overrides[get_graphical_lease_service] = lambda: GraphicalSessionLeaseService(
        session_factory
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/sessions/graphical-token",
                json={
                    "jit_grant_id": "grant-1",
                    "asset_id": "asset-1",
                    "account_id": "account-1",
                    "protocol": "ssh",
                },
            )
        assert response.status_code == 400
        assert response.json()["detail"] == "GRAPHICAL_PROTOCOL_UNSUPPORTED"
    finally:
        app.dependency_overrides.clear()
