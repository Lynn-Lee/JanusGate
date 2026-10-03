"""#t70 图形录像播放 manifest API 测试。"""

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from app.api.session_recordings import get_graphical_recording_coordinator
from app.core.deps import current_user
from app.graphical.recording import GraphicalRecordingManifest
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
