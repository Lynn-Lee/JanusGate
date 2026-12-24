"""#t70 图形录像本地存储生命周期测试。"""

import hashlib
import os
import stat

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.graphical.recording import (
    GraphicalRecordingCoordinator,
    GraphicalRecordingError,
    LocalGraphicalRecordingStore,
)
from app.models.session_recording import SessionRecording


@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize("mask", [0, 0o777])
async def test_local_recording_permissions(tmp_path, terminal, mask) -> None:
    root = tmp_path / "recordings"
    previous = os.umask(mask)
    try:
        store = LocalGraphicalRecordingStore(root, terminal=terminal)
        handle = await store.begin(recording_id=7, tenant_id="tenant-a")
        for directory in (root, root / "tenant-a", handle.temp_path.parent):
            assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        assert stat.S_IMODE(handle.temp_path.stat().st_mode) == 0o600
        await store.write(handle, b"frame")
        assert stat.S_IMODE(handle.temp_path.stat().st_mode) == 0o600
        await store.finalize(handle)
        for path in (handle.final_path, handle.manifest_path):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
    finally:
        os.umask(previous)


@pytest.mark.asyncio
async def test_recording_finalize_writes_atomic_playback_manifest(tmp_path) -> None:
    store = LocalGraphicalRecordingStore(tmp_path)
    handle = await store.begin(recording_id=7, tenant_id="tenant-a")
    await store.write(handle, b"frame-a")
    await store.write(handle, b"frame-b")

    manifest = await store.finalize(handle)

    assert manifest.status == "completed"
    assert manifest.byte_count == 14
    assert manifest.content_sha256 == hashlib.sha256(b"frame-aframe-b").hexdigest()
    assert manifest.storage_uri == "local://tenant-a/graphical/7.guac"
    reopened = LocalGraphicalRecordingStore(tmp_path)
    assert await reopened.get_playback_manifest(7, tenant_id="tenant-a") == manifest
    assert await reopened.read_playback_content(7, tenant_id="tenant-a") == b"frame-aframe-b"


@pytest.mark.asyncio
async def test_pending_recording_is_not_playable_and_abort_removes_partial_file(tmp_path) -> None:
    store = LocalGraphicalRecordingStore(tmp_path)
    handle = await store.begin(recording_id=8, tenant_id="tenant-a")
    await store.write(handle, b"partial")

    with pytest.raises(GraphicalRecordingError, match="GRAPHICAL_RECORDING_NOT_READY"):
        await store.get_playback_manifest(8, tenant_id="tenant-a")

    await store.abort(handle, reason="gateway_failed")
    with pytest.raises(GraphicalRecordingError, match="GRAPHICAL_RECORDING_NOT_FOUND"):
        await store.get_playback_manifest(8, tenant_id="tenant-a")


@pytest.mark.asyncio
async def test_recording_manifest_is_tenant_scoped_and_cannot_finalize_twice(tmp_path) -> None:
    store = LocalGraphicalRecordingStore(tmp_path)
    handle = await store.begin(recording_id=9, tenant_id="tenant-a")
    await store.write(handle, b"frame")
    manifest = await store.finalize(handle)

    with pytest.raises(GraphicalRecordingError, match="GRAPHICAL_RECORDING_SCOPE_MISMATCH"):
        await store.get_playback_manifest(9, tenant_id="tenant-b")
    with pytest.raises(GraphicalRecordingError, match="GRAPHICAL_RECORDING_FINALIZED"):
        await store.finalize(handle)
    assert manifest.status == "completed"


@pytest.fixture
async def session_factory() -> async_sessionmaker[AsyncSession]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_recording_coordinator_updates_session_recording_on_finalize(
    tmp_path, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    store = LocalGraphicalRecordingStore(tmp_path)
    coordinator = GraphicalRecordingCoordinator(session_factory=session_factory, store=store)
    recording_id, handle = await coordinator.begin(
        tenant_id="tenant-a",
        session_id="session-1",
        subject_id="user-1",
        asset_id="asset-1",
        account_id="Administrator",
        protocol="rdp",
    )
    await store.write(handle, b"desktop-frame")

    manifest = await coordinator.finalize(recording_id, tenant_id="tenant-a", handle=handle)

    async with session_factory() as session:
        recording = await session.get(SessionRecording, recording_id)
    assert recording is not None
    assert recording.status == "completed"
    assert recording.content_sha256 == manifest.content_sha256
    assert recording.byte_count == len(b"desktop-frame")
    assert recording.storage_uri == manifest.storage_uri


@pytest.mark.asyncio
async def test_recording_coordinator_marks_failed_after_abort(
    tmp_path, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    store = LocalGraphicalRecordingStore(tmp_path)
    coordinator = GraphicalRecordingCoordinator(session_factory=session_factory, store=store)
    recording_id, handle = await coordinator.begin(
        tenant_id="tenant-a",
        session_id="session-2",
        subject_id="user-1",
        asset_id="asset-1",
        account_id="Administrator",
        protocol="vnc",
    )

    await coordinator.abort(
        recording_id, tenant_id="tenant-a", handle=handle, reason="GRAPHICAL_GATEWAY_TIMEOUT"
    )

    async with session_factory() as session:
        recording = await session.get(SessionRecording, recording_id)
    assert recording is not None
    assert recording.status == "failed"
    assert recording.failure_reason == "GRAPHICAL_GATEWAY_TIMEOUT"
