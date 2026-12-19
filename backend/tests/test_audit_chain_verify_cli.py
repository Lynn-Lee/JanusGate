"""C-3 回归：运维 CLI ``verify-audit-chain`` 只读校验入口。

一致退出码 0；篡改/删尾退出码 1 且输出只含稳定码与 ID；缺参数退出码 2；
输出不泄露消息正文、操作人或密钥。
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy import update

from app.api.audits.schemas import AuditEventCreate
from app.api.audits.service import audit_service
from app.cli.__main__ import main
from app.cli.chain_verify import format_report
from app.models.audit import AuditEventModel


def _actor() -> dict[str, Any]:
    return {"id": "user-1", "username": "alice", "tenant_id": "tenant-a"}


async def _create(message: str = "ok") -> Any:
    return await audit_service.create_event(
        AuditEventCreate(
            event_type="session.started",
            action="start_session",
            resource_type="asset",
            resource_id="asset-1",
            message=message,
        ),
        _actor(),
    )


@pytest.fixture
def cli_db(audit_db, monkeypatch):
    monkeypatch.setattr("app.cli.__main__.AsyncSessionLocal", audit_db)
    return audit_db


async def test_cli_verify_ok_exits_zero(cli_db, capsys) -> None:
    await _create()
    await _create()
    code = await asyncio.to_thread(main, ["verify-audit-chain", "--tenant-id", "tenant-a"])
    assert code == 0
    out = capsys.readouterr().out
    assert "通过" in out
    assert "事件 2 条" in out
    assert "锚定 2 条" in out


async def test_cli_verify_tamper_exits_one_without_sensitive_output(cli_db, capsys) -> None:
    event = await _create("sensitive-message-content")
    async with cli_db() as db:
        await db.execute(
            update(AuditEventModel)
            .where(AuditEventModel.id == event.id)
            .values(message="tampered")
        )
        await db.commit()
    code = await asyncio.to_thread(main, ["verify-audit-chain", "--tenant-id", "tenant-a"])
    assert code == 1
    out = capsys.readouterr().out
    assert "发现异常" in out
    assert "AUDIT_CHAIN_EVENT_HASH_MISMATCH" in out
    assert event.id in out
    assert "sensitive-message-content" not in out
    assert "tampered" not in out
    assert "alice" not in out


async def test_cli_verify_empty_tenant_exits_zero(cli_db, capsys) -> None:
    code = await asyncio.to_thread(
        main, ["verify-audit-chain", "--tenant-id", "tenant-empty"]
    )
    assert code == 0
    assert "通过" in capsys.readouterr().out


def test_cli_requires_tenant_id() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["verify-audit-chain"])
    assert excinfo.value.code == 2


async def test_format_report_only_structure_and_ids(cli_db) -> None:
    from app.api.audits.chain_verification import verify_tenant_chain

    await _create("secret-body")
    async with cli_db() as db:
        report = await verify_tenant_chain(db, tenant_id="tenant-a")
    rendered = format_report(report)
    assert "secret-body" not in rendered
    assert "租户 tenant-a" in rendered