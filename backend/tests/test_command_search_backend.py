"""#t78 命令搜索多后端适配器契约测试。"""

from __future__ import annotations

import httpx
import pytest
from pydantic import ValidationError

from app.api.session_recording_schemas import SessionCommandEventResponse
from app.api.session_recordings import search_session_commands
from app.core.config import Settings, settings
from app.services.command_search import (
    CommandSearchBackendError,
    CommandSearchHit,
    CommandSearchResult,
    ElasticsearchCommandSearchBackend,
)


@pytest.mark.asyncio
async def test_elasticsearch_command_search_scopes_tenant_and_parses_hits() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "hits": {
                    "total": {"value": 1, "relation": "eq"},
                    "hits": [
                        {
                            "_source": {
                                "id": 7,
                                "tenant_id": "tenant-a",
                                "recording_id": 3,
                                "session_id": "session-a",
                                "sequence": 1,
                                "command": "whoami",
                                "exit_code": 0,
                                "output_excerpt": "uid=1000",
                                "occurred_at": "2026-09-30T12:00:00Z",
                            }
                        }
                    ],
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        backend = ElasticsearchCommandSearchBackend(
            endpoint="https://search.example.test",
            index="janusgate-command-events",
            bearer_token="search-token",
            http_client=client,
        )
        result = await backend.search(tenant_id="tenant-a", query="whoami", limit=50)

    assert len(result.items) == 1
    assert result.total == 1
    assert result.items[0].command == "whoami"
    assert requests[0].url.path == "/janusgate-command-events/_search"
    assert "search-token" not in str(requests[0].url)
    assert requests[0].headers["authorization"] == "Bearer search-token"
    body = httpx.Request("POST", "https://example.test", content=requests[0].content).read()
    assert b"tenant-a" in body


@pytest.mark.asyncio
async def test_elasticsearch_command_search_rejects_non_2xx_without_response_leak() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(503, text="password=downstream-secret")
        )
    ) as client:
        backend = ElasticsearchCommandSearchBackend(
            endpoint="https://search.example.test",
            index="commands",
            bearer_token="search-token",
            http_client=client,
        )
        with pytest.raises(CommandSearchBackendError, match="COMMAND_SEARCH_BACKEND_UNAVAILABLE") as exc_info:
            await backend.search(tenant_id="tenant-a", query="secret", limit=10)

    assert "downstream-secret" not in str(exc_info.value)


def test_command_search_settings_require_https_and_credentials() -> None:
    with pytest.raises(ValidationError, match="COMMAND_SEARCH_ENDPOINT"):
        Settings(
            SECRET_KEY="test-secret-key-test-secret-key-32",
            COMMAND_SEARCH_BACKEND="elasticsearch",
            COMMAND_SEARCH_ENDPOINT="http://search.example.test",
            COMMAND_SEARCH_INDEX="commands",
            COMMAND_SEARCH_BEARER_TOKEN="token",
            _env_file=None,
        )

    with pytest.raises(ValidationError, match="COMMAND_SEARCH_BEARER_TOKEN"):
        Settings(
            SECRET_KEY="test-secret-key-test-secret-key-32",
            COMMAND_SEARCH_BACKEND="elasticsearch",
            COMMAND_SEARCH_ENDPOINT="https://search.example.test",
            COMMAND_SEARCH_INDEX="commands",
            _env_file=None,
        )


@pytest.mark.asyncio
async def test_command_search_route_uses_configured_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeBackend:
        async def search(self, *, tenant_id: str, query: str, limit: int) -> CommandSearchResult:
            assert tenant_id == "tenant-a"
            assert query == "whoami"
            assert limit == 200
            return CommandSearchResult(
                items=[
                    CommandSearchHit(
                        id=7,
                        tenant_id=tenant_id,
                        recording_id=3,
                        session_id="session-a",
                        sequence=1,
                        command="whoami",
                        exit_code=0,
                        output_excerpt="uid=1000",
                        occurred_at=None,
                    )
                ],
                total=1,
            )

    monkeypatch.setattr(settings, "COMMAND_SEARCH_BACKEND", "elasticsearch")
    monkeypatch.setattr(
        "app.api.session_recordings.ElasticsearchCommandSearchBackend",
        lambda **_kwargs: FakeBackend(),
    )
    response = await search_session_commands(
        query="whoami",
        db=None,  # type: ignore[arg-type]
        user={"id": "user-1", "tenant_id": "tenant-a", "permissions": ["session-recordings:read"]},
    )

    assert response.total == 1
    assert isinstance(response.items[0], SessionCommandEventResponse)
    assert response.items[0].command == "whoami"
