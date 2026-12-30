"""自律学習（Self-Study）の対象ルート・容量フロア・拡張子ポリシー管理。

個人環境固有の設定（対象フォルダパス等）は `.gitignore` 対象の `self_study.local.json`
にのみ保存し、学習メカニズム本体と完全に分離する。
依存は Python 標準ライブラリのみ。
"""

from __future__ import annotations

import functools
import getpass
import hashlib
import json
import math
import os
import re
import stat
import tempfile
import threading
from pathlib import Path
from typing import Any

from reverie.config import _atomic_write_json

SELF_STUDY_FILENAME = "self_study.local.json"

DEFAULT_ALLOWED_EXTENSIONS: tuple[str, ...] = (
    ".md",
    ".txt",
    ".rst",
    ".py",
    ".cs",
    ".ts",
    ".tsx",
    ".js",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".html",
    ".css",
    ".sql",
    ".gd",
)

_FORBIDDEN_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".dll",
        ".exe",
        ".so",
        ".pyd",
        ".ps1",
        ".bat",
        ".cmd",
        ".vbs",
        ".msi",
        ".com",
        ".scr",
    }
)

_WINDOWS_SYSTEM_DIRS: tuple[str, ...] = (
    r"C:\Windows",
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    r"C:\ProgramData",
    r"C:\Recovery",
    r"C:\PerfLogs",
)

_PER_DRIVE_SYSTEM_SUBDIRS: tuple[str, ...] = (
    "$Recycle.Bin",
    "System Volume Information",
    "Recovery",
    "MSOCache",
)

_PROTECTED_APPDATA_SUBDIRS: tuple[str, ...] = (
    r"Google\Chrome",
    r"Microsoft\Edge",
    r"Mozilla\Firefox",
    "BraveSoftware",
    "Opera Software",
    "1Password",
    "Bitwarden",
    "KeePass",
    "KeePassXC",
    "Discord",
    "Telegram Desktop",
)

_PROTECTED_HOME_SUBDIRS: tuple[str, ...] = (
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".azure",
    ".docker",
    ".pki",
)

_PROTECTED_CREDENTIAL_DIR_NAMES: frozenset[str] = frozenset(s.lower() for s in _PROTECTED_HOME_SUBDIRS)
_PROTECTED_CHILD_DIR_NAMES: frozenset[str] = frozenset(
    {
        "appdata",
        "$recycle.bin",
        "system volume information",
        "recovery",
        "perflogs",
        "msocache",
    }
    | _PROTECTED_CREDENTIAL_DIR_NAMES
)

_VALID_CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "study_roots",
        "remote_ssh_roots",
        "disk_min_free_gb",
        "disk_consolidate_free_gb",
        "vault_budget_mb",
        "enforce_c_drive_floor",
        "auto_study_on_idle",
        "max_file_kb",
        "max_files_per_tick",
        "max_files_per_shard",
        "allowed_extensions",
    }
)

_VALID_UPDATE_KEYS: frozenset[str] = _VALID_CONFIG_KEYS | frozenset(
    {"add_root", "remove_root", "add_ssh_root", "remove_ssh_root"}
)
_SLUG_SAFE_RE = re.compile(r"[^a-z0-9_]+")
_SSH_ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SSH_TARGET_RE = re.compile(r"^(?![-.])[A-Za-z0-9._-]+(?:@[A-Za-z0-9._-]+)?$")
_MESH_NODE_RE = re.compile(r"^[a-z0-9_-]{0,32}$")
_VALID_REMOTE_OS: tuple[str, ...] = ("auto", "windows", "posix")
_REMOTE_SENSITIVE_POSIX_PREFIXES: tuple[str, ...] = (
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/var",
    "/run",
    "/root/.ssh",
    "~/.ssh",
)
_REMOTE_SENSITIVE_WIN_PREFIXES: tuple[str, ...] = (
    "c:/windows",
    "c:/program files",
    "c:/program files (x86)",
    "c:/programdata",
    "c:/recovery",
    "c:/perflogs",
)
_REMOTE_FORBIDDEN_SEGMENTS: frozenset[str] = frozenset(
    {
        ".ssh",
        ".aws",
        ".gnupg",
        ".kube",
        ".azure",
        ".docker",
        ".pki",
        "appdata",
        "$recycle.bin",
        "system volume information",
        "msocache",
    }
)
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


class SelfStudyConfigError(ValueError):
    """Self-Study 設定または学習ルートパスの検証エラー。"""


def _win_norm(path: str | Path) -> str:
    """Windows の大文字小文字と区切り文字を揃えた比較用パス文字列を返す。"""
    text = str(path).replace("/", "\\").rstrip("\\")
    return text.lower()


def _is_same_or_under(target_norm: str, base_norm: str) -> bool:
    """target_norm が base_norm 自身またはその配下かどうかを判定する。"""
    if not base_norm:
        return False
    return target_norm == base_norm or target_norm.startswith(base_norm + "\\")


def _safe_home_resolved() -> Path | None:
    try:
        return Path.home().resolve(strict=False)
    except (OSError, RuntimeError):
        return None


def _get_os_usernames_lower(home_resolved: Path | None) -> frozenset[str]:
    names: set[str] = set()
    raw_candidates: list[str] = []
    try:
        u = getpass.getuser().strip().lower()
        if u:
            raw_candidates.append(u)
    except Exception:
        pass
    if home_resolved is not None:
        hn = home_resolved.name.strip().lower()
        if hn:
            raw_candidates.append(hn)
    for raw in raw_candidates:
        names.add(raw)
        sanitized = _SLUG_SAFE_RE.sub("_", raw).strip("_")
        if sanitized:
            names.add(sanitized)
    return frozenset(names)


def _temp_dir_norm() -> str:
    try:
        return _win_norm(Path(tempfile.gettempdir()).resolve(strict=False))
    except (OSError, RuntimeError):
        return ""


def _appdata_root_norms(home_resolved: Path | None) -> tuple[str, ...]:
    norms: list[str] = []
    seen: set[str] = set()
    for env_key in ("APPDATA", "LOCALAPPDATA"):
        raw_env = os.environ.get(env_key, "").strip()
        if raw_env:
            norm = _win_norm(Path(raw_env).resolve(strict=False))
            if norm and norm not in seen:
                seen.add(norm)
                norms.append(norm)
    if home_resolved is not None:
        for rel in (Path("AppData"), Path("AppData") / "Roaming", Path("AppData") / "Local", Path("AppData") / "LocalLow"):
            norm = _win_norm((home_resolved / rel).resolve(strict=False))
            if norm and norm not in seen:
                seen.add(norm)
                norms.append(norm)
    return tuple(norms)


def _is_strictly_under_appdata_temp(path_norm: str, temp_norm: str, appdata_norms: tuple[str, ...]) -> bool:
    """TEMP が AppData 配下（例: %LOCALAPPDATA%\\Temp）にあり、かつ対象がその直下サブフォルダのときのみ True。"""
    if not temp_norm or path_norm == temp_norm or not path_norm.startswith(temp_norm + "\\"):
        return False
    # TEMP が C:\ や <USER_HOME> 等の広域親に設定されていても AppData 保護をバイパスさせない
    return any(temp_norm != ad and _is_same_or_under(temp_norm, ad) for ad in appdata_norms)


_PROTECTED_APPDATA_SUBDIR_NORMS: tuple[tuple[str, str], ...] = tuple(
    ("\\" + _win_norm(sub), sub) for sub in _PROTECTED_APPDATA_SUBDIRS
)


def _match_credential_or_profile_component(resolved: Path, target_norm: str) -> str | None:
    """Temp 配下を含め、認証情報ディレクトリ名やブラウザ/パスワード管理プロファイル経路を検出する。"""
    for part in resolved.parts:
        low = part.lower()
        if low in _PROTECTED_CREDENTIAL_DIR_NAMES:
            return f"protected credential directory ({part})"
    for sub_norm, label in _PROTECTED_APPDATA_SUBDIR_NORMS:
        if target_norm.endswith(sub_norm) or (sub_norm + "\\") in target_norm:
            return f"protected profile directory ({label})"
    return None


def make_root_slug(root_path: str | Path) -> str:
    """学習ルートパスから決定論的で OS ユーザー名非露出の短い識別スラッグを生成する。"""
    resolved = Path(root_path).resolve(strict=False)
    target_norm = _win_norm(resolved)
    digest = hashlib.sha256(target_norm.encode("utf-8")).hexdigest()[:8]
    home_resolved = _safe_home_resolved()

    if resolved == Path(resolved.anchor) or len(resolved.parts) <= 1:
        drive_letter = resolved.drive.rstrip(":").lower()
        stem = f"drive_{drive_letter}" if drive_letter else "drive_root"
    elif home_resolved is not None and target_norm == _win_norm(home_resolved):
        stem = "user_home"
    elif home_resolved is not None and target_norm == _win_norm(home_resolved.parent):
        stem = "users_root"
    else:
        os_users = _get_os_usernames_lower(home_resolved)
        raw_name = resolved.name.lower()
        if raw_name in os_users:
            stem = "user_dir"
        else:
            stem = _SLUG_SAFE_RE.sub("_", raw_name).strip("_")[:24].strip("_")
            if not stem:
                stem = "root"
            elif stem in os_users:
                stem = "user_dir"
    return f"{stem}_{digest}"


@functools.lru_cache(maxsize=32)
def _cached_forbidden_prefixes(
    home_str: str,
    drive_key: str,
    include_appdata_roots: bool,
    env_sig: tuple[str, ...],
) -> tuple[tuple[str, str], ...]:
    sys_root, pf, pf86, pf64, pdata, appdata_env, localappdata_env = env_sig
    raw_sys_dirs: list[str] = list(_WINDOWS_SYSTEM_DIRS)
    for val in (sys_root, pf, pf86, pf64, pdata):
        if val:
            raw_sys_dirs.append(val)

    drives: list[str] = ["C:"]
    if drive_key and drive_key != "C:":
        drives.append(drive_key)
    for drv in drives:
        for sub in _PER_DRIVE_SYSTEM_SUBDIRS:
            raw_sys_dirs.append(f"{drv}\\{sub}")

    entries: list[tuple[str, str]] = []
    seen_norms: set[str] = set()

    def _add(norm: str, label: str) -> None:
        if norm and norm not in seen_norms:
            seen_norms.add(norm)
            entries.append((norm, label))

    for p in raw_sys_dirs:
        _add(_win_norm(p), f"Windows system directory ({p})")

    appdata_bases: list[Path] = []
    seen_bases: set[str] = set()
    for env_key, raw_env in (("APPDATA", appdata_env), ("LOCALAPPDATA", localappdata_env)):
        if raw_env:
            base = Path(raw_env).resolve(strict=False)
            norm = _win_norm(base)
            if norm not in seen_bases:
                seen_bases.add(norm)
                appdata_bases.append(base)
            if include_appdata_roots:
                _add(norm, f"protected AppData directory ({env_key})")

    if home_str:
        home_resolved = Path(home_str)
        appdata_root = (home_resolved / "AppData").resolve(strict=False)
        if include_appdata_roots:
            _add(_win_norm(appdata_root), "protected AppData directory (AppData)")
        for rel in (Path("AppData") / "Roaming", Path("AppData") / "Local", Path("AppData") / "LocalLow"):
            base = (home_resolved / rel).resolve(strict=False)
            norm = _win_norm(base)
            if norm not in seen_bases:
                seen_bases.add(norm)
                appdata_bases.append(base)
            if include_appdata_roots:
                _add(norm, f"protected AppData directory ({rel.as_posix()})")

        for secret_dir in _PROTECTED_HOME_SUBDIRS:
            sec_path = (home_resolved / secret_dir).resolve(strict=False)
            _add(_win_norm(sec_path), f"protected credential directory ({secret_dir})")

    for base in appdata_bases:
        for subdir in _PROTECTED_APPDATA_SUBDIRS:
            sub_path = (base / subdir).resolve(strict=False)
            _add(_win_norm(sub_path), f"protected profile directory ({subdir})")

    return tuple(entries)


def _build_forbidden_prefixes(
    home_resolved: Path | None,
    *,
    drive_anchor: str | None = None,
    include_appdata_roots: bool = True,
) -> list[tuple[str, str]]:
    """直接指定・自動スキップ対象のシステム・認証・AppData・ブラウザプロファイル一覧を構築する。"""
    drv_key = ""
    if drive_anchor:
        cand = str(drive_anchor).strip().rstrip("\\/")
        if len(cand) == 2 and cand[1] == ":":
            drv_key = cand.upper()
    env_sig = tuple(
        os.environ.get(k, "").strip()
        for k in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData", "APPDATA", "LOCALAPPDATA")
    )
    home_str = str(home_resolved) if home_resolved is not None else ""
    return list(_cached_forbidden_prefixes(home_str, drv_key, bool(include_appdata_roots), env_sig))


def is_protected_skip_dir(
    dir_path: Path,
    runtime_dir: Path | None = None,
    study_root: Path | None = None,
) -> bool:
    """os.scandir 走査時に O(1) で枝刈りすべき保護・システム・認証・runtime サブツリーかを判定する。"""
    resolved_dir = Path(dir_path).resolve(strict=False)
    dir_norm = _win_norm(resolved_dir)
    if resolved_dir.name.lower() in _PROTECTED_CHILD_DIR_NAMES:
        return True
    if _match_credential_or_profile_component(resolved_dir, dir_norm) is not None:
        return True
    if runtime_dir is not None:
        rt_norm = _win_norm(Path(runtime_dir).expanduser().resolve(strict=False))
        if _is_same_or_under(dir_norm, rt_norm):
            return True

    home_resolved = _safe_home_resolved()
    appdata_norms = _appdata_root_norms(home_resolved)
    temp_norm = _temp_dir_norm()
    if study_root is not None:
        root_norm = _win_norm(Path(study_root).resolve(strict=False))
        include_appdata = not _is_strictly_under_appdata_temp(root_norm, temp_norm, appdata_norms)
    else:
        include_appdata = not _is_strictly_under_appdata_temp(dir_norm, temp_norm, appdata_norms)

    for prefix_norm, _label in _build_forbidden_prefixes(
        home_resolved,
        drive_anchor=resolved_dir.drive,
        include_appdata_roots=include_appdata,
    ):
        if _is_same_or_under(dir_norm, prefix_norm):
            return True
    return False


def validate_study_root(raw_path: str | Path, runtime_dir: Path | None = None) -> Path:
    """自律学習の対象ルートディレクトリを検証して正規化済み Path を返す。

    直接の危険領域（Windows システム / 認証情報 / AppData / runtime_dir 自身やその配下）、
    UNC・デバイスパス、シンボリックリンク・ジャンクションのみを拒否し、
    広域親フォルダ（ワークスペース全体 / <USER_HOME> / C:\\Users / ドライブルート）は許可する。
    """
    if raw_path is None:
        raise SelfStudyConfigError("Study root path must not be empty")
    raw_str = str(raw_path)
    if not raw_str.strip():
        raise SelfStudyConfigError("Study root path must not be empty")
    if "\x00" in raw_str:
        raise SelfStudyConfigError("Study root path must not contain NUL byte")
    stripped_raw = raw_str.strip().replace("\u00a5", "\\").replace("\uffe5", "\\")
    if stripped_raw.replace("/", "\\").startswith("\\\\"):
        raise SelfStudyConfigError("UNC or Windows device paths are not allowed as study roots")

    candidate = Path(stripped_raw).expanduser()
    if candidate.drive and not candidate.root:
        raise SelfStudyConfigError(f"Drive-relative paths are not allowed as study roots: {raw_str}")
    try:
        st = os.lstat(candidate)
    except OSError as exc:
        raise SelfStudyConfigError(f"Study root does not exist or is inaccessible: {raw_str}") from exc

    is_drive_root = bool(candidate.anchor) and candidate == Path(candidate.anchor)
    is_sym = stat.S_ISLNK(st.st_mode) or candidate.is_symlink()
    is_junc = bool(hasattr(os.path, "isjunction") and os.path.isjunction(candidate))
    if is_sym:
        raise SelfStudyConfigError(f"Study root must not be a symlink or reparse point: {raw_str}")
    if is_junc:
        raise SelfStudyConfigError(f"Study root must not be a junction or reparse point: {raw_str}")
    if not is_drive_root:
        file_attrs = getattr(st, "st_file_attributes", 0)
        if bool(file_attrs & _FILE_ATTRIBUTE_REPARSE_POINT) or bool(getattr(st, "st_reparse_tag", 0)):
            raise SelfStudyConfigError(f"Study root must not be a symlink or reparse point: {raw_str}")

    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise SelfStudyConfigError(f"Study root could not be resolved: {raw_str}") from exc

    if not resolved.is_dir():
        raise SelfStudyConfigError(f"Study root must be a directory: {resolved}")

    target_norm = _win_norm(resolved)
    home_resolved = _safe_home_resolved()
    appdata_norms = _appdata_root_norms(home_resolved)
    temp_norm = _temp_dir_norm()
    under_temp = _is_strictly_under_appdata_temp(target_norm, temp_norm, appdata_norms)

    comp_label = _match_credential_or_profile_component(resolved, target_norm)
    if comp_label is not None:
        raise SelfStudyConfigError(f"Study root targets {comp_label}: {resolved}")

    for prefix_norm, label in _build_forbidden_prefixes(
        home_resolved,
        drive_anchor=resolved.drive,
        include_appdata_roots=not under_temp,
    ):
        if _is_same_or_under(target_norm, prefix_norm):
            raise SelfStudyConfigError(f"Study root targets {label}: {resolved}")

    if runtime_dir is not None:
        rt_res = Path(runtime_dir).expanduser().resolve(strict=False)
        rt_norm = _win_norm(rt_res)
        if _is_same_or_under(target_norm, rt_norm):
            raise SelfStudyConfigError(f"Study root must not target runtime_dir: {resolved}")

    return resolved


def make_ssh_root_slug(alias: str, ssh_target: str, remote_path: str) -> str:
    """SSH リモート学習ルートから OS ユーザー名・ホスト名非露出の決定論的スラッグを生成する。"""
    safe_alias = _SLUG_SAFE_RE.sub("_", str(alias or "").strip().lower()).strip("_")[:32].strip("_")
    if not safe_alias:
        safe_alias = "remote"
    key = f"{str(ssh_target or '').strip().lower()}:{str(remote_path or '').strip()}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    return f"ssh_{safe_alias}_{digest}"


def _matches_posix_prefix(norm_low: str, prefix: str) -> bool:
    return norm_low == prefix or norm_low.startswith(prefix + "/")


def validate_remote_ssh_root(entry: Any) -> dict[str, Any]:
    """SSH リモート学習ルート定義を厳格検証し、正規化辞書を返す。

    SSH オプション注入（`-oProxyCommand=...` 等）・シェルメタ文字・OS ユーザー名露出・
    機密リモートディレクトリ直接指定を拒否する。広域ルート（`/home/<user>`, `~`, `D:/` 等）は許可する。
    """
    if not isinstance(entry, dict):
        raise SelfStudyConfigError("SSH root entry must be a dict")

    raw_alias = entry.get("alias")
    if not isinstance(raw_alias, str) or not raw_alias.strip():
        raise SelfStudyConfigError("SSH root 'alias' is required")
    alias = raw_alias.strip().lower()
    if not _SSH_ALIAS_RE.match(alias):
        raise SelfStudyConfigError(
            "SSH root 'alias' must match ^[a-z0-9][a-z0-9_-]{0,31}$"
        )
    os_users = _get_os_usernames_lower(_safe_home_resolved())
    alias_norm = _SLUG_SAFE_RE.sub("_", alias).strip("_")
    if alias in os_users or (alias_norm and alias_norm in os_users):
        raise SelfStudyConfigError("SSH root 'alias' must not expose the local OS username")

    raw_target = entry.get("ssh_target")
    if not isinstance(raw_target, str) or not raw_target.strip():
        raise SelfStudyConfigError("SSH root 'ssh_target' is required")
    ssh_target = raw_target.strip()
    if len(ssh_target) > 128 or ssh_target.startswith(("-", ".")):
        raise SelfStudyConfigError("Invalid 'ssh_target': leading dash/dot or length > 128 is forbidden")
    if not _SSH_TARGET_RE.match(ssh_target):
        raise SelfStudyConfigError(
            "Invalid 'ssh_target': contains forbidden characters or shell metacharacters"
        )
    if "@" in ssh_target:
        user_part, host_part = ssh_target.split("@", 1)
        if not user_part or not host_part or host_part.startswith(("-", ".")):
            raise SelfStudyConfigError("Invalid 'ssh_target': malformed user@host specification")

    raw_port = entry.get("port", 22)
    port = _validate_bounded_int("port", raw_port, 1, 65535)

    raw_path = entry.get("remote_path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise SelfStudyConfigError("SSH root 'remote_path' is required")
    remote_path = raw_path.strip().replace("\u00a5", "\\").replace("\uffe5", "\\")
    if len(remote_path) > 512:
        raise SelfStudyConfigError("SSH root 'remote_path' exceeds 512 characters")
    if any(ord(ch) < 0x20 for ch in remote_path) or "\x00" in remote_path:
        raise SelfStudyConfigError("SSH root 'remote_path' must not contain control characters")
    if remote_path.replace("/", "\\").startswith("\\\\") or remote_path.startswith("//"):
        raise SelfStudyConfigError("UNC or network share paths are not allowed as SSH remote_path")

    norm_fwd = remote_path.replace("\\", "/")
    norm_stripped = norm_fwd.rstrip("/") if len(norm_fwd) > 1 else norm_fwd
    norm_low = norm_stripped.lower()
    for prefix in _REMOTE_SENSITIVE_POSIX_PREFIXES:
        if _matches_posix_prefix(norm_low, prefix):
            raise SelfStudyConfigError(f"SSH remote_path targets protected POSIX directory: {prefix}")
    for prefix in _REMOTE_SENSITIVE_WIN_PREFIXES:
        if _matches_posix_prefix(norm_low, prefix):
            raise SelfStudyConfigError(f"SSH remote_path targets protected Windows directory: {prefix}")

    segments = [seg.lower() for seg in norm_fwd.split("/") if seg]
    for seg in segments:
        if seg in _REMOTE_FORBIDDEN_SEGMENTS:
            raise SelfStudyConfigError(f"SSH remote_path targets protected directory segment: {seg}")

    raw_os = entry.get("remote_os", "auto")
    if not isinstance(raw_os, str) or raw_os.strip().lower() not in _VALID_REMOTE_OS:
        raise SelfStudyConfigError(f"remote_os must be one of {_VALID_REMOTE_OS}")
    remote_os = raw_os.strip().lower()

    raw_node = entry.get("linked_mesh_node", "")
    if raw_node is None:
        linked_mesh_node = ""
    elif isinstance(raw_node, str):
        linked_mesh_node = raw_node.strip().lower()
        if not _MESH_NODE_RE.match(linked_mesh_node):
            raise SelfStudyConfigError("linked_mesh_node must match ^[a-z0-9_-]{0,32}$")
    else:
        raise SelfStudyConfigError("linked_mesh_node must be a string")

    raw_enabled = entry.get("enabled", True)
    if not isinstance(raw_enabled, bool):
        raise SelfStudyConfigError("SSH root 'enabled' must be bool")

    return {
        "alias": alias,
        "ssh_target": ssh_target,
        "remote_path": remote_path,
        "port": port,
        "remote_os": remote_os,
        "linked_mesh_node": linked_mesh_node,
        "enabled": raw_enabled,
    }


def _validate_finite_number(name: str, value: Any, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SelfStudyConfigError(f"{name} must be a finite number, got {value!r}")
    num = float(value)
    if not math.isfinite(num) or num < lo or num > hi:
        raise SelfStudyConfigError(f"{name} must be in [{lo}, {hi}], got {num!r}")
    return num


def _validate_bounded_int(name: str, value: Any, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SelfStudyConfigError(f"{name} must be an integer, got {value!r}")
    if value < lo or value > hi:
        raise SelfStudyConfigError(f"{name} must be in [{lo}, {hi}], got {value!r}")
    return value


def _normalize_extensions(raw_exts: Any) -> list[str]:
    if not isinstance(raw_exts, (list, tuple, set)):
        raise SelfStudyConfigError("allowed_extensions must be a list of extension strings")
    result: list[str] = []
    seen: set[str] = set()
    for item in raw_exts:
        if not isinstance(item, str):
            raise SelfStudyConfigError(f"Invalid extension entry {item!r}; expected str")
        ext = item.strip().lower()
        if not ext:
            raise SelfStudyConfigError("allowed_extensions must not contain empty entries")
        if not ext.startswith("."):
            ext = "." + ext
        if ext == "." or any(ch in ext for ch in ("/", "\\", "\x00", " ", "\t", "\r", "\n")):
            raise SelfStudyConfigError(f"Invalid extension format: {item!r}")
        if ext in _FORBIDDEN_EXTENSIONS:
            raise SelfStudyConfigError(f"Executable extension is forbidden: {ext!r}")
        if ext not in seen:
            seen.add(ext)
            result.append(ext)
    return result


class SelfStudyConfig:
    """自律学習ポリシーのスレッドセーフな設定管理（アトミック JSON 永続化）。"""

    def __init__(
        self,
        *,
        enabled: bool = False,
        study_roots: list[str] | tuple[str, ...] | None = None,
        remote_ssh_roots: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
        disk_min_free_gb: float = 100.0,
        disk_consolidate_free_gb: float = 115.0,
        vault_budget_mb: float = 2048.0,
        enforce_c_drive_floor: bool = True,
        auto_study_on_idle: bool = True,
        max_file_kb: int = 512,
        max_files_per_tick: int = 12,
        max_files_per_shard: int = 40,
        allowed_extensions: list[str] | tuple[str, ...] | None = None,
        path: Path | None = None,
        runtime_dir: Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._path: Path | None = Path(path) if path is not None else None
        self._runtime_dir: Path | None = Path(runtime_dir) if runtime_dir is not None else None

        self._enabled = False
        self._study_roots: list[str] = []
        self._remote_ssh_roots: list[dict[str, Any]] = []
        self._disk_min_free_gb = 100.0
        self._disk_consolidate_free_gb = 115.0
        self._vault_budget_mb = 2048.0
        self._enforce_c_drive_floor = True
        self._auto_study_on_idle = True
        self._max_file_kb = 512
        self._max_files_per_tick = 12
        self._max_files_per_shard = 40
        self._allowed_extensions: list[str] = list(DEFAULT_ALLOWED_EXTENSIONS)

        init_patch: dict[str, Any] = {
            "enabled": enabled,
            "study_roots": list(study_roots) if study_roots is not None else [],
            "remote_ssh_roots": list(remote_ssh_roots) if remote_ssh_roots is not None else [],
            "disk_min_free_gb": disk_min_free_gb,
            "disk_consolidate_free_gb": disk_consolidate_free_gb,
            "vault_budget_mb": vault_budget_mb,
            "enforce_c_drive_floor": enforce_c_drive_floor,
            "auto_study_on_idle": auto_study_on_idle,
            "max_file_kb": max_file_kb,
            "max_files_per_tick": max_files_per_tick,
            "max_files_per_shard": max_files_per_shard,
            "allowed_extensions": (
                list(allowed_extensions)
                if allowed_extensions is not None
                else list(DEFAULT_ALLOWED_EXTENSIONS)
            ),
        }
        self.update(init_patch, persist=False)

    @property
    def path(self) -> Path | None:
        with self._lock:
            return self._path

    @property
    def runtime_dir(self) -> Path | None:
        with self._lock:
            return self._runtime_dir

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def study_roots(self) -> list[str]:
        with self._lock:
            return list(self._study_roots)

    @property
    def remote_ssh_roots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._remote_ssh_roots]

    @property
    def disk_min_free_gb(self) -> float:
        with self._lock:
            return self._disk_min_free_gb

    @property
    def disk_consolidate_free_gb(self) -> float:
        with self._lock:
            return self._disk_consolidate_free_gb

    @property
    def vault_budget_mb(self) -> float:
        with self._lock:
            return self._vault_budget_mb

    @property
    def enforce_c_drive_floor(self) -> bool:
        with self._lock:
            return self._enforce_c_drive_floor

    @property
    def auto_study_on_idle(self) -> bool:
        with self._lock:
            return self._auto_study_on_idle

    @property
    def max_file_kb(self) -> int:
        with self._lock:
            return self._max_file_kb

    @property
    def max_files_per_tick(self) -> int:
        with self._lock:
            return self._max_files_per_tick

    @property
    def max_files_per_shard(self) -> int:
        with self._lock:
            return self._max_files_per_shard

    @property
    def allowed_extensions(self) -> list[str]:
        with self._lock:
            return list(self._allowed_extensions)

    def _persisted_dict_locked(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "study_roots": list(self._study_roots),
            "remote_ssh_roots": [dict(item) for item in self._remote_ssh_roots],
            "disk_min_free_gb": self._disk_min_free_gb,
            "disk_consolidate_free_gb": self._disk_consolidate_free_gb,
            "vault_budget_mb": self._vault_budget_mb,
            "enforce_c_drive_floor": self._enforce_c_drive_floor,
            "auto_study_on_idle": self._auto_study_on_idle,
            "max_file_kb": self._max_file_kb,
            "max_files_per_tick": self._max_files_per_tick,
            "max_files_per_shard": self._max_files_per_shard,
            "allowed_extensions": list(self._allowed_extensions),
        }

    def snapshot(self) -> dict[str, Any]:
        """現在の設定と各学習ルートのスラッグ対応を含むスナップショットを返す。"""
        with self._lock:
            data = self._persisted_dict_locked()
            data["root_slugs"] = {r: make_root_slug(r) for r in self._study_roots}
            data["ssh_root_slugs"] = {
                e["alias"]: make_ssh_root_slug(e["alias"], e["ssh_target"], e["remote_path"])
                for e in self._remote_ssh_roots
            }
            return data

    def update(self, patch: dict[str, Any], persist: bool = True) -> dict[str, Any]:
        """パッチを厳格に検証してアトミックに適用し、必要に応じて永続化する。"""
        if not isinstance(patch, dict):
            raise SelfStudyConfigError("patch must be a dict")

        unknown = set(patch.keys()) - _VALID_UPDATE_KEYS
        if unknown:
            raise SelfStudyConfigError(f"Unknown self-study config keys: {sorted(unknown)}")

        with self._lock:
            rt_dir_snapshot = self._runtime_dir

        validated_study_roots: list[str] | None = None
        if "study_roots" in patch:
            raw_roots = patch["study_roots"]
            if not isinstance(raw_roots, (list, tuple)):
                raise SelfStudyConfigError("study_roots must be a list of directory paths")
            deduped: list[str] = []
            seen_norm: set[str] = set()
            for item in raw_roots:
                resolved = validate_study_root(item, rt_dir_snapshot)
                norm = _win_norm(resolved)
                if norm not in seen_norm:
                    seen_norm.add(norm)
                    deduped.append(str(resolved))
            validated_study_roots = deduped

        validated_add_root: Path | None = None
        if "add_root" in patch:
            validated_add_root = validate_study_root(patch["add_root"], rt_dir_snapshot)

        validated_ssh_roots: list[dict[str, Any]] | None = None
        if "remote_ssh_roots" in patch:
            raw_ssh_list = patch["remote_ssh_roots"]
            if not isinstance(raw_ssh_list, (list, tuple)):
                raise SelfStudyConfigError("remote_ssh_roots must be a list of SSH root objects")
            deduped_ssh: list[dict[str, Any]] = []
            seen_aliases: dict[str, int] = {}
            for item in raw_ssh_list:
                norm_entry = validate_remote_ssh_root(item)
                al = norm_entry["alias"]
                if al in seen_aliases:
                    deduped_ssh[seen_aliases[al]] = norm_entry
                else:
                    seen_aliases[al] = len(deduped_ssh)
                    deduped_ssh.append(norm_entry)
            validated_ssh_roots = deduped_ssh

        validated_add_ssh: dict[str, Any] | None = None
        if "add_ssh_root" in patch:
            validated_add_ssh = validate_remote_ssh_root(patch["add_ssh_root"])

        with self._lock:
            new_enabled = self._enabled
            new_roots = list(self._study_roots)
            new_ssh_roots = [dict(e) for e in self._remote_ssh_roots]
            new_min_free = self._disk_min_free_gb
            new_consolidate_free = self._disk_consolidate_free_gb
            new_vault_budget = self._vault_budget_mb
            new_enforce_c = self._enforce_c_drive_floor
            new_auto_idle = self._auto_study_on_idle
            new_max_file_kb = self._max_file_kb
            new_max_files = self._max_files_per_tick
            new_max_files_per_shard = self._max_files_per_shard
            new_exts = list(self._allowed_extensions)

            if "enabled" in patch:
                val = patch["enabled"]
                if not isinstance(val, bool):
                    raise SelfStudyConfigError(f"enabled must be bool, got {type(val).__name__}")
                new_enabled = val

            if "enforce_c_drive_floor" in patch:
                val = patch["enforce_c_drive_floor"]
                if not isinstance(val, bool):
                    raise SelfStudyConfigError(
                        f"enforce_c_drive_floor must be bool, got {type(val).__name__}"
                    )
                new_enforce_c = val

            if "auto_study_on_idle" in patch:
                val = patch["auto_study_on_idle"]
                if not isinstance(val, bool):
                    raise SelfStudyConfigError(
                        f"auto_study_on_idle must be bool, got {type(val).__name__}"
                    )
                new_auto_idle = val

            if "disk_min_free_gb" in patch:
                new_min_free = _validate_finite_number(
                    "disk_min_free_gb", patch["disk_min_free_gb"], 0.0, 10000.0
                )

            if "disk_consolidate_free_gb" in patch:
                new_consolidate_free = _validate_finite_number(
                    "disk_consolidate_free_gb", patch["disk_consolidate_free_gb"], 0.0, 10000.0
                )

            new_consolidate_free = max(new_consolidate_free, new_min_free)

            if "vault_budget_mb" in patch:
                new_vault_budget = _validate_finite_number(
                    "vault_budget_mb", patch["vault_budget_mb"], 16.0, 65536.0
                )

            if "max_file_kb" in patch:
                new_max_file_kb = _validate_bounded_int(
                    "max_file_kb", patch["max_file_kb"], 1, 4096
                )

            if "max_files_per_tick" in patch:
                new_max_files = _validate_bounded_int(
                    "max_files_per_tick", patch["max_files_per_tick"], 1, 100
                )

            if "max_files_per_shard" in patch:
                new_max_files_per_shard = _validate_bounded_int(
                    "max_files_per_shard", patch["max_files_per_shard"], 5, 500
                )

            if "allowed_extensions" in patch:
                new_exts = _normalize_extensions(patch["allowed_extensions"])

            if validated_study_roots is not None:
                new_roots = list(validated_study_roots)

            if "remove_root" in patch:
                raw_remove = patch["remove_root"]
                if not isinstance(raw_remove, (str, Path)) or not str(raw_remove).strip():
                    raise SelfStudyConfigError("remove_root must be a non-empty string")
                rem_str = str(raw_remove).strip()
                rem_norm = _win_norm(Path(rem_str).expanduser().resolve(strict=False))
                rem_raw_norm = _win_norm(rem_str)
                kept: list[str] = []
                for existing in new_roots:
                    ex_norm = _win_norm(existing)
                    if (
                        existing == rem_str
                        or ex_norm == rem_norm
                        or ex_norm == rem_raw_norm
                        or make_root_slug(existing) == rem_str
                    ):
                        continue
                    kept.append(existing)
                new_roots = kept

            if validated_add_root is not None:
                norm = _win_norm(validated_add_root)
                if all(_win_norm(existing) != norm for existing in new_roots):
                    new_roots.append(str(validated_add_root))

            if validated_ssh_roots is not None:
                new_ssh_roots = [dict(e) for e in validated_ssh_roots]

            if "remove_ssh_root" in patch:
                raw_rem_ssh = patch["remove_ssh_root"]
                if not isinstance(raw_rem_ssh, str) or not raw_rem_ssh.strip():
                    raise SelfStudyConfigError("remove_ssh_root must be a non-empty string")
                rem_key = raw_rem_ssh.strip()
                rem_key_low = rem_key.lower()
                kept_ssh: list[dict[str, Any]] = []
                for ex in new_ssh_roots:
                    ex_slug = make_ssh_root_slug(ex["alias"], ex["ssh_target"], ex["remote_path"])
                    ex_combo = f"{ex['ssh_target']}:{ex['remote_path']}".lower()
                    if (
                        ex["alias"] == rem_key_low
                        or ex_slug == rem_key
                        or ex_slug == rem_key_low
                        or ex_combo == rem_key_low
                    ):
                        continue
                    kept_ssh.append(ex)
                new_ssh_roots = kept_ssh

            if validated_add_ssh is not None:
                replaced = False
                for idx, ex in enumerate(new_ssh_roots):
                    if ex["alias"] == validated_add_ssh["alias"]:
                        new_ssh_roots[idx] = dict(validated_add_ssh)
                        replaced = True
                        break
                if not replaced:
                    new_ssh_roots.append(dict(validated_add_ssh))

            self._enabled = new_enabled
            self._study_roots = new_roots
            self._remote_ssh_roots = new_ssh_roots
            self._disk_min_free_gb = new_min_free
            self._disk_consolidate_free_gb = new_consolidate_free
            self._vault_budget_mb = new_vault_budget
            self._enforce_c_drive_floor = new_enforce_c
            self._auto_study_on_idle = new_auto_idle
            self._max_file_kb = new_max_file_kb
            self._max_files_per_tick = new_max_files
            self._max_files_per_shard = new_max_files_per_shard
            self._allowed_extensions = new_exts

            snap = self.snapshot()
            if persist and self._path is not None:
                _atomic_write_json(self._path, self._persisted_dict_locked())
            return snap

    def save(self) -> None:
        """現在の設定を JSON ファイルへアトミック保存する。"""
        with self._lock:
            if self._path is None:
                return
            _atomic_write_json(self._path, self._persisted_dict_locked())

    @classmethod
    def load(cls, path: Path, runtime_dir: Path | None = None) -> SelfStudyConfig:
        """指定パスから設定を読み込む（存在しない場合は書き込まず既定値で返す）。"""
        target = Path(path)
        if not target.exists():
            return cls(path=target, runtime_dir=runtime_dir)

        try:
            with target.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            return cls(path=target, runtime_dir=runtime_dir)
        if not isinstance(raw, dict):
            return cls(path=target, runtime_dir=runtime_dir)

        cfg = cls(path=target, runtime_dir=runtime_dir)
        filtered = {k: v for k, v in raw.items() if k in _VALID_CONFIG_KEYS}

        if "study_roots" in filtered and isinstance(filtered["study_roots"], list):
            valid_roots: list[str] = []
            seen_norm: set[str] = set()
            for item in filtered["study_roots"]:
                try:
                    resolved = validate_study_root(item, cfg.runtime_dir)
                except SelfStudyConfigError:
                    continue
                norm = _win_norm(resolved)
                if norm not in seen_norm:
                    seen_norm.add(norm)
                    valid_roots.append(str(resolved))
            filtered["study_roots"] = valid_roots

        if "remote_ssh_roots" in filtered and isinstance(filtered["remote_ssh_roots"], list):
            valid_ssh: list[dict[str, Any]] = []
            seen_al: set[str] = set()
            for item in filtered["remote_ssh_roots"]:
                try:
                    norm_ssh = validate_remote_ssh_root(item)
                except SelfStudyConfigError:
                    continue
                if norm_ssh["alias"] not in seen_al:
                    seen_al.add(norm_ssh["alias"])
                    valid_ssh.append(norm_ssh)
            filtered["remote_ssh_roots"] = valid_ssh

        cfg.update(filtered, persist=False)
        return cfg


_CHAT_USER_HOST_RE = re.compile(r"(?<![A-Za-z0-9._-])([A-Za-z0-9._-]+@[A-Za-z0-9._-]+)(?::(\d{2,5}))?")
_CHAT_WIN_PATH_RE = re.compile(r"([A-Za-z]:(?:[\\/][^\s\"'`「」『』()（）,、。]*)?)")
_CHAT_TILDE_PATH_RE = re.compile(r"(~(?:/[^\s\"'`「」『』()（）,、。]*)?)(?=$|[\s\"'`「」『』()（）,、。をにのへでと])")
_CHAT_POSIX_PATH_RE = re.compile(
    r"(?<![~\w])(/(?:home|Users|mnt|media|opt|srv|workspace|projects|work|data)(?:/[^\s\"'`「」『』()（）,、。]*)?)"
)
_CHAT_PORT_RE = re.compile(r"(?:port|ポート)\s*[:=]?\s*(\d{2,5})", re.IGNORECASE)
_CHAT_SSH_HOST_AFTER_KW_RE = re.compile(
    r"(?:host|target|接続先|ホスト)\s*[:=]?\s*([A-Za-z0-9][A-Za-z0-9._-]{0,62})",
    re.IGNORECASE,
)


def _make_safe_chat_ssh_alias(candidate_base: str, ssh_target: str, remote_path: str) -> str:
    os_users = _get_os_usernames_lower(_safe_home_resolved())
    base = _SLUG_SAFE_RE.sub("_", (candidate_base or "").strip().lower()).strip("_")[:18].strip("_")
    if not base or base in os_users or not base[0].isalnum():
        base = "remote"
    alias = f"{base}_work" if not base.endswith("_work") else base
    if alias in os_users:
        h4 = hashlib.sha256(f"{ssh_target}:{remote_path}".encode("utf-8")).hexdigest()[:4]
        alias = f"ssh_node_{h4}"
    return alias[:32]


def parse_self_study_instruction(text: str) -> dict[str, Any] | None:
    """チャット発話から自己学習フォルダ／SSH リモート学習の追加・ON/OFF・即時スキャン指示を抽出する。"""
    raw = str(text or "").strip()
    if not raw or len(raw) > 600:
        return None
    # Normalize full-width yen sign often pasted on Japanese Windows (`C:¥Users¥...` -> `C:\Users\...`)
    norm = raw.replace("\u00a5", "\\").replace("\uffe5", "\\")
    low = norm.lower()

    has_study_kw = any(
        k in low
        for k in (
            "学習",
            "自己学習",
            "rom",
            "study",
            "学習フォルダ",
            "sshリモート",
            "リモート学習",
        )
    )
    if not has_study_kw:
        return None

    has_add_kw = any(
        k in low
        for k in (
            "追加",
            "登録",
            "設定して",
            "見に行",
            "加え",
            "add ",
            "register ",
        )
    )

    # 1) SSH リモート学習の追加指示
    uh_match = _CHAT_USER_HOST_RE.search(norm)
    is_ssh_intent = has_add_kw and (
        "ssh" in low
        or uh_match is not None
        or "リモート" in low
        or "remote" in low
        or "ubuntu" in low
        or "デスクトップ" in low
    )
    if is_ssh_intent:
        port = 22
        port_m = _CHAT_PORT_RE.search(norm)
        if port_m:
            port = max(1, min(65535, int(port_m.group(1))))

        ssh_target = ""
        if uh_match:
            ssh_target = uh_match.group(1)
            if uh_match.group(2) and not port_m:
                port = max(1, min(65535, int(uh_match.group(2))))
        else:
            kw_m = _CHAT_SSH_HOST_AFTER_KW_RE.search(norm)
            if kw_m:
                ssh_target = kw_m.group(1)
            elif "ubuntu" in low:
                ssh_target = "ubuntu"
            elif "desktop" in low or "デスクトップ" in low:
                ssh_target = "desktop"

        if ssh_target and not ssh_target.startswith(("-", ".")):
            win_p = _CHAT_WIN_PATH_RE.search(norm)
            posix_p = _CHAT_POSIX_PATH_RE.search(norm)
            tilde_p = _CHAT_TILDE_PATH_RE.search(norm)

            if win_p:
                remote_path = win_p.group(1)
                remote_os = "windows"
            elif posix_p:
                remote_path = posix_p.group(1)
                remote_os = "posix"
            elif tilde_p:
                remote_path = tilde_p.group(1)
                remote_os = "posix" if ("ubuntu" in low or "linux" in low) else "auto"
            else:
                remote_path = "~"
                remote_os = "posix" if ("ubuntu" in low or "linux" in low) else ("windows" if ("デスクトップ" in low or "windows" in low) else "auto")

            linked_node = ""
            if "ubuntu" in low or "ubuntu" in ssh_target.lower():
                linked_node = "ubuntu"
            elif "desktop" in low or "デスクトップ" in low or "desktop" in ssh_target.lower():
                linked_node = "desktop"

            host_part = ssh_target.split("@", 1)[-1]
            alias_seed = linked_node or (host_part if not host_part[0].isdigit() else "remote")
            alias = _make_safe_chat_ssh_alias(alias_seed, ssh_target, remote_path)
            return {
                "action": "add_ssh_root",
                "entry": {
                    "alias": alias,
                    "ssh_target": ssh_target,
                    "remote_path": remote_path,
                    "port": port,
                    "remote_os": remote_os,
                    "linked_mesh_node": linked_node,
                    "enabled": True,
                },
            }

    # 2) ローカル学習フォルダの追加指示
    win_local = _CHAT_WIN_PATH_RE.search(norm)
    if has_add_kw and win_local and uh_match is None and "ssh" not in low:
        raw_p = win_local.group(1)
        if len(raw_p) == 2 and raw_p[1] == ":":
            raw_p = raw_p + "\\"
        return {
            "action": "add_local_root",
            "path": raw_p,
        }

    # 3) 今すぐ差分学習スキャン指示
    if any(k in low for k in ("今すぐ", "スキャン", "差分学習して", "scan now", "scan_once")):
        return {"action": "scan_now"}

    # 4) 自動 ROM 学習の ON / OFF 切替指示
    if any(k in low for k in ("オフ", "無効", "止めて", "停止", "disable", "turn off")):
        return {"action": "disable_study"}
    if any(k in low for k in ("オン", "有効", "開始", "始めて", "スタート", "enable", "turn on")):
        return {"action": "enable_study"}

    return None


__all__ = [
    "DEFAULT_ALLOWED_EXTENSIONS",
    "SELF_STUDY_FILENAME",
    "SelfStudyConfig",
    "SelfStudyConfigError",
    "is_protected_skip_dir",
    "make_root_slug",
    "make_ssh_root_slug",
    "parse_self_study_instruction",
    "validate_remote_ssh_root",
    "validate_study_root",
]
