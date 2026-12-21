"""Validate partial resource updates against the complete creation contract."""

from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.typed import record_operate_after_commit


def merged_update[T: BaseModel](schema: type[T], current: BaseModel, patch: BaseModel) -> T:
    changes = patch.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "EMPTY_UPDATE")
    try:
        return schema.model_validate(current.model_dump(include=set(schema.model_fields)) | changes)
    except ValidationError:
        raise HTTPException(422, "INVALID_UPDATE") from None


async def commit_change(
    db: AsyncSession, user: dict[str, Any], resource: str, key: int | str, operation: str
) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "RESOURCE_CONFLICT") from None
    action = f"{resource}.{operation}"
    await record_operate_after_commit(
        actor=user,
        action=action,
        resource_type=resource,
        resource_id=str(key),
        message=action,
    )
