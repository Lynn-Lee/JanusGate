"""#t70 图形录像播放 manifest API 测试。"""

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from app.api.session_recordings import get_graphical_recording_coordinator
from app.core.deps import current_user
from app.graphical.recording import (
    GraphicalPlaybackSession,
    GraphicalRecordingError,
    GraphicalRecordingManifest,
)
from app.main import app


class FakeGraphicalRecordingCoordinator:
    async def get_playback_manifest(
        self, recording_id: int, *, tenant_id: str
    ) -> GraphicalRecordingManifest:
        assert recording_id == 7
        assert tenant_id == "tenant-a"
        return GraphicalRecordingManifest(
            recording_id=7,
            tenant_id="tenant-a",
            status="completed",
            storage_uri="local://tenant-a/graphical/7.guac",
            byte_count=12,
            content_sha256="sha256-test",
            started_at=datetime(2026, 9, 30, 12, 0, tzinfo=UTC),
            ended_at=datetime(2026, 9, 30, 12, 1, tzinfo=UTC),
        )

    async def read_playback_content(self, recording_id: int, *, tenant_id: str) -> bytes:
        assert recording_id == 7
        assert tenant_id == "tenant-a"
        return b"graphical-bytes"

    async def get_playback_session(
        self, recording_id: int, *, tenant_id: str
    ) -> GraphicalPlaybackSession:
        if tenant_id != "tenant-a" or recording_id != 7:
            raise GraphicalRecordingError("GRAPHICAL_RECORDING_NOT_FOUND")
        manifest = await self.get_playback_manifest(recording_id, tenant_id=tenant_id)
        return GraphicalPlaybackSession(
            recording_id=manifest.recording_id,
            tenant_id=manifest.tenant_id,
            status=manifest.status,
            storage_uri=manifest.storage_uri,
            byte_count=manifest.byte_count,
            content_sha256=manifest.content_sha256,
            started_at=manifest.started_at,
            ended_at=manifest.ended_at,
            session_id="graphical-abc",
            subject_id="user-1",
            asset_id="asset-win",
            account_id="Administrator",
            protocol="rdp",
            audit_marks_ms=(1200,),
        )

    async def find_replayable_by_session(
        self, session_id: str, *, tenant_id: str
    ) -> GraphicalPlaybackSession | None:
        if tenant_id != "tenant-a" or session_id != "graphical-abc":
            return None
        return await self.get_playback_session(7, tenant_id=tenant_id)

    async def list_replayable_session_ids(
        self, session_ids: list[str], *, tenant_id: str
    ) -> dict[str, int]:
        if tenant_id != "tenant-a":
            return {}
        return {sid: 7 for sid in session_ids if sid == "graphical-abc"}


def test_graphical_manifest_route_returns_only_completed_metadata() -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "tenant_id": "tenant-a",
        "permissions": ["session-recordings:read"],
    }
    app.dependency_overrides[get_graphical_recording_coordinator] = (
        lambda: FakeGraphicalRecordingCoordinator()
    )
    try:
        with TestClient(app) as client:
            response = client.get("/api/v1/session-recordings/7/graphical-manifest")
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["status"] == "completed"
        assert payload["content_sha256"] == "sha256-test"
        assert payload["byte_count"] == 12
        assert "password" not in response.text
        assert "/Users/" not in response.text
    finally:
        app.dependency_overrides.clear()


def test_graphical_content_route_returns_safe_download_without_local_path() -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "tenant_id": "tenant-a",
        "permissions": ["session-recordings:read"],
    }
    app.dependency_overrides[get_graphical_recording_coordinator] = (
        lambda: FakeGraphicalRecordingCoordinator()
    )
    try:
        with TestClient(app) as client:
            response = client.get("/api/v1/session-recordings/7/graphical-content")
        assert response.status_code == 200, response.text
        assert response.content == b"graphical-bytes"
        assert response.headers["content-type"].startswith("application/octet-stream")
        assert response.headers["content-disposition"] == 'attachment; filename="recording-7.guac"'
        assert "/Users/" not in response.text
    finally:
        app.dependency_overrides.clear()


def test_graphical_playback_route_returns_session_metadata_and_marks() -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "tenant_id": "tenant-a",
        "permissions": ["session-recordings:read"],
    }
    app.dependency_overrides[get_graphical_recording_coordinator] = (
        lambda: FakeGraphicalRecordingCoordinator()
    )
    try:
        with TestClient(app) as client:
            response = client.get("/api/v1/session-recordings/7/graphical-playback")
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["asset_id"] == "asset-win"
        assert payload["protocol"] == "rdp"
        assert payload["audit_marks"] == [
            {"offset_ms": 1200, "label": "", "kind": "command", "severity": "low", "summary": ""}
        ]
        assert "password" not in response.text
    finally:
        app.dependency_overrides.clear()


def test_graphical_playback_cross_tenant_is_not_found() -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-2",
        "tenant_id": "tenant-b",
        "permissions": ["session-recordings:read"],
    }
    app.dependency_overrides[get_graphical_recording_coordinator] = (
        lambda: FakeGraphicalRecordingCoordinator()
    )
    try:
        with TestClient(app) as client:
            response = client.get("/api/v1/session-recordings/7/graphical-playback")
        assert response.status_code == 404
        assert response.json()["detail"] == "GRAPHICAL_RECORDING_NOT_FOUND"
        assert "没权限" not in response.text
        assert "没有权限" not in response.text
    finally:
        app.dependency_overrides.clear()


def test_session_graphical_recording_lookup_and_replayable_map() -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": "user-1",
        "tenant_id": "tenant-a",
        "permissions": ["session-recordings:read"],
    }
    app.dependency_overrides[get_graphical_recording_coordinator] = (
        lambda: FakeGraphicalRecordingCoordinator()
    )
    try:
        with TestClient(app) as client:
            found = client.get("/api/v1/sessions/graphical-abc/graphical-recording")
            missing = client.get("/api/v1/sessions/other/graphical-recording")
            mapping = client.get(
                "/api/v1/session-recordings/graphical-replayable",
                params={"session_ids": "graphical-abc,other"},
            )
        assert found.status_code == 200
        assert found.json()["recording_id"] == 7
        assert missing.status_code == 404
        assert mapping.status_code == 200
        assert mapping.json()["items"] == {"graphical-abc": 7}
    finally:
        app.dependency_overrides.clear()
