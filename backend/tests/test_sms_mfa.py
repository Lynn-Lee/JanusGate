"""#t76 短信验证码：不回显验证码、单次消费、投递失败不留下可用验证码。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

from app.api import auth as auth_api
from app.main import app
from app.models.user import User
from app.services.sms_mfa import hash_sms_code
from tests.test_auth_api_and_service import FakeDB, ScalarResult, install_db, install_redis, user
from tests.test_email_mfa import MemoryRedis


class RecordingSmsSender:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.codes: list[str] = []
        self.phones: list[str] = []

    async def send_code(self, *, db: object, tenant_id: str, phone: str, code: str) -> None:
        del db, tenant_id
        self.phones.append(phone)
        self.codes.append(code)
        if self.fail:
            raise ValueError("SMS_MFA_DELIVERY_FAILED")


@pytest.fixture(autouse=True)
def allow_login_overlay(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _allow(*_args: object, **_kwargs: object) -> None:
        return None

    async def _token_data(_db: object, account: User, *, extra: dict[str, object] | None = None) -> dict[str, object]:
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


def _accept(account: object):
    async def authenticate(_db: object, _username: str, _password: str, tenant_id: str = "default") -> object:
        return account

    return authenticate


@pytest.mark.asyncio
async def test_sms_mfa_login_hides_code_and_prefers_sms_over_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account = user(sms_mfa_enabled=True, email_mfa_enabled=True, phone="13800000000", tenant_id="tenant-a")
    install_db(FakeDB(ScalarResult(account)))
    redis = MemoryRedis()
    use_memory_redis(monkeypatch, redis)
    install_redis(redis)  # type: ignore[arg-type]
    sender = RecordingSmsSender()
    monkeypatch.setattr(auth_api, "sms_mfa_sender", sender)
    monkeypatch.setattr(auth_api.AuthService, "authenticate", _accept(account))

    with TestClient(app) as client:
        login = client.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": "pw"})
        body = login.json()
        assert redis.values["mfa:sms:1"] == hash_sms_code(user_id=1, code=sender.codes[0])
        ok = client.post(
            "/api/v1/auth/login/2fa",
            json={"two_fa_token": body["two_fa_token"], "totp_code": sender.codes[0]},
        )

    assert login.status_code == 200
    assert body["mfa_method"] == "sms"
    assert sender.codes[0] not in login.text
    assert sender.phones == ["13800000000"]
    assert ok.status_code == 200
    assert "mfa:sms:1" not in redis.values


@pytest.mark.asyncio
async def test_sms_delivery_failure_drops_code(monkeypatch: pytest.MonkeyPatch) -> None:
    account = user(sms_mfa_enabled=True, phone="13800000000", tenant_id="tenant-a")
    install_db(FakeDB(ScalarResult(account)))
    redis = MemoryRedis()
    use_memory_redis(monkeypatch, redis)
    install_redis(redis)  # type: ignore[arg-type]
    monkeypatch.setattr(auth_api, "sms_mfa_sender", RecordingSmsSender(fail=True))
    monkeypatch.setattr(auth_api.AuthService, "authenticate", _accept(account))

    with TestClient(app) as client:
        response = client.post("/api/v1/auth/login", json={"tenant_id": "tenant-a", "username": "alice", "password": "pw"})

    assert response.status_code == 503
    assert response.json()["detail"] == "暂时无法发送验证码"
    assert not any(key.startswith("mfa:sms:") for key in redis.values)
    assert "13800000000" not in response.text
