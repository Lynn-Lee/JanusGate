"""Wave 6 纯后端契约 API-W6-01..06。"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.database import get_db, get_read_db
from app.core.deps import current_user
from app.main import app
from app.models.account import Account
from app.models.asset import Asset, Platform
from app.models.asset_tree import AssetPermissionModel
from app.models.audit import AuditEventModel
from app.models.governance import UserPreference
from app.models.session import SessionModel
from app.models.session_recording import SessionCommandEvent, SessionRecording
from app.models.tenancy import Organization, Project, Team
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services import asset_diagnose
from app.services.session_observation import session_observation_broker

ADMIN = {
    "id": "1",
    "username": "admin",
    "tenant_id": "tenant-a",
    "permissions": list(expand_legacy_admin_permissions(["admin"])),
}
PUBLIC_IP = "93.184.216.34"


@pytest.fixture
async def store(tmp_path: Path, audit_schema_template: Path) -> AsyncIterator[Any]:
    """业务库与审计账本分开，避免 SQLite 单写锁让两个事务互相等待。"""

    path = tmp_path / "app.db"
    shutil.copyfile(audit_schema_template, path)
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}", connect_args={"timeout": 30})
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def api(store: Any) -> AsyncIterator[TestClient]:
    async with store.begin() as db:
        db.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        for asset_id, tenant, address in (
            (1, "tenant-a", PUBLIC_IP),
            (2, "tenant-b", PUBLIC_IP),
            (3, "tenant-a", "10.0.0.5"),
        ):
            db.add(Asset(id=asset_id, name=f"a{asset_id}", address=address, platform_id=1,
                         port=22, tenant_id=tenant))
        for tenant, suffix in (("tenant-a", "a"), ("tenant-b", "b")):
            db.add(Organization(id=f"org-{suffix}", tenant_id=tenant, name=f"Org {suffix}"))
            db.add(Team(id=f"team-{suffix}", tenant_id=tenant, organization_id=f"org-{suffix}",
                        name=f"Team {suffix}"))
            db.add(Project(id=f"proj-{suffix}", tenant_id=tenant, organization_id=f"org-{suffix}",
                           name=f"Project {suffix}"))

    async def session() -> Any:
        async with store() as db:
            yield db

    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_read_db] = session
    app.dependency_overrides[current_user] = lambda: ADMIN
    with TestClient(app) as client:
        yield client


def as_user(**changes: Any) -> None:
    app.dependency_overrides[current_user] = lambda: {**ADMIN, **changes}


async def events(event_type: str, *factories: Any) -> list[AuditEventModel]:
    """事务内 stage 的事件在业务库，独立写入的在审计账本。"""

    found: list[AuditEventModel] = []
    for factory in factories:
        async with factory() as db:
            found += await db.scalars(
                select(AuditEventModel).where(AuditEventModel.event_type == event_type)
            )
    return found


def by_step(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["step"]: item for item in body["steps"]}


# ── API-W6-01 ──


@pytest.fixture
def probes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    opened: list[tuple[str, int]] = []

    async def opener(ip: str, port: int) -> None:
        opened.append((ip, port))

    monkeypatch.setattr(asset_diagnose, "_open", opener)
    return opened


def test_diagnose_reports_five_steps(api: TestClient, probes: list[tuple[str, int]]) -> None:
    body = api.post("/api/v1/assets/1/diagnose").json()
    assert [s["step"] for s in body["steps"]] == ["network", "dns", "port", "auth", "permission"]
    steps = by_step(body)
    assert [steps[k]["status"] for k in ("network", "dns", "port")] == ["ok", "ok", "ok"]
    assert steps["auth"]["status"] == "fail" and steps["auth"]["fix_hint"]
    assert steps["permission"]["status"] == "fail"
    assert body["status"] == "fail" and body["asset_id"] == 1
    assert body["total_duration_ms"] >= 0 and body["checked_at"]
    assert probes == [(PUBLIC_IP, 22)]


async def _grant_verified_access(store: Any, asset_id: int) -> None:
    async with store.begin() as db:
        db.add(Account(tenant_id="tenant-a", asset_id=asset_id, username="root", secret_id="s",
                       verify_status="success"))
        db.add(AssetPermissionModel(
            id="p1", tenant_id="tenant-a", subject_type="user", subject_id="1",
            resource_type="asset", resource_id=str(asset_id), action="connect", protocol="*",
        ))


async def test_diagnose_passes_auth_and_permission(
    api: TestClient, store: Any, audit_db: Any, probes: list[tuple[str, int]]
) -> None:
    await _grant_verified_access(store, 1)
    body = api.post("/api/v1/assets/1/diagnose").json()
    assert body["status"] == "ok", body


@pytest.mark.parametrize("asset_id", [2, 999])
def test_diagnose_hides_other_tenants_without_probing(
    api: TestClient, probes: list[tuple[str, int]], asset_id: int
) -> None:
    response = api.post(f"/api/v1/assets/{asset_id}/diagnose")
    assert response.status_code == 404 and probes == []


def test_diagnose_blocks_private_targets(api: TestClient, probes: list[tuple[str, int]]) -> None:
    body = api.post("/api/v1/assets/3/diagnose").json()
    steps = by_step(body)
    for name in ("network", "port"):
        assert steps[name]["status"] == "skipped"
        assert "SSRF" in steps[name]["detail"]
        assert "网关" in steps[name]["fix_hint"] and "连接器" in steps[name]["fix_hint"]
    assert steps["auth"]["status"] == steps["permission"]["status"] == body["status"] == "fail"
    assert probes == []


async def test_diagnose_verified_private_asset(
    api: TestClient, store: Any, probes: list[tuple[str, int]]
) -> None:
    await _grant_verified_access(store, 3)
    body = api.post("/api/v1/assets/3/diagnose").json()
    steps = by_step(body)
    assert steps["network"]["status"] == steps["port"]["status"] == "skipped"
    assert all(steps[name]["status"] == "ok" for name in ("dns", "auth", "permission"))
    assert body["status"] == "ok"
    assert probes == []


def test_diagnose_refused_port(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(ip: str, port: int) -> None:
        raise ConnectionRefusedError

    monkeypatch.setattr(asset_diagnose, "_open", refuse)
    steps = by_step(api.post("/api/v1/assets/1/diagnose").json())
    assert steps["network"]["status"] == "ok" and steps["port"]["status"] == "fail"


@pytest.mark.parametrize("limit", ["TCP_TIMEOUT_SECONDS", "OVERALL_TIMEOUT_SECONDS"])
def test_diagnose_times_out(api: TestClient, monkeypatch: pytest.MonkeyPatch, limit: str) -> None:
    async def hang(ip: str, port: int) -> None:
        await asyncio.sleep(30)

    monkeypatch.setattr(asset_diagnose, "_open", hang)
    monkeypatch.setattr(asset_diagnose, limit, 0.2)
    body = api.post("/api/v1/assets/1/diagnose").json()
    assert body["total_duration_ms"] < 4000
    assert by_step(body)["network"]["status"] == "fail"
    assert len(body["steps"]) == 5


# ── API-W6-02 ──


async def test_onboarding_progress_and_dismiss(api: TestClient, store: Any, audit_db: Any) -> None:
    body = api.get("/api/v1/console/onboarding/status").json()
    assert body["has_asset"] is True
    assert (body["has_account"], body["has_permission_or_acl"], body["has_session"]) == (
        False, False, False,
    )
    assert (body["completed_count"], body["total_steps"], body["dismissed"]) == (1, 4, False)

    response = api.patch("/api/v1/console/onboarding/status", json={"dismissed": True})
    assert response.status_code == 200 and response.json()["dismissed"] is True
    assert api.get("/api/v1/console/onboarding/status").json()["dismissed"] is True
    # 按用户、按租户隔离。
    as_user(id="2")
    assert api.get("/api/v1/console/onboarding/status").json()["dismissed"] is False
    as_user(tenant_id="tenant-empty")
    body = api.get("/api/v1/console/onboarding/status").json()
    assert body["completed_count"] == 0 and body["dismissed"] is False
    # 标记不污染偏好接口。
    as_user()
    preferences = api.get("/api/v1/preferences")
    if preferences.status_code == 200:
        assert "onboarding_dismissed" not in preferences.text


def test_onboarding_concurrent_first_dismiss(api: TestClient, store: Any) -> None:
    async def racing_session() -> AsyncIterator[Any]:
        async with store() as db:
            commit = db.commit

            async def insert_before_commit() -> None:
                db.commit = commit
                async with store.begin() as other:
                    other.add(UserPreference(
                        tenant_id="tenant-a", user_id="1", key="onboarding_dismissed",
                        value_json="false",
                    ))
                await commit()

            db.commit = insert_before_commit
            yield db

    app.dependency_overrides[get_db] = racing_session
    path = "/api/v1/console/onboarding/status"
    response = api.patch(path, json={"dismissed": True})
    assert response.status_code == 200
    assert response.json()["dismissed"] is True
    assert api.get(path).json()["dismissed"] is True


# ── API-W6-03 ──

BATCH_PATHS = (
    "/api/v1/admin/assets/batch-delete",
    "/api/v1/admin/sessions/batch-close",
    "/api/v1/workflows/requests/batch-decision",
)


@pytest.mark.parametrize("path", BATCH_PATHS)
@pytest.mark.parametrize("reason", [None, "", "   "])
def test_batch_requires_reason(api: TestClient, path: str, reason: str | None) -> None:
    payload: dict[str, Any] = {"ids": [1] if "assets" in path else ["x"], "decision": "approve"}
    if reason is not None:
        payload["reason"] = reason
    assert api.post(path, json=payload).status_code == 422


@pytest.mark.parametrize("path", BATCH_PATHS)
@pytest.mark.parametrize("size", [0, 101])
def test_batch_bounds_size(api: TestClient, path: str, size: int) -> None:
    ids = list(range(size)) if "assets" in path else [str(i) for i in range(size)]
    response = api.post(path, json={"ids": ids, "reason": "r", "decision": "approve"})
    assert response.status_code == 422


@pytest.mark.parametrize("path", BATCH_PATHS)
def test_batch_enforces_rbac(api: TestClient, path: str) -> None:
    as_user(permissions=[])
    ids: list[Any] = [1] if "assets" in path else ["x"]
    response = api.post(path, json={"ids": ids, "reason": "r", "decision": "approve"})
    if "workflows" in path:
        # 与单条审批一致：权限在服务层逐项判定。
        assert response.json()["succeeded_count"] == 0
    else:
        assert response.status_code == 403


async def test_batch_delete_assets(api: TestClient, store: Any, audit_db: Any) -> None:
    body = api.post(
        "/api/v1/admin/assets/batch-delete",
        json={"ids": [1, 2, 999, 1], "reason": " 下线 "},
    ).json()
    assert (body["total"], body["succeeded_count"], body["failed_count"]) == (3, 1, 2)
    results = {item["id"]: item for item in body["results"]}
    assert results[1]["ok"] and results[1]["status"] == "deleted"
    # 跨租户与不存在不可区分。
    assert results[2]["error"] == results[999]["error"]
    async with store() as db:
        assert await db.get(Asset, 1) is None
        assert await db.get(Asset, 2) is not None
    (event,) = await events("asset.batch_delete", store, audit_db)
    assert event.severity == "high" and event.actor_id == "1"
    assert event.event_metadata["reason"] == "下线"
    assert event.event_metadata["succeeded_ids"] == [1]
    assert event.event_metadata["failed_ids"] == [2, 999]
    (single,) = await events("asset.delete", store, audit_db)
    assert single.event_metadata["reason"] == "下线"


def _session(sid: str, tenant: str, status: str = "active") -> SessionModel:
    return SessionModel(id=sid, tenant_id=tenant, subject_id="9", asset_id="1",
                        account_id="1", protocol="ssh", status=status)


async def test_batch_close_sessions(
    api: TestClient, store: Any, audit_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    published = AsyncMock()
    monkeypatch.setattr(session_observation_broker, "publish", published)
    async with store.begin() as db:
        db.add_all([_session("s1", "tenant-a"), _session("s2", "tenant-b"),
                    _session("s3", "tenant-a", "closed"), _session("s4", "tenant-a")])
    body = api.post(
        "/api/v1/admin/sessions/batch-close",
        json={"ids": ["s1", "s2", "s3", "s4"], "reason": "incident"},
    ).json()
    assert body["succeeded_count"] == 2, body
    results = {item["id"]: item for item in body["results"]}
    assert results["s2"]["error"] == "SESSION_NOT_FOUND"
    assert results["s3"]["error"] == "SESSION_ALREADY_CLOSED"
    assert [c.args[0] for c in published.await_args_list] == ["s1:status", "s4:status"]
    async with store() as db:
        assert (await db.get(SessionModel, "s4")).status == "closed"
        assert (await db.get(SessionModel, "s2")).status == "active"
    assert len(await events("session.terminated", store, audit_db)) == 2
    (event,) = await events("session.batch_close", store, audit_db)
    assert event.severity == "high" and event.event_metadata["reason"] == "incident"


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_batch_workflow_decision(api: TestClient, store: Any, audit_db: Any, decision: str) -> None:
    as_user(id="requester", username="bob", permissions=[])
    ids = []
    for _ in range(2):
        created = api.post("/api/v1/workflows/requests", json={
            "asset_id": "1", "account_id": "root", "protocol": "rdp",
            "reason": "ops", "requested_ttl_seconds": 600,
        }).json()
        assert api.post(f"/api/v1/workflows/requests/{created['id']}/submit").status_code == 200
        ids.append(created["id"])

    # 其它租户的审批人看不到，也改不动。
    as_user(tenant_id="tenant-b")
    body = api.post("/api/v1/workflows/requests/batch-decision", json={
        "ids": ids, "decision": decision, "reason": "cross",
    }).json()
    assert body["succeeded_count"] == 0
    assert {item["error"] for item in body["results"]} == {"WORKFLOW_REQUEST_NOT_FOUND"}

    as_user()
    body = api.post("/api/v1/workflows/requests/batch-decision", json={
        "ids": [ids[0], "missing", ids[1]], "decision": decision, "reason": "reviewed",
    }).json()
    expected = "approved" if decision == "approve" else "rejected"
    assert body["succeeded_count"] == 2, body
    assert [item["status"] for item in body["results"]] == [expected, "failed", expected]
    batch = [e for e in await events(f"workflow.batch_{decision}", store, audit_db)
             if e.tenant_id == "tenant-a"]
    assert len(batch) == 1 and batch[0].severity == "high"
    assert batch[0].event_metadata["reason"] == "reviewed"


# ── API-W6-04 ──


@pytest.mark.parametrize("path", [
    "/api/v1/tenancy/organizations/org-a",
    "/api/v1/tenancy/teams/team-a",
    "/api/v1/tenancy/projects/proj-a",
])
def test_tenancy_rename(api: TestClient, path: str) -> None:
    response = api.patch(path, json={"name": " Renamed "})
    assert response.status_code == 200 and response.json()["name"] == "Renamed"
    # 模型没有的字段不静默丢弃。
    assert api.patch(path, json={"name": "x", "unknown": {}}).status_code == 422
    assert api.patch(path, json={}).status_code == 422
    assert api.patch(path.replace("-a", "-b"), json={"name": "x"}).status_code == 404
    as_user(permissions=["tenancy:read"])
    assert api.patch(path, json={"name": "y"}).status_code == 403


def test_tenancy_organization_domain_and_quotas(api: TestClient) -> None:
    path = "/api/v1/tenancy/organizations/org-a"
    quotas = {"users": 10, "assets": 0}
    response = api.patch(path, json={"domain": "  ops.example.org ", "quotas": quotas})
    assert response.status_code == 200
    assert response.json()["domain"] == "ops.example.org"
    assert response.json()["quotas"] == quotas
    assert api.get("/api/v1/tenancy/organizations").json()["items"] == [response.json()]
    cleared = api.patch(path, json={"domain": None})
    assert cleared.status_code == 200
    assert cleared.json()["domain"] is None and cleared.json()["quotas"] == quotas
    assert api.patch(path, json={"quotas": None}).json()["quotas"] is None


@pytest.mark.parametrize("domain", ["  ", "bad..org", "-bad.org", "https://example.org", "x" * 256])
def test_tenancy_invalid_domain(api: TestClient, domain: str) -> None:
    path = "/api/v1/tenancy/organizations/org-a"
    assert api.patch(path, json={"domain": domain}).status_code == 422


@pytest.mark.parametrize("quotas", [
    {"users": -1}, {"users": True}, {"users": "1"}, {"users": 1.5},
    {"": 1}, {" ": 1}, {"x" * 65: 1}, {str(i): i for i in range(21)},
])
def test_tenancy_invalid_quotas(api: TestClient, quotas: dict[str, Any]) -> None:
    path = "/api/v1/tenancy/teams/team-a"
    assert api.patch(path, json={"quotas": quotas}).status_code == 422


@pytest.mark.parametrize("kind", ["organizations/org-a", "teams/team-a", "projects/proj-a"])
@pytest.mark.parametrize("status", ["disabled", "suspended", "archived"])
async def test_tenancy_deactivate_needs_reason(
    api: TestClient, store: Any, audit_db: Any, kind: str, status: str
) -> None:
    path = f"/api/v1/tenancy/{kind}"
    for reason in (None, "", "  "):
        payload = {"status": status} | ({} if reason is None else {"audit_reason": reason})
        assert api.patch(path, json=payload).status_code == 422
    quotas = {"sessions": 5}
    response = api.patch(path, json={
        "status": status, "audit_reason": " offboarding ", "quotas": quotas,
    })
    assert response.status_code == 200 and response.json()["status"] == status
    assert response.json()["quotas"] == quotas
    collection, entity_id = kind.split("/")
    assert api.get(f"/api/v1/tenancy/{collection}").json()["items"] == [response.json()]
    name = collection.removesuffix("s")
    (event,) = await events(f"tenancy.{name}.deactivate", store, audit_db)
    assert event.severity == "high" and event.event_metadata["reason"] == "offboarding"
    assert event.resource_id == entity_id
    assert event.event_metadata["from_status"] == "active"
    assert event.event_metadata["to_status"] == status
    assert event.event_metadata["changed_fields"] == ["quotas", "status"]
    reactivated = api.patch(path, json={"status": "active"})
    assert reactivated.status_code == 200 and reactivated.json()["quotas"] == quotas


def test_tenancy_name_conflict(api: TestClient) -> None:
    api.post("/api/v1/tenancy/organizations", json={"id": "org-2", "name": "Second"})
    response = api.patch("/api/v1/tenancy/organizations/org-2", json={"name": "Org a"})
    assert response.status_code == 409


def test_check_slug(api: TestClient) -> None:
    def check(**params: str) -> Any:
        return api.get("/api/v1/tenancy/check-slug", params=params)

    free = check(scope="project", slug="  New Project! ", organization_id="org-a").json()
    assert free["normalized_slug"] == "new-project" and free["available"] is True
    assert check(scope="organization", slug="ORG-A").json()["reason"] == "TAKEN"
    # id 是全局主键，别的租户占用了同样不可用。
    assert check(scope="organization", slug="org-b").json()["available"] is False
    assert check(scope="team", slug="中文").json()["reason"] == "INVALID"
    assert check(scope="team", slug="x", organization_id="org-b").status_code == 404
    as_user(permissions=["tenancy:read"])
    assert check(scope="team", slug="x").status_code == 403


# ── API-W6-05 ──

LOG_PATHS = {
    "operate-logs": "operate",
    "activity-logs": "activity",
    "file-transfers": "file_transfer",
    "password-changes": "password_change",
    "job-logs": "job",
}


@pytest.mark.parametrize(("path", "category"), LOG_PATHS.items())
async def test_unified_audit_filters(
    api: TestClient, audit_db: Any, path: str, category: str
) -> None:
    now = datetime.now(UTC)
    async with audit_db.begin() as db:
        for seq, (tenant, actor, severity, status, message, age) in enumerate((
            ("tenant-a", "alice", "high", "failed", "needle", 0),
            ("tenant-a", "bob", "low", "success", "other", 0),
            ("tenant-a", "alice", "high", "failed", "needle", 10),
            ("tenant-b", "alice", "high", "failed", "needle", 0),
        ), start=1):
            db.add(AuditEventModel(
                id=f"e{seq}", tenant_id=tenant, actor_id=actor, actor_username=actor,
                event_type="x.event", category=category, action="act", resource_type="r",
                resource_id="1", severity=severity, message=message,
                event_metadata={"status": status}, sequence_number=seq, event_hash=str(seq),
                siem_delivery_status="pending", siem_delivery_attempts=0,
                created_at=now - timedelta(days=age),
            ))

    def ids(**params: str) -> set[str]:
        response = api.get(f"/api/v1/audits/{path}", params=params)
        assert response.status_code == 200, response.text
        return {item["id"] for item in response.json()["items"]}

    assert ids() == {"e1", "e2", "e3"}
    assert ids(severity="high") == {"e1", "e3"}
    assert ids(actor="bob") == {"e2"}
    assert ids(q="needle") == {"e1", "e3"}
    assert ids(result="success") == {"e2"}
    start = (now - timedelta(days=1)).isoformat()
    assert ids(start_time=start, severity="high", actor="alice", result="failed", q="needle") == {"e1"}
    assert ids(end_time=start) == {"e3"}
    assert api.get(f"/api/v1/audits/{path}", params={"severity": "nope"}).status_code == 422


# ── API-W6-06 ──


async def test_command_risk_metadata(api: TestClient, store: Any, audit_db: Any) -> None:
    async with store.begin() as db:
        db.add(SessionRecording(id=1, tenant_id="tenant-a", session_id="s", subject_id="1",
                                asset_id="1", account_id="1", protocol="ssh", storage_uri="x"))
        for seq, (command, output, code) in enumerate((
            ("ls -l", "total 0", None),
            ("rm -rf /", "", 0),
            ("[denied]", "[denied]", None),
            ("reboot", "[denied]", 126),
            ("echo '[denied]'", "[denied]", 0),
        )):
            db.add(SessionCommandEvent(tenant_id="tenant-a", recording_id=1, session_id="s",
                                       sequence=seq, command=command, output_excerpt=output,
                                       exit_code=code))
    items = api.get("/api/v1/session-recordings/1/commands").json()["items"]
    assert [(i["risk_level"], i["blocked"]) for i in items] == [
        ("low", False), ("high", False), ("high", True), ("high", True), ("low", False),
    ]
    found = api.get("/api/v1/session-recordings/commands", params={"query": "rm"}).json()["items"]
    assert found[0]["risk_level"] == "high" and found[0]["blocked"] is False


def test_graphical_audit_marks_carry_metadata() -> None:
    from app.api.session_recordings import _playback_response
    from app.graphical.recording import GraphicalCommandMark, GraphicalPlaybackSession

    base: dict[str, Any] = {
        "recording_id": 1, "tenant_id": "t", "status": "completed", "storage_uri": "x",
        "byte_count": 1, "content_sha256": "0", "started_at": datetime.now(UTC),
        "ended_at": datetime.now(UTC), "session_id": "s", "subject_id": "1", "asset_id": "1",
        "account_id": "1", "protocol": "rdp",
    }
    marks = (
        GraphicalCommandMark(5, "password=hunter2", "", None),
        GraphicalCommandMark(9, "[denied]", "[denied]", None),
    )
    result = _playback_response(GraphicalPlaybackSession(**base, command_marks=marks)).audit_marks
    assert result[0].label == "password=[REDACTED]" and result[0].kind == "command"
    assert (result[1].severity, result[1].summary) == ("high", "命令已拦截")
    legacy = _playback_response(GraphicalPlaybackSession(**base, audit_marks_ms=(3,))).audit_marks[0]
    assert (legacy.offset_ms, legacy.label, legacy.severity, legacy.summary) == (3, "", "low", "")
