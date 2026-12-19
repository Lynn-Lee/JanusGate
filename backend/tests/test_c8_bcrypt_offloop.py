"""C-8（S-13）：bcrypt 口令校验/哈希移出事件循环。

async 调用点经 ``asyncio.to_thread`` 在线程池跑 bcrypt，事件循环不被阻塞。
用「阻塞函数所在线程 id != 事件循环线程 id」与「阻塞期间并发协程仍可调度」证明。
同步函数保留供 CLI/测试，语义不变。
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest

from app.services import auth as auth_service
from app.services.auth import AuthService
from tests.test_auth_api_and_service import FakeDB, ScalarResult, user


@pytest.mark.asyncio
async def test_authenticate_verify_runs_off_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}

    def blocking_verify(plain: str, hashed: str) -> bool:
        seen["thread"] = threading.get_ident()
        time.sleep(0.05)
        return True

    monkeypatch.setattr(auth_service, "verify_password", blocking_verify)
    db = FakeDB(ScalarResult(user(password_hash="$2b$12$abcdefghijklmnopqrstuu")))
    result = await AuthService.authenticate(db, "alice", "Password1!")
    assert result is not None
    assert seen["thread"] != loop_thread


@pytest.mark.asyncio
async def test_event_loop_schedules_during_blocking_verify(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocking_verify(plain: str, hashed: str) -> bool:
        time.sleep(0.2)
        return True

    monkeypatch.setattr(auth_service, "verify_password", blocking_verify)
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        for _ in range(40):
            await asyncio.sleep(0.01)
            ticks += 1

    db = FakeDB(ScalarResult(user(password_hash="$2b$12$abcdefghijklmnopqrstuu")))
    await asyncio.gather(
        AuthService.authenticate(db, "alice", "Password1!"),
        ticker(),
    )
    # 若 bcrypt 阻塞事件循环，ticker 在 0.2s 内几乎无法推进。
    assert ticks >= 10


@pytest.mark.asyncio
async def test_create_user_hash_runs_off_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}

    def blocking_hash(password: str) -> str:
        seen["thread"] = threading.get_ident()
        time.sleep(0.05)
        return "$2b$12$abcdefghijklmnopqrstuu"

    async def min_length(_db: Any, _tenant_id: str) -> int:
        return 8

    async def no_leak(_db: Any, *, tenant_id: str, password: str) -> None:
        return None

    monkeypatch.setattr(auth_service, "hash_password", blocking_hash)
    monkeypatch.setattr(auth_service, "password_min_length_for_tenant", min_length)
    monkeypatch.setattr(auth_service, "reject_if_leaked", no_leak)
    created = await AuthService.create_user(FakeDB(), "bob", "Password1!")
    assert created.password_hash == "$2b$12$abcdefghijklmnopqrstuu"
    assert seen["thread"] != loop_thread


@pytest.mark.asyncio
async def test_password_history_verify_runs_off_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import password_history

    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}

    def blocking_verify(plain: str, hashed: str) -> bool:
        seen["thread"] = threading.get_ident()
        return False

    monkeypatch.setattr(password_history, "verify_password", blocking_verify)
    account = user(password_hash="$2b$12$abcdefghijklmnopqrstuu")
    # 无历史行：只校验当前 hash，仍走 to_thread。
    await password_history.reject_if_password_reused(FakeDB(ScalarResult(values=[])), user=account, new_password="Password1!")
    assert seen["thread"] != loop_thread


def test_sync_functions_still_available_for_cli() -> None:
    # 同步 hash/verify 保留（CLI bootstrap 与测试用），语义不变。
    from app.core.security import hash_password, verify_password

    digest = hash_password("Password1!")
    assert digest.startswith("$2b$")
    assert verify_password("Password1!", digest) is True
    assert verify_password("wrong", digest) is False