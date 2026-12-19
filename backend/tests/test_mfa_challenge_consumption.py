"""B-5（基线 S-10）：2FA 挑战票据先验码、验码成功后原子消费。

覆盖错误码后票据仍可重试、正确码后票据一次性、并发/重放只签发一次、
过期/伪造/跨用户/方法不匹配拒绝、Redis 故障 fail-closed、限流与审计回归。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import jwt
import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.requests import Request

from app.api import auth as auth_api
from app.core.config import settings
from app.core.security import create_access_token, create_mfa_token
from app.main import app
from app.models.user import User
from app.schemas.auth import Login2FARequest, TokenResponse
from app.services.auth import AuthService
from app.services.email_mfa import issue_email_code
from app.services.login_rate_limit import username_rate_key
from app.services.sms_mfa import issue_sms_code
from tests.test_auth_api_and_service import (
    FakeDB,
    FakeRedis,
    ScalarResult,
    async_value,
    install_db,
    install_redis,
    user,
)

CONSUMED_PREFIX = "mfa:challenge:consumed:"


class MemoryRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        del ex
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def delete(self, key: str) -> int:
        return 1 if self.values.pop(key, None) is not None else 0


class StalePrecheckRedis(MemoryRedis):
    """预检 GET 永远读不到消费标记（模拟并发 stale 读），SET NX 仍原子。"""

    async def get(self, key: str) -> str | None:
        if key.startswith(CONSUMED_PREFIX):
            return None
        return self.values.get(key)


class InterleavingRedis(MemoryRedis):
    """每个 Redis 操作让出事件循环，迫使两个协程在预检与消费之间交错。"""

    async def get(self, key: str) -> str | None:
        await asyncio.sleep(0)
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        await asyncio.sleep(0)
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True


@pytest.fixture(autouse=True)
def clear_dependency_overrides() -> Any:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def allow_login_overlay(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _allow(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def _token_data(db: Any, account: User, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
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

    monkeypatch.setattr(auth_api, "_enforce_login_acl", _allow)
    monkeypatch.setattr(auth_api, "_token_data_for_user", _token_data)


def _ticket(method: str = "totp", sub: str = "1", username: str = "alice") -> str:
    return create_mfa_token({"sub": sub, "username": username, "mfa_method": method})


def _post(client: TestClient, ticket: str, code: str) -> Any:
    return client.post(
        "/api/v1/auth/login/2fa",
        json={"two_fa_token": ticket, "totp_code": code},
    )


def _wrong_code(correct: str) -> str:
    return "000000" if correct != "000000" else "111111"


def test_totp_wrong_code_keeps_ticket_usable(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB(ScalarResult(user(totp_enabled=True)), ScalarResult(user(totp_enabled=True))))
    redis = install_redis()
    results = iter([False, True])

    async def verify_totp(_db: Any, _user_id: int, _code: str) -> bool:
        return next(results)

    monkeypatch.setattr(AuthService, "verify_totp", verify_totp)
    ticket = _ticket()

    with TestClient(app) as client:
        wrong = _post(client, ticket, "000000")
        assert wrong.status_code == 400
        assert wrong.json()["detail"] == "TOTP 验证码错误"
        assert not any(key.startswith(CONSUMED_PREFIX) for key in redis.values)
        right = _post(client, ticket, "123456")

    assert right.status_code == 200
    assert right.json()["access_token"]
    assert any(key.startswith(CONSUMED_PREFIX) for key in redis.values)


def test_email_wrong_code_keeps_ticket_and_code(monkeypatch: pytest.MonkeyPatch) -> None:
    account = user(email_mfa_enabled=True)
    install_db(FakeDB(ScalarResult(account), ScalarResult(account)))
    redis = MemoryRedis()
    install_redis(redis)  # type: ignore[arg-type]
    code = asyncio.run(issue_email_code(redis, user_id=1))  # type: ignore[arg-type]
    ticket = _ticket("email")

    with TestClient(app) as client:
        wrong = _post(client, ticket, _wrong_code(code))
        assert wrong.status_code == 400
        assert wrong.json()["detail"] == "验证码错误"
        assert redis.values.get("mfa:email:1") is not None
        assert not any(key.startswith(CONSUMED_PREFIX) for key in redis.values)
        right = _post(client, ticket, code)

    assert right.status_code == 200
    assert right.json()["access_token"]
    assert "mfa:email:1" not in redis.values
    assert any(key.startswith(CONSUMED_PREFIX) for key in redis.values)


def test_sms_wrong_code_keeps_ticket_and_code(monkeypatch: pytest.MonkeyPatch) -> None:
    account = user(sms_mfa_enabled=True, phone="13800000000")
    install_db(FakeDB(ScalarResult(account), ScalarResult(account)))
    redis = MemoryRedis()
    install_redis(redis)  # type: ignore[arg-type]
    code = asyncio.run(issue_sms_code(redis, user_id=1))  # type: ignore[arg-type]
    ticket = _ticket("sms")

    with TestClient(app) as client:
        wrong = _post(client, ticket, _wrong_code(code))
        assert wrong.status_code == 400
        assert wrong.json()["detail"] == "验证码错误"
        assert redis.values.get("mfa:sms:1") is not None
        assert not any(key.startswith(CONSUMED_PREFIX) for key in redis.values)
        right = _post(client, ticket, code)

    assert right.status_code == 200
    assert right.json()["access_token"]
    assert "mfa:sms:1" not in redis.values
    assert any(key.startswith(CONSUMED_PREFIX) for key in redis.values)


def test_correct_code_consumes_ticket_and_replay_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB(ScalarResult(user(totp_enabled=True)), ScalarResult(user(totp_enabled=True))))
    redis = install_redis()
    monkeypatch.setattr(AuthService, "verify_totp", async_value(True))
    ticket = _ticket()

    with TestClient(app) as client:
        first = _post(client, ticket, "123456")
        replay = _post(client, ticket, "123456")

    assert first.status_code == 200
    assert replay.status_code == 401
    assert replay.json()["detail"] == "2FA 凭证无效或已过期"
    assert replay.json().get("access_token") in {None, ""}
    assert sum(key.startswith(CONSUMED_PREFIX) for key in redis.values) == 1


def test_consumed_ticket_precheck_does_not_burn_email_code() -> None:
    account = user(email_mfa_enabled=True)
    install_db(FakeDB(ScalarResult(account)))
    redis = MemoryRedis()
    install_redis(redis)  # type: ignore[arg-type]
    code = asyncio.run(issue_email_code(redis, user_id=1))  # type: ignore[arg-type]
    ticket = _ticket("email")
    payload = jwt.decode(ticket, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    redis.values[f"{CONSUMED_PREFIX}{payload['jti']}"] = "1"

    with TestClient(app) as client:
        rejected = _post(client, ticket, code)

    assert rejected.status_code == 401
    assert rejected.json()["detail"] == "2FA 凭证无效或已过期"
    assert redis.values.get("mfa:email:1") is not None


def test_stale_precheck_concurrent_correct_code_only_one_issues(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB(ScalarResult(user(totp_enabled=True)), ScalarResult(user(totp_enabled=True))))
    redis = StalePrecheckRedis()
    install_redis(redis)  # type: ignore[arg-type]
    monkeypatch.setattr(AuthService, "verify_totp", async_value(True))
    ticket = _ticket()

    with TestClient(app) as client:
        first = _post(client, ticket, "123456")
        second = _post(client, ticket, "123456")

    assert first.status_code == 200
    assert second.status_code == 401
    assert second.json()["detail"] == "2FA 凭证无效或已过期"
    assert sum(key.startswith(CONSUMED_PREFIX) for key in redis.values) == 1


@pytest.mark.asyncio
async def test_interleaved_concurrent_totp_single_winner(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = InterleavingRedis()
    db = FakeDB(ScalarResult(user(totp_enabled=True)), ScalarResult(user(totp_enabled=True)))
    monkeypatch.setattr(AuthService, "verify_totp", async_value(True))

    async def _issue(*_args: Any, **_kwargs: Any) -> TokenResponse:
        return TokenResponse(access_token="access", refresh_token="refresh")

    monkeypatch.setattr(auth_api, "issue_login_tokens", _issue)
    ticket = _ticket()
    request = Request(
        scope={
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/v1/auth/login/2fa",
            "raw_path": b"/api/v1/auth/login/2fa",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
    )
    data = Login2FARequest(two_fa_token=ticket, totp_code="123456")

    results = await asyncio.gather(
        auth_api.login_2fa(data, request, Response(), db, redis),  # type: ignore[arg-type]
        auth_api.login_2fa(data, request, Response(), db, redis),  # type: ignore[arg-type]
        return_exceptions=True,
    )

    issued = [item for item in results if isinstance(item, TokenResponse)]
    rejected = [item for item in results if isinstance(item, HTTPException)]
    assert len(issued) == 1
    assert len(rejected) == 1
    assert rejected[0].status_code == 401
    assert sum(key.startswith(CONSUMED_PREFIX) for key in redis.values) == 1


def test_expired_ticket_rejected_without_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB())
    redis = install_redis()
    calls: list[str] = []

    async def verify_totp(_db: Any, _user_id: int, code: str) -> bool:
        calls.append(code)
        return True

    monkeypatch.setattr(AuthService, "verify_totp", verify_totp)
    expired = jwt.encode(
        {
            "sub": "1",
            "username": "alice",
            "mfa_method": "totp",
            "type": "mfa",
            "requires_2fa": True,
            "jti": "expired-jti",
            "exp": int(time.time()) - 10,
        },
        settings.SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )

    with TestClient(app) as client:
        response = _post(client, expired, "123456")

    assert response.status_code == 401
    assert response.json()["detail"] == "2FA 凭证无效或已过期"
    assert calls == []
    assert not any(key.startswith(CONSUMED_PREFIX) for key in redis.values)


def test_forged_signature_rejected() -> None:
    install_db(FakeDB())
    install_redis()
    forged = jwt.encode(
        {
            "sub": "1",
            "username": "alice",
            "mfa_method": "totp",
            "type": "mfa",
            "requires_2fa": True,
            "jti": "forged-jti",
        },
        "not-the-secret-key",
        algorithm=settings.JWT_ALGORITHM,
    )

    with TestClient(app) as client:
        response = _post(client, forged, "123456")

    assert response.status_code == 401
    assert response.json()["detail"] == "2FA 凭证无效或已过期"


def test_non_mfa_type_and_missing_jti_rejected() -> None:
    install_db(FakeDB())
    install_redis()
    access = create_access_token({"sub": "1", "username": "alice"})
    no_jti = jwt.encode(
        {"sub": "1", "type": "mfa", "requires_2fa": True},
        settings.SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )

    with TestClient(app) as client:
        wrong_type = _post(client, access, "123456")
        missing_jti = _post(client, no_jti, "123456")

    assert wrong_type.status_code == 401
    assert wrong_type.json()["detail"] == "非法的 2FA 凭证"
    assert missing_jti.status_code == 401
    assert missing_jti.json()["detail"] == "非法的 2FA 凭证"


def test_cross_user_code_rejected_and_not_burned() -> None:
    bob = user(id=2, username="bob", email_mfa_enabled=True, tenant_id="tenant-b")
    install_db(FakeDB(ScalarResult(bob)))
    redis = MemoryRedis()
    install_redis(redis)  # type: ignore[arg-type]
    alice_code = asyncio.run(issue_email_code(redis, user_id=1))  # type: ignore[arg-type]
    ticket = _ticket("email", sub="2", username="bob")

    with TestClient(app) as client:
        response = _post(client, ticket, alice_code)

    assert response.status_code == 400
    assert response.json()["detail"] == "验证码错误"
    assert redis.values.get("mfa:email:1") is not None
    assert not any(key.startswith(CONSUMED_PREFIX) for key in redis.values)


def test_disabled_user_rejected() -> None:
    install_db(FakeDB(ScalarResult(user(totp_enabled=True, is_active=False))))
    redis = install_redis()

    with TestClient(app) as client:
        response = _post(client, _ticket(), "123456")

    assert response.status_code == 401
    assert response.json()["detail"] == "用户不存在或已被禁用"
    assert not any(key.startswith(CONSUMED_PREFIX) for key in redis.values)


def test_security_key_method_and_state_rejected_without_burning_code() -> None:
    account = user(email_mfa_enabled=True, security_key_mfa_enabled=True)
    install_db(FakeDB(ScalarResult(account), ScalarResult(account)))
    redis = MemoryRedis()
    install_redis(redis)  # type: ignore[arg-type]
    code = asyncio.run(issue_email_code(redis, user_id=1))  # type: ignore[arg-type]

    with TestClient(app) as client:
        key_method = _post(client, _ticket("security_key"), code)
        stale_totp = _post(client, _ticket("totp"), code)

    assert key_method.status_code == 401
    assert key_method.json()["detail"] == "无法登录"
    assert stale_totp.status_code == 401
    assert stale_totp.json()["detail"] == "无法登录"
    assert redis.values.get("mfa:email:1") is not None
    assert not any(key.startswith(CONSUMED_PREFIX) for key in redis.values)


def test_consume_set_nx_false_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB(ScalarResult(user(totp_enabled=True))))
    redis = FakeRedis(set_result=False)
    install_redis(redis)
    monkeypatch.setattr(AuthService, "verify_totp", async_value(True))

    with TestClient(app) as client:
        response = _post(client, _ticket(), "123456")

    assert response.status_code == 401
    assert response.json()["detail"] == "2FA 凭证无效或已过期"
    assert response.json().get("access_token") in {None, ""}


class PrecheckDownRedis(MemoryRedis):
    async def get(self, key: str) -> str | None:
        if key.startswith(CONSUMED_PREFIX):
            raise RedisConnectionError("redis down")
        return self.values.get(key)


class ConsumeDownRedis(MemoryRedis):
    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if key.startswith(CONSUMED_PREFIX):
            raise RedisConnectionError("redis down")
        return await super().set(key, value, ex=ex, nx=nx)


def test_redis_precheck_failure_fail_closed_and_code_intact() -> None:
    account = user(email_mfa_enabled=True)
    install_db(FakeDB(ScalarResult(account)))
    redis = PrecheckDownRedis()
    install_redis(redis)  # type: ignore[arg-type]
    code = asyncio.run(issue_email_code(redis, user_id=1))  # type: ignore[arg-type]

    with TestClient(app) as client:
        response = _post(client, _ticket("email"), code)

    assert response.status_code == 401
    assert response.json()["detail"] == "2FA 凭证无效或已过期"
    assert response.json().get("access_token") in {None, ""}
    assert redis.values.get("mfa:email:1") is not None


def test_redis_consume_write_failure_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB(ScalarResult(user(totp_enabled=True))))
    redis = ConsumeDownRedis()
    install_redis(redis)  # type: ignore[arg-type]
    monkeypatch.setattr(AuthService, "verify_totp", async_value(True))

    with TestClient(app) as client:
        response = _post(client, _ticket(), "123456")

    assert response.status_code == 401
    assert response.json()["detail"] == "2FA 凭证无效或已过期"
    assert response.json().get("access_token") in {None, ""}


def test_rate_limit_still_blocks_correct_code() -> None:
    install_db(FakeDB())
    redis = install_redis()
    redis.values[username_rate_key("alice")] = str(settings.RATE_LIMIT_LOGIN_PER_MINUTE)

    with TestClient(app) as client:
        response = _post(client, _ticket(), "123456")

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "60"


def test_wrong_codes_count_toward_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    limit = settings.RATE_LIMIT_LOGIN_PER_MINUTE
    install_db(FakeDB(*[ScalarResult(user(totp_enabled=True)) for _ in range(limit + 1)]))
    redis = install_redis()
    monkeypatch.setattr(AuthService, "verify_totp", async_value(False))
    ticket = _ticket()

    with TestClient(app) as client:
        for _ in range(limit):
            wrong = _post(client, ticket, "000000")
            assert wrong.status_code == 400
        blocked = _post(client, ticket, "000000")

    assert blocked.status_code == 429
    assert not any(key.startswith(CONSUMED_PREFIX) for key in redis.values)


def test_wrong_code_failure_audit_excludes_code(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB(ScalarResult(user(totp_enabled=True))))
    install_redis()
    monkeypatch.setattr(AuthService, "verify_totp", async_value(False))
    captured: list[dict[str, Any]] = []

    async def record_login_failed(**kwargs: Any) -> None:
        captured.append(kwargs)

    monkeypatch.setattr(auth_api, "record_login_failed", record_login_failed)

    with TestClient(app) as client:
        response = _post(client, _ticket(), "654321")

    assert response.status_code == 400
    assert len(captured) == 1
    assert captured[0]["method"] == "totp"
    assert "654321" not in str(captured[0])