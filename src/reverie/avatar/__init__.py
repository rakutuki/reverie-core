"""reverie.avatar: アバター資産配信・描画設定・省電力判定。"""

from .avatar_service import (
    ALLOWED_ASSET_EXTENSIONS,
    DEFAULT_AVATAR_RIG,
    VALID_CHROMA_BGS,
    VALID_OUTFITS,
    VALID_RENDER_MODES,
    AvatarAssetSecurityError,
    AvatarConfig,
    AvatarService,
    resolve_avatar_assets_dir,
)

__all__ = [
    "ALLOWED_ASSET_EXTENSIONS",
    "DEFAULT_AVATAR_RIG",
    "VALID_CHROMA_BGS",
    "VALID_OUTFITS",
    "VALID_RENDER_MODES",
    "AvatarAssetSecurityError",
    "AvatarConfig",
    "AvatarService",
    "resolve_avatar_assets_dir",
]
