"""认证相关 Pydantic schemas。"""
from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    tenant_id: str = Field(default="default", min_length=1, max_length=64, pattern=r"^\S+$")
    username: str = Field(min_length=1, max_length=30)
    password: str = Field(min_length=1)


class RefreshTokenRequest(BaseModel):
    """浏览器可省略 body（凭据走 HttpOnly cookie）；API 客户端仍传 refresh_token。"""

    refresh_token: str | None = Field(default=None, min_length=1)


class TokenResponse(BaseModel):
    access_token: str = ""
    refresh_token: str = ""
    token_type: str = "Bearer"
    requires_2fa: bool = False
    two_fa_token: str = ""
    mfa_method: str = ""


class TwoFASetupResponse(BaseModel):
    secret: str
    provisioning_uri: str


class TwoFAVerifyRequest(BaseModel):
    totp_code: str = Field(min_length=6, max_length=6)


class Login2FARequest(BaseModel):
    two_fa_token: str
    totp_code: str = Field(min_length=6, max_length=6)


class EmailMfaCodeRequest(BaseModel):
    code: str = Field(min_length=6, max_length=6)


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str = Field(min_length=8)


class CreateApiKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class ApiKeyResponse(BaseModel):
    key_id: str
    secret: str
    name: str
    created_at: str


class ApiKeyListResponse(BaseModel):
    id: int
    key_id: str
    name: str
    is_active: bool
    last_used_at: str | None
    created_at: str


class UserMeOrganization(BaseModel):
    """E-5d：/auth/me 返回的可访问组织条目，与 accessible 响应组织字段一致。"""

    id: str
    name: str
    status: str


class UserMeResponse(BaseModel):
    id: int
    tenant_id: str
    username: str
    display_name: str
    email: str
    is_superuser: bool
    totp_enabled: bool
    email_mfa_enabled: bool = False
    sms_mfa_enabled: bool = False
    permissions: list[str] = Field(default_factory=list)
    menu_permissions: list[str] = Field(default_factory=list)
    timezone: str = "Asia/Singapore"
    # 用户来源：local / ldap（#t76-A 首登自动开户为 ldap）。
    auth_type: str = "local"
    # 终端与回放水印的租户级有效值（D8=A 默认开启）。
    watermark_enabled: bool = True
    # E-5d：当前有效激活组织（null 表示无激活组织）与可访问组织列表（稳定排序）。
    active_organization_id: str | None = None
    organizations: list[UserMeOrganization] = Field(default_factory=list)


class UserDirectoryItem(BaseModel):
    id: int
    username: str
    display_name: str = ""
    auth_type: str = "local"


class UserDirectoryListResponse(BaseModel):
    items: list[UserDirectoryItem]
    total: int
    limit: int
    offset: int
