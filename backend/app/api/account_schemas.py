"""Phase 4 account custody API schemas."""
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

# #t68 Design + Product：TTL 默认 900，API 校验 60..3600（非 86400）。
TOKEN_TTL_DEFAULT = 900
TOKEN_TTL_MIN = 60
TOKEN_TTL_MAX = 3600


class VaultCapabilities(BaseModel):
    vault_provider: Literal["local", "http"]
    supports_inline_secret: bool


class AccountCredentialInput(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    credential_source: Literal["inline", "vault_ref"] | None = None
    credential_secret: SecretStr | None = Field(default=None, exclude=True, repr=False)
    secret_id: str | None = Field(default=None, min_length=1, max_length=120)
    password: SecretStr | None = Field(default=None, exclude=True, repr=False)
    private_key: SecretStr | None = Field(default=None, exclude=True, repr=False)
    passphrase: SecretStr | None = Field(default=None, exclude=True, repr=False)
    credential_type: Literal["password", "private_key"] | None = None

    @model_validator(mode="after")
    def validate_credentials(self) -> Self:
        supplied = self.model_fields_set & {"credential_secret", "password", "private_key", "secret_id"}
        if "credential_type" in self.model_fields_set and self.credential_type is None:
            raise ValueError("Credential type must not be null")
        if self.credential_source == "inline" and (not supplied or "secret_id" in supplied):
            raise ValueError("Inline credentials require a password or private key")
        if self.credential_source == "vault_ref" and (
            supplied != {"secret_id"} or "passphrase" in self.model_fields_set
        ):
            raise ValueError("Vault reference requires secret_id only")
        if len(supplied) > 1:
            raise ValueError("Submit one credential only")
        kind = next(iter(supplied), None)
        if kind == "credential_secret":
            kind = self.credential_type or "password"
            if kind == "private_key":
                self.private_key = self.credential_secret
            elif kind == "password":
                self.password = self.credential_secret
            else:
                raise ValueError("Credential type mismatch")
        if self.passphrase is not None and self.private_key is None:
            raise ValueError("Submit one credential only. A passphrase requires a private key.")
        if kind is not None:
            value = getattr(self, kind)
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if not value or not value.strip():
                raise ValueError("Credential must not be empty")
            if kind != "secret_id":
                if self.credential_type not in (None, kind):
                    raise ValueError("Credential type mismatch")
                self.credential_type = "private_key" if kind == "private_key" else "password"
        return self


class AccountCreate(AccountCredentialInput):
    asset_id: int
    username: str = Field(min_length=1, max_length=100)
    protocol: str = Field(default="ssh", min_length=1, max_length=32)
    domain: str | None = Field(default=None, max_length=120)
    organization_id: str | None = Field(default=None, min_length=1, max_length=64)
    team_id: str | None = Field(default=None, min_length=1, max_length=64)
    project_id: str | None = Field(default=None, min_length=1, max_length=64)
    status: str = Field(default="active", min_length=1, max_length=20)
    rotation_policy: str = Field(default="manual", min_length=1, max_length=40)
    use_token_request: bool = False
    token_ttl_seconds: int = Field(default=TOKEN_TTL_DEFAULT, ge=TOKEN_TTL_MIN, le=TOKEN_TTL_MAX)
    template_id: int | None = None

    @model_validator(mode="after")
    def require_credential(self) -> Self:
        if self.secret_id is None and self.password is None and self.private_key is None:
            raise ValueError("Provide secret_id, credential_secret, password or private_key")
        return self


class AccountUpdate(AccountCredentialInput):
    status: str | None = Field(default=None, min_length=1, max_length=20)
    rotation_policy: str | None = Field(default=None, min_length=1, max_length=40)
    organization_id: str | None = Field(default=None, min_length=1, max_length=64)
    team_id: str | None = Field(default=None, min_length=1, max_length=64)
    project_id: str | None = Field(default=None, min_length=1, max_length=64)
    use_token_request: bool | None = None
    token_ttl_seconds: int | None = Field(default=None, ge=TOKEN_TTL_MIN, le=TOKEN_TTL_MAX)
    template_id: int | None = None
    username: str | None = Field(default=None, min_length=1, max_length=100)
    domain: str | None = Field(default=None, max_length=120)


class AccountResponse(BaseModel):
    id: int
    tenant_id: str
    asset_id: int
    username: str
    protocol: str
    domain: str | None = None
    secret_id: str
    organization_id: str | None
    team_id: str | None
    project_id: str | None
    status: str
    rotation_policy: str
    use_token_request: bool = False
    token_ttl_seconds: int = TOKEN_TTL_DEFAULT
    template_id: int | None = None
    verify_status: str = "unverified"
    last_verify_message_id: str | None = None
    last_gateway_verify_message_id: str | None = None
    credential_type: str | None = None
    gateway_verify_status: str = "unverified"


class AccountListResponse(BaseModel):
    items: list[AccountResponse]
    total: int


class CredentialRotationCreate(BaseModel):
    reason: str = Field(min_length=1, max_length=240, pattern=r"\S")
    scheduled_at: datetime | None = None


class CredentialRotationResponse(BaseModel):
    id: int
    tenant_id: str
    account_id: int
    status: str
    reason: str | None
    requested_by: str
    scheduled_at: datetime | None


class CredentialRotationListResponse(BaseModel):
    items: list[CredentialRotationResponse]
    total: int


class AccountVerifyJobResponse(BaseModel):
    job_id: str
    job_type: str
    status: str
    account_id: int
    verify_status: str


class AccountPushJobResponse(BaseModel):
    job_id: str
    job_type: str
    status: str
    account_id: int


class AccountGatewayVerifyJobResponse(BaseModel):
    job_id: str
    job_type: str
    status: str
    account_id: int
    gateway_verify_status: str


class AccountBackupJobResponse(BaseModel):
    job_id: str
    job_type: str
    status: str
    account_id: int


class AccountBackupResponse(BaseModel):
    """备份清单只暴露 Vault 引用，不暴露 nonce 或 ciphertext。"""

    id: int
    account_id: int
    message_id: str
    secret_id: str
    created_at: datetime


class AccountBackupListResponse(BaseModel):
    items: list[AccountBackupResponse]
    total: int


class AccountBackupRestoreResponse(BaseModel):
    """恢复结果只暴露新的 Vault 引用。"""

    account_id: int
    backup_id: int
    secret_id: str

