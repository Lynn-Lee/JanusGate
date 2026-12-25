"""审计事件存储与 SIEM 投递服务首版。

E-4a 结构拆分：本文件保持既有导入路径与公开导出契约（re-export 门面），
实现按职责拆到同目录子模块——

- ``service_compliance``：合规报表签章器（本地/外部 HMAC、AWS KMS MAC）与
  WORM 归档存储（内存/HTTPS 外部）及报表载荷/内容哈希/文件名辅助；
- ``service_hashing``：审计链 HMAC/legacy 哈希、锚定哈希计算与校验、序号冲突判定；
- ``service_redaction``：metadata 敏感键脱敏；
- ``service_repository``：append-only 审计事件仓库与 Schema/ORM 映射。

核心 ``AuditService``（C-3 限次重试 + 同事务锚定 + outbox）与进程级单例
``repository``/``siem_client``/``audit_service`` 仍在本文件定义，行为不变。
"""

import asyncio
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from sqlalchemy import event as sql_event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from app.api.audits.schemas import (
    AuditComplianceReport,
    AuditEvent,
    AuditEventCreate,
    AuditReportSummary,
    AuditSeverity,
    SiemDeliveryStatus,
)
from app.api.audits.service_compliance import (
    AwsKmsMacComplianceReportSigner,
    ComplianceReportArchiveRecord,
    ComplianceReportArchiveStore,
    ComplianceReportSigner,
    ExternalHmacComplianceReportSigner,
    ExternalHttpComplianceReportArchiveStore,
    HmacComplianceReportSigner,
    InMemoryComplianceReportArchiveStore,
    _compliance_report_signing_payload,
    _safe_filename_token,
    _sign_compliance_report_with_secret,
    build_compliance_report_archive_payload,
    build_compliance_report_archive_store,
    build_compliance_report_filename,
    build_compliance_report_signer,
    calculate_compliance_report_content_hash,
    compliance_signer_meets_cloud_kms_requirement,
    sign_compliance_report,
)
from app.api.audits.service_hashing import (
    HASH_ALGORITHM_HMAC_SHA256,
    HASH_ALGORITHM_LEGACY_SHA256,
    _canonical_event_payload,
    _is_chain_sequence_conflict,
    calculate_anchor_hash,
    calculate_event_hash,
    calculate_legacy_event_hash,
    verify_event_hash,
)
from app.api.audits.service_redaction import (
    SENSITIVE_KEYS,
    _is_sensitive_key,
    redact_metadata,
)
from app.api.audits.service_repository import (
    AuditEventRepository,
    _as_utc,
    _to_audit_event,
    _to_model,
    _utc,
)
from app.core.config import settings
from app.core.database import AsyncSessionLocal, ReadAsyncSessionLocal
from app.models.audit import AuditEventModel

logger = logging.getLogger(__name__)

# 来源：本文件测试 sink 实际抛出的稳定码。
SIEM_DELIVERY_ERROR_CODES: frozenset[str] = frozenset({"SIEM_DELIVERY_FAILED"})

# C-3：首条并发冲突重试上限与退避基数（秒）。耗尽抛稳定错误，不重复写入。
# READ COMMITTED 下 FOR UPDATE 的快照可能读不到并发新插入的链尾，每轮冲突通常
# 只有一个胜者；上限须覆盖常见并发首写规模（8 并发实测需至多 8 轮）。
_APPEND_MAX_ATTEMPTS = 10
_APPEND_RETRY_BACKOFF_SECONDS = 0.02

__all__ = [
    "HASH_ALGORITHM_HMAC_SHA256",
    "HASH_ALGORITHM_LEGACY_SHA256",
    "SENSITIVE_KEYS",
    "SIEM_DELIVERY_ERROR_CODES",
    "AuditChainAppendError",
    "AuditEventRepository",
    "AuditService",
    "AwsKmsMacComplianceReportSigner",
    "ComplianceReportArchiveRecord",
    "ComplianceReportArchiveStore",
    "ComplianceReportSigner",
    "ExternalHmacComplianceReportSigner",
    "ExternalHttpComplianceReportArchiveStore",
    "HmacComplianceReportSigner",
    "InMemoryComplianceReportArchiveStore",
    "SiemDeliveryClient",
    "SiemDeliveryError",
    "_as_utc",
    "_canonical_event_payload",
    "_compliance_report_signing_payload",
    "_is_chain_sequence_conflict",
    "_is_sensitive_key",
    "_safe_filename_token",
    "_sign_compliance_report_with_secret",
    "_to_audit_event",
    "_to_model",
    "_utc",
    "audit_service",
    "build_compliance_report_archive_payload",
    "build_compliance_report_archive_store",
    "build_compliance_report_filename",
    "build_compliance_report_signer",
    "calculate_anchor_hash",
    "calculate_compliance_report_content_hash",
    "calculate_event_hash",
    "calculate_legacy_event_hash",
    "compliance_signer_meets_cloud_kms_requirement",
    "logger",
    "redact_metadata",
    "repository",
    "siem_client",
    "sign_compliance_report",
    "verify_event_hash",
]


class SiemDeliveryError(RuntimeError):
    """SIEM 投递失败。``code`` 只保留稳定错误码，不携带下游正文。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class AuditChainAppendError(RuntimeError):
    """C-3：审计链追加在限次重试后仍冲突。``code`` 为稳定错误码。

    抛出时本次事件未写入（事务已回滚），链不被破坏；调用方按既有审计失败
    语义处理（记日志/计数，不把业务变成 500）。
    """

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class SiemDeliveryClient:
    """SIEM/Webhook 投递边界（S-07：真实远端外投尚未实现）。

    内置桩 ``is_configured=False``：不做任何 HTTP/syslog/Kafka 外呼，事件不会离开
    本系统，``AuditService`` 据此把事件标为 ``not_configured``（不写错误、不写重试
    时间、尝试次数为 0）。C-3 起投递由 outbox 解耦：``create_event`` 只落库
    ``pending`` 事件，不做任何外部调用；``app.services.audit_siem_delivery_worker``
    在独立 worker 循环里异步领取并调用 ``deliver``，成功才 ``delivered``、抛
    ``SiemDeliveryError`` 才 ``failed``（限次重试后进 ``dead_letter``）。实现真实
    投递时覆写 ``deliver`` 并把 ``is_configured`` 置为 True。测试注入的客户端默认
    按已配置的真实投递边界对待（见 ``AuditService.create_event``）。
    """

    is_configured: bool = False

    async def deliver(self, event: AuditEvent) -> None:
        """内置桩不做任何外呼；未配置时不会被调用。真实实现必须覆写本方法。"""


@dataclass
class Mutation:
    reason: str
    recorded: bool = False

    def committed(self, _session: object) -> None:
        self.recorded = True


current_mutation: ContextVar[Mutation | None] = ContextVar("current_mutation", default=None)


class AuditService:
    def __init__(
        self,
        repository: AuditEventRepository,
        siem_client: SiemDeliveryClient,
        session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
        read_session_factory: async_sessionmaker[AsyncSession] = ReadAsyncSessionLocal,
    ) -> None:
        self._repository = repository
        self._siem_client = siem_client
        # 审计是独立 append-only 账本，读写都自管会话，不依赖调用方（横切 sink/路由）的会话。
        # 写走主库，读走只读副本（若配置了 DATABASE_READ_REPLICA_URL），满足 #t53 读写分离。
        self._session_factory = session_factory
        self._read_session_factory = read_session_factory

    async def create_event(self, payload: AuditEventCreate, actor: dict[str, Any]) -> AuditEvent:
        """追加一条审计事件（C-3：HMAC 链 + 同事务锚定 + outbox，无锁内外呼）。

        事务内只落库事件与投递状态（configured → ``pending`` 等待 worker 异步投递；
        内置桩 → ``not_configured``），不调用任何外部投递。首条并发唯一约束冲突
        限次重读链尾重试；耗尽抛 ``AuditChainAppendError``（稳定码
        ``AUDIT_CHAIN_APPEND_CONFLICT``），不重复写入、不破坏链。其它完整性错误
        原样抛出，不吞掉。
        """
        tenant_id = str(actor["tenant_id"])
        for attempt in range(_APPEND_MAX_ATTEMPTS):
            try:
                return await self._append_event(payload, actor, tenant_id=tenant_id)
            except IntegrityError as exc:
                if not _is_chain_sequence_conflict(exc):
                    raise
                if attempt + 1 >= _APPEND_MAX_ATTEMPTS:
                    raise AuditChainAppendError("AUDIT_CHAIN_APPEND_CONFLICT") from exc
                await asyncio.sleep(_APPEND_RETRY_BACKOFF_SECONDS * (attempt + 1))
        raise AuditChainAppendError("AUDIT_CHAIN_APPEND_CONFLICT")

    async def _append_event(
        self, payload: AuditEventCreate, actor: dict[str, Any], *, tenant_id: str
    ) -> AuditEvent:
        """单次追加尝试：锁链尾 → 算 HMAC → 落库事件/投递状态/锚定 → 提交。"""
        async with self._session_factory() as db:
            model = await self.stage_event(db, payload, actor)
            await db.commit()
            await db.refresh(model)
            return _to_audit_event(model)

    async def stage_event(
        self, db: AsyncSession, payload: AuditEventCreate, actor: dict[str, Any]
    ) -> AuditEventModel:
        """Stage the event and anchor in the caller's transaction."""
        tenant_id = str(actor["tenant_id"])
        # 锁住该租户链尾，串行化序号与 previous_event_hash 的计算，避免并发追加撕裂链。
        last = await self._repository.latest_for_update(db, tenant_id=tenant_id)
        sequence_number = last.sequence_number + 1 if last is not None else 1
        previous_hash = last.event_hash if last is not None else None
        metadata = redact_metadata(payload.metadata)
        if mutation := current_mutation.get():
            metadata = {**metadata, "reason": mutation.reason}
        event = AuditEvent(
            tenant_id=tenant_id,
            actor_id=str(actor["id"]),
            actor_username=str(actor.get("username", "")),
            event_type=payload.event_type,
            category=payload.category,
            action=payload.action,
            resource_type=payload.resource_type,
            resource_id=payload.resource_id,
            session_id=payload.session_id,
            severity=payload.severity,
            message=payload.message,
            metadata=metadata,
            sequence_number=sequence_number,
            previous_event_hash=previous_hash,
            event_hash="",
            hash_algorithm=HASH_ALGORITHM_HMAC_SHA256,
        )
        event.event_hash = calculate_event_hash(event)
        model = self._repository.add(db, event)
        # C-3 outbox：注入的已配置客户端 → pending（尝试 0，worker 异步投递）；
        # 内置桩 is_configured=False → not_configured：不建待投递语义、不写错误、
        # 不写重试时间、尝试次数保持 0。锁内/写事务内不做任何外部调用。
        if getattr(self._siem_client, "is_configured", True):
            event.siem_delivery_status = SiemDeliveryStatus.pending
        else:
            event.siem_delivery_status = SiemDeliveryStatus.not_configured
        model.siem_delivery_status = event.siem_delivery_status.value
        model.siem_delivery_error = event.siem_delivery_error
        model.siem_delivery_attempts = event.siem_delivery_attempts
        model.siem_next_retry_at = event.siem_next_retry_at
        # C-3 锚定：首条与每 N 条在同事务写链头检查点，事后删尾/回滚/重写可被发现。
        anchor_every = settings.AUDIT_CHAIN_ANCHOR_EVERY_N_EVENTS
        if sequence_number == 1 or sequence_number % anchor_every == 0:
            previous_anchor = await self._repository.latest_anchor(db, tenant_id=tenant_id)
            self._repository.add_anchor(
                db,
                tenant_id=tenant_id,
                sequence_number=sequence_number,
                event_hash=event.event_hash,
                previous_anchor_hash=(
                    previous_anchor.anchor_hash if previous_anchor is not None else None
                ),
            )
        if mutation:
            sql_event.listen(db.sync_session, "after_commit", mutation.committed, once=True)
        return model

    async def list_events(
        self,
        *,
        tenant_id: str,
        event_type: str | None,
        severity: AuditSeverity | None,
        limit: int,
        offset: int,
        categories: list[str] | None = None,
        newest_first: bool = False,
        filters: tuple[ColumnElement[bool], ...] = (),
    ) -> tuple[list[AuditEvent], int]:
        async with self._read_session_factory() as db:
            return await self._repository.list(
                db,
                tenant_id=tenant_id,
                event_type=event_type,
                severity=severity,
                categories=categories,
                limit=limit,
                offset=offset,
                newest_first=newest_first,
                filters=filters,
            )

    def read_session(self) -> AsyncSession:
        return self._read_session_factory()

    async def report_summary(
        self, *, tenant_id: str, filters: tuple[ColumnElement[bool], ...] = ()
    ) -> AuditReportSummary:
        async with self._read_session_factory() as db:
            return await self._repository.summary(db, tenant_id=tenant_id, filters=filters)

    async def compliance_report(
        self, *, tenant_id: str, template: str, filters: tuple[ColumnElement[bool], ...] = ()
    ) -> AuditComplianceReport:
        async with self._read_session_factory() as db:
            return await self._repository.compliance_report(
                db, tenant_id=tenant_id, template=template, filters=filters
            )


repository = AuditEventRepository()
siem_client = SiemDeliveryClient()
audit_service = AuditService(repository, siem_client)
