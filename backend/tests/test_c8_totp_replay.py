"""C-8（S-12 第 43 条剩余）：TOTP 全局防重放。

登录 2FA 与安全密钥 step-up 共用「用户 + 验证码摘要」原子标记（SET NX EX，TTL 覆盖
±1 时间窗）。同一码窗口内重放/并发只放行一次；失败码不标记可重试；Redis 不可用
fail-closed。票据一次性（B-5）语义保持：同票据重放仍在票据消费处拒 401。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.requests import Request

from app.api import auth as auth_api
from app.api import security_keys as security_keys_api
from app.core.security import create_mfa_token
from app.main import app
from app.models.user import User
from app.schemas.auth import Login2FARequest, TokenResponse
from app.services.auth import AuthService
from app.services.login_sessions import TOTP_REPLAY_PREFIX
from tests.test_auth_api_and_service import (
    FakeDB,
    ScalarResult,
    async_value,
    install_db,
    install_redis,
    user,
)


@pytest.fixture(autouse=True)
def clear_overrides() -> Any:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def allow_login(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _allow(*_a: Any, **_k: Any) -> None:
        return None

    async def _token_data(db: Any, account: User, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        del db
        payload: dict[str, Any] = {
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

    monkeypatch.setattr(auth_api, "_enforce_login_acl", _allow)
    monkeypatch.setattr(auth_api, "_token_data_for_user", _token_data)


def _ticket(sub: str = "1", username: str = "alice") -> str:
    return create_mfa_token({"sub": sub, "username": username, "mfa_method": "totp"})


def _post(client: TestClient, ticket: str, code: str) -> Any:
    return client.post("/api/v1/auth/login/2fa", json={"two_fa_token": ticket, "totp_code": code})


def test_same_code_different_tickets_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB(ScalarResult(user(totp_enabled=True)), ScalarResult(user(totp_enabled=True))))
    redis = install_redis()
    monkeypatch.setattr(AuthService, "verify_totp", async_value(True))
    with TestClient(app) as client:
        first = _post(client, _ticket(), "123456")
        replay = _post(client, _ticket(), "123456")  # 不同票据，同码
    assert first.status_code == 200
    assert replay.status_code == 400
    assert replay.json()["detail"] == "TOTP 验证码错误"
    assert sum(key.startswith(TOTP_REPLAY_PREFIX) for key in redis.values) == 1


def test_wrong_code_not_marked_and_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB(ScalarResult(user(totp_enabled=True)), ScalarResult(user(totp_enabled=True))))
    redis = install_redis()
    results = iter([False, True])

    async def verify(_db: Any, _uid: int, _code: str) -> bool:
        return next(results)

    monkeypatch.setattr(AuthService, "verify_totp", verify)
    ticket = _ticket()
    with TestClient(app) as client:
        wrong = _post(client, ticket, "000000")
        assert wrong.status_code == 400
        assert not any(key.startswith(TOTP_REPLAY_PREFIX) for key in redis.values)
        right = _post(client, ticket, "123456")
    assert right.status_code == 200


@pytest.mark.asyncio
async def test_concurrent_same_code_single_winner(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_mfa_challenge_consumption import InterleavingRedis

    redis = InterleavingRedis()
    db = FakeDB(ScalarResult(user(totp_enabled=True)), ScalarResult(user(totp_enabled=True)))
    monkeypatch.setattr(AuthService, "verify_totp", async_value(True))

    async def _issue(*_a: Any, **_k: Any) -> TokenResponse:
        return TokenResponse(access_token="access", refresh_token="refresh")

    monkeypatch.setattr(auth_api, "issue_login_tokens", _issue)
    request = Request(
        scope={
            "type": "http", "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": "/api/v1/auth/login/2fa", "raw_path": b"/api/v1/auth/login/2fa",
            "query_string": b"", "headers": [], "client": ("127.0.0.1", 1), "server": ("t", 80),
        }
    )
    # 两张不同票据、同一码并发：全局防重放只放行一个。
    data1 = Login2FARequest(two_fa_token=_ticket(), totp_code="123456")
    data2 = Login2FARequest(two_fa_token=_ticket(), totp_code="123456")
    results = await asyncio.gather(
        auth_api.login_2fa(data1, request, Response(), db, redis),  # type: ignore[arg-type]
        auth_api.login_2fa(data2, request, Response(), db, redis),  # type: ignore[arg-type]
        return_exceptions=True,
    )
    issued = [r for r in results if isinstance(r, TokenResponse)]
    rejected = [r for r in results if isinstance(r, HTTPException)]
    assert len(issued) == 1
    assert len(rejected) == 1
    assert rejected[0].status_code == 400
    assert sum(key.startswith(TOTP_REPLAY_PREFIX) for key in redis.values) == 1


class TotpReplayDownRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if key.startswith(TOTP_REPLAY_PREFIX):
            raise RedisConnectionError("down")
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def delete(self, key: str) -> int:
        return 1 if self.values.pop(key, None) is not None else 0


def test_redis_down_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    install_db(FakeDB(ScalarResult(user(totp_enabled=True))))
    install_redis(TotpReplayDownRedis())  # type: ignore[arg-type]
    monkeypatch.setattr(AuthService, "verify_totp", async_value(True))
    with TestClient(app) as client:
        response = _post(client, _ticket(), "123456")
    assert response.status_code == 503
    assert response.json()["detail"] == "暂时无法登录"
    assert response.json().get("access_token") in {None, ""}


def test_step_up_same_code_replay_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    # step-up 与登录共用防重放：先用掉码，再 step-up 同码被拒。
    from app.services.login_sessions import consume_totp_replay

    account = user(totp_enabled=True)
    install_db(FakeDB(ScalarResult(account), ScalarResult(account)))
    redis = install_redis()
    monkeypatch.setattr(AuthService, "verify_totp", async_value(True))
    asyncio.run(consume_totp_replay(redis, user_id=account.id, code="123456"))  # type: ignore[arg-type]

    async def _load(_db: Any, _user: Any, **_k: Any) -> User:
        return account

    monkeypatch.setattr(security_keys_api, "_load_current_user", _load)
    from app.core.deps import current_login_user

    app.dependency_overrides[current_login_user] = lambda: {
        "id": str(account.id), "username": account.username, "tenant_id": "default", "permissions": [],
    }
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/security-keys/step-up",
            json={"purpose": "register", "code": "123456"},
        )
    assert response.status_code == 400
    assert response.json()["detail"] == security_keys_api.VERIFY_FAIL