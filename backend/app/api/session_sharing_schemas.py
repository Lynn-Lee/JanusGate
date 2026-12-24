"""#t78 会话共享与监控联机 API schemas。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class SessionShareCreate(BaseModel):
    """创建一个绑定同租户观察者的短期分享邀请。"""

    participant_user_id: int = Field(gt=0)
    expires_in_seconds: int = Field(default=300, ge=60, le=3600)


class SessionShareResponse(BaseModel):
    share_id: str
    session_id: str
    participant_user_id: str
    status: str
    expires_at: datetime
    created_at: datetime
    share_token: str | None = None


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


class SessionJoinListResponse(BaseModel):
    items: list[SessionJoinResponse]
    total: int
