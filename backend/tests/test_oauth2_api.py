"""OAuth2 provider 配置与登录接线回归测试。"""
from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.database import get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.main import app
from app.models.user import User
from app.rbac.permissions import expand_legacy_admin_permissions


class ScalarResult:
    def __init__(self, value: Any = None) -> None:
        self.value = value

    def scalar_one_or_none(self) -> Any:
        return self.value


class FakeDB:
    def __init__(self, *results: ScalarResult) -> None:
        self.results = list(results)
        self.added: list[Any] = []
        self.commits = 0

    async def execute(self, _statement: Any) -> ScalarResult:
        if not self.results:
            raise AssertionError("unexpected execute call")
        return self.results.pop(0)

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.commits += 1

    async def refresh(self, _obj: Any) -> None:
        return None


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.set_calls: list[tuple[str, str, int]] = []

    async def set(self, key: str, value: str, *, ex: int) -> bool:
        self.values[key] = value
        self.set_calls.append((key, value, ex))
        return True

    async def getdel(self, key: str) -> str | None:
        return self.values.pop(key, None)


def provider(**overrides: Any) -> Any:
    from app.models.oauth2 import OAuth2Provider

    values = {
        "id": "oauth2-1",
        "tenant_id": "default",
        "enabled": True,
        "display_name": "公司 OAuth2",
        "authorization_endpoint": "https://idp.example.test/authorize",
        "token_endpoint": "https://idp.example.test/token",
        "userinfo_endpoint": "https://idp.example.test/userinfo",
        "client_id": "client-1",
        "client_secret_encrypted": "encrypted-secret",
        "scopes": "openid profile email",
    }
    values.update(overrides)
    return OAuth2Provider(**values)


def user() -> User:
    return User(
        id=1,
        username="alice",
        display_name="Alice",
        email="alice@example.test",
        tenant_id="default",
        password_hash="hashed",
        is_active=True,
        totp_enabled=False,
    )


@pytest.fixture(autouse=True)
def clear_overrides() -> None:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def install_admin() -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": 1,
        "username": "admin",
        "tenant_id": "default",
        "permissions": list(expand_legacy_admin_permissions(["admin"])),
    }


def test_settings_never_echoes_client_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    install_admin()
    existing = provider()
    db = FakeDB(ScalarResult(existing), ScalarResult(existing))
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_read_db] = lambda: db
    monkeypatch.setattr("app.services.oauth2.decrypt_field", lambda _value: "plain-secret")
    monkeypatch.setattr("app.services.oauth2.encrypt_field", lambda value: f"enc:{value}")

    with TestClient(app) as client:
        response = client.get("/api/v1/auth/oauth2/settings")
        assert response.status_code == 200
        assert "client_secret" not in response.json()
        assert response.json()["client_secret_configured"] is True

        updated = client.put(
            "/api/v1/auth/oauth2/settings",
            json={
                "enabled": True,
                "display_name": "公司 OAuth2",
                "authorization_endpoint": "https://idp.example.test/authorize",
                "token_endpoint": "https://idp.example.test/token",
                "userinfo_endpoint": "https://idp.example.test/userinfo",
                "client_id": "client-1",
                "client_secret": "",
                "scopes": "openid profile email",
            },
        )

    assert updated.status_code == 200
    assert "client_secret" not in updated.json()
    assert existing.client_secret_encrypted == "encrypted-secret"


def test_start_persists_one_time_pkce_state_and_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    existing = provider()
    db = FakeDB(ScalarResult(existing))
    redis = FakeRedis()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_redis] = lambda: redis
    monkeypatch.setattr("app.services.oauth2.decrypt_field", lambda _value: "plain-secret")

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/auth/oauth2/start?tenant_id=default&next=/sessions",
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"].startswith("https://idp.example.test/authorize?")
    assert len(redis.set_calls) == 1
    state_payload = json.loads(redis.set_calls[0][1])
    assert state_payload["tenant_id"] == "default"
    assert state_payload["provider_id"] == "oauth2-1"
    assert state_payload["next"] == "/sessions"
    assert state_payload["code_verifier"]


def test_exchange_ticket_is_one_time_and_returns_existing_user_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = FakeRedis()
    awaitable_ticket = json.dumps({"kind": "tokens", "access_token": "a", "refresh_token": "r"})
    redis.values["oauth2:ticket:ticket-1"] = awaitable_ticket
    app.dependency_overrides[get_redis] = lambda: redis

    with TestClient(app) as client:
        first = client.post("/api/v1/auth/oauth2/exchange", json={"ticket": "ticket-1"})
        second = client.post("/api/v1/auth/oauth2/exchange", json={"ticket": "ticket-1"})

    assert first.status_code == 200
    assert first.json()["access_token"] == "a"
    assert second.status_code == 401
