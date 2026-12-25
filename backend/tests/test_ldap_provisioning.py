"""#t76-A LDAP 首登自动开户：假 LDAP 经 ``connection_factory`` 注入，覆盖 PRD 证据 ①–⑥。"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import AsyncGenerator, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import auth as auth_api
from app.api.audits import service as audit_module
from app.core.config import settings
from app.core.database import Base, get_db, get_read_db
from app.core.deps import get_redis
from app.core.security import decode_token, hash_password
from app.main import app
from app.models.acl import LoginAclModel, OverlayAclAction
from app.models.asset import Asset, Platform
from app.models.asset_tree import AssetPermissionModel
from app.models.rbac import RoleBindingModel, RoleModel
from app.models.user import PasswordHistory, User
from app.models.user_group import UserGroupMembershipModel
from app.rbac.constants import BUILTIN_USER
from app.services.auth import DIRECTORY_MANAGED_MESSAGE, AuthService
from app.services.ldap_auth import ExternalIdentity, LdapAuthenticator
from app.services.ldap_provisioning import resolve_or_provision_ldap_user

TENANT = "tenant-ldap"
SERVICE_DN = "cn=svc,dc=example,dc=test"
SERVICE_PASSWORD = "svc-secret-pw"
BAD_LOGIN = {"code", "message"}


def _dir_key(uid: str) -> str:
    return unicodedata.normalize("NFKC", uid).casefold().strip()


class FakeDirectory:
    """最小假 LDAP 目录：uid 按 NFKC + casefold 匹配（同 AD / OpenLDAP RFC 4518 对全角、
    大小写不敏感），二次 bind 校验用户口令。"""

    def __init__(self) -> None:
        self.entries: dict[str, tuple[str, dict[str, list[bytes]], str]] = {}

    def add(self, uid: str, password: str, **attrs: str) -> str:
        dn = f"uid={uid},ou=people,dc=example,dc=test"
        self.entries[_dir_key(uid)] = (
            dn,
            {key: [value.encode()] for key, value in attrs.items()},
            password,
        )
        return dn

    def factory(self, _url: str) -> FakeConnection:
        return FakeConnection(self)


class FakeConnection:
    def __init__(self, directory: FakeDirectory) -> None:
        self.directory = directory

    def set_option(self, option: Any, value: Any) -> None:
        return None

    def simple_bind_s(self, dn: str, password: str) -> None:
        if dn == SERVICE_DN and password == SERVICE_PASSWORD:
            return
        for entry_dn, _attrs, entry_password in self.directory.entries.values():
            if entry_dn == dn and entry_password == password:
                return
        raise RuntimeError(f"invalid credentials for {dn}")

    def search_ext_s(self, base: str, scope: Any, flt: str, attrs: list[str]) -> list[Any]:
        entry = self.directory.entries.get(_dir_key(flt.removeprefix("(uid=").removesuffix(")")))
        return [] if entry is None else [(entry[0], entry[1])]

    def unbind_s(self) -> None:
        return None


class FakeRedis:
    """CI 不起 Redis。get 恒为未命中；set/delete 供登录会话登记，不保存值。"""

    async def get(self, key: str) -> None:
        return None

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        del key, value, ex, nx
        return True

    async def delete(self, key: str) -> int:
        del key
        return 1


class RecordingAudit:
    def __init__(self) -> None:
        self.events: list[tuple[Any, dict[str, Any]]] = []

    async def create_event(self, payload: Any, actor: dict[str, Any]) -> None:
        self.events.append((payload, actor))

    def of(self, event_type: str) -> list[tuple[Any, dict[str, Any]]]:
        return [item for item in self.events if item[0].event_type == event_type]


@pytest.fixture
async def factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
def directory() -> FakeDirectory:
    return FakeDirectory()


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> RecordingAudit:
    recorder = RecordingAudit()
    monkeypatch.setattr(audit_module, "audit_service", recorder)
    return recorder


@pytest.fixture
def client(
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    audit: RecordingAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    fake_redis = FakeRedis()
    app.dependency_overrides[get_redis] = lambda: fake_redis
    monkeypatch.setattr(settings, "LDAP_ENABLED", True)
    monkeypatch.setattr(settings, "LDAP_TENANT_ID", TENANT)
    monkeypatch.setattr(settings, "LDAP_AUTO_PROVISION", True)
    monkeypatch.setattr(
        auth_api,
        "ldap_authenticator",
        LdapAuthenticator(
            url="ldaps://ldap.example.test:636",
            bind_dn=SERVICE_DN,
            bind_password=SERVICE_PASSWORD,
            base_dn="ou=people,dc=example,dc=test",
            connection_factory=directory.factory,
        ),
    )
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def _login(client: TestClient, username: str, password: str) -> Any:
    return client.post("/api/v1/auth/login", json={"tenant_id": TENANT, "username": username, "password": password})


async def _users(factory: async_sessionmaker[AsyncSession]) -> list[User]:
    async with factory() as session:
        return list((await session.execute(select(User).order_by(User.id))).scalars().all())


async def _seed(factory: async_sessionmaker[AsyncSession], **fields: Any) -> None:
    async with factory() as session:
        session.add(User(**fields))
        await session.commit()


def _failure_body(response: Any) -> dict[str, Any]:
    body = response.json()
    return {key: body[key] for key in BAD_LOGIN}


# ① 开关 false：本地无用户 → 登录失败，不建号（回归）。
async def test_switch_off_keeps_bind_only_behavior(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    audit: RecordingAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "LDAP_AUTO_PROVISION", False)
    directory.add("alice", "ldap-pw", mail="alice@example.test", displayName="Alice")

    response = _login(client, "alice", "ldap-pw")

    assert response.status_code == 401
    assert await _users(factory) == []
    assert [payload.event_type for payload, _ in audit.events] == ["ldap.login_denied"]


# ② 开关 true：首登建号、可登录、零角色/零组/零资产权限（仅登录链既有的内置普通用户基线）。
async def test_first_login_provisions_zero_permission_ldap_user(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
) -> None:
    directory.add("alice", "ldap-pw", mail="alice@example.test", displayName="Alice A")

    response = _login(client, "alice", "ldap-pw")

    assert response.status_code == 200, response.text
    claims = decode_token(response.json()["access_token"])
    assert "admin" not in claims["permissions"]
    [user] = await _users(factory)
    assert (user.username, user.tenant_id, user.auth_type) == ("alice", TENANT, "ldap")
    assert (user.email, user.display_name) == ("alice@example.test", "Alice A")
    assert user.is_active and not user.is_superuser
    assert user.password_hash == ""
    async with factory() as session:
        bindings = (
            (
                await session.execute(
                    select(RoleModel.builtin_key)
                    .join(RoleBindingModel, RoleBindingModel.role_id == RoleModel.id)
                    .where(RoleBindingModel.subject_id == str(user.id))
                )
            )
            .scalars()
            .all()
        )
        groups = await session.scalar(select(func.count()).select_from(UserGroupMembershipModel))
        grants = await session.scalar(select(func.count()).select_from(AssetPermissionModel))
    assert bindings == [BUILTIN_USER]
    assert groups == 0
    assert grants == 0


async def test_missing_or_oversized_mail_leaves_email_empty(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
) -> None:
    directory.add("nomail", "ldap-pw", cn="No Mail")
    directory.add("longmail", "ldap-pw", mail=("x" * 95) + "@example.test")

    assert _login(client, "nomail", "ldap-pw").status_code == 200
    assert _login(client, "longmail", "ldap-pw").status_code == 200
    users = {user.username: user for user in await _users(factory)}
    assert users["nomail"].email == "" and users["nomail"].display_name == "No Mail"
    assert users["longmail"].email == ""


# ③ 第二次登录（含大小写/空格变体）复用同一用户，不重复建号。
async def test_second_login_reuses_user_without_duplicate(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    audit: RecordingAudit,
) -> None:
    directory.add("alice", "ldap-pw", mail="alice@example.test")

    first = _login(client, "alice", "ldap-pw")
    second = _login(client, "alice", "ldap-pw")
    variant = _login(client, " ALICE ", "ldap-pw")

    assert first.status_code == second.status_code == variant.status_code == 200
    users = await _users(factory)
    assert len(users) == 1
    subjects = {decode_token(r.json()["access_token"])["sub"] for r in (first, second, variant)}
    assert subjects == {str(users[0].id)}
    assert len(audit.of("user.provisioned")) == 1


# ④ 冲突三类均「无法登录」（与口令错误同一响应），且不改动既有用户。
@pytest.mark.parametrize(
    ("existing", "ldap_mail", "reason"),
    [
        (
            {"username": "bob", "email": "bob@corp.test", "auth_type": "local", "is_active": True},
            "bob@example.test",
            "username_conflict",
        ),
        (
            {
                "username": "Bob",
                "email": "",
                "auth_type": "ldap",
                "is_active": True,
                "tenant_id": "other",
            },
            "bob@example.test",
            "username_conflict",
        ),
        (
            {
                "username": "bob",
                "email": "bob@example.test",
                "auth_type": "ldap",
                "is_active": False,
            },
            "bob@example.test",
            "user_disabled",
        ),
        (
            {
                "username": "bob-local",
                "email": "BOB@example.test",
                "auth_type": "local",
                "is_active": True,
            },
            "bob@example.test",
            "email_conflict",
        ),
    ],
)
async def test_conflicts_are_denied_without_touching_existing_user(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    audit: RecordingAudit,
    existing: dict[str, Any],
    ldap_mail: str,
    reason: str,
) -> None:
    local_hash = hash_password("local-pw-123")
    await _seed(
        factory,
        **{
            "tenant_id": TENANT,
            "display_name": "Existing",
            "password_hash": local_hash,
            **existing,
        },
    )
    directory.add("bob", "ldap-pw", mail=ldap_mail, displayName="LDAP Bob")
    before = [
        (
            u.id,
            u.username,
            u.email,
            u.auth_type,
            u.is_active,
            u.password_hash,
            u.tenant_id,
            u.display_name,
        )
        for u in await _users(factory)
    ]

    conflict = _login(client, "bob", "ldap-pw")
    wrong_password = _login(client, "bob", "not-the-ldap-pw")

    assert conflict.status_code == wrong_password.status_code == 401
    assert _failure_body(conflict) == _failure_body(wrong_password)
    after = [
        (
            u.id,
            u.username,
            u.email,
            u.auth_type,
            u.is_active,
            u.password_hash,
            u.tenant_id,
            u.display_name,
        )
        for u in await _users(factory)
    ]
    assert after == before
    [(payload, actor)] = audit.of("user.provision_denied")
    assert payload.metadata == {"source": "ldap", "reason": reason, "tenant_id": TENANT}
    assert actor["id"] == "anonymous"
    assert audit.of("user.provisioned") == []


@pytest.mark.parametrize("username", ["u" * 31, "   "])
async def test_invalid_username_is_denied(
    factory: async_sessionmaker[AsyncSession],
    audit: RecordingAudit,
    username: str,
) -> None:
    # 登录 schema 已限长；这里直接覆盖服务层兜底（目录返回异常 uid 时）。
    async with factory() as session:
        identity = ExternalIdentity(username=username, email="", display_name="")
        assert await resolve_or_provision_ldap_user(session, identity, tenant_id=TENANT) is None
    assert await _users(factory) == []
    [(payload, _actor)] = audit.of("user.provision_denied")
    assert payload.metadata["reason"] == "username_invalid"


async def test_concurrent_first_login_integrity_error_is_denied(
    factory: async_sessionmaker[AsyncSession],
    audit: RecordingAudit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with factory() as session:

        async def racing_commit() -> None:
            raise IntegrityError("INSERT", {}, Exception("duplicate"))

        monkeypatch.setattr(session, "commit", racing_commit)
        identity = ExternalIdentity(username="eve", email="", display_name="Eve")
        assert await resolve_or_provision_ldap_user(session, identity, tenant_id=TENANT) is None
    assert await _users(factory) == []
    [(payload, _actor)] = audit.of("user.provision_denied")
    assert payload.metadata["reason"] == "username_conflict"


# ⑤ LoginACL reject / review 与 MFA 对新建用户生效（登录链不变）。
@pytest.mark.parametrize(
    ("action", "expected_code"),
    [(OverlayAclAction.REJECT, "当前无法登录"), (OverlayAclAction.REVIEW, "LOGIN_REVIEW_REQUIRED")],
)
async def test_login_acl_applies_to_provisioned_user_on_first_login(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    action: OverlayAclAction,
    expected_code: str,
) -> None:
    async with factory() as session:
        session.add(
            LoginAclModel(
                id="la-1",
                tenant_id=TENANT,
                name="first-ldap-user",
                priority=10,
                action=action,
                reviewer_subject_ids_json='["reviewer-1"]',
                subject_id="1",  # 空库首个用户 id
            )
        )
        await session.commit()
    directory.add("alice", "ldap-pw")

    response = _login(client, "alice", "ldap-pw")

    assert response.status_code == 403
    assert expected_code in response.text
    [user] = await _users(factory)
    assert (user.id, user.auth_type) == (1, "ldap")


async def test_mfa_applies_to_provisioned_user(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
) -> None:
    directory.add("alice", "ldap-pw")
    assert _login(client, "alice", "ldap-pw").status_code == 200
    async with factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        user.totp_enabled = True
        await session.commit()

    response = _login(client, "alice", "ldap-pw")

    assert response.status_code == 200
    body = response.json()
    assert body["requires_2fa"] is True and body["mfa_method"] == "totp"
    assert not body.get("access_token")


# ⑥ 审计有 user.provisioned；审计/响应不含密码与 LDAP 下游原文（DN、mail、显示名）。
async def test_audit_and_responses_carry_no_secrets_or_ldap_raw_values(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    audit: RecordingAudit,
    caplog: pytest.LogCaptureFixture,
) -> None:
    dn = directory.add(
        "alice", "ldap-pw-S3cret", mail="alice@example.test", displayName="Alice Raw"
    )
    await _seed(
        factory,
        username="carol-local",
        email="carol@example.test",
        tenant_id=TENANT,
        password_hash=hash_password("local-pw-123"),
        auth_type="local",
    )
    directory.add("carol", "ldap-pw-S3cret", mail="carol@example.test")

    ok = _login(client, "alice", "ldap-pw-S3cret")
    denied = _login(client, "carol", "ldap-pw-S3cret")

    assert ok.status_code == 200 and denied.status_code == 401
    [(payload, actor)] = audit.of("user.provisioned")
    [user] = [u for u in await _users(factory) if u.username == "alice"]
    assert payload.category == "auth"
    assert (payload.resource_type, payload.resource_id) == ("user", str(user.id))
    assert payload.metadata == {"source": "ldap", "username": "alice", "tenant_id": TENANT}
    assert actor == {"id": str(user.id), "username": "alice", "tenant_id": TENANT}
    recorded = json.dumps(
        [(p.model_dump(mode="json"), a) for p, a in audit.events], ensure_ascii=False
    )
    surfaces = [recorded, denied.text, caplog.text]
    for raw in (
        "ldap-pw-S3cret",
        SERVICE_PASSWORD,
        dn,
        "ou=people",
        "alice@example.test",
        "Alice Raw",
    ):
        for surface in surfaces:
            assert raw not in surface


# Studio 裁定：来源字段经 API 返回；内置「普通用户」基线不带资产授权与 admin。
async def test_provisioned_user_api_shows_ldap_source_and_no_connectable_assets(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
) -> None:
    async with factory() as session:
        session.add(
            Platform(id=1, name="Linux", category="host", protocols='["ssh"]', is_active=True)
        )
        session.add(
            Asset(
                id=1,
                name="prod-linux",
                address="203.0.113.10",
                platform_id=1,
                port=22,
                username="root",
                is_active=True,
                tenant_id=TENANT,
            )
        )
        await session.commit()
    directory.add("alice", "ldap-pw")
    login = _login(client, "alice", "ldap-pw")
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    me = client.get("/api/v1/auth/me", headers=headers)
    directory_items = client.get("/api/v1/users/", headers=headers)
    assets = client.get("/api/v1/assets/", headers=headers)

    assert me.status_code == 200, me.text
    assert me.json()["auth_type"] == "ldap"
    assert me.json()["is_superuser"] is False
    assert sorted(me.json()["permissions"]) == ["assets:read", "sessions:connect"]
    # B-7：默认 assets:read 不再放行用户目录；来源标签由 auth/me 与管理员目录验证。
    assert directory_items.status_code == 404
    assert directory_items.json()["detail"] == "USERS_NOT_FOUND"
    assert assets.status_code == 200, assets.text
    assert assets.json() == []
    assert client.get("/api/v1/admin/users/", headers=headers).status_code == 403

    await _seed(
        factory,
        username="root-admin",
        password_hash=hash_password("Admin-Passw0rd!"),
        tenant_id=TENANT,
        is_superuser=True,
        auth_type="local",
    )
    admin_login = _login(client, "root-admin", "Admin-Passw0rd!")
    assert admin_login.status_code == 200, admin_login.text
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}
    admin_directory = client.get("/api/v1/users/", headers=admin_headers)
    assert admin_directory.status_code == 200, admin_directory.text
    assert ("alice", "ldap") in [
        (i["username"], i["auth_type"]) for i in admin_directory.json()["items"]
    ]


# QA NO-SHIP 修复：用户名 NFKC 归一 + ASCII 白名单，目录宽松匹配不能绕过停用或冒充本地用户。
async def test_fullwidth_username_resolves_to_same_user(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    audit: RecordingAudit,
) -> None:
    directory.add("alice", "ldap-pw")

    first = _login(client, "ａｌｉｃｅ", "ldap-pw")
    second = _login(client, "alice", "ldap-pw")
    third = _login(client, "ＡＬＩＣＥ", "ldap-pw")

    assert first.status_code == second.status_code == third.status_code == 200
    [user] = await _users(factory)
    assert user.username == "alice"
    subjects = {decode_token(r.json()["access_token"])["sub"] for r in (first, second, third)}
    assert subjects == {str(user.id)}
    assert len(audit.of("user.provisioned")) == 1


async def test_disabled_user_cannot_return_via_unicode_variant(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    audit: RecordingAudit,
) -> None:
    await _seed(
        factory,
        username="alice",
        tenant_id=TENANT,
        password_hash="",
        auth_type="ldap",
        is_active=False,
    )
    directory.add("alice", "ldap-pw")

    for variant in ("alice", "ａｌｉｃｅ", "Ａlice"):
        assert _login(client, variant, "ldap-pw").status_code == 401

    [user] = await _users(factory)
    assert (user.username, user.is_active) == ("alice", False)
    reasons = {payload.metadata["reason"] for payload, _actor in audit.of("user.provision_denied")}
    assert reasons == {"user_disabled"}
    assert audit.of("user.provisioned") == []


async def test_lookalike_of_local_admin_is_rejected(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    audit: RecordingAudit,
) -> None:
    await _seed(
        factory,
        username="admin",
        email="admin@corp.test",
        tenant_id=TENANT,
        password_hash=hash_password("local-pw-123"),
        auth_type="local",
        is_superuser=True,
    )
    directory.add("admin", "ldap-pw")
    before = [
        (u.id, u.username, u.auth_type, u.is_superuser, u.password_hash)
        for u in await _users(factory)
    ]

    fullwidth = _login(client, "ａｄｍｉｎ", "ldap-pw")
    wrong_password = _login(client, "admin", "not-the-pw")

    assert fullwidth.status_code == 401
    assert _failure_body(fullwidth) == _failure_body(wrong_password)
    after = [
        (u.id, u.username, u.auth_type, u.is_superuser, u.password_hash)
        for u in await _users(factory)
    ]
    assert after == before
    [(payload, _actor)] = audit.of("user.provision_denied")
    assert payload.metadata["reason"] == "username_conflict"


@pytest.mark.parametrize("username", ["älice", "аdmin", "al ice", "alice+x", "ｶﾅ"])
async def test_non_ascii_or_disallowed_username_is_invalid(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    audit: RecordingAudit,
    username: str,
) -> None:
    # 「аdmin」首字母为西里尔字母 а（U+0430），NFKC 不会折叠为 ASCII。
    directory.add(username, "ldap-pw")

    response = _login(client, username, "ldap-pw")

    assert response.status_code == 401
    assert await _users(factory) == []
    [(payload, _actor)] = audit.of("user.provision_denied")
    assert payload.metadata["reason"] == "username_invalid"


# Design：LDAP 来源用户密码由目录管理；遗留本地 bcrypt hash 也不得本地改密/重置。
async def test_ldap_user_with_legacy_hash_cannot_change_password(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
) -> None:
    directory.add("alice", "ldap-pw")
    login = _login(client, "alice", "ldap-pw")
    assert login.status_code == 200, login.text
    legacy_hash = hash_password("Legacy-Local-Pw-1")
    async with factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        user.password_hash = legacy_hash
        await session.commit()

    response = client.post(
        "/api/v1/auth/password/change",
        json={"old_password": "Legacy-Local-Pw-1", "new_password": "Brand-New-Pw-2026!"},
        headers={"Authorization": f"Bearer {login.json()['access_token']}"},
    )

    assert response.status_code == 400
    assert response.json()["message"] == DIRECTORY_MANAGED_MESSAGE
    [user] = await _users(factory)
    assert user.password_hash == legacy_hash
    async with factory() as session:
        history = await session.scalar(select(func.count()).select_from(PasswordHistory))
    assert history == 0


async def test_reset_local_password_rejects_ldap_user(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    legacy_hash = hash_password("Legacy-Local-Pw-1")
    await _seed(
        factory, username="alice", tenant_id=TENANT, password_hash=legacy_hash, auth_type="ldap"
    )
    async with factory() as session:
        user_id = (await session.execute(select(User.id))).scalar_one()
        with pytest.raises(ValueError, match=DIRECTORY_MANAGED_MESSAGE):
            await AuthService.reset_local_password(session, user_id, "Brand-New-Pw-2026!")
        with pytest.raises(ValueError, match=DIRECTORY_MANAGED_MESSAGE):
            await AuthService.change_password(
                session, user_id, "Legacy-Local-Pw-1", "Brand-New-Pw-2026!"
            )
    [user] = await _users(factory)
    assert user.password_hash == legacy_hash


# ---- 安全热修：开关关闭时只绑定 auth_type=ldap；LDAP 用户不能走本地口令 ----


@pytest.fixture
def off_client(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr(settings, "LDAP_AUTO_PROVISION", False)
    yield client


async def _seed_local(
    factory: async_sessionmaker[AsyncSession], username: str, email: str = "", **extra: Any
) -> None:
    await _seed(
        factory,
        username=username,
        email=email,
        tenant_id=TENANT,
        password_hash=hash_password("local-pw-123"),
        auth_type="local",
        **extra,
    )


async def _seed_ldap(
    factory: async_sessionmaker[AsyncSession], username: str, email: str = "", **extra: Any
) -> None:
    await _seed(
        factory,
        username=username,
        email=email,
        tenant_id=TENANT,
        password_hash="",
        auth_type="ldap",
        **extra,
    )


def _sub(response: Any) -> str:
    return str(decode_token(response.json()["access_token"])["sub"])


async def test_directory_user_without_mail_cannot_become_local_admin(
    off_client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
) -> None:
    await _seed_local(factory, "admin", "", is_superuser=True)
    directory.add("mallory", "ldap-pw")  # 无 mail → identity.email == ""

    response = _login(off_client, "mallory", "ldap-pw")

    assert response.status_code == 401
    assert "access_token" not in response.json()
    assert [u.username for u in await _users(factory)] == ["admin"]


async def test_directory_mail_equal_to_local_user_is_rejected(
    off_client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
) -> None:
    await _seed_local(factory, "bob", "bob@corp.test")
    directory.add("bobby", "ldap-pw", mail="bob@corp.test")

    assert _login(off_client, "bobby", "ldap-pw").status_code == 401


@pytest.mark.parametrize("username", ["admin", "carol"])
async def test_directory_username_equal_to_local_user_is_rejected(
    off_client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    username: str,
) -> None:
    await _seed_local(factory, username, f"{username}@corp.test", is_superuser=username == "admin")
    directory.add(username, "ldap-pw", mail=f"{username}@corp.test")

    response = _login(off_client, username, "ldap-pw")
    wrong_password = _login(off_client, username, "not-any-pw")

    assert response.status_code == 401
    assert _failure_body(response) == _failure_body(wrong_password)
    assert _login(off_client, username, "local-pw-123").status_code == 200  # 本地登录不受影响


@pytest.mark.parametrize(
    ("seeds", "login_uid", "mail"),
    [
        # 多个 LDAP 用户同一 email
        ([("u1", "shared@corp.test"), ("u2", "shared@corp.test")], "u3", "shared@corp.test"),
        # 用户名命中一个、email 命中另一个
        ([("u1", "u1@corp.test"), ("u2", "u2@corp.test")], "u1", "u2@corp.test"),
        # 旧逻辑：空 email 命中多行 → scalar_one_or_none 抛 500
        ([("u1", ""), ("u2", "")], "u3", None),
    ],
)
async def test_ambiguous_or_empty_email_match_is_401_not_500(
    off_client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    seeds: list[tuple[str, str]],
    login_uid: str,
    mail: str | None,
) -> None:
    for username, email in seeds:
        await _seed_ldap(factory, username, email)
    if mail is None:
        directory.add(login_uid, "ldap-pw")
    else:
        directory.add(login_uid, "ldap-pw", mail=mail)

    response = _login(off_client, login_uid, "ldap-pw")
    wrong_password = _login(off_client, login_uid, "not-the-pw")

    assert response.status_code == 401
    assert _failure_body(response) == _failure_body(wrong_password)


@pytest.mark.parametrize("auto_provision", [False, True])
async def test_ldap_user_with_legacy_hash_cannot_login_with_local_password(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    monkeypatch: pytest.MonkeyPatch,
    auto_provision: bool,
) -> None:
    monkeypatch.setattr(settings, "LDAP_AUTO_PROVISION", auto_provision)
    await _seed(
        factory,
        username="dave",
        email="dave@corp.test",
        tenant_id=TENANT,
        password_hash=hash_password("Legacy-Local-Pw-1"),
        auth_type="ldap",
    )
    directory.add("dave", "ldap-pw", mail="dave@corp.test")

    assert _login(client, "dave", "Legacy-Local-Pw-1").status_code == 401
    via_ldap = _login(client, "dave", "ldap-pw")
    assert via_ldap.status_code == 200
    [user] = await _users(factory)
    assert _sub(via_ldap) == str(user.id)


async def test_ldap_user_binds_by_username_or_nonempty_email(
    off_client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
) -> None:
    await _seed_ldap(factory, "erin", "erin@corp.test")
    await _seed_ldap(factory, "frank.l", "frank@corp.test")
    directory.add("erin", "ldap-pw")  # 用户名命中，无 mail
    directory.add("frank", "ldap-pw", mail="frank@corp.test")  # email 命中

    by_username = _login(off_client, "erin", "ldap-pw")
    by_email = _login(off_client, "frank", "ldap-pw")

    assert by_username.status_code == by_email.status_code == 200
    ids = {u.username: str(u.id) for u in await _users(factory)}
    assert _sub(by_username) == ids["erin"]
    assert _sub(by_email) == ids["frank.l"]


async def test_local_user_local_login_unchanged(
    off_client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    audit: RecordingAudit,
) -> None:
    await _seed_local(factory, "grace", "grace@corp.test")

    ok = _login(off_client, "grace", "local-pw-123")

    assert ok.status_code == 200
    [user] = await _users(factory)
    assert _sub(ok) == str(user.id)
    assert audit.events == []


# ---- ldap.login_denied 审计；auth_type 忽略大小写与首尾空格 ----


@pytest.mark.parametrize(
    ("seeds", "reason"),
    [
        ([("u1", "shared@dir.test"), ("u2", "shared@dir.test")], "ambiguous_match"),
        ([], "no_local_ldap_user"),
    ],
)
async def test_off_switch_denial_writes_ldap_login_denied_audit(
    off_client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    audit: RecordingAudit,
    seeds: list[tuple[str, str]],
    reason: str,
) -> None:
    for username, email in seeds:
        await _seed_ldap(factory, username, email)
    dn = directory.add("nina", "Ldap-Pw-S3cret", mail="shared@dir.test", displayName="Nina Raw")

    denied = _login(off_client, "nina", "Ldap-Pw-S3cret")
    wrong_password = _login(off_client, "nina", "not-the-pw")

    assert denied.status_code == wrong_password.status_code == 401
    assert denied.content == wrong_password.content
    assert _failure_body(denied) == _failure_body(wrong_password)
    [(payload, actor)] = audit.events  # bind 失败（密码错）不写审计
    assert payload.event_type == "ldap.login_denied"
    assert payload.category == "auth"
    assert payload.metadata == {"reason": reason, "username": "nina", "tenant_id": TENANT}
    assert actor == {"id": "anonymous", "username": "nina", "tenant_id": TENANT}
    recorded = json.dumps(payload.model_dump(mode="json"), ensure_ascii=False) + json.dumps(actor)
    for raw in ("Ldap-Pw-S3cret", "not-the-pw", "shared@dir.test", dn, "ou=people", "Nina Raw"):
        assert raw not in recorded


@pytest.mark.parametrize("auto_provision", [False, True])
@pytest.mark.parametrize(
    "auth_type",
    ["LDAP", " ldap ", "ldap\t", "ldap\n", "ldap\r", "\tLdap\r\n"],
)
async def test_mixed_case_or_padded_ldap_auth_type_is_treated_as_ldap(
    client: TestClient,
    factory: async_sessionmaker[AsyncSession],
    directory: FakeDirectory,
    audit: RecordingAudit,
    monkeypatch: pytest.MonkeyPatch,
    auth_type: str,
    auto_provision: bool,
) -> None:
    monkeypatch.setattr(settings, "LDAP_AUTO_PROVISION", auto_provision)
    await _seed(
        factory,
        username="ivy",
        email="ivy@corp.test",
        tenant_id=TENANT,
        password_hash=hash_password("Legacy-Local-Pw-1"),
        auth_type=auth_type,
    )
    directory.add("ivy", "ldap-pw", mail="ivy@corp.test")

    assert _login(client, "ivy", "Legacy-Local-Pw-1").status_code == 401
    via_ldap = _login(client, "ivy", "ldap-pw")
    assert via_ldap.status_code == 200
    [user] = await _users(factory)
    assert _sub(via_ldap) == str(user.id)
    assert audit.of("ldap.login_denied") == audit.of("user.provision_denied") == []
