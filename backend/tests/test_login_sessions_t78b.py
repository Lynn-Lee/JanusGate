"""#t78b 登录会话：8 条签发路径、真吊销、失败审计、fail-closed。"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api import auth as auth_api
from app.api import cas as cas_api
from app.api import oauth2 as oauth2_api
from app.api import oidc as oidc_api
from app.api import passkeys as passkeys_api
from app.api import saml as saml_api
from app.api import security_keys as security_keys_api
from app.api.audits.service import audit_service
from app.core import deps as deps_module
from app.core.config import settings
from app.core.database import Base, get_db, get_read_db
from app.core.deps import get_redis
from app.core.security import create_access_token, create_mfa_token, decode_token, hash_password
from app.main import app
from app.models.passkey import PasskeyCredential
from app.models.user import User
from app.services.auth import AuthService
from app.services.login_sessions import (
    list_login_sessions,
    read_token_block_flags,
    register_login_session,
    session_ttl_seconds,
)
from app.services.oauth2 import OAuth2Identity
from app.services.organization_context import OrganizationContext
from app.services.passkey_auth import b64url_encode
from tests.memory_redis import MemoryRedis
from tests.test_auth_api_and_service import FakeDB, ScalarResult, install_db, user


def _allow(*_args: object, **_kwargs: object) -> Any:
    async def inner(*_inner_args: object, **_inner_kwargs: object) -> None:
        return None

    return inner()


@pytest.fixture(autouse=True)
def stub_org_context_for_fake_db(monkeypatch: pytest.MonkeyPatch) -> None:
    # E-5d：本文件聚焦登录会话/登出，组织上下文由 test_e5d 以真库覆盖；
    # 桩为中性上下文，避免组织解析查询打乱队列式 FakeDB（不弱化会话断言）。
    async def _resolve(db: Any, *, user: User, tenant_id: str, group_ids: Any = ()) -> OrganizationContext:
        del db, tenant_id, group_ids
        return OrganizationContext(
            accessible=(),
            active_organization_id=None,
            organization_id=getattr(user, "organization_id", None),
            team_id=getattr(user, "team_id", None),
            project_id=getattr(user, "project_id", None),
        )

    monkeypatch.setattr(auth_api, "resolve_organization_context", _resolve)
    monkeypatch.setattr(deps_module, "resolve_organization_context", _resolve)


def _stub_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    async def token_data(
        db: object, account: User, *, extra: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        del db
        payload: dict[str, Any] = {
            "sub": str(account.id),
            "username": account.username,
            "tenant_id": getattr(account, "tenant_id", None) or "default",
            "permissions": ["assets:read"],
            "menu_permissions": [],
            "role_ids": [],
        }
        if extra:
            payload.update(extra)
        return payload

    monkeypatch.setattr(auth_api, "_token_data_for_user", token_data)
    monkeypatch.setattr(auth_api, "_enforce_login_acl", _allow)


def _install_redis(redis: object | None = None) -> MemoryRedis:
    store = redis if isinstance(redis, MemoryRedis) else MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: store
    return store


async def _activity(tenant_id: str = "default") -> list[Any]:
    items, _total = await audit_service.list_events(
        tenant_id=tenant_id,
        event_type=None,
        severity=None,
        limit=50,
        offset=0,
        categories=["activity"],
    )
    return items


def _blob() -> str:
    return b64url_encode(b"abcdefghij")


def _drive_password(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB())
    monkeypatch.setattr(AuthService, "authenticate", _async_value(user()))
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "correct-password"},
        )
    assert response.status_code == 200, response.text


def _drive_totp(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB(ScalarResult(user(totp_enabled=True))))
    token = create_mfa_token({"sub": "1", "username": "alice", "mfa_method": "totp"})
    monkeypatch.setattr(AuthService, "verify_totp", _async_value(True))
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/login/2fa",
            json={"two_fa_token": token, "totp_code": "123456"},
        )
    assert response.status_code == 200, response.text


def _drive_passkey(monkeypatch: pytest.MonkeyPatch, redis: MemoryRedis) -> None:
    credential = PasskeyCredential(
        id=1,
        user_id=1,
        tenant_id="default",
        credential_id=b"credential-1",
        public_key_spki=b"pk",
        sign_count=0,
        name="通行密钥",
    )
    install_db(FakeDB(ScalarResult(user()), ScalarResult(credential)))
    blob = _blob()
    redis.values["passkey:login:challenge1"] = json.dumps(
        {"challenge": blob, "username": "alice"}
    )
    monkeypatch.setattr(
        passkeys_api,
        "verify_assertion",
        lambda **_kwargs: SimpleNamespace(sign_count=2),
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/passkeys/login",
            json={
                "challenge_id": "challenge1",
                "credential_id": b64url_encode(b"credential-1"),
                "client_data_json": blob,
                "authenticator_data": blob,
                "signature": blob,
            },
        )
    assert response.status_code == 200, response.text


def _drive_security_key(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB(ScalarResult(user())))
    token = create_mfa_token({"sub": "1", "username": "alice", "mfa_method": "security_key"})
    monkeypatch.setattr(
        security_keys_api,
        "_verify_owned_assertion",
        _async_value(SimpleNamespace(id=9)),
    )
    monkeypatch.setattr(security_keys_api, "_enforce_login_acl", _allow)
    blob = _blob()
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/security-keys/login",
            json={
                "two_fa_token": token,
                "challenge_id": "challenge1",
                "credential_id": blob,
                "client_data_json": blob,
                "authenticator_data": blob,
                "signature": blob,
            },
        )
    assert response.status_code == 200, response.text


def _drive_oidc(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB())

    class _Oidc:
        async def consume_state(self, redis: object, state: str) -> dict[str, str]:
            del redis, state
            return {
                "tenant_id": "default",
                "code_verifier": "verifier",
                "callback_url": "http://testserver/callback",
                "next": "/assets",
            }

        async def get_provider(self, db: object, tenant_id: str) -> SimpleNamespace:
            del db, tenant_id
            return SimpleNamespace(id="oidc-1")

        async def exchange_code(self, **_kwargs: object) -> dict[str, str]:
            return {"email": "alice@example.test"}

        async def find_user_by_email(self, db: object, tenant_id: str, email: str) -> User:
            del db, tenant_id, email
            return user()

        async def store_login_ticket(self, redis: MemoryRedis, payload: dict[str, object]) -> str:
            await redis.set("oidc:ticket:t1", json.dumps(payload), ex=60)
            return "t1"

    monkeypatch.setattr(oidc_api, "oidc_service", _Oidc())
    monkeypatch.setattr(oidc_api, "is_fully_configured", lambda _provider: True)
    monkeypatch.setattr(oidc_api, "_enforce_login_acl", _allow)
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/auth/oidc/callback",
            params={"code": "c1", "state": "st"},
            follow_redirects=False,
        )
    assert response.status_code == 302, response.text
    assert "ticket=" in response.headers["location"]


def _drive_oauth2(monkeypatch: pytest.MonkeyPatch, redis: MemoryRedis) -> None:
    install_db(FakeDB(ScalarResult(user(email="alice@example.test"))))
    redis.values["oauth2:state:st"] = json.dumps(
        {
            "tenant_id": "default",
            "provider_id": "p1",
            "code_verifier": "verifier",
            "callback_url": "http://testserver/api/v1/auth/oauth2/callback",
            "next": "/assets",
        }
    )

    async def get_provider(_db: object, _tenant_id: str) -> SimpleNamespace:
        return SimpleNamespace(id="p1")

    async def exchange_code(**_kwargs: object) -> OAuth2Identity:
        return OAuth2Identity(email="alice@example.test")

    monkeypatch.setattr(oauth2_api.oauth2_provider_service, "get_provider", get_provider)
    monkeypatch.setattr(oauth2_api.oauth2_provider_service, "to_config", lambda provider: provider)
    monkeypatch.setattr(oauth2_api.oauth2_service, "exchange_code", exchange_code)
    monkeypatch.setattr(oauth2_api, "_enforce_login_acl", _allow)
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/auth/oauth2/callback",
            params={"code": "c1", "state": "st"},
            follow_redirects=False,
        )
    assert response.status_code == 302, response.text
    assert "ticket=" in response.headers["location"]


def _drive_cas(monkeypatch: pytest.MonkeyPatch, redis: MemoryRedis) -> None:
    install_db(FakeDB(ScalarResult(user())))
    redis.values["cas:state:st"] = json.dumps(
        {
            "tenant_id": "default",
            "provider_id": "c1",
            "service_url": "http://testserver/api/v1/auth/cas/callback",
            "next": "/assets",
        }
    )

    async def get_provider(_db: object, _tenant_id: str) -> SimpleNamespace:
        return SimpleNamespace(id="c1", server_url="https://cas.example.test/cas")

    class _Validator:
        async def validate(self, *, server_url: str, service_url: str, ticket: str) -> str:
            del server_url, service_url, ticket
            return "alice"

    monkeypatch.setattr(cas_api, "_get_provider", get_provider)
    monkeypatch.setattr(cas_api, "cas_validator", _Validator())
    monkeypatch.setattr(cas_api, "_enforce_login_acl", _allow)
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/auth/cas/callback",
            params={"ticket": "ST-1", "state": "st"},
            follow_redirects=False,
        )
    assert response.status_code == 302, response.text
    assert "ticket=" in response.headers["location"]


def _drive_saml(monkeypatch: pytest.MonkeyPatch, redis: MemoryRedis) -> None:
    install_db(FakeDB(ScalarResult(user())))
    redis.values["saml:state:relay1"] = json.dumps(
        {
            "tenant_id": "default",
            "provider_id": "s1",
            "request_id": "req-1",
            "acs_url": "http://testserver/api/v1/auth/saml/acs",
            "next": "/assets",
        }
    )

    async def get_provider(_db: object, _tenant_id: str) -> SimpleNamespace:
        return SimpleNamespace(id="s1", tenant_id="default", certificate_pem="cert",
                               enabled=True, idp_entity_id="issuer")

    monkeypatch.setattr(saml_api, "_get_provider", get_provider)
    monkeypatch.setattr(saml_api, "parse_verified_assertion", lambda **_kwargs: SimpleNamespace(
        username="alice", assertion_id="a", ttl_seconds=300,
    ))
    monkeypatch.setattr(saml_api, "_enforce_login_acl", _allow)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/saml/acs",
            data={
                "SAMLResponse": base64.b64encode(b"<Response/>").decode(),
                "RelayState": "relay1",
            },
            follow_redirects=False,
        )
    assert response.status_code == 302, response.text
    assert "ticket=" in response.headers["location"]


def _async_value(value: Any) -> Any:
    async def inner(*_args: object, **_kwargs: object) -> Any:
        return value

    return inner


DRIVERS = {
    "password": lambda monkeypatch, redis: _drive_password(monkeypatch),
    "totp": lambda monkeypatch, redis: _drive_totp(monkeypatch),
    "passkey": _drive_passkey,
    "security_key": lambda monkeypatch, redis: _drive_security_key(monkeypatch),
    "oidc": lambda monkeypatch, redis: _drive_oidc(monkeypatch),
    "oauth2": _drive_oauth2,
    "cas": _drive_cas,
    "saml": _drive_saml,
}


@pytest.mark.parametrize("method", list(DRIVERS))
async def test_each_login_path_registers_one_session_and_success_event(
    method: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    redis = _install_redis()
    _stub_tokens(monkeypatch)
    DRIVERS[method](monkeypatch, redis)

    sessions = await list_login_sessions(redis, tenant_id="default")  # type: ignore[arg-type]
    assert len(sessions) == 1
    assert sessions[0]["method"] == method
    assert sessions[0]["username"] == "alice"
    events = [item for item in await _activity() if item.event_type == "auth.login.succeeded"]
    assert len(events) == 1
    assert events[0].metadata["method"] == method
    assert events[0].metadata["sid"] == sessions[0]["sid"]
    assert events[0].metadata["status"] == "completed"
    assert "password" not in events[0].metadata
    assert "user_agent" in events[0].metadata


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def _bind_db(factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db


async def _add_user(
    factory: async_sessionmaker[AsyncSession],
    *,
    username: str,
    tenant_id: str,
    superuser: bool,
) -> None:
    async with factory() as session:
        session.add(
            User(
                username=username,
                password_hash=hash_password("Password123!"),
                is_active=True,
                is_superuser=superuser,
                tenant_id=tenant_id,
            )
        )
        await session.commit()


def _login(client: TestClient, username: str, tenant_id: str = "tenant-a") -> dict[str, Any]:
    response = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": tenant_id, "username": username, "password": "Password123!"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_revoke_kills_only_that_sid_access_and_refresh(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _bind_db(session_factory)
    redis = _install_redis()
    await _add_user(session_factory, username="root", tenant_id="tenant-a", superuser=True)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        first = _login(client, "root")
        second = _login(client, "root")
        first_sid = decode_token(first["access_token"])["sid"]
        second_sid = decode_token(second["access_token"])["sid"]
        assert first_sid != second_sid
        listed = client.get("/api/v1/audits/login-sessions", headers=_auth(second["access_token"]))
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert body["total"] == 2
        current = [item for item in body["items"] if item["current"]]
        assert len(current) == 1
        assert current[0]["sid"] == second_sid
        revoked = client.post(
            f"/api/v1/audits/login-sessions/{first_sid}/revoke",
            headers=_auth(second["access_token"]),
        )
        assert revoked.status_code == 204, revoked.text
        assert client.get("/api/v1/auth/me", headers=_auth(first["access_token"])).status_code == 401
        refreshed = client.post(
            "/api/v1/auth/token/refresh",
            json={"refresh_token": first["refresh_token"]},
        )
        assert refreshed.status_code == 401
        assert client.get("/api/v1/auth/me", headers=_auth(second["access_token"])).status_code == 200
        still = client.get("/api/v1/audits/login-sessions", headers=_auth(second["access_token"]))
        assert still.json()["total"] == 1
        assert still.json()["items"][0]["sid"] == second_sid
    events = [item for item in await _activity("tenant-a") if item.event_type == "auth.session.revoked"]
    assert len(events) == 1
    assert events[0].metadata["sid"] == first_sid
    assert events[0].metadata["operator_username"] == "root"
    assert redis.values.get(f"jwt:revoked-sid:{first_sid}") == "1"
    assert f"jwt:revoked-sid:{second_sid}" not in redis.values


@pytest.mark.asyncio
async def test_logout_revokes_access_and_refresh(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _bind_db(session_factory)
    _install_redis()
    await _add_user(session_factory, username="root", tenant_id="tenant-a", superuser=True)
    with TestClient(app) as client:
        issued = _login(client, "root")
        logout = client.post("/api/v1/auth/logout", headers=_auth(issued["access_token"]))
        assert logout.status_code == 204, logout.text
        assert client.get("/api/v1/auth/me", headers=_auth(issued["access_token"])).status_code == 401
        refreshed = client.post(
            "/api/v1/auth/token/refresh",
            json={"refresh_token": issued["refresh_token"]},
        )
        assert refreshed.status_code == 401
    events = [item for item in await _activity("tenant-a") if item.event_type == "auth.logout"]
    assert len(events) == 1
    assert events[0].metadata["sid"] == decode_token(issued["access_token"])["sid"]


@pytest.mark.asyncio
async def test_refresh_reuses_sid_and_does_not_duplicate_the_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _bind_db(session_factory)
    redis = _install_redis()
    await _add_user(session_factory, username="root", tenant_id="tenant-a", superuser=True)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        assert decode_token(issued["refresh_token"])["sid"] == sid
        session_key = f"login-session:{sid}"
        index_key = "login-session-index:tenant-a"
        session_writes = [
            key for key in redis.values if key.startswith("login-session:") and "index" not in key
        ]
        redis.ttls[session_key] = 1
        redis.ttls[index_key] = 1
        refreshed = client.post(
            "/api/v1/auth/token/refresh",
            json={"refresh_token": issued["refresh_token"]},
        )
        assert refreshed.status_code == 200, refreshed.text
        assert decode_token(refreshed.json()["access_token"])["sid"] == sid
        assert decode_token(refreshed.json()["refresh_token"])["sid"] == sid
        later = [
            key for key in redis.values if key.startswith("login-session:") and "index" not in key
        ]
        assert later == session_writes
        assert redis.ttls[session_key] == session_ttl_seconds()
        assert redis.ttls[index_key] == session_ttl_seconds()
        listed = client.get(
            "/api/v1/audits/login-sessions",
            headers=_auth(refreshed.json()["access_token"]),
        )
        assert listed.json()["total"] == 1
        assert listed.json()["items"][0]["sid"] == sid
        assert listed.json()["items"][0]["current"] is True


@pytest.mark.asyncio
async def test_refresh_after_session_key_expiry_lets_admin_revoke_access_and_refresh(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _bind_db(session_factory)
    redis = _install_redis()
    await _add_user(session_factory, username="root", tenant_id="tenant-a", superuser=True)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        redis.values.pop(f"login-session:{sid}")
        refreshed = client.post(
            "/api/v1/auth/token/refresh",
            json={"refresh_token": issued["refresh_token"]},
        )
        assert refreshed.status_code == 200, refreshed.text
        access = refreshed.json()["access_token"]
        renewed = refreshed.json()["refresh_token"]
        assert decode_token(access)["sid"] == sid
        listed = client.get("/api/v1/audits/login-sessions", headers=_auth(access))
        assert listed.status_code == 200, listed.text
        assert any(item["sid"] == sid for item in listed.json()["items"])
        revoked = client.post(
            f"/api/v1/audits/login-sessions/{sid}/revoke",
            headers=_auth(access),
        )
        assert revoked.status_code == 204, revoked.text
        assert client.get("/api/v1/auth/me", headers=_auth(issued["access_token"])).status_code == 401
        assert client.get("/api/v1/auth/me", headers=_auth(access)).status_code == 401
        assert (
            client.post(
                "/api/v1/auth/token/refresh",
                json={"refresh_token": issued["refresh_token"]},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/v1/auth/token/refresh",
                json={"refresh_token": renewed},
            ).status_code
            == 401
        )


@pytest.mark.asyncio
async def test_legacy_refresh_without_sid_appears_in_the_list_and_can_be_revoked(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _bind_db(session_factory)
    _install_redis()
    await _add_user(session_factory, username="root", tenant_id="tenant-a", superuser=True)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        issued = _login(client, "root")
        original_sid = decode_token(issued["access_token"])["sid"]
        legacy_claims = decode_token(issued["refresh_token"])
        legacy_claims.pop("sid")
        legacy = jwt.encode(legacy_claims, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
        refreshed = client.post(
            "/api/v1/auth/token/refresh",
            json={"refresh_token": legacy},
        )
        assert refreshed.status_code == 200, refreshed.text
        access = refreshed.json()["access_token"]
        renewed = refreshed.json()["refresh_token"]
        sid = decode_token(access)["sid"]
        assert sid
        assert sid != original_sid
        assert decode_token(renewed)["sid"] == sid
        listed = client.get("/api/v1/audits/login-sessions", headers=_auth(access))
        assert listed.status_code == 200, listed.text
        assert any(item["sid"] == sid for item in listed.json()["items"])
        revoked = client.post(
            f"/api/v1/audits/login-sessions/{sid}/revoke",
            headers=_auth(issued["access_token"]),
        )
        assert revoked.status_code == 204, revoked.text
        assert client.get("/api/v1/auth/me", headers=_auth(access)).status_code == 401
        assert (
            client.post(
                "/api/v1/auth/token/refresh",
                json={"refresh_token": renewed},
            ).status_code
            == 401
        )


def test_login_failure_audits_hide_secrets_and_match_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(AuthService, "authenticate", _async_value(None))
    monkeypatch.setattr(auth_api, "_enforce_login_acl", _allow)
    password = "S3cret-Password!"

    def post(db: FakeDB) -> Any:
        install_db(db)
        _install_redis()
        with TestClient(app) as client:
            return client.post(
                "/api/v1/auth/login",
                json={"username": "alice", "password": password},
            )

    missing = post(FakeDB(ScalarResult(None), ScalarResult(None)))
    existing = post(FakeDB(ScalarResult(None), ScalarResult("tenant-z")))
    assert missing.status_code == 401
    assert missing.json() == existing.json()
    assert missing.json()["detail"] == "用户名或密码错误"
    assert password not in missing.text
    assert password not in existing.text


@pytest.mark.parametrize(("username", "claimed", "expected"), [
    ("alice", "tenant-b", "tenant-a"),
    ("missing", "tenant-b", "default"),
    ("alice", "unknown-tenant", "tenant-a"),
    ("missing", "unknown-tenant", "default"),
])
async def test_failed_login_uses_account_tenant(session_factory, username, claimed, expected):
    _bind_db(session_factory)
    _install_redis()
    await _add_user(session_factory, username="alice", tenant_id="tenant-a", superuser=False)
    await _add_user(session_factory, username="bob", tenant_id="tenant-b", superuser=False)
    with TestClient(app) as client:
        denied = client.post("/api/v1/auth/login", json={
            "username": username, "password": "wrong-password", "tenant_id": claimed,
        })
    assert denied.status_code == 401
    [event] = await _activity(expected)
    assert event.event_type == "auth.login.failed"
    assert event.metadata["claimed_tenant_id"] == claimed
    assert not await _activity(claimed)


@pytest.mark.asyncio
async def test_login_failure_events_do_not_store_password_or_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(AuthService, "authenticate", _async_value(None))
    monkeypatch.setattr(auth_api, "_enforce_login_acl", _allow)
    install_db(FakeDB(ScalarResult(None), ScalarResult("tenant-z")))
    _install_redis()
    password = "S3cret-Password!"
    with TestClient(app) as client:
        denied = client.post(
            "/api/v1/auth/login",
            json={"tenant_id": "claimed", "username": "alice", "password": password},
        )
    assert denied.status_code == 401
    failed = [item for item in await _activity("tenant-z") if item.event_type == "auth.login.failed"]
    assert len(failed) == 1
    dumped = json.dumps(failed[0].metadata)
    assert password not in dumped
    assert failed[0].metadata["attempted_username"] == "alice"
    assert failed[0].metadata["claimed_tenant_id"] == "claimed"
    assert failed[0].metadata["method"] == "password"
    assert "reason" not in failed[0].metadata
    assert failed[0].actor_id == "anonymous"
    default_events = await _activity("default")
    assert all(item.event_type != "auth.login.failed" for item in default_events)

    code = "654321"
    for method, detail in (
        ("totp", "TOTP 验证码错误"),
        ("sms", "验证码错误"),
        ("email", "验证码错误"),
    ):
        install_db(FakeDB(ScalarResult(user(totp_enabled=True, tenant_id="tenant-z"))))
        token = create_mfa_token({"sub": "1", "username": "alice", "mfa_method": method})
        monkeypatch.setattr(AuthService, "verify_totp", _async_value(False))
        monkeypatch.setattr(auth_api, "consume_sms_code", _async_value(False))
        monkeypatch.setattr(auth_api, "consume_email_code", _async_value(False))
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/auth/login/2fa",
                json={"two_fa_token": token, "totp_code": code},
            )
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == detail
        assert code not in response.text
    events = [item for item in await _activity("tenant-z") if item.event_type == "auth.login.failed"]
    assert [item.metadata["method"] for item in events] == ["password", "totp", "sms", "email"]
    for item in events:
        dumped = json.dumps(item.metadata)
        assert password not in dumped
        assert code not in dumped


@pytest.mark.asyncio
async def test_invalid_mfa_token_and_security_key_requirement_are_not_login_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_redis()
    _stub_tokens(monkeypatch)
    with TestClient(app) as client:
        invalid = client.post(
            "/api/v1/auth/login/2fa",
            json={"two_fa_token": "not-a-token", "totp_code": "123456"},
        )
    assert invalid.status_code == 401
    install_db(FakeDB(ScalarResult(user(security_key_mfa_enabled=True))))
    token = create_mfa_token({"sub": "1", "username": "alice", "mfa_method": "totp"})
    with TestClient(app) as client:
        blocked = client.post(
            "/api/v1/auth/login/2fa",
            json={"two_fa_token": token, "totp_code": "123456"},
        )
    assert blocked.status_code == 401
    assert blocked.json()["detail"] == "无法登录"
    assert await _activity() == []


def test_redis_down_rejects_login_and_does_not_allow_a_revoked_sid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DownRedis(MemoryRedis):
        async def get(self, key: str) -> str | None:
            raise RedisError("down")

        async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
            raise RedisError("down")

    _stub_tokens(monkeypatch)
    install_db(FakeDB())
    monkeypatch.setattr(AuthService, "authenticate", _async_value(user()))
    app.dependency_overrides[get_redis] = lambda: DownRedis()
    with TestClient(app) as client:
        denied = client.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "correct-password"},
        )
    assert denied.status_code == 503
    assert denied.json()["detail"] == "暂时无法登录"

    store = _install_redis()
    install_db(FakeDB())
    with TestClient(app) as client:
        issued = client.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "correct-password"},
        )
        assert issued.status_code == 200, issued.text
        token = issued.json()["access_token"]
        sid = decode_token(token)["sid"]
        store.values[f"jwt:revoked-sid:{sid}"] = "1"
        assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 401
        app.dependency_overrides[get_redis] = lambda: DownRedis()
        assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 401


@pytest.mark.asyncio
async def test_login_sessions_page_newest_first_without_gaps_or_other_tenants(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from datetime import UTC, datetime, timedelta

    _bind_db(session_factory)
    redis = _install_redis()
    await _add_user(session_factory, username="root", tenant_id="tenant-a", superuser=True)
    await _add_user(session_factory, username="other", tenant_id="tenant-b", superuser=True)
    base = datetime(2026, 10, 1, tzinfo=UTC)
    root = SimpleNamespace(id=1, username="root", tenant_id="tenant-a")
    foreign = SimpleNamespace(id=2, username="other", tenant_id="tenant-b")
    for index in range(3):
        await register_login_session(
            redis,  # type: ignore[arg-type]
            sid=f"old-{index}",
            user=root,  # type: ignore[arg-type]
            method="password",
            ip="10.0.0.1",
            user_agent="ua",
            issued_at=base + timedelta(minutes=index),
        )
    await register_login_session(
        redis,  # type: ignore[arg-type]
        sid="foreign-sid",
        user=foreign,  # type: ignore[arg-type]
        method="password",
        ip="10.9.9.9",
        user_agent="ua",
        issued_at=base + timedelta(days=1),
    )
    with TestClient(app) as client:
        admin = _login(client, "root")
        access = admin["access_token"]
        login_sid = decode_token(access)["sid"]
        first = client.get(
            "/api/v1/audits/login-sessions",
            params={"limit": 2, "offset": 0},
            headers=_auth(access),
        )
        second = client.get(
            "/api/v1/audits/login-sessions",
            params={"limit": 2, "offset": 2},
            headers=_auth(access),
        )
        empty = client.get(
            "/api/v1/audits/login-sessions",
            params={"limit": 2, "offset": 4},
            headers=_auth(access),
        )
        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        page_one = first.json()["items"]
        page_two = second.json()["items"]
        assert first.json()["total"] == 4
        assert second.json()["total"] == 4
        assert empty.json()["items"] == []
        assert [item["sid"] for item in page_one] == [login_sid, "old-2"]
        assert [item["sid"] for item in page_two] == ["old-1", "old-0"]
        issued = [item["issued_at"] for item in page_one + page_two]
        assert issued == sorted(issued, reverse=True)
        seen = [item["sid"] for item in page_one + page_two]
        assert len(seen) == len(set(seen)) == 4
        assert "foreign-sid" not in seen

        other = _login(client, "other", "tenant-b")
        other_sid = decode_token(other["access_token"])["sid"]
        listed = client.get(
            "/api/v1/audits/login-sessions",
            params={"limit": 2, "offset": 0},
            headers=_auth(other["access_token"]),
        )
        assert listed.status_code == 200, listed.text
        assert listed.json()["total"] == 2
        assert [item["sid"] for item in listed.json()["items"]] == [other_sid, "foreign-sid"]
        rest = client.get(
            "/api/v1/audits/login-sessions",
            params={"limit": 2, "offset": 2},
            headers=_auth(other["access_token"]),
        )
        assert rest.json()["items"] == []


@pytest.mark.asyncio
async def test_cross_tenant_revoke_is_404_and_non_admin_is_403(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _bind_db(session_factory)
    _install_redis()
    await _add_user(session_factory, username="root", tenant_id="tenant-a", superuser=True)
    await _add_user(session_factory, username="other", tenant_id="tenant-b", superuser=True)
    await _add_user(session_factory, username="alice", tenant_id="tenant-a", superuser=False)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        admin = _login(client, "root")
        other = _login(client, "other", "tenant-b")
        member = _login(client, "alice")
        other_sid = decode_token(other["access_token"])["sid"]
        member_sid = decode_token(member["access_token"])["sid"]
        listed = client.get("/api/v1/audits/login-sessions", headers=_auth(admin["access_token"]))
        assert listed.status_code == 200
        sids = {item["sid"] for item in listed.json()["items"]}
        assert other_sid not in sids
        assert member_sid in sids
        hidden = client.post(
            f"/api/v1/audits/login-sessions/{other_sid}/revoke",
            headers=_auth(admin["access_token"]),
        )
        assert hidden.status_code == 404
        forbidden = client.post(
            f"/api/v1/audits/login-sessions/{member_sid}/revoke",
            headers=_auth(member["access_token"]),
        )
        assert forbidden.status_code == 403
        missing = client.post(
            "/api/v1/audits/login-sessions/missing-sid/revoke",
            headers=_auth(admin["access_token"]),
        )
        assert missing.status_code == 404
        assert client.get("/api/v1/auth/me", headers=_auth(other["access_token"])).status_code == 200


@pytest.mark.asyncio
async def test_attempted_username_is_truncated_and_cluster_reads_are_separate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.login_sessions import record_login_failed

    await record_login_failed(
        username="u" * 200,
        method="password",
        ip="127.0.0.1",
        tenant_id="default",
    )
    events = await _activity()
    assert len(events[0].actor_username) == 120
    assert len(events[0].metadata["attempted_username"]) == 120

    class RecordingRedis:
        def __init__(self) -> None:
            self.pipeline_calls = 0
            self.gets: list[str] = []

        def pipeline(self, transaction: bool = False) -> RecordingRedis:
            del transaction
            self.pipeline_calls += 1
            return self

        def get(self, key: str) -> RecordingRedis:
            self.gets.append(key)
            return self

        async def execute(self) -> tuple[None, None]:
            return None, None

    single = RecordingRedis()
    monkeypatch.setattr(settings, "REDIS_MODE", "single")
    assert await read_token_block_flags(single, jti="jti-1", sid="sid-1") == (False, False)  # type: ignore[arg-type]
    assert single.pipeline_calls == 1

    clustered = RecordingRedis()
    monkeypatch.setattr(settings, "REDIS_MODE", "cluster")

    async def direct_get(key: str) -> None:
        clustered.gets.append(f"direct:{key}")
        return None

    clustered.get = direct_get  # type: ignore[method-assign]
    assert await read_token_block_flags(clustered, jti="jti-1", sid="sid-1") == (False, False)  # type: ignore[arg-type]
    assert clustered.pipeline_calls == 0
    assert clustered.gets == [
        "direct:jwt:blacklist:jti-1",
        "direct:jwt:revoked-sid:sid-1",
    ]


def test_logout_without_sid_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_tokens(monkeypatch)
    account = user()
    empty_groups = ScalarResult(None, values=[])
    install_db(
        FakeDB(
            ScalarResult(account),
            ScalarResult(account),
            empty_groups,
            ScalarResult(account),
            ScalarResult(None),
        )
    )
    _install_redis()
    token = create_access_token(
        {
            "sub": "1",
            "username": "alice",
            "permissions": ["assets:read"],
            "menu_permissions": ["dashboard", "assets", "sessions"],
            "perm_ver": 0,
            "org_ctx": None,
        }
    )
    with TestClient(app) as client:
        logout = client.post("/api/v1/auth/logout", headers=_auth(token))
        assert logout.status_code == 204, logout.text
        assert client.get("/api/v1/auth/me", headers=_auth(token)).status_code == 200


async def test_self_sessions_are_owner_scoped(session_factory):
    _bind_db(session_factory)
    _install_redis()
    for name in ("alice", "bob"):
        await _add_user(session_factory, username=name, tenant_id="tenant-a", superuser=False)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        first = _login(client, "alice")["access_token"]
        other = _login(client, "bob")["access_token"]
        current = _auth(_login(client, "alice")["access_token"])
        path = "/api/v1/auth/sessions"
        page = client.get(path, headers=current).json()
        assert page["total"] == 2
        assert {row["username"] for row in page["items"]} == {"alice"}
        assert sum(row["current"] for row in page["items"]) == 1
        for token, expected in ((other, 404), (first, 204)):
            sid = decode_token(token)["sid"]
            assert client.post(f"{path}/{sid}/revoke", headers=current).status_code == expected
        assert client.get("/api/v1/auth/me", headers=_auth(first)).status_code == 401
