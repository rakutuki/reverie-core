"""Avatar サービス: マルチプロファイル 2.5D/3D VRM アバター資産の読み取り専用配信と描画設定管理。

- 資産ディレクトリはリポジトリ外 / `runtime/` 配下のみを想定（Git 追跡対象外）。
- 資産配信および外部ソース登録は厳格な Read-Only Path Jail（UNC/デバイスパス遮断・
  保護領域拒否・シンボリックリンク/リパースポイント遮断・単一 open fstat 検証）。
- 標準ライブラリのみで実装。公開 API レスポンスに OS ユーザー名や OS 絶対パスは含めない。
"""

from __future__ import annotations

import copy
import getpass
import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import time
from dataclasses import dataclass, field, fields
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
    "resolve_active_profile_assets_dir",
    "AvatarConfig",
    "AvatarService",
]


class AvatarAssetSecurityError(PermissionError):
    """資産要求またはソース登録がパスジェイル（パス検証・保護領域・拡張子・リンク脱出）に違反した。"""


ALLOWED_ASSET_EXTENSIONS = frozenset({".png", ".webp", ".jpg", ".jpeg", ".json", ".vrm", ".glb"})
VALID_RENDER_MODES = ("auto", "layered_25d", "procedural_2d", "vrm_3d")
VALID_OUTFITS = ("maid", "hoodie", "yukata", "navy_dress", "fantasy", "bikini")
VALID_CHROMA_BGS = ("transparent", "dark", "green", "blue")

_RIG_FILENAME = "avatar_rig.json"
_LOCAL_CONFIG_FILENAME = "avatar.local.json"
_VRM_EXTENSIONS = frozenset({".vrm", ".glb"})
_IMAGE_EXTENSIONS = frozenset({".png", ".webp", ".jpg", ".jpeg"})
_GLTF_BINARY_MAGIC = b"glTF"
_MAX_ASSET_BYTES = 64 * 1024 * 1024
_MAX_RIG_BYTES = 1024 * 1024
_MAX_DETECTED_GAMES = 8
_CATALOG_TTL_SEC = 5.0
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)

_PROFILE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_PROFILE_ID_CLEAN_RE = re.compile(r"[^a-z0-9_-]+")
_RESERVED_PROFILE_IDS = frozenset({"auto", "builtin_procedural", "default_local"})
_PERSISTED_CONFIG_KEYS = (
    "active_profile",
    "render_mode",
    "outfit",
    "headdress",
    "choker",
    "vrm_auto_downgrade_in_game",
    "obs_chroma_bg",
    "auto_power_save_in_game",
)

_PROTECTED_DIR_COMPONENTS = frozenset({
    "program files",
    "program files (x86)",
    "programdata",
    "appdata",
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".docker",
})

_CONTENT_TYPES = {
    ".png": "image/png",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".json": "application/json",
    ".vrm": "model/gltf-binary",
    ".glb": "model/gltf-binary",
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


# ------------------------------------------------------------------ helpers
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


def _win_norm(path: str | Path) -> str:
    text = str(path).strip().replace("/", "\\")
    text = os.path.normpath(text)
    if len(text) > 3:
        text = text.rstrip("\\")
    return text.lower()


def _is_same_or_under(path_norm: str, prefix_norm: str) -> bool:
    if not path_norm or not prefix_norm:
        return False
    if path_norm == prefix_norm:
        return True
    sep = "" if prefix_norm.endswith("\\") else "\\"
    return path_norm.startswith(prefix_norm + sep)


def _os_username_set() -> frozenset[str]:
    """現在の OS ユーザー名候補（長さ 3 文字以上）を収集する。"""
    names: set[str] = set()
    for env_key in ("USERNAME", "USER"):
        val = (os.environ.get(env_key) or "").strip()
        if len(val) >= 3:
            names.add(val)
            names.add(val.lower())
    try:
        user = (getpass.getuser() or "").strip()
        if len(user) >= 3:
            names.add(user)
            names.add(user.lower())
    except Exception:
        pass
    return frozenset(names)


def _strip_os_usernames(text: str, usernames: frozenset[str] | None = None) -> str:
    """文字列から OS ユーザー名（大文字小文字不問）を反復除去する。"""
    if not text:
        return ""
    users = usernames if usernames is not None else _os_username_set()
    tokens = sorted({u.lower() for u in users if len(u) >= 3}, key=len, reverse=True)
    if not tokens:
        return text
    pattern = re.compile("|".join(re.escape(u) for u in tokens), flags=re.IGNORECASE)
    out = text
    for _ in range(4):
        nxt = pattern.sub("", out)
        if nxt == out:
            break
        out = nxt
    return out


def _sanitize_label(raw: str, fallback: str = "Custom Avatar") -> str:
    """公開用ラベルからパス記号・制御文字・OS ユーザー名を除去する。"""
    cleaned = str(raw or "")
    cleaned = "".join(ch if ord(ch) >= 0x20 else " " for ch in cleaned)
    cleaned = cleaned.replace("/", " ").replace("\\", " ").replace(":", " ")
    cleaned = _strip_os_usernames(cleaned)
    cleaned = re.sub(r"[_\s-]+", " ", cleaned).strip(" ._-")
    if not cleaned:
        cleaned = fallback
    cleaned = _strip_os_usernames(cleaned).strip(" ._-")
    if not cleaned:
        cleaned = "Avatar"
    return cleaned[:64]


def _normalize_profile_id(
    raw: str,
    *,
    fallback_seed: str,
    existing_ids: set[str],
    allow_existing: str | None = None,
) -> str:
    """PII 非露出かつ `^[a-z0-9][a-z0-9_-]{0,31}$` 準拠の profile_id を生成する。"""
    stripped = _strip_os_usernames(str(raw or ""))
    slug = _PROFILE_ID_CLEAN_RE.sub("_", stripped.lower())
    slug = re.sub(r"_+", "_", slug).strip("_-")
    if slug:
        slug = _strip_os_usernames(slug)
        slug = _PROFILE_ID_CLEAN_RE.sub("_", slug.lower())
        slug = re.sub(r"_+", "_", slug).strip("_-")
    if not slug or not slug[0].isalnum():
        digest = hashlib.sha256(fallback_seed.encode("utf-8", errors="ignore")).hexdigest()[:8]
        slug = f"avatar_{digest}"
    slug = slug[:32].rstrip("_-")
    if not slug or not _PROFILE_ID_RE.fullmatch(slug):
        digest = hashlib.sha256(fallback_seed.encode("utf-8", errors="ignore")).hexdigest()[:8]
        slug = f"avatar_{digest}"
    if slug in _RESERVED_PROFILE_IDS:
        slug = f"custom_{slug}"[:32].rstrip("_-")

    def _conflicts(cand: str) -> bool:
        if cand in _RESERVED_PROFILE_IDS:
            return True
        if allow_existing is not None and cand == allow_existing:
            return False
        return cand in existing_ids

    if not _conflicts(slug):
        return slug

    for idx in range(2, 1000):
        suffix = f"_{idx}"
        base = slug[: 32 - len(suffix)].rstrip("_-")
        if not base or not base[0].isalnum():
            base = "avatar"
        cand = f"{base}{suffix}"
        if not _conflicts(cand) and _PROFILE_ID_RE.fullmatch(cand):
            return cand

    digest = hashlib.sha256(f"{fallback_seed}:{time.monotonic_ns()}".encode("utf-8")).hexdigest()[:10]
    return f"av_{digest}"


def _validate_raw_path_string(path: str | Path) -> str:
    """ファイルシステム到達前に UNC / Windows デバイスパス・制御文字を拒否する。"""
    if not isinstance(path, (str, Path)):
        raise AvatarAssetSecurityError("path must be a string or Path")
    raw_s = str(path)
    if not raw_s or not raw_s.strip():
        raise AvatarAssetSecurityError("empty path is not allowed")
    if "\x00" in raw_s or any(ord(ch) < 0x20 for ch in raw_s):
        raise AvatarAssetSecurityError("control character in path is not allowed")
    stripped = raw_s.strip()
    norm_bs = stripped.replace("/", "\\")
    if norm_bs.startswith("\\\\") or stripped.startswith("//"):
        raise AvatarAssetSecurityError("UNC or Windows device path is not allowed")
    # Windows Alternate Data Streams (`:`) 以外のコロン（ドライブ文字位置 1 のみ許可）を遮断
    colon_idx = stripped.find(":")
    if colon_idx != -1:
        if colon_idx != 1 or not stripped[0].isalpha() or ":" in stripped[2:]:
            raise AvatarAssetSecurityError("invalid colon or alternate data stream in path")
    return stripped


def _assert_no_reparse_ancestors(path: Path) -> None:
    """対象パス自身および親ディレクトリ群にシンボリックリンク・ジャンクションが無いことを検証する。"""
    cur = Path(os.path.abspath(str(path)))
    checked = 0
    while checked < 64:
        checked += 1
        parent = cur.parent
        if parent == cur:
            break
        try:
            st = os.lstat(cur)
        except OSError:
            break
        if (
            cur.is_symlink()
            or stat.S_ISLNK(st.st_mode)
            or bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)
        ):
            raise AvatarAssetSecurityError("symlink or junction in path hierarchy is not allowed")
        cur = parent


def _appdata_root_norms() -> tuple[str, ...]:
    norms: list[str] = []
    seen: set[str] = set()
    for env_key in ("APPDATA", "LOCALAPPDATA"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            n = _win_norm(os.path.abspath(val))
            if n and n not in seen:
                seen.add(n)
                norms.append(n)
    try:
        home = Path.home()
        for rel in (
            Path("AppData"),
            Path("AppData") / "Roaming",
            Path("AppData") / "Local",
            Path("AppData") / "LocalLow",
        ):
            n = _win_norm(os.path.abspath(str(home / rel)))
            if n and n not in seen:
                seen.add(n)
                norms.append(n)
    except Exception:
        pass
    return tuple(norms)


def _assert_not_protected_dir(path_str: str) -> None:
    """Windows システム領域・AppData・認証情報ディレクトリへのアクセスを拒否する。"""
    expanded = os.path.expanduser(path_str)
    abs_path = os.path.abspath(expanded)
    target_norm = _win_norm(abs_path)

    # 1. システム環境変数由来の保護ディレクトリ（Windows / Program Files / ProgramData）
    sys_prefixes: list[str] = [r"c:\windows", r"c:\program files", r"c:\program files (x86)", r"c:\programdata"]
    for env_key in ("SystemRoot", "WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            sys_prefixes.append(_win_norm(os.path.abspath(val)))
    for prefix in sys_prefixes:
        if _is_same_or_under(target_norm, prefix):
            raise AvatarAssetSecurityError("protected system directory is not allowed")

    # 2. 任意ドライブ直下の \Windows も遮断
    parts = [p for p in target_norm.split("\\") if p]
    if len(parts) >= 2 and parts[0].endswith(":") and parts[1] == "windows":
        raise AvatarAssetSecurityError("protected Windows directory is not allowed")

    # 3. TEMP が %LOCALAPPDATA%\Temp のように AppData 配下にある場合、
    #    TEMP の直下サブディレクトリのみ AppData 親プレフィックス判定から除外する
    #    （ただし TEMP 自身や TEMP 配下の .ssh / AppData 等は引き続き厳格に拒否する）。
    temp_norm = ""
    try:
        temp_norm = _win_norm(os.path.abspath(tempfile.gettempdir()))
    except Exception:
        temp_norm = ""
    appdata_norms = _appdata_root_norms()
    strictly_under_appdata_temp = bool(
        temp_norm
        and target_norm != temp_norm
        and target_norm.startswith(temp_norm + "\\")
        and any(temp_norm != ad and _is_same_or_under(temp_norm, ad) for ad in appdata_norms)
    )

    if strictly_under_appdata_temp:
        rel_after_temp = target_norm[len(temp_norm) + 1 :]
        inspect_parts = [p for p in rel_after_temp.split("\\") if p]
    else:
        inspect_parts = parts
        for ad_norm in appdata_norms:
            if _is_same_or_under(target_norm, ad_norm):
                raise AvatarAssetSecurityError("protected AppData directory is not allowed")

    for part in inspect_parts:
        if part in _PROTECTED_DIR_COMPONENTS:
            raise AvatarAssetSecurityError(f"protected directory component is not allowed: {part}")


def _is_reparse_or_symlink(path: Path) -> bool:
    """シンボリックリンク・ジャンクション・Windows リパースポイントを検出する。"""
    try:
        if path.is_symlink():
            return True
        st_l = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st_l.st_mode):
        return True
    if bool(getattr(st_l, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT):
        return True
    return False


def _existing_dir(candidate: Path | str | None) -> Path | None:
    if candidate is None:
        return None
    text = str(candidate).strip()
    if not text:
        return None
    try:
        _validate_raw_path_string(text)
        p = Path(os.path.expanduser(text))
        if _is_reparse_or_symlink(p):
            return None
        path = p.resolve()
        return path if path.is_dir() else None
    except (AvatarAssetSecurityError, OSError, RuntimeError, ValueError):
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
        if local_cfg.is_file() and not _is_reparse_or_symlink(local_cfg) and local_cfg.stat().st_size <= _MAX_RIG_BYTES:
            data = json.loads(local_cfg.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("assets_dir"), str):
                found = _existing_dir(data["assets_dir"])
                if found is not None:
                    return found
    except (OSError, ValueError):
        pass

    return _existing_dir(runtime / "avatars" / "layers")


def resolve_active_profile_assets_dir(
    runtime_dir: Path | str,
    config_dir: Path | str | None = None,
) -> Path | None:
    """現在アクティブなプロファイルの 2.5D レイヤー資産ディレクトリをローカル解決する（HTTP 非露出）。

    登録済み `profiles`・`runtime/avatars/<slug>`・`default_local`・`builtin_procedural` を含めて
    `AvatarService` のプロファイル選択と完全一致する `dir_path`（または 2D/VRM 単体時は `None`）を返す。
    """
    rt = Path(runtime_dir)
    try:
        svc = AvatarService(runtime_dir=rt, assets_dir=config_dir)
        return svc.get_active_assets_dir()
    except Exception:
        return resolve_avatar_assets_dir(config_dir, rt)


@dataclass
class AvatarConfig:
    """アバター描画設定。"""

    render_mode: str = "auto"
    outfit: str = "maid"
    headdress: bool = True
    choker: bool = True
    auto_power_save_in_game: bool = True
    obs_chroma_bg: str = "dark"
    active_profile: str = "auto"
    vrm_auto_downgrade_in_game: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "render_mode": self.render_mode,
            "outfit": self.outfit,
            "headdress": self.headdress,
            "choker": self.choker,
            "auto_power_save_in_game": self.auto_power_save_in_game,
            "obs_chroma_bg": self.obs_chroma_bg,
            "active_profile": self.active_profile,
            "vrm_auto_downgrade_in_game": self.vrm_auto_downgrade_in_game,
        }


_CONFIG_FIELD_NAMES = frozenset(f.name for f in fields(AvatarConfig))
_BOOL_FIELDS = frozenset({"headdress", "choker", "auto_power_save_in_game", "vrm_auto_downgrade_in_game"})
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
        elif key == "active_profile":
            if not isinstance(value, str) or not value:
                raise ValueError("active_profile must be a non-empty string")
            if value != "auto" and not _PROFILE_ID_RE.fullmatch(value):
                raise ValueError("active_profile must be 'auto' or match ^[a-z0-9][a-z0-9_-]{0,31}$")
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


@dataclass
class _AvatarProfile:
    """内部プロファイル表現（ファイルシステムパスは内部専用、公開辞書には含めない）。"""

    profile_id: str
    label: str
    source_kind: str
    dir_path: Path | None = None
    vrm_path: Path | None = None
    vrm_size_bytes: int = 0
    has_layered_25d: bool = False
    has_vrm_3d: bool = False
    files: set[str] = field(default_factory=set)
    rig: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(DEFAULT_AVATAR_RIG))
    available_layers: list[str] = field(default_factory=list)
    available_outfits: list[str] = field(default_factory=list)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "label": self.label,
            "source_kind": self.source_kind,
            "has_layered_25d": self.has_layered_25d,
            "has_vrm_3d": self.has_vrm_3d,
            "vrm_size_bytes": self.vrm_size_bytes,
            "available_outfits": list(self.available_outfits),
        }


class AvatarService:
    """マルチプロファイルのアバター資産カタログ・設定・省電力判定を扱うスレッドセーフなサービス。"""

    def __init__(
        self,
        runtime_dir: Path,
        assets_dir: Path | str | None = None,
        config: AvatarConfig | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._runtime_dir = Path(runtime_dir)
        self._configured_assets_dir: Path | str | None = assets_dir
        self._assets_dir: Path | None = resolve_avatar_assets_dir(assets_dir, self._runtime_dir)
        if config is not None:
            self._config = config
        else:
            self._config = AvatarConfig()
            self._load_persisted_config_locked()
        self._profiles: dict[str, _AvatarProfile] = {}
        self._rig: dict[str, Any] = copy.deepcopy(DEFAULT_AVATAR_RIG)
        self._files: set[str] = set()
        self._layered_available = False
        self._vrm_available = False
        self._available_layers: list[str] = []
        self._available_outfits: list[str] = []
        self._catalog_ts = 0.0
        self.refresh_catalog()

    # ------------------------------------------------------------------ local.json IO
    def _local_config_path(self) -> Path:
        return self._runtime_dir / _LOCAL_CONFIG_FILENAME

    def _read_local_config_locked(self) -> dict[str, Any]:
        cfg_path = self._local_config_path()
        try:
            if not cfg_path.is_file() or _is_reparse_or_symlink(cfg_path):
                return {}
            if cfg_path.stat().st_size > _MAX_RIG_BYTES:
                return {}
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_local_config_locked(self, data: dict[str, Any]) -> None:
        self._runtime_dir.mkdir(parents=True, exist_ok=True)
        target = self._local_config_path()
        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=str(self._runtime_dir),
                prefix=".avatar_local_",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(str(tmp_path), str(target))
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _load_persisted_config_locked(self) -> None:
        data = self._read_local_config_locked()
        if not data:
            return
        for key in _PERSISTED_CONFIG_KEYS:
            if key not in data:
                continue
            try:
                _validate_config_patch({key: data[key]})
                setattr(self._config, key, data[key])
            except ValueError:
                continue

    def _persist_config_locked(self) -> None:
        data = self._read_local_config_locked()
        cfg_dict = self._config.to_dict()
        for key in _PERSISTED_CONFIG_KEYS:
            if key in cfg_dict:
                data[key] = cfg_dict[key]
        self._write_local_config_locked(data)

    # ------------------------------------------------------------------ scanning & validation
    def _scan_files(self, root: Path, *, strict_reject_symlinks: bool = False) -> set[str]:
        files: set[str] = set()
        if _is_reparse_or_symlink(root):
            if strict_reject_symlinks:
                raise AvatarAssetSecurityError("directory is a symlink or reparse point")
            return files
        try:
            root_resolved = root.resolve(strict=True)
            entries = list(root_resolved.iterdir())
        except OSError:
            return files
        for entry in entries:
            name = entry.name
            if name.startswith("."):
                continue
            suffix = entry.suffix.lower()
            if suffix not in ALLOWED_ASSET_EXTENSIONS:
                continue
            if _is_reparse_or_symlink(entry):
                if strict_reject_symlinks and (
                    suffix in _VRM_EXTENSIONS or suffix in _IMAGE_EXTENSIONS or name.lower() == _RIG_FILENAME
                ):
                    raise AvatarAssetSecurityError("contained asset is a symlink or reparse point")
                continue
            try:
                st_l = os.lstat(entry)
                if not stat.S_ISREG(st_l.st_mode):
                    continue
                resolved = entry.resolve(strict=True)
                if not _is_within(resolved, root_resolved) or resolved.parent != root_resolved:
                    if strict_reject_symlinks:
                        raise AvatarAssetSecurityError("contained asset escapes root directory")
                    continue
                if st_l.st_size > _MAX_ASSET_BYTES:
                    if strict_reject_symlinks and (suffix in _VRM_EXTENSIONS or suffix in _IMAGE_EXTENSIONS):
                        raise AvatarAssetSecurityError("contained asset exceeds size limit")
                    continue
            except AvatarAssetSecurityError:
                raise
            except (OSError, RuntimeError):
                continue
            files.add(name)
        return files

    def _load_rig_override(self, root: Path, files: set[str]) -> dict[str, Any] | None:
        if _RIG_FILENAME not in files:
            return None
        try:
            path = root / _RIG_FILENAME
            if _is_reparse_or_symlink(path):
                return None
            if path.stat().st_size > _MAX_RIG_BYTES:
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _validate_vrm_file(
        self,
        candidate: Path,
        allowed_roots: list[Path] | None = None,
        *,
        check_protected: bool = True,
        raise_on_error: bool = False,
    ) -> tuple[bool, int, Path | None]:
        """厳格な Read-Only Path Jail 内で .vrm/.glb と glTF マジックバイトを単一 open + fstat で検証する。"""
        try:
            raw_s = _validate_raw_path_string(candidate)
        except AvatarAssetSecurityError:
            if raise_on_error:
                raise
            return False, 0, None

        if check_protected:
            try:
                _assert_not_protected_dir(raw_s)
            except AvatarAssetSecurityError:
                if raise_on_error:
                    raise
                return False, 0, None

        cand_path = Path(os.path.expanduser(raw_s))
        if cand_path.suffix.lower() not in _VRM_EXTENSIONS:
            if raise_on_error:
                raise AvatarAssetSecurityError("only .vrm or .glb files are allowed")
            return False, 0, None

        if allowed_roots is not None:
            try:
                cand_norm = os.path.normcase(os.path.normpath(os.path.abspath(str(cand_path))))
                in_root = False
                for root in allowed_roots:
                    root_norm = os.path.normcase(os.path.normpath(str(root)))
                    try:
                        if os.path.commonpath([cand_norm, root_norm]) == root_norm:
                            in_root = True
                            break
                    except ValueError:
                        continue
                if not in_root:
                    if raise_on_error:
                        raise AvatarAssetSecurityError("VRM path escapes allowed roots")
                    return False, 0, None
            except AvatarAssetSecurityError:
                raise
            except (OSError, ValueError):
                if raise_on_error:
                    raise AvatarAssetSecurityError("invalid VRM path")
                return False, 0, None

        try:
            st_l = os.lstat(cand_path)
        except FileNotFoundError as exc:
            if raise_on_error:
                raise FileNotFoundError("VRM asset not found") from exc
            return False, 0, None
        except OSError as exc:
            if raise_on_error:
                raise AvatarAssetSecurityError("VRM file not accessible") from exc
            return False, 0, None

        if (
            cand_path.is_symlink()
            or stat.S_ISLNK(st_l.st_mode)
            or bool(getattr(st_l, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)
        ):
            if raise_on_error:
                raise AvatarAssetSecurityError("VRM symlink or reparse point is not allowed")
            return False, 0, None

        if not stat.S_ISREG(st_l.st_mode):
            if raise_on_error:
                raise AvatarAssetSecurityError("VRM path is not a regular file")
            return False, 0, None

        try:
            resolved = cand_path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            if raise_on_error:
                raise AvatarAssetSecurityError("VRM path could not be resolved") from exc
            return False, 0, None

        if check_protected:
            try:
                _assert_not_protected_dir(str(resolved))
            except AvatarAssetSecurityError:
                if raise_on_error:
                    raise
                return False, 0, None

        if allowed_roots is not None:
            if not any(_is_within(resolved, root) for root in allowed_roots):
                if raise_on_error:
                    raise AvatarAssetSecurityError("resolved VRM escapes allowed roots")
                return False, 0, None

        try:
            with resolved.open("rb") as fh:
                st = os.fstat(fh.fileno())
                if not stat.S_ISREG(st.st_mode):
                    if raise_on_error:
                        raise AvatarAssetSecurityError("VRM is not a regular file")
                    return False, 0, None
                if st.st_ino and st_l.st_ino and (st.st_ino != st_l.st_ino or st.st_dev != st_l.st_dev):
                    if raise_on_error:
                        raise AvatarAssetSecurityError("VRM file changed during validation")
                    return False, 0, None
                if st.st_nlink > 1:
                    if raise_on_error:
                        raise AvatarAssetSecurityError("VRM hard links are not allowed")
                    return False, 0, None
                if st.st_size < 4 or st.st_size > _MAX_ASSET_BYTES:
                    if raise_on_error:
                        raise AvatarAssetSecurityError("VRM file size out of allowed range")
                    return False, 0, None
                magic = fh.read(4)
                if magic != _GLTF_BINARY_MAGIC:
                    if raise_on_error:
                        raise AvatarAssetSecurityError("invalid glTF binary magic header")
                    return False, 0, None
                return True, int(st.st_size), resolved
        except AvatarAssetSecurityError:
            raise
        except (OSError, ValueError) as exc:
            if raise_on_error:
                raise AvatarAssetSecurityError("failed to read VRM file") from exc
            return False, 0, None

    def _inspect_vrm_candidate(self, candidate: Path, allowed_roots: list[Path]) -> tuple[bool, int]:
        """厳格な Read-Only Path Jail 内で .vrm/.glb と glTF マジックバイトを検証する。"""
        ok, size_bytes, _ = self._validate_vrm_file(
            candidate,
            allowed_roots=allowed_roots,
            check_protected=False,
            raise_on_error=False,
        )
        return ok, size_bytes

    def _build_profile_from_sources(
        self,
        *,
        profile_id: str,
        label: str,
        source_kind: str,
        dir_path: Path | None,
        vrm_candidates: list[Path],
        vrm_allowed_roots: list[Path] | None,
        check_protected_vrm: bool = True,
        strict_dir: bool = False,
    ) -> _AvatarProfile:
        rig = copy.deepcopy(DEFAULT_AVATAR_RIG)
        files: set[str] = set()
        resolved_dir: Path | None = None
        if dir_path is not None:
            resolved_dir = dir_path.resolve(strict=True)
            files = self._scan_files(resolved_dir, strict_reject_symlinks=strict_dir)
            override = self._load_rig_override(resolved_dir, files)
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

        has_layered = has_layer("head_face")

        # ディレクトリ直下の .vrm / .glb も候補に追加
        all_vrm_candidates: list[Path] = list(vrm_candidates)
        if resolved_dir is not None:
            for fname in sorted(files):
                if Path(fname).suffix.lower() in _VRM_EXTENSIONS:
                    cand = resolved_dir / fname
                    if cand not in all_vrm_candidates:
                        all_vrm_candidates.append(cand)

        found_vrm_path: Path | None = None
        found_vrm_size = 0
        for cand in all_vrm_candidates:
            ok, size_bytes, res_vrm = self._validate_vrm_file(
                cand,
                allowed_roots=vrm_allowed_roots,
                check_protected=check_protected_vrm,
                raise_on_error=strict_dir,
            )
            if ok and res_vrm is not None and found_vrm_path is None:
                found_vrm_path = res_vrm
                found_vrm_size = size_bytes

        return _AvatarProfile(
            profile_id=profile_id,
            label=label,
            source_kind=source_kind,
            dir_path=resolved_dir,
            vrm_path=found_vrm_path,
            vrm_size_bytes=found_vrm_size,
            has_layered_25d=has_layered,
            has_vrm_3d=found_vrm_path is not None,
            files=files,
            rig=rig,
            available_layers=available_layers,
            available_outfits=available_outfits,
        )

    # ------------------------------------------------------------------ catalog & profile resolution
    def _resolve_active_profile_locked(self) -> _AvatarProfile:
        req = self._config.active_profile
        if req != "auto" and req in self._profiles:
            return self._profiles[req]

        dl = self._profiles.get("default_local")
        if dl is not None and (dl.has_layered_25d or dl.has_vrm_3d):
            return dl

        for prof in self._profiles.values():
            if prof.has_layered_25d:
                return prof
        for prof in self._profiles.values():
            if prof.has_vrm_3d:
                return prof
        return self._profiles["builtin_procedural"]

    def _sync_active_profile_locked(self) -> _AvatarProfile:
        profile = self._resolve_active_profile_locked()
        self._assets_dir = profile.dir_path
        self._rig = copy.deepcopy(profile.rig)
        self._files = set(profile.files)
        self._layered_available = profile.has_layered_25d
        self._vrm_available = profile.has_vrm_3d
        self._available_layers = list(profile.available_layers)
        self._available_outfits = list(profile.available_outfits)
        return profile

    def refresh_catalog(self) -> dict[str, Any]:
        """マルチプロファイル資産カタログを再スキャンして更新し、要約を返す。"""
        with self._lock:
            runtime_resolved = self._runtime_dir.resolve(strict=False)
            local_data = self._read_local_config_locked()
            profiles: dict[str, _AvatarProfile] = {}

            # 1. default_local（レガシー互換: 引数 / 環境変数 / local.json / runtime/avatars/layers / runtime/avatar.{vrm,glb}）
            default_dir = resolve_avatar_assets_dir(self._configured_assets_dir, self._runtime_dir)
            default_dir_resolved: Path | None = None
            if default_dir is not None:
                try:
                    default_dir_resolved = default_dir.resolve(strict=True)
                except OSError:
                    default_dir_resolved = None

            legacy_allowed_roots: list[Path] = [runtime_resolved]
            if default_dir_resolved is not None:
                legacy_allowed_roots.append(default_dir_resolved)

            legacy_vrm_candidates: list[Path] = []
            raw_vrm = local_data.get("vrm_model_path")
            if isinstance(raw_vrm, str) and raw_vrm.strip():
                try:
                    _validate_raw_path_string(raw_vrm)
                    p = Path(os.path.expanduser(raw_vrm.strip()))
                    if not p.is_absolute():
                        p = runtime_resolved / p
                    legacy_vrm_candidates.append(p)
                except AvatarAssetSecurityError:
                    pass
            legacy_vrm_candidates.append(runtime_resolved / "avatar.vrm")
            legacy_vrm_candidates.append(runtime_resolved / "avatar.glb")

            default_prof = self._build_profile_from_sources(
                profile_id="default_local",
                label="Default Local",
                source_kind="local_default",
                dir_path=default_dir_resolved,
                vrm_candidates=legacy_vrm_candidates,
                vrm_allowed_roots=legacy_allowed_roots,
                check_protected_vrm=False,
                strict_dir=False,
            )
            if default_prof.has_layered_25d or default_prof.has_vrm_3d:
                profiles["default_local"] = default_prof

            # 2. 事前登録済みプロファイル ID を把握（自動検出との衝突を防止）
            raw_registered = local_data.get("profiles")
            registered_entries: dict[str, dict[str, Any]] = {}
            if isinstance(raw_registered, dict):
                for raw_pid, meta in raw_registered.items():
                    if (
                        isinstance(raw_pid, str)
                        and raw_pid not in _RESERVED_PROFILE_IDS
                        and _PROFILE_ID_RE.fullmatch(raw_pid)
                        and isinstance(meta, dict)
                    ):
                        registered_entries[raw_pid] = meta

            # 3. runtime/avatars/<slug>/ の自動検出
            avatars_root = runtime_resolved / "avatars"
            if avatars_root.is_dir() and not _is_reparse_or_symlink(avatars_root):
                try:
                    subdirs = sorted(avatars_root.iterdir(), key=lambda p: p.name.casefold())
                except OSError:
                    subdirs = []
                for entry in subdirs:
                    if entry.name.startswith("."):
                        continue
                    if _is_reparse_or_symlink(entry):
                        continue
                    try:
                        if not entry.is_dir():
                            continue
                        entry_resolved = entry.resolve(strict=True)
                    except OSError:
                        continue
                    if not _is_within(entry_resolved, avatars_root.resolve(strict=False)):
                        continue
                    # default_local が runtime/avatars/layers を使用済みならスキップ
                    if (
                        entry.name.casefold() == "layers"
                        and "default_local" in profiles
                        and default_dir_resolved is not None
                        and entry_resolved == default_dir_resolved
                    ):
                        continue
                    if default_dir_resolved is not None and entry_resolved == default_dir_resolved and "default_local" in profiles:
                        continue

                    used_ids = set(profiles.keys()) | set(registered_entries.keys())
                    pid = _normalize_profile_id(
                        entry.name,
                        fallback_seed=f"runtime_dir:{entry.name}",
                        existing_ids=used_ids,
                    )
                    lbl = _sanitize_label(entry.name, fallback="Local Avatar")
                    prof = self._build_profile_from_sources(
                        profile_id=pid,
                        label=lbl,
                        source_kind="runtime_dir",
                        dir_path=entry_resolved,
                        vrm_candidates=[],
                        vrm_allowed_roots=[entry_resolved],
                        check_protected_vrm=False,
                        strict_dir=False,
                    )
                    if prof.has_layered_25d or prof.has_vrm_3d:
                        profiles[pid] = prof

            # 4. ユーザー登録済み外部プロファイル（runtime/avatar.local.json["profiles"]）
            for pid, meta in registered_entries.items():
                if pid in profiles:
                    continue
                dir_s = meta.get("dir_path") if isinstance(meta.get("dir_path"), str) else ""
                vrm_s = meta.get("vrm_file") if isinstance(meta.get("vrm_file"), str) else ""
                raw_lbl = meta.get("label") if isinstance(meta.get("label"), str) else pid

                reg_dir: Path | None = None
                if dir_s.strip():
                    try:
                        cleaned_dir = _validate_raw_path_string(dir_s)
                        _assert_not_protected_dir(cleaned_dir)
                        cand_dir = Path(os.path.expanduser(cleaned_dir))
                        if not _is_reparse_or_symlink(cand_dir) and cand_dir.is_dir():
                            resolved_reg_dir = cand_dir.resolve(strict=True)
                            _assert_not_protected_dir(str(resolved_reg_dir))
                            reg_dir = resolved_reg_dir
                    except (AvatarAssetSecurityError, OSError, RuntimeError, ValueError):
                        reg_dir = None

                reg_vrm_cands: list[Path] = []
                if vrm_s.strip():
                    try:
                        cleaned_vrm = _validate_raw_path_string(vrm_s)
                        _assert_not_protected_dir(cleaned_vrm)
                        vp = Path(os.path.expanduser(cleaned_vrm))
                        if not vp.is_absolute() and reg_dir is not None:
                            vp = reg_dir / vp
                        reg_vrm_cands.append(vp)
                    except (AvatarAssetSecurityError, OSError, ValueError):
                        pass

                if reg_dir is None and not reg_vrm_cands:
                    continue

                allowed_roots_reg: list[Path] | None = None
                if reg_dir is not None and not reg_vrm_cands:
                    allowed_roots_reg = [reg_dir]

                lbl = _sanitize_label(raw_lbl, fallback="Custom Avatar")
                prof = self._build_profile_from_sources(
                    profile_id=pid,
                    label=lbl,
                    source_kind="registered",
                    dir_path=reg_dir,
                    vrm_candidates=reg_vrm_cands,
                    vrm_allowed_roots=allowed_roots_reg,
                    check_protected_vrm=True,
                    strict_dir=False,
                )
                if prof.has_layered_25d or prof.has_vrm_3d:
                    profiles[pid] = prof

            # 5. builtin_procedural（常時公開）
            profiles["builtin_procedural"] = _AvatarProfile(
                profile_id="builtin_procedural",
                label="Built-in 2D Procedural",
                source_kind="builtin",
                dir_path=None,
                vrm_path=None,
                vrm_size_bytes=0,
                has_layered_25d=False,
                has_vrm_3d=False,
                files=set(),
                rig=copy.deepcopy(DEFAULT_AVATAR_RIG),
                available_layers=[],
                available_outfits=list(VALID_OUTFITS),
            )

            self._profiles = profiles
            active_prof = self._sync_active_profile_locked()
            self._catalog_ts = time.monotonic()

            return {
                "assets_configured": bool(active_prof.dir_path is not None or active_prof.vrm_path is not None),
                "layered_25d_available": active_prof.has_layered_25d,
                "vrm_available": active_prof.has_vrm_3d,
                "available_layers": list(active_prof.available_layers),
                "available_outfits": list(active_prof.available_outfits),
                "file_count": len(active_prof.files),
                "profile_count": len(self._profiles),
                "resolved_profile": active_prof.profile_id,
            }

    def get_active_assets_dir(self) -> Path | None:
        """現在アクティブなプロファイルの資産ディレクトリを返す（ローカルオーバーレイ専用・HTTP 非露出）。"""
        with self._lock:
            profile = self._resolve_active_profile_locked()
            return profile.dir_path

    # ------------------------------------------------------------------ registration
    def register_source(
        self,
        path: str | Path,
        *,
        label: str = "",
        profile_id: str = "",
        activate: bool = True,
    ) -> dict[str, Any]:
        """外部ディレクトリまたは .vrm/.glb ファイルを厳格な Read-Only Path Jail 検証後に登録する。"""
        # 1. ファイルシステム到達前の文字列段階検証 + 保護領域チェック
        cleaned = _validate_raw_path_string(path)
        _assert_not_protected_dir(cleaned)

        candidate = Path(os.path.expanduser(cleaned))

        # 2. lstat による存在確認 + シンボリックリンク / ジャンクション / リパースポイント拒否
        try:
            st_l = os.lstat(candidate)
        except FileNotFoundError:
            raise FileNotFoundError("avatar source path not found")
        except OSError as exc:
            raise AvatarAssetSecurityError("avatar source path is not accessible") from exc

        if (
            candidate.is_symlink()
            or stat.S_ISLNK(st_l.st_mode)
            or bool(getattr(st_l, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)
        ):
            raise AvatarAssetSecurityError("symlinks and junctions are not allowed")
        _assert_no_reparse_ancestors(candidate)

        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise AvatarAssetSecurityError("avatar source path could not be resolved") from exc

        _assert_not_protected_dir(str(resolved))

        dir_path_to_store = ""
        vrm_file_to_store = ""
        default_name_seed = ""

        # 3. ディレクトリ または 直接の .vrm / .glb ファイルとして検証
        if stat.S_ISREG(st_l.st_mode):
            ok, _, res_vrm = self._validate_vrm_file(
                candidate,
                allowed_roots=None,
                check_protected=True,
                raise_on_error=True,
            )
            if not ok or res_vrm is None:
                raise AvatarAssetSecurityError("invalid VRM/GLB file")
            vrm_file_to_store = str(res_vrm)
            default_name_seed = res_vrm.stem
        elif stat.S_ISDIR(st_l.st_mode):
            probe = self._build_profile_from_sources(
                profile_id="_probe",
                label="Probe",
                source_kind="registered",
                dir_path=resolved,
                vrm_candidates=[],
                vrm_allowed_roots=[resolved],
                check_protected_vrm=True,
                strict_dir=True,
            )
            if not probe.has_layered_25d and not probe.has_vrm_3d:
                raise ValueError("directory contains neither valid 2.5D head_face layer nor valid .vrm/.glb model")
            dir_path_to_store = str(resolved)
            if probe.vrm_path is not None:
                vrm_file_to_store = str(probe.vrm_path)
            default_name_seed = resolved.name
        else:
            raise AvatarAssetSecurityError("source path must be a regular file or directory")

        # 4. PII 非露出の label / profile_id を生成し、runtime/avatar.local.json へ原子的永続化
        with self._lock:
            local_data = self._read_local_config_locked()
            raw_profiles = local_data.get("profiles")
            persisted_profiles: dict[str, Any] = dict(raw_profiles) if isinstance(raw_profiles, dict) else {}

            existing_ids = set(self._profiles.keys()) | set(persisted_profiles.keys())
            allow_existing: str | None = None
            raw_pid_input = str(profile_id or "").strip()
            if raw_pid_input:
                cand_existing = _normalize_profile_id(
                    raw_pid_input,
                    fallback_seed=str(resolved),
                    existing_ids=set(),
                )
                if cand_existing in persisted_profiles:
                    allow_existing = cand_existing
                new_id = _normalize_profile_id(
                    raw_pid_input,
                    fallback_seed=str(resolved),
                    existing_ids=existing_ids,
                    allow_existing=allow_existing,
                )
            else:
                seed_text = str(label or "").strip() or default_name_seed
                new_id = _normalize_profile_id(
                    seed_text,
                    fallback_seed=str(resolved),
                    existing_ids=existing_ids,
                )

            clean_label = _sanitize_label(
                label if str(label or "").strip() else default_name_seed,
                fallback="Custom Avatar",
            )

            persisted_profiles[new_id] = {
                "label": clean_label,
                "dir_path": dir_path_to_store,
                "vrm_file": vrm_file_to_store,
            }
            local_data["profiles"] = persisted_profiles
            if activate:
                self._config.active_profile = new_id
                local_data["active_profile"] = new_id
            self._write_local_config_locked(local_data)

            self.refresh_catalog()
            prof = self._profiles.get(new_id)
            if prof is None:
                raise ValueError("registered avatar source could not be loaded")
            return {
                "status": "ok",
                "profile": prof.to_public_dict(),
                "catalog": self.get_catalog(),
            }

    def unregister_profile(self, profile_id: str) -> dict[str, Any]:
        """登録済みプロファイルを `avatar.local.json` から削除する（元ファイルは 0 bytes 変更）。"""
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise ValueError("profile_id must be a non-empty string")
        pid = profile_id.strip()
        if pid in _RESERVED_PROFILE_IDS:
            raise ValueError(f"cannot unregister built-in or default profile: {pid!r}")

        with self._lock:
            local_data = self._read_local_config_locked()
            raw_profiles = local_data.get("profiles")
            if not isinstance(raw_profiles, dict) or pid not in raw_profiles:
                raise ValueError(f"profile is not registered: {pid!r}")

            updated_profiles = dict(raw_profiles)
            del updated_profiles[pid]
            local_data["profiles"] = updated_profiles

            if self._config.active_profile == pid:
                self._config.active_profile = "auto"
                local_data["active_profile"] = "auto"

            self._write_local_config_locked(local_data)
            self.refresh_catalog()
            return {
                "status": "ok",
                "removed": pid,
                "catalog": self.get_catalog(),
            }

    # ------------------------------------------------------------------ mode & catalog
    def _resolve_effective_mode(
        self,
        profile: _AvatarProfile,
        cfg: dict[str, Any],
        power: dict[str, Any],
    ) -> str:
        """アクティブプロファイル・描画モード・省電力状態から実効モードを決定する。"""
        render_mode = cfg["render_mode"]
        vrm_downgrade = bool(power["power_saver_active"] and cfg["vrm_auto_downgrade_in_game"])

        if render_mode == "auto":
            if profile.has_layered_25d:
                return "layered_25d"
            if profile.has_vrm_3d:
                if vrm_downgrade:
                    power["downgraded_from"] = "vrm_3d"
                    return "procedural_2d"
                return "vrm_3d"
            return "procedural_2d"

        if render_mode == "vrm_3d":
            if profile.has_vrm_3d:
                if vrm_downgrade:
                    power["downgraded_from"] = "vrm_3d"
                    return "layered_25d" if profile.has_layered_25d else "procedural_2d"
                return "vrm_3d"
            return "layered_25d" if profile.has_layered_25d else "procedural_2d"

        if render_mode == "layered_25d":
            return "layered_25d" if profile.has_layered_25d else "procedural_2d"

        return "procedural_2d"

    def get_catalog(
        self,
        focus_state: str = "MICRO_PAUSE",
        engram_status: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """利用可能なアバタープロファイル一覧を返す（OS 絶対パス・ユーザー名非露出）。"""
        with self._lock:
            if time.monotonic() - self._catalog_ts > _CATALOG_TTL_SEC:
                self.refresh_catalog()
            profile = self._sync_active_profile_locked()
            cfg = self._config.to_dict()
            power = self.compute_effective_power_state(focus_state, engram_status)
            effective_mode = self._resolve_effective_mode(profile, cfg, power)
            return {
                "status": "ok",
                "active_profile": cfg["active_profile"],
                "resolved_profile": profile.profile_id,
                "render_mode": cfg["render_mode"],
                "effective_mode": effective_mode,
                "vrm_auto_downgrade_in_game": cfg["vrm_auto_downgrade_in_game"],
                "profiles": [p.to_public_dict() for p in self._profiles.values()],
            }

    def select_avatar(
        self,
        patch: dict[str, Any],
        *,
        persist: bool = True,
        focus_state: str = "MICRO_PAUSE",
        engram_status: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """プロファイル・描画モード・衣装・VRM 省電力設定を検証適用し、必要に応じて永続化する。"""
        _validate_config_patch(patch)
        with self._lock:
            if "active_profile" in patch:
                req_pid = patch["active_profile"]
                if req_pid != "auto" and req_pid not in self._profiles:
                    self.refresh_catalog()
                if req_pid != "auto" and req_pid not in self._profiles:
                    raise ValueError(f"unknown avatar profile: {req_pid!r}")

            new_cfg = AvatarConfig(**self._config.to_dict())
            for key, value in patch.items():
                setattr(new_cfg, key, value)

            target_prof = self._profiles.get(new_cfg.active_profile) if new_cfg.active_profile != "auto" else None
            if target_prof is None:
                prev_active = self._config.active_profile
                self._config.active_profile = new_cfg.active_profile
                target_prof = self._resolve_active_profile_locked()
                self._config.active_profile = prev_active

            if "outfit" in patch and patch["outfit"] != self._config.outfit:
                spec = target_prof.rig.get("outfits", {}).get(new_cfg.outfit) or {}
                defaults = DEFAULT_AVATAR_RIG["outfits"][new_cfg.outfit]
                if "headdress" not in patch:
                    new_cfg.headdress = bool(spec.get("default_headdress", defaults["default_headdress"]))
                if "choker" not in patch:
                    new_cfg.choker = bool(spec.get("default_choker", defaults["default_choker"]))

            self._config = new_cfg
            self._sync_active_profile_locked()
            if persist:
                self._persist_config_locked()

            state = self.get_state(focus_state=focus_state, engram_status=engram_status)
            catalog = self.get_catalog(focus_state=focus_state, engram_status=engram_status)
            return {
                "status": "ok",
                "state": state,
                "catalog": catalog,
            }

    # ------------------------------------------------------------------ VRM & assets
    def get_vrm_meta(self) -> dict[str, Any]:
        """現在アクティブなプロファイルの 3D VRM メタデータを返す（絶対パス非露出）。"""
        with self._lock:
            runtime_resolved = self._runtime_dir.resolve(strict=False)
            profile = self._sync_active_profile_locked()
            dropin_present = (
                profile.vrm_path is None
                and self._config.active_profile in ("auto", "default_local")
                and (
                    (runtime_resolved / "avatar.vrm").exists()
                    or (runtime_resolved / "avatar.glb").exists()
                )
            )
            if dropin_present or (time.monotonic() - self._catalog_ts > _CATALOG_TTL_SEC):
                self.refresh_catalog()
                profile = self._sync_active_profile_locked()
            vrm_path = profile.vrm_path
            dir_path = profile.dir_path
            source_kind = profile.source_kind
            profile_id = profile.profile_id

        if vrm_path is None:
            return {
                "status": "ok",
                "vrm_available": False,
                "file_size_bytes": 0,
                "format": None,
                "profile_id": profile_id,
            }

        allowed_roots: list[Path] | None = None
        check_protected = source_kind == "registered"
        if source_kind == "local_default":
            allowed_roots = [runtime_resolved]
            if dir_path is not None:
                allowed_roots.append(dir_path)
        elif source_kind == "runtime_dir" and dir_path is not None:
            allowed_roots = [dir_path]

        ok, size_bytes, _ = self._validate_vrm_file(
            vrm_path,
            allowed_roots=allowed_roots,
            check_protected=check_protected,
            raise_on_error=False,
        )
        if ok:
            return {
                "status": "ok",
                "vrm_available": True,
                "file_size_bytes": size_bytes,
                "format": "glb_vrm",
                "profile_id": profile_id,
            }
        return {
            "status": "ok",
            "vrm_available": False,
            "file_size_bytes": 0,
            "format": None,
            "profile_id": profile_id,
        }

    def resolve_active_vrm_bytes(self) -> tuple[bytes, str]:
        """現在アクティブなプロファイルの VRM/GLB バイナリを厳格な Path Jail 検証付きで読み出す。"""
        with self._lock:
            if time.monotonic() - self._catalog_ts > _CATALOG_TTL_SEC:
                self.refresh_catalog()
            profile = self._sync_active_profile_locked()
            vrm_path = profile.vrm_path
            dir_path = profile.dir_path
            source_kind = profile.source_kind
            runtime_resolved = self._runtime_dir.resolve(strict=False)

        if vrm_path is None:
            raise FileNotFoundError("no VRM model available for active avatar profile")
        if dir_path is not None and _is_reparse_or_symlink(dir_path):
            raise AvatarAssetSecurityError("profile directory is a symlink or reparse point")
        _assert_no_reparse_ancestors(vrm_path)

        allowed_roots: list[Path] | None = None
        check_protected = source_kind == "registered"
        if source_kind == "local_default":
            allowed_roots = [runtime_resolved]
            if dir_path is not None:
                allowed_roots.append(dir_path)
        elif source_kind == "runtime_dir" and dir_path is not None:
            allowed_roots = [dir_path]

        ok, _, resolved = self._validate_vrm_file(
            vrm_path,
            allowed_roots=allowed_roots,
            check_protected=check_protected,
            raise_on_error=True,
        )
        if not ok or resolved is None:
            raise AvatarAssetSecurityError("VRM validation failed")

        try:
            st_l = os.lstat(vrm_path)
            if (
                vrm_path.is_symlink()
                or stat.S_ISLNK(st_l.st_mode)
                or bool(getattr(st_l, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)
            ):
                raise AvatarAssetSecurityError("VRM symlink or reparse point is not allowed")
            with resolved.open("rb") as fh:
                st = os.fstat(fh.fileno())
                if not stat.S_ISREG(st.st_mode):
                    raise AvatarAssetSecurityError("VRM is not a regular file")
                if st.st_ino and st_l.st_ino and (st.st_ino != st_l.st_ino or st.st_dev != st_l.st_dev):
                    raise AvatarAssetSecurityError("VRM file changed during read")
                if st.st_nlink > 1:
                    raise AvatarAssetSecurityError("VRM hard links are not allowed")
                if st.st_size < 4 or st.st_size > _MAX_ASSET_BYTES:
                    raise AvatarAssetSecurityError("VRM size out of allowed range")
                data = fh.read(_MAX_ASSET_BYTES + 1)
                if len(data) < 4 or len(data) > _MAX_ASSET_BYTES:
                    raise AvatarAssetSecurityError("VRM size out of allowed range")
                if data[:4] != _GLTF_BINARY_MAGIC:
                    raise AvatarAssetSecurityError("invalid glTF binary magic header")
        except (FileNotFoundError, AvatarAssetSecurityError):
            raise
        except OSError as exc:
            raise FileNotFoundError("VRM asset not readable") from exc

        return data, "model/gltf-binary"

    def resolve_asset_bytes(self, filename: str) -> tuple[bytes, str]:
        """厳格な Read-Only Path Jail（カタログ照合・リンク遮断・単一 open fstat）で資産を読み出す。"""
        name = _validate_filename(filename)
        with self._lock:
            profile = self._sync_active_profile_locked()
            root = profile.dir_path
            known = {f.casefold(): f for f in profile.files}
            source_kind = profile.source_kind
        if root is None:
            raise FileNotFoundError("avatar assets are not configured")
        canonical_name = known.get(name.casefold())
        if canonical_name is None:
            self.refresh_catalog()
            with self._lock:
                profile = self._sync_active_profile_locked()
                root = profile.dir_path
                source_kind = profile.source_kind
                if root is None:
                    raise FileNotFoundError("avatar assets are not configured")
                canonical_name = {f.casefold(): f for f in profile.files}.get(name.casefold())
        if canonical_name is None:
            raise FileNotFoundError("asset not found")

        if _is_reparse_or_symlink(root):
            raise AvatarAssetSecurityError("assets root is a symlink or reparse point")
        candidate = root / canonical_name
        if _is_reparse_or_symlink(candidate):
            raise AvatarAssetSecurityError("asset is a symlink or reparse point")

        try:
            st_l = os.lstat(candidate)
            root_resolved = root.resolve(strict=True)
            target = candidate.resolve(strict=True)
        except FileNotFoundError as exc:
            raise FileNotFoundError("asset not found") from exc
        except (OSError, RuntimeError) as exc:
            raise FileNotFoundError("asset not found") from exc

        if source_kind == "registered":
            _assert_not_protected_dir(str(target))
        if not _is_within(target, root_resolved) or target.parent != root_resolved:
            raise AvatarAssetSecurityError("asset escapes assets root")
        if target.name.casefold() != canonical_name.casefold():
            raise AvatarAssetSecurityError("resolved asset filename mismatch")

        suffix = Path(canonical_name).suffix.lower()
        try:
            with target.open("rb") as fh:
                st = os.fstat(fh.fileno())
                if not stat.S_ISREG(st.st_mode):
                    raise FileNotFoundError("asset is not a regular file")
                if st.st_ino and st_l.st_ino and (st.st_ino != st_l.st_ino or st.st_dev != st_l.st_dev):
                    raise AvatarAssetSecurityError("asset changed during read")
                if st.st_size > _MAX_ASSET_BYTES:
                    raise AvatarAssetSecurityError("asset too large")
                if suffix in _VRM_EXTENSIONS and st.st_nlink > 1:
                    raise AvatarAssetSecurityError("VRM hard links are not allowed")
                data = fh.read(_MAX_ASSET_BYTES + 1)
                if len(data) > _MAX_ASSET_BYTES:
                    raise AvatarAssetSecurityError("asset too large")
                if suffix in _VRM_EXTENSIONS:
                    if len(data) < 4 or data[:4] != _GLTF_BINARY_MAGIC:
                        raise AvatarAssetSecurityError("invalid glTF binary magic header")
        except (FileNotFoundError, AvatarAssetSecurityError):
            raise
        except OSError as exc:
            raise FileNotFoundError("asset not readable") from exc
        return data, _CONTENT_TYPES[suffix]

    # ------------------------------------------------------------------ config
    def update_config(self, patch: dict[str, Any], *, persist: bool = True) -> dict[str, Any]:
        """設定を検証してから原子的に適用する。不正なら `ValueError`。"""
        _validate_config_patch(patch)
        with self._lock:
            if "active_profile" in patch:
                req_pid = patch["active_profile"]
                if req_pid != "auto" and req_pid not in self._profiles:
                    self.refresh_catalog()
                if req_pid != "auto" and req_pid not in self._profiles:
                    raise ValueError(f"unknown avatar profile: {req_pid!r}")

            new_cfg = AvatarConfig(**self._config.to_dict())
            for key, value in patch.items():
                setattr(new_cfg, key, value)

            target_prof = self._profiles.get(new_cfg.active_profile) if new_cfg.active_profile != "auto" else None
            if target_prof is None:
                prev_active = self._config.active_profile
                self._config.active_profile = new_cfg.active_profile
                target_prof = self._resolve_active_profile_locked()
                self._config.active_profile = prev_active

            if "outfit" in patch and patch["outfit"] != self._config.outfit:
                spec = target_prof.rig.get("outfits", {}).get(new_cfg.outfit) or {}
                defaults = DEFAULT_AVATAR_RIG["outfits"][new_cfg.outfit]
                if "headdress" not in patch:
                    new_cfg.headdress = bool(spec.get("default_headdress", defaults["default_headdress"]))
                if "choker" not in patch:
                    new_cfg.choker = bool(spec.get("default_choker", defaults["default_choker"]))

            self._config = new_cfg
            self._sync_active_profile_locked()
            if persist:
                self._persist_config_locked()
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
        """HUD / API 向けの現在状態を返す（OS 絶対パス・OS ユーザー名は含めない）。"""
        with self._lock:
            if time.monotonic() - self._catalog_ts > _CATALOG_TTL_SEC:
                self.refresh_catalog()
            profile = self._sync_active_profile_locked()
            vrm_meta = self.get_vrm_meta()
            vrm_available = bool(vrm_meta.get("vrm_available", False))
            profile.has_vrm_3d = vrm_available
            if not vrm_available:
                profile.vrm_size_bytes = 0
            self._vrm_available = vrm_available

            cfg = self._config.to_dict()
            local_raw = self._read_local_config_locked()
            raw_bp = local_raw.get("bust_physics")
            if isinstance(raw_bp, dict):
                bp_out: dict[str, Any] = {}
                if isinstance(raw_bp.get("enabled"), bool):
                    bp_out["enabled"] = raw_bp["enabled"]
                if raw_bp.get("volume") is not None:
                    v_str = str(raw_bp["volume"]).strip()
                    if v_str in {"100", "200", "300", "400", "534.21", "635.07", "743.54", "859.93", "984.55"}:
                        bp_out["volume"] = v_str
                if isinstance(raw_bp.get("condition"), str):
                    c_str = raw_bp["condition"].strip().lower()
                    if c_str in {"auto", "none", "bra", "sports", "bikini"}:
                        bp_out["condition"] = c_str
                for src_k, dst_k, lo, hi in (
                    ("softness", "softness", 1.0, 2.0),
                    ("damping", "damping", 0.25, 1.0),
                    ("height_scale", "heightScale", 0.3, 2.0),
                    ("heightScale", "heightScale", 0.3, 2.0),
                    ("max_pitch_deg", "maxPitchDeg", 1.0, 30.0),
                    ("maxPitchDeg", "maxPitchDeg", 1.0, 30.0),
                    ("max_yaw_deg", "maxYawDeg", 1.0, 25.0),
                    ("maxYawDeg", "maxYawDeg", 1.0, 25.0),
                ):
                    val = raw_bp.get(src_k)
                    if isinstance(val, (int, float)) and not isinstance(val, bool) and lo <= float(val) <= hi:
                        bp_out[dst_k] = float(val)
                if bp_out:
                    cfg["bust_physics"] = bp_out
            power = self.compute_effective_power_state(focus_state, engram_status)
            mode = self._resolve_effective_mode(profile, cfg, power)
            return {
                "status": "ok",
                "mode": mode,
                "active_profile": cfg["active_profile"],
                "resolved_profile": profile.profile_id,
                "layered_25d_available": profile.has_layered_25d,
                "vrm_available": vrm_available,
                "vrm_url": "/v1/avatar/vrm_model" if vrm_available else "",
                "assets_configured": bool(profile.dir_path is not None or profile.vrm_path is not None),
                "available_layers": list(profile.available_layers),
                "available_outfits": list(profile.available_outfits),
                "config": cfg,
                "rig": copy.deepcopy(profile.rig),
                "power_state": power,
                "power_saver_active": power["power_saver_active"],
                "hotkeys": copy.deepcopy(hotkeys) if isinstance(hotkeys, dict) else {},
            }
