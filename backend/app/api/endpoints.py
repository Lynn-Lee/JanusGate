"""#t78 连接端点与端点路由规则管理 API。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoint_schemas import (
    EndpointCreate,
    EndpointListResponse,
    EndpointResponse,
    EndpointRuleCreate,
    EndpointRuleListResponse,
    EndpointRuleResponse,
)
from app.core.database import get_db, get_read_db
from app.core.deps import current_user
from app.models.connector import Connector
from app.models.endpoint import EndpointModel, EndpointRuleModel

router = APIRouter(tags=["连接端点"])


@router.get("/endpoints/", response_model=EndpointListResponse)
async def list_endpoints(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> EndpointListResponse:
    _require_permission(user, "endpoints:read")
    result = await db.execute(
        select(EndpointModel)
        .where(EndpointModel.tenant_id == _tenant_id(user))
        .order_by(EndpointModel.name.asc())
    )
    items = [_endpoint_response(item) for item in result.scalars().all()]
    return EndpointListResponse(items=items, total=len(items))


@router.post("/endpoints/", response_model=EndpointResponse, status_code=status.HTTP_201_CREATED)
async def create_endpoint(
    data: EndpointCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> EndpointResponse:
    _require_permission(user, "endpoints:write")
    connector_result = await db.execute(
        select(Connector)
        .where(Connector.id == data.connector_id)
        .where(Connector.tenant_id == _tenant_id(user))
        .where(Connector.status == "active")
    )
    if connector_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="CONNECTOR_NOT_FOUND")
    endpoint = EndpointModel(
        id=uuid4().hex,
        tenant_id=_tenant_id(user),
        name=data.name.strip(),
        connector_id=data.connector_id,
        protocol=data.protocol.strip().lower(),
        status="active",
    )
    db.add(endpoint)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail="ENDPOINT_NAME_CONFLICT") from exc
    await db.refresh(endpoint)
    return _endpoint_response(endpoint)


@router.get("/endpoint-rules/", response_model=EndpointRuleListResponse)
async def list_endpoint_rules(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> EndpointRuleListResponse:
    _require_permission(user, "endpoints:read")
    result = await db.execute(
        select(EndpointRuleModel)
        .where(EndpointRuleModel.tenant_id == _tenant_id(user))
        .order_by(EndpointRuleModel.priority.asc(), EndpointRuleModel.id.asc())
    )
    items = [_rule_response(item) for item in result.scalars().all()]
    return EndpointRuleListResponse(items=items, total=len(items))


@router.post(
    "/endpoint-rules/",
    response_model=EndpointRuleResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_endpoint_rule(
    data: EndpointRuleCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_user),
) -> EndpointRuleResponse:
    _require_permission(user, "endpoints:write")
    endpoint_result = await db.execute(
        select(EndpointModel)
        .where(EndpointModel.id == data.endpoint_id)
        .where(EndpointModel.tenant_id == _tenant_id(user))
    )
    if endpoint_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="ENDPOINT_NOT_FOUND")
    if any(item <= 0 for item in [*data.asset_ids, *data.zone_ids]):
        raise HTTPException(status_code=400, detail="ENDPOINT_RULE_SELECTOR_INVALID")
    rule = EndpointRuleModel(
        id=uuid4().hex,
        tenant_id=_tenant_id(user),
        name=data.name.strip(),
        endpoint_id=data.endpoint_id,
        priority=data.priority,
        protocol=data.protocol.strip().lower(),
        asset_ids_json=json.dumps(sorted(set(data.asset_ids))),
        zone_ids_json=json.dumps(sorted(set(data.zone_ids))),
        enabled=data.enabled,
    )
    db.add(rule)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=400, detail="ENDPOINT_RULE_NAME_CONFLICT") from exc
    await db.refresh(rule)
    return _rule_response(rule)


def _tenant_id(user: dict[str, Any]) -> str:
    return str(user.get("tenant_id") or "default")


def _require_permission(user: dict[str, Any], permission: str) -> None:
    if "admin" not in user.get("permissions", []) and permission not in user.get("permissions", []):
        raise HTTPException(status_code=403, detail=f"缺少权限: {permission}")


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _endpoint_response(endpoint: EndpointModel) -> EndpointResponse:
    return EndpointResponse(
        id=endpoint.id,
        name=endpoint.name,
        connector_id=endpoint.connector_id,
        protocol=endpoint.protocol,
        status=endpoint.status,
        created_at=_as_utc(endpoint.created_at),
    )


def _rule_response(rule: EndpointRuleModel) -> EndpointRuleResponse:
    return EndpointRuleResponse(
        id=rule.id,
        name=rule.name,
        endpoint_id=rule.endpoint_id,
        priority=rule.priority,
        protocol=rule.protocol,
        asset_ids=_load_ints(rule.asset_ids_json),
        zone_ids=_load_ints(rule.zone_ids_json),
        enabled=rule.enabled,
        created_at=_as_utc(rule.created_at),
    )


def _load_ints(value: str) -> list[int]:
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    return sorted({item for item in parsed if isinstance(item, int) and not isinstance(item, bool)})
