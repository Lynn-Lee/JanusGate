"""#t76 CAS 设置与票据交换。响应不含票据明文以外的一次性前端 ticket。"""

from pydantic import BaseModel, Field


class CasSettingsResponse(BaseModel):
    enabled: bool = False
    display_name: str = ""
    server_url: str = ""
    callback_url: str = ""


class CasSettingsUpdate(BaseModel):
    enabled: bool = False
    display_name: str = Field(default="", max_length=100)
    server_url: str = Field(default="", max_length=512)


class CasLoginOptionResponse(BaseModel):
    enabled: bool = False
    display_name: str = ""


class CasExchangeRequest(BaseModel):
    ticket: str = Field(min_length=8, max_length=255)
