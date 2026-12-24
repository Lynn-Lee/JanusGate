"""鉴权异常原文不得进入响应、会话失败原因或日志。"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api import cas as cas_api
from app.api import oauth2 as oauth2_api
from app.api import saml as saml_api
from app.api.sessions.routes import get_session_gateway_service
from app.api.sessions.service import (
    ConnectionToken,
    InMemorySessionStore,
    SessionGatewayService,
    SessionStatus,
)
from app.core.database import Base
from app.core.deps import current_user
from app.core.security import encrypt_field
from app.main import app
from app.models.cas import CasProvider
from app.models.oauth2 import OAuth2Provider
from app.models.saml import SamlProvider
from app.models.user import User
from app.services.auth_public_error import AUTH_PUBLIC_ERROR_CODES, auth_public_error
from app.services.auth_type_norm import (
    AUTH_TYPE_EDGE_CHARS,
    EdgeTrim,
    normalize_auth_type,
    normalized_auth_type,
)
from app.services.oidc import oidc_service
from app.services.persisted_error_code import PERSISTED_ERROR_CODES
from app.services.safe_exception import (
    log_redacted_exception,
    public_exception_code,
    redact_sensitive_text,
)
from app.services.session_public_error import (
    JIT_GRANT_INACTIVE_CODES,
    SESSION_PUBLIC_ERROR_CODES,
    session_public_error,
)
from tests.test_oidc_api import (
    FakeDB,
    ScalarResult,
    install_admin,
    install_db,
    install_redis,
    provider,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PASSWORD = "hunter2-secret"
_PEM = "-----BEGIN PRIVATE KEY-----\nMIIEsecret\n-----END PRIVATE KEY-----"
_TOKEN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxIn0.signaturepart"
_ASSERTION = "<saml:Assertion>secret-assertion</saml:Assertion>"
_FORGED = "ACCOUNT_SUP3RS3CRET"
_SECRETS = (_PASSWORD, "MIIEsecret", _TOKEN, "secret-assertion", _FORGED)


class LeakError(ValueError):
    def __str__(self) -> str:
        return f"password={_PASSWORD} {_PEM} Bearer {_TOKEN} {_ASSERTION} {_FORGED}"


def _hidden(payload: str) -> None:
    for secret in _SECRETS:
        assert secret not in payload


def test_redaction_and_public_code_drop_secrets(caplog: pytest.LogCaptureFixture) -> None:
    raw = str(LeakError())
    cleaned = redact_sensitive_text(raw)
    for secret in (_PASSWORD, "MIIEsecret", _TOKEN, "secret-assertion"):
        assert secret not in cleaned
    userinfo = redact_sensitive_text("https://alice:s3cret@idp.example/callback")
    assert "s3cret" not in userinfo
    assert userinfo == "https://[redacted-userinfo]@idp.example/callback"
    assert redact_sensitive_text("https://idp.example/ok") == "https://idp.example/ok"
    assert auth_public_error(LeakError()) == "LeakError"
    assert auth_public_error(ValueError("Issuer 必须是 HTTPS")) == "Issuer 必须是 HTTPS"
    assert auth_public_error(ValueError(_FORGED)) == "ValueError"
    assert (
        session_public_error(ValueError("CONNECTION_TOKEN_EXPIRED")) == "CONNECTION_TOKEN_EXPIRED"
    )
    assert (
        session_public_error(PermissionError("JIT_GRANT_NOT_ACTIVE:used"))
        == "JIT_GRANT_NOT_ACTIVE:used"
    )
    assert (
        session_public_error(PermissionError("JIT_GRANT_NOT_ACTIVE:SUP3RS3CRET"))
        == "PermissionError"
    )
    assert public_exception_code(LeakError(), frozenset()) == "LeakError"

    caplog.set_level(logging.ERROR)
    log_redacted_exception(
        logging.getLogger("test.auth.exception"),
        "closed",
        LeakError(),
        allowlist=AUTH_PUBLIC_ERROR_CODES,
    )
    _hidden(caplog.text)
    unlabeled = ValueError("plain-hunter2-secret")
    log_redacted_exception(logging.getLogger("test.auth.exception"), "plain", unlabeled)
    assert "plain-hunter2-secret" not in caplog.text


def test_auth_and_session_codes_have_real_sources_and_docs() -> None:
    app_root = _REPO_ROOT / "backend" / "app"
    auth_blob = "\n".join(
        path.read_text(encoding="utf-8")
        for path in app_root.rglob("*.py")
        if path.name != "auth_public_error.py"
    )
    session_blob = "\n".join(
        path.read_text(encoding="utf-8")
        for path in app_root.rglob("*.py")
        if path.name != "session_public_error.py"
    )
    for code in AUTH_PUBLIC_ERROR_CODES:
        assert f'"{code}"' in auth_blob or f"'{code}'" in auth_blob
    for code in SESSION_PUBLIC_ERROR_CODES:
        assert f'"{code}"' in session_blob or f"'{code}'" in session_blob
    assert (
        frozenset(
            {
                "JIT_GRANT_NOT_ACTIVE:active",
                "JIT_GRANT_NOT_ACTIVE:used",
                "JIT_GRANT_NOT_ACTIVE:expired",
                "JIT_GRANT_NOT_ACTIVE:revoked",
            }
        )
        == JIT_GRANT_INACTIVE_CODES
    )
    admin = (_REPO_ROOT / "docs" / "site" / "admin.md").read_text(encoding="utf-8")
    runbook = (_REPO_ROOT / "docs" / "site" / "runbooks.md").read_text(encoding="utf-8")
    for code in AUTH_PUBLIC_ERROR_CODES:
        assert code in admin
    kept = SESSION_PUBLIC_ERROR_CODES | JIT_GRANT_INACTIVE_CODES | PERSISTED_ERROR_CODES
    for document in (admin, runbook):
        assert "LEGACY_SESSION_FAILURE" in document
        assert "幂等" in document
        match = re.search(r"failure_reason NOT IN \((.*?)\)", document, re.S)
        assert match is not None
        listed = set(re.findall(r"'([^']+)'", match.group(1)))
        assert listed == kept


def _assert_login_fail(response: Any) -> None:
    assert response.status_code == 302
    location = unquote(response.headers["location"])
    assert "无法登录" in location
    _hidden(location)
    _hidden(response.text)


def test_sso_settings_and_callbacks_hide_exception_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR)
    install_admin()

    async def reject(*_args: object, **_kwargs: object) -> None:
        raise LeakError()

    monkeypatch.setattr(oidc_service, "upsert_settings", reject)
    install_db(FakeDB())
    with TestClient(app) as client:
        saved = client.put(
            "/api/v1/auth/oidc/settings",
            json={
                "enabled": True,
                "display_name": "IdP",
                "issuer_url": "https://idp.example.com",
                "client_id": "client",
                "client_secret": "secret",
                "scopes": "openid",
            },
        )
    assert saved.status_code == 400
    assert saved.json()["detail"] == "LeakError"
    _hidden(saved.text)

    from app.services.oauth2 import oauth2_provider_service

    monkeypatch.setattr(oauth2_provider_service, "upsert_settings", reject)
    install_db(FakeDB())
    with TestClient(app) as client:
        saved = client.put(
            "/api/v1/auth/oauth2/settings",
            json={
                "enabled": False,
                "display_name": "OAuth",
                "authorization_endpoint": "https://idp.example.com/auth",
                "token_endpoint": "https://idp.example.com/token",
                "userinfo_endpoint": "https://idp.example.com/user",
                "client_id": "client",
                "client_secret": "secret",
                "scopes": "openid",
            },
        )
    assert saved.status_code == 400
    assert saved.json()["detail"] == "LeakError"
    _hidden(saved.text)

    monkeypatch.setattr(
        saml_api, "validate_sso_url", lambda _url: (_ for _ in ()).throw(LeakError())
    )
    install_db(FakeDB())
    with TestClient(app) as client:
        saved = client.put(
            "/api/v1/auth/saml/settings",
            json={
                "enabled": False,
                "display_name": "SAML",
                "sso_url": "https://idp.example.com/sso",
            },
        )
    assert saved.status_code == 400
    assert saved.json()["detail"] == "LeakError"
    _hidden(saved.text)

    monkeypatch.setattr(
        cas_api, "validate_cas_server_url", lambda _url: (_ for _ in ()).throw(LeakError())
    )
    install_db(FakeDB())
    with TestClient(app) as client:
        saved = client.put(
            "/api/v1/auth/cas/settings",
            json={
                "enabled": False,
                "display_name": "CAS",
                "server_url": "https://idp.example.com/cas",
            },
        )
    assert saved.status_code == 400
    assert saved.json()["detail"] == "LeakError"
    _hidden(saved.text)

    async def fail_redirect(**_kwargs: object) -> str:
        raise LeakError()

    install_db(FakeDB(ScalarResult(provider())))
    install_redis()
    monkeypatch.setattr(oidc_service, "build_authorization_redirect", fail_redirect)
    with TestClient(app) as client:
        _assert_login_fail(client.get("/api/v1/auth/oidc/start", follow_redirects=False))

    async def state(_redis: object, _state: str) -> dict[str, str]:
        return {
            "tenant_id": "default",
            "code_verifier": "verifier",
            "callback_url": "https://app.example/callback",
            "next": "/assets",
        }

    monkeypatch.setattr(oidc_service, "consume_state", state)
    monkeypatch.setattr(oidc_service, "exchange_code", reject)
    install_db(FakeDB(ScalarResult(provider())))
    install_redis()
    with TestClient(app) as client:
        _assert_login_fail(
            client.get("/api/v1/auth/oidc/callback?code=abc&state=state-1", follow_redirects=False)
        )

    oauth_row = OAuth2Provider(
        id="oauth-1",
        tenant_id="default",
        enabled=True,
        display_name="OAuth",
        authorization_endpoint="https://idp.example.com/auth",
        token_endpoint="https://idp.example.com/token",
        userinfo_endpoint="https://idp.example.com/user",
        client_id="client",
        client_secret_encrypted=encrypt_field("secret"),
    )
    monkeypatch.setattr(
        oauth2_api.oauth2_service,
        "build_authorization_url",
        lambda **_kwargs: (_ for _ in ()).throw(LeakError()),
    )
    install_db(FakeDB(ScalarResult(oauth_row)))
    install_redis()
    with TestClient(app) as client:
        _assert_login_fail(client.get("/api/v1/auth/oauth2/start", follow_redirects=False))

    redis = install_redis()
    redis.store[f"{oauth2_api.STATE_REDIS_PREFIX}state-1"] = json.dumps(
        {
            "tenant_id": "default",
            "provider_id": "oauth-1",
            "code_verifier": "verifier",
            "callback_url": "https://app.example/callback",
            "next": "/assets",
        }
    )
    monkeypatch.setattr(oauth2_api.oauth2_service, "exchange_code", reject)
    install_db(FakeDB(ScalarResult(oauth_row)))
    with TestClient(app) as client:
        _assert_login_fail(
            client.get(
                "/api/v1/auth/oauth2/callback?code=abc&state=state-1", follow_redirects=False
            )
        )

    saml_row = SamlProvider(
        id="saml-1",
        idp_entity_id="issuer",
        tenant_id="default",
        enabled=True,
        display_name="SAML",
        sso_url="https://idp.example.com/sso",
        certificate_pem="-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----",
    )
    monkeypatch.setattr(
        saml_api, "build_redirect_url", lambda **_kwargs: (_ for _ in ()).throw(LeakError())
    )
    install_db(FakeDB(ScalarResult(saml_row)))
    install_redis()
    with TestClient(app) as client:
        _assert_login_fail(client.get("/api/v1/auth/saml/start", follow_redirects=False))

    redis = install_redis()
    redis.store[f"{saml_api.STATE_PREFIX}relay-1"] = json.dumps(
        {
            "tenant_id": "default",
            "provider_id": "saml-1",
            "request_id": "_req",
            "acs_url": "https://app.example/acs",
            "next": "/assets",
        }
    )
    monkeypatch.setattr(
        saml_api, "parse_verified_assertion", lambda **_kwargs: (_ for _ in ()).throw(LeakError())
    )
    install_db(FakeDB(ScalarResult(saml_row)))
    with TestClient(app) as client:
        _assert_login_fail(
            client.post(
                "/api/v1/auth/saml/acs",
                data={"SAMLResponse": "YQ==", "RelayState": "relay-1"},
                follow_redirects=False,
            )
        )

    cas_row = CasProvider(
        id="cas-1",
        tenant_id="default",
        enabled=True,
        display_name="CAS",
        server_url="https://idp.example.com/cas",
    )
    monkeypatch.setattr(
        cas_api, "build_login_url", lambda **_kwargs: (_ for _ in ()).throw(LeakError())
    )
    install_db(FakeDB(ScalarResult(cas_row)))
    install_redis()
    with TestClient(app) as client:
        _assert_login_fail(client.get("/api/v1/auth/cas/start", follow_redirects=False))

    redis = install_redis()
    redis.store[f"{cas_api.STATE_PREFIX}state-1"] = json.dumps(
        {
            "tenant_id": "default",
            "provider_id": "cas-1",
            "service_url": "https://app.example/callback",
            "next": "/assets",
        }
    )

    async def cas_fail(**_kwargs: object) -> str:
        raise LeakError()

    monkeypatch.setattr(cas_api.cas_validator, "validate", cas_fail)
    install_db(FakeDB(ScalarResult(cas_row)))
    with TestClient(app) as client:
        _assert_login_fail(
            client.get(
                "/api/v1/auth/cas/callback?ticket=ST-1&state=state-1", follow_redirects=False
            )
        )
    _hidden(caplog.text)


class _Allow:
    async def evaluate(self, _request: dict[str, Any]) -> dict[str, Any]:
        return {"decision": "allow", "reason_code": "EXPLICIT_ALLOW", "obligations": {}}


class _Audit:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def publish(self, event: dict[str, Any]) -> None:
        self.events.append(event)


class _Tokens:
    def __init__(
        self, exc: BaseException | None = None, token: ConnectionToken | None = None
    ) -> None:
        self.exc = exc
        self.token = token

    async def consume(self, _token_id: str, _now: datetime) -> ConnectionToken:
        if self.exc is not None:
            raise self.exc
        assert self.token is not None
        return self.token


class _Scheduler:
    def __init__(self, release_exc: BaseException | None = None) -> None:
        self.release_exc = release_exc

    async def dispatch(self, _request: object) -> dict[str, str]:
        return {
            "connector_session_id": "connector-1",
            "connection_url": "wss://connector.example/1",
        }

    async def release(self, _connector_session_id: str) -> None:
        if self.release_exc is not None:
            raise self.release_exc


def _service(**kwargs: object) -> tuple[SessionGatewayService, InMemorySessionStore, _Audit]:
    store = InMemorySessionStore()
    audit = _Audit()
    now = datetime(2026, 10, 10, tzinfo=UTC)
    service = SessionGatewayService(
        policy_client=_Allow(),
        token_store=kwargs.get("token_store") or _Tokens(exc=LeakError()),  # type: ignore[arg-type]
        connector_scheduler=kwargs.get("scheduler") or _Scheduler(),  # type: ignore[arg-type]
        session_store=store,
        audit_sink=audit,
        now=lambda: now,
        session_id_factory=lambda: "sess-leak",
    )
    return service, store, audit


def test_session_failure_reason_and_http_detail_hide_exception_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)
    service, store, audit = _service()
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "username": "alice",
        "tenant_id": "default",
        "permissions": ["sessions:connect"],
    }
    app.dependency_overrides[get_session_gateway_service] = lambda: service
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/sessions/",
            json={
                "asset_id": "asset-1",
                "account_id": "account-1",
                "protocol": "ssh",
                "connection_token": "token-1",
            },
        )
    assert response.status_code == 400
    assert response.json()["detail"] == "LeakError"
    _hidden(response.text)
    saved = store._sessions["sess-leak"]
    assert saved.failure_reason == "LeakError"
    assert audit.events[-1]["reason_code"] == "LeakError"
    assert saved.status is SessionStatus.FAILED
    _hidden(caplog.text)

    now = datetime(2026, 10, 10, tzinfo=UTC)
    expired = ConnectionToken(
        token_id="token-1",
        subject_id="user-1",
        tenant_id="default",
        asset_id="asset-1",
        account_id="account-1",
        protocol="ssh",
        connector_id="connector-1",
        expires_at=now - timedelta(seconds=1),
    )
    service, store, audit = _service(token_store=_Tokens(token=expired))
    app.dependency_overrides[get_session_gateway_service] = lambda: service
    with TestClient(app) as client:
        allowed = client.post(
            "/api/v1/sessions/",
            json={
                "asset_id": "asset-1",
                "account_id": "account-1",
                "protocol": "ssh",
                "connection_token": "token-1",
            },
        )
    assert allowed.status_code == 400
    assert allowed.json()["detail"] == "CONNECTION_TOKEN_EXPIRED"
    assert store._sessions["sess-leak"].failure_reason == "CONNECTION_TOKEN_EXPIRED"
    assert audit.events[-1]["reason_code"] == "CONNECTION_TOKEN_EXPIRED"


@pytest.mark.asyncio
async def test_connector_release_publishes_class_name(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.ERROR)
    now = datetime(2026, 10, 10, tzinfo=UTC)
    token = ConnectionToken(
        token_id="token-1",
        subject_id="user-1",
        tenant_id="default",
        asset_id="asset-1",
        account_id="account-1",
        protocol="ssh",
        connector_id="connector-1",
        expires_at=now + timedelta(minutes=5),
    )
    service, _store, audit = _service(
        token_store=_Tokens(token=token), scheduler=_Scheduler(release_exc=LeakError())
    )
    created = await service.create_session(
        subject_id="user-1",
        tenant_id="default",
        asset_id="asset-1",
        account_id="account-1",
        protocol="ssh",
        connection_token="token-1",
        client_ip="203.0.113.10",
    )
    await service.close_session(session_id=created.id, subject_id="user-1", reason="user")
    released = [
        event for event in audit.events if event["type"] == "session.connector_release_failed"
    ]
    assert released[-1]["reason_code"] == "LeakError"
    _hidden(json.dumps(released))
    _hidden(caplog.text)


@pytest.mark.asyncio
async def test_auth_type_edge_whitespace_matches_on_sqlite() -> None:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    samples = ["ldap\t", "ldap\n", "ldap\r", " ldap ", "\tLdap\r\n", "ldap\u00a0"]
    async with factory() as session:
        for index, raw in enumerate(samples):
            session.add(
                User(
                    username=f"user{index}",
                    password_hash="hash",
                    auth_type=raw,
                )
            )
        await session.commit()
        matched = list(
            (
                await session.scalars(
                    select(User.auth_type).where(normalized_auth_type(User.auth_type) == "ldap")
                )
            ).all()
        )
    assert normalize_auth_type("ldap\u00a0") == "ldap\u00a0"
    assert normalize_auth_type("\tLdap\r\n") == "ldap"
    assert set(matched) == {"ldap\t", "ldap\n", "ldap\r", " ldap ", "\tLdap\r\n"}
    assert "ldap\u00a0" not in matched
    sqlite_sql = str(select(EdgeTrim(User.auth_type)).compile(dialect=sqlite.dialect()))
    postgres_sql = str(select(EdgeTrim(User.auth_type)).compile(dialect=postgresql.dialect()))
    assert "trim(" in sqlite_sql
    assert "char(9)" in sqlite_sql
    assert "btrim(" in postgres_sql
    assert "chr(9)" in postgres_sql
    assert AUTH_TYPE_EDGE_CHARS == " \t\r\n"

    expr = "lower(trim(auth_type, char(32) || char(9) || char(13) || char(10)))"
    async with factory() as session:
        first = await session.execute(
            text(f"UPDATE users SET auth_type = {expr} WHERE auth_type <> {expr}")
        )
        second = await session.execute(
            text(f"UPDATE users SET auth_type = {expr} WHERE auth_type <> {expr}")
        )
        await session.commit()
        stored = set((await session.scalars(select(User.auth_type))).all())
    assert first.rowcount == 5  # type: ignore[attr-defined]
    assert second.rowcount == 0  # type: ignore[attr-defined]
    assert stored == {"ldap", "ldap\u00a0"}
    await engine.dispose()
