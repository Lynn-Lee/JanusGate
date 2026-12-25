"""Wave 2A contracts against a disposable SQL database and the real audit ledger."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db, get_read_db
from app.core.deps import current_user
from app.core.security import verify_password
from app.main import app
from app.models.account import Account
from app.models.asset import Asset, Platform
from app.models.asset_tree import AssetPermissionModel
from app.models.audit import AuditEventModel
from app.models.governance import ResourceLabel, ResourceLabelBinding
from app.models.user import User

USERS = "/api/v1/admin/users/"
ASSETS = "/api/v1/admin/assets/"
PLATFORMS = "/api/v1/assets/platforms"
NEW = {"username": "alice", "email": "a@example.org", "password": "Unique-9876!"}


@pytest.fixture
def actor():
    return {
        "id": 10,
        "tenant_id": "north",
        "username": "operator",
        "permissions": ["users:manage", "assets:write", "assets:read"],
    }


@pytest.fixture
async def client(actor, audit_db):
    async def db() -> AsyncIterator[AsyncSession]:
        async with audit_db() as session:
            yield session

    app.dependency_overrides.update({get_db: db, get_read_db: db, current_user: lambda: actor})
    async with AsyncClient(headers={"reason": "approved maintenance"}, transport=ASGITransport(app=app), base_url="http://test") as api:
        yield api


async def actions(factory):
    async with factory() as db:
        events = (await db.scalars(select(AuditEventModel))).all()
        assert all("Unique-" not in str(e.event_metadata) + e.message for e in events)
        return {e.action for e in events}


async def test_write_permissions(client, actor):
    actor["permissions"] = ["assets:read"]
    for method, path, data in [
        ("POST", USERS, NEW),
        ("PATCH", USERS + "1", {"is_active": False}),
        ("DELETE", USERS + "1", None),
        ("POST", USERS + "1/reset-password", {"new_password": NEW["password"]}),
        ("POST", USERS + "1/mfa/reset", None),
        ("GET", ASSETS, None),
        ("GET", ASSETS + "1", None),
        ("PATCH", PLATFORMS + "/1", {"name": "a"}),
        ("DELETE", PLATFORMS + "/1", None),
    ]:
        assert (await client.request(method, path, json=data)).status_code == 403, path


async def test_local_users(client, audit_db):
    assert (await client.post(USERS, json={**NEW, "password": "weak"})).status_code == 400
    assert (await client.post(USERS, json={**NEW, "is_superuser": True})).status_code == 422
    invalid = await client.post(USERS, json={"password": [NEW["password"]]})
    assert invalid.status_code == 422 and NEW["password"] not in invalid.text
    created = await client.post(USERS, json=NEW)
    assert created.is_success and "password" not in created.text
    uid = created.json()["id"]
    path = USERS + str(uid)
    assert (await client.post(USERS, json=NEW)).status_code == 409
    assert (await client.post(USERS, json={**NEW, "email": ""})).json()[
        "detail"
    ] == "USERNAME_EXISTS"
    duplicate = await client.post(USERS, json={**NEW, "username": "bob", "email": "A@example.org"})
    assert duplicate.status_code == 409 and duplicate.json()["detail"] == "EMAIL_EXISTS"
    updated = (await client.patch(path, json={"display_name": "Alice", "is_active": False})).json()
    assert updated["display_name"] == "Alice" and not updated["is_active"]
    assert (await client.get(USERS + "?auth_type=local&is_active=false&q=Alice")).json()[
        "total"
    ] == 1
    assert (await client.patch(path, json={"is_active": True})).json()["is_active"]
    async with audit_db() as db:
        user = await db.get(User, uid)
        assert user.tenant_id == "north" and verify_password(NEW["password"], user.password_hash)
        user.totp_secret = "enrollment"
        user.totp_enabled = user.sms_mfa_enabled = user.email_mfa_enabled = True
        user.security_key_mfa_enabled = True
        await db.commit()
    reset = path + "/reset-password"
    assert (await client.patch(path, json={"email": "other@example.org"})).status_code == 400
    assert (await client.post(reset, json={"new_password": NEW["password"]})).status_code == 400
    assert (await client.post(reset, json={"new_password": "Unique-5432!"})).is_success
    assert (await client.post(path + "/mfa/reset")).is_success
    async with audit_db() as db:
        user = await db.get(User, uid)
        assert not any(
            [user.totp_secret, user.totp_enabled, user.sms_mfa_enabled, user.email_mfa_enabled]
        )
        assert user.security_key_mfa_enabled and user.sessions_revoked_at
        assert verify_password("Unique-5432!", user.password_hash)
    assert (await client.delete(path)).is_success
    assert (await client.get(USERS)).json()["total"] == 0
    async with audit_db() as db:
        deleted = await db.scalar(select(AuditEventModel).where(AuditEventModel.action == "user.delete"))
        assert deleted.resource_id == str(uid)
        assert deleted.event_metadata["resource_name"] == "alice"
        assert NEW["email"] not in str(deleted.event_metadata)
    assert {
        "user.create",
        "user.update",
        "user.reset_password",
        "user.reset_mfa",
        "user.delete",
    } <= await actions(audit_db)


async def test_protected_users(client, audit_db, caplog):
    async with audit_db() as db:
        for uid, tenant in [(10, "north"), (11, "north"), (12, "south")]:
            db.add(
                User(
                    id=uid,
                    username=f"user{uid}",
                    tenant_id=tenant,
                    password_hash="",
                    is_superuser=uid != 10,
                )
            )
        await db.commit()
    for uid, code in [
        (10, "USER_SELF_PROTECTED"),
        (11, "LAST_SUPER_ADMIN"),
        (12, "USER_NOT_FOUND"),
    ]:
        path = USERS + str(uid)
        for res in [await client.patch(path, json={"is_active": False}), await client.delete(path)]:
            assert res.status_code == (404 if uid == 12 else 400)
            assert res.json()["detail"] == code
    assert (await client.post(USERS + "12/mfa/reset")).status_code == 404
    assert (await client.post(USERS + "11/mfa/reset")).status_code == 403
    assert "USER_SELF_PROTECTED" in caplog.text and "LAST_SUPER_ADMIN" in caplog.text
    assert "SUPER_ADMIN_REQUIRED" in caplog.text
    assert not await actions(audit_db)


@pytest.fixture
async def platform_admin(actor, audit_db):
    async with audit_db() as db:
        db.add(User(id=actor["id"], username="operator", tenant_id="north", password_hash="", is_superuser=True))
        await db.commit()


async def test_global_platform_writes_reject_tenant_admin(client, actor, audit_db):
    actor["permissions"].extend(["admin", "scope:tenant-wide"])
    async with audit_db() as db:
        db.add(User(id=actor["id"], username="operator", tenant_id="north", password_hash="", is_superuser=False))
        db.add(Platform(id=1, name="Linux", protocols='["ssh"]'))
        await db.commit()
    for method, path, data in [
        ("POST", PLATFORMS, {"name": "Other", "protocols": '["ssh"]'}),
        ("PATCH", PLATFORMS + "/1", {"is_active": False}),
        ("DELETE", PLATFORMS + "/1", None),
    ]:
        result = await client.request(method, path, json=data)
        assert result.status_code == 403 and result.json()["detail"] == "SUPER_ADMIN_REQUIRED"
    assert (await client.get(PLATFORMS)).json()[0]["is_active"]
    assert not await actions(audit_db)


async def test_global_platform_active_references(client, audit_db, platform_admin):
    async with audit_db() as db:
        db.add(Platform(id=1, name="Linux", protocols='["ssh", "sftp"]'))
        db.add(Asset(id=1, tenant_id="south", platform_id=1, name="external", address="other"))
        await db.commit()
    path = PLATFORMS + "/1"
    for data in [{"is_active": False}, {"protocols": '["ssh"]'}, {"protocols": '["sftp","ssh"]'}]:
        blocked = await client.patch(path, json=data)
        assert blocked.status_code == 409 and blocked.json()["detail"] == "PLATFORM_IN_USE"
        assert "south" not in blocked.text and "external" not in blocked.text
    assert not await actions(audit_db)
    rename = await client.patch(path, json={"name": "Unix", "protocols": '["ssh","sftp"]'})
    assert rename.json()["name"] == "Unix" and rename.json()["is_active"]
    async with audit_db() as db:
        asset = await db.get(Asset, 1)
        asset.is_active = False
        await db.commit()
    assert (await client.patch(path, json={"protocols": '["ssh"]', "is_active": False})).is_success
    assert (await client.delete(path)).json()["detail"] == "PLATFORM_IN_USE"
    result = await client.post("/api/v1/assets/", json={"name": "A", "platform_id": 1, "address": "a"})
    assert result.status_code == 400 and result.json()["detail"] == "PLATFORM_DISABLED"
    async with audit_db() as db:
        db.add(Asset(id=2, tenant_id="north", platform_id=1, name="mine", address="mine", is_active=False))
        await db.commit()
    active = await client.patch("/api/v1/assets/2", json={"is_active": True})
    assert active.status_code == 400 and active.json()["detail"] == "PLATFORM_DISABLED"
    assert (await client.patch(path, json={"is_active": True})).is_success
    assert (await client.patch("/api/v1/assets/2", json={"is_active": True})).is_success


async def test_asset_delete_conflicts_with_account(client, audit_db):
    async with audit_db() as db:
        await db.execute(text("PRAGMA foreign_keys=ON"))
        db.add(Asset(id=1, tenant_id="north", platform_id=1, name="A", address="A"))
        await db.flush()
        db.add(Account(tenant_id="north", asset_id=1, username="alice", secret_id="hidden"))
        await db.commit()
    result = await client.delete("/api/v1/assets/1")
    assert result.status_code == 409 and result.json()["detail"] == "ASSET_IN_USE"
    assert (await client.get(ASSETS + "1")).is_success
    assert not await actions(audit_db)


async def test_platform_sync_and_inventory(client, audit_db, platform_admin):
    data = {"name": "Linux", "protocols": '["ssh","rdp"]'}
    pid = (await client.post(PLATFORMS, json=data)).json()["id"]
    path = f"{PLATFORMS}/{pid}"
    assert (await client.post(PLATFORMS, json=data)).status_code == 409
    assert (await client.patch(path, json={"protocols": '["mysql"]'})).status_code == 400
    update = {"name": "Server", "is_active": False, "protocols": '["sftp","ssh"]'}
    assert (await client.patch(path, json=update)).json()["is_active"] is False
    protocols = (await client.get(path + "/protocols")).json()["items"]
    assert [(p["protocol_id"], p["is_primary"]) for p in protocols] == [
        ("sftp", True),
        ("ssh", False),
    ]
    assert (await client.patch(path, json={"is_active": True})).is_success
    asset = (
        await client.post(
            "/api/v1/assets/",
            json={
                "name": "mine",
                "platform_id": pid,
                "address": "host.example",
                "server_ca": "private-ca",
            },
        )
    ).json()
    aid = asset["id"]
    async with audit_db() as db:
        row = await db.get(Asset, aid)
        row.node_id = "folder"
        db.add_all(
            [
                Asset(id=77, tenant_id="south", platform_id=pid, name="other", address="other"),
                ResourceLabel(id=1, name="blue", tenant_id="north"),
                ResourceLabelBinding(tenant_id="north", label_id=1, resource_id=str(aid)),
            ]
        )
        await db.commit()
    assert (await client.get(f"/api/v1/assets/{aid}")).status_code == 404
    detail = await client.get(ASSETS + str(aid))
    assert "private-ca" not in detail.text
    item = detail.json()
    assert item["platform"]["name"] == "Server" and item["labels"][0]["name"] == "blue"
    assert item["node_id"] == "folder" and item["connect_protocols"] == ["sftp", "ssh"]
    assert (await client.get(ASSETS + "?q=HOST&node_id=folder&limit=1")).json()["items"] == [item]
    assert (await client.get(ASSETS + "?q=other")).json()["total"] == 0
    assert (await client.get(ASSETS + "?grouped=true&offset=1")).json()["items"] == []
    assert (await client.get(ASSETS + "?grouped=false&zone_id=15")).json()["total"] == 0
    assert (await client.get(ASSETS + "77")).status_code == 404
    assert (await client.patch("/api/v1/assets/77", json={"name": "changed"})).status_code == 404
    assert (await client.delete("/api/v1/assets/77")).status_code == 404
    assert (await client.delete(f"/api/v1/assets/{aid}")).is_success
    blocked = await client.delete(path)
    assert blocked.status_code == 400 and blocked.json()["detail"] == "PLATFORM_IN_USE"
    async with audit_db() as db:
        await db.delete(await db.get(Asset, 77))
        await db.commit()
    assert (await client.delete(path)).is_success
    assert (await client.delete(path)).status_code == 404
    assert {"platform.create", "platform.update", "platform.delete"} <= await actions(audit_db)


async def test_connectable_accounts_only_matching_policy(client, actor, audit_db):
    actor["permissions"] = ["assets:read"]
    async with audit_db() as db:
        db.add(Platform(id=1, name="SSH", protocols='["ssh"]'))
        db.add(Asset(id=1, tenant_id="north", name="A", address="A", platform_id=1))
        for i, name in enumerate(["allowed", "blocked", "disabled"], 1):
            db.add(
                Account(
                    id=i,
                    username=name,
                    asset_id=1,
                    tenant_id="north",
                    secret_id="hidden",
                    status="disabled" if i == 3 else "active",
                )
            )
        await db.commit()
    path = "/api/v1/assets/1/connectable-accounts"
    assert (await client.get(path)).status_code == 404
    async with audit_db() as db:
        for name in ["allowed", "disabled"]:
            db.add(
                AssetPermissionModel(
                    id=name,
                    tenant_id="north",
                    subject_id="10",
                    resource_type="asset",
                    resource_id="1",
                    protocol="ssh",
                    account_id=name,
                )
            )
        await db.commit()
    res = await client.get(path)
    assert res.is_success and "secret" not in res.text and "hidden" not in res.text
    assert [a["account_id"] for a in res.json()["items"]] == ["allowed"]
    actor["permissions"] = []
    assert (await client.get(path)).status_code == 403


async def test_k8s_pods_check_selected_account_before_dispatch(
    client, actor, audit_db, monkeypatch
):
    from unittest.mock import AsyncMock

    from app.connectors import session_runtime

    actor["permissions"] = ["assets:read"]
    async with audit_db() as db:
        db.add(Platform(id=1, name="Kubernetes", asset_type="cloud", protocols='["k8s"]'))
        db.add(
            Asset(id=1, tenant_id="north", name="A", address="A", platform_id=1, username="default")
        )
        db.add(
            AssetPermissionModel(
                id="k8s",
                tenant_id="north",
                subject_id="10",
                resource_type="asset",
                resource_id="1",
                protocol="k8s",
                account_id="deploy",
            )
        )
        await db.commit()

    resolver = AsyncMock()
    resolver.list_k8s_pods.return_value = ("apps", [])
    monkeypatch.setattr(session_runtime, "build_production_session_resolver", lambda: resolver)
    path = "/api/v1/assets/1/k8s/pods?account_id="
    assert (await client.get(path + "other")).status_code == 403
    resolver.list_k8s_pods.assert_not_called()
    assert (await client.get(path + "deploy")).json()["namespace"] == "apps"
    assert resolver.list_k8s_pods.await_args.args[0].account_id == "deploy"


async def test_superuser_departure_and_directory_password(client, audit_db):
    async with audit_db() as db:
        db.add_all(
            [
                User(
                    id=uid,
                    username=f"admin-{uid}",
                    tenant_id="north",
                    password_hash="",
                    is_superuser=True,
                )
                for uid in (10, 11)
            ]
        )
        db.add(
            User(id=12, username="directory", tenant_id="north", password_hash="", auth_type="ldap")
        )
        await db.commit()
    assert (await client.patch(USERS + "11", json={"is_active": False})).is_success
    assert (await client.delete(USERS + "11")).is_success
    response = await client.post(
        USERS + "12/reset-password", json={"new_password": NEW["password"]}
    )
    assert response.status_code == 400 and response.json()["detail"] == "EXTERNAL_PASSWORD"
    assert (await client.post(USERS + "12/mfa/reset")).is_success
    assert (await client.get(USERS + "?auth_type=ldap")).json()["total"] == 1
