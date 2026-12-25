"""资产相关 Pydantic schemas。"""
from typing import Literal

from pydantic import BaseModel, Field

AssetTypeLiteral = Literal[
    "host",
    "database",
    "device",
    "web",
    "cloud",
    "custom",
    "directory_service",
    "gpt",
]


class PlatformUpdate(BaseModel, extra="forbid"):
    name: str | None = Field(None, min_length=1, max_length=50, pattern=r"\S")
    category: str | None = Field(None, min_length=1, max_length=20)
    protocols: str | None = None
    is_active: bool | None = None


class PlatformCreate(BaseModel):
    name: str = Field(min_length=1, max_length=50, pattern=r"\S")
    category: str = Field("host", min_length=1, max_length=20)
    is_active: bool = True
    asset_type: AssetTypeLiteral = "host"
    protocols: str


class PlatformResponse(BaseModel):
    id: int
    name: str
    category: str
    asset_type: str
    protocols: str
    is_active: bool


class AssetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    address: str = Field(min_length=1, max_length=200)
    platform_id: int
    asset_type: AssetTypeLiteral = "host"
    port: int = Field(22, ge=1, le=65535)
    username: str = Field("", max_length=100)
    description: str = Field("", max_length=500)
    namespace: str = Field(default="", max_length=253)
    server_ca: str = ""
    zone_id: int | None = None


ClipboardPolicy = Literal["bidirectional", "copy_only", "paste_only", "disabled"]
RdpTlsMode = Literal["strict", "pinned", "insecure"]
RDP_FINGERPRINT_PATTERN = r"^$|^SHA256:([0-9A-Fa-f]{2}:?){31}[0-9A-Fa-f]{2}$"


class AssetUpdate(BaseModel):
    clipboard_policy: ClipboardPolicy | None = None
    rdp_tls_mode: RdpTlsMode | None = None
    rdp_cert_fingerprint: str | None = Field(default=None, pattern=RDP_FINGERPRINT_PATTERN)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    address: str | None = Field(default=None, min_length=1, max_length=200)
    port: int | None = Field(None, ge=1, le=65535)
    username: str | None = Field(None, max_length=100)
    description: str | None = Field(None, max_length=500)
    namespace: str | None = Field(default=None, max_length=253)
    server_ca: str | None = None
    is_active: bool | None = None
    zone_id: int | None = None


class AssetResponse(BaseModel):
    access_mode: Literal["permanent", "jit_required"] = "jit_required"
    default_account_id: str | None = None
    id: int
    name: str
    address: str
    platform_id: int
    asset_type: str
    port: int
    username: str
    is_active: bool
    description: str
    created_at: str
    namespace: str = ""
    has_server_ca: bool = False
    clipboard_policy: ClipboardPolicy = "bidirectional"
    rdp_tls_mode: RdpTlsMode = "strict"
    rdp_cert_fingerprint: str = ""
    connect_protocols: list[str] = Field(default_factory=list)
    zone_id: int | None = None
    is_favorite: bool = False


class AssetPage(BaseModel):
    items: list[AssetResponse]
    total: int
    offset: int
    limit: int


class AssetFavoriteState(BaseModel):
    is_favorite: bool


class AssetLabel(BaseModel):
    id: int
    name: str
    color: str


class AdminAsset(AssetResponse):
    node_id: str | None
    labels: list[AssetLabel]
    platform: PlatformResponse | None


class AdminAssets(BaseModel):
    items: list[AdminAsset]
    total: int
    limit: int
    offset: int


class ConnectableAccount(BaseModel):
    access_mode: Literal["permanent", "jit_required"] = "jit_required"
    account_id: str
    username: str
    protocol: str
    verify_status: str


class ConnectableAccounts(BaseModel):
    access_mode: Literal["permanent", "jit_required"] = "jit_required"
    default_account_id: str | None = None
    items: list[ConnectableAccount]


class K8sPodResponse(BaseModel):
    name: str
    containers: list[str] = Field(default_factory=list)


class K8sPodListResponse(BaseModel):
    namespace: str
    items: list[K8sPodResponse]
    total: int
