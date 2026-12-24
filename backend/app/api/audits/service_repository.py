"""基于数据库的 append-only 审计事件仓库（E-4a 拆分，#t61/C-3 语义不变）。"""

import asyncio
from collections import Counter
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.api.audits.schemas import (
    AuditCategory,
    AuditComplianceReport,
    AuditEvent,
    AuditReportSummary,
    AuditSeverity,
    SiemDeliveryStatus,
)
from app.api.audits.service_compliance import (
    ComplianceReportArchiveRecord,
    ComplianceReportArchiveStore,
    ComplianceReportSigner,
    build_compliance_report_archive_store,
    build_compliance_report_filename,
    build_compliance_report_signer,
    calculate_compliance_report_content_hash,
)
from app.api.audits.service_hashing import calculate_anchor_hash
from app.core.config import settings
from app.models.audit import AuditChainAnchor, AuditEventModel


class AuditEventRepository:
    """基于数据库的 append-only 审计事件仓库（#t61）。

    事件持久化到 `audit_events` 表；per-tenant 的 sequence_number + hash chain 保证
    不可抵赖，重启不丢。签名器与 WORM 归档存储属仓库级配置、与事件数据解耦。
    """

    def __init__(
        self,
        compliance_report_signer: ComplianceReportSigner | None = None,
        compliance_report_archive_store: ComplianceReportArchiveStore | None = None,
    ) -> None:
        self._compliance_report_signer = (
            compliance_report_signer or build_compliance_report_signer()
        )
        self._compliance_report_archive_store = (
            compliance_report_archive_store or build_compliance_report_archive_store()
        )

    async def latest_for_update(
        self, db: AsyncSession, *, tenant_id: str
    ) -> AuditEventModel | None:
        """取该租户序号最大的一条并加行锁，用于串行化 hash chain 追加。

        空表时 FOR UPDATE 无行可锁，靠 `UNIQUE(tenant_id, sequence_number)` 兜底防重；
        并发首条冲突由 ``AuditService.create_event`` 限次重试（C-3）。
        """
        result = await db.execute(
            select(AuditEventModel)
            .where(AuditEventModel.tenant_id == tenant_id)
            .order_by(AuditEventModel.sequence_number.desc())
            .limit(1)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def latest_anchor(self, db: AsyncSession, *, tenant_id: str) -> AuditChainAnchor | None:
        """取该租户序号最大的一条链头锚定（C-3）；无锚定返回 None。"""
        result = await db.execute(
            select(AuditChainAnchor)
            .where(AuditChainAnchor.tenant_id == tenant_id)
            .order_by(AuditChainAnchor.sequence_number.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    def add_anchor(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        sequence_number: int,
        event_hash: str,
        previous_anchor_hash: str | None,
    ) -> AuditChainAnchor:
        """把一条链头锚定写入会话（不提交），锚定哈希自身按租户成链。"""
        anchor = AuditChainAnchor(
            id=str(uuid4()),
            tenant_id=tenant_id,
            sequence_number=sequence_number,
            event_hash=event_hash,
            previous_anchor_hash=previous_anchor_hash,
            anchor_hash=calculate_anchor_hash(
                tenant_id=tenant_id,
                sequence_number=sequence_number,
                event_hash=event_hash,
                previous_anchor_hash=previous_anchor_hash,
            ),
        )
        db.add(anchor)
        return anchor

    def add(self, db: AsyncSession, event: AuditEvent) -> AuditEventModel:
        """将已算好 hash 的事件写入会话（不提交）。"""
        model = _to_model(event)
        db.add(model)
        return model

    async def list(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        event_type: str | None = None,
        severity: AuditSeverity | None = None,
        categories: list[str] | None = None,
        limit: int = 50,
        offset: int = 0,
        newest_first: bool = False,
        filters: tuple[ColumnElement[bool], ...] = (),
    ) -> tuple[list[AuditEvent], int]:
        conditions = [AuditEventModel.tenant_id == tenant_id, *filters]
        if event_type is not None:
            conditions.append(AuditEventModel.event_type == event_type)
        if severity is not None:
            conditions.append(AuditEventModel.severity == severity.value)
        if categories:
            conditions.append(AuditEventModel.category.in_(categories))
        sequence = AuditEventModel.sequence_number
        ordering = (sequence.desc(),) if newest_first else (sequence.asc(),)
        total = (
            await db.scalar(select(func.count()).select_from(AuditEventModel).where(*conditions))
            or 0
        )
        result = await db.execute(
            select(AuditEventModel)
            .where(*conditions)
            .order_by(*ordering)
            .limit(limit)
            .offset(offset)
        )
        items = [_to_audit_event(model) for model in result.scalars().all()]
        return items, total

    async def summary(
        self, db: AsyncSession, *, tenant_id: str, filters: tuple[ColumnElement[bool], ...] = ()
    ) -> AuditReportSummary:
        result = await db.execute(
            select(AuditEventModel).where(AuditEventModel.tenant_id == tenant_id, *filters)
        )
        matches = result.scalars().all()
        severity_counts = Counter(model.severity for model in matches)
        category_counts = Counter(model.category for model in matches)
        siem_counts = Counter(model.siem_delivery_status for model in matches)
        return AuditReportSummary(
            tenant_id=tenant_id,
            total=len(matches),
            high_or_critical_total=sum(
                severity_counts[severity.value]
                for severity in (AuditSeverity.high, AuditSeverity.critical)
            ),
            by_severity=dict(severity_counts),
            by_category=dict(category_counts),
            by_siem_delivery_status=dict(siem_counts),
        )

    async def compliance_report(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        template: str,
        filters: tuple[ColumnElement[bool], ...] = (),
    ) -> AuditComplianceReport:
        result = await db.execute(
            select(AuditEventModel)
            .where(AuditEventModel.tenant_id == tenant_id, *filters)
            .order_by(AuditEventModel.sequence_number.asc())
        )
        matches = result.scalars().all()
        generated_at = datetime.now(UTC)
        report = AuditComplianceReport(
            download_filename=build_compliance_report_filename(
                tenant_id=tenant_id,
                template=template,
                generated_at=generated_at,
            ),
            tenant_id=tenant_id,
            template=template,
            total=len(matches),
            event_ids=[model.id for model in matches],
            hash_chain_start=matches[0].event_hash if matches else None,
            hash_chain_end=matches[-1].event_hash if matches else None,
            period_start=_as_utc(matches[0].created_at) if matches else None,
            period_end=_as_utc(matches[-1].created_at) if matches else None,
            generated_at=generated_at,
            report_signature="",
            report_signature_algorithm=self._compliance_report_signer.algorithm,
            report_signature_key_id=self._compliance_report_signer.key_id,
            worm_storage_status="pending",
            worm_record_id="",
            worm_sequence_number=0,
            worm_content_hash="",
        )
        try:
            async with asyncio.timeout(settings.KMS_HTTP_TIMEOUT_SECONDS):
                report.report_signature = await asyncio.to_thread(self._compliance_report_signer.sign, report)
        except TimeoutError:
            raise ValueError("KMS_TIMEOUT") from None
        archive_record = await asyncio.to_thread(self._append_compliance_report_archive, report)
        report.worm_storage_status = "recorded"
        report.worm_record_id = archive_record.id
        report.worm_sequence_number = archive_record.sequence_number
        report.worm_content_hash = archive_record.content_hash
        return report

    def _append_compliance_report_archive(
        self, report: AuditComplianceReport
    ) -> ComplianceReportArchiveRecord:
        return self._compliance_report_archive_store.append(
            report,
            content_hash=calculate_compliance_report_content_hash(report),
        )

    def clear(self) -> None:
        """仅重置内存态的 WORM 归档存储（事件由数据库管理，不在此清理）。"""
        clear_archive = getattr(self._compliance_report_archive_store, "clear", None)
        if clear_archive is not None:
            clear_archive()


def _to_model(event: AuditEvent) -> AuditEventModel:
    """审计 Schema → ORM 模型（`metadata` 字段落到 `event_metadata` 列）。"""
    return AuditEventModel(
        id=event.id,
        tenant_id=event.tenant_id,
        actor_id=event.actor_id,
        actor_username=event.actor_username,
        event_type=event.event_type,
        category=event.category.value,
        action=event.action,
        resource_type=event.resource_type,
        resource_id=event.resource_id,
        session_id=event.session_id,
        severity=event.severity.value,
        message=event.message,
        event_metadata=event.metadata,
        sequence_number=event.sequence_number,
        previous_event_hash=event.previous_event_hash,
        event_hash=event.event_hash,
        hash_algorithm=event.hash_algorithm,
        siem_delivery_status=event.siem_delivery_status.value,
        siem_delivery_error=event.siem_delivery_error,
        siem_delivery_attempts=event.siem_delivery_attempts,
        siem_next_retry_at=event.siem_next_retry_at,
        created_at=event.created_at,
    )


def _to_audit_event(model: AuditEventModel) -> AuditEvent:
    """ORM 模型 → 审计 Schema；DB 读回的时间统一补 UTC 时区。"""
    return AuditEvent(
        id=model.id,
        tenant_id=model.tenant_id,
        actor_id=model.actor_id,
        actor_username=model.actor_username,
        event_type=model.event_type,
        category=AuditCategory(model.category),
        action=model.action,
        resource_type=model.resource_type,
        resource_id=model.resource_id,
        session_id=model.session_id,
        severity=AuditSeverity(model.severity),
        message=model.message,
        metadata=model.event_metadata,
        sequence_number=model.sequence_number,
        previous_event_hash=model.previous_event_hash,
        event_hash=model.event_hash,
        hash_algorithm=model.hash_algorithm,
        siem_delivery_status=SiemDeliveryStatus(model.siem_delivery_status),
        siem_delivery_error=model.siem_delivery_error,
        siem_delivery_attempts=model.siem_delivery_attempts,
        siem_next_retry_at=_as_utc(model.siem_next_retry_at),
        created_at=_utc(model.created_at),
    )


def _utc(value: datetime) -> datetime:
    """把 DB 读回的 naive datetime（sqlite 会丢时区）补成 UTC（用于必填时间字段）。"""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _as_utc(value: datetime | None) -> datetime | None:
    """`_utc` 的可空版本，用于可选时间字段。"""
    if value is None:
        return value
    return _utc(value)
