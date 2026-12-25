"""#t78 会话共享与监控联机 API schemas。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

SharePermission = Literal["readonly", "interactive"]


class SessionShareCreate(BaseModel):
    """创建一个绑定同租户观察者的短期分享邀请。"""

    participant_user_id: int = Field(gt=0)
    expires_in_seconds: int = Field(default=300, ge=60, le=3600)
    permission: SharePermission = "readonly"


class SessionShareResponse(BaseModel):
    share_id: str
    session_id: str
    participant_user_id: str
    status: str
    expires_at: datetime
    created_at: datetime
    share_token: str | None = None
    permission: SharePermission = "readonly"
    participant_username: str = ""


class SessionShareListResponse(BaseModel):
    items: list[SessionShareResponse]
    total: int


class SessionShareJoinRequest(BaseModel):
    share_token: str = Field(min_length=1, max_length=512)


class SessionJoinResponse(BaseModel):
    join_id: str
    share_id: str
    session_id: str
    participant_user_id: str
    status: str
    joined_at: datetime
    left_at: datetime | None = None


class SessionJoinIssued(SessionJoinResponse):
    ws_ticket: str
    permission: SharePermission = "readonly"
    owner_username: str = ""
    protocol: str = ""


class SessionShareCapability(BaseModel):
    """图形会话不支持实时扇出时返回降级原因，供界面展示说明。"""

    protocol: str
    live_observation: bool
    interactive: bool
    fallback: str | None = None


class SessionJoinListResponse(BaseModel):
    items: list[SessionJoinResponse]
    total: int
