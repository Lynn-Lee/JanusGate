"""B-7：POST /assets/test-connection 的租户边界回归。

跨租户/不存在/停用统一 404「资产不存在」，不发起探测、不泄露其他租户资产是否存在；
显式 address + allowlist 路径与 SSRF 语义保持不变。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.asset import Asset, Platform
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.asset import AssetService


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def clear_overrides() -> Any:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


async def _seed_assets(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(
            Asset(
                id=1,
                name="tenant-a-host",
                address="203.0.113.10",
                platform_id=1,
                port=22,
                tenant_id="tenant-a",
            )
        )
        session.add(
            Asset(
                id=2,
                name="tenant-b-host",
                address="203.0.113.20",
                platform_id=1,
                port=2222,
                tenant_id="tenant-b",
            )
        )
        session.add(
            Asset(
                id=3,
                name="tenant-a-disabled",
                address="203.0.113.30",
                platform_id=1,
                port=22,
                tenant_id="tenant-a",
                is_active=False,
            )
        )
        await session.commit()


def _install(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: str,
    permissions: list[str],
) -> None:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": tenant_id,
        "organization_id": None,
        "team_id": None,
        "project_id": None,
        "permissions": list(expand_legacy_admin_permissions(permissions)),
    }


@pytest.fixture
def probe_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    calls: list[tuple[str, int]] = []

    async def fake_test_connection(address: str, port: int, timeout: float = 5.0) -> dict[str, Any]:
        calls.append((address, port))
        return {"reachable": True, "error": ""}

    monkeypatch.setattr(AssetService, "test_connection", fake_test_connection)
    return calls


@pytest.mark.asyncio
async def test_same_tenant_asset_is_testable(
    session_factory: async_sessionmaker[AsyncSession], probe_calls: list[tuple[str, int]]
) -> None:
    await _seed_assets(session_factory)
    _install(session_factory, tenant_id="tenant-a", permissions=["assets:test"])
    with TestClient(app) as client:
        response = client.post("/api/v1/assets/test-connection", params={"asset_id": 1})
    assert response.status_code == 200
    assert response.json() == {"reachable": True, "error": ""}
    assert probe_calls == [("203.0.113.10", 22)]


@pytest.mark.asyncio
async def test_cross_tenant_asset_returns_404_without_probe(
    session_factory: async_sessionmaker[AsyncSession], probe_calls: list[tuple[str, int]]
) -> None:
    await _seed_assets(session_factory)
    _install(session_factory, tenant_id="tenant-a", permissions=["assets:test"])
    with TestClient(app) as client:
        response = client.post("/api/v1/assets/test-connection", params={"asset_id": 2})
    assert response.status_code == 404
    assert response.json()["detail"] == "资产不存在"
    assert probe_calls == []


@pytest.mark.asyncio
async def test_admin_stays_within_own_tenant(
    session_factory: async_sessionmaker[AsyncSession], probe_calls: list[tuple[str, int]]
) -> None:
    await _seed_assets(session_factory)
    _install(session_factory, tenant_id="tenant-a", permissions=["admin", "assets:test"])
    with TestClient(app) as client:
        cross = client.post("/api/v1/assets/test-connection", params={"asset_id": 2})
        own = client.post("/api/v1/assets/test-connection", params={"asset_id": 1})
    assert cross.status_code == 404
    assert cross.json()["detail"] == "资产不存在"
    assert own.status_code == 200
    assert probe_calls == [("203.0.113.10", 22)]


@pytest.mark.asyncio
async def test_inactive_and_missing_assets_return_404_without_probe(
    session_factory: async_sessionmaker[AsyncSession], probe_calls: list[tuple[str, int]]
) -> None:
    await _seed_assets(session_factory)
    _install(session_factory, tenant_id="tenant-a", permissions=["assets:test"])
    with TestClient(app) as client:
        inactive = client.post("/api/v1/assets/test-connection", params={"asset_id": 3})
        missing = client.post("/api/v1/assets/test-connection", params={"asset_id": 999})
    assert inactive.status_code == 404
    assert missing.status_code == 404
    assert inactive.json()["detail"] == missing.json()["detail"] == "资产不存在"
    assert probe_calls == []


@pytest.mark.asyncio
async def test_assets_test_permission_still_required(
    session_factory: async_sessionmaker[AsyncSession], probe_calls: list[tuple[str, int]]
) -> None:
    await _seed_assets(session_factory)
    _install(session_factory, tenant_id="tenant-a", permissions=["assets:read"])
    with TestClient(app) as client:
        response = client.post("/api/v1/assets/test-connection", params={"asset_id": 1})
    assert response.status_code == 403
    assert probe_calls == []


@pytest.mark.asyncio
async def test_explicit_address_allowlist_path_unchanged(
    session_factory: async_sessionmaker[AsyncSession],
    probe_calls: list[tuple[str, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_assets(session_factory)
    _install(session_factory, tenant_id="tenant-a", permissions=["assets:test"])
    monkeypatch.setattr(settings, "ASSET_TEST_CONNECTION_ALLOWLIST", ["203.0.113.99"])
    with TestClient(app) as client:
        allowed = client.post(
            "/api/v1/assets/test-connection", params={"address": "203.0.113.99", "port": 2222}
        )
        denied = client.post(
            "/api/v1/assets/test-connection", params={"address": "127.0.0.1", "port": 22}
        )
    assert allowed.status_code == 200
    assert allowed.json() == {"reachable": True, "error": ""}
    assert denied.status_code == 400
    assert denied.json()["detail"] == "连接测试目标必须是已登记资产或显式 allowlist"
    assert probe_calls == [("203.0.113.99", 2222)]