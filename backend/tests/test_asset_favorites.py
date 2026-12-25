"""资产收藏：幂等、授权过滤、跨租户 404，以及收藏不授予访问权。"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.asset import Asset
from app.models.asset_favorite import AssetFavorite
from app.models.asset_tree import ASSET_RESOURCE, CONNECT_ACTION, AssetPermissionModel
from app.services.asset import AssetService


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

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


def install_user(
    *,
    tenant_id: str,
    user_id: str = "user-1",
    permissions: list[str] | None = None,
    group_ids: tuple[str, ...] = (),
) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": user_id,
        "username": user_id,
        "tenant_id": tenant_id,
        "organization_id": None,
        "team_id": None,
        "project_id": None,
        "permissions": permissions if permissions is not None else ["assets:read", "assets:write"],
        "group_ids": group_ids,
    }


async def seed_asset(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    asset_id: int,
    tenant_id: str,
    name: str,
) -> None:
    async with session_factory() as session:
        session.add(
            Asset(
                id=asset_id,
                name=name,
                address=f"10.0.0.{asset_id}",
                tenant_id=tenant_id,
                platform_id=1,
            )
        )
        await session.commit()


async def seed_permission(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    permission_id: str,
    tenant_id: str,
    subject_id: str,
    asset_id: int,
    subject_type: str = "user",
) -> None:
    async with session_factory() as session:
        session.add(
            AssetPermissionModel(
                id=permission_id,
                tenant_id=tenant_id,
                subject_id=subject_id,
                subject_type=subject_type,
                resource_type=ASSET_RESOURCE,
                resource_id=str(asset_id),
                account_id="",
                protocol="",
                action=CONNECT_ACTION,
            )
        )
        await session.commit()


async def favorite_count(
    session_factory: async_sessionmaker[AsyncSession], *, asset_id: int | None = None
) -> int:
    async with session_factory() as session:
        statement = select(func.count()).select_from(AssetFavorite)
        if asset_id is not None:
            statement = statement.where(AssetFavorite.asset_id == asset_id)
        return int(await session.scalar(statement) or 0)


async def permission_count(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        return int(await session.scalar(select(func.count()).select_from(AssetPermissionModel)) or 0)


@pytest.mark.asyncio
async def test_favorite_put_and_delete_are_idempotent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_asset(session_factory, asset_id=10, tenant_id="tenant-a", name="kept")
    await seed_asset(session_factory, asset_id=11, tenant_id="tenant-a", name="plain")
    await seed_permission(
        session_factory, permission_id="ap-10", tenant_id="tenant-a", subject_id="user-1", asset_id=10
    )
    await seed_permission(
        session_factory, permission_id="ap-11", tenant_id="tenant-a", subject_id="user-1", asset_id=11
    )

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", user_id="user-1")
        first = client.put("/api/v1/assets/10/favorite")
        second = client.put("/api/v1/assets/10/favorite")
        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json() == {"is_favorite": True}
        assert second.json() == {"is_favorite": True}
        assert await favorite_count(session_factory, asset_id=10) == 1

        listed = client.get("/api/v1/assets/")
        flags = {item["name"]: item["is_favorite"] for item in listed.json()}
        assert flags == {"kept": True, "plain": False}

        only = client.get("/api/v1/assets/", params={"favorite": True})
        assert [item["name"] for item in only.json()] == ["kept"]
        assert only.json()[0]["is_favorite"] is True

        narrowed = client.get("/api/v1/assets/", params={"favorite": True, "skip": 1, "limit": 10})
        assert narrowed.json() == []

        cleared = client.delete("/api/v1/assets/10/favorite")
        again = client.delete("/api/v1/assets/10/favorite")
        assert cleared.status_code == 200
        assert again.status_code == 200
        assert cleared.json() == {"is_favorite": False}
        assert again.json() == {"is_favorite": False}
        assert await favorite_count(session_factory, asset_id=10) == 0
        after = client.get("/api/v1/assets/", params={"favorite": True})
        assert after.json() == []


@pytest.mark.asyncio
async def test_favorite_does_not_grant_access(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_asset(session_factory, asset_id=10, tenant_id="tenant-a", name="locked")
    before = await permission_count(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", user_id="user-1")
        denied = client.put("/api/v1/assets/10/favorite")
        missing = client.delete("/api/v1/assets/10/favorite")
        hidden = client.get("/api/v1/assets/10")
        listed = client.get("/api/v1/assets/", params={"favorite": True})
        session = client.post(
            "/api/v1/sessions/",
            json={
                "asset_id": "10",
                "account_id": "root",
                "protocol": "ssh",
                "connection_token": "token-1",
            },
        )

    assert denied.status_code == 404
    assert missing.status_code == 404
    assert hidden.status_code == 404
    for response in (denied, missing, hidden, session):
        assert response.json()["message"] == "资产不存在"
        assert "没有权限" not in str(response.json())
    assert listed.status_code == 200
    assert listed.json() == []
    assert await favorite_count(session_factory) == 0
    assert await permission_count(session_factory) == before

    async with session_factory() as db:
        db.add(
            AssetFavorite(tenant_id="tenant-a", user_id="user-1", asset_id=10)
        )
        await db.commit()

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", user_id="user-1")
        still_hidden = client.get("/api/v1/assets/")
        still_missing = client.get("/api/v1/assets/10")
        still_session = client.post(
            "/api/v1/sessions/",
            json={
                "asset_id": "10",
                "account_id": "root",
                "protocol": "ssh",
                "connection_token": "token-1",
            },
        )

    assert still_hidden.json() == []
    assert still_missing.status_code == 404
    assert still_session.status_code == 404
    assert still_session.json()["message"] == "资产不存在"
    assert await permission_count(session_factory) == before
    assert await favorite_count(session_factory, asset_id=10) == 1


@pytest.mark.asyncio
async def test_favorite_stays_invisible_to_other_users_and_tenants(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_asset(session_factory, asset_id=10, tenant_id="tenant-a", name="shared")
    await seed_asset(session_factory, asset_id=20, tenant_id="tenant-b", name="other-tenant")
    await seed_permission(
        session_factory, permission_id="ap-a1", tenant_id="tenant-a", subject_id="user-1", asset_id=10
    )
    await seed_permission(
        session_factory, permission_id="ap-a2", tenant_id="tenant-a", subject_id="user-2", asset_id=10
    )
    await seed_permission(
        session_factory, permission_id="ap-b", tenant_id="tenant-b", subject_id="user-b", asset_id=20
    )

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", user_id="user-1")
        assert client.put("/api/v1/assets/10/favorite").status_code == 200

        install_user(tenant_id="tenant-a", user_id="user-2")
        peer = client.get("/api/v1/assets/")
        peer_only = client.get("/api/v1/assets/", params={"favorite": True})
        assert peer.status_code == 200
        assert peer.json()[0]["name"] == "shared"
        assert peer.json()[0]["is_favorite"] is False
        assert peer_only.json() == []

        install_user(tenant_id="tenant-b", user_id="user-b")
        cross_put = client.put("/api/v1/assets/10/favorite")
        cross_get = client.get("/api/v1/assets/10")
        cross_list = client.get("/api/v1/assets/", params={"favorite": True})
        own = client.get("/api/v1/assets/")
        assert cross_put.status_code == 404
        assert cross_get.status_code == 404
        assert cross_put.json()["message"] == "资产不存在"
        assert cross_get.json()["message"] == "资产不存在"
        assert cross_list.json() == []
        assert [item["id"] for item in own.json()] == [20]
        assert await favorite_count(session_factory, asset_id=10) == 1


@pytest.mark.asyncio
async def test_revoked_permission_hides_favorite_without_deleting_the_row(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_asset(session_factory, asset_id=10, tenant_id="tenant-a", name="revoked")
    await seed_permission(
        session_factory, permission_id="ap-10", tenant_id="tenant-a", subject_id="user-1", asset_id=10
    )

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", user_id="user-1")
        assert client.put("/api/v1/assets/10/favorite").status_code == 200

    async with session_factory() as session:
        permission = await session.get(AssetPermissionModel, "ap-10")
        assert permission is not None
        await session.delete(permission)
        await session.commit()

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", user_id="user-1")
        listed = client.get("/api/v1/assets/", params={"favorite": True})
        detail = client.get("/api/v1/assets/10")
        session_response = client.post(
            "/api/v1/sessions/",
            json={
                "asset_id": "10",
                "account_id": "root",
                "protocol": "ssh",
                "connection_token": "token-1",
            },
        )

    assert listed.json() == []
    assert detail.status_code == 404
    assert session_response.status_code == 404
    assert session_response.json()["message"] == "资产不存在"
    assert await favorite_count(session_factory, asset_id=10) == 1


@pytest.mark.asyncio
async def test_deleting_asset_cascades_favorites(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_asset(session_factory, asset_id=10, tenant_id="tenant-a", name="gone")
    await seed_permission(
        session_factory, permission_id="ap-10", tenant_id="tenant-a", subject_id="user-1", asset_id=10
    )
    async with session_factory() as session:
        session.add(AssetFavorite(tenant_id="tenant-a", user_id="user-1", asset_id=10))
        session.add(AssetFavorite(tenant_id="tenant-a", user_id="user-2", asset_id=10))
        await session.commit()

    async with session_factory() as session:
        assert await AssetService.delete_asset(session, 10) is True

    assert await favorite_count(session_factory, asset_id=10) == 0


@pytest.mark.asyncio
async def test_group_connect_permission_can_favorite(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_asset(session_factory, asset_id=10, tenant_id="tenant-a", name="grouped")
    await seed_permission(
        session_factory,
        permission_id="ap-ops",
        tenant_id="tenant-a",
        subject_id="ops",
        asset_id=10,
        subject_type="user_group",
    )

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", user_id="user-9", group_ids=("ops",))
        created = client.put("/api/v1/assets/10/favorite")
        listed = client.get("/api/v1/assets/", params={"favorite": True})
        install_user(tenant_id="tenant-a", user_id="user-8")
        blocked = client.put("/api/v1/assets/10/favorite")

    assert created.status_code == 200
    assert [item["name"] for item in listed.json()] == ["grouped"]
    assert blocked.status_code == 404
    assert await permission_count(session_factory) == 1


def test_favorite_routes_require_assets_read() -> None:
    async def unused_db() -> AsyncGenerator[object, None]:
        yield object()

    app.dependency_overrides[get_db] = unused_db
    app.dependency_overrides[get_read_db] = unused_db
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "tenant-a",
        "permissions": [],
    }

    with TestClient(app) as client:
        put_response = client.put("/api/v1/assets/10/favorite")
        delete_response = client.delete("/api/v1/assets/10/favorite")

    assert put_response.status_code == 403
    assert delete_response.status_code == 403


async def test_large_asset_sql_page_and_filters(session_factory):
    from app.models.asset import Platform
    from app.models.asset_tree import NodeModel
    from app.models.governance import ResourceLabel, ResourceLabelBinding

    async with session_factory.begin() as db:
        db.add(Platform(id=1, name="host", protocols='["ssh"]'))
        db.add_all([
            NodeModel(id="root", tenant_id="t", name="root"),
            NodeModel(id="parent", tenant_id="t", parent_id="root", name="parent"),
            NodeModel(id="child", tenant_id="t", parent_id="parent", name="child",
                      ancestor_ids_json='["root", "parent"]'),
            AssetPermissionModel(id="group", tenant_id="t", subject_type="user_group",
                                 subject_id="g", resource_type="node", resource_id="parent"),
            AssetPermissionModel(id="duplicate", tenant_id="t", subject_id="user-1",
                                 resource_type="asset", resource_id="501"),
            ResourceLabel(id=1, tenant_id="t", name="prod"),
        ])
        db.add_all([Asset(id=i, name=f"server-{i:03}", address=f"host-{i}", tenant_id="t",
                            node_id="child" if i <= 510 else "root", platform_id=1)
                    for i in range(1, 521)])
        await db.flush()
        db.add(ResourceLabelBinding(tenant_id="t", resource_id="501", label_id=1))
        db.add_all([AssetFavorite(tenant_id="t", asset_id=i, user_id="user-1")
                    for i in range(1, 21)])

    statements = []

    @event.listens_for(session_factory.kw["bind"].sync_engine, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, many):
        statements.append(" ".join(statement.lower().split()))

    install_db(session_factory)
    install_user(tenant_id="t", group_ids=("g",))
    try:
        with TestClient(app) as client:
            def page(params):
                response = client.get("/api/v1/assets/?limit=8&" + params)
                assert response.status_code == 200
                return response.json()

            assert client.get("/api/v1/assets/node-counts").json() == {"child": 510}
            assert page("offset=0&subtree=parent")["total"] == 510
            data = page("offset=500&protocol=ssh&node_id=child")
            assert data["total"] == 510 and len(data["items"]) == 8
            assert data["items"][0]["id"] == 501
            assert page("offset=0&q=host-501&label_id=1")["total"] == 1
            assert page("offset=0&protocol=vnc")["total"] == 0
            assert page("offset=0&favorite=true")["total"] == 20
            assert page("offset=800")["total"] == 510
            assert page("offset=0&ids=501&ids=511")["total"] == 1
            reads = [s for s in statements if " from assets " in s and "count(" not in s]
            assert reads and all("limit" in s and "offset" in s and "asset_permissions" in s
                                 for s in reads)
    finally:
        app.dependency_overrides.clear()
