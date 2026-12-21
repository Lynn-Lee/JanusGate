"""Shared audit predicates, aggregate reports and a bounded-memory CSV stream."""

import csv
import io
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.api.audits.schemas import (
    AuditCategory,
    AuditEventCreate,
    AuditSeverity,
    SiemDeliveryStatus,
)
from app.api.audits.service import audit_service
from app.api.sessions.access import org_condition, scoped_organization
from app.core.deps import current_login_user, current_user
from app.models.audit import AuditEventModel as Event
from app.rbac.permissions import require_permission_or_403


class Filters(BaseModel):
    session_id: str | None = Field(default=None, max_length=120)
    actor: str | None = Field(default=None, max_length=120)
    q: str | None = Field(default=None, max_length=200)
    start_time: datetime | None = None
    end_time: datetime | None = None
    result: Literal["success", "failed", "pending", "rate_limited"] | None = None
    siem_delivery_status: SiemDeliveryStatus | None = None

    def where(self, user: dict[str, Any]) -> tuple[ColumnElement[bool], ...]:
        clauses: list[ColumnElement[bool]] = []
        if org := scoped_organization(user):
            clauses.append(
                org_condition(
                    org,
                    str(user["tenant_id"]),
                    Event.actor_id.expression,
                    Event.session_id.expression,
                )
            )
        if self.session_id:
            clauses.append(Event.session_id == self.session_id)
        if self.actor:
            clauses.append(or_(Event.actor_id == self.actor, Event.actor_username == self.actor))
        if self.result:
            status = Event.event_metadata["status"].as_string()
            result = case(
                (Event.event_type == "auth.login.rate_limited", "rate_limited"),
                (or_(Event.event_type.endswith(".failed"), status == "failed"), "failed"),
                (
                    or_(
                        Event.event_type.in_(
                            ["auth.login.succeeded", "auth.logout", "auth.session.revoked"]
                        ),
                        status.in_(["success", "completed", "delivered"]),
                    ),
                    "success",
                ),
                else_=status,
            )
            clauses.append(result == self.result)
        if self.siem_delivery_status:
            clauses.append(Event.siem_delivery_status == self.siem_delivery_status.value)
        if self.q:
            clauses.append(
                or_(
                    *(
                        column.icontains(self.q, autoescape=True)
                        for column in (
                            Event.event_type,
                            Event.actor_username,
                            Event.message,
                            Event.action,
                            Event.resource_id,
                            Event.session_id,
                        )
                    )
                )
            )
        start = utc(self.start_time)
        end = utc(self.end_time)
        if start and end and start > end:
            raise HTTPException(422, "INVALID_TIME_RANGE")
        if start:
            clauses.append(Event.created_at >= start)
        if end:
            clauses.append(Event.created_at <= end)
        return tuple(clauses)


def utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


class Daily(BaseModel):
    date: str
    total: int
    high_critical: int


class Top(BaseModel):
    id: str
    total: int


class Trends(BaseModel):
    daily: list[Daily]
    top_actors: list[Top]
    top_assets: list[Top]


async def trends(
    user: Annotated[dict[str, Any], Depends(current_user)], days: int = Query(30, ge=1, le=90)
) -> Trends:
    require_permission_or_403(user, "audit:read")
    start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
        days=days - 1
    )
    conditions = [
        Event.tenant_id == user["tenant_id"],
        Event.created_at >= start,
        Event.created_at < start + timedelta(days=days),
        *Filters().where(user),
    ]
    high = Event.severity.in_(["high", "critical"])
    async with audit_service.read_session() as db:
        day = func.date(Event.created_at)
        rows = await db.execute(
            select(day, func.count(), func.sum(case((high, 1), else_=0)))
            .where(*conditions)
            .group_by(day)
        )
        values = {str(d): (n, h) for d, n, h in rows}
        daily = []
        for i in range(days):
            date = (start + timedelta(days=i)).date().isoformat()
            n, h = values.get(date, (0, 0))
            daily.append(Daily(date=date, total=n, high_critical=h))

        async def top(column: Any) -> list[Top]:
            result = await db.execute(
                select(column, func.count())
                .where(*conditions, high, column.is_not(None), column != "")
                .group_by(column)
                .order_by(func.count().desc(), column)
                .limit(10)
            )
            return [Top(id=str(k), total=v) for k, v in result]

        asset = case(
            (Event.resource_type == "asset", Event.resource_id),
            else_=Event.event_metadata["asset_id"].as_string(),
        )
        return Trends(
            daily=daily, top_actors=await top(Event.actor_username), top_assets=await top(asset)
        )


def neutralize(value: Any) -> str:
    text = str(value if value is not None else "")
    if text.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")) or text.startswith(
        ("\t", "\r", "\n")
    ):
        return "'" + text
    return text


async def export_events(
    user: Annotated[dict[str, Any], Depends(current_login_user)],
    filters: Annotated[Filters, Depends()],
    format: Literal["csv"] = "csv",
    category: AuditCategory | None = None,
    severity: AuditSeverity | None = None,
    event_type: str | None = None,
) -> StreamingResponse:
    require_permission_or_403(user, "audit:read")
    conditions = [Event.tenant_id == user["tenant_id"], *filters.where(user)]
    if category:
        conditions.append(Event.category == category.value)
    if severity:
        conditions.append(Event.severity == severity.value)
    if event_type:
        conditions.append(Event.event_type == event_type)
    audit = await audit_service.create_event(
        AuditEventCreate(
            event_type="audit.events.export",
            action="export",
            resource_type="audit",
            resource_id="events",
            metadata={"format": format},
        ),
        user,
    )
    fields = (
        "sequence_number",
        "created_at",
        "actor_id",
        "actor_username",
        "event_type",
        "category",
        "severity",
        "session_id",
        "resource_type",
        "resource_id",
        "siem_delivery_status",
    )

    async def stream() -> AsyncIterator[str]:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(fields)
        yield buf.getvalue()
        async with audit_service.read_session() as db:
            stmt = (
                select(*(getattr(Event, f) for f in fields))
                .where(*conditions, Event.sequence_number < audit.sequence_number)
                .order_by(Event.sequence_number)
            )
            rows = await db.stream(stmt.execution_options(yield_per=200))
            async for row in rows:
                buf.seek(0)
                buf.truncate()
                writer.writerow([neutralize(value) for value in row])
                yield buf.getvalue()

    return StreamingResponse(
        stream(),
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="audit.csv"',
            "Cache-Control": "no-store",
        },
    )
