"""Avatar サービス: 2.5D レイヤードアバター資産の読み取り専用配信と描画設定管理。

- 資産ディレクトリはリポジトリ外 / `runtime/` 配下のみを想定（Git 追跡対象外）。
- 資産配信は厳格な Read-Only Path Jail（直下ファイルのみ・拡張子ホワイトリスト）。
- 標準ライブラリのみで実装。レスポンスに OS の絶対パスは含めない。
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

__all__ = [
    "AvatarAssetSecurityError",
    "ALLOWED_ASSET_EXTENSIONS",
    "VALID_RENDER_MODES",
    "VALID_OUTFITS",
    "VALID_CHROMA_BGS",
    "DEFAULT_AVATAR_RIG",
    "resolve_avatar_assets_dir",
    "AvatarConfig",
    "AvatarService",
]


class AvatarAssetSecurityError(PermissionError):
    """資産要求がパスジェイル（ファイル名検証・拡張子・シンボリックリンク脱出）に違反した。"""


ALLOWED_ASSET_EXTENSIONS = frozenset({".png", ".webp", ".jpg", ".jpeg", ".json", ".vrm"})
VALID_RENDER_MODES = ("auto", "layered_25d", "procedural_2d")
VALID_OUTFITS = ("maid", "hoodie", "yukata", "navy_dress", "fantasy", "bikini")
VALID_CHROMA_BGS = ("transparent", "dark", "green", "blue")

_RIG_FILENAME = "avatar_rig.json"
_LOCAL_CONFIG_FILENAME = "avatar.local.json"
_MAX_ASSET_BYTES = 64 * 1024 * 1024
_MAX_RIG_BYTES = 1024 * 1024
_MAX_DETECTED_GAMES = 8
_CATALOG_TTL_SEC = 5.0

_CONTENT_TYPES = {
    ".png": "image/png",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".json": "application/json",
    ".vrm": "model/gltf-binary",
}

DEFAULT_AVATAR_RIG: dict[str, Any] = {
    "canvas_width": 1664,
    "canvas_height": 2496,
    "pivots": {
        "neck": [832, 539],
        "foot": [832, 2346],
        "side_hair_l": [706, 405],
        "side_hair_r": [938, 405],
        "back_hair": [832, 460],
        "mouth": [831, 486],
        "iris_l": [769, 400],
        "iris_r": [891, 399],
        "blush_l": [752, 444],
        "blush_r": [910, 444],
        "sweat": [936, 336],
        "anger": [930, 314],
        "gloom": [832, 345],
    },
    "physics": {
        "side_l": {"k": 44.0, "c": 5.2, "inertia": 0.018, "clamp_rad": 0.22,
                   "wind_amp": 0.055, "wind_freq": 1.45, "phase": 0.0},
        "side_r": {"k": 39.5, "c": 4.9, "inertia": 0.018, "clamp_rad": 0.22,
                   "wind_amp": 0.055, "wind_freq": 1.45, "phase": 0.55},
        "back": {"k": 26.0, "c": 4.5, "inertia": 0.014, "clamp_rad": 0.15,
                 "wind_amp": 0.025, "wind_freq": 1.15, "phase": 0.0},
    },
    "layers": {
        "back_hair": "01_back_hair.png",
        "body_camisole": "02a_body_camisole_neck.png",
        "body_minimal": "02a_body_minimal_neck.png",
        "body_bikini": "02a_body_bikini_neck.png",
        "head_face": "02b_head_face.png",
        "sclera": "03a_sclera.png",
        "iris": "03b_iris.png",
        "lashes_open": "04_eyelashes_open.png",
        "lashes_closed": "04_eyelashes_closed.png",
        "eyebrows": "05_eyebrows.png",
        "mouth_smile": "06_mouth_smile.png",
        "mouth_open": "06_mouth_open.png",
        "mouth_i": "06_mouth_i.png",
        "mouth_u": "06_mouth_u.png",
        "mouth_e": "06_mouth_e.png",
        "mouth_o": "06_mouth_o.png",
        "bangs": "07a_bangs.png",
        "side_hair_l": "07b_side_hair_L.png",
        "side_hair_r": "07b_side_hair_R.png",
        "headdress": "08_headdress.png",
        "choker": "09_choker.png",
        "outfit_maid": "outfit_01_maid.png",
        "outfit_hoodie": "outfit_02_hoodie.png",
        "outfit_yukata": "outfit_03_yukata.png",
        "outfit_navy": "outfit_04_navy_dress.png",
        "outfit_fantasy": "outfit_05_fantasy.png",
    },
    "outfits": {
        "maid": {
            "label": "Maid",
            "body_key": "body_minimal",
            "overlay_key": "outfit_maid",
            "default_headdress": True,
            "default_choker": True,
        },
        "hoodie": {
            "label": "Hoodie",
            "body_key": "body_minimal",
            "overlay_key": "outfit_hoodie",
            "default_headdress": False,
            "default_choker": False,
        },
        "yukata": {
            "label": "Yukata",
            "body_key": "body_minimal",
            "overlay_key": "outfit_yukata",
            "default_headdress": False,
            "default_choker": False,
        },
        "navy_dress": {
            "label": "Navy Dress",
            "body_key": "body_minimal",
            "overlay_key": "outfit_navy",
            "default_headdress": False,
            "default_choker": False,
        },
        "fantasy": {
            "label": "Fantasy",
            "body_key": "body_minimal",
            "overlay_key": "outfit_fantasy",
            "default_headdress": False,
            "default_choker": False,
        },
        "bikini": {
            "label": "Swimwear",
            "body_key": "body_bikini",
            "overlay_key": None,
            "default_headdress": False,
            "default_choker": False,
        },
    },
}


def _deep_merge(base: dict[str, Any], patch: dict[str, Any], _depth: int = 0) -> dict[str, Any]:
    """`patch` を `base` へ再帰マージして返す（`base` は破壊的に更新、深さ上限付き）。"""
    if _depth > 12:
        return base
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value, _depth + 1)
        else:
            base[key] = copy.deepcopy(value)
    return base


def _is_within(child: Path, root: Path) -> bool:
    try:
        child.relative_to(root)
        return True
    except ValueError:
        return False


def _existing_dir(candidate: Path | str | None) -> Path | None:
    if candidate is None:
        return None
    text = str(candidate).strip()
    if not text:
        return None
    try:
        path = Path(text).expanduser().resolve()
        return path if path.is_dir() else None
    except (OSError, RuntimeError, ValueError):
        return None


def resolve_avatar_assets_dir(config_dir: Path | str | None, runtime_dir: Path) -> Path | None:
    """アバター資産ディレクトリを優先順位で解決する。

    優先順位: (1) 引数 `config_dir` → (2) 環境変数 `REVERIE_AVATAR_ASSETS_DIR`
    → (3) `runtime_dir/avatar.local.json` の `assets_dir` → (4) `runtime_dir/avatars/layers`。
    存在するディレクトリが見つからなければ `None`。
    """
    found = _existing_dir(config_dir)
    if found is not None:
        return found

    found = _existing_dir(os.environ.get("REVERIE_AVATAR_ASSETS_DIR"))
    if found is not None:
        return found

    runtime = Path(runtime_dir)
    local_cfg = runtime / _LOCAL_CONFIG_FILENAME
    try:
        if local_cfg.is_file() and local_cfg.stat().st_size <= _MAX_RIG_BYTES:
            data = json.loads(local_cfg.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("assets_dir"), str):
                found = _existing_dir(data["assets_dir"])
                if found is not None:
                    return found
    except (OSError, ValueError):
        pass

    return _existing_dir(runtime / "avatars" / "layers")


@dataclass
class AvatarConfig:
    """アバター描画設定。"""

    render_mode: str = "auto"
    outfit: str = "maid"
    headdress: bool = True
    choker: bool = True
    auto_power_save_in_game: bool = True
    obs_chroma_bg: str = "dark"

    def to_dict(self) -> dict[str, Any]:
        return {
            "render_mode": self.render_mode,
            "outfit": self.outfit,
            "headdress": self.headdress,
            "choker": self.choker,
            "auto_power_save_in_game": self.auto_power_save_in_game,
            "obs_chroma_bg": self.obs_chroma_bg,
        }


_CONFIG_FIELD_NAMES = frozenset(f.name for f in fields(AvatarConfig))
_BOOL_FIELDS = ("headdress", "choker", "auto_power_save_in_game")
_ENUM_FIELDS = {
    "render_mode": VALID_RENDER_MODES,
    "outfit": VALID_OUTFITS,
    "obs_chroma_bg": VALID_CHROMA_BGS,
}


def _validate_config_patch(patch: Any) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("patch must be a dict")
    for key, value in patch.items():
        if key not in _CONFIG_FIELD_NAMES:
            raise ValueError(f"unknown avatar config key: {key!r}")
        if key in _BOOL_FIELDS:
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be a bool")
        else:
            allowed = _ENUM_FIELDS[key]
            if not isinstance(value, str) or value not in allowed:
                raise ValueError(f"{key} must be one of {list(allowed)}")
    return patch


_WINDOWS_RESERVED_STEMS = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)
_INVALID_FILENAME_CHARS = frozenset('<>"|?*')


def _validate_filename(filename: Any) -> str:
    if not isinstance(filename, str) or not filename:
        raise AvatarAssetSecurityError("empty or invalid filename")
    if "\x00" in filename:
        raise AvatarAssetSecurityError("NUL byte in filename")
    if any(ord(ch) < 0x20 or ch in _INVALID_FILENAME_CHARS for ch in filename):
        raise AvatarAssetSecurityError("control or invalid character in filename")
    if "/" in filename or "\\" in filename:
        raise AvatarAssetSecurityError("path separator in filename")
    if ".." in filename:
        raise AvatarAssetSecurityError("parent reference in filename")
    if ":" in filename:
        raise AvatarAssetSecurityError("colon in filename")
    if filename.startswith("."):
        raise AvatarAssetSecurityError("hidden file not allowed")
    if filename.endswith((".", " ")):
        raise AvatarAssetSecurityError("trailing dot/space not allowed")
    if Path(filename).name != filename:
        raise AvatarAssetSecurityError("filename must be a bare name")
    stem_l = Path(filename).stem.lower()
    if stem_l in _WINDOWS_RESERVED_STEMS:
        raise AvatarAssetSecurityError("reserved device filename not allowed")
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_ASSET_EXTENSIONS:
        raise AvatarAssetSecurityError("extension not allowed")
    if suffix == ".json" and filename.lower() != _RIG_FILENAME:
        raise AvatarAssetSecurityError("only avatar_rig.json is allowed for JSON assets")
    return filename


class AvatarService:
    """アバター資産カタログ・設定・省電力判定を扱うスレッドセーフなサービス。"""

    def __init__(
        self,
        runtime_dir: Path,
        assets_dir: Path | str | None = None,
        config: AvatarConfig | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._runtime_dir = Path(runtime_dir)
        self._assets_dir: Path | None = resolve_avatar_assets_dir(assets_dir, self._runtime_dir)
        self._config = config if config is not None else AvatarConfig()
        self._rig: dict[str, Any] = copy.deepcopy(DEFAULT_AVATAR_RIG)
        self._files: set[str] = set()
        self._layered_available = False
        self._vrm_available = False
        self._available_layers: list[str] = []
        self._available_outfits: list[str] = []
        self._catalog_ts = 0.0
        self.refresh_catalog()

    # ------------------------------------------------------------------ catalog
    def _scan_files(self, root: Path) -> set[str]:
        files: set[str] = set()
        try:
            entries = list(root.iterdir())
        except OSError:
            return files
        for entry in entries:
            name = entry.name
            if name.startswith("."):
                continue
            if entry.suffix.lower() not in ALLOWED_ASSET_EXTENSIONS:
                continue
            try:
                if not _is_within(entry.resolve(), root):
                    continue
                if not entry.is_file():
                    continue
            except (OSError, RuntimeError):
                continue
            files.add(name)
        return files

    def _load_rig_override(self, root: Path, files: set[str]) -> dict[str, Any] | None:
        if _RIG_FILENAME not in files:
            return None
        try:
            path = root / _RIG_FILENAME
            if path.stat().st_size > _MAX_RIG_BYTES:
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def refresh_catalog(self) -> dict[str, Any]:
        """資産ディレクトリ直下を再スキャンしてカタログを更新し、要約を返す。"""
        with self._lock:
            rig = copy.deepcopy(DEFAULT_AVATAR_RIG)
            files: set[str] = set()
            root = self._assets_dir
            if root is not None:
                files = self._scan_files(root)
                override = self._load_rig_override(root, files)
                if override is not None:
                    _deep_merge(rig, override)

            layers = rig.get("layers") if isinstance(rig.get("layers"), dict) else {}
            outfits = rig.get("outfits") if isinstance(rig.get("outfits"), dict) else {}

            def has_layer(key: Any) -> bool:
                fname = layers.get(key) if isinstance(key, str) else None
                return isinstance(fname, str) and fname in files

            available_layers = sorted(str(layers[k]) for k in layers if has_layer(k))
            available_outfits: list[str] = []
            for name in VALID_OUTFITS:
                spec = outfits.get(name)
                if not isinstance(spec, dict) or not has_layer(spec.get("body_key")):
                    continue
                overlay = spec.get("overlay_key")
                if overlay is not None and not has_layer(overlay):
                    continue
                available_outfits.append(name)

            self._rig = rig
            self._files = files
            self._layered_available = has_layer("head_face")
            self._vrm_available = any(f.lower().endswith(".vrm") for f in files)
            self._available_layers = available_layers
            self._available_outfits = available_outfits
            self._catalog_ts = time.monotonic()
            return {
                "assets_configured": root is not None,
                "layered_25d_available": self._layered_available,
                "vrm_available": self._vrm_available,
                "available_layers": list(available_layers),
                "available_outfits": list(available_outfits),
                "file_count": len(files),
            }

    # ------------------------------------------------------------------ assets
    def resolve_asset_bytes(self, filename: str) -> tuple[bytes, str]:
        """厳格な Read-Only Path Jail（カタログ照合・8.3 遮断・単一 open fstat）で資産を読み出す。"""
        import stat as stat_mod

        name = _validate_filename(filename)
        with self._lock:
            root = self._assets_dir
            known = {f.casefold(): f for f in self._files}
        if root is None:
            raise FileNotFoundError("avatar assets are not configured")
        canonical_name = known.get(name.casefold())
        if canonical_name is None:
            self.refresh_catalog()
            with self._lock:
                canonical_name = {f.casefold(): f for f in self._files}.get(name.casefold())
        if canonical_name is None:
            raise FileNotFoundError("asset not found")
        try:
            root_resolved = root.resolve()
            target = (root / canonical_name).resolve()
        except (OSError, RuntimeError) as exc:
            raise FileNotFoundError("asset not found") from exc
        if not _is_within(target, root_resolved) or target.parent != root_resolved:
            raise AvatarAssetSecurityError("asset escapes assets root")
        if target.name.casefold() != canonical_name.casefold():
            raise AvatarAssetSecurityError("resolved asset filename mismatch")
        try:
            with target.open("rb") as fh:
                st = os.fstat(fh.fileno())
                if not stat_mod.S_ISREG(st.st_mode):
                    raise FileNotFoundError("asset is not a regular file")
                if st.st_size > _MAX_ASSET_BYTES:
                    raise AvatarAssetSecurityError("asset too large")
                data = fh.read(_MAX_ASSET_BYTES + 1)
                if len(data) > _MAX_ASSET_BYTES:
                    raise AvatarAssetSecurityError("asset too large")
        except (FileNotFoundError, AvatarAssetSecurityError):
            raise
        except OSError as exc:
            raise FileNotFoundError("asset not readable") from exc
        return data, _CONTENT_TYPES[Path(canonical_name).suffix.lower()]

    # ------------------------------------------------------------------ config
    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        """設定を検証してから原子的に適用する。不正なら `ValueError`。"""
        _validate_config_patch(patch)
        with self._lock:
            new_cfg = AvatarConfig(**self._config.to_dict())
            for key, value in patch.items():
                setattr(new_cfg, key, value)
            if "outfit" in patch and patch["outfit"] != self._config.outfit:
                spec = self._rig.get("outfits", {}).get(new_cfg.outfit) or {}
                defaults = DEFAULT_AVATAR_RIG["outfits"][new_cfg.outfit]
                if "headdress" not in patch:
                    new_cfg.headdress = bool(spec.get("default_headdress", defaults["default_headdress"]))
                if "choker" not in patch:
                    new_cfg.choker = bool(spec.get("default_choker", defaults["default_choker"]))
            self._config = new_cfg
            return new_cfg.to_dict()

    # ------------------------------------------------------------------ power
    def compute_effective_power_state(
        self,
        focus_state: str,
        engram_status: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """ゲーム中・没入ロック中の省電力（軽量描画）状態を算出する。"""
        games: list[str] = []
        if isinstance(engram_status, dict):
            auto_game = engram_status.get("auto_game")
            raw = auto_game.get("detected_games") if isinstance(auto_game, dict) else None
            if isinstance(raw, (list, tuple)):
                games = [str(g)[:128] for g in raw if g][:_MAX_DETECTED_GAMES]

        with self._lock:
            enabled = self._config.auto_power_save_in_game

        immersive = focus_state == "IMMERSIVE_LOCK"
        active = bool(enabled and (immersive or games))
        if not enabled:
            reason = "disabled"
        elif immersive:
            reason = "immersive_lock"
        elif games:
            reason = "game_detected"
        else:
            reason = "normal"
        return {
            "power_saver_active": active,
            "target_fps": 12 if active else 60,
            "physics_simplified": active,
            "idle_static": active,
            "reason": reason,
            "detected_games": games,
        }

    # ------------------------------------------------------------------ state
    def get_state(
        self,
        focus_state: str = "MICRO_PAUSE",
        engram_status: dict[str, Any] | None = None,
        hotkeys: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """HUD / API 向けの現在状態を返す（OS の絶対パスは含めない）。"""
        with self._lock:
            if time.monotonic() - self._catalog_ts > _CATALOG_TTL_SEC:
                self.refresh_catalog()
            cfg = self._config.to_dict()
            if cfg["render_mode"] == "auto":
                mode = "layered_25d" if self._layered_available else "procedural_2d"
            elif cfg["render_mode"] == "layered_25d" and not self._layered_available:
                mode = "procedural_2d"
            else:
                mode = cfg["render_mode"]
            power = self.compute_effective_power_state(focus_state, engram_status)
            return {
                "status": "ok",
                "mode": mode,
                "layered_25d_available": self._layered_available,
                "vrm_available": self._vrm_available,
                "assets_configured": self._assets_dir is not None,
                "available_layers": list(self._available_layers),
                "available_outfits": list(self._available_outfits),
                "config": cfg,
                "rig": copy.deepcopy(self._rig),
                "power_state": power,
                "power_saver_active": power["power_saver_active"],
                "hotkeys": copy.deepcopy(hotkeys) if isinstance(hotkeys, dict) else {},
            }
