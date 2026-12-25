"""#t76 LDAP 登录接线测试：只绑定已有本地用户，不自动 provisioning。"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import auth as auth_api
from app.core.config import settings
from app.core.database import Base, get_db
from app.core.deps import get_redis
from app.core.security import hash_password
from app.main import app
from app.models.user import User
from app.services.ldap_auth import ExternalIdentity
from tests.memory_redis import MemoryRedis


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


class FakeLdapAuthenticator:
    def __init__(self, identity: ExternalIdentity | None) -> None:
        self.identity = identity
        self.calls: list[tuple[str, str]] = []

    async def authenticate_async(self, username: str, password: str) -> ExternalIdentity | None:
        self.calls.append((username, password))
        return self.identity


async def seed_existing_user(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(
            User(
                id=1,
                username="alice",
                email="alice@example.test",
                tenant_id="tenant-a",
                password_hash=hash_password("local-password"),
                is_active=True,
                auth_type="ldap",
            )
        )
        await session.commit()


def install_db(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db


@pytest.mark.asyncio
async def test_login_falls_back_to_ldap_and_binds_existing_tenant_user(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_db(session_factory)
    await seed_existing_user(session_factory)
    fake = FakeLdapAuthenticator(
        ExternalIdentity(username="alice", email="alice@example.test", display_name="Alice")
    )
    monkeypatch.setattr(settings, "LDAP_ENABLED", True)
    monkeypatch.setattr(settings, "LDAP_TENANT_ID", "tenant-a")
    monkeypatch.setattr(auth_api, "ldap_authenticator", fake)
    app.dependency_overrides[get_redis] = lambda: MemoryRedis()

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/login",
            json={"tenant_id": "tenant-a", "username": "alice", "password": "ldap-password"},
        )

    assert response.status_code == 200, response.text
    assert response.json()["access_token"]
    assert fake.calls == [("alice", "ldap-password")]


@pytest.mark.asyncio
async def test_ldap_login_does_not_auto_create_unknown_user(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_db(session_factory)
    fake = FakeLdapAuthenticator(
        ExternalIdentity(username="new-user", email="new@example.test", display_name="New User")
    )
    monkeypatch.setattr(settings, "LDAP_ENABLED", True)
    monkeypatch.setattr(settings, "LDAP_TENANT_ID", "tenant-a")
    monkeypatch.setattr(auth_api, "ldap_authenticator", fake)
    app.dependency_overrides[get_redis] = lambda: MemoryRedis()

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/login",
            json={"tenant_id": "tenant-a", "username": "new-user", "password": "ldap-password"},
        )

    assert response.status_code == 401
