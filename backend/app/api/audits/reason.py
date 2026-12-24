"""Scope an operator reason to one authenticated mutation and its signed events."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import unquote

from fastapi import Depends, Header, HTTPException, Request

from app.core.deps import current_user


@asynccontextmanager
async def _mutation(request: Request, actor: dict[str, Any], reason: str) -> AsyncIterator[None]:
    from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
    from app.api.audits.service import Mutation, audit_service, current_mutation

    reason = reason.strip()
    if not reason or len(reason) > 500:
        raise HTTPException(422, "AUDIT_REASON_INVALID")
    mutation = Mutation(reason)
    token = current_mutation.set(mutation)
    try:
        yield
        # Routes without a domain event still need a signed record of a successful change.
        if not mutation.recorded:
            action = request.scope["endpoint"].__name__
            target = "/".join(str(v) for v in request.path_params.values())
            await audit_service.create_event(
                AuditEventCreate(
                    event_type="operate." + action, category=AuditCategory.operate,
                    severity=AuditSeverity.high, action=action,
                    resource_type=request.scope["route"].path.removeprefix("/api/v1/").split("/")[0] or action,
                    resource_id=target[:120] or action, message=action, metadata={"reason": reason},
                ),
                {**actor, "tenant_id": actor.get("tenant_id") or "default"},
            )
    finally:
        current_mutation.reset(token)


def _decode(value: str) -> str:
    try:
        return unquote(value, errors="strict")
    except UnicodeDecodeError:
        raise HTTPException(422, "AUDIT_REASON_INVALID") from None


async def audit_reason(
    request: Request,
    user: dict[str, Any] = Depends(current_user),
    reason: str = Header(min_length=1, max_length=6000, description="Percent-encoded UTF-8 operator reason"),
) -> AsyncIterator[None]:
    async with _mutation(request, user, _decode(reason)):
        yield


async def audit_access_change(
    request: Request,
    user: dict[str, Any] = Depends(current_user),
    reason: str | None = Header(None, max_length=6000),
) -> AsyncIterator[None]:
    if reason is None:
        yield
        return
    async with _mutation(request, user, _decode(reason)):
        yield


async def audit_body_reason(
    request: Request, user: dict[str, Any] = Depends(current_user)
) -> AsyncIterator[None]:
    try:
        body = await request.json()
    except ValueError:
        # Leave missing or non-JSON bodies to FastAPI's normal request validation.
        body = None
    field = "decision_reason" if request.url.path.endswith(("/approve", "/reject")) else "reason"
    reason = body.get(field) if isinstance(body, dict) else None
    if not isinstance(reason, str):
        yield
        return
    async with _mutation(request, user, reason):
        yield
