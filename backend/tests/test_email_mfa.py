"""#t76 邮件验证码：不回显验证码、单次消费、投递失败不留下可用验证码。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

from app.api import auth as auth_api
from app.core.deps import current_user
from app.main import app
from app.services.email_mfa import hash_email_code
from tests.test_auth_api_and_service import FakeDB, ScalarResult, install_db, install_redis, user


class MemoryRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        del ex
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def delete(self, key: str) -> int:
        return 1 if self.values.pop(key, None) is not None else 0


class RecordingSender:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.codes: list[str] = []

    async def send_code(self, *, db: object, tenant_id: str, email: str, code: str) -> None:
        del db, tenant_id, email
        self.codes.append(code)
        if self.fail:
            raise ValueError("EMAIL_MFA_DELIVERY_FAILED")


@pytest.fixture(autouse=True)
def allow_login_overlay(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _allow(*_args: object, **_kwargs: object) -> None:
        return None

    async def _token_data(_db: object, account: object, *, extra: dict[str, object] | None = None) -> dict[str, object]:
        payload: dict[str, object] = {
            "sub": str(account.id),
            "username": account.username,
            "permissions": ["assets:read"],
        }
        if extra:
            payload.update(extra)
        return payload

    monkeypatch.setattr(auth_api, "_enforce_login_acl", _allow)
    monkeypatch.setattr(auth_api, "_token_data_for_user", _token_data)


def use_memory_redis(monkeypatch: pytest.MonkeyPatch, redis: MemoryRedis) -> None:
    @asynccontextmanager
    async def _open() -> AsyncIterator[MemoryRedis]:
        yield redis

    monkeypatch.setattr(auth_api, "_login_redis", _open)


@pytest.mark.asyncio
async def test_email_mfa_login_sends_code_and_consumes_it_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = user(email_mfa_enabled=True, tenant_id="tenant-a")
    install_db(FakeDB(ScalarResult(account)))
    redis = MemoryRedis()
    use_memory_redis(monkeypatch, redis)
    install_redis(redis)  # type: ignore[arg-type]
    sender = RecordingSender()
    monkeypatch.setattr(auth_api, "email_mfa_sender", sender)
    monkeypatch.setattr(auth_api.AuthService, "authenticate", _accept(account))

    with TestClient(app) as client:
        login = client.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": "pw"})
        assert login.status_code == 200
        body = login.json()
        assert body["mfa_method"] == "email"
        assert body["requires_2fa"] is True
        assert sender.codes[0] not in login.text
        stored = redis.values["mfa:email:1"]
        assert stored == hash_email_code(user_id=1, code=sender.codes[0])
        assert stored != sender.codes[0]
        ok = client.post(
            "/api/v1/auth/login/2fa",
            json={"two_fa_token": body["two_fa_token"], "totp_code": sender.codes[0]},
        )
        again = client.post(
            "/api/v1/auth/login/2fa",
            json={"two_fa_token": body["two_fa_token"], "totp_code": sender.codes[0]},
        )

    assert ok.status_code == 200
    assert ok.json()["access_token"]
    assert again.status_code == 401
    assert "mfa:email:1" not in redis.values


@pytest.mark.asyncio
async def test_email_mfa_delivery_failure_drops_code_and_hides_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = user(email_mfa_enabled=True, tenant_id="tenant-a")
    install_db(FakeDB(ScalarResult(account)))
    redis = MemoryRedis()
    use_memory_redis(monkeypatch, redis)
    install_redis(redis)  # type: ignore[arg-type]
    monkeypatch.setattr(auth_api, "email_mfa_sender", RecordingSender(fail=True))
    monkeypatch.setattr(auth_api.AuthService, "authenticate", _accept(account))

    with TestClient(app) as client:
        response = client.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": "pw"})

    assert response.status_code == 503
    assert response.json()["detail"] == "暂时无法发送验证码"
    assert not any(key.startswith("mfa:email:") for key in redis.values)
    assert "EMAIL_MFA" not in response.text


def _accept(account: object):
    async def authenticate(_db: object, _username: str, _password: str, tenant_id: str = "default") -> object:
        return account

    return authenticate


@pytest.mark.asyncio
async def test_email_mfa_enable_does_not_echo_code(monkeypatch: pytest.MonkeyPatch) -> None:
    account = user(tenant_id="tenant-a")
    install_db(FakeDB(ScalarResult(account), ScalarResult(account)))
    redis = MemoryRedis()
    install_redis(redis)  # type: ignore[arg-type]
    sender = RecordingSender()
    monkeypatch.setattr(auth_api, "email_mfa_sender", sender)
    app.dependency_overrides[current_user] = lambda: {"id": 1, "username": "alice", "permissions": []}

    with TestClient(app) as client:
        challenge = client.post("/api/v1/auth/email-mfa/challenge")
        enabled = client.post("/api/v1/auth/email-mfa/enable", json={"code": sender.codes[0]})

    app.dependency_overrides.clear()
    assert challenge.status_code == 202
    assert sender.codes[0] not in challenge.text
    assert enabled.status_code == 200
    assert enabled.json() == {"status": "ok"}
