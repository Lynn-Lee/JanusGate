"""Workflow/JIT request state machine and in-memory repository.

E-4a 结构拆分：本文件保持既有导入路径与公开导出契约（re-export 门面），
实现按职责拆到同目录子模块——

- ``service_models``：状态枚举/迁移表/pydantic 记录；
- ``service_protocols``：store/audit sink/session revoker 协议与空实现；
- ``service_store``：内存 store 与 grant 校验/消费辅助；
- ``service_store_sql``：SQLAlchemy 持久化 store；
- ``service_core``：``WorkflowServiceCore`` 构造/创建/提交/查询/审计发布；
- ``service_approval``：审批/拒绝/撤销与多级审批、grant 签发；
- ``service_review``：命令复核/登录申请/资产登录复核 overlay 工单。

``WorkflowService`` 经线性继承组合上述 mixin，方法签名与行为不变。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.workflows.service_approval import WorkflowApprovalMixin
from app.api.workflows.service_core import WorkflowServiceCore
from app.api.workflows.service_models import (
    MAX_GRANT_TTL_SECONDS,
    WORKFLOW_TRANSITIONS,
    JitGrantRecord,
    JitGrantStatus,
    TicketStepRecord,
    WorkflowRequestRecord,
    WorkflowRequestStatus,
)
from app.api.workflows.service_protocols import (
    AuditSink,
    NoopAuditSink,
    NoopSessionRevoker,
    SessionRevoker,
    WorkflowStore,
)
from app.api.workflows.service_review import WorkflowReviewMixin
from app.api.workflows.service_store import (
    InMemoryWorkflowStore,
    _comparable_datetime,
    _consume_grant,
    _validate_grant_for_session,
)
from app.api.workflows.service_store_sql import (
    SQLAlchemyWorkflowStore,
    _enum_value,
    _json_dict,
)
from app.workflows.ticket_flows import TicketFlowSnapshot

__all__ = [
    "MAX_GRANT_TTL_SECONDS",
    "WORKFLOW_TRANSITIONS",
    "AuditSink",
    "InMemoryWorkflowStore",
    "JitGrantRecord",
    "JitGrantStatus",
    "NoopAuditSink",
    "NoopSessionRevoker",
    "SQLAlchemyWorkflowStore",
    "SessionRevoker",
    "TicketStepRecord",
    "WorkflowApprovalMixin",
    "WorkflowRequestRecord",
    "WorkflowRequestStatus",
    "WorkflowReviewMixin",
    "WorkflowService",
    "WorkflowServiceCore",
    "WorkflowStore",
    "_comparable_datetime",
    "_consume_grant",
    "_enum_value",
    "_json_dict",
    "_validate_grant_for_session",
    "build_workflow_service",
]


class WorkflowService(WorkflowReviewMixin):
    """组合核心/审批/overlay 复核 mixin 的完整工作流服务（行为与拆分前一致）。"""


def build_workflow_service(db: AsyncSession, *, with_audit: bool = False) -> WorkflowService:
    """Construct WorkflowService for an existing session (auth/session hooks)."""

    from app.workflows.ticket_flows import TicketFlowRepository

    repo = TicketFlowRepository(db)

    async def loader(tenant_id: str, flow_type: str = "asset_grant") -> TicketFlowSnapshot | None:
        return await repo.get_enabled_flow(tenant_id=tenant_id, flow_type=flow_type)

    audit_sink = None
    if with_audit:
        from app.api.audits.service import audit_service
        from app.workflows.audit import WorkflowAuditSink

        audit_sink = WorkflowAuditSink(audit_service)
    return WorkflowService(
        store=SQLAlchemyWorkflowStore(db),
        audit_sink=audit_sink,
        ticket_flow_loader=loader,
    )
