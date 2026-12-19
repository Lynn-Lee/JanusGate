"""Phase 4 tenancy API schemas."""
from pydantic import BaseModel, Field


class OrganizationCreate(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    status: str = Field(default="active", max_length=20)


class OrganizationResponse(BaseModel):
    id: str
    tenant_id: str
    name: str
    status: str


class OrganizationListResponse(BaseModel):
    items: list[OrganizationResponse]
    total: int


class AccessibleOrganizationsResponse(BaseModel):
    """E-5d：当前用户可访问组织集合与有效激活组织（仅当前租户 active）。"""

    items: list[OrganizationResponse]
    active_organization_id: str | None
    total: int


class ActiveOrganizationSwitchRequest(BaseModel):
    organization_id: str = Field(min_length=1, max_length=64)


class ActiveOrganizationSwitchResponse(BaseModel):
    """E-5d：切换响应，permissions/menu_permissions 按新激活组织解析。"""

    active_organization_id: str | None
    organization: OrganizationResponse
    permissions: list[str]
    menu_permissions: list[str]


class TeamCreate(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    organization_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)


class TeamResponse(BaseModel):
    id: str
    tenant_id: str
    organization_id: str
    name: str


class TeamListResponse(BaseModel):
    items: list[TeamResponse]
    total: int


class ProjectCreate(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    organization_id: str = Field(min_length=1, max_length=64)
    team_id: str | None = Field(default=None, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    status: str = Field(default="active", max_length=20)


class ProjectResponse(BaseModel):
    id: str
    tenant_id: str
    organization_id: str
    team_id: str | None
    name: str
    status: str


class ProjectListResponse(BaseModel):
    items: list[ProjectResponse]
    total: int
