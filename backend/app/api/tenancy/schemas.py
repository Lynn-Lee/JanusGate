"""Phase 4 tenancy API schemas."""
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic_core import PydanticCustomError


class OrganizationCreate(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    status: str = Field(default="active", max_length=20)


class OrganizationResponse(BaseModel):
    id: str
    tenant_id: str
    name: str
    status: str
    domain: str | None = None
    quotas: dict[str, int] | None = None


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
    status: str = "active"
    quotas: dict[str, int] | None = None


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
    quotas: dict[str, int] | None = None


class ProjectListResponse(BaseModel):
    items: list[ProjectResponse]
    total: int


TenantEntityStatus = Literal["active", "disabled", "suspended", "archived"]
EntityName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
QuotaKey = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^\S+$")]
QuotaValue = Annotated[int, Field(strict=True, ge=0)]
Quotas = Annotated[dict[QuotaKey, QuotaValue], Field(max_length=20)]
_DOMAIN_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
OrganizationDomain = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, max_length=255, pattern=rf"^{_DOMAIN_LABEL}(?:\.{_DOMAIN_LABEL})*$"
    ),
]


class TenantEntityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: EntityName | None = None
    quotas: Quotas | None = None
    status: TenantEntityStatus | None = None
    audit_reason: str | None = Field(default=None, max_length=500)

    def changes(self) -> dict[str, object]:
        # 仅可空列允许显式传 null 清空，未提交的字段保持不变。
        return {
            key: value
            for key, value in self.model_dump(exclude_unset=True, exclude={"audit_reason"}).items()
            if value is not None or key in {"domain", "quotas"}
        }

    @model_validator(mode="after")
    def validate_update(self) -> Self:
        if not self.changes():
            raise PydanticCustomError("no_changes", "NO_CHANGES")
        if self.audit_reason is not None:
            self.audit_reason = self.audit_reason.strip()
        if self.status not in (None, "active") and not self.audit_reason:
            raise PydanticCustomError("audit_reason_required", "AUDIT_REASON_REQUIRED")
        return self


class OrganizationUpdate(TenantEntityUpdate):
    domain: OrganizationDomain | None = None


class SlugAvailability(BaseModel):
    scope: Literal["organization", "team", "project"]
    slug: str
    normalized_slug: str
    available: bool
    reason: Literal["INVALID", "TAKEN"] | None = None
