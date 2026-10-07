"""用户组目录 API schemas。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class UserGroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    enabled: bool = True
    member_ids: list[int] = Field(default_factory=list)
    role_ids: list[str] = Field(default_factory=list)


class UserGroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    enabled: bool | None = None
    member_ids: list[int] | None = None
    role_ids: list[str] | None = None


class UserGroupMemberAdd(BaseModel):
    user_ids: list[int] = Field(min_length=1)


class UserGroupRoleSummary(BaseModel):
    id: str
    name: str
    display_name: str


class UserGroupResponse(BaseModel):
    id: str
    tenant_id: str
    name: str
    enabled: bool
    member_count: int
    member_ids: list[int] = Field(default_factory=list)
    role_ids: list[str] = Field(default_factory=list)
    roles: list[UserGroupRoleSummary] = Field(default_factory=list)


class UserGroupListResponse(BaseModel):
    items: list[UserGroupResponse]
    total: int
