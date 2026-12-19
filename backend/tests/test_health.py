"""API smoke tests for the FastAPI application shell."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

import app.main as main_module
from app.main import app


def test_health_endpoint_returns_versioned_ok() -> None:
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "0.1.0"}


@pytest.fixture
async def sqlite_engine() -> AsyncGenerator[AsyncEngine, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        yield engine
    finally:
        await engine.dispose()


class _FakeRedis:
    def __init__(self, *, error: Exception | None = None, delay_seconds: float = 0.0) -> None:
        self._error = error
        self._delay_seconds = delay_seconds
        self.closed = False

    async def ping(self) -> bool:
        if self._delay_seconds:
            await asyncio.sleep(self._delay_seconds)
        if self._error is not None:
            raise self._error
        return True

    async def aclose(self) -> None:
        self.closed = True


class _BrokenEngine:
    def connect(self) -> Any:
        raise RuntimeError("secret-db-connection-detail")

    async def dispose(self) -> None:
        return None


def _patch_redis(monkeypatch: pytest.MonkeyPatch, fake: _FakeRedis) -> None:
    monkeypatch.setattr(main_module, "create_redis_client", lambda **_kwargs: fake)


def test_health_ready_returns_ok_when_database_and_redis_pass(
    monkeypatch: pytest.MonkeyPatch, sqlite_engine: AsyncEngine
) -> None:
    monkeypatch.setattr(main_module, "engine", sqlite_engine)
    fake = _FakeRedis()
    _patch_redis(monkeypatch, fake)

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "checks": {"database": "ok", "redis": "ok"},
    }
    assert fake.closed


def test_health_ready_returns_503_when_database_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module, "engine", _BrokenEngine())
    _patch_redis(monkeypatch, _FakeRedis())

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body == {
        "status": "unavailable",
        "checks": {"database": "error", "redis": "ok"},
    }
    assert "secret-db-connection-detail" not in response.text


def test_health_ready_returns_503_when_redis_fails(
    monkeypatch: pytest.MonkeyPatch, sqlite_engine: AsyncEngine
) -> None:
    monkeypatch.setattr(main_module, "engine", sqlite_engine)
    fake = _FakeRedis(error=RuntimeError("secret-redis-connection-detail"))
    _patch_redis(monkeypatch, fake)

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"database": "ok", "redis": "error"},
    }
    assert "secret-redis-connection-detail" not in response.text
    assert fake.closed


def test_health_ready_returns_503_when_redis_ping_times_out(
    monkeypatch: pytest.MonkeyPatch, sqlite_engine: AsyncEngine
) -> None:
    monkeypatch.setattr(main_module, "engine", sqlite_engine)
    monkeypatch.setattr(main_module, "READINESS_CHECK_TIMEOUT_SECONDS", 0.05)
    fake = _FakeRedis(delay_seconds=0.5)
    _patch_redis(monkeypatch, fake)

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "ok", "redis": "error"}
    assert fake.closed


def test_health_liveness_stays_ok_when_dependencies_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module, "engine", _BrokenEngine())
    _patch_redis(monkeypatch, _FakeRedis(error=RuntimeError("redis down")))

    with TestClient(app) as client:
        ready = client.get("/health/ready")
        live = client.get("/health")

    assert ready.status_code == 503
    assert ready.json()["checks"] == {"database": "error", "redis": "error"}
    assert live.status_code == 200
    assert live.json() == {"status": "ok", "version": "0.1.0"}
