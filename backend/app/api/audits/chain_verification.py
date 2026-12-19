"""C-3 审计链只读校验：序列连续、哈希衔接、按算法重算、锚定一致性。

供运维 CLI（``python -m app.cli verify-audit-chain``）与服务端调用。报告只含
稳定问题码、序号与事件/锚定 ID，不泄露消息正文、metadata 或密钥材料。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.service import (
    HASH_ALGORITHM_LEGACY_SHA256,
    _to_audit_event,
    calculate_anchor_hash,
    verify_event_hash,
)
from app.models.audit import AuditChainAnchor, AuditEventModel


@dataclass(frozen=True)
class ChainVerificationIssue:
    """一条校验异常。``code`` 为稳定问题码；只带序号与 ID，不带敏感字段。"""

    code: str
    sequence_number: int | None = None
    event_id: str | None = None
    anchor_id: str | None = None


@dataclass(frozen=True)
class ChainVerificationReport:
    """整条租户链的校验结果。``ok`` 为 True 当且仅当没有任何异常。"""

    tenant_id: str
    total_events: int
    total_anchors: int
    ok: bool
    issues: list[ChainVerificationIssue] = field(default_factory=list)


async def verify_tenant_chain(
    db: AsyncSession, *, tenant_id: str, secret: str | None = None
) -> ChainVerificationReport:
    """校验一个租户的完整审计链与锚定一致性（只读，不写库）。

    检查项：序号从 1 连续；``previous_event_hash`` 逐行衔接；每行按
    ``hash_algorithm``（新链 HMAC / 存量 legacy SHA-256）重算匹配；锚定自身
    成链且哈希可重算；每条锚定与对应序号事件的哈希一致；含 HMAC 新事件却完全
    无锚定、或锚定序号超过现存最大事件序号（尾部被删/回滚）都报异常。纯 legacy
    链（C-3 前写入、无锚定）不报 ANCHOR_MISSING。``secret`` 仅供测试显式传入
    错误密钥验证不匹配；默认用当前配置密钥。
    """
    issues: list[ChainVerificationIssue] = []
    events = (
        (
            await db.execute(
                select(AuditEventModel)
                .where(AuditEventModel.tenant_id == tenant_id)
                .order_by(AuditEventModel.sequence_number.asc())
            )
        )
        .scalars()
        .all()
    )
    anchors = (
        (
            await db.execute(
                select(AuditChainAnchor)
                .where(AuditChainAnchor.tenant_id == tenant_id)
                .order_by(AuditChainAnchor.sequence_number.asc())
            )
        )
        .scalars()
        .all()
    )

    events_by_sequence = {model.sequence_number: model for model in events}
    previous_hash: str | None = None
    for expected_sequence, model in enumerate(events, start=1):
        if model.sequence_number != expected_sequence:
            issues.append(
                ChainVerificationIssue(
                    code="AUDIT_CHAIN_SEQUENCE_GAP",
                    sequence_number=model.sequence_number,
                    event_id=model.id,
                )
            )
        if model.previous_event_hash != previous_hash:
            issues.append(
                ChainVerificationIssue(
                    code="AUDIT_CHAIN_PREVIOUS_HASH_MISMATCH",
                    sequence_number=model.sequence_number,
                    event_id=model.id,
                )
            )
        if not verify_event_hash(_to_audit_event(model), secret=secret):
            issues.append(
                ChainVerificationIssue(
                    code="AUDIT_CHAIN_EVENT_HASH_MISMATCH",
                    sequence_number=model.sequence_number,
                    event_id=model.id,
                )
            )
        previous_hash = model.event_hash

    # 纯 legacy 链（C-3 之前写入、全部 sha256）没有锚定属预期，不报异常；
    # 存在 HMAC 新事件却完全没有锚定才是异常（新事件写入时必同事务锚定）。
    if events and not anchors and any(
        model.hash_algorithm != HASH_ALGORITHM_LEGACY_SHA256 for model in events
    ):
        issues.append(ChainVerificationIssue(code="AUDIT_CHAIN_ANCHOR_MISSING"))

    previous_anchor_hash: str | None = None
    previous_anchor_sequence = 0
    for anchor in anchors:
        if anchor.sequence_number <= previous_anchor_sequence:
            issues.append(
                ChainVerificationIssue(
                    code="AUDIT_CHAIN_ANCHOR_SEQUENCE_REGRESS",
                    sequence_number=anchor.sequence_number,
                    anchor_id=anchor.id,
                )
            )
        if anchor.previous_anchor_hash != previous_anchor_hash:
            issues.append(
                ChainVerificationIssue(
                    code="AUDIT_CHAIN_ANCHOR_LINK_MISMATCH",
                    sequence_number=anchor.sequence_number,
                    anchor_id=anchor.id,
                )
            )
        expected_anchor_hash = calculate_anchor_hash(
            tenant_id=tenant_id,
            sequence_number=anchor.sequence_number,
            event_hash=anchor.event_hash,
            previous_anchor_hash=anchor.previous_anchor_hash,
            secret=secret,
        )
        if expected_anchor_hash != anchor.anchor_hash:
            issues.append(
                ChainVerificationIssue(
                    code="AUDIT_CHAIN_ANCHOR_HASH_MISMATCH",
                    sequence_number=anchor.sequence_number,
                    anchor_id=anchor.id,
                )
            )
        event = events_by_sequence.get(anchor.sequence_number)
        if event is None or event.event_hash != anchor.event_hash:
            issues.append(
                ChainVerificationIssue(
                    code="AUDIT_CHAIN_ANCHOR_EVENT_MISMATCH",
                    sequence_number=anchor.sequence_number,
                    event_id=event.id if event is not None else None,
                    anchor_id=anchor.id,
                )
            )
        previous_anchor_hash = anchor.anchor_hash
        previous_anchor_sequence = anchor.sequence_number

    if anchors and (not events or anchors[-1].sequence_number > events[-1].sequence_number):
        issues.append(
            ChainVerificationIssue(
                code="AUDIT_CHAIN_TAIL_TRUNCATED",
                sequence_number=anchors[-1].sequence_number,
                anchor_id=anchors[-1].id,
            )
        )

    return ChainVerificationReport(
        tenant_id=tenant_id,
        total_events=len(events),
        total_anchors=len(anchors),
        ok=not issues,
        issues=issues,
    )