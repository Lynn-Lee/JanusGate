"""Phase 4 account custody API contract tests."""
from __future__ import annotations

from collections.abc import AsyncGenerator

import asyncssh
import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.account_schemas import AccountUpdate
from app.core.config import settings
from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.account import Account
from app.models.asset import Asset, Platform
from app.models.audit import AuditEventModel
from app.models.tenancy import Organization, Project, Team
from app.models.vault import SecretRecordModel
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
    organization_id: str | None = None,
    team_id: str | None = None,
    project_id: str | None = None,
) -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": tenant_id,
        "organization_id": organization_id,
        "team_id": team_id,
        "project_id": project_id,
        "permissions": list(expand_legacy_admin_permissions(permissions)),
    }


async def seed_inventory_and_tenancy(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(Asset(id=1,tenant_id="tenant-a", name="prod-linux", address="203.0.113.10", platform_id=1))
        session.add(Organization(id="org-a", tenant_id="tenant-a", name="Tenant A Ops"))
        session.add(Team(id="team-a", tenant_id="tenant-a", organization_id="org-a", name="Ops"))
        session.add(
            Project(
                id="project-a",
                tenant_id="tenant-a",
                organization_id="org-a",
                team_id="team-a",
                name="Production",
            )
        )
        session.add(Organization(id="org-b", tenant_id="tenant-b", name="Tenant B Ops"))
        await session.commit()


@pytest.mark.asyncio
async def test_inline_credentials_roundtrip_and_redaction(session_factory, audit_db, caplog):
    install_db(session_factory)
    await seed_inventory_and_tenancy(session_factory)
    install_user(tenant_id="tenant-a", permissions=["admin"])
    password = "test-password-never-echo"
    passphrase = "test-phrase-never-echo"
    key = asyncssh.generate_private_key("ssh-ed25519")
    pem = key.export_private_key("openssh", passphrase=passphrase).decode()
    responses = []
    with TestClient(app, headers={"reason": "rotate credentials"}) as client:
        for name, fields in [
            ("user1", {"password": password}),
            ("user2", {"private_key": pem, "passphrase": passphrase}),
        ]:
            response = client.post("/api/v1/accounts/", json={"asset_id": 1, "username": name, **fields})
            assert response.status_code == 201
            assert not {"password", "private_key", "passphrase"} & response.json().keys()
            responses.append(response)
        rotated = client.patch("/api/v1/accounts/2", json={"password": password + "-new"})
        assert rotated.status_code == 200
        assert rotated.json()["credential_type"] == "password"
        assert rotated.json()["secret_id"] != responses[1].json()["secret_id"]
        external = client.patch("/api/v1/accounts/1", json={"secret_id": "external-id"})
        assert external.json()["secret_id"] == "external-id"
        responses.extend((rotated, external, client.get("/api/v1/accounts/")))
        for fields in [
            {}, {"password": password, "secret_id": "ref"}, {"password": password, "private_key": pem},
            {"password": {"bad": password}}, {"private_key": pem, "passphrase": password},
            {"passphrase": passphrase}, {"password": password, "credential_type": "private_key"},
            {"password": " "}, {"secret_id": None},
        ]:
            invalid = client.post("/api/v1/accounts/", json={"asset_id": 1, "username": "bad", **fields})
            assert invalid.status_code == 422
            responses.append(invalid)
            if fields:
                invalid = client.patch("/api/v1/accounts/2", json=fields)
                assert invalid.status_code == 422
                responses.append(invalid)

    from app.worker.assembly import _SessionSecretUnwrapper

    reader = _SessionSecretUnwrapper(session_factory=session_factory, settings=settings)
    values = [await reader.unwrap(r.json()["secret_id"], tenant_id="tenant-a") for r in responses[:3]]
    assert values[0] == password and values[2] == password + "-new"
    assert asyncssh.import_private_key(values[1]).public_data == key.public_data
    async with session_factory() as db, audit_db() as ledger:
        records = (await db.scalars(select(SecretRecordModel))).all()
        events = (await ledger.scalars(select(AuditEventModel))).all()
        assert len(records) == 3 and len(events) == 4
        assert (await db.get(Account, 2)).secret_id == rotated.json()["secret_id"]
        observed = [caplog.text, *(r.text for r in responses),
                    *(str(vars(row)) for row in [*records, *events])]
        for secret in (password, passphrase, pem.splitlines()[1], values[1].splitlines()[1]):
            assert all(secret not in item for item in observed)


def test_inline_alias_is_write_only_even_on_model_errors():
    marker = "write-only-test-value"
    data = AccountUpdate(credential_source="inline", credential_secret=marker)
    assert data.credential_type == "password"
    assert marker not in repr(data) + data.model_dump_json()
    with pytest.raises(ValidationError) as exc:
        AccountUpdate(credential_source="vault_ref", credential_secret=marker)
    assert marker not in str(exc.value)


async def test_credential_sources_patch_and_redaction(session_factory, audit_db, caplog):
    install_db(session_factory)
    await seed_inventory_and_tenancy(session_factory)
    install_user(tenant_id="tenant-a", permissions=["admin"])
    secret, phrase = "never-echo-secret", "never-echo-key-phrase"
    key = asyncssh.generate_private_key("ssh-ed25519")
    pem = key.export_private_key("openssh", passphrase=phrase).decode()
    inline = {"credential_source": "inline", "credential_secret": secret}
    ref = {"credential_source": "vault_ref", "secret_id": "ref-1"}
    account = {"asset_id": 1, "username": "alice"}
    responses = []
    with TestClient(app, headers={"reason": "rotate credentials"}) as client:
        created = client.post("/api/v1/accounts/", json={**account, **inline, "credential_type": "password"})
        assert created.status_code == 201
        path = f"/api/v1/accounts/{created.json()['id']}"
        rotated = client.patch(path, json={
            "credential_source": "inline", "credential_type": "private_key",
            "credential_secret": pem, "passphrase": phrase,
        })
        assert rotated.status_code == 200
        assert rotated.json()["credential_type"] == "private_key"
        assert rotated.json()["secret_id"] != created.json()["secret_id"]
        kept = client.patch(path, json={"username": "ops"})
        assert kept.json()["secret_id"] == rotated.json()["secret_id"]
        changed = client.patch(path, json={**ref, "credential_type": "password"})
        assert changed.json()["secret_id"] == "ref-1"
        responses.extend([created, rotated, kept, changed])
        for fields in [
            {**ref, "credential_type": "invalid"}, {"credential_type": "private_key"},
            {"credential_type": "x" * 21}, {"credential_type": None},
            {"credential_source": "inline"}, {"credential_source": "vault_ref"},
            {"credential_source": "inline", "secret_id": "ref-1"},
            {**ref, "passphrase": None},
            {**inline, "secret_id": "ref-1"}, {**inline, "password": secret},
            {**inline, "passphrase": phrase}, {**inline, "credential_secret": " "},
            {**inline, "credential_type": "other"}, {**inline, "credential_secret": {"bad": secret}},
            *({**ref, field: secret} for field in ("credential_secret", "password", "private_key", "passphrase")),
        ]:
            for response in (client.post("/api/v1/accounts/", json={**account, **fields}),
                             client.patch(path, json=fields)):
                assert response.status_code == 422
                responses.append(response)
    async with session_factory() as db, audit_db() as ledger:
        saved = await db.get(Account, created.json()["id"])
        assert (saved.credential_type, saved.secret_id) == ("password", "ref-1")
        events = (await ledger.scalars(select(AuditEventModel))).all()
        assert len(events) == 4
        observed = [caplog.text, *(r.text for r in responses), *(str(vars(e)) for e in events)]
        for marker in (secret, phrase, pem.splitlines()[1]):
            assert all(marker not in item for item in observed)


@pytest.mark.parametrize("provider", ["local", "http"])
def test_vault_capabilities_require_account_read(monkeypatch, provider):
    monkeypatch.setattr(settings, "VAULT_PROVIDER", provider)
    if provider == "http":
        monkeypatch.setattr(settings, "VAULT_HTTP_ADDR", "https://vault.test")
        monkeypatch.setattr(settings, "VAULT_TOKEN", "test-token")
    with TestClient(app) as client:
        path = "/api/v1/accounts/vault-capabilities"
        install_user(tenant_id="tenant-a", permissions=[])
        assert client.get(path).status_code == 403
        install_user(tenant_id="tenant-a", permissions=["accounts:read"])
        assert client.get(path).json() == {"vault_provider": provider, "supports_inline_secret": True}


async def test_external_vault_create_and_failure_preserves_reference(session_factory, caplog, monkeypatch):
    install_db(session_factory)
    await seed_inventory_and_tenancy(session_factory)
    install_user(tenant_id="tenant-a", permissions=["admin"])
    monkeypatch.setattr(settings, "VAULT_PROVIDER", "http")
    monkeypatch.setattr(settings, "VAULT_HTTP_ADDR", "https://vault.test")
    monkeypatch.setattr(settings, "VAULT_TOKEN", "test-vault-token")
    password = "inline-test-secret"
    writes = []

    async def post(_client, url, *, headers, json):
        writes.append((url, json))
        return httpx.Response(200 if len(writes) == 1 else 403, text=password)

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with TestClient(app, headers={"reason": "rotate credentials"}) as client:
        created = client.post("/api/v1/accounts/", json={
            "asset_id": 1, "username": "deploy", "password": password,
        })
        assert created.status_code == 201
        ref = created.json()["secret_id"]
        assert writes[0][0].endswith("/" + ref)
        assert writes[0][1] == {"data": {"value": password}, "options": {"cas": 0}}
        failed = client.patch("/api/v1/accounts/1", json={"password": password})
        assert failed.status_code == 503
        assert len(writes) == 2 and writes[0][0] != writes[1][0]
        assert client.get("/api/v1/accounts/").json()["items"][0]["secret_id"] == ref
        assert password not in created.text + failed.text + caplog.text
        assert "test-vault-token" not in caplog.text
        assert client.patch("/api/v1/accounts/1", json={"secret_id": "external-ref"}).status_code == 200
        assert len(writes) == 2


@pytest.mark.asyncio
async def test_account_api_creates_and_lists_accounts_with_tenant_scope(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_inventory_and_tenancy(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        create_response = client.post(
            "/api/v1/accounts/",
            json={
                "asset_id": 1,
                "username": "deploy",
                "protocol": "ssh",
                "secret_id": "sec_tenant_a_deploy",
                "organization_id": "org-a",
                "team_id": "team-a",
                "project_id": "project-a",
                "rotation_policy": "manual",
            },
        )
        tenant_a_list = client.get("/api/v1/accounts/")

        install_user(tenant_id="tenant-b", permissions=["admin"])
        tenant_b_list = client.get("/api/v1/accounts/")

    assert create_response.status_code == 201
    created = create_response.json()
    assert created == {
        "id": 1,
        "tenant_id": "tenant-a",
        "asset_id": 1,
        "username": "deploy",
        "protocol": "ssh",
        "domain": None,
        "secret_id": "sec_tenant_a_deploy",
        "organization_id": "org-a",
        "team_id": "team-a",
        "project_id": "project-a",
        "status": "active",
        "rotation_policy": "manual",
        "use_token_request": False,
        "token_ttl_seconds": 900,
        "template_id": None,
        "verify_status": "unverified",
        "last_verify_message_id": None,
        "last_gateway_verify_message_id": None,
        "credential_type": None,
        "gateway_verify_status": "unverified",
    }
    assert "plaintext" not in created
    assert tenant_a_list.status_code == 200
    assert tenant_a_list.json() == {"items": [created], "total": 1}
    assert tenant_b_list.status_code == 200
    assert tenant_b_list.json() == {"items": [], "total": 0}


@pytest.mark.asyncio
async def test_account_list_respects_project_scope(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_inventory_and_tenancy(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        client.post(
            "/api/v1/accounts/",
            json={
                "asset_id": 1,
                "username": "deploy",
                "protocol": "ssh",
                "secret_id": "sec_tenant_a_deploy",
                "organization_id": "org-a",
                "team_id": "team-a",
                "project_id": "project-a",
            },
        )
        client.post(
            "/api/v1/accounts/",
            json={
                "asset_id": 1,
                "username": "breakglass",
                "protocol": "ssh",
                "secret_id": "sec_tenant_a_breakglass",
                "organization_id": "org-a",
                "team_id": "team-a",
            },
        )

        install_user(
            tenant_id="tenant-a",
            permissions=["accounts:read"],
            organization_id="org-a",
            team_id="team-a",
            project_id="project-a",
        )
        response = client.get("/api/v1/accounts/")

    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert response.json()["items"][0]["username"] == "deploy"


@pytest.mark.asyncio
async def test_account_create_rejects_cross_tenant_project(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_inventory_and_tenancy(session_factory)

    with TestClient(app) as client:
        install_user(tenant_id="tenant-b", permissions=["admin"])
        response = client.post(
            "/api/v1/accounts/",
            json={
                "asset_id": 1,
                "username": "deploy",
                "protocol": "ssh",
                "secret_id": "sec_tenant_b_deploy",
                "organization_id": "org-a",
                "team_id": "team-a",
                "project_id": "project-a",
            },
        )

    assert response.status_code == 403
    assert response.json()["code"] == "TENANT_SCOPE_VIOLATION"


@pytest.mark.asyncio
async def test_account_rotation_api_schedules_and_lists_jobs_with_tenant_scope(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_inventory_and_tenancy(session_factory)

    async with session_factory() as session:
        session.add(
            Account(
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol="ssh",
                secret_id="sec_tenant_a_deploy",
                organization_id="org-a",
                team_id="team-a",
                project_id="project-a",
            )
        )
        await session.commit()

    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        create_response = client.post(
            "/api/v1/accounts/1/rotations",
            json={"reason": "quarterly rotation", "scheduled_at": "2026-07-04T10:00:00Z"},
        )
        list_response = client.get("/api/v1/accounts/1/rotations")

        install_user(tenant_id="tenant-b", permissions=["admin"])
        tenant_b_response = client.get("/api/v1/accounts/1/rotations")

    assert create_response.status_code == 201
    created = create_response.json()
    assert created == {
        "id": 1,
        "tenant_id": "tenant-a",
        "account_id": 1,
        "status": "scheduled",
        "reason": "quarterly rotation",
        "requested_by": "user-1",
        "scheduled_at": "2026-07-04T10:00:00Z",
    }
    assert "secret_id" not in created
    assert "plaintext" not in created
    assert list_response.status_code == 200
    assert list_response.json() == {"items": [created], "total": 1}
    assert tenant_b_response.status_code == 404
    assert tenant_b_response.json()["code"] == "ACCOUNT_NOT_FOUND"


@pytest.mark.asyncio
async def test_account_rotation_api_respects_project_scope(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_inventory_and_tenancy(session_factory)

    async with session_factory() as session:
        session.add(
            Account(
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol="ssh",
                secret_id="sec_tenant_a_deploy",
                organization_id="org-a",
                team_id="team-a",
                project_id="project-a",
            )
        )
        session.add(
            Account(
                tenant_id="tenant-a",
                asset_id=1,
                username="breakglass",
                protocol="ssh",
                secret_id="sec_tenant_a_breakglass",
                organization_id="org-a",
                team_id="team-a",
            )
        )
        await session.commit()

    with TestClient(app) as client:
        install_user(
            tenant_id="tenant-a",
            permissions=["accounts:rotate"],
            organization_id="org-a",
            team_id="team-a",
            project_id="project-a",
        )
        in_scope_response = client.post(
            "/api/v1/accounts/1/rotations",
            json={"reason": "project scoped rotation"},
        )
        out_of_scope_response = client.post(
            "/api/v1/accounts/2/rotations",
            json={"reason": "should not cross project scope"},
        )

    assert in_scope_response.status_code == 201
    assert in_scope_response.json()["account_id"] == 1
    assert out_of_scope_response.status_code == 404
    assert out_of_scope_response.json()["code"] == "ACCOUNT_NOT_FOUND"


@pytest.mark.asyncio
async def test_account_create_defaults_token_request_off(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_inventory_and_tenancy(session_factory)
    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        response = client.post(
            "/api/v1/accounts/",
            json={
                "asset_id": 1,
                "username": "sa",
                "protocol": "k8s",
                "secret_id": "sec_k8s",
            },
        )
    assert response.status_code == 201
    body = response.json()
    assert body["use_token_request"] is False
    assert body["token_ttl_seconds"] == 900


@pytest.mark.asyncio
async def test_account_create_rejects_ttl_out_of_range(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_inventory_and_tenancy(session_factory)
    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        too_low = client.post(
            "/api/v1/accounts/",
            json={
                "asset_id": 1,
                "username": "sa-low",
                "protocol": "k8s",
                "secret_id": "sec_k8s",
                "token_ttl_seconds": 59,
            },
        )
        too_high = client.post(
            "/api/v1/accounts/",
            json={
                "asset_id": 1,
                "username": "sa-high",
                "protocol": "k8s",
                "secret_id": "sec_k8s",
                "token_ttl_seconds": 3601,
            },
        )
    assert too_low.status_code == 422
    assert too_high.status_code == 422


@pytest.mark.asyncio
async def test_account_patch_token_request_fields_for_k8s(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    await seed_inventory_and_tenancy(session_factory)
    with TestClient(app) as client:
        install_user(tenant_id="tenant-a", permissions=["admin"])
        created = client.post(
            "/api/v1/accounts/",
            json={
                "asset_id": 1,
                "username": "deploy-k8s",
                "protocol": "k8s",
                "secret_id": "sec_k8s",
            },
        )
        account_id = created.json()["id"]
        patched = client.patch(
            f"/api/v1/accounts/{account_id}",
            json={"use_token_request": True, "token_ttl_seconds": 1200},
            headers={"reason": "enable short-lived tokens"},
        )
        bad_ttl = client.patch(
            f"/api/v1/accounts/{account_id}",
            json={"token_ttl_seconds": 86400},
        )
    assert patched.status_code == 200
    body = patched.json()
    assert body["use_token_request"] is True
    assert body["token_ttl_seconds"] == 1200
    assert bad_ttl.status_code == 422

