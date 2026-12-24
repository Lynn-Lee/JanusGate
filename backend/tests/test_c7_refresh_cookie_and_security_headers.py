"""C-7（基线 S-08）：refresh HttpOnly cookie 与后端统一安全响应头。

覆盖全部令牌交付入口的 cookie 属性、cookie 刷新轮换/重用/失败清理、
query 拒绝、body 兼容、logout 清理、2FA 中间挑战不写 cookie，以及
正常/错误/health/CORS 预检的安全头与开发 docs 豁免、生产 HSTS。
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api import passkeys as passkeys_api
from app.api import security_keys as security_keys_api
from app.api.cas import TICKET_PREFIX as CAS_TICKET_PREFIX
from app.api.saml import TICKET_PREFIX as SAML_TICKET_PREFIX
from app.core.auth_cookies import (
    REFRESH_COOKIE_NAME,
    REFRESH_COOKIE_PATH,
    refresh_cookie_max_age_seconds,
)
from app.core.config import settings
from app.core.database import Base
from app.core.security import (
    bind_login_session,
    create_access_token,
    create_refresh_token,
    decode_token,
)
from app.main import app
from app.models.passkey import PasskeyCredential
from app.models.security_key import SecurityKeyCredential
from app.models.user import User
from app.services.auth import AuthService
from app.services.login_sessions import LoginSessionUnavailableError
from app.services.mfa_method import SECURITY_KEY, mfa_token_for
from app.services.oauth2 import TICKET_REDIS_PREFIX as OAUTH2_TICKET_PREFIX
from app.services.oidc import TICKET_REDIS_PREFIX as OIDC_TICKET_PREFIX
from tests.memory_redis import MemoryRedis
from tests.test_login_sessions_t78b import (
    _add_user,
    _auth,
    _bind_db,
    _install_redis,
    _login,
)

REFRESH_URL = "/api/v1/auth/token/refresh"
LOGOUT_URL = "/api/v1/auth/logout"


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


async def _setup(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    superuser: bool = True,
) -> MemoryRedis:
    _bind_db(session_factory)
    redis = _install_redis()
    await _add_user(
        session_factory, username="root", tenant_id="tenant-a", superuser=superuser
    )
    return redis


def _cookie_headers(response: Any) -> list[str]:
    return response.headers.get_list("set-cookie")


def _refresh_cookie(response: Any) -> str | None:
    for raw in _cookie_headers(response):
        if raw.startswith(f"{REFRESH_COOKIE_NAME}="):
            return raw
    return None


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _assert_common_cookie_attributes(raw: str, *, secure: bool) -> None:
    lowered = raw.lower()
    assert "httponly" in lowered
    assert "samesite=strict" in lowered
    assert f"path={REFRESH_COOKIE_PATH}".lower() in lowered
    assert f"max-age={refresh_cookie_max_age_seconds()}" in lowered
    assert ("secure" in lowered.split("; ")) is secure


@pytest.mark.asyncio
async def test_login_sets_httponly_strict_cookie_matching_refresh_lifetime(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "root", "password": "Password123!"}
        )
        assert response.status_code == 200, response.text
        raw = _refresh_cookie(response)
        assert raw is not None
        _assert_common_cookie_attributes(raw, secure=False)
        value = raw.split(";", 1)[0].split("=", 1)[1]
        assert value == response.json()["refresh_token"]
        assert decode_token(value)["type"] == "refresh"
        # cookie 生命周期与 refresh 有效期一致（默认 7 天）。
        assert refresh_cookie_max_age_seconds() == settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400


@pytest.mark.asyncio
async def test_production_cookie_is_secure_and_responses_carry_hsts(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(session_factory)
    monkeypatch.setattr(settings, "APP_ENV", "production")
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "root", "password": "Password123!"}
        )
        assert response.status_code == 200, response.text
        raw = _refresh_cookie(response)
        assert raw is not None
        _assert_common_cookie_attributes(raw, secure=True)
        assert (
            response.headers["strict-transport-security"]
            == "max-age=31536000; includeSubDomains"
        )


@pytest.mark.asyncio
async def test_totp_challenge_sets_no_cookie_and_2fa_completion_sets_one(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(session_factory, superuser=False)
    async with session_factory() as session:
        user = (
            await session.execute(User.__table__.select().where(User.username == "root"))
        ).first()
        assert user is not None
    async with session_factory() as session:
        account = await session.get(User, user.id)
        assert account is not None
        account.totp_enabled = True
        await session.commit()

    async def _verify_totp(_db: object, _user_id: int, _code: str) -> bool:
        return True

    monkeypatch.setattr(AuthService, "verify_totp", _verify_totp)
    with TestClient(app) as client:
        challenge = client.post(
            "/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "root", "password": "Password123!"}
        )
        assert challenge.status_code == 200, challenge.text
        assert challenge.json()["requires_2fa"] is True
        assert _refresh_cookie(challenge) is None
        finished = client.post(
            "/api/v1/auth/login/2fa",
            json={"two_fa_token": challenge.json()["two_fa_token"], "totp_code": "123456"},
        )
        assert finished.status_code == 200, finished.text
        raw = _refresh_cookie(finished)
        assert raw is not None
        assert raw.split(";", 1)[0].split("=", 1)[1] == finished.json()["refresh_token"]


@pytest.mark.asyncio
async def test_cookie_only_refresh_rotates_and_rewrites_cookie(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        old_jti = decode_token(issued["refresh_token"])["jti"]
        refreshed = client.post(REFRESH_URL)
        assert refreshed.status_code == 200, refreshed.text
        body = refreshed.json()
        assert decode_token(body["refresh_token"])["sid"] == sid
        assert decode_token(body["refresh_token"])["jti"] != old_jti
        assert redis.values.get(f"jwt:blacklist:{old_jti}") == "1"
        raw = _refresh_cookie(refreshed)
        assert raw is not None
        assert raw.split(";", 1)[0].split("=", 1)[1] == body["refresh_token"]
        # 再刷一次：cookie 已轮换为新 refresh，链路继续。
        again = client.post(REFRESH_URL)
        assert again.status_code == 200, again.text
        assert decode_token(again.json()["refresh_token"])["sid"] == sid


@pytest.mark.asyncio
async def test_cookie_refresh_reuse_revokes_sid_and_clears_cookie(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        sid = decode_token(issued["access_token"])["sid"]
        first = client.post(REFRESH_URL)
        assert first.status_code == 200, first.text
        reused = client.post(REFRESH_URL, json={"refresh_token": issued["refresh_token"]})
        assert reused.status_code == 401
        assert reused.json()["detail"] == "refresh_token 无效或已过期"
        assert redis.values.get(f"jwt:revoked-sid:{sid}") == "1"
        cleared = _refresh_cookie(reused)
        assert cleared is not None
        assert "max-age=0" in cleared.lower()
        assert client.get("/api/v1/auth/me", headers=_auth(first.json()["access_token"])).status_code == 401


@pytest.mark.asyncio
async def test_invalid_cookie_is_401_and_cookie_cleared(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        client.cookies.set(REFRESH_COOKIE_NAME, "not-a-jwt", domain="testserver")
        response = client.post(REFRESH_URL)
        assert response.status_code == 401
        cleared = _refresh_cookie(response)
        assert cleared is not None
        assert "max-age=0" in cleared.lower()


@pytest.mark.asyncio
async def test_query_token_is_ignored_even_when_cookie_present(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    redis = await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        # query 里放已拉黑的旧 refresh：凭据只认 cookie，query 不参与。
        refreshed = client.post(REFRESH_URL)
        assert refreshed.status_code == 200, refreshed.text
        mixed = client.post(REFRESH_URL, params={"refresh_token": issued["refresh_token"]})
        assert mixed.status_code == 200, mixed.text
        assert decode_token(mixed.json()["refresh_token"])["sid"] == (
            decode_token(issued["access_token"])["sid"]
        )
        assert f"jwt:revoked-sid:{decode_token(issued['access_token'])['sid']}" not in redis.values


@pytest.mark.asyncio
async def test_cookie_path_rejects_non_json_content_type(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        _login(client, "root")
        # 跨站表单/带 body 的 no-cors 伪造只能带非 JSON Content-Type；cookie 路径拒绝。
        # 无 body 的 no-cors POST 不带 Content-Type，跨站拦截依赖 SameSite=Strict。
        forged = client.post(REFRESH_URL, headers={"Content-Type": "text/plain"})
        assert forged.status_code == 401
        assert "access_token" not in forged.json()
        cleared = _refresh_cookie(forged)
        assert cleared is not None
        assert "max-age=0" in cleared.lower()


@pytest.mark.asyncio
async def test_json_body_refresh_still_works_without_cookie(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        client.cookies.clear()
        response = client.post(REFRESH_URL, json={"refresh_token": issued["refresh_token"]})
        assert response.status_code == 200, response.text
        assert response.json()["access_token"]
        # 成功刷新也会给浏览器写 cookie（同一契约，无副作用）。
        assert _refresh_cookie(response) is not None


@pytest.mark.asyncio
async def test_redis_failure_on_cookie_refresh_does_not_issue_and_clears_cookie(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    class DownRedis(MemoryRedis):
        async def get(self, key: str) -> str | None:
            if key.startswith("jwt:blacklist:") or key.startswith("jwt:revoked-sid:"):
                raise RedisError("down")
            return await super().get(key)

    _bind_db(session_factory)
    redis = DownRedis()
    _install_redis(redis)
    await _add_user(session_factory, username="root", tenant_id="tenant-a", superuser=True)
    with TestClient(app) as client:
        _login(client, "root")
        response = client.post(REFRESH_URL)
        assert response.status_code == 401
        assert "access_token" not in response.json()
        cleared = _refresh_cookie(response)
        assert cleared is not None
        assert "max-age=0" in cleared.lower()


@pytest.mark.asyncio
async def test_logout_clears_cookie_on_success_and_on_redis_failure(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")
        ok = client.post(LOGOUT_URL, headers=_auth(issued["access_token"]))
        assert ok.status_code == 204, ok.text
        cleared = _refresh_cookie(ok)
        assert cleared is not None
        assert "max-age=0" in cleared.lower()

        again = _login(client, "root")

        async def _unavailable(*_args: object, **_kwargs: object) -> None:
            raise LoginSessionUnavailableError("down")

        monkeypatch.setattr("app.api.auth.revoke_login_sid", _unavailable)
        failed = client.post(LOGOUT_URL, headers=_auth(again["access_token"]))
        assert failed.status_code == 503
        cleared = _refresh_cookie(failed)
        assert cleared is not None
        assert "max-age=0" in cleared.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exchange_path", "ticket_prefix"),
    [
        ("/api/v1/auth/oidc/exchange", OIDC_TICKET_PREFIX),
        ("/api/v1/auth/oauth2/exchange", OAUTH2_TICKET_PREFIX),
        ("/api/v1/auth/cas/exchange", CAS_TICKET_PREFIX),
        ("/api/v1/auth/saml/exchange", SAML_TICKET_PREFIX),
    ],
)
async def test_sso_exchange_delivering_tokens_sets_cookie(
    session_factory: async_sessionmaker[AsyncSession],
    exchange_path: str,
    ticket_prefix: str,
) -> None:
    redis = await _setup(session_factory)
    token_data = bind_login_session(
        {"sub": "1", "username": "root", "tenant_id": "tenant-a", "permissions": ["admin"]}
    )
    refresh = create_refresh_token(token_data)
    payload = {
        "kind": "tokens",
        "access_token": create_access_token(token_data),
        "refresh_token": refresh,
        "next": "/assets",
    }
    await redis.set(f"{ticket_prefix}ticket-1", json.dumps(payload), ex=120)
    with TestClient(app) as client:
        response = client.post(exchange_path, json={"ticket": "ticket-1"})
        assert response.status_code == 200, response.text
        assert response.json()["refresh_token"] == refresh
        raw = _refresh_cookie(response)
        assert raw is not None
        assert raw.split(";", 1)[0].split("=", 1)[1] == refresh
        _assert_common_cookie_attributes(raw, secure=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exchange_path", "ticket_prefix"),
    [
        ("/api/v1/auth/oidc/exchange", OIDC_TICKET_PREFIX),
        ("/api/v1/auth/oauth2/exchange", OAUTH2_TICKET_PREFIX),
        ("/api/v1/auth/cas/exchange", CAS_TICKET_PREFIX),
        ("/api/v1/auth/saml/exchange", SAML_TICKET_PREFIX),
    ],
)
async def test_sso_exchange_mfa_challenge_sets_no_cookie(
    session_factory: async_sessionmaker[AsyncSession],
    exchange_path: str,
    ticket_prefix: str,
) -> None:
    redis = await _setup(session_factory)
    payload = {"kind": "mfa", "two_fa_token": "challenge", "mfa_method": "totp", "next": "/assets"}
    await redis.set(f"{ticket_prefix}ticket-2", json.dumps(payload), ex=120)
    with TestClient(app) as client:
        response = client.post(exchange_path, json={"ticket": "ticket-2"})
        assert response.status_code == 200, response.text
        assert response.json()["requires_2fa"] is True
        assert _refresh_cookie(response) is None


@pytest.mark.asyncio
async def test_passkey_login_sets_cookie(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(session_factory, superuser=False)
    async with session_factory() as session:
        account = (
            await session.execute(User.__table__.select().where(User.username == "root"))
        ).first()
        assert account is not None
        session.add(
            PasskeyCredential(
                user_id=account.id,
                tenant_id="tenant-a",
                credential_id=b"credential-1",
                public_key_spki=b"public-key",
                sign_count=0,
                name="笔记本",
            )
        )
        await session.commit()

    def _fake_verify(**_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(sign_count=1)

    monkeypatch.setattr(passkeys_api, "verify_assertion", _fake_verify)
    with TestClient(app) as client:
        options = client.post("/api/v1/auth/passkeys/login/options", json={"tenant_id": "tenant-a", "username": "root"})
        assert options.status_code == 200, options.text
        body = options.json()
        login = client.post(
            "/api/v1/auth/passkeys/login",
            json={
                "challenge_id": body["challenge_id"],
                "credential_id": _b64url(b"credential-1"),
                "client_data_json": _b64url(b"{}"),
                "authenticator_data": _b64url(b"authdata"),
                "signature": _b64url(b"signature"),
            },
        )
        assert login.status_code == 200, login.text
        raw = _refresh_cookie(login)
        assert raw is not None
        assert raw.split(";", 1)[0].split("=", 1)[1] == login.json()["refresh_token"]


@pytest.mark.asyncio
async def test_security_key_login_sets_cookie_and_password_challenge_does_not(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(session_factory, superuser=False)
    async with session_factory() as session:
        account = (
            await session.execute(User.__table__.select().where(User.username == "root"))
        ).first()
        assert account is not None
        user_id = account.id
        session.add(
            SecurityKeyCredential(
                user_id=user_id,
                tenant_id="tenant-a",
                credential_id=b"ukey-1",
                public_key_spki=b"public-key",
                sign_count=0,
                name="办公室",
            )
        )
        await session.commit()
    async with session_factory() as session:
        loaded = await session.get(User, user_id)
        assert loaded is not None
        loaded.security_key_mfa_enabled = True
        await session.commit()
        ticket = mfa_token_for(loaded, SECURITY_KEY)

    async def _fake_verify(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(id=1)

    monkeypatch.setattr(security_keys_api, "_verify_owned_assertion", _fake_verify)
    with TestClient(app) as client:
        challenge = client.post(
            "/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "root", "password": "Password123!"}
        )
        assert challenge.status_code == 200, challenge.text
        assert challenge.json()["mfa_method"] == SECURITY_KEY
        assert _refresh_cookie(challenge) is None
        options = client.post(
            "/api/v1/auth/security-keys/login/options", json={"two_fa_token": ticket}
        )
        assert options.status_code == 200, options.text
        finished = client.post(
            "/api/v1/auth/security-keys/login",
            json={
                "two_fa_token": ticket,
                "challenge_id": options.json()["challenge_id"],
                "credential_id": _b64url(b"ukey-1"),
                "client_data_json": _b64url(b'{"type":"webauthn.get","challenge":"x"}'),
                "authenticator_data": _b64url(b"authenticator-data-bytes-0001"),
                "signature": _b64url(b"signature-bytes-0001"),
            },
        )
        assert finished.status_code == 200, finished.text
        raw = _refresh_cookie(finished)
        assert raw is not None
        assert raw.split(";", 1)[0].split("=", 1)[1] == finished.json()["refresh_token"]


@pytest.mark.asyncio
async def test_security_headers_cover_health_errors_and_auth_no_store(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        for path in ("/health", "/health/ready", "/no-such-route", "/api/v1/auth/me"):
            response = client.get(path)
            assert response.headers["x-content-type-options"] == "nosniff", path
            assert response.headers["x-frame-options"] == "DENY", path
            assert (
                response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
            ), path
            assert (
                response.headers["content-security-policy"]
                == "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            ), path
        assert client.get("/api/v1/auth/me").status_code == 401
        assert client.get("/api/v1/auth/me").headers["cache-control"] == "no-store"
        assert "cache-control" not in client.get("/health").headers
        login = client.post(
            "/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "root", "password": "Password123!"}
        )
        assert login.headers["cache-control"] == "no-store"
        assert "strict-transport-security" not in login.headers
        # 错误响应不回显 cookie 内容或令牌。
        bad = client.post(REFRESH_URL, json={"refresh_token": "garbage"})
        assert bad.status_code == 401
        assert "garbage" not in bad.text


@pytest.mark.asyncio
async def test_cors_preflight_keeps_security_headers_and_cors(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        preflight = client.options(
            "/api/v1/auth/login",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert preflight.status_code == 200, preflight.text
        assert preflight.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert preflight.headers["access-control-allow-credentials"] == "true"
        assert preflight.headers["x-content-type-options"] == "nosniff"
        assert "content-security-policy" in preflight.headers


@pytest.mark.asyncio
async def test_dev_docs_are_exempt_from_csp_but_keep_other_headers(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        docs = client.get("/docs")
        assert docs.status_code == 200
        assert "content-security-policy" not in docs.headers
        assert docs.headers["x-content-type-options"] == "nosniff"
        schema = client.get("/openapi.json")
        assert schema.status_code == 200
        assert "content-security-policy" not in schema.headers


@pytest.mark.asyncio
async def test_production_does_not_exempt_docs_and_adds_hsts_everywhere(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(session_factory)
    monkeypatch.setattr(settings, "APP_ENV", "production")
    with TestClient(app) as client:
        docs = client.get("/docs")
        assert "content-security-policy" in docs.headers
        assert docs.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"
        health = client.get("/health")
        assert health.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"

@pytest.mark.asyncio
async def test_unhandled_exception_500_carries_security_headers_without_raw_text(
    session_factory: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """真实 app 未处理异常：兜底 500 带齐安全头，不回显异常原文/堆栈。"""

    from fastapi.routing import APIRoute

    await _setup(session_factory)
    caplog.set_level(logging.ERROR, logger="app.core.security_headers")

    async def _boom() -> None:
        raise RuntimeError("secret-internal-detail")

    route = APIRoute("/_c7-test/unhandled", endpoint=_boom, methods=["GET"])
    app.router.routes.append(route)
    try:
        with TestClient(app) as client:
            response = client.get("/_c7-test/unhandled")
            assert response.status_code == 500
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.headers["x-frame-options"] == "DENY"
            assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
            assert (
                response.headers["content-security-policy"]
                == "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            )
            body = response.json()
            assert body["code"] == "INTERNAL_ERROR"
            assert "secret-internal-detail" not in response.text
            assert "Traceback" not in response.text
            # P2-3：服务端日志必须保留完整 traceback 供生产定位。
            assert "Traceback" in caplog.text
            assert "secret-internal-detail" in caplog.text
            # 正常响应头不重复。
            health = client.get("/health")
            assert len(health.headers.get_list("x-content-type-options")) == 1
            assert len(health.headers.get_list("content-security-policy")) == 1
    finally:
        app.router.routes.remove(route)


@pytest.mark.asyncio
async def test_unhandled_exception_500_in_production_carries_hsts(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.routing import APIRoute

    await _setup(session_factory)
    monkeypatch.setattr(settings, "APP_ENV", "production")

    async def _boom() -> None:
        raise RuntimeError("boom")

    route = APIRoute("/_c7-test/unhandled-prod", endpoint=_boom, methods=["GET"])
    app.router.routes.append(route)
    try:
        with TestClient(app) as client:
            response = client.get("/_c7-test/unhandled-prod")
            assert response.status_code == 500
            assert (
                response.headers["strict-transport-security"]
                == "max-age=31536000; includeSubDomains"
            )
            assert response.headers["x-content-type-options"] == "nosniff"
    finally:
        app.router.routes.remove(route)


@pytest.mark.asyncio
async def test_unhandled_exception_on_refresh_and_logout_clears_cookie(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        issued = _login(client, "root")

        async def _boom_flags(*_args: object, **_kwargs: object) -> tuple[bool, bool]:
            raise RuntimeError("redis layer exploded")

        monkeypatch.setattr("app.api.auth.read_token_block_flags", _boom_flags)
        refreshed = client.post(REFRESH_URL)
        assert refreshed.status_code == 500
        assert "redis layer exploded" not in refreshed.text
        cleared = _refresh_cookie(refreshed)
        assert cleared is not None
        assert "max-age=0" in cleared.lower()
        monkeypatch.undo()

        async def _boom_audit(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("audit layer exploded")

        monkeypatch.setattr("app.api.auth.record_logout", _boom_audit)
        logged_out = client.post(LOGOUT_URL, headers=_auth(issued["access_token"]))
        assert logged_out.status_code == 500
        assert "audit layer exploded" not in logged_out.text
        cleared = _refresh_cookie(logged_out)
        assert cleared is not None
        assert "max-age=0" in cleared.lower()


@pytest.mark.asyncio
async def test_options_and_get_on_auth_endpoints_do_not_clear_cookie(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _setup(session_factory)
    with TestClient(app) as client:
        _login(client, "root")
        preflight = client.options(
            LOGOUT_URL,
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert preflight.status_code == 200
        assert _refresh_cookie(preflight) is None
        wrong_method = client.get(LOGOUT_URL)
        assert wrong_method.status_code == 405
        assert _refresh_cookie(wrong_method) is None
        wrong_method_refresh = client.get(REFRESH_URL)
        assert wrong_method_refresh.status_code == 405
        assert _refresh_cookie(wrong_method_refresh) is None
        # cookie 仍在，POST refresh 仍可用。
        assert client.post(REFRESH_URL).status_code == 200
