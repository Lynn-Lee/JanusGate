"""E-5c 更多资源类型标签：asset/account/session 绑定替换、租户/作用域隔离、权限与兼容。

sqlite 内存库 + TestClient，口径对齐 test_platform_governance_t79.py。
覆盖：三类绑定替换/幂等/去重/空集合清空/混合类型互不影响、列表统一 bindings 与资产视图兼容、
未知类型 400、非法 ID 400、跨租户/不存在/越界作用域 404 不泄露、权限 403 与受限角色不扩权、
删除标签清理全部类型绑定、旧 /labels/{id}/assets 契约兼容。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.account import Account
from app.models.asset import Asset, Platform
from app.models.governance import ResourceLabelBinding
from app.models.session import SessionModel
from app.rbac.permissions import expand_legacy_admin_permissions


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


def install_user(
    *,
    tenant_id: str,
    permissions: list[str],
    user_id: str = "1",
    username: str = "alice",
    organization_id: str | None = None,
) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": user_id,
        "username": username,
        "tenant_id": tenant_id,
        "organization_id": organization_id,
        "team_id": None,
        "project_id": None,
        "permissions": list(expand_legacy_admin_permissions(permissions)),
    }


async def seed_resources(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1, name="prod-a", address="203.0.113.10", platform_id=1, tenant_id="tenant-a"))
        session.add(Asset(id=2, name="prod-b", address="203.0.113.20", platform_id=1, tenant_id="tenant-b"))
        session.add(
            Account(id=11, tenant_id="tenant-a", asset_id=1, username="root", protocol="ssh",
                    secret_id="s-11", organization_id="org-1")
        )
        session.add(
            Account(id=12, tenant_id="tenant-a", asset_id=1, username="ops", protocol="ssh",
                    secret_id="s-12", organization_id="org-2")
        )
        session.add(
            Account(id=13, tenant_id="tenant-b", asset_id=2, username="root", protocol="ssh",
                    secret_id="s-13", organization_id="org-1")
        )
        session.add(SessionModel(id="sess-a1", subject_id="1", tenant_id="tenant-a", asset_id="1",
                                 account_id="11", protocol="ssh", status="active"))
        session.add(SessionModel(id="sess-a2", subject_id="1", tenant_id="tenant-a", asset_id="1",
                                 account_id="11", protocol="ssh", status="closed"))
        session.add(SessionModel(id="sess-b1", subject_id="2", tenant_id="tenant-b", asset_id="2",
                                 account_id="13", protocol="ssh", status="active"))
        await session.commit()


@pytest.fixture(autouse=True)
def clear_overrides() -> None:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def _create_label(client: TestClient, name: str = "prod") -> int:
    created = client.post("/api/v1/governance/labels/", json={"name": name, "color": "#112233"})
    assert created.status_code == 201
    return int(created.json()["id"])


def _bind(client: TestClient, label_id: int, resource_type: str, ids: list[str]):
    return client.put(
        f"/api/v1/governance/labels/{label_id}/bindings/{resource_type}",
        json={"resource_ids": ids},
    )


@pytest.mark.asyncio
async def test_three_type_binding_replace_idempotent_dedupe_and_empty(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_resources(session_factory)
    install_user(tenant_id="tenant-a", permissions=["assets:read", "assets:write"])

    with TestClient(app) as client:
        label_id = _create_label(client)
        # account 绑定：去重 + 排序 + 幂等。
        first = _bind(client, label_id, "account", ["11", "11"])
        assert first.status_code == 200
        body = first.json()
        assert body["asset_ids"] == []
        assert body["bindings"] == [{"resource_type": "account", "resource_id": "11"}]
        again = _bind(client, label_id, "account", ["11"])
        assert again.json()["bindings"] == body["bindings"]

        # session 绑定：字符串 ID，混合类型互不影响。
        sess = _bind(client, label_id, "session", ["sess-a2", "sess-a1", "sess-a1"])
        assert sess.status_code == 200
        assert sess.json()["bindings"] == [
            {"resource_type": "account", "resource_id": "11"},
            {"resource_type": "session", "resource_id": "sess-a1"},
            {"resource_type": "session", "resource_id": "sess-a2"},
        ]

        # asset 绑定经通用接口，与 account/session 并存。
        asset = _bind(client, label_id, "asset", ["1"])
        assert asset.status_code == 200
        assert asset.json()["asset_ids"] == [1]
        assert {b["resource_type"] for b in asset.json()["bindings"]} == {"asset", "account", "session"}

        # 按类型替换：只清 session，不动 account/asset。
        replaced = _bind(client, label_id, "session", ["sess-a2"])
        assert replaced.json()["bindings"] == [
            {"resource_type": "account", "resource_id": "11"},
            {"resource_type": "asset", "resource_id": "1"},
            {"resource_type": "session", "resource_id": "sess-a2"},
        ]

        # 空集合清空该类型，其余保留。
        cleared = _bind(client, label_id, "account", [])
        assert cleared.status_code == 200
        assert cleared.json()["bindings"] == [
            {"resource_type": "asset", "resource_id": "1"},
            {"resource_type": "session", "resource_id": "sess-a2"},
        ]


@pytest.mark.asyncio
async def test_list_response_bindings_and_asset_view_compat(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_resources(session_factory)
    install_user(tenant_id="tenant-a", permissions=["assets:read", "assets:write"])

    with TestClient(app) as client:
        label_id = _create_label(client)
        _bind(client, label_id, "asset", ["1"])
        _bind(client, label_id, "account", ["11"])
        _bind(client, label_id, "session", ["sess-a1"])

        listed = client.get("/api/v1/governance/labels/")
        assert listed.status_code == 200
        item = listed.json()["items"][0]
        # 旧资产视图字段含义不变。
        assert item["asset_ids"] == [1]
        assert item["bindings"] == [
            {"resource_type": "account", "resource_id": "11"},
            {"resource_type": "asset", "resource_id": "1"},
            {"resource_type": "session", "resource_id": "sess-a1"},
        ]


@pytest.mark.asyncio
async def test_unknown_resource_type_400_stable_code(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_resources(session_factory)
    install_user(tenant_id="tenant-a", permissions=["assets:read", "assets:write"])

    with TestClient(app) as client:
        label_id = _create_label(client)
        for bad_type in ("user", "zone", "Asset"):
            resp = _bind(client, label_id, bad_type, ["1"])
            assert resp.status_code == 400, bad_type
            assert resp.json()["detail"] == "LABEL_RESOURCE_TYPE_UNSUPPORTED"


@pytest.mark.asyncio
async def test_invalid_resource_id_400_stable_code(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_resources(session_factory)
    install_user(tenant_id="tenant-a", permissions=["assets:read", "assets:write"])

    with TestClient(app) as client:
        label_id = _create_label(client)
        for bad in (["abc"], [""], ["  "], ["-1"], ["1.5"]):
            resp = _bind(client, label_id, "asset", bad)
            assert resp.status_code == 400, bad
            assert resp.json()["detail"] == "LABEL_RESOURCE_ID_INVALID"
        for bad in ([""], ["   "]):
            resp = _bind(client, label_id, "session", bad)
            assert resp.status_code == 400, bad
            assert resp.json()["detail"] == "LABEL_RESOURCE_ID_INVALID"


@pytest.mark.asyncio
async def test_cross_tenant_and_missing_404_no_existence_leak(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_resources(session_factory)
    install_user(tenant_id="tenant-a", permissions=["assets:read", "assets:write"])

    with TestClient(app) as client:
        label_id = _create_label(client)
        # 跨租户资源与不存在资源同码，不泄露存在性。
        cases = [
            ("asset", ["2"], "ASSET_NOT_FOUND"),
            ("asset", ["999"], "ASSET_NOT_FOUND"),
            ("account", ["13"], "ACCOUNT_NOT_FOUND"),
            ("account", ["999"], "ACCOUNT_NOT_FOUND"),
            ("session", ["sess-b1"], "SESSION_NOT_FOUND"),
            ("session", ["nope"], "SESSION_NOT_FOUND"),
        ]
        for resource_type, ids, code in cases:
            resp = _bind(client, label_id, resource_type, ids)
            assert resp.status_code == 404, (resource_type, ids)
            assert resp.json()["detail"] == code
        # 混合合法 + 越界：整体 404，不落库部分绑定。
        mixed = _bind(client, label_id, "account", ["11", "13"])
        assert mixed.status_code == 404
        listed = client.get("/api/v1/governance/labels/")
        assert listed.json()["items"][0]["bindings"] == []


@pytest.mark.asyncio
async def test_account_org_scope_out_of_scope_404(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_resources(session_factory)
    # 组织作用域调用者（无 scope:tenant-wide）：仅 org-1 账号可见。
    install_user(
        tenant_id="tenant-a",
        permissions=["assets:read", "assets:write"],
        organization_id="org-1",
    )

    with TestClient(app) as client:
        label_id = _create_label(client)
        visible = _bind(client, label_id, "account", ["11"])
        assert visible.status_code == 200
        out_of_scope = _bind(client, label_id, "account", ["12"])
        assert out_of_scope.status_code == 404
        assert out_of_scope.json()["detail"] == "ACCOUNT_NOT_FOUND"


@pytest.mark.asyncio
async def test_permissions_403_and_restricted_role_no_escalation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_resources(session_factory)
    install_user(tenant_id="tenant-a", permissions=["assets:read", "assets:write"])
    with TestClient(app) as client:
        label_id = _create_label(client)

    # 无 assets:read/write：列表与绑定均 403。
    install_user(tenant_id="tenant-a", permissions=[], user_id="9")
    with TestClient(app) as client:
        assert client.get("/api/v1/governance/labels/").status_code == 403
        assert _bind(client, label_id, "account", ["11"]).status_code == 403

    # 只读角色：可列表，不可绑定（不扩权）。
    install_user(tenant_id="tenant-a", permissions=["assets:read"], user_id="8")
    with TestClient(app) as client:
        assert client.get("/api/v1/governance/labels/").status_code == 200
        assert _bind(client, label_id, "session", ["sess-a1"]).status_code == 403


@pytest.mark.asyncio
async def test_delete_label_clears_all_type_bindings(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_resources(session_factory)
    install_user(tenant_id="tenant-a", permissions=["assets:read", "assets:write"])

    with TestClient(app) as client:
        label_id = _create_label(client)
        _bind(client, label_id, "asset", ["1"])
        _bind(client, label_id, "account", ["11"])
        _bind(client, label_id, "session", ["sess-a1"])
        deleted = client.delete(f"/api/v1/governance/labels/{label_id}", headers={"reason": "retire label"})
        assert deleted.status_code == 204

    async with session_factory() as session:
        remaining = (
            await session.execute(
                select(ResourceLabelBinding).where(ResourceLabelBinding.label_id == label_id)
            )
        ).scalars().all()
        assert remaining == []


@pytest.mark.asyncio
async def test_legacy_asset_endpoint_contract_unchanged(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_resources(session_factory)
    install_user(tenant_id="tenant-a", permissions=["assets:read", "assets:write"])

    with TestClient(app) as client:
        label_id = _create_label(client)
        bound = client.put(
            f"/api/v1/governance/labels/{label_id}/assets", json={"asset_ids": [1]}
        )
        assert bound.status_code == 200
        assert bound.json()["asset_ids"] == [1]
        # 旧接口也回填统一 bindings（资产视图兼容）。
        assert bound.json()["bindings"] == [{"resource_type": "asset", "resource_id": "1"}]
        denied = client.put(
            f"/api/v1/governance/labels/{label_id}/assets", json={"asset_ids": [2]}
        )
        assert denied.status_code == 404
        assert denied.json()["detail"] == "ASSET_NOT_FOUND"
        # 旧接口替换只动 asset，不影响其它类型。
        _bind(client, label_id, "account", ["11"])
        cleared = client.put(
            f"/api/v1/governance/labels/{label_id}/assets", json={"asset_ids": []}
        )
        assert cleared.json()["asset_ids"] == []
        assert cleared.json()["bindings"] == [{"resource_type": "account", "resource_id": "11"}]


@pytest.mark.asyncio
async def test_tenant_isolation_list_and_cross_tenant_label_404(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_resources(session_factory)
    install_user(tenant_id="tenant-a", permissions=["assets:read", "assets:write"])
    with TestClient(app) as client:
        label_id = _create_label(client)
        _bind(client, label_id, "session", ["sess-a1"])

    install_user(tenant_id="tenant-b", permissions=["assets:read", "assets:write"], user_id="2")
    with TestClient(app) as client:
        assert client.get("/api/v1/governance/labels/").json()["total"] == 0
        hidden = _bind(client, label_id, "session", ["sess-b1"])
        assert hidden.status_code == 404
        assert hidden.json()["detail"] == "LABEL_NOT_FOUND"
