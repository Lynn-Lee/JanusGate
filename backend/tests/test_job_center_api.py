"""#t77 作业中心 API：CRUD、入队、周期 tick、租户隔离。"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.main import app
from app.models.account import Account
from app.models.asset import Asset, Platform
from app.models.job_center import Job
from app.rbac.permissions import expand_legacy_admin_permissions


class RecordingRedisStream:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str], int | None]] = []
        self.groups: list[tuple[str, str, str, bool]] = []
        self._counter = 0

    async def xgroup_create(
        self,
        name: str,
        groupname: str,
        *,
        id: str = "$",
        mkstream: bool = False,
    ) -> None:
        self.groups.append((name, groupname, id, mkstream))

    async def xadd(
        self,
        name: str,
        fields: dict[str, str],
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        del approximate
        self.calls.append((name, fields, maxlen))
        self._counter += 1
        return f"170000000000{self._counter}-0"


@pytest.fixture
async def session_factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def install_db(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async def override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_read_db] = override_db


def install_user(*, tenant_id: str, permissions: list[str], user_id: str = "user-1") -> None:
    app.dependency_overrides[current_user] = lambda: {
        "id": user_id,
        "username": "alice",
        "tenant_id": tenant_id,
        "organization_id": None,
        "team_id": None,
        "project_id": None,
        "permissions": list(expand_legacy_admin_permissions(permissions)),
    }


def install_queue(stream: RecordingRedisStream) -> None:
    app.dependency_overrides[get_redis] = lambda: stream


async def seed_assets(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        session.add(Platform(id=1, name="Linux", category="host", protocols='["ssh"]'))
        session.add(
            Asset(
                id=1,
                tenant_id="tenant-a",
                name="prod-linux-1",
                address="203.0.113.10",
                platform_id=1,
                is_active=True,
            )
        )
        session.add(
            Asset(
                id=2,
                tenant_id="tenant-b",
                name="other-tenant",
                address="203.0.113.11",
                platform_id=1,
                is_active=True,
            )
        )
        session.add(
            Account(
                id=1,
                tenant_id="tenant-a",
                asset_id=1,
                username="deploy",
                protocol="ssh",
                secret_id="sec_tenant_a_deploy",
            )
        )
        session.add(
            Account(
                id=2,
                tenant_id="tenant-b",
                asset_id=2,
                username="other",
                protocol="ssh",
                secret_id="sec_other",
            )
        )
        await session.commit()


def _create_playbook(client: TestClient) -> int:
    response = client.post(
        "/api/v1/job-center/playbooks/",
        json={
            "name": "基线",
            "filename": "linux-baseline.yml",
            "content": "---\n- hosts: all\n  tasks: []\n",
        },
    )
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


@pytest.mark.asyncio
async def test_job_center_playbook_job_run_enqueues_json_only_payload(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["automation:read", "automation:write"])
    stream = RecordingRedisStream()
    install_queue(stream)
    await seed_assets(session_factory)

    with TestClient(app) as client:
        playbook_id = _create_playbook(client)
        variable = client.post(
            "/api/v1/job-center/variables/",
            json={"name": "region", "extra_vars": {"region": "ap-east"}},
        )
        assert variable.status_code == 201, variable.text
        created = client.post(
            "/api/v1/job-center/jobs/",
            json={
                "name": "基线巡检",
                "kind": "playbook",
                "playbook_id": playbook_id,
                "target_asset_ids": [1],
                "extra_var_names": ["region"],
                "runas_account_id": 1,
                "check_mode": True,
            },
        )
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        run = client.post(f"/api/v1/job-center/jobs/{job_id}/run")
        assert run.status_code == 202, run.text
        assert run.json()["job_type"] == "ansible.playbook"
        assert run.json()["status"] == "queued"

        listed = client.get("/api/v1/job-center/executions/")
        assert listed.status_code == 200
        assert listed.json()["total"] == 1
        assert listed.json()["items"][0]["job_id"] == job_id

    assert len(stream.calls) == 1
    fields = stream.calls[0][1]
    assert fields["payload_format"] == "json"
    assert "pickle" not in json.dumps(fields).lower()
    payload = json.loads(fields["payload_json"])
    assert payload["playbook_name"] == "linux-baseline.yml"
    assert payload["extra_vars"] == {"region": "ap-east"}
    assert payload["runas_account_id"] == 1
    assert "password" not in payload
    assert "secret_id" not in payload
    assert "credential" not in json.dumps(payload)


@pytest.mark.asyncio
async def test_job_center_adhoc_and_scheduler_tick(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["admin"])
    stream = RecordingRedisStream()
    install_queue(stream)
    await seed_assets(session_factory)

    with TestClient(app) as client:
        created = client.post(
            "/api/v1/job-center/jobs/",
            json={
                "name": "uptime",
                "kind": "adhoc",
                "adhoc_module": "command",
                "adhoc_args": "uptime",
                "target_asset_ids": [1],
                "interval_seconds": 3600,
            },
        )
        assert created.status_code == 201, created.text
        job_id = created.json()["id"]
        assert created.json()["next_run_at"] is not None
        tick = client.post("/api/v1/job-center/scheduler/tick")
        assert tick.status_code == 202, tick.text
        assert tick.json()["queued"] == 1
        assert tick.json()["items"][0]["job_type"] == "job.adhoc"
        second = client.post("/api/v1/job-center/scheduler/tick")
        assert second.status_code == 202
        assert second.json()["queued"] == 0

    async with session_factory() as session:
        job = await session.get(Job, job_id)
    assert job is not None
    assert job.next_run_at is not None
    assert job.interval_seconds == 3600

    fields = stream.calls[0][1]
    payload = json.loads(fields["payload_json"])
    assert fields["job_type"] == "job.adhoc"
    assert payload["module"] == "command"
    assert payload["args"] == "uptime"
    assert payload["job_id"] == job_id


@pytest.mark.asyncio
async def test_job_center_rejects_cross_tenant_targets_and_runas(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["automation:write", "automation:read"])
    install_queue(RecordingRedisStream())
    await seed_assets(session_factory)

    with TestClient(app) as client:
        playbook_id = _create_playbook(client)
        cross_asset = client.post(
            "/api/v1/job-center/jobs/",
            json={
                "name": "跨租户资产",
                "kind": "playbook",
                "playbook_id": playbook_id,
                "target_asset_ids": [2],
            },
        )
        assert cross_asset.status_code == 400
        assert cross_asset.json()["detail"] == "ASSET_NOT_FOUND"

        cross_runas = client.post(
            "/api/v1/job-center/jobs/",
            json={
                "name": "跨租户 runas",
                "kind": "playbook",
                "playbook_id": playbook_id,
                "target_asset_ids": [1],
                "runas_account_id": 2,
            },
        )
        assert cross_runas.status_code == 400
        assert cross_runas.json()["detail"] == "RUNAS_ACCOUNT_NOT_FOUND"


@pytest.mark.asyncio
async def test_job_center_requires_automation_permission(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["accounts:read"])
    with TestClient(app) as client:
        response = client.get("/api/v1/job-center/jobs/")
        assert response.status_code == 403


@pytest.mark.asyncio
async def test_job_center_rejects_secret_vars_and_playbook_escape(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["automation:write", "automation:read"])
    install_queue(RecordingRedisStream())
    await seed_assets(session_factory)

    with TestClient(app) as client:
        secret_var = client.post(
            "/api/v1/job-center/variables/",
            json={"name": "bad", "extra_vars": {"password": "plain"}},
        )
        assert secret_var.status_code == 400
        assert secret_var.json()["detail"] == "AUTOMATION_JOB_PAYLOAD_CONTAINS_SECRET"

        escape = client.post(
            "/api/v1/job-center/playbooks/",
            json={"name": "evil", "filename": "../outside.yml", "content": "---\n"},
        )
        assert escape.status_code == 400
        assert escape.json()["detail"] == "ANSIBLE_PLAYBOOK_NOT_ALLOWED"

        shell = client.post(
            "/api/v1/job-center/jobs/",
            json={
                "name": "shell",
                "kind": "adhoc",
                "adhoc_module": "shell",
                "adhoc_args": "uptime",
                "target_asset_ids": [1],
            },
        )
        assert shell.status_code == 400
        assert shell.json()["detail"] == "ADHOC_MODULE_NOT_ALLOWED"


@pytest.mark.asyncio
async def test_enqueue_and_tick_call_json_queue_directly(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.models.job_center import JobExecution, JobPlaybook, JobVariable
    from app.services.automation_worker import AutomationJobQueue
    from app.services.job_center import (
        enqueue_job,
        resolve_extra_vars,
        sync_job_execution,
        tick_due_jobs,
    )

    await seed_assets(session_factory)
    stream = RecordingRedisStream()
    queue = AutomationJobQueue(redis=stream)
    async with session_factory() as session:
        session.add(
            JobPlaybook(
                tenant_id="tenant-a",
                name="基线",
                filename="linux-baseline.yml",
                content="---\n",
            )
        )
        session.add(JobVariable(tenant_id="tenant-a", name="region", extra_vars={"region": "ap-east"}))
        await session.commit()
        playbook = (await session.execute(select(JobPlaybook))).scalar_one()
        with pytest.raises(ValueError, match="JOB_VARIABLE_NOT_FOUND"):
            await resolve_extra_vars(session, tenant_id="tenant-a", names=["missing"])
        job = Job(
            tenant_id="tenant-a",
            name="巡检",
            kind="playbook",
            playbook_id=playbook.id,
            target_asset_ids=[1],
            extra_var_names=["region"],
            runas_account_id=1,
            interval_seconds=3600,
            next_run_at=datetime.now(UTC) - timedelta(seconds=10),
            enabled=True,
        )
        session.add(job)
        await session.flush()
        execution = await enqueue_job(
            session=session,
            queue=queue,
            job=job,
            requested_by="user-1",
        )
        assert execution.status == "queued"
        due = await tick_due_jobs(
            session=session,
            queue=queue,
            tenant_id="tenant-a",
            requested_by="user-1",
        )
        assert len(due) == 1
        await session.commit()

    payload = json.loads(stream.calls[0][1]["payload_json"])
    assert payload["extra_vars"] == {"region": "ap-east"}
    assert payload["runas_account_id"] == 1
    assert "password" not in json.dumps(payload)
    assert stream.calls[0][1]["payload_format"] == "json"

    await sync_job_execution(
        session_factory,
        message_id=execution.message_id,
        status="completed",
        error_code=None,
    )
    await sync_job_execution(
        session_factory,
        message_id="does-not-exist",
        status="failed",
        error_code="X",
    )
    async with session_factory() as session:
        stored = (
            await session.execute(
                select(JobExecution).where(JobExecution.message_id == execution.message_id)
            )
        ).scalar_one()
    assert stored.status == "completed"


async def test_job_changes_and_execution_detail(session_factory):
    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["admin"])
    install_queue(RecordingRedisStream())
    await seed_assets(session_factory)
    base = "/api/v1/job-center"
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        book = _create_playbook(client)
        path = f"{base}/playbooks/{book}"
        assert client.patch(path, json={"name": "check"}).json()["name"] == "check"
        var = client.post(f"{base}/variables/", json={"name": "region"}).json()
        variable = f"{base}/variables/{var['id']}"
        assert client.patch(variable, json={"extra_vars": {"key": 2}}).status_code == 200
        job = client.post(f"{base}/jobs/", json={
            "name": "check", "kind": "playbook", "playbook_id": book,
            "extra_var_names": ["region"], "target_asset_ids": [1],
        }).json()
        url = f"{base}/jobs/{job['id']}"
        assert client.delete(path).status_code == client.delete(variable).status_code == 409
        assert client.patch(variable, json={"name": "renamed"}).status_code == 409
        assert client.patch(path, json={"filename": "../run.yml"}).status_code == 400
        assert client.patch(variable, json={"extra_vars": {"password": "sensitive"}}).status_code == 400
        assert client.patch(url, json={"name": None}).status_code == 422
        assert client.patch(url, json={"tenant_id": "b"}).status_code == 422
        assert client.patch(url, json={"target_asset_ids": [2]}).status_code == 400
        assert client.patch(url, json={"enabled": False}).json()["enabled"] is False
        assert client.post(url + "/run").status_code == 409
        assert client.patch(url, json={"name": "renamed", "enabled": True}).json()["name"] == "renamed"
        assert client.post(url + "/run").status_code == 202
        item = client.get(f"{base}/executions/").json()["items"][0]
        detail = f"{base}/executions/{item['id']}"
        assert "stdout" not in item
        assert client.get(detail).json()["stdout"] is None
        install_user(tenant_id="tenant-b", permissions=["admin"])
        assert client.get(detail).status_code == client.delete(url).status_code == 404
        install_user(tenant_id="tenant-a", permissions=["automation:read"])
        assert client.patch(url, json={"enabled": False}).status_code == 403
        install_user(tenant_id="tenant-a", permissions=["admin"])
        assert client.delete(url).status_code == 204
        assert client.get(f"{base}/jobs/").json()["total"] == 0
        assert client.get(detail).status_code == 200
        assert client.delete(path).status_code == client.delete(variable).status_code == 204


@pytest.mark.parametrize(("line", "expected"), [
    ("x" * 70000, "x" * (65536 - len("\n[truncated]"))),
    ("字" * 30000, "字" * ((65536 - len("\n[truncated]")) // 3)),
    ("password=hush " + "x" * 70000, "[redacted]"),
], ids=["plain", "utf8", "sensitive"])
async def test_job_output_truncates_long_single_line_after_redaction(line, expected):
    import asyncio

    from app.services.job_output import read_output

    stream = asyncio.StreamReader()
    stream.feed_data(line.encode())
    stream.feed_eof()
    result = await read_output(stream)
    assert stream.at_eof()
    assert result == expected + "\n[truncated]"


async def test_job_output_redacted_bounded_and_persisted(session_factory, tmp_path):
    import sys

    from app.services.ansible_playbook import AnsibleProcessLimits, _run_ansible_command
    from app.services.job_center import sync_job_execution
    from app.services.job_output import JobExecutionError, checked_output

    install_db(session_factory)
    install_user(tenant_id="tenant-a", permissions=["admin"])
    install_queue(RecordingRedisStream())
    await seed_assets(session_factory)
    result = await _run_ansible_command(
        [sys.executable, "-c", "import sys;print('ok');print('password=hush');print('x'*150000);print('bad',file=sys.stderr);sys.exit(2)"],
        cwd=tmp_path, env={}, process_limits=AnsibleProcessLimits(),
    )
    assert result.stdout.startswith("ok") and "hush" not in result.stdout
    assert len(result.stdout) <= 65536 and result.stdout.endswith("[truncated]")
    with pytest.raises(JobExecutionError, match="ANSIBLE_ADHOC_FAILED"):
        checked_output(result, "ANSIBLE_ADHOC_FAILED")
    with TestClient(app) as client:
        base = "/api/v1/job-center"
        job = client.post(f"{base}/jobs/", json={
            "name": "ping", "kind": "adhoc", "adhoc_args": "uptime", "target_asset_ids": [1],
        }).json()
        mid = client.post(f"{base}/jobs/{job['id']}/run").json()["message_id"]
        await sync_job_execution(session_factory, message_id=mid, status="running", error_code=None)
        await sync_job_execution(session_factory, message_id=mid, status="failed",
                                 error_code="ANSIBLE_ADHOC_FAILED", output=result)
        item = client.get(f"{base}/executions/1").json()
        assert item["exit_code"] == 2 and item["stderr"].strip() == "bad"
        assert item["started_at"] and item["finished_at"] and item["stdout"] == result.stdout
