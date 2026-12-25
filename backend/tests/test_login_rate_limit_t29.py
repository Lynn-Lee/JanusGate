"""#t29 登录限流：用户名失败次数、IP 全部尝试、429 逐字节一致、审计合并。"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.exceptions import RedisError
from starlette.requests import Request

from app.api import auth as auth_api
from app.api import cas as cas_api
from app.api import oauth2 as oauth2_api
from app.api import oidc as oidc_api
from app.api import saml as saml_api
from app.api import security_keys as security_keys_api
from app.api.audits.service import audit_service
from app.core.config import Settings, settings
from app.core.database import get_db, get_read_db
from app.core.deps import get_redis
from app.core.security import create_mfa_token
from app.main import app
from app.observability.metrics import metrics_registry
from app.services.auth import AuthService
from app.services.client_address import parse_trusted_proxy_cidrs, resolve_client_ip
from app.services.login_rate_limit import (
    RATE_LIMIT_DETAIL,
    WINDOW_SECONDS,
    ip_rate_key,
    normalize_login_username,
    username_rate_key,
)
from app.services.login_sessions import client_ip
from tests.memory_redis import MemoryRedis
from tests.test_auth_api_and_service import ScalarResult, user


class IdleDB:
    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, _statement: Any) -> ScalarResult:
        self.calls += 1
        return ScalarResult(None)

    async def commit(self) -> None:
        return None

    def add(self, _obj: Any) -> None:
        return None


class StickyDB(IdleDB):
    def __init__(self, value: Any) -> None:
        super().__init__()
        self.value = value

    async def execute(self, _statement: Any) -> ScalarResult:
        self.calls += 1
        return ScalarResult(self.value)


class DownRedis:
    async def get(self, _key: str) -> None:
        raise RedisError("down")

    async def set(self, *_args: object, **_kwargs: object) -> None:
        raise RedisError("down")

    async def incr(self, _key: str) -> int:
        raise RedisError("down")

    async def expire(self, *_args: object, **_kwargs: object) -> None:
        raise RedisError("down")

    async def delete(self, _key: str) -> int:
        raise RedisError("down")


class IncrRedis:
    """只提供 INCR / EXPIRE，覆盖生产 Redis 的原子加一路径。"""

    def __init__(self) -> None:
        self.values: dict[str, int] = {}
        self.expires: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]

    async def expire(self, key: str, ttl: int) -> bool:
        self.expires[key] = ttl
        return True

    async def get(self, key: str) -> str | None:
        if key not in self.values:
            return None
        return str(self.values[key])

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        del ex
        if nx and key in self.values:
            return False
        self.values[key] = int(value)
        return True

    async def delete(self, key: str) -> int:
        self.expires.pop(key, None)
        return 1 if self.values.pop(key, None) is not None else 0


def _install(redis: object, db: IdleDB | None = None) -> IdleDB:
    database = db or IdleDB()
    app.dependency_overrides[get_redis] = lambda: redis
    app.dependency_overrides[get_db] = lambda: database
    app.dependency_overrides[get_read_db] = lambda: database
    return database


def _peer_app(peer: str) -> Callable[..., Any]:
    async def asgi(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            scope = dict(scope)
            scope["client"] = (peer, 1234)
        await app(scope, receive, send)

    return asgi


def _request(host: str, forwarded: str | None = None) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if forwarded is not None:
        headers.append((b"x-forwarded-for", forwarded.encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/auth/login",
        "raw_path": b"/api/v1/auth/login",
        "query_string": b"",
        "headers": headers,
        "client": (host, 1234),
        "server": ("test", 80),
    }
    return Request(scope)


def _snapshot(response: Any) -> tuple[int, bytes, tuple[tuple[str, str], ...]]:
    headers = tuple(
        sorted((key.lower(), value) for key, value in response.headers.items() if key.lower() != "date")
    )
    return response.status_code, response.content, headers


def _assert_rate_limited(response: Any) -> None:
    assert response.status_code == 429
    body = response.json()
    assert body["code"] == "LOGIN_RATE_LIMITED"
    assert body["message"] == RATE_LIMIT_DETAIL
    assert body["detail"] == RATE_LIMIT_DETAIL
    assert body["request_id"] == ""
    assert response.headers["retry-after"] == str(WINDOW_SECONDS)


async def _activity() -> list[Any]:
    items, _total = await audit_service.list_events(
        tenant_id="default",
        event_type=None,
        severity=None,
        limit=100,
        offset=0,
        categories=["activity"],
    )
    return items


def _password(client: TestClient, username: str, password: str = "wrong-password") -> Any:
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


@pytest.fixture
def reject_password(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def authenticate(_db: object, username: str, _password: str, tenant_id: str = "default") -> None:
        calls.append(username)
        return None

    monkeypatch.setattr(AuthService, "authenticate", authenticate)
    return calls


def test_username_normalization_folds_case_and_fullwidth() -> None:
    assert normalize_login_username(" Alice ") == "alice"
    assert normalize_login_username("ＡＬＩＣＥ") == "alice"
    assert username_rate_key("Alice") == username_rate_key("ＡＬＩＣＥ")


def test_settings_defaults_and_reject_bad_proxy_cidr() -> None:
    assert Settings.model_fields["RATE_LIMIT_LOGIN_PER_MINUTE"].default == 5
    assert Settings.model_fields["RATE_LIMIT_LOGIN_IP_PER_MINUTE"].default == 30
    assert Settings.model_fields["TRUSTED_PROXY_CIDRS"].default == ""
    assert parse_trusted_proxy_cidrs("") == ()
    assert parse_trusted_proxy_cidrs("10.0.0.0/8, 192.168.1.1/32")
    with pytest.raises(ValidationError):
        Settings(SECRET_KEY="k" * 32, TRUSTED_PROXY_CIDRS="not-a-cidr")


def test_trusted_proxy_cidr_ignores_spoofed_xff_until_configured() -> None:
    direct = _request("198.51.100.8", "203.0.113.9")
    assert resolve_client_ip(direct, "") == "198.51.100.8"
    assert client_ip(direct) == "198.51.100.8"

    trusted = "10.0.0.0/8, 2001:db8::/32"
    proxy = _request("10.0.0.8", "203.0.113.9, 10.0.0.4")
    assert resolve_client_ip(proxy, trusted) == "203.0.113.9"
    assert resolve_client_ip(_request("10.0.0.8", "203.0.113.9, nope"), trusted) == "203.0.113.9"
    assert resolve_client_ip(_request("10.0.0.8", "10.0.0.4, 10.0.0.5"), trusted) == "10.0.0.8"
    assert resolve_client_ip(_request("198.51.100.8", "203.0.113.9"), trusted) == "198.51.100.8"
    v6 = _request("2001:db8::1", "198.51.100.20")
    assert resolve_client_ip(v6, trusted) == "198.51.100.20"
    assert resolve_client_ip(_request("10.0.0.8", None), "not-a-cidr") == "10.0.0.8"


def test_checkpoint_password_login_blocks_before_local_ldap_and_radius(
    monkeypatch: pytest.MonkeyPatch,
    reject_password: list[str],
) -> None:
    redis = MemoryRedis()
    database = _install(redis)
    ldap_calls: list[str] = []
    radius_calls: list[str] = []

    class _Ldap:
        async def authenticate_async(self, username: str, password: str) -> None:
            del password
            ldap_calls.append(username)
            return None

    class _Radius:
        async def authenticate(self, **kwargs: object) -> bool:
            radius_calls.append(str(kwargs.get("username")))
            return False

    monkeypatch.setattr(settings, "LDAP_ENABLED", True)
    monkeypatch.setattr(auth_api, "ldap_authenticator", _Ldap())
    monkeypatch.setattr(auth_api, "radius_authenticator", _Radius())
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_000.0)

    with TestClient(app) as client:
        for _ in range(5):
            failed = _password(client, "alice")
            assert failed.status_code == 401, failed.text
        before = database.calls
        blocked = _password(client, "alice", "correct-password")
        again = _password(client, "alice")

    _assert_rate_limited(blocked)
    _assert_rate_limited(again)
    assert _snapshot(blocked) == _snapshot(again)
    assert reject_password == ["alice"] * 5
    assert ldap_calls == ["alice"] * 5
    assert radius_calls == []
    assert database.calls == before


def test_fullwidth_and_case_share_one_username_bucket(
    monkeypatch: pytest.MonkeyPatch,
    reject_password: list[str],
) -> None:
    _install(MemoryRedis())
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_060.0)
    names = ["Alice", "ALICE", "ａｌｉｃｅ", "Alice", "ＡＬＩＣＥ"]
    with TestClient(app) as client:
        for name in names:
            assert _password(client, name).status_code == 401
        blocked = _password(client, "alice")
    _assert_rate_limited(blocked)
    assert reject_password == names


def test_window_resets_after_sixty_seconds(
    monkeypatch: pytest.MonkeyPatch,
    reject_password: list[str],
) -> None:
    del reject_password
    _install(MemoryRedis())
    clock = {"now": 1_700_000_120.0}
    monkeypatch.setattr(login_rate_limit_now(), lambda: clock["now"])
    with TestClient(app) as client:
        for _ in range(5):
            assert _password(client, "alice").status_code == 401
        assert _password(client, "alice").status_code == 429
        clock["now"] += WINDOW_SECONDS
        restored = _password(client, "alice")
    assert restored.status_code == 401


def test_successful_login_does_not_consume_username_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(MemoryRedis())
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_180.0)
    calls: list[str] = []

    async def authenticate(_db: object, username: str, password: str, tenant_id: str = "default") -> Any:
        calls.append(password)
        if password == "correct-password":
            return user()
        return None

    monkeypatch.setattr(AuthService, "authenticate", authenticate)
    _stub_issue(monkeypatch)
    with TestClient(app) as client:
        for _ in range(4):
            assert _password(client, "alice").status_code == 401
        assert _password(client, "alice", "correct-password").status_code == 200
        assert _password(client, "alice").status_code == 401
        blocked = _password(client, "alice")
    _assert_rate_limited(blocked)
    assert calls.count("correct-password") == 1


def test_ip_limit_counts_every_attempt_across_usernames(
    monkeypatch: pytest.MonkeyPatch,
    reject_password: list[str],
) -> None:
    del reject_password
    _install(MemoryRedis())
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_240.0)
    with TestClient(app) as client:
        for index in range(30):
            response = _password(client, f"user{index}")
            assert response.status_code == 401, response.text
        blocked = _password(client, "someone-else", "correct-password")
    _assert_rate_limited(blocked)


def test_rate_limited_responses_are_byte_identical(
    monkeypatch: pytest.MonkeyPatch,
    reject_password: list[str],
) -> None:
    del reject_password
    redis = MemoryRedis()
    _install(redis)
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_300.0)

    redis.values[username_rate_key("alice")] = "5"
    redis.values[username_rate_key("ghost")] = "5"
    with TestClient(app) as client:
        existing = _password(client, "alice", "correct-password")
        missing = _password(client, "ghost", "whatever")
        redis.values[ip_rate_key("testclient")] = "30"
        by_ip = _password(client, "brand-new")
    _assert_rate_limited(existing)
    assert _snapshot(existing) == _snapshot(missing) == _snapshot(by_ip)


@pytest.mark.asyncio
async def test_username_window_writes_one_rate_limited_audit(
    monkeypatch: pytest.MonkeyPatch,
    reject_password: list[str],
) -> None:
    del reject_password
    _install(MemoryRedis())
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_360.0)
    with TestClient(app) as client:
        for _ in range(5):
            assert _password(client, "alice").status_code == 401
        for _ in range(10):
            assert _password(client, "alice").status_code == 429
    events = await _activity()
    failed = [item for item in events if item.event_type == "auth.login.failed"]
    limited = [item for item in events if item.event_type == "auth.login.rate_limited"]
    assert len(failed) == 5
    assert len(limited) == 1
    assert limited[0].metadata["dimension"] == "username"
    assert limited[0].metadata["rejected_count"] == 1
    assert limited[0].metadata["attempted_username"] == "alice"
    assert "password" not in limited[0].metadata
    assert metrics_registry._login_rate_limited == 10


def test_checkpoint_login_2fa_counts_failures_for_totp_sms_and_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = MemoryRedis()
    database = _install(redis, StickyDB(user(totp_enabled=True)))
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_420.0)
    verifies: list[str] = []

    async def verify_totp(_db: object, _user_id: int, code: str) -> bool:
        verifies.append(code)
        return False

    async def consume_sms(*_args: object, **_kwargs: object) -> bool:
        verifies.append("sms")
        return False

    async def consume_email(*_args: object, **_kwargs: object) -> bool:
        verifies.append("email")
        return False

    monkeypatch.setattr(AuthService, "verify_totp", verify_totp)
    monkeypatch.setattr(auth_api, "consume_sms_code", consume_sms)
    monkeypatch.setattr(auth_api, "consume_email_code", consume_email)

    def post(client: TestClient, method: str, code: str = "000000") -> Any:
        token = create_mfa_token({"sub": "1", "username": "alice", "mfa_method": method})
        return client.post("/api/v1/auth/login/2fa", json={"two_fa_token": token, "totp_code": code})

    with TestClient(app) as client:
        for _ in range(5):
            failed = post(client, "totp")
            assert failed.status_code == 400, failed.text
        before = database.calls
        blocked_totp = post(client, "totp", "123456")
        blocked_sms = post(client, "sms", "123456")
        blocked_email = post(client, "email", "123456")
    _assert_rate_limited(blocked_totp)
    assert _snapshot(blocked_totp) == _snapshot(blocked_sms) == _snapshot(blocked_email)
    assert verifies == ["000000"] * 5
    assert database.calls == before


def test_checkpoint_security_key_assertion_uses_pending_user_and_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = MemoryRedis()
    database = _install(redis, StickyDB(user()))
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_480.0)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_PER_MINUTE", 1)
    verifies: list[str] = []

    async def verify(*_args: object, **_kwargs: object) -> Any:
        verifies.append("verify")
        raise ValueError("PASSKEY_CHALLENGE_MISSING")

    monkeypatch.setattr(security_keys_api, "_verify_owned_assertion", verify)

    def post(client: TestClient) -> Any:
        token = create_mfa_token({"sub": "1", "username": "alice", "mfa_method": "security_key"})
        return client.post(
            "/api/v1/auth/security-keys/login",
            json={
                "two_fa_token": token,
                "challenge_id": "challenge1",
                "credential_id": "abcdefghij",
                "client_data_json": "abcdefghij",
                "authenticator_data": "abcdefghij",
                "signature": "abcdefghij",
            },
        )

    with TestClient(app) as client:
        failed = post(client)
        assert failed.status_code == 401, failed.text
        before = database.calls
        blocked = post(client)
        by_ip = client.post(
            "/api/v1/auth/security-keys/login",
            json={
                "two_fa_token": "not-a-token",
                "challenge_id": "challenge1",
                "credential_id": "abcdefghij",
                "client_data_json": "abcdefghij",
                "authenticator_data": "abcdefghij",
                "signature": "abcdefghij",
            },
        )
    _assert_rate_limited(blocked)
    assert verifies == ["verify"]
    assert database.calls == before
    # 预置 IP 桶后，无效票据也只返回同一个 429。
    redis.values[ip_rate_key("testclient")] = "30"
    with TestClient(app) as client:
        ip_blocked = client.post(
            "/api/v1/auth/security-keys/login",
            json={
                "two_fa_token": "not-a-token",
                "challenge_id": "challenge1",
                "credential_id": "abcdefghij",
                "client_data_json": "abcdefghij",
                "authenticator_data": "abcdefghij",
                "signature": "abcdefghij",
            },
        )
    _assert_rate_limited(ip_blocked)
    assert _snapshot(blocked) == _snapshot(ip_blocked)
    assert by_ip.status_code == 401


def test_checkpoint_passkey_options_and_login_count_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = MemoryRedis()
    _install(redis)
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_540.0)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_IP_PER_MINUTE", 1)
    with TestClient(app) as client:
        first = client.post("/api/v1/auth/passkeys/login/options", json={"username": "alice"})
        assert first.status_code == 200, first.text
        blocked_options = client.post("/api/v1/auth/passkeys/login/options", json={"username": "bob"})
    _assert_rate_limited(blocked_options)
    challenge_keys = [key for key in redis.values if key.startswith("passkey:login:")]
    assert len(challenge_keys) == 1

    fresh = MemoryRedis()
    fresh.values["passkey:login:challenge1"] = '{"challenge":"abc","username":"alice"}'
    _install(fresh)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_IP_PER_MINUTE", 1)
    body = {
        "challenge_id": "challenge1",
        "credential_id": "abcdefghij",
        "client_data_json": "abcdefghij",
        "authenticator_data": "abcdefghij",
        "signature": "abcdefghij",
    }
    with TestClient(app) as client:
        missed = client.post("/api/v1/auth/passkeys/login", json=body)
        assert missed.status_code == 401
    assert "passkey:login:challenge1" not in fresh.values
    fresh.values["passkey:login:challenge1"] = '{"challenge":"abc","username":"alice"}'
    with TestClient(app) as client:
        blocked_login = client.post("/api/v1/auth/passkeys/login", json=body)
    _assert_rate_limited(blocked_login)
    assert _snapshot(blocked_options) == _snapshot(blocked_login)
    assert "passkey:login:challenge1" in fresh.values


def test_checkpoint_sso_callbacks_redirect_with_the_same_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = MemoryRedis()
    _install(redis)
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_600.0)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_IP_PER_MINUTE", 1)
    calls: list[str] = []

    async def consume_state(*_args: object, **_kwargs: object) -> None:
        calls.append("oidc")
        return None

    async def exchange(*_args: object, **_kwargs: object) -> None:
        calls.append("exchange")
        return None

    monkeypatch.setattr(oidc_api.oidc_service, "consume_state", consume_state)
    monkeypatch.setattr(oauth2_api, "_consume", exchange)
    monkeypatch.setattr(cas_api, "_consume", exchange)
    monkeypatch.setattr(saml_api, "_consume", exchange)

    with TestClient(app) as client:
        plain = client.get("/api/v1/auth/oidc/callback", follow_redirects=False)
        blocked_oidc = client.get(
            "/api/v1/auth/oidc/callback",
            params={"code": "code", "state": "state"},
            follow_redirects=False,
        )
        blocked_oauth = client.get(
            "/api/v1/auth/oauth2/callback",
            params={"code": "code", "state": "state"},
            follow_redirects=False,
        )
        blocked_cas = client.get(
            "/api/v1/auth/cas/callback",
            params={"ticket": "ST-1", "state": "state"},
            follow_redirects=False,
        )
        blocked_saml = client.post(
            "/api/v1/auth/saml/acs",
            data={"SAMLResponse": "abc", "RelayState": "state"},
            follow_redirects=False,
        )
    for response in (blocked_oidc, blocked_oauth, blocked_cas, blocked_saml):
        assert response.status_code == 302
        assert response.headers["location"] == plain.headers["location"]
        assert "无法登录" in response.headers["location"] or "%E6%97%A0%E6%B3%95%E7%99%BB%E5%BD%95" in response.headers["location"]
        assert response.text == plain.text
    assert calls == []


def test_redis_down_rejects_every_login_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(DownRedis())
    calls: list[str] = []

    async def authenticate(*_args: object, **_kwargs: object) -> None:
        calls.append("auth")
        return None

    monkeypatch.setattr(AuthService, "authenticate", authenticate)
    token = create_mfa_token({"sub": "1", "username": "alice", "mfa_method": "totp"})
    security = create_mfa_token({"sub": "1", "username": "alice", "mfa_method": "security_key"})
    with TestClient(app) as client:
        password = _password(client, "alice", "correct-password")
        second = client.post("/api/v1/auth/login/2fa", json={"two_fa_token": token, "totp_code": "123456"})
        assertion = client.post(
            "/api/v1/auth/security-keys/login",
            json={
                "two_fa_token": security,
                "challenge_id": "challenge1",
                "credential_id": "abcdefghij",
                "client_data_json": "abcdefghij",
                "authenticator_data": "abcdefghij",
                "signature": "abcdefghij",
            },
        )
        options = client.post("/api/v1/auth/passkeys/login/options", json={"username": "alice"})
        passkey = client.post(
            "/api/v1/auth/passkeys/login",
            json={
                "challenge_id": "challenge1",
                "credential_id": "abcdefghij",
                "client_data_json": "abcdefghij",
                "authenticator_data": "abcdefghij",
                "signature": "abcdefghij",
            },
        )
        oidc = client.get("/api/v1/auth/oidc/callback", params={"code": "c", "state": "s"}, follow_redirects=False)
        oauth = client.get("/api/v1/auth/oauth2/callback", params={"code": "c", "state": "s"}, follow_redirects=False)
        cas = client.get("/api/v1/auth/cas/callback", params={"ticket": "ST-1", "state": "s"}, follow_redirects=False)
        saml = client.post(
            "/api/v1/auth/saml/acs",
            data={"SAMLResponse": "abc", "RelayState": "s"},
            follow_redirects=False,
        )
    json_responses = (password, second, assertion, options, passkey)
    for response in json_responses:
        assert response.status_code == 503, response.text
        assert response.json()["detail"] == "暂时无法登录"
    assert _snapshot(password) == _snapshot(options)
    for response in (oidc, oauth, cas, saml):
        assert response.status_code == 302
        assert response.headers["location"] == oidc.headers["location"]
    assert calls == []


def test_incr_path_sets_ttl_on_the_first_hit(
    monkeypatch: pytest.MonkeyPatch,
    reject_password: list[str],
) -> None:
    del reject_password
    redis = IncrRedis()
    _install(redis)
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_660.0)
    with TestClient(app) as client:
        assert _password(client, "alice").status_code == 401
    assert redis.expires
    assert set(redis.expires.values()) == {WINDOW_SECONDS}


@pytest.mark.asyncio
async def test_login_audit_and_session_use_the_trusted_proxy_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = MemoryRedis()
    _install(redis)
    monkeypatch.setattr(settings, "TRUSTED_PROXY_CIDRS", "10.0.0.0/8")
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_720.0)

    async def authenticate(_db: object, username: str, password: str, tenant_id: str = "default") -> Any:
        del username
        if password == "correct-password":
            return user()
        return None

    monkeypatch.setattr(AuthService, "authenticate", authenticate)
    _stub_issue(monkeypatch)
    with TestClient(_peer_app("10.0.0.8")) as client:
        failed = client.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "wrong-password"},
            headers={"X-Forwarded-For": "203.0.113.9, 10.0.0.4"},
        )
        assert failed.status_code == 401
        ok = client.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "correct-password"},
            headers={"X-Forwarded-For": "203.0.113.9, 10.0.0.4"},
        )
    assert ok.status_code == 200, ok.text
    events = await _activity()
    failed_events = [item for item in events if item.event_type == "auth.login.failed"]
    assert failed_events[0].metadata["ip"] == "203.0.113.9"
    session = next(value for key, value in redis.values.items() if key.startswith("login-session:"))
    assert '"ip": "203.0.113.9"' in session


def test_untrusted_peer_ignores_forwarded_for_on_the_login_audit(
    monkeypatch: pytest.MonkeyPatch,
    reject_password: list[str],
) -> None:
    del reject_password
    _install(MemoryRedis())
    monkeypatch.setattr(settings, "TRUSTED_PROXY_CIDRS", "")
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_IP_PER_MINUTE", 1)
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_780.0)
    with TestClient(_peer_app("10.0.0.8")) as client:
        first = client.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "wrong-password"},
            headers={"X-Forwarded-For": "203.0.113.9"},
        )
        second = client.post(
            "/api/v1/auth/login",
            json={"username": "bob", "password": "wrong-password"},
            headers={"X-Forwarded-For": "198.51.100.7"},
        )
    assert first.status_code == 401
    _assert_rate_limited(second)


def _directory_spies(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], list[str], list[str]]:
    auth_calls: list[str] = []
    ldap_calls: list[str] = []
    radius_calls: list[str] = []

    async def authenticate(_db: object, username: str, _password: str, tenant_id: str = "default") -> None:
        auth_calls.append(username)
        return None

    class _Ldap:
        async def authenticate_async(self, username: str, password: str) -> None:
            del password
            ldap_calls.append(username)
            return None

    class _Radius:
        async def authenticate(self, **kwargs: object) -> bool:
            radius_calls.append(str(kwargs.get("username")))
            return False

    monkeypatch.setattr(AuthService, "authenticate", authenticate)
    monkeypatch.setattr(settings, "LDAP_ENABLED", True)
    monkeypatch.setattr(auth_api, "ldap_authenticator", _Ldap())
    monkeypatch.setattr(auth_api, "radius_authenticator", _Radius())
    return auth_calls, ldap_calls, radius_calls


def test_login_request_is_blocked_with_the_same_429_and_skips_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = MemoryRedis()
    _install(redis)
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_900.0)
    auth_calls, ldap_calls, radius_calls = _directory_spies(monkeypatch)
    body = {"username": "alice", "password": "correct-password"}
    with TestClient(app) as client:
        for _ in range(5):
            assert _password(client, "alice").status_code == 401
        blocked_login = client.post("/api/v1/auth/login", json=body)
        before = (len(auth_calls), len(ldap_calls), len(radius_calls))
        blocked_request = client.post("/api/v1/auth/login-requests", json=body)
    _assert_rate_limited(blocked_login)
    _assert_rate_limited(blocked_request)
    assert _snapshot(blocked_login) == _snapshot(blocked_request)
    assert blocked_login.content == blocked_request.content
    assert (len(auth_calls), len(ldap_calls), len(radius_calls)) == before


def test_login_request_failures_share_the_username_bucket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(MemoryRedis())
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_960.0)
    auth_calls, ldap_calls, radius_calls = _directory_spies(monkeypatch)
    body = {"username": "alice", "password": "wrong-password"}
    with TestClient(app) as client:
        for _ in range(5):
            assert client.post("/api/v1/auth/login-requests", json=body).status_code == 401
        before = (len(auth_calls), len(ldap_calls), len(radius_calls))
        blocked_request = client.post("/api/v1/auth/login-requests", json=body)
        blocked_login = _password(client, "alice", "correct-password")
    _assert_rate_limited(blocked_request)
    _assert_rate_limited(blocked_login)
    assert _snapshot(blocked_request) == _snapshot(blocked_login)
    assert (len(auth_calls), len(ldap_calls), len(radius_calls)) == before


def test_login_request_rejects_when_redis_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(DownRedis())
    auth_calls, ldap_calls, radius_calls = _directory_spies(monkeypatch)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/login-requests",
            json={"username": "alice", "password": "correct-password"},
        )
    assert response.status_code == 503
    assert response.json()["detail"] == "暂时无法登录"
    assert auth_calls == []
    assert ldap_calls == []
    assert radius_calls == []


def test_openapi_documents_login_rate_limited_retry_after() -> None:
    spec = app.openapi()
    paths = (
        "/api/v1/auth/login",
        "/api/v1/auth/login/2fa",
        "/api/v1/auth/login-requests",
        "/api/v1/auth/passkeys/login",
        "/api/v1/auth/passkeys/login/options",
        "/api/v1/auth/security-keys/login",
    )
    for path in paths:
        limited = spec["paths"][path]["post"]["responses"]["429"]
        assert "Retry-After" in limited["headers"]
        assert limited["headers"]["Retry-After"]["schema"]["const"] == "60"
    rendered = json.dumps(spec, ensure_ascii=False)
    assert "LOGIN_RATE_LIMITED" in rendered
    schema = spec["components"]["schemas"]["LoginRateLimitedResponse"]
    assert schema["properties"]["code"]["const"] == "LOGIN_RATE_LIMITED"
    assert schema["properties"]["message"]["const"] == RATE_LIMIT_DETAIL
    assert schema["properties"]["detail"]["const"] == RATE_LIMIT_DETAIL


def test_username_counter_failure_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    class UserWriteDown(MemoryRedis):
        async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
            if key.startswith("login-rl:user:"):
                raise RedisError("down")
            return await super().set(key, value, ex=ex, nx=nx)

    _install(UserWriteDown())
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_000_840.0)
    calls: list[str] = []

    async def authenticate(_db: object, username: str, _password: str, tenant_id: str = "default") -> None:
        calls.append(username)
        return None

    monkeypatch.setattr(AuthService, "authenticate", authenticate)
    with TestClient(app) as client:
        response = _password(client, "alice")
    assert response.status_code == 503
    assert response.json()["detail"] == "暂时无法登录"
    assert calls == ["alice"]


def login_rate_limit_now() -> str:
    return "app.services.login_rate_limit._now"


def _stub_issue(monkeypatch: pytest.MonkeyPatch) -> None:
    async def token_data(_db: object, account: Any, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = {
            "sub": str(account.id),
            "username": account.username,
            "tenant_id": "default",
            "permissions": ["assets:read"],
            "menu_permissions": [],
            "role_ids": [],
        }
        if extra:
            payload.update(extra)
        return payload

    async def allow(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(auth_api, "_token_data_for_user", token_data)
    monkeypatch.setattr(auth_api, "_enforce_login_acl", allow)


# --- C-8（第 35 条）：零/负限额启动拒绝、并发口令校验预占上限 ----------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("RATE_LIMIT_LOGIN_PER_MINUTE", 0),
        ("RATE_LIMIT_LOGIN_PER_MINUTE", -1),
        ("RATE_LIMIT_LOGIN_IP_PER_MINUTE", 0),
        ("RATE_LIMIT_LOGIN_IP_PER_MINUTE", -5),
    ],
)
def test_zero_or_negative_login_limit_rejected_at_startup(field: str, value: int) -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(SECRET_KEY="k" * 32, _env_file=None, **{field: value})
    # 错误消息只含配置项名，不含输入整体或密钥。
    assert field in str(exc_info.value)
    assert "k" * 32 not in str(exc_info.value)


@pytest.mark.asyncio
async def test_concurrent_password_verification_capped_by_username_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from app.schemas.auth import LoginRequest, TokenResponse

    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_PER_MINUTE", 2)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_IP_PER_MINUTE", 1000)
    redis = IncrRedis()
    _install(redis)
    active = 0
    max_active = 0

    async def authenticate(_db: object, _username: str, _password: str, tenant_id: str = "default") -> Any:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.05)
        active -= 1
        return user()

    async def issue(*_a: object, **_k: object) -> TokenResponse:
        return TokenResponse(access_token="a", refresh_token="r")

    async def allow(*_a: object, **_k: object) -> None:
        return None

    monkeypatch.setattr(AuthService, "authenticate", authenticate)
    monkeypatch.setattr(auth_api, "issue_login_tokens", issue)
    monkeypatch.setattr(auth_api, "_enforce_login_acl", allow)
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_001_000.0)
    request = _request("testclient")
    data = LoginRequest(username="alice", password="Password1!")

    async def one() -> Any:
        try:
            return await auth_api.login(data, request, Response(), IdleDB(), redis)  # type: ignore[arg-type]
        except HTTPException as exc:
            return exc

    results = await asyncio.gather(*(one() for _ in range(8)))
    # 同一用户名并发口令校验数不超过用户名限额（消除并发 bcrypt 超限）。
    assert max_active <= 2
    issued = [r for r in results if isinstance(r, TokenResponse)]
    limited = [r for r in results if isinstance(r, HTTPException) and r.status_code == 429]
    assert len(issued) == 2
    assert len(limited) == 6
    # 预占键 finally 释放后不残留计数。
    inflight = [k for k in redis.values if k.startswith("login-rl:inflight:")]
    assert all(redis.values[k] in {"0", 0} for k in inflight) or not inflight


@pytest.mark.asyncio
async def test_concurrency_slot_releases_on_failure_and_counts_failure_bucket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.login_rate_limit import password_verification_slot

    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_PER_MINUTE", 5)
    redis = IncrRedis()
    monkeypatch.setattr(login_rate_limit_now(), lambda: 1_700_001_060.0)
    # 失败仍释放预占（不残留），失败桶由调用方计入。
    with pytest.raises(ValueError):
        async with password_verification_slot(redis, "alice"):
            raise ValueError("bad password")
    inflight = [k for k in redis.values if k.startswith("login-rl:inflight:")]
    assert all(redis.values[k] in {"0", 0} for k in inflight) or not inflight
