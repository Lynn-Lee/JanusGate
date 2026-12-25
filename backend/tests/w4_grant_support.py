"""Wave 4 grant acceptance through ASGI, with independent DB sessions per request."""

import asyncio
import os
import shutil

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from app.api.audits.service import audit_service
from app.api.sessions import routes
from app.api.sessions.service import InMemoryConnectionTokenStore, SqlAlchemySessionStore
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import current_user
from app.graphical.lease import GraphicalSessionLeaseService
from app.main import app
from app.models.audit import AuditEventModel
from app.models.workflow import JitGrantModel
from tests.test_real_services_integration import (
    BACKEND_ROOT,
    _create_test_database,
    _drop_test_database,
)
from tests.test_sessions import FakeConnectorScheduler, FakePolicyClient


class GrantFlow:
    def __init__(self, client, factory, ledger):
        self.client = client
        self.factory = factory
        self.ledger = ledger
        self.scheduler = FakeConnectorScheduler()
        self.leases = GraphicalSessionLeaseService(factory)
        self.actor = {}
        self.scope = {}

    def as_user(self, name, *permissions):
        self.actor = {"id": name, "username": name, "tenant_id": "t", "permissions": permissions}

    async def approve(self, limit=None, protocol="ssh", *, asset="asset-1", account="root", **options):
        self.scope = {"asset_id": asset, "account_id": account, "protocol": protocol}
        self.as_user("admin", "workflow:admin")
        policy = await self.client.post("workflows/approval-policies", headers={"reason": "set grant limits"}, json={
            "resource_selector": {"asset_id": asset, "account_id": account},
            "action_selector": "session.connect", "approver_subject_ids": ["reviewer"],
            "max_grant_ttl_seconds": 28800, **options,
            **({"approval_max_uses": limit} if limit is not None else {}),
        })
        assert policy.status_code == 201
        self.as_user("user", "sessions:connect")
        created = await self.client.post("workflows/requests", json={
            **self.scope, "reason": "Maintenance", "requested_ttl_seconds": 28800,
        })
        assert created.status_code == 201
        path = f"workflows/requests/{created.json()['id']}"
        assert (await self.client.post(path + "/submit")).status_code == 200
        self.as_user("reviewer", "workflow:approve")
        approved = await self.client.post(path + "/approve", json={
            "decision_reason": "Approved", "grant_ttl_seconds": 28800,
        })
        assert approved.status_code == 200
        self.scope["jit_grant_id"] = approved.json()["grant_id"]
        self.as_user("user", "sessions:connect")
        grant = await self.grant()
        assert (grant.max_uses, grant.used_count, grant.status) == (limit, 0, "active")
        assert len(await self.events("jit.grant.issued")) == 1

    async def grant(self):
        async with self.factory() as db:
            return await db.get(JitGrantModel, self.scope["jit_grant_id"])

    async def active(self, recent=False):
        response = await self.client.get("workflows/grants/active", params={"include_recent_inactive": recent})
        assert response.status_code == 200
        return response.json()["items"]

    async def events(self, kind):
        factory = self.factory if kind.startswith("session.graphical.") else self.ledger
        async with factory() as db:
            rows = await db.scalars(select(AuditEventModel).where(
                AuditEventModel.tenant_id == "t", AuditEventModel.event_type == kind,
            ).order_by(AuditEventModel.sequence_number))
            return [e for e in rows if e.event_metadata.get("jit_grant_id") == self.scope["jit_grant_id"]]

    async def token(self):
        response = await self.client.post("sessions/connection-token", json=self.scope)
        assert response.status_code == 201
        return response.json()["connection_token"]

    async def connect(self, token=None):
        return await self.client.post("sessions/", json={**self.scope, "connection_token": token or await self.token()})

    async def close(self, session_id):
        result = await self.client.post(f"sessions/{session_id}/close", json={})
        assert result.status_code == 200 and result.json()["status"] == "closed"


@pytest.fixture
async def flow(tmp_path, audit_schema_template, audit_db, monkeypatch):
    pg = os.environ.get("JANUSGATE_REAL_PG_URL")
    if os.environ.get("JANUSGATE_REQUIRE_REAL_SERVICES") == "1" and not pg:
        pytest.fail("Wave 4 requires JANUSGATE_REAL_PG_URL in CI")
    if pg:
        url, database = await _create_test_database(pg)
    else:
        path = tmp_path / "workflow.db"
        shutil.copyfile(audit_schema_template, path)
        url = f"sqlite+aiosqlite:///{path}"
    engine = create_async_engine(url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        if pg:
            config = Config()
            config.set_main_option("script_location", os.path.join(BACKEND_ROOT, "alembic"))
            with monkeypatch.context() as migration:
                migration.setattr(settings, "DATABASE_URL", url)
                await asyncio.to_thread(command.upgrade, config, "head")
            monkeypatch.setattr(audit_service, "_session_factory", factory)
            monkeypatch.setattr(audit_service, "_read_session_factory", factory)

        async def db():
            async with factory() as session:
                yield session

        async def allow(db, user):
            return FakePolicyClient()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1/",
        ) as client:
            flow = GrantFlow(client, factory, factory if pg else audit_db)
            app.dependency_overrides[get_db] = db
            app.dependency_overrides[get_read_db] = db
            app.dependency_overrides[current_user] = lambda: flow.actor
            app.dependency_overrides[routes.get_graphical_lease_service] = lambda: flow.leases
            monkeypatch.setattr(routes, "_tenant_policy_client", allow)
            monkeypatch.setattr(routes, "_endpoint_router", None)
            gateway = routes._session_gateway_service
            monkeypatch.setattr(gateway, "token_store", InMemoryConnectionTokenStore())
            monkeypatch.setattr(gateway, "connector_scheduler", flow.scheduler)
            monkeypatch.setattr(gateway, "session_store", SqlAlchemySessionStore(
                session_factory=factory, read_session_factory=factory,
            ))
            yield flow
    finally:
        await engine.dispose()
        if pg:
            await _drop_test_database(pg, database)
