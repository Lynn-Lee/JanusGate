"""A-4：API Key 鉴权接线（X-API-Key、权限实时解析、吊销、租户隔离、脱敏）。"""
from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.core.security import create_access_token
from app.main import app
from app.models.user import ApiKey, User
from app.services.auth import AuthService


class _FakeRedis:
    async def get(self, key: str) -> None:
        del key
        return None


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
def api(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[TestClient, None]:
    monkeypatch.setattr("app.core.deps.AsyncSessionLocal", session_factory)

    async def _session() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _session
    app.dependency_overrides[get_read_db] = _session
    app.dependency_overrides[get_redis] = lambda: _FakeRedis()
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        yield client
    app.dependency_overrides.clear()


async def _seed_user(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    username: str = "alice",
    tenant_id: str = "default",
    is_superuser: bool = False,
    is_active: bool = True,
) -> User:
    async with session_factory() as session:
        user = User(
            username=username,
            password_hash="hashed",
            tenant_id=tenant_id,
            is_superuser=is_superuser,
            is_active=is_active,
            password_changed_at=datetime.now(UTC) - timedelta(days=1),
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


async def _issue_key(
    session_factory: async_sessionmaker[AsyncSession], user_id: int, name: str = "ci"
) -> dict[str, Any]:
    async with session_factory() as session:
        return await AuthService.create_api_key(session, user_id, name)


def _header(key: dict[str, Any]) -> dict[str, str]:
    return {"X-API-Key": f"{key['key_id']}:{key['secret']}"}


def _jwt_header(user: User, permissions: list[str] | None = None) -> dict[str, str]:
    token = create_access_token(
        {
            "sub": str(user.id),
            "type": "access",
            "jti": f"jti-{user.id}",
            "iat": int(datetime.now(UTC).timestamp()),
            "permissions": permissions if permissions is not None else ["assets:read", "sessions:connect"],
        }
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_valid_api_key_authenticates_with_default_permissions(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    key = await _issue_key(session_factory, user.id)

    response = api.get("/api/v1/auth/me", headers=_header(key))

    assert response.status_code == 200
    body = response.json()
    assert body["username"] == "alice"
    assert body["is_superuser"] is False
    assert set(body["permissions"]) == {"assets:read", "sessions:connect"}
    assert key["secret"] not in response.text
    async with session_factory() as session:
        stored = (
            await session.execute(select(ApiKey).where(ApiKey.key_id == key["key_id"]))
        ).scalar_one()
    assert stored.last_used_at is not None


@pytest.mark.asyncio
async def test_superuser_api_key_gets_admin_permissions_and_admin_route(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory, username="root", is_superuser=True)
    key = await _issue_key(session_factory, user.id)

    me = api.get("/api/v1/auth/me", headers=_header(key))
    assert me.status_code == 200
    assert "admin" in me.json()["permissions"]
    assert api.get("/api/v1/admin/users/", headers=_header(key)).status_code == 200


@pytest.mark.asyncio
async def test_admin_user_writes_require_login(api, session_factory) -> None:
    admin = await _seed_user(session_factory, username="root", is_superuser=True)
    key = _header(await _issue_key(session_factory, admin.id))
    jwt = _jwt_header(admin)
    users = "/api/v1/admin/users/"
    assert api.get(users, headers=key).status_code == 200

    def write(method, path, data=None):
        denied = api.request(method, path, json=data, headers=key)
        assert denied.status_code == 403 and "API Key" in denied.json()["detail"]
        result = api.request(method, path, json=data, headers=jwt)
        assert result.is_success
        return result.json()

    created = write("POST", users, {"username": "alice", "password": "Unique-9876!"})
    path = users + str(created["id"])
    assert write("PATCH", path, {"display_name": "Alice"})["display_name"] == "Alice"
    write("POST", path + "/reset-password", {"new_password": "Unique-5432!"})
    write("POST", path + "/mfa/reset")
    write("DELETE", path)
    assert api.get(users, headers=jwt).json()["total"] == 1


@pytest.mark.asyncio
async def test_regular_api_key_is_rejected_on_admin_route(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    key = await _issue_key(session_factory, user.id)

    response = api.get("/api/v1/admin/users/", headers=_header(key))
    assert response.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        "no-colon-here",
        ":secret-only",
        "key-id-only:",
        "   :   ",
    ],
)
async def test_malformed_api_key_header_is_rejected(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
    raw: str,
) -> None:
    await _seed_user(session_factory)
    response = api.get("/api/v1/auth/me", headers={"X-API-Key": raw})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_wrong_secret_and_unknown_key_id_are_rejected(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    key = await _issue_key(session_factory, user.id)

    wrong_secret = api.get(
        "/api/v1/auth/me",
        headers={"X-API-Key": f"{key['key_id']}:{'0' * 48}"},
    )
    assert wrong_secret.status_code == 401
    unknown = api.get(
        "/api/v1/auth/me",
        headers={"X-API-Key": f"{'f' * 32}:{key['secret']}"},
    )
    assert unknown.status_code == 401


@pytest.mark.asyncio
async def test_revoked_api_key_is_rejected(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    key = await _issue_key(session_factory, user.id)
    assert api.get("/api/v1/auth/me", headers=_header(key)).status_code == 200

    async with session_factory() as session:
        assert await AuthService.revoke_api_key(session, user.id, key["key_id"]) is True

    assert api.get("/api/v1/auth/me", headers=_header(key)).status_code == 401


@pytest.mark.asyncio
async def test_disabled_user_api_key_is_rejected(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory, is_active=False)
    key = await _issue_key(session_factory, user.id)

    assert api.get("/api/v1/auth/me", headers=_header(key)).status_code == 401


@pytest.mark.asyncio
async def test_missing_credentials_return_401(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_user(session_factory)
    assert api.get("/api/v1/auth/me").status_code == 401


@pytest.mark.asyncio
async def test_jwt_path_is_unchanged_and_wins_over_api_key(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    key = await _issue_key(session_factory, user.id)
    token = create_access_token(
        {
            "sub": str(user.id),
            "type": "access",
            "jti": "jti-1",
            "iat": int(datetime.now(UTC).timestamp()),
            "permissions": ["assets:read", "sessions:connect"],
        }
    )

    jwt_only = api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert jwt_only.status_code == 200
    # Authorization 存在时只走 JWT：坏的 X-API-Key 不影响，也不回退。
    both = api.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}", "X-API-Key": "bad:key"},
    )
    assert both.status_code == 200
    bad_jwt_good_key = api.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer not-a-jwt", **_header(key)},
    )
    assert bad_jwt_good_key.status_code == 401


@pytest.mark.asyncio
async def test_api_key_permissions_are_resolved_live_not_snapshotted(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    key = await _issue_key(session_factory, user.id)
    assert "admin" not in api.get("/api/v1/auth/me", headers=_header(key)).json()["permissions"]

    async with session_factory() as session:
        stored = await session.get(User, user.id)
        assert stored is not None
        stored.is_superuser = True
        await session.commit()

    assert "admin" in api.get("/api/v1/auth/me", headers=_header(key)).json()["permissions"]


@pytest.mark.asyncio
async def test_api_key_carries_owner_tenant_context(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.core.deps.AsyncSessionLocal", session_factory)
    user_a = await _seed_user(session_factory, username="alice", tenant_id="tenant-a")
    user_b = await _seed_user(session_factory, username="bob", tenant_id="tenant-b")
    key_a = await _issue_key(session_factory, user_a.id)
    key_b = await _issue_key(session_factory, user_b.id)

    async with session_factory() as session:
        context_a = await current_user(
            credentials=None, db=session, redis=_FakeRedis(), x_api_key=f"{key_a['key_id']}:{key_a['secret']}"
        )
        context_b = await current_user(
            credentials=None, db=session, redis=_FakeRedis(), x_api_key=f"{key_b['key_id']}:{key_b['secret']}"
        )
    assert context_a["tenant_id"] == "tenant-a"
    assert context_a["id"] == user_a.id
    assert context_b["tenant_id"] == "tenant-b"
    assert context_b["id"] == user_b.id
    assert "sid" not in context_a
    assert context_a["auth_method"] == "api_key"


@pytest.mark.asyncio
async def test_list_api_keys_returns_only_own_keys_without_secrets(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await _seed_user(session_factory, username="alice")
    bob = await _seed_user(session_factory, username="bob")
    alice_key = await _issue_key(session_factory, alice.id, "alice-ci")
    bob_key = await _issue_key(session_factory, bob.id, "bob-ci")

    # 管理 API Key 仅限登录会话（JWT）。
    response = api.get("/api/v1/auth/apikeys", headers=_jwt_header(alice))
    assert response.status_code == 200
    items = response.json()
    assert [item["key_id"] for item in items] == [alice_key["key_id"]]
    assert items[0]["name"] == "alice-ci"
    assert items[0]["is_active"] is True
    assert alice_key["secret"] not in response.text
    assert bob_key["key_id"] not in response.text
    assert "secret_hash" not in response.text


@pytest.mark.asyncio
async def test_revoke_endpoint_only_revokes_own_key(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    alice = await _seed_user(session_factory, username="alice")
    bob = await _seed_user(session_factory, username="bob")
    alice_key = await _issue_key(session_factory, alice.id)
    bob_key = await _issue_key(session_factory, bob.id)

    # Alice 不能吊销 Bob 的 key（用各自的登录会话）。
    cross = api.delete(f"/api/v1/auth/apikeys/{bob_key['key_id']}", headers=_jwt_header(alice))
    assert cross.status_code == 404
    assert api.get("/api/v1/auth/me", headers=_header(bob_key)).status_code == 200

    own = api.delete(f"/api/v1/auth/apikeys/{alice_key['key_id']}", headers=_jwt_header(alice))
    assert own.status_code == 200
    assert api.get("/api/v1/auth/me", headers=_header(alice_key)).status_code == 401
    missing = api.delete(f"/api/v1/auth/apikeys/{'f' * 32}", headers=_jwt_header(bob))
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_api_key_cannot_manage_credentials(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """泄露的 API Key 不能铸造新 key、管理 MFA/安全密钥/通行密钥或改密。"""

    user = await _seed_user(session_factory)
    key = await _issue_key(session_factory, user.id)
    hdr = _header(key)

    # API Key 管理自身被拒。
    assert api.post("/api/v1/auth/apikeys", json={"name": "evil"}, headers=hdr).status_code == 403
    assert api.get("/api/v1/auth/apikeys", headers=hdr).status_code == 403
    assert api.delete(f"/api/v1/auth/apikeys/{key['key_id']}", headers=hdr).status_code == 403
    # TOTP / 短信 / 邮件 MFA 管理被拒。
    assert api.post("/api/v1/auth/2fa/setup", headers=hdr).status_code == 403
    assert api.post("/api/v1/auth/2fa/verify", json={"totp_code": "123456"}, headers=hdr).status_code == 403
    assert api.post("/api/v1/auth/2fa/disable", json={"totp_code": "123456"}, headers=hdr).status_code == 403
    assert api.post("/api/v1/auth/sms-mfa/challenge", headers=hdr).status_code == 403
    assert api.post("/api/v1/auth/sms-mfa/enable", json={"code": "123456"}, headers=hdr).status_code == 403
    assert api.post("/api/v1/auth/email-mfa/challenge", headers=hdr).status_code == 403
    assert api.post("/api/v1/auth/email-mfa/disable", json={"code": "123456"}, headers=hdr).status_code == 403
    # 改密被拒。
    assert api.post(
        "/api/v1/auth/password/change",
        json={"old_password": "OldPass-123", "new_password": "NewPass-123"},
        headers=hdr,
    ).status_code == 403
    # 安全密钥 step-up / 登记 / 删除被拒（零校验的 none 分支也不可达）。
    assert api.post(
        "/api/v1/auth/security-keys/step-up",
        json={"purpose": "register"},
        headers=hdr,
    ).status_code == 403
    assert api.post("/api/v1/auth/security-keys/step-up/options", json={}, headers=hdr).status_code == 403
    assert api.post(
        "/api/v1/auth/security-keys/register/options",
        json={"step_up_token": "x" * 8},
        headers=hdr,
    ).status_code == 403
    assert api.get("/api/v1/auth/security-keys/", headers=hdr).status_code == 403
    # 通行密钥登记被拒。
    assert api.post("/api/v1/auth/passkeys/register/options", headers=hdr).status_code == 403
    assert api.get("/api/v1/auth/passkeys/", headers=hdr).status_code == 403
    # 但普通业务 API 仍可用。
    assert api.get("/api/v1/auth/me", headers=hdr).status_code == 200


@pytest.mark.asyncio
async def test_login_session_can_still_manage_credentials(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """JWT 登录会话仍可正常管理 API Key 与 TOTP（权限/服务路径不被破坏）。"""

    user = await _seed_user(session_factory)
    hdr = _jwt_header(user)

    created = api.post("/api/v1/auth/apikeys", json={"name": "ci"}, headers=hdr)
    assert created.status_code == 200
    assert created.json()["key_id"]
    listed = api.get("/api/v1/auth/apikeys", headers=hdr)
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    revoked = api.delete(f"/api/v1/auth/apikeys/{created.json()['key_id']}", headers=hdr)
    assert revoked.status_code == 200

    monkeypatch.setattr(
        "app.services.auth.AuthService.setup_totp",
        _async_return({"secret": "SECRET", "provisioning_uri": "otpauth://totp/JanusGate"}),
    )
    assert api.post("/api/v1/auth/2fa/setup", headers=hdr).status_code == 200


def _async_return(value: Any) -> Any:
    async def inner(*_args: Any, **_kwargs: Any) -> Any:
        return value

    return inner


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "authorization",
    [
        "Basic dXNlcjpwYXNz",
        "Bearer ",
        "Token abc",
        "   ",
    ],
)
async def test_non_bearer_authorization_never_falls_back_to_api_key(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
    authorization: str,
) -> None:
    user = await _seed_user(session_factory)
    key = await _issue_key(session_factory, user.id)

    response = api.get(
        "/api/v1/auth/me",
        headers={"Authorization": authorization, **_header(key)},
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_api_key_secret_never_appears_in_logs(
    api: TestClient,
    session_factory: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = await _seed_user(session_factory)
    key = await _issue_key(session_factory, user.id)

    with caplog.at_level(logging.DEBUG):
        assert api.get("/api/v1/auth/me", headers=_header(key)).status_code == 200
        assert api.get(
            "/api/v1/auth/me",
            headers={"X-API-Key": f"{key['key_id']}:wrong-secret"},
        ).status_code == 401
    assert key["secret"] not in caplog.text
    assert "wrong-secret" not in caplog.text


@pytest.mark.asyncio
async def test_verify_api_key_service_rejects_inactive_user_and_revoked(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user = await _seed_user(session_factory)
    key = await _issue_key(session_factory, user.id)
    async with session_factory() as session:
        verified = await AuthService.verify_api_key(session, key["key_id"], key["secret"])
        assert verified is not None
        assert verified.id == user.id
    async with session_factory() as session:
        assert await AuthService.verify_api_key(session, key["key_id"], "bad") is None
    async with session_factory() as session:
        stored = await session.get(User, user.id)
        assert stored is not None
        stored.is_active = False
        await session.commit()
    async with session_factory() as session:
        assert await AuthService.verify_api_key(session, key["key_id"], key["secret"]) is None


@pytest.mark.asyncio
async def test_verify_api_key_throttles_last_used_writes(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.services.auth import API_KEY_LAST_USED_THROTTLE_SECONDS

    user = await _seed_user(session_factory)
    key = await _issue_key(session_factory, user.id)

    async with session_factory() as session:
        await AuthService.verify_api_key(session, key["key_id"], key["secret"])
    async with session_factory() as session:
        first = (
            await session.execute(select(ApiKey).where(ApiKey.key_id == key["key_id"]))
        ).scalar_one()
        first_used = first.last_used_at
    assert first_used is not None

    # 窗口内的第二次认证不重写 last_used_at（避免读路由高频写事务）。
    async with session_factory() as session:
        await AuthService.verify_api_key(session, key["key_id"], key["secret"])
    async with session_factory() as session:
        second = (
            await session.execute(select(ApiKey).where(ApiKey.key_id == key["key_id"]))
        ).scalar_one()
        assert second.last_used_at == first_used

    # 超过窗口后再次认证会刷新。
    async with session_factory() as session:
        row = (
            await session.execute(select(ApiKey).where(ApiKey.key_id == key["key_id"]))
        ).scalar_one()
        row.last_used_at = datetime.now(UTC) - timedelta(
            seconds=API_KEY_LAST_USED_THROTTLE_SECONDS + 1
        )
        await session.commit()
    async with session_factory() as session:
        await AuthService.verify_api_key(session, key["key_id"], key["secret"])
    async with session_factory() as session:
        third = (
            await session.execute(select(ApiKey).where(ApiKey.key_id == key["key_id"]))
        ).scalar_one()
        assert third.last_used_at > first_used


async def test_wave3_sensitive_routes_reject_api_keys_even_for_admin(api, session_factory):
    admin = await _seed_user(session_factory, username="root", is_superuser=True)
    key = _header(await _issue_key(session_factory, admin.id))
    for method, path in (
        ("GET", "auth/sessions"), ("POST", "auth/sessions/other/revoke"),
        ("DELETE", "auth/passkeys/1"), ("DELETE", "job-center/jobs/1"),
        ("DELETE", "job-center/playbooks/1"), ("DELETE", "job-center/variables/1"),
        ("DELETE", "webhook-endpoints/1"), ("POST", "webhook-endpoints/1/test"),
        ("DELETE", "notification-subscriptions/1"), ("DELETE", "endpoints/1"),
        ("DELETE", "endpoint-rules/1"),
    ):
        denied = api.request(method, "/api/v1/" + path, headers=key)
        assert denied.status_code == 403 and "API Key" in denied.json()["detail"], path
