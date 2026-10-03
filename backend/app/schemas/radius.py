"""#t76 RADIUS 设置契约。响应不包含共享密钥。"""

from pydantic import BaseModel, Field


class RadiusSettingsResponse(BaseModel):
    enabled: bool = False
    host: str = ""
    port: int = 1812
    timeout_seconds: int = 5
    nas_identifier: str = "janusgate"
    secret_configured: bool = False


class RadiusSettingsUpdate(BaseModel):
    enabled: bool = False
    host: str = Field(default="", max_length=255)
    port: int = Field(default=1812, ge=1, le=65535)
    timeout_seconds: int = Field(default=5, ge=1, le=30)
    nas_identifier: str = Field(default="janusgate", max_length=64)
    shared_secret: str | None = Field(default=None, max_length=128)
