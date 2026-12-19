"""#t76 CAS：HTTPS、票据校验、不自动开户、不跟随开放重定向。"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import auth as auth_api
from app.api import cas as cas_api
from app.core.database import Base, get_db, get_read_db
from app.core.deps import get_redis
from app.core.security import hash_password
from app.main import app
from app.models.cas import CasProvider
from app.models.user import User
from app.services.cas_auth import build_login_url, parse_cas_username, validate_cas_server_url

SUCCESS_XML = """
<cas:serviceResponse xmlns:cas="http://www.yale.edu/tp/cas">
  <cas:authenticationSuccess>
    <cas:user>alice</cas:user>
  </cas:authenticationSuccess>
</cas:serviceResponse>
"""


def test_cas_server_must_be_https_and_username_comes_from_success_xml() -> None:
    assert validate_cas_server_url("https://cas.example.test/cas") == "https://cas.example.test/cas"
    with pytest.raises(ValueError, match="CAS_SERVER_MUST_BE_HTTPS"):
        validate_cas_server_url("http://cas.example.test/cas")
    with pytest.raises(ValueError, match="CAS_RESPONSE_INVALID"):
        parse_cas_username("<!DOCTYPE foo [<!ENTITY xxe SYSTEM 'file:///etc/passwd'>]>")
    assert parse_cas_username(SUCCESS_XML) == "alice"
    with pytest.raises(ValueError, match="CAS_AUTH_FAILED"):
        parse_cas_username(
            '<cas:serviceResponse xmlns:cas="http://www.yale.edu/tp/cas"><cas:authenticationFailure code="INVALID_TICKET">nope</cas:authenticationFailure></cas:serviceResponse>'
        )
    login_url = build_login_url(server_url="https://cas.example.test", service_url="https://app.example.test/callback")
    assert login_url.startswith("https://cas.example.test/login?service=")
    assert "password" not in login_url


@pytest.mark.parametrize(
    "body",
    [
        "",
        "not xml",
        "<cas:serviceResponse xmlns:cas='http://www.yale.edu/tp/cas'><cas:authenticationSuccess>",
        "<?xml version='1.0'?><!DOCTYPE r [<!ENTITY a 'x'>]><r>&a;</r>",
        # DOCTYPE / 外部 DTD 一律拒绝（字符串预检 + defusedxml forbid_dtd 双层）。
        "<?xml version='1.0'?><!DOCTYPE r SYSTEM 'http://evil.test/x.dtd'><r/>",
        # C-8（第 12 条）：无实体、无外部引用的纯 DOCTYPE 也拒绝（forbid_dtd=True）。
        "<?xml version='1.0'?><!DOCTYPE r><r/>",
        "<!DOCTYPE cas:serviceResponse><cas:serviceResponse xmlns:cas='http://www.yale.edu/tp/cas'/>",
    ],
)
def test_cas_username_rejects_malformed_or_dtd_xml(body: str) -> None:
    with pytest.raises(ValueError, match="CAS_RESPONSE_INVALID"):
        parse_cas_username(body)


def test_cas_username_parses_success_with_xml_declaration_and_attributes() -> None:
    body = (
        "<?xml version='1.0' encoding='UTF-8'?>"
        '<cas:serviceResponse xmlns:cas="http://www.yale.edu/tp/cas">'
        "<cas:authenticationSuccess><cas:user> bob </cas:user>"
        "<cas:attributes><cas:email>bob@example.test</cas:email></cas:attributes>"
        "</cas:authenticationSuccess></cas:serviceResponse>"
    )
    assert parse_cas_username(body) == "bob"
    with pytest.raises(ValueError, match="CAS_AUTH_FAILED"):
        parse_cas_username(body.replace(" bob ", "bo b"))


class MemoryRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        del ex
        self.values[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def delete(self, key: str) -> int:
        return 1 if self.values.pop(key, None) is not None else 0


class FakeValidator:
    def __init__(self, username: str = "alice") -> None:
        self.username = username
        self.tickets: list[str] = []

    async def validate(self, *, server_url: str, service_url: str, ticket: str) -> str:
        del server_url, service_url
        self.tickets.append(ticket)
        return self.username


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cas_callback_binds_existing_user_and_rejects_unknown(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def override_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db
    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    validator = FakeValidator()
    monkeypatch.setattr(cas_api, "cas_validator", validator)

    async def _allow(*_args: object, **_kwargs: object) -> None:
        return None

    async def _tokens(_db: object, account: User, *, extra: dict[str, object] | None = None) -> dict[str, object]:
        del extra
        return {"sub": str(account.id), "username": account.username, "permissions": ["assets:read"]}

    monkeypatch.setattr(cas_api, "_enforce_login_acl", _allow)
    monkeypatch.setattr(auth_api, "_token_data_for_user", _tokens)
    async with session_factory() as session:
        session.add(
            User(
                id=1,
                username="alice",
                email="alice@example.test",
                tenant_id="tenant-a",
                password_hash=hash_password("local"),
                is_active=True,
            )
        )
        session.add(
            CasProvider(
                id="cas1",
                tenant_id="tenant-a",
                enabled=True,
                display_name="公司 CAS",
                server_url="https://cas.example.test/cas",
            )
        )
        await session.commit()

    with TestClient(app) as client:
        start = client.get("/api/v1/auth/cas/start?tenant_id=tenant-a&next=//evil.example", follow_redirects=False)
        assert start.status_code == 302
        assert start.headers["location"].startswith("https://cas.example.test/cas/login?service=")
        assert "evil.example" not in start.headers["location"]
        state_key = next(key for key in redis.values if key.startswith("cas:state:"))
        state = state_key.removeprefix("cas:state:")
        callback = client.get(
            f"/api/v1/auth/cas/callback?ticket=ST-abc123&state={state}",
            follow_redirects=False,
        )
        validator.username = "bob"
        missing_start = client.get("/api/v1/auth/cas/start?tenant_id=tenant-a", follow_redirects=False)
        missing_state = next(key for key in redis.values if key.startswith("cas:state:")).removeprefix("cas:state:")
        missing = client.get(
            f"/api/v1/auth/cas/callback?ticket=ST-missing1&state={missing_state}",
            follow_redirects=False,
        )

    app.dependency_overrides.clear()
    assert callback.status_code == 302
    assert "provider=cas" in callback.headers["location"]
    assert "ST-abc123" not in callback.headers["location"]
    assert validator.tickets == ["ST-abc123", "ST-missing1"]
    assert missing_start.status_code == 302
    assert "error=" in missing.headers["location"]
    assert "ST-missing1" not in missing.headers["location"]
