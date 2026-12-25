"""#t76 RADIUS 登录：只绑定已有用户，设置接口不回显共享密钥。"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import auth as auth_api
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.core.security import hash_password
from app.main import app
from app.models.user import User
from app.rbac.permissions import expand_legacy_admin_permissions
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


class FakeRadius:
    def __init__(self, accepted: bool = True) -> None:
        self.accepted = accepted
        self.calls: list[str] = []

    async def authenticate(self, **kwargs: object) -> bool:
        self.calls.append(str(kwargs["username"]))
        assert kwargs["password"] == "radius-password"
        assert kwargs["shared_secret"] == "radius-secret"
        return self.accepted


def install_db(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db


async def seed_user(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(
            User(
                id=1,
                username="alice",
                email="alice@example.test",
                tenant_id="tenant-a",
                password_hash=hash_password("local-password"),
                is_active=True,
            )
        )
        await session.commit()


@pytest.mark.asyncio
async def test_radius_login_binds_existing_user_without_provisioning(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_db(session_factory)
    await seed_user(session_factory)
    fake = FakeRadius(accepted=True)
    monkeypatch.setattr(auth_api, "radius_authenticator", fake)
    app.dependency_overrides[current_user] = lambda: {
        "id": "1",
        "username": "admin",
        "tenant_id": "tenant-a",
        "permissions": list(expand_legacy_admin_permissions(["admin"])),
    }
    app.dependency_overrides[get_redis] = lambda: MemoryRedis()

    with TestClient(app) as client:
        saved = client.put(
            "/api/v1/auth/radius/settings",
            json={
                "enabled": True,
                "host": "radius.example.test",
                "port": 1812,
                "timeout_seconds": 5,
                "nas_identifier": "janusgate",
                "shared_secret": "radius-secret",
            },
        )
        listed = client.get("/api/v1/auth/radius/settings")
        missing = client.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "bob", "password": "radius-password"})
        accepted = client.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": "radius-password"})

    app.dependency_overrides.clear()
    assert saved.status_code == 200
    assert "radius-secret" not in saved.text
    assert saved.json()["secret_configured"] is True
    assert listed.json()["secret_configured"] is True
    assert "shared_secret" not in listed.json()
    assert missing.status_code == 401
    assert accepted.status_code == 200
    assert accepted.json()["access_token"]
    assert fake.calls == ["alice"]


@pytest.mark.asyncio
async def test_radius_reject_stays_generic_unauthorized(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_db(session_factory)
    await seed_user(session_factory)
    monkeypatch.setattr(auth_api, "radius_authenticator", FakeRadius(accepted=False))
    app.dependency_overrides[get_redis] = lambda: MemoryRedis()
    app.dependency_overrides[current_user] = lambda: {
        "id": "1",
        "username": "admin",
        "tenant_id": "tenant-a",
        "permissions": list(expand_legacy_admin_permissions(["admin"])),
    }
    with TestClient(app) as client:
        client.put(
            "/api/v1/auth/radius/settings",
            json={"enabled": True, "host": "radius.example.test", "shared_secret": "radius-secret"},
        )
        response = client.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": "radius-password"})
    app.dependency_overrides.clear()
    assert response.status_code == 401
    assert response.json()["detail"] == "用户名或密码错误"
    assert "RADIUS" not in response.text
