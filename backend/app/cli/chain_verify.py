"""C-3 运维 CLI：只读校验租户审计链与锚定一致性。

``python -m app.cli verify-audit-chain --tenant-id <id>``。输出只含计数、稳定
问题码、序号与事件/锚定 ID，不含消息正文、metadata 或密钥材料。链与锚定一致
退出码 0；发现异常退出码 1；参数/运行错误退出码 1（错误信息不含连接串）。
"""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.audits.chain_verification import (
    ChainVerificationReport,
    verify_tenant_chain,
)


async def verify_audit_chain(
    session_factory: async_sessionmaker[AsyncSession], *, tenant_id: str
) -> ChainVerificationReport:
    """在独立会话里只读校验整条租户链；不写库、不投递。"""
    async with session_factory() as db:
        return await verify_tenant_chain(db, tenant_id=tenant_id)


def format_report(report: ChainVerificationReport) -> str:
    """把校验结果渲染为运维可读文本（仅结构/ID，无敏感字段）。"""
    lines = [
        f"租户 {report.tenant_id}：事件 {report.total_events} 条，锚定 {report.total_anchors} 条",
        "校验结果：" + ("通过" if report.ok else "发现异常"),
    ]
    for issue in report.issues:
        parts = [issue.code]
        if issue.sequence_number is not None:
            parts.append(f"sequence={issue.sequence_number}")
        if issue.event_id is not None:
            parts.append(f"event={issue.event_id}")
        if issue.anchor_id is not None:
            parts.append(f"anchor={issue.anchor_id}")
        lines.append(" ".join(parts))
    return "\n".join(lines)