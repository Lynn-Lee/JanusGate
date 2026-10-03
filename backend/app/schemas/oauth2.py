"""通用 OAuth2 设置与登录 schemas。"""
from pydantic import BaseModel, ConfigDict, Field


class OAuth2SettingsResponse(BaseModel):
    enabled: bool = False
    display_name: str = ""
    authorization_endpoint: str = ""
    token_endpoint: str = ""
    userinfo_endpoint: str = ""
    client_id: str = ""
    client_secret_configured: bool = False
    scopes: str = "openid profile email"
    callback_url: str = ""


class OAuth2SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    display_name: str = Field(default="", max_length=100)
    authorization_endpoint: str = Field(default="", max_length=512)
    token_endpoint: str = Field(default="", max_length=512)
    userinfo_endpoint: str = Field(default="", max_length=512)
    client_id: str = Field(default="", max_length=255)
    client_secret: str | None = Field(default=None, max_length=1024)
    scopes: str = Field(default="openid profile email", max_length=255)


class OAuth2LoginOptionResponse(BaseModel):
    enabled: bool = False
    display_name: str = ""


class OAuth2ExchangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket: str = Field(min_length=1, max_length=128)
