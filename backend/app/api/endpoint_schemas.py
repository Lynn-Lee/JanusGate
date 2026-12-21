"""#t78 Endpoint / EndpointRule API schemas。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class EndpointCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    connector_id: int = Field(gt=0)
    protocol: str = Field(default="", max_length=32)


class EndpointResponse(BaseModel):
    id: str
    name: str
    connector_id: int
    protocol: str
    status: str
    created_at: datetime | None


class EndpointListResponse(BaseModel):
    items: list[EndpointResponse]
    total: int


class EndpointRuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    endpoint_id: str = Field(min_length=1, max_length=64)
    priority: int = Field(default=100, ge=1, le=1000)
    protocol: str = Field(default="", max_length=32)
    asset_ids: list[int] = Field(default_factory=list, max_length=200)
    zone_ids: list[int] = Field(default_factory=list, max_length=100)
    enabled: bool = True


class EndpointRuleResponse(BaseModel):
    id: str
    name: str
    endpoint_id: str
    priority: int
    protocol: str
    asset_ids: list[int]
    zone_ids: list[int]
    enabled: bool
    created_at: datetime | None


class EndpointRuleListResponse(BaseModel):
    items: list[EndpointRuleResponse]
    total: int


class EndpointUpdate(BaseModel, extra="forbid"):
    name: str | None = None
    connector_id: int | None = None
    protocol: str | None = None


class EndpointRuleUpdate(BaseModel, extra="forbid"):
    name: str | None = None
    endpoint_id: str | None = None
    priority: int | None = None
    protocol: str | None = None
    asset_ids: list[int] | None = None
    zone_ids: list[int] | None = None
    enabled: bool | None = None
