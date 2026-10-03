"""#t78 可替换命令检索后端。

数据库全文检索仍是默认实现；Elasticsearch/OpenSearch 适配器只接收脱敏命令事件摘要，
所有请求强制 HTTPS + Bearer，并把 tenant filter 放进服务端查询体，后端不可用或响应
结构不可信时统一 fail-closed，不把下游响应体返回给调用方。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import quote, urlsplit

import httpx


@dataclass(frozen=True)
class CommandSearchHit:
    id: int
    tenant_id: str
    recording_id: int
    session_id: str
    sequence: int
    command: str
    exit_code: int | None
    output_excerpt: str
    occurred_at: datetime | None


@dataclass(frozen=True)
class CommandSearchResult:
    items: list[CommandSearchHit]
    total: int


class CommandSearchBackend(Protocol):
    async def search(self, *, tenant_id: str, query: str, limit: int) -> CommandSearchResult: ...


class CommandSearchBackendError(RuntimeError):
    """命令检索后端不可用或返回了不可信结构。"""


class ElasticsearchCommandSearchBackend:
    """通过 HTTPS 查询 Elasticsearch/OpenSearch 的脱敏命令事件索引。"""

    def __init__(
        self,
        *,
        endpoint: str,
        index: str,
        bearer_token: str,
        timeout_seconds: float = 5.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        parsed = urlsplit(endpoint.rstrip("/"))
        if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError("COMMAND_SEARCH_ENDPOINT must be an HTTPS origin")
        if not index.strip():
            raise ValueError("COMMAND_SEARCH_INDEX must be set")
        if not bearer_token.strip():
            raise ValueError("COMMAND_SEARCH_BEARER_TOKEN must be set")
        self._endpoint = endpoint.rstrip("/")
        self._index = index.strip()
        self._bearer_token = bearer_token
        self._timeout_seconds = timeout_seconds
        self._http_client = http_client

    async def search(self, *, tenant_id: str, query: str, limit: int) -> CommandSearchResult:
        if not tenant_id.strip() or not query.strip():
            raise CommandSearchBackendError("COMMAND_SEARCH_INVALID_QUERY")
        path = f"/{quote(self._index, safe='-_.~')}/_search"
        url = f"{self._endpoint}{path}"
        payload = {
            "size": max(1, min(limit, 200)),
            "track_total_hits": True,
            "query": {
                "bool": {
                    "filter": [{"term": {"tenant_id.keyword": tenant_id}}],
                    "must": [
                        {
                            "simple_query_string": {
                                "query": query,
                                "fields": ["command", "output_excerpt"],
                            }
                        }
                    ],
                }
            },
            "sort": [{"occurred_at": "desc"}, {"id": "desc"}],
        }
        headers = {
            "authorization": f"Bearer {self._bearer_token}",
            "content-type": "application/json",
        }
        client = self._http_client or httpx.AsyncClient(timeout=self._timeout_seconds)
        owns_client = self._http_client is None
        try:
            try:
                response = await client.post(url, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                raise CommandSearchBackendError("COMMAND_SEARCH_BACKEND_UNAVAILABLE") from exc
        finally:
            if owns_client:
                await client.aclose()
        if response.status_code < 200 or response.status_code >= 300:
            raise CommandSearchBackendError("COMMAND_SEARCH_BACKEND_UNAVAILABLE")
        try:
            body = response.json()
            return _parse_result(body, tenant_id=tenant_id)
        except CommandSearchBackendError:
            raise
        except (TypeError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise CommandSearchBackendError("COMMAND_SEARCH_BACKEND_INVALID_RESPONSE") from exc


def _parse_result(value: object, *, tenant_id: str) -> CommandSearchResult:
    if not isinstance(value, Mapping):
        raise CommandSearchBackendError("COMMAND_SEARCH_BACKEND_INVALID_RESPONSE")
    hits_container = value.get("hits")
    if not isinstance(hits_container, Mapping):
        raise CommandSearchBackendError("COMMAND_SEARCH_BACKEND_INVALID_RESPONSE")
    raw_hits = hits_container.get("hits")
    if not isinstance(raw_hits, list):
        raise CommandSearchBackendError("COMMAND_SEARCH_BACKEND_INVALID_RESPONSE")
    raw_total = hits_container.get("total", len(raw_hits))
    if isinstance(raw_total, Mapping):
        raw_total = raw_total.get("value", len(raw_hits))
    if not isinstance(raw_total, int) or raw_total < 0:
        raise CommandSearchBackendError("COMMAND_SEARCH_BACKEND_INVALID_RESPONSE")
    items = [_parse_hit(item, tenant_id=tenant_id) for item in raw_hits]
    return CommandSearchResult(items=items, total=raw_total)


def _parse_hit(value: object, *, tenant_id: str) -> CommandSearchHit:
    if not isinstance(value, Mapping) or not isinstance(value.get("_source"), Mapping):
        raise CommandSearchBackendError("COMMAND_SEARCH_BACKEND_INVALID_RESPONSE")
    source = value["_source"]
    if source.get("tenant_id") != tenant_id:
        raise CommandSearchBackendError("COMMAND_SEARCH_SCOPE_MISMATCH")
    try:
        occurred_raw = source.get("occurred_at")
        occurred_at = None if occurred_raw is None else _parse_datetime(str(occurred_raw))
        return CommandSearchHit(
            id=_positive_int(source["id"]),
            tenant_id=tenant_id,
            recording_id=_positive_int(source["recording_id"]),
            session_id=str(source["session_id"]),
            sequence=_nonnegative_int(source["sequence"]),
            command=str(source["command"]),
            exit_code=None if source.get("exit_code") is None else int(source["exit_code"]),
            output_excerpt=str(source.get("output_excerpt", "")),
            occurred_at=occurred_at,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise CommandSearchBackendError("COMMAND_SEARCH_BACKEND_INVALID_RESPONSE") from exc


def _parse_datetime(value: str) -> datetime:
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(normalized)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _positive_int(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("positive integer required")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        parsed = int(value)
    else:
        raise ValueError("positive integer required")
    if parsed <= 0:
        raise ValueError("positive integer required")
    return parsed


def _nonnegative_int(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("nonnegative integer required")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        parsed = int(value)
    else:
        raise ValueError("nonnegative integer required")
    if parsed < 0:
        raise ValueError("nonnegative integer required")
    return parsed
