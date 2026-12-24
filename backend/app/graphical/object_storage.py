"""#t70 S3-compatible object storage client and graphical recording adapter."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlsplit

import httpx

from app.graphical.recording import (
    GraphicalRecordingError,
    GraphicalRecordingHandle,
    GraphicalRecordingManifest,
    GraphicalRecordingStore,
    LocalGraphicalRecordingStore,
)

logger = logging.getLogger(__name__)


class S3ObjectClient(Protocol):
    """S3-compatible object operations required by the recording adapter."""

    async def put_object(self, key: str, data: bytes, *, content_type: str) -> None: ...

    async def get_object(self, key: str) -> bytes: ...


class S3CompatibleObjectStorageClient(S3ObjectClient):
    """最小 SigV4 path-style client，兼容 S3/OSS gateway，不保存凭据到 URL。"""

    def __init__(
        self,
        *,
        endpoint: str,
        region: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        session_token: str = "",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        parsed = urlsplit(endpoint.rstrip("/"))
        if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError("S3 endpoint must be an HTTPS origin without query or fragment")
        if not all((region, access_key, secret_key, bucket)):
            raise ValueError("S3 client credentials and bucket are required")
        self._endpoint = endpoint.rstrip("/")
        self._region = region
        self._access_key = access_key
        self._secret_key = secret_key
        self._bucket = bucket
        self._session_token = session_token
        self._http_client = http_client

    async def put_object(self, key: str, data: bytes, *, content_type: str) -> None:
        await self._request("PUT", key, data=data, content_type=content_type)

    async def get_object(self, key: str) -> bytes:
        response = await self._request("GET", key, data=b"", content_type="application/octet-stream")
        return response.content

    async def _request(
        self, method: str, key: str, *, data: bytes, content_type: str
    ) -> httpx.Response:
        parsed = urlsplit(self._endpoint)
        path = parsed.path.rstrip("/") + "/" + quote(
            f"{self._bucket}/{key}", safe="/-_.~"
        )
        url = f"{parsed.scheme}://{parsed.netloc}{path}"
        payload_hash = hashlib.sha256(data).hexdigest()
        now = datetime.now(UTC)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        headers = {
            "content-type": content_type,
            "host": parsed.netloc,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if self._session_token:
            headers["x-amz-security-token"] = self._session_token
        signed_headers = ";".join(sorted(headers))
        canonical_headers = "".join(
            f"{name}:{' '.join(headers[name].strip().split())}\n"
            for name in sorted(headers)
        )
        canonical_request = "\n".join(
            (
                method,
                path or "/",
                "",
                canonical_headers,
                signed_headers,
                payload_hash,
            )
        )
        scope = f"{date_stamp}/{self._region}/s3/aws4_request"
        string_to_sign = "\n".join(
            (
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode()).hexdigest(),
            )
        )
        signing_key = _signature_key(self._secret_key, date_stamp, self._region, "s3")
        signature = hmac.new(signing_key, string_to_sign.encode(), hashlib.sha256).hexdigest()
        headers["authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self._access_key}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        client = self._http_client or httpx.AsyncClient()
        owns_client = self._http_client is None
        operation = "GET" if method == "GET" else "PUT"
        try:
            try:
                response = await client.request(method, url, content=data, headers=headers)
            except httpx.HTTPError as exc:
                logger.error(
                    "graphical object storage %s unreachable endpoint=%s bucket=%s error=%s",
                    operation,
                    self._endpoint,
                    self._bucket,
                    type(exc).__name__,
                )
                raise GraphicalRecordingError(
                    _object_storage_code(operation, "UNREACHABLE")
                ) from exc
        finally:
            if owns_client:
                await client.aclose()
        if response.status_code in {401, 403}:
            logger.error(
                "graphical object storage %s auth failed status=%s endpoint=%s bucket=%s",
                operation,
                response.status_code,
                self._endpoint,
                self._bucket,
            )
            raise GraphicalRecordingError(_object_storage_code(operation, "AUTH_FAILED"))
        if response.status_code >= 300:
            logger.error(
                "graphical object storage %s failed status=%s endpoint=%s bucket=%s",
                operation,
                response.status_code,
                self._endpoint,
                self._bucket,
            )
            raise GraphicalRecordingError(_object_storage_code(operation, "FAILED"))
        return response


class S3CompatibleGraphicalRecordingStore(GraphicalRecordingStore):
    """本地 spool + S3-compatible upload 的图形录像适配器。"""

    def __init__(
        self,
        *,
        client: S3ObjectClient,
        bucket: str,
        key_prefix: str,
        spool_root: str | Path,
        terminal: bool = False,
    ) -> None:
        self._client = client
        self._bucket = bucket
        self._key_prefix = key_prefix.strip("/")
        self._spool = LocalGraphicalRecordingStore(spool_root, terminal=terminal)
        self._extension = "cast" if terminal else "guac"

    async def begin(self, *, recording_id: int, tenant_id: str) -> GraphicalRecordingHandle:
        return await self._spool.begin(recording_id=recording_id, tenant_id=tenant_id)

    async def write(self, handle: GraphicalRecordingHandle, data: bytes) -> None:
        await self._spool.write(handle, data)

    async def finalize(self, handle: GraphicalRecordingHandle) -> GraphicalRecordingManifest:
        local_manifest = await self._spool.finalize(handle)
        data = await asyncio.to_thread(handle.final_path.read_bytes)
        key = self._content_key(handle.tenant_id, handle.recording_id)
        manifest = GraphicalRecordingManifest(
            recording_id=local_manifest.recording_id,
            tenant_id=local_manifest.tenant_id,
            status=local_manifest.status,
            storage_uri=f"s3://{self._bucket}/{key}",
            byte_count=local_manifest.byte_count,
            content_sha256=local_manifest.content_sha256,
            started_at=local_manifest.started_at,
            ended_at=local_manifest.ended_at,
        )
        await self._client.put_object(key, data, content_type="application/x-asciicast" if self._extension == "cast" else "application/octet-stream")
        await self._client.put_object(
            f"{key}.manifest.json",
            _manifest_json(manifest),
            content_type="application/json",
        )
        await asyncio.to_thread(handle.final_path.unlink, missing_ok=True)
        return manifest

    async def abort(self, handle: GraphicalRecordingHandle, *, reason: str) -> None:
        await self._spool.abort(handle, reason=reason)

    async def get_playback_manifest(
        self, recording_id: int, *, tenant_id: str
    ) -> GraphicalRecordingManifest:
        if self._spool.pending_exists(recording_id, tenant_id=tenant_id):
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_NOT_READY")
        key = self._content_key(tenant_id, recording_id)
        try:
            payload = json.loads(
                (await self._client.get_object(f"{key}.manifest.json")).decode("utf-8")
            )
        except GraphicalRecordingError:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_MANIFEST_INVALID") from exc
        if payload.get("tenant_id") != tenant_id:
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_SCOPE_MISMATCH")
        if payload.get("status") != "completed":
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_NOT_READY")
        return _manifest_from_json(payload)

    async def read_playback_content(self, recording_id: int, *, tenant_id: str) -> bytes:
        manifest = await self.get_playback_manifest(recording_id, tenant_id=tenant_id)
        data = await self._client.get_object(self._content_key(tenant_id, recording_id))
        if len(data) != manifest.byte_count or hashlib.sha256(data).hexdigest() != manifest.content_sha256:
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_INTEGRITY_ERROR")
        return data

    def storage_uri_for(self, recording_id: int, *, tenant_id: str) -> str:
        return f"s3://{self._bucket}/{self._content_key(tenant_id, recording_id)}"

    def _content_key(self, tenant_id: str, recording_id: int) -> str:
        if not tenant_id or "/" in tenant_id or ".." in tenant_id:
            raise GraphicalRecordingError("GRAPHICAL_TENANT_INVALID")
        return f"{self._key_prefix}/{tenant_id}/{recording_id}.{self._extension}"


def _signature_key(secret: str, date_stamp: str, region: str, service: str) -> bytes:
    date_key = hmac.new(f"AWS4{secret}".encode(), date_stamp.encode(), hashlib.sha256).digest()
    region_key = hmac.new(date_key, region.encode(), hashlib.sha256).digest()
    service_key = hmac.new(region_key, service.encode(), hashlib.sha256).digest()
    return hmac.new(service_key, b"aws4_request", hashlib.sha256).digest()


def _manifest_json(manifest: GraphicalRecordingManifest) -> bytes:
    return json.dumps(
        {
            "recording_id": manifest.recording_id,
            "tenant_id": manifest.tenant_id,
            "status": manifest.status,
            "storage_uri": manifest.storage_uri,
            "byte_count": manifest.byte_count,
            "content_sha256": manifest.content_sha256,
            "started_at": manifest.started_at.isoformat(),
            "ended_at": manifest.ended_at.isoformat(),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _manifest_from_json(payload: Mapping[str, object]) -> GraphicalRecordingManifest:
    try:
        return GraphicalRecordingManifest(
            recording_id=int(str(payload["recording_id"])),
            tenant_id=str(payload["tenant_id"]),
            status=str(payload["status"]),
            storage_uri=str(payload["storage_uri"]),
            byte_count=int(str(payload["byte_count"])),
            content_sha256=str(payload["content_sha256"]),
            started_at=datetime.fromisoformat(str(payload["started_at"])),
            ended_at=datetime.fromisoformat(str(payload["ended_at"])),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise GraphicalRecordingError("GRAPHICAL_RECORDING_MANIFEST_INVALID") from exc


def _object_storage_code(operation: str, kind: str) -> str:
    """把 GET/PUT 和失败类别收成精确错误码，不用前缀拼接。"""

    codes = {
        ("GET", "UNREACHABLE"): "GRAPHICAL_OBJECT_STORAGE_GET_UNREACHABLE",
        ("PUT", "UNREACHABLE"): "GRAPHICAL_OBJECT_STORAGE_PUT_UNREACHABLE",
        ("GET", "AUTH_FAILED"): "GRAPHICAL_OBJECT_STORAGE_GET_AUTH_FAILED",
        ("PUT", "AUTH_FAILED"): "GRAPHICAL_OBJECT_STORAGE_PUT_AUTH_FAILED",
        ("GET", "FAILED"): "GRAPHICAL_OBJECT_STORAGE_GET_FAILED",
        ("PUT", "FAILED"): "GRAPHICAL_OBJECT_STORAGE_PUT_FAILED",
    }
    return codes[(operation, kind)]
