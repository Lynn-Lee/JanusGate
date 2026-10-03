#!/usr/bin/env python3
"""Phase 6 #t70：真实 S3-compatible 服务录像生命周期 smoke。"""

from __future__ import annotations

import asyncio
import os
import tempfile

import httpx

from app.graphical.object_storage import (
    S3CompatibleGraphicalRecordingStore,
    S3CompatibleObjectStorageClient,
)


async def main() -> None:
    endpoint = os.environ["S3_SMOKE_ENDPOINT"]
    async with httpx.AsyncClient(verify=False) as http_client:
        client = S3CompatibleObjectStorageClient(
            endpoint=endpoint,
            region="us-east-1",
            access_key="smoke-access",
            secret_key="smoke-secret",
            bucket="janusgate-recordings",
            http_client=http_client,
        )
        with tempfile.TemporaryDirectory(prefix="janusgate-s3-compatible-") as spool_root:
            store = S3CompatibleGraphicalRecordingStore(
                client=client,
                bucket="janusgate-recordings",
                key_prefix="graphical",
                spool_root=spool_root,
            )
            handle = await store.begin(recording_id=42, tenant_id="tenant-smoke")
            await store.write(handle, b"frame-1\x00frame-2")
            manifest = await store.finalize(handle)
            content = await store.read_playback_content(42, tenant_id="tenant-smoke")
            if content != b"frame-1\x00frame-2":
                raise RuntimeError("S3-compatible playback content mismatch")
            if handle.final_path.exists():
                raise RuntimeError("local recording spool was not removed")
            if manifest.byte_count != len(content):
                raise RuntimeError("S3-compatible manifest byte count mismatch")
    print(f"S3-compatible recording smoke passed bytes={manifest.byte_count}")


if __name__ == "__main__":
    asyncio.run(main())
