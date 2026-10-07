#!/usr/bin/env python3
"""Phase 6 #t70：使用真实 MinIO 验证 S3-compatible 录像生命周期。"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

import httpx

from app.graphical.object_storage import (
    S3CompatibleGraphicalRecordingStore,
    S3CompatibleObjectStorageClient,
)


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing smoke environment: {name}")
    return value


async def _run() -> None:
    endpoint = _required("GRAPHICAL_RECORDING_S3_ENDPOINT")
    region = _required("GRAPHICAL_RECORDING_S3_REGION")
    bucket = _required("GRAPHICAL_RECORDING_S3_BUCKET")
    access_key = _required("GRAPHICAL_RECORDING_S3_ACCESS_KEY")
    secret_key = _required("GRAPHICAL_RECORDING_S3_SECRET_KEY")
    ca_cert = Path(_required("GRAPHICAL_RECORDING_S3_CA_CERT"))
    if not ca_cert.is_file():
        raise RuntimeError("MinIO CA certificate is not readable")

    async with httpx.AsyncClient(verify=ca_cert) as http_client:
        client = S3CompatibleObjectStorageClient(
            endpoint=endpoint,
            region=region,
            access_key=access_key,
            secret_key=secret_key,
            bucket=bucket,
            http_client=http_client,
        )
        with tempfile.TemporaryDirectory(prefix="janusgate-s3-smoke-") as spool_root:
            store = S3CompatibleGraphicalRecordingStore(
                client=client,
                bucket=bucket,
                key_prefix="graphical",
                spool_root=spool_root,
            )
            handle = await store.begin(recording_id=1700000000001, tenant_id="tenant-smoke")
            await store.write(handle, b"guacamole-frame-1")
            await store.write(handle, b"\x00\x01guacamole-frame-2")
            manifest = await store.finalize(handle)

            if handle.final_path.exists():
                raise RuntimeError("local recording spool was not removed after upload")
            if manifest.storage_uri != (
                f"s3://{bucket}/graphical/tenant-smoke/1700000000001.guac"
            ):
                raise RuntimeError("unexpected S3 recording URI")
            if await store.read_playback_content(1700000000001, tenant_id="tenant-smoke") != (
                b"guacamole-frame-1\x00\x01guacamole-frame-2"
            ):
                raise RuntimeError("S3 playback content does not match uploaded bytes")
            if await store.get_playback_manifest(1700000000001, tenant_id="tenant-smoke") != manifest:
                raise RuntimeError("S3 playback manifest changed after upload")

    # 认证失败必须 fail-closed 且留下可观测错误码（不落凭据）。
    async with httpx.AsyncClient(verify=ca_cert) as bad_http:
        bad_client = S3CompatibleObjectStorageClient(
            endpoint=endpoint,
            region=region,
            access_key=access_key,
            secret_key="definitely-wrong-secret",
            bucket=bucket,
            http_client=bad_http,
        )
        from app.graphical.recording import GraphicalRecordingError

        try:
            await bad_client.put_object(
                "graphical/tenant-smoke/auth-fail.guac",
                b"should-not-upload",
                content_type="application/octet-stream",
            )
            raise RuntimeError("auth failure did not fail closed")
        except GraphicalRecordingError as exc:
            if "AUTH_FAILED" not in exc.code and "FAILED" not in exc.code:
                raise RuntimeError(f"unexpected auth failure code: {exc.code}") from exc

    print(
        "MinIO S3-compatible graphical recording smoke passed "
        f"recording_id={manifest.recording_id} bytes={manifest.byte_count} "
        "auth_fail_closed=1"
    )


if __name__ == "__main__":
    asyncio.run(_run())
