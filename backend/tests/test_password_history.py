"""密码历史 Studio 锁：复用当前/近 5 条拒绝；裁剪后可再用；不泄露 hash；IdP-only 不误拦。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.sql import Select
from sqlalchemy.sql.dml import Delete

from app.core.database import get_db
from app.core.deps import current_user
from app.core.security import hash_password, verify_password
from app.main import app
from app.models.user import PasswordHistory, User
from app.services import auth as auth_service_module
from app.services.auth import AuthService
from app.services.password_history import (
    PASSWORD_HISTORY_KEEP,
    REUSE_REJECT_MESSAGE,
    enqueue_password_history,
    has_usable_local_password,
    reject_if_password_reused,
)


class ScalarResult:
    def __init__(self, value: Any = None, values: list[Any] | None = None) -> None:
        self.value = value
        self.values = values if values is not None else ([] if value is None else [value])

    def scalar_one_or_none(self) -> Any:
        return self.value

    def scalars(self) -> ScalarResult:
        return self

    def all(self) -> list[Any]:
        return list(self.values)


class HistoryDB:
    """最小内存会话：支撑 User 查询 + PasswordHistory 入队/裁剪。"""

    def __init__(self, user: User | None) -> None:
        self.user = user
        self.history: list[PasswordHistory] = []
        self._next_id = 1
        self.commits = 0
        self.added: list[Any] = []

    def _ordered(self) -> list[PasswordHistory]:
        return sorted(self.history, key=lambda row: (row.created_at, row.id), reverse=True)

    async def execute(self, statement: Any) -> ScalarResult:
        if isinstance(statement, Delete):
            keep = {row.id for row in self._ordered()[:PASSWORD_HISTORY_KEEP]}
            self.history = [row for row in self.history if row.id in keep]
            return ScalarResult(None)

        if isinstance(statement, Select):
            froms = [getattr(e, "name", str(e)) for e in statement.get_final_froms()]
            cols = [str(c) for c in statement.selected_columns]
            if any("users" == f or f.endswith(".users") or f == "users" for f in froms) or any(
                "users" in f for f in froms
            ):
                if not any("password_history" in f for f in froms):
                    return ScalarResult(self.user)
            if any("password_history" in f for f in froms):
                ordered = self._ordered()
                if any("password_hash" in c for c in cols):
                    return ScalarResult(
                        values=[row.password_hash for row in ordered[:PASSWORD_HISTORY_KEEP]]
                    )
                return ScalarResult(values=[row.id for row in ordered])

        raise AssertionError(f"unexpected SQL: {statement}")

    def add(self, obj: Any) -> None:
        self.added.append(obj)
        if isinstance(obj, PasswordHistory):
            if getattr(obj, "id", None) is None:
                obj.id = self._next_id
                self._next_id += 1
            if getattr(obj, "created_at", None) is None:
                obj.created_at = datetime.now(UTC)
            self.history.append(obj)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.commits += 1

    async def refresh(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = 1


def _user(**overrides: Any) -> User:
    base = {
        "id": 1,
        "username": "alice",
        "display_name": "Alice",
        "email": "alice@example.test",
        "tenant_id": "default",
        "password_hash": hash_password("AlphaPass1!"),
        "is_active": True,
        "is_superuser": False,
        "totp_enabled": False,
        "totp_secret": None,
    }
    base.update(overrides)
    return User(**base)


def test_has_usable_local_password_detects_idp_only() -> None:
    assert has_usable_local_password(_user())
    assert not has_usable_local_password(_user(password_hash=""))
    assert not has_usable_local_password(_user(password_hash="idp-placeholder"))
    assert not has_usable_local_password(_user(password_hash="sha256deadbeef"))


@pytest.mark.asyncio
async def test_reject_reuses_current_and_history_with_bcrypt_not_sha256() -> None:
    user = _user(password_hash=hash_password("Current1!"))
    db = HistoryDB(user)
    db.add(
        PasswordHistory(
            user_id=1,
            password_hash=hash_password("HistoryA1!"),
            created_at=datetime.now(UTC) - timedelta(days=2),
        )
    )
    db.add(
        PasswordHistory(
            user_id=1,
            password_hash=hash_password("HistoryB1!"),
            created_at=datetime.now(UTC) - timedelta(days=1),
        )
    )

    with pytest.raises(ValueError, match=REUSE_REJECT_MESSAGE):
        await reject_if_password_reused(db, user=user, new_password="Current1!")
    with pytest.raises(ValueError, match=REUSE_REJECT_MESSAGE):
        await reject_if_password_reused(db, user=user, new_password="HistoryA1!")
    await reject_if_password_reused(db, user=user, new_password="BrandNew9!")


@pytest.mark.asyncio
async def test_idp_only_not_blocked_by_empty_history() -> None:
    user = _user(password_hash="")
    db = HistoryDB(user)
    await reject_if_password_reused(db, user=user, new_password="AnyPass1!")


@pytest.mark.asyncio
async def test_enqueue_trims_to_five_and_allows_reuse_outside() -> None:
    user = _user(password_hash=hash_password("CurrentX1!"))
    db = HistoryDB(user)
    base = datetime.now(UTC)
    plains = [f"OldPass{i}x!" for i in range(5)]
    for i, plain in enumerate(plains):
        db.add(
            PasswordHistory(
                user_id=1,
                password_hash=hash_password(plain),
                created_at=base + timedelta(minutes=i),
            )
        )
    assert len(db.history) == 5

    # 入队第 6 条（当前即将被替换的 hash），裁剪后仍为 5
    retiring = hash_password("RetireMe1!")
    user.password_hash = retiring
    await enqueue_password_history(db, user=user, old_password_hash=retiring)
    assert len(db.history) == PASSWORD_HISTORY_KEEP

    # 最早 OldPass0x! 已被裁掉，可再使用；仍在窗口的不可
    user.password_hash = hash_password("CurrentX1!")
    await reject_if_password_reused(db, user=user, new_password=plains[0])
    with pytest.raises(ValueError, match=REUSE_REJECT_MESSAGE):
        await reject_if_password_reused(db, user=user, new_password=plains[-1])


@pytest.mark.asyncio
async def test_change_password_enqueues_and_rejects_reuse(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _min_length(_db: Any, _tenant_id: str) -> int:
        return 8

    async def _no_leak(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(auth_service_module, "password_min_length_for_tenant", _min_length)
    monkeypatch.setattr(auth_service_module, "reject_if_leaked", _no_leak)

    first = "AlphaPass1!"
    second = "BravoPass2!"
    third = "CharlieP3!"
    user = _user(password_hash=hash_password(first))
    db = HistoryDB(user)

    await AuthService.change_password(db, 1, first, second)
    assert verify_password(second, user.password_hash)
    assert len(db.history) == 1
    assert verify_password(first, db.history[0].password_hash)

    with pytest.raises(ValueError, match=REUSE_REJECT_MESSAGE):
        await AuthService.change_password(db, 1, second, first)
    with pytest.raises(ValueError, match=REUSE_REJECT_MESSAGE):
        await AuthService.change_password(db, 1, second, second)

    await AuthService.change_password(db, 1, second, third)
    assert len(db.history) == 2


@pytest.mark.asyncio
async def test_reset_local_password_enqueues_when_shadow_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _min_length(_db: Any, _tenant_id: str) -> int:
        return 8

    async def _no_leak(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(auth_service_module, "password_min_length_for_tenant", _min_length)
    monkeypatch.setattr(auth_service_module, "reject_if_leaked", _no_leak)

    user = _user(password_hash=hash_password("AlphaPass1!"))
    db = HistoryDB(user)
    await AuthService.reset_local_password(db, 1, "DeltaPass4!")
    assert verify_password("DeltaPass4!", user.password_hash)
    assert len(db.history) == 1
    with pytest.raises(ValueError, match=REUSE_REJECT_MESSAGE):
        await AuthService.reset_local_password(db, 1, "AlphaPass1!")


@pytest.mark.asyncio
async def test_reset_idp_only_sets_shadow_without_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _min_length(_db: Any, _tenant_id: str) -> int:
        return 8

    async def _no_leak(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(auth_service_module, "password_min_length_for_tenant", _min_length)
    monkeypatch.setattr(auth_service_module, "reject_if_leaked", _no_leak)

    user = _user(password_hash="", auth_type="oidc")
    db = HistoryDB(user)
    await AuthService.reset_local_password(db, 1, "FirstLocal1!")
    assert has_usable_local_password(user)
    assert db.history == []


@pytest.mark.asyncio
async def test_change_password_api_returns_reuse_copy_without_hash_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = _user(password_hash=hash_password("AlphaPass1!"))
    db = HistoryDB(user)

    async def _min_length(_db: Any, _tenant_id: str) -> int:
        return 8

    async def _no_leak(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(auth_service_module, "password_min_length_for_tenant", _min_length)
    monkeypatch.setattr(auth_service_module, "reject_if_leaked", _no_leak)

    async def override_db() -> Any:
        yield db

    async def override_user() -> dict[str, Any]:
        return {"id": 1, "username": "alice", "tenant_id": "default", "permissions": []}

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[current_user] = override_user
    try:
        client = TestClient(app)
        await AuthService.change_password(db, 1, "AlphaPass1!", "BravoPass2!")
        resp = client.post(
            "/api/v1/auth/password/change",
            json={"old_password": "BravoPass2!", "new_password": "AlphaPass1!"},
        )
        assert resp.status_code == 400
        blob = str(resp.json())
        assert REUSE_REJECT_MESSAGE in blob
        assert "password_hash" not in blob
        assert "$2a$" not in blob and "$2b$" not in blob
    finally:
        app.dependency_overrides.clear()
