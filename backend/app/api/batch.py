"""批量高危操作的公共契约：逐项独立执行、逐项返回结果，整批记一条高危审计。"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import HTTPException
from pydantic import BaseModel, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.schemas import AuditCategory, AuditSeverity, TypedAuditLogCreate
from app.api.audits.typed import record_typed_event, write_audit_after_commit

MAX_BATCH_SIZE = 100
logger = logging.getLogger(__name__)


class BatchReason(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class BatchItem[T](BaseModel):
    id: T
    ok: bool
    status: str
    error: str | None = None


class BatchResult[T](BaseModel):
    total: int
    succeeded_count: int
    failed_count: int
    results: list[BatchItem[T]]


async def run_batch[T: (int, str)](
    db: AsyncSession,
    actor: dict[str, Any],
    ids: list[T],
    operation: Callable[[T], Awaitable[str]],
    *,
    action: str,
    resource_type: str,
    reason: str,
) -> BatchResult[T]:
    """``operation`` 复用单条接口的逻辑，返回新状态；失败项回滚后继续下一项。

    重复 id 只处理一次。错误码取单条接口的 ``detail``，跨租户与不存在不可区分。
    """

    results: list[BatchItem[T]] = []
    for item_id in dict.fromkeys(ids):
        try:
            results.append(BatchItem(id=item_id, ok=True, status=await operation(item_id)))
        except HTTPException as exc:
            await db.rollback()
            results.append(BatchItem(id=item_id, ok=False, status="failed", error=str(exc.detail)))
        except Exception as exc:
            await db.rollback()
            logger.error("batch item failed: %s action=%s", type(exc).__name__, action)
            results.append(BatchItem(id=item_id, ok=False, status="failed", error="INTERNAL_ERROR"))
    succeeded = [item.id for item in results if item.ok]
    await write_audit_after_commit(
        record_typed_event(
            category=AuditCategory.operate,
            payload=TypedAuditLogCreate(
                event_type=action,
                action=action,
                resource_type=resource_type,
                resource_id="batch",
                severity=AuditSeverity.high,
                message=action,
                metadata={
                    "reason": reason,
                    "requested_ids": [item.id for item in results],
                    "succeeded_ids": succeeded,
                    "failed_ids": [item.id for item in results if not item.ok],
                },
            ),
            actor=actor,
        )
    )
    return BatchResult(
        total=len(results),
        succeeded_count=len(succeeded),
        failed_count=len(results) - len(succeeded),
        results=results,
    )
