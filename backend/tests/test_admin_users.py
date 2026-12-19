"""管理端用户列表：分页、搜索、租户隔离，响应不含密钥材料。"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user
from app.core.security import hash_password
from app.main import app
from app.models.audit import AuditEventModel
from app.models.security_key import SecurityKeyCredential
from app.models.user import User
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.auth_type_norm import normalize_auth_type, normalized_auth_type
from app.services.ldap_provisioning import LDAP_AUTH_TYPE

PASSWORD_HASH = hash_password("Correct-1!")
TOTP_SECRET = "totp-secret-should-not-leak"
PHONE = "13800138000"
PUBLIC_KEY = b"spki-public-key-material"

ALLOWED_ITEM_KEYS = {
    "id",
    "username",
    "display_name",
    "email",
    "auth_type",
    "is_active",
    "security_key_count",
    "mfa_method",
    "mfa_method_after_security_key_clear",
}
FORBIDDEN_KEYS = {
    "password_hash",
    "totp_secret",
    "phone",
    "public_key",
    "public_key_spki",
    "credential_id",
    "secret",
}


@pytest.fixture
async def factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield session_factory
    finally:
        await engine.dispose()


@pytest.fixture
def actor() -> dict[str, Any]:
    return {
        "id": 1,
        "username": "admin",
        "tenant_id": "tenant-a",
        "permissions": list(expand_legacy_admin_permissions(["admin"])),
    }


@pytest.fixture
def api(
    factory: async_sessionmaker[AsyncSession],
    actor: dict[str, Any],
) -> TestClient:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    app.dependency_overrides[current_user] = lambda: actor
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


async def _add_user(factory: async_sessionmaker[AsyncSession], **overrides: Any) -> User:
    async with factory() as session:
        account = User(
            username=overrides.get("username", "alice"),
            display_name=overrides.get("display_name", "Alice"),
            email=overrides.get("email", "alice@example.test"),
            phone=overrides.get("phone", PHONE),
            tenant_id=overrides.get("tenant_id", "tenant-a"),
            password_hash=overrides.get("password_hash", PASSWORD_HASH),
            is_active=overrides.get("is_active", True),
            is_superuser=overrides.get("is_superuser", False),
            auth_type=overrides.get("auth_type", "local"),
            totp_enabled=bool(overrides.get("totp_enabled", False)),
            totp_secret=overrides.get("totp_secret", TOTP_SECRET),
            sms_mfa_enabled=bool(overrides.get("sms_mfa_enabled", False)),
            email_mfa_enabled=bool(overrides.get("email_mfa_enabled", False)),
            security_key_mfa_enabled=bool(overrides.get("security_key_mfa_enabled", False)),
        )
        session.add(account)
        await session.commit()
        await session.refresh(account)
        return account


async def _add_keys(
    factory: async_sessionmaker[AsyncSession],
    user_id: int,
    tenant_id: str,
    count: int,
) -> None:
    async with factory() as session:
        for index in range(count):
            session.add(
                SecurityKeyCredential(
                    user_id=user_id,
                    tenant_id=tenant_id,
                    credential_id=f"cred-{user_id}-{index}".encode(),
                    public_key_spki=PUBLIC_KEY + bytes([index]),
                    sign_count=3,
                    name=f"key-{index}",
                    created_at=datetime.now(UTC),
                )
            )
        await session.commit()


async def test_admin_lists_tenant_users_without_secrets(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    admin = await _add_user(
        factory,
        username="admin",
        display_name="管理员",
        email="admin@example.test",
        auth_type=" local ",
        is_superuser=True,
    )
    actor["id"] = admin.id
    ldap = await _add_user(
        factory,
        username="ldap-alice",
        display_name="目录爱丽丝",
        email="alice@ldap.test",
        auth_type="LDAP",
        totp_enabled=True,
        security_key_mfa_enabled=True,
    )
    await _add_keys(factory, ldap.id, "tenant-a", 2)
    await _add_user(
        factory,
        username="bob",
        display_name="",
        email="",
        is_active=False,
        sms_mfa_enabled=True,
        email_mfa_enabled=True,
    )
    await _add_user(
        factory,
        username="outsider",
        tenant_id="tenant-b",
        email="out@example.test",
        totp_secret="other-tenant-secret",
    )

    response = api.get("/api/v1/admin/users/")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert body["limit"] == 50
    assert body["offset"] == 0
    names = [item["username"] for item in body["items"]]
    assert names == ["admin", "bob", "ldap-alice"]
    by_name = {item["username"]: item for item in body["items"]}
    assert by_name["admin"]["auth_type"] == "local"
    assert by_name["admin"]["mfa_method"] is None
    assert by_name["admin"]["mfa_method_after_security_key_clear"] is None
    assert by_name["admin"]["security_key_count"] == 0
    assert by_name["admin"]["is_active"] is True
    assert by_name["bob"]["display_name"] == ""
    assert by_name["bob"]["email"] == ""
    assert by_name["bob"]["is_active"] is False
    assert by_name["bob"]["mfa_method"] == "sms"
    assert by_name["bob"]["mfa_method_after_security_key_clear"] == "sms"
    assert by_name["ldap-alice"]["auth_type"] == "ldap"
    assert by_name["ldap-alice"]["security_key_count"] == 2
    assert by_name["ldap-alice"]["mfa_method"] == "security_key"
    assert by_name["ldap-alice"]["mfa_method_after_security_key_clear"] == "totp"
    blob = response.text
    for item in body["items"]:
        assert set(item) == ALLOWED_ITEM_KEYS
    for forbidden in FORBIDDEN_KEYS:
        assert forbidden not in blob
    assert PASSWORD_HASH not in blob
    assert TOTP_SECRET not in blob
    assert PHONE not in blob
    assert "spki-public-key-material" not in blob
    assert "other-tenant-secret" not in blob
    assert "outsider" not in blob


async def test_non_admin_is_forbidden(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    actor: dict[str, Any],
) -> None:
    del factory
    actor["permissions"] = ["assets:read"]
    response = api.get("/api/v1/admin/users/")
    assert response.status_code == 403
    assert response.json()["detail"] == "缺少权限: users:manage"


async def test_search_and_pagination(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
) -> None:
    await _add_user(factory, username="amy", display_name="艾米", email="amy@example.test")
    await _add_user(factory, username="bob", display_name="鲍勃", email="bob@example.test")
    await _add_user(factory, username="cara", display_name="卡拉", email="Cara.Ops@example.test")
    await _add_user(factory, username="a%b_c", display_name="百分", email="wild@example.test")

    page = api.get("/api/v1/admin/users/", params={"limit": 1, "offset": 1})
    assert page.status_code == 200
    body = page.json()
    assert body["total"] == 4
    assert [item["username"] for item in body["items"]] == ["amy"]
    first = api.get("/api/v1/admin/users/", params={"limit": 1, "offset": 0})
    assert [item["username"] for item in first.json()["items"]] == ["a%b_c"]

    by_name = api.get("/api/v1/admin/users/", params={"q": "CARA"})
    assert [item["username"] for item in by_name.json()["items"]] == ["cara"]
    by_display = api.get("/api/v1/admin/users/", params={"q": "艾米"})
    assert [item["username"] for item in by_display.json()["items"]] == ["amy"]
    by_email = api.get("/api/v1/admin/users/", params={"q": "ops@example"})
    assert [item["username"] for item in by_email.json()["items"]] == ["cara"]
    escaped = api.get("/api/v1/admin/users/", params={"q": "%"})
    assert [item["username"] for item in escaped.json()["items"]] == ["a%b_c"]
    blank = api.get("/api/v1/admin/users/", params={"q": "   "})
    assert blank.json()["total"] == 4
    missing = api.get("/api/v1/admin/users/", params={"q": "没有这个人"})
    assert missing.json()["items"] == []
    assert missing.json()["total"] == 0


async def test_list_query_count_does_not_grow_with_users(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
) -> None:
    await _add_user(factory, username="solo", security_key_mfa_enabled=True)
    solo = api.get("/api/v1/admin/users/")
    assert solo.status_code == 200

    engine = factory.kw["bind"]
    for index in range(6):
        account = await _add_user(
            factory,
            username=f"user{index}",
            security_key_mfa_enabled=True,
            totp_enabled=True,
            email_mfa_enabled=True,
        )
        await _add_keys(factory, account.id, "tenant-a", 2)

    statements: list[str] = []

    def before(
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        del conn, cursor, parameters, context, executemany
        if statement.lstrip().lower().startswith("select"):
            statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", before)
    try:
        listed = api.get("/api/v1/admin/users/")
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before)
    assert listed.status_code == 200
    assert listed.json()["total"] == 7
    selects = [item for item in statements if "audit_events" not in item.lower()]
    assert len(selects) <= 2
    joined = "\n".join(selects).lower()
    assert "security_key_credentials" in joined
    assert joined.count("from users") + joined.count("from security_key_credentials") <= 3


async def test_list_does_not_write_audit(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
    audit_db: async_sessionmaker[AsyncSession],
) -> None:
    await _add_user(factory, username="amy")
    before = await _audit_count(audit_db)
    response = api.get("/api/v1/admin/users/")
    assert response.status_code == 200
    assert await _audit_count(audit_db) == before


async def test_nbsp_auth_type_matches_login(
    factory: async_sessionmaker[AsyncSession],
    api: TestClient,
) -> None:
    """不换行空格不按 ldap。列表展示和登录绑定用同一组首尾空白。"""

    nbsp = "ldap\u00a0"
    await _add_user(factory, username="nbsp-user", auth_type=nbsp)
    await _add_user(factory, username="edged-user", auth_type="\tLdap\r\n")

    response = api.get("/api/v1/admin/users/")
    assert response.status_code == 200
    by_name = {item["username"]: item for item in response.json()["items"]}
    assert by_name["nbsp-user"]["auth_type"] == normalize_auth_type(nbsp) == nbsp
    assert by_name["nbsp-user"]["auth_type"] != LDAP_AUTH_TYPE
    assert by_name["edged-user"]["auth_type"] == LDAP_AUTH_TYPE

    async with factory() as session:
        matched = set(
            (
                await session.scalars(
                    select(User.username).where(normalized_auth_type(User.auth_type) == LDAP_AUTH_TYPE)
                )
            ).all()
        )
    assert "nbsp-user" not in matched
    assert matched == {"edged-user"}


async def _audit_count(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        result = await session.execute(select(func.count()).select_from(AuditEventModel))
        return int(result.scalar_one())
