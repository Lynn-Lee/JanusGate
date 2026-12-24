"""#t70 S3-compatible 图形录像存储适配器测试。"""

import httpx
import pytest

from app.graphical.object_storage import (
    GraphicalRecordingError,
    S3CompatibleGraphicalRecordingStore,
    S3CompatibleObjectStorageClient,
)


class FakeObjectClient:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put_object(self, key: str, data: bytes, *, content_type: str) -> None:
        self.objects[key] = (data, content_type)

    async def get_object(self, key: str) -> bytes:
        try:
            return self.objects[key][0]
        except KeyError as exc:
            raise GraphicalRecordingError("GRAPHICAL_OBJECT_NOT_FOUND") from exc


@pytest.mark.asyncio
async def test_s3_store_uploads_content_and_manifest_and_reads_playback(tmp_path) -> None:
    client = FakeObjectClient()
    store = S3CompatibleGraphicalRecordingStore(
        client=client,
        bucket="janusgate-recordings",
        key_prefix="graphical",
        spool_root=tmp_path,
    )
    handle = await store.begin(recording_id=7, tenant_id="tenant-a")
    await store.write(handle, b"frame")

    manifest = await store.finalize(handle)

    assert manifest.storage_uri == "s3://janusgate-recordings/graphical/tenant-a/7.guac"
    assert "graphical/tenant-a/7.guac" in client.objects
    assert "graphical/tenant-a/7.guac.manifest.json" in client.objects
    assert await store.get_playback_manifest(7, tenant_id="tenant-a") == manifest
    assert not handle.final_path.exists()


@pytest.mark.asyncio
async def test_s3_store_keeps_pending_recording_unreadable(tmp_path) -> None:
    client = FakeObjectClient()
    store = S3CompatibleGraphicalRecordingStore(
        client=client,
        bucket="janusgate-recordings",
        key_prefix="graphical",
        spool_root=tmp_path,
    )
    handle = await store.begin(recording_id=8, tenant_id="tenant-a")
    await store.write(handle, b"partial")

    with pytest.raises(GraphicalRecordingError, match="GRAPHICAL_RECORDING_NOT_READY"):
        await store.get_playback_manifest(8, tenant_id="tenant-a")


@pytest.mark.asyncio
async def test_s3_client_signs_https_requests_without_putting_secret_in_url() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, request=request, content=b"ok")

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = S3CompatibleObjectStorageClient(
        endpoint="https://storage.example",
        region="us-east-1",
        access_key="access-key",
        secret_key="secret-key",
        bucket="janusgate-recordings",
        http_client=http_client,
    )
    try:
        await client.put_object("graphical/tenant-a/7.guac", b"frame", content_type="application/octet-stream")
    finally:
        await http_client.aclose()

    assert seen
    assert "secret-key" not in str(seen[0].url)
    assert seen[0].headers["authorization"].startswith("AWS4-HMAC-SHA256")


@pytest.mark.asyncio
async def test_s3_client_auth_failure_is_fail_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, request=request, content=b"denied")

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = S3CompatibleObjectStorageClient(
        endpoint="https://storage.example",
        region="us-east-1",
        access_key="access-key",
        secret_key="secret-key",
        bucket="janusgate-recordings",
        http_client=http_client,
    )
    try:
        with pytest.raises(GraphicalRecordingError, match="AUTH_FAILED"):
            await client.put_object(
                "graphical/tenant-a/9.guac", b"frame", content_type="application/octet-stream"
            )
    finally:
        await http_client.aclose()


@pytest.mark.asyncio
async def test_s3_client_unreachable_is_fail_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = S3CompatibleObjectStorageClient(
        endpoint="https://storage.example",
        region="us-east-1",
        access_key="access-key",
        secret_key="secret-key",
        bucket="janusgate-recordings",
        http_client=http_client,
    )
    try:
        with pytest.raises(GraphicalRecordingError, match="UNREACHABLE"):
            await client.get_object("graphical/tenant-a/9.guac")
    finally:
        await http_client.aclose()


async def test_cast_uses_distinct_s3_keys_and_manifest(tmp_path):
    client = FakeObjectClient()
    store = S3CompatibleGraphicalRecordingStore(
        client=client, bucket="test", key_prefix="recordings", spool_root=tmp_path, terminal=True,
    )
    handle = await store.begin(recording_id=17, tenant_id="t")
    data = b'{"version":2}\n[0.2,"o","hello"]\n'
    await store.write(handle, data)
    await store.finalize(handle)
    assert client.objects["recordings/t/17.cast"] == (data, "application/x-asciicast")
    assert await store.read_playback_content(17, tenant_id="t") == data
    client.objects["recordings/t/17.cast"] = (b"bad", "application/x-asciicast")
    with pytest.raises(GraphicalRecordingError):
        await store.read_playback_content(17, tenant_id="t")
