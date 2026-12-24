"""Tenant-scoped catalog mutations."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.job_center_schemas import (
    JobPlaybookCreate,
    JobPlaybookResponse,
    JobVariableCreate,
    JobVariableResponse,
    PlaybookUpdate,
    VariableUpdate,
)
from app.api.resource_changes import commit_change, merged_update
from app.core.database import get_db
from app.core.deps import current_login_user
from app.models.job_center import Job, JobPlaybook, JobVariable
from app.rbac.permissions import require_permission_or_403
from app.services.job_center import (
    coerce_extra_vars,
    validate_playbook_content,
    validate_playbook_filename,
    validate_variable_name,
)
from app.tenancy.scope import actor_scope_from_user, scoped_select

router = APIRouter()


async def _entry[T: (JobPlaybook, JobVariable)](
    db: AsyncSession, user: dict[str, Any], model: type[T], key: int
) -> T:
    require_permission_or_403(user, "automation:write")
    row = await db.scalar(
        scoped_select(model, actor_scope_from_user(user)).where(model.id == key).with_for_update()
    )
    if row is None:
        raise HTTPException(404, "JOB_CATALOG_ENTRY_NOT_FOUND")
    return row


async def _require_unused(db: AsyncSession, row: JobPlaybook | JobVariable) -> None:
    query = select(Job).where(Job.tenant_id == row.tenant_id, Job.deleted_at.is_(None))
    if isinstance(row, JobPlaybook):
        used = await db.scalar(query.where(Job.playbook_id == row.id)) is not None
    else:
        names = await db.scalars(query.with_only_columns(Job.extra_var_names))
        used = any(row.name in group for group in names)
    if used:
        raise HTTPException(409, "JOB_CATALOG_ENTRY_IN_USE")


@router.patch("/playbooks/{key}")
async def edit_playbook(
    key: int,
    data: PlaybookUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> JobPlaybookResponse:
    row = await _entry(db, user, JobPlaybook, key)
    values = merged_update(
        JobPlaybookCreate, JobPlaybookResponse.model_validate(row, from_attributes=True), data
    )
    if not values.name.strip():
        raise HTTPException(422, "JOB_PLAYBOOK_NAME_REQUIRED")
    row.name = values.name.strip()
    row.filename = validate_playbook_filename(values.filename)
    row.content = validate_playbook_content(values.content)
    await commit_change(db, user, "playbook", key, "update")
    await db.refresh(row)
    return JobPlaybookResponse.model_validate(row, from_attributes=True)


@router.patch("/variables/{key}")
async def edit_variable(
    key: int,
    data: VariableUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> JobVariableResponse:
    row = await _entry(db, user, JobVariable, key)
    values = merged_update(
        JobVariableCreate, JobVariableResponse.model_validate(row, from_attributes=True), data
    )
    if values.name != row.name:
        await _require_unused(db, row)
    row.name = validate_variable_name(values.name)
    row.extra_vars = coerce_extra_vars(values.extra_vars)
    await commit_change(db, user, "job_variable", key, "update")
    await db.refresh(row)
    return JobVariableResponse.model_validate(row, from_attributes=True)


@router.delete("/playbooks/{key}", status_code=204, dependencies=[Depends(audit_reason, scope="function")])
async def delete_playbook(
    key: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> None:
    row = await _entry(db, user, JobPlaybook, key)
    await _require_unused(db, row)
    await db.delete(row)
    await commit_change(db, user, "playbook", key, "delete")


@router.delete("/variables/{key}", status_code=204, dependencies=[Depends(audit_reason, scope="function")])
async def delete_variable(
    key: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> None:
    row = await _entry(db, user, JobVariable, key)
    await _require_unused(db, row)
    await db.delete(row)
    await commit_change(db, user, "job_variable", key, "delete")
