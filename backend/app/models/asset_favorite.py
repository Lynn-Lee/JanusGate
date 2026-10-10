"""当前用户对已授权资产的收藏。

收藏不授予连接或管理权限。资产删除时由数据库级联删除。
授权收回后不清理行，列表查询按当时的 AssetPermission 过滤。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AssetFavorite(Base):
    """租户内某个用户对某台资产的收藏。同一用户与资产只保留一行。"""

    __tablename__ = "asset_favorites"
    __table_args__ = (
        UniqueConstraint("user_id", "asset_id", name="uq_asset_favorites_user_id_asset_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    asset_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey(
            "assets.id",
            ondelete="CASCADE",
            name="fk_asset_favorites_asset_id_assets",
        ),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
