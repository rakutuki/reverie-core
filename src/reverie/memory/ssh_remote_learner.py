"""エージェント不要の SSH 読み取り専用リモートコーパス学習器（Windows / Ubuntu 横断）。

- 追加常駐ソフト不要・追加 pip 依存ゼロ（Windows 標準 OpenSSH `ssh.exe` のみ使用）。
- `BatchMode=yes` / `ConnectTimeout=2` / `CREATE_NO_WINDOW` により、パスワード入力待ちハングや
  コンソール窓フラッシュを 0 件に抑え、相手機スリープ・電源 OFF 時は約 2 秒で無音スキップする。
- 標準入力経由の純粋読み取り専用インスペクタにより、リモート側に一時ファイルも変更も
  1 バイトも残さず、保護／キャッシュ枝の O(1) 枝刈り・サブフォルダ均等ラウンドロビン・
  未変更 (size_bytes, mtime_ns) の転送前 O(1) スキップを 1 ティック 1 SSH 接続で完結させる。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from reverie.memory.corpus_taxonomy import (
    classify_corpus_item,
    extract_search_tokens,
    make_shard_mod_id,
)
from reverie.memory.rom_corpus_learner import (
    EXCLUDED_DIR_NAMES,
    FORBIDDEN_EXTENSIONS,
    SECRET_FILENAME_PATTERNS,
    ReadOnlyCorpusLearner,
    _atomic_write_text,
    _compile_failed,
    _dir_size_bytes,
    _is_foreign_mod_dir,
    _is_preempted,
    scrub_text_and_home,
)
from reverie.memory.self_study_config import (
    SelfStudyConfigError,
    make_ssh_root_slug,
    validate_remote_ssh_root,
)

_SSH_TARGET_STRICT_RE = re.compile(r"^(?![-.])[A-Za-z0-9._-]+(?:@[A-Za-z0-9._-]+)?$")
_PRIVATE_OR_CGNAT_IP_RE = re.compile(
    r"\b(?:"
    r"192\.168\.\d{1,3}\.\d{1,3}|"
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3}|"
    r"100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
    r")\b"
)
_POSIX_HOME_RE = re.compile(r"(?:/home|/Users)/[A-Za-z0-9._-]+")
_WIN_USERS_RE = re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"'<>|]+", re.IGNORECASE)
_DIGEST_FETCH_LIMIT = 5000
_MAX_DIGEST_CHARS_PER_SHARD = 96_000
_DEFAULT_OFFLINE_COOLDOWN_SEC = 60.0


# ---------------------------------------------------------------------------
# OS 横断 Stdin 読み取り専用インスペクタ（ゼロ変更・ゼロ一時ファイル）
# ---------------------------------------------------------------------------

_REMOTE_READONLY_INSPECTOR_PY = r'''
import fnmatch
import hashlib
import json
import os
import stat
import sys

_WIN_SYS_PREFIXES = (
    "c:/windows",
    "c:/program files",
    "c:/program files (x86)",
    "c:/programdata",
    "c:/recovery",
    "c:/perflogs",
)
_POSIX_SYS_PREFIXES = ("/etc", "/proc", "/sys", "/dev", "/var", "/run")
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

def _norm_fwd(p):
    return str(p).replace("\\", "/")

def _is_reparse(entry, st):
    try:
        if entry.is_symlink():
            return True
    except OSError:
        return True
    ij = getattr(entry, "is_junction", None)
    if callable(ij):
        try:
            if ij():
                return True
        except OSError:
            return True
    elif hasattr(os.path, "isjunction"):
        try:
            if os.path.isjunction(entry.path):
                return True
        except OSError:
            return True
    if getattr(st, "st_reparse_tag", 0):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR)

def _is_unsafe_name(name):
    base = name.split(".", 1)[0].rstrip(" ").upper()
    return base in _RESERVED

def _is_secret_name(name, patterns):
    low = name.lower()
    for pat in patterns:
        if fnmatch.fnmatchcase(low, pat):
            return True
    return False

def _is_protected_dir(full_path, name, excluded_dirs):
    low_name = name.lower()
    if low_name in excluded_dirs:
        return True
    nf = _norm_fwd(full_path).rstrip("/").lower()
    for p in _WIN_SYS_PREFIXES:
        if nf == p or nf.startswith(p + "/"):
            return True
    for p in _POSIX_SYS_PREFIXES:
        if nf == p or nf.startswith(p + "/"):
            return True
    return False

def _read_utf8(fpath, max_bytes):
    flags = getattr(os, "O_RDONLY", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(fpath, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > max_bytes:
            return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = fh.read(max_bytes + 1)
    except OSError:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    if not data or len(data) > max_bytes:
        return None
    if b"\x00" in data[:8192]:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return data, text.lstrip("\ufeff")

def _iter_subtree(root_real, start_dir, allowed_exts, forbidden_exts, excluded_dirs, secret_pats, max_bytes, stats):
    stack = [start_dir]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            continue
        subs = []
        for entry in entries:
            name = entry.name
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            is_dir = stat.S_ISDIR(st.st_mode)
            if _is_unsafe_name(name) or _is_reparse(entry, st):
                if is_dir:
                    stats["pruned_dirs"] += 1
                continue
            if is_dir:
                if _is_protected_dir(entry.path, name, excluded_dirs):
                    stats["pruned_dirs"] += 1
                    continue
                subs.append(entry.path)
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if _is_secret_name(name, secret_pats):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext not in allowed_exts or ext in forbidden_exts:
                continue
            sz = int(st.st_size)
            if sz <= 0 or sz > max_bytes:
                continue
            rel = _norm_fwd(os.path.relpath(entry.path, root_real))
            if rel.startswith("../") or rel == "..":
                continue
            yield entry.path, rel, sz, int(st.st_mtime_ns)
        stack.extend(reversed(subs))

def _main():
    raw_cfg = globals().get("_REVERIE_CFG_JSON")
    if raw_cfg is None:
        raw_cfg = sys.stdin.read()
    cfg = json.loads(raw_cfg)
    mode = str(cfg.get("mode") or "scan")
    raw_path = str(cfg.get("remote_path") or "")
    expanded = os.path.expanduser(raw_path)
    remote_os = "windows" if os.name == "nt" else "posix"
    if not expanded or not os.path.isdir(expanded):
        print(json.dumps({"ok": False, "error": "invalid_path", "remote_os": remote_os}))
        return
    try:
        st_root = os.lstat(expanded)
        if stat.S_ISLNK(st_root.st_mode):
            print(json.dumps({"ok": False, "error": "invalid_path", "remote_os": remote_os}))
            return
    except OSError:
        print(json.dumps({"ok": False, "error": "invalid_path", "remote_os": remote_os}))
        return
    root_real = os.path.realpath(expanded)
    excluded_dirs = frozenset(str(x).lower() for x in (cfg.get("excluded_dirs") or []))
    secret_pats = tuple(str(x).lower() for x in (cfg.get("secret_patterns") or []))
    allowed_exts = frozenset(str(x).lower() for x in (cfg.get("allowed_extensions") or []))
    forbidden_exts = frozenset(str(x).lower() for x in (cfg.get("forbidden_extensions") or []))
    max_bytes = max(1024, int(cfg.get("max_file_kb") or 512) * 1024)
    max_files = max(1, min(100, int(cfg.get("max_files_per_tick") or 12)))
    bucket_cursor = max(0, int(cfg.get("bucket_cursor") or 0))
    known_files = cfg.get("known_files") or {}

    try:
        with os.scandir(root_real) as it:
            top_entries = sorted(it, key=lambda e: e.name.lower())
    except OSError:
        print(json.dumps({"ok": False, "error": "invalid_path", "remote_os": remote_os}))
        return

    if mode == "test":
        visible = 0
        for e in top_entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if _is_reparse(e, st):
                continue
            if stat.S_ISDIR(st.st_mode) and _is_protected_dir(e.path, e.name, excluded_dirs):
                continue
            visible += 1
        print(json.dumps({
            "ok": True,
            "remote_os": remote_os,
            "top_entries_count": visible,
        }))
        return

    stats = {"pruned_dirs": 0}
    root_files = []
    sub_dirs = []
    for entry in top_entries:
        name = entry.name
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        is_dir = stat.S_ISDIR(st.st_mode)
        if _is_unsafe_name(name) or _is_reparse(entry, st):
            if is_dir:
                stats["pruned_dirs"] += 1
            continue
        if is_dir:
            if _is_protected_dir(entry.path, name, excluded_dirs):
                stats["pruned_dirs"] += 1
                continue
            sub_dirs.append((name.lower(), entry.path))
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        if _is_secret_name(name, secret_pats):
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext not in allowed_exts or ext in forbidden_exts:
            continue
        sz = int(st.st_size)
        if sz <= 0 or sz > max_bytes:
            continue
        rel = _norm_fwd(os.path.relpath(entry.path, root_real))
        if not rel.startswith("../") and rel != "..":
            root_files.append((entry.path, rel, sz, int(st.st_mtime_ns)))

    buckets = []
    if root_files:
        buckets.append((".", iter(root_files)))
    for bname, sdir in sub_dirs:
        buckets.append((
            bname,
            _iter_subtree(root_real, sdir, allowed_exts, forbidden_exts, excluded_dirs, secret_pats, max_bytes, stats),
        ))

    total_buckets = len(buckets)
    if total_buckets == 0:
        print(json.dumps({
            "ok": True,
            "remote_os": remote_os,
            "files": [],
            "skipped_unchanged": 0,
            "pruned_dirs": stats["pruned_dirs"],
            "buckets_sampled": 0,
            "next_bucket_cursor": 0,
            "total_buckets": 0,
        }))
        return

    b_start = bucket_cursor % total_buckets
    indexed = [(i, buckets[i][0], buckets[i][1]) for i in range(total_buckets)]
    active = indexed[b_start:] + indexed[:b_start]
    pos = 0
    files_out = []
    skipped_unchanged = 0
    sampled_names = set()
    next_cursor = b_start

    while active and len(files_out) < max_files:
        orig_idx, bname, b_iter = active[pos]
        got_one = False
        exhausted = False
        while True:
            try:
                fpath, rel, sz, mtime_ns = next(b_iter)
            except StopIteration:
                exhausted = True
                break
            known = known_files.get(rel)
            if isinstance(known, list) and len(known) == 2 and known[0] == sz and known[1] == mtime_ns:
                skipped_unchanged += 1
                continue
            loaded = _read_utf8(fpath, max_bytes)
            if loaded is None:
                continue
            raw_bytes, text = loaded
            sha = hashlib.sha256(raw_bytes).hexdigest()
            files_out.append({
                "rel_path": rel,
                "size_bytes": sz,
                "mtime_ns": mtime_ns,
                "sha256": sha,
                "text": text,
            })
            sampled_names.add(bname)
            next_cursor = (orig_idx + 1) % total_buckets
            got_one = True
            break
        if exhausted:
            active.pop(pos)
            if active:
                pos %= len(active)
        elif got_one:
            pos = (pos + 1) % len(active)

    print(json.dumps({
        "ok": True,
        "remote_os": remote_os,
        "files": files_out,
        "skipped_unchanged": skipped_unchanged,
        "pruned_dirs": stats["pruned_dirs"],
        "buckets_sampled": len(sampled_names),
        "next_bucket_cursor": next_cursor,
        "total_buckets": total_buckets,
    }, ensure_ascii=False))

_main()
'''


def build_inspector_payload(config: dict[str, Any]) -> bytes:
    """インスペクタ用設定 JSON を安全に埋め込んだ Stdin UTF-8 ペイロードを生成する。"""
    cfg_literal = json.dumps(json.dumps(config, ensure_ascii=False))
    script = f"_REVERIE_CFG_JSON = {cfg_literal}\n{_REMOTE_READONLY_INSPECTOR_PY}"
    return script.encode("utf-8")


def _build_powershell_readonly_payload(config: dict[str, Any]) -> bytes:
    """Python 不在の Windows リモート向け最小読み取り専用 PowerShell フォールバック（厳格保護フィルタ付き）。"""
    cfg_b64_src = json.dumps(config, ensure_ascii=False)
    import base64

    b64 = base64.b64encode(cfg_b64_src.encode("utf-8")).decode("ascii")
    ps = (
        f"$cfg = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{b64}')) | ConvertFrom-Json\n"
        "$root = [string]$cfg.remote_path\n"
        "if (-not (Test-Path -LiteralPath $root -PathType Container)) {\n"
        "  @{ ok = $false; error = 'invalid_path'; remote_os = 'windows' } | ConvertTo-Json -Compress; exit 0\n"
        "}\n"
        "$rootItem = Get-Item -LiteralPath $root -ErrorAction SilentlyContinue\n"
        "if ($null -eq $rootItem -or $rootItem.PSProvider.Name -ne 'FileSystem' -or ($rootItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {\n"
        "  @{ ok = $false; error = 'invalid_path'; remote_os = 'windows' } | ConvertTo-Json -Compress; exit 0\n"
        "}\n"
        "$rootFull = (Resolve-Path -LiteralPath $root).ProviderPath.TrimEnd('\\','/')\n"
        "$excl = @($cfg.excluded_dirs | ForEach-Object { ([string]$_).ToLowerInvariant() })\n"
        "$secPats = @($cfg.secret_patterns | ForEach-Object { ([string]$_).ToLowerInvariant() })\n"
        "$sysPrefixes = @('c:\\windows','c:\\program files','c:\\program files (x86)','c:\\programdata','c:\\recovery','c:\\perflogs')\n"
        "function Test-ProtDir($full, $nm) {\n"
        "  $nl = $nm.ToLowerInvariant()\n"
        "  if ($excl -contains $nl) { return $true }\n"
        "  $fl = $full.TrimEnd('\\','/').ToLowerInvariant()\n"
        "  foreach ($p in $sysPrefixes) { if ($fl -eq $p -or $fl.StartsWith($p + '\\')) { return $true } }\n"
        "  return $false\n"
        "}\n"
        "function Test-SecFile($nm) {\n"
        "  $nl = $nm.ToLowerInvariant()\n"
        "  foreach ($pat in $secPats) { if ($nl -like $pat) { return $true } }\n"
        "  return $false\n"
        "}\n"
        "$top = @(Get-ChildItem -LiteralPath $rootFull -ErrorAction SilentlyContinue)\n"
        "if ($cfg.mode -eq 'test') {\n"
        "  $vis = 0\n"
        "  foreach ($t in $top) {\n"
        "    if ($t.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { continue }\n"
        "    if ($t.PSIsContainer -and (Test-ProtDir $t.FullName $t.Name)) { continue }\n"
        "    $vis++\n"
        "  }\n"
        "  @{ ok = $true; remote_os = 'windows'; top_entries_count = $vis } | ConvertTo-Json -Compress; exit 0\n"
        "}\n"
        "$exts = @($cfg.allowed_extensions | ForEach-Object { ([string]$_).ToLowerInvariant() })\n"
        "$forb = @($cfg.forbidden_extensions | ForEach-Object { ([string]$_).ToLowerInvariant() })\n"
        "$maxBytes = [int]$cfg.max_file_kb * 1024\n"
        "$maxFiles = [int]$cfg.max_files_per_tick\n"
        "$filesOut = New-Object System.Collections.ArrayList\n"
        "$skipped = 0; $pruned = 0\n"
        "$stack = New-Object System.Collections.Stack\n"
        "$stack.Push($rootFull)\n"
        "while ($stack.Count -gt 0 -and $filesOut.Count -lt $maxFiles) {\n"
        "  $cur = [string]$stack.Pop()\n"
        "  $items = @(Get-ChildItem -LiteralPath $cur -ErrorAction SilentlyContinue | Sort-Object Name)\n"
        "  foreach ($it in $items) {\n"
        "    if ($filesOut.Count -ge $maxFiles) { break }\n"
        "    if ($it.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { $pruned++; continue }\n"
        "    if (-not $it.FullName.StartsWith($rootFull + '\\', [System.StringComparison]::OrdinalIgnoreCase)) { $pruned++; continue }\n"
        "    if ($it.PSIsContainer) {\n"
        "      if (Test-ProtDir $it.FullName $it.Name) { $pruned++; continue }\n"
        "      $stack.Push($it.FullName); continue\n"
        "    }\n"
        "    if (Test-SecFile $it.Name) { continue }\n"
        "    $ext = $it.Extension.ToLowerInvariant()\n"
        "    if ((-not ($exts -contains $ext)) -or ($forb -contains $ext)) { continue }\n"
        "    if ($it.Length -le 0 -or $it.Length -gt $maxBytes) { continue }\n"
        "    $rel = $it.FullName.Substring($rootFull.Length + 1).Replace('\\','/')\n"
        "    $mtimeNs = ([DateTimeOffset]$it.LastWriteTimeUtc).ToUnixTimeMilliseconds() * 1000000\n"
        "    $bytes = [System.IO.File]::ReadAllBytes($it.FullName)\n"
        "    if ($bytes -contains 0) { continue }\n"
        "    $txt = [System.Text.Encoding]::UTF8.GetString($bytes)\n"
        "    $sha = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($bytes)).Replace('-','').ToLowerInvariant()\n"
        "    [void]$filesOut.Add(@{ rel_path = $rel; size_bytes = [int]$it.Length; mtime_ns = [long]$mtimeNs; sha256 = $sha; text = $txt })\n"
        "  }\n"
        "}\n"
        "@{ ok = $true; remote_os = 'windows'; files = $filesOut; skipped_unchanged = $skipped; pruned_dirs = $pruned; buckets_sampled = 1; next_bucket_cursor = 0; total_buckets = 1 } | ConvertTo-Json -Compress -Depth 4\n"
    )
    return ps.encode("utf-8")


# ---------------------------------------------------------------------------
# SSH トランスポート抽象化 & 標準 OpenSSH 実装
# ---------------------------------------------------------------------------


@dataclass
class SshCommandResult:
    """SSH コマンド実行結果。"""

    returncode: int
    stdout: bytes
    stderr: bytes
    timed_out: bool = False
    error: str = ""


class SshTransport(Protocol):
    """テスト容易性と実機 OpenSSH 実行を両立する SSH トランスポート契約。"""

    def run(
        self,
        ssh_target: str,
        port: int,
        remote_cmd: str,
        stdin_bytes: bytes,
        timeout_sec: float,
    ) -> SshCommandResult: ...


def resolve_ssh_binary() -> str | None:
    """Windows 標準 OpenSSH (`ssh.exe`) または PATH 上の `ssh` を解決する。"""
    found = shutil.which("ssh")
    if found:
        return found
    if os.name == "nt":
        sys_ssh = Path(r"C:\Windows\System32\OpenSSH\ssh.exe")
        if sys_ssh.is_file():
            return str(sys_ssh)
    return None


class SubprocessOpenSshTransport:
    """Windows 標準 `ssh.exe` を使うゼロハング・ゼロ窓フラッシュ SSH トランスポート。"""

    def __init__(self, ssh_binary: str | None = None) -> None:
        self._ssh_binary = ssh_binary

    def _binary(self) -> str | None:
        return self._ssh_binary or resolve_ssh_binary()

    def run(
        self,
        ssh_target: str,
        port: int,
        remote_cmd: str,
        stdin_bytes: bytes,
        timeout_sec: float,
    ) -> SshCommandResult:
        target = str(ssh_target or "").strip()
        if not target or target.startswith(("-", ".")) or not _SSH_TARGET_STRICT_RE.match(target):
            raise ValueError(f"Unsafe ssh_target rejected by transport: {target!r}")
        port_i = int(port)
        if isinstance(port, bool) or not (1 <= port_i <= 65535):
            raise ValueError(f"Invalid SSH port: {port!r}")
        ssh_bin = self._binary()
        if not ssh_bin:
            return SshCommandResult(
                returncode=127,
                stdout=b"",
                stderr=b"ssh executable not found",
                timed_out=False,
                error="ssh_not_found",
            )
        cmd = [
            ssh_bin,
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=2",
            "-o",
            "ServerAliveInterval=3",
            "-o",
            "ServerAliveCountMax=1",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-p",
            str(port_i),
            target,
            remote_cmd,
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.run(
                cmd,
                input=stdin_bytes,
                capture_output=True,
                timeout=max(1.0, float(timeout_sec)),
                creationflags=creationflags,
            )
            return SshCommandResult(
                returncode=int(proc.returncode),
                stdout=proc.stdout or b"",
                stderr=proc.stderr or b"",
                timed_out=False,
            )
        except subprocess.TimeoutExpired as exc:
            return SshCommandResult(
                returncode=255,
                stdout=exc.stdout if isinstance(exc.stdout, bytes) else b"",
                stderr=exc.stderr if isinstance(exc.stderr, bytes) else b"timeout",
                timed_out=True,
                error="timeout",
            )
        except OSError as exc:
            return SshCommandResult(
                returncode=255,
                stdout=b"",
                stderr=str(exc).encode("utf-8", errors="replace"),
                timed_out=False,
                error="os_error",
            )


# ---------------------------------------------------------------------------
# スクラブヘルパー
# ---------------------------------------------------------------------------


def scrub_remote_text(text: str, remote_user: str = "") -> str:
    """リモート由来テキストからリモートホーム・ユーザー名・私的 LAN / CGNAT IP・秘密情報を除去する。"""
    out = str(text) if text is not None else ""
    if not out:
        return out
    # まず自機ホームパスを <USER_HOME> へマスク
    out = scrub_text_and_home(out)
    # 残る POSIX / Windows ホームパスを <REMOTE_USER_HOME> へマスク
    out = _POSIX_HOME_RE.sub("<REMOTE_USER_HOME>", out)
    out = _WIN_USERS_RE.sub("<REMOTE_USER_HOME>", out)
    # リモートユーザー名トークン（3 文字以上）をマスク
    ru = str(remote_user or "").strip()
    if len(ru) >= 3:
        out = re.sub(
            r"(?i)(?<![A-Za-z0-9_])" + re.escape(ru) + r"(?![A-Za-z0-9_])",
            "<REMOTE_USER>",
            out,
        )
    # RFC1918 + Tailscale CGNAT (100.64.0.0/10) を <LAN_HOST> へマスク
    out = _PRIVATE_OR_CGNAT_IP_RE.sub("<LAN_HOST>", out)
    return scrub_text_and_home(out)


def _scrub_remote_rel_path(rel_path: str, remote_user: str = "") -> str:
    norm = str(rel_path or "").replace("\\", "/").strip("/")
    if not norm:
        return norm
    ru_low = str(remote_user or "").strip().lower()
    parts = norm.split("/")
    cleaned: list[str] = []
    i = 0
    while i < len(parts):
        seg = parts[i]
        low = seg.lower()
        if low in ("users", "home") and i + 1 < len(parts):
            cleaned.append("<REMOTE_USER_HOME>")
            i += 2
            continue
        if ru_low and len(ru_low) >= 3 and low == ru_low:
            cleaned.append("<REMOTE_USER>")
            i += 1
            continue
        cleaned.append(seg)
        i += 1
    return scrub_remote_text("/".join(cleaned), remote_user=remote_user)


def _extract_remote_user(ssh_target: str) -> str:
    if "@" in ssh_target:
        return ssh_target.split("@", 1)[0].strip()
    return ""


def _parse_inspector_json(stdout_bytes: bytes) -> dict[str, Any] | None:
    text = (stdout_bytes or b"").decode("utf-8", errors="replace").strip()
    if not text:
        return None
    for line in reversed(text.splitlines()):
        cand = line.strip()
        if cand.startswith("{") and cand.endswith("}"):
            try:
                obj = json.loads(cand)
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                continue
    return None


def _is_runner_missing(res: SshCommandResult) -> bool:
    if res.timed_out or res.returncode == 255:
        return False
    if res.returncode in (127, 9009):
        return True
    err_l = (res.stderr or b"").decode("utf-8", errors="replace").lower()
    return any(
        k in err_l
        for k in (
            "not found",
            "is not recognized",
            "python was not found",
            "no such file or directory",
        )
    )


# ---------------------------------------------------------------------------
# SSH リモート読み取り専用コーパス学習器
# ---------------------------------------------------------------------------


class SshRemoteCorpusLearner:
    """`remote_ssh_roots` をエージェント不要・読み取り専用で差分学習する。"""

    def __init__(
        self,
        config: Any,
        db: Any,
        engram: Any,
        governor: Any,
        telemetry: Any,
        runtime_dir: Path,
        managed_mods_dir: Path,
        transport: SshTransport | None = None,
        multi_pc_mesh: Any = None,
        offline_cooldown_sec: float = _DEFAULT_OFFLINE_COOLDOWN_SEC,
        corpus_lock: threading.RLock | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.engram = engram
        self.governor = governor
        self.telemetry = telemetry
        self.runtime_dir = Path(runtime_dir)
        self.managed_mods_dir = Path(managed_mods_dir)
        self.transport: SshTransport = transport if transport is not None else SubprocessOpenSshTransport()
        self.multi_pc_mesh = multi_pc_mesh
        self.offline_cooldown_sec = max(1.0, float(offline_cooldown_sec))
        self.corpus_lock = corpus_lock if corpus_lock is not None else threading.RLock()
        self._lock = threading.RLock()
        self._scan_guard = threading.Lock()
        self._bucket_cursor: dict[str, int] = {}
        self._runner_cache: dict[str, str] = {}
        self._offline_until: dict[str, float] = {}
        self._last_scan_result: dict[str, Any] = {}
        self._last_alias_status: dict[str, dict[str, Any]] = {}
        self._load_cursors()

    def _cursors_path(self) -> Path:
        return self.runtime_dir / "rom_staging" / "ssh_cursors.json"

    def _load_cursors(self) -> None:
        path = self._cursors_path()
        try:
            with path.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        buckets = raw.get("buckets")
        if isinstance(buckets, dict):
            for k, v in buckets.items():
                if isinstance(k, str) and isinstance(v, int) and v >= 0:
                    self._bucket_cursor[k] = v

    def _save_cursors(self) -> None:
        if self._freeze_snapshot() is not None:
            return
        with self.corpus_lock:
            payload = {
                "buckets": {
                    k: int(v)
                    for k, v in sorted(self._bucket_cursor.items())
                    if isinstance(v, int) and v >= 0
                }
            }
        try:
            _atomic_write_text(
                self._cursors_path(), json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            )
        except OSError:
            pass

    def _freeze_snapshot(self) -> Any | None:
        if self.telemetry is None:
            return None
        snap = self.telemetry.sample()
        return snap if getattr(snap, "storage_freeze_active", False) else None

    @property
    def last_scan_result(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._last_scan_result)

    def _set_last_scan_result(self, result: dict[str, Any]) -> dict[str, Any]:
        stamped = dict(result)
        stamped["finished_at"] = time.time()
        with self._lock:
            self._last_scan_result = stamped
        return result

    def forget_root_state(self, root_slug: str, alias: str | None = None) -> None:
        """忘却された SSH ルートの巡回カーソル・ランナーキャッシュ・クールダウンを消去する。"""
        with self.corpus_lock:
            removed = self._bucket_cursor.pop(root_slug, None) is not None
            if removed and self._cursors_path().is_file():
                self._save_cursors()
        with self._lock:
            if alias:
                al = alias.strip().lower()
                self._runner_cache.pop(al, None)
                self._offline_until.pop(al, None)
                self._last_alias_status.pop(al, None)

    def get_status_summary(self) -> dict[str, Any]:
        """GUI / API 向けの SSH リモート学習サマリを返す（生ホスト名・認証情報なし）。"""
        ssh_roots = list(getattr(self.config, "remote_ssh_roots", []) or [])
        counts = self.db.count_corpus_files_by_root()
        items: list[dict[str, Any]] = []
        with self._lock:
            alias_states = dict(self._last_alias_status)
        for entry in ssh_roots:
            slug = make_ssh_root_slug(entry["alias"], entry["ssh_target"], entry["remote_path"])
            st = alias_states.get(entry["alias"], {})
            items.append(
                {
                    "alias": entry["alias"],
                    "remote_path": entry["remote_path"],
                    "port": entry["port"],
                    "remote_os": entry["remote_os"],
                    "linked_mesh_node": entry.get("linked_mesh_node", ""),
                    "enabled": bool(entry.get("enabled", True)),
                    "slug": slug,
                    "indexed_files": int(counts.get(slug, 0)),
                    "last_status": str(st.get("status") or "ready"),
                }
            )
        return {
            "remote_ssh_root_count": len(ssh_roots),
            "roots": items,
            "last_scan_result": self.last_scan_result,
        }

    def _runner_candidates(self, alias: str, remote_os: str) -> list[str]:
        with self._lock:
            cached = self._runner_cache.get(alias)
        if remote_os == "posix":
            base = ["python3 -"]
        elif remote_os == "windows":
            base = ["python -", "py -3 -", "powershell -NoProfile -NonInteractive -Command -"]
        else:
            base = ["python3 -", "python -", "py -3 -", "powershell -NoProfile -NonInteractive -Command -"]
        if cached and cached in base:
            return [cached] + [c for c in base if c != cached]
        return base

    def _invoke_inspector(
        self,
        *,
        alias: str,
        ssh_target: str,
        port: int,
        remote_os: str,
        inspector_cfg: dict[str, Any],
        timeout_sec: float,
    ) -> tuple[dict[str, Any] | None, SshCommandResult]:
        py_payload = build_inspector_payload(inspector_cfg)
        last_res = SshCommandResult(returncode=255, stdout=b"", stderr=b"no_runner")
        for runner in self._runner_candidates(alias, remote_os):
            payload = (
                _build_powershell_readonly_payload(inspector_cfg)
                if runner.startswith("powershell")
                else py_payload
            )
            res = self.transport.run(
                ssh_target=ssh_target,
                port=port,
                remote_cmd=runner,
                stdin_bytes=payload,
                timeout_sec=timeout_sec,
            )
            last_res = res
            parsed = _parse_inspector_json(res.stdout)
            if parsed is not None:
                with self._lock:
                    self._runner_cache[alias] = runner
                return parsed, res
            if res.timed_out or res.returncode == 255:
                return None, res
            if _is_runner_missing(res):
                continue
            return None, res
        return None, last_res

    def test_connection(
        self,
        *,
        ssh_target: str,
        remote_path: str,
        port: int = 22,
        remote_os: str = "auto",
        alias: str = "ssh_probe",
        timeout_sec: float = 4.0,
    ) -> dict[str, Any]:
        """SSH リモート接続とパス有効性を 4 秒以内で読み取り専用テストする。"""
        entry = validate_remote_ssh_root(
            {
                "alias": alias or "ssh_probe",
                "ssh_target": ssh_target,
                "remote_path": remote_path,
                "port": port,
                "remote_os": remote_os,
            }
        )
        remote_user = _extract_remote_user(entry["ssh_target"])
        inspector_cfg = {
            "mode": "test",
            "remote_path": entry["remote_path"],
            "excluded_dirs": sorted(EXCLUDED_DIR_NAMES),
            "secret_patterns": list(SECRET_FILENAME_PATTERNS),
        }
        parsed, res = self._invoke_inspector(
            alias=entry["alias"],
            ssh_target=entry["ssh_target"],
            port=entry["port"],
            remote_os=entry["remote_os"],
            inspector_cfg=inspector_cfg,
            timeout_sec=timeout_sec,
        )
        if parsed is None:
            err_msg = (res.stderr or b"").decode("utf-8", errors="replace").strip() or res.error or "unreachable"
            return {
                "status": "unreachable",
                "remote_os_detected": None,
                "top_entries_count": 0,
                "message": scrub_remote_text(err_msg[:240], remote_user=remote_user),
            }
        if not parsed.get("ok"):
            return {
                "status": "invalid_path",
                "remote_os_detected": parsed.get("remote_os"),
                "top_entries_count": 0,
                "message": scrub_remote_text(
                    str(parsed.get("error") or "remote_path_not_accessible"),
                    remote_user=remote_user,
                ),
            }
        return {
            "status": "ok",
            "remote_os_detected": str(parsed.get("remote_os") or entry["remote_os"]),
            "top_entries_count": int(parsed.get("top_entries_count") or 0),
            "message": "SSH read-only connection verified.",
        }

    def _should_defer_for_mesh(self, entry: dict[str, Any]) -> bool:
        mesh = self.multi_pc_mesh
        if mesh is None:
            return False
        node_key = str(entry.get("linked_mesh_node") or "").strip().lower()
        if node_key and hasattr(mesh, "should_defer_ssh"):
            return bool(mesh.should_defer_ssh(node_key))
        return False

    def _write_fallback_mod(self, mod_dir: Path, mod_id: str, digest: str, file_count: int) -> int:
        safe_dir = self.governor.assert_path_in_vault(mod_dir)
        safe_dir.mkdir(parents=True, exist_ok=True)
        written = _atomic_write_text(safe_dir / "knowledge.md", digest)
        manifest = {
            "mod_id": mod_id,
            "display_name": f"Reverie SSH ROM Corpus: {mod_id}",
            "source": "ssh_remote_corpus_learner",
            "offline_fallback": True,
            "file_count": int(file_count),
            "created_at": time.time(),
        }
        written += _atomic_write_text(
            safe_dir / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        )
        return written

    def _crystallize_root(
        self,
        root_slug: str,
        batch: list[dict[str, Any]],
    ) -> dict[str, Any]:
        with self.corpus_lock:
            active_slugs = {
                make_ssh_root_slug(e["alias"], e["ssh_target"], e["remote_path"])
                for e in (getattr(self.config, "remote_ssh_roots", []) or [])
            }
            if root_slug not in active_slugs:
                return {"status": "root_forgotten", "mod_id": f"reverie.rom.{root_slug}", "bytes_written": 0}
            return self._crystallize_root_locked(root_slug, batch)

    def _assign_batch_shards(
        self,
        root_slug: str,
        batch: list[dict[str, Any]],
    ) -> dict[tuple[str, str, int], list[dict[str, Any]]]:
        max_files = max(5, int(getattr(self.config, "max_files_per_shard", 40) or 40))
        max_chars = _MAX_DIGEST_CHARS_PER_SHARD
        shard_groups: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
        active_tail: dict[tuple[str, str], list[int]] = {}

        for item in batch:
            genre = str(item.get("genre") or "general")
            project_tag = str(item.get("project_tag") or "general")
            path_key = str(item["path_key"])
            item_chars = len(str(item.get("excerpt_summary") or "")) + len(str(item.get("rel_path") or "")) + 32

            existing = self.db.get_corpus_file(path_key)
            if (
                existing is not None
                and str(existing.get("root_slug") or "") == root_slug
                and str(existing.get("genre") or "general") == genre
                and str(existing.get("project_tag") or "general") == project_tag
            ):
                shard_idx = max(1, int(existing.get("shard_index") or 1))
            else:
                key_gp = (genre, project_tag)
                state = active_tail.get(key_gp)
                if state is None:
                    init_idx = self.db.resolve_target_shard_index(
                        root_slug,
                        genre,
                        project_tag,
                        path_key,
                        max_files_per_shard=max_files,
                        max_chars_per_shard=max_chars,
                    )
                    used_files, used_chars = self.db.get_corpus_shard_usage(
                        root_slug, genre, project_tag, init_idx
                    )
                    state = [init_idx, used_files, used_chars]
                    active_tail[key_gp] = state
                if state[1] >= max_files or (state[1] > 0 and state[2] + item_chars > max_chars):
                    state[0] += 1
                    state[1] = 0
                    state[2] = 0
                shard_idx = state[0]
                state[1] += 1
                state[2] += item_chars

            item["shard_index"] = shard_idx
            shard_groups.setdefault((genre, project_tag, shard_idx), []).append(item)
        return shard_groups

    def _crystallize_root_locked(
        self,
        root_slug: str,
        batch: list[dict[str, Any]],
    ) -> dict[str, Any]:
        shard_groups = self._assign_batch_shards(root_slug, batch)
        staging_dir = self.runtime_dir / "rom_staging"
        max_files = max(5, int(getattr(self.config, "max_files_per_shard", 40) or 40))

        total_written = 0
        total_committed = 0
        total_size_bytes = 0
        used_fallback_any = False
        engram_offline_in_tick = False
        shards_updated: list[str] = []
        genres_touched: dict[str, int] = {}
        last_mod_id = f"reverie.rom.{root_slug}"
        last_mod_dir = ""

        for (genre, project_tag, shard_index), shard_batch in sorted(shard_groups.items()):
            snap = self._freeze_snapshot()
            if snap is not None:
                return {
                    "status": "frozen_disk_floor",
                    "storage_freeze_active": True,
                    "new_files": total_committed,
                    "bytes_written": total_written,
                    "genres_touched": genres_touched,
                    "shards_updated": shards_updated,
                }

            mod_id = make_shard_mod_id(root_slug, genre, project_tag, shard_index)
            default_mod_dir = self.managed_mods_dir / f"{mod_id}.aimod"
            safe_default = self.governor.assert_path_in_vault(default_mod_dir)
            if _is_foreign_mod_dir(safe_default):
                return {"status": "foreign_mod_protected", "mod_id": mod_id, "bytes_written": total_written}

            existing = self.db.list_corpus_shard_files(
                root_slug, genre, project_tag, shard_index, limit=max(500, max_files + 50)
            )
            digest = ReadOnlyCorpusLearner._build_digest(
                f"{root_slug}/{genre}/{project_tag}/s{shard_index:02d}", [*existing, *shard_batch]
            )

            staging_path = staging_dir / f"{root_slug}.{genre}.{project_tag}.s{shard_index:02d}.md"
            written = _atomic_write_text(staging_path, digest)
            total_written += written

            if engram_offline_in_tick:
                res: Any = {"status": "offline_degraded", "offline_degraded": True}
            else:
                res = self.engram.compile_mod(
                    source_path=str(staging_path),
                    mod_id=mod_id,
                    display_name=f"Reverie SSH ROM Corpus: {root_slug} [{genre}/{project_tag} s{shard_index:02d}]",
                    out_dir=str(safe_default),
                    mount=False,
                    register_to_shelf=True,
                    priority="p2",
                )
                if isinstance(res, dict) and res.get("offline_degraded"):
                    engram_offline_in_tick = True
            if _is_preempted(res):
                return {
                    "status": "preempted_deferred",
                    "preempted": True,
                    "mod_id": mod_id,
                    "new_files": total_committed,
                    "bytes_written": total_written,
                    "genres_touched": genres_touched,
                    "shards_updated": shards_updated,
                }

            used_fallback = False
            mod_dir: Path | None = None
            if not _compile_failed(res) and isinstance(res, dict):
                safe_expected = safe_default.resolve(strict=False)
                for key in ("out_path", "output_path", "mod_dir", "path"):
                    raw = res.get(key)
                    if isinstance(raw, str) and raw:
                        cand = Path(raw).resolve(strict=False)
                        if cand == safe_expected and cand.is_dir() and not _is_foreign_mod_dir(cand):
                            mod_dir = cand
                            break
                if mod_dir is None and safe_expected.is_dir() and not _is_foreign_mod_dir(safe_expected):
                    mod_dir = safe_expected
            if mod_dir is None:
                fb_written = self._write_fallback_mod(safe_default, mod_id, digest, len(shard_batch))
                total_written += fb_written
                mod_dir = safe_default
                used_fallback = True

            self.governor.write_reverie_meta(
                mod_dir=mod_dir,
                mod_id=mod_id,
                lifecycle_tier="rom_corpus",
                source_episode_ids=[],
                importance_score=0.6,
                distribution_tier="private_local",
                extra_meta={
                    "root_slug": root_slug,
                    "genre": genre,
                    "project_tag": project_tag,
                    "shard_index": int(shard_index),
                },
            )
            self.governor.verify_pure_data_directory(mod_dir)

            now = time.time()
            for item in shard_batch:
                self.db.upsert_corpus_file(
                    path_key=item["path_key"],
                    root_slug=root_slug,
                    rel_path=item["rel_path"],
                    size_bytes=item["size_bytes"],
                    mtime_ns=item["mtime_ns"],
                    content_sha256=item["content_sha256"],
                    mod_id=mod_id,
                    excerpt_summary=item["excerpt_summary"],
                    ingested_at=now,
                    genre=genre,
                    project_tag=project_tag,
                    shard_index=shard_index,
                    search_tokens=extract_search_tokens(item["rel_path"], item["excerpt_summary"]),
                )

            size_bytes = _dir_size_bytes(mod_dir)
            total_size_bytes += size_bytes
            total_committed += len(shard_batch)
            used_fallback_any = used_fallback_any or used_fallback
            shards_updated.append(mod_id)
            genres_touched[genre] = genres_touched.get(genre, 0) + len(shard_batch)
            last_mod_id = mod_id
            last_mod_dir = str(mod_dir)

            self.db.record_mod_audit(
                action="ssh_rom_corpus_ingest",
                mod_id=mod_id,
                reason="ssh_rom_offline_fallback" if used_fallback else "ssh_rom_learn",
                bytes_delta=size_bytes,
                details={
                    "root_slug": root_slug,
                    "genre": genre,
                    "project_tag": project_tag,
                    "shard_index": int(shard_index),
                    "new_files": len(shard_batch),
                    "offline_fallback": used_fallback,
                },
            )

        return {
            "status": "ok",
            "mod_id": last_mod_id,
            "mod_dir": last_mod_dir,
            "new_files": total_committed,
            "offline_fallback": used_fallback_any,
            "size_bytes": total_size_bytes,
            "bytes_written": total_written,
            "genres_touched": genres_touched,
            "shards_updated": shards_updated,
        }

    def scan_once(
        self,
        *,
        force: bool = False,
        alias: str | None = None,
        timeout_sec: float = 12.0,
    ) -> dict[str, Any]:
        """有効な `remote_ssh_roots` を 1 ティック分読み取り専用スキャンする。"""
        if not self._scan_guard.acquire(blocking=False):
            return {
                "status": "busy",
                "processed_files": 0,
                "skipped_unchanged": 0,
                "bytes_written": 0,
                "root_results": [],
            }
        try:
            return self._set_last_scan_result(
                self._scan_once_locked(force=force, alias_filter=alias, timeout_sec=timeout_sec)
            )
        finally:
            self._scan_guard.release()

    def _scan_once_locked(
        self,
        *,
        force: bool,
        alias_filter: str | None,
        timeout_sec: float,
    ) -> dict[str, Any]:
        snap = self._freeze_snapshot()
        if snap is not None:
            return {
                "status": "frozen_disk_floor",
                "storage_freeze_active": True,
                "storage_freeze_reason": str(
                    getattr(snap, "storage_freeze_reason", "disk_below_hard_floor")
                ),
                "processed_files": 0,
                "skipped_unchanged": 0,
                "pruned_dirs": 0,
                "buckets_sampled": 0,
                "bytes_written": 0,
                "root_results": [],
            }

        raw_roots = list(getattr(self.config, "remote_ssh_roots", []) or [])
        targets = [
            e
            for e in raw_roots
            if e.get("enabled", True)
            and (alias_filter is None or e.get("alias") == alias_filter.strip().lower())
        ]
        if not targets:
            return {
                "status": "no_ssh_roots",
                "storage_freeze_active": False,
                "processed_files": 0,
                "skipped_unchanged": 0,
                "pruned_dirs": 0,
                "buckets_sampled": 0,
                "bytes_written": 0,
                "root_results": [],
            }

        max_files = int(self.config.max_files_per_tick)
        max_file_kb = int(self.config.max_file_kb)
        allowed_exts = [str(e).lower() for e in self.config.allowed_extensions]

        total_processed = 0
        total_skipped = 0
        total_pruned = 0
        total_buckets = 0
        bytes_written = 0
        mods_updated: list[dict[str, Any]] = []
        genres_touched_all: dict[str, int] = {}
        shards_updated_all: list[str] = []
        root_results: list[dict[str, Any]] = []
        now_mono = time.monotonic()

        for raw_entry in targets:
            try:
                entry = validate_remote_ssh_root(raw_entry)
            except SelfStudyConfigError as exc:
                root_results.append({"status": "invalid_config", "error": scrub_text_and_home(str(exc))})
                continue

            al = entry["alias"]
            root_slug = make_ssh_root_slug(al, entry["ssh_target"], entry["remote_path"])
            remote_user = _extract_remote_user(entry["ssh_target"])

            if not force and self._should_defer_for_mesh(entry):
                item_res = {"status": "deferred_remote_busy", "alias": al, "root_slug": root_slug}
                root_results.append(item_res)
                with self._lock:
                    self._last_alias_status[al] = item_res
                continue

            with self._lock:
                cooldown_until = self._offline_until.get(al, 0.0)
            if not force and now_mono < cooldown_until:
                item_res = {"status": "remote_offline_cooldown", "alias": al, "root_slug": root_slug}
                root_results.append(item_res)
                with self._lock:
                    self._last_alias_status[al] = item_res
                continue

            known_rows = self.db.list_corpus_files(root_slug, limit=_DIGEST_FETCH_LIMIT)
            known_files: dict[str, list[int]] = {}
            for r in known_rows:
                # 既存の rel_path（スクラブ前一致用には raw_rel がなくても、通常 rel_path で一致）
                known_files[str(r["rel_path"])] = [int(r["size_bytes"]), int(r["mtime_ns"])]

            with self.corpus_lock:
                b_cursor = int(self._bucket_cursor.get(root_slug, 0))

            inspector_cfg = {
                "mode": "scan",
                "remote_path": entry["remote_path"],
                "allowed_extensions": allowed_exts,
                "forbidden_extensions": sorted(FORBIDDEN_EXTENSIONS),
                "excluded_dirs": sorted(EXCLUDED_DIR_NAMES),
                "secret_patterns": list(SECRET_FILENAME_PATTERNS),
                "max_file_kb": max_file_kb,
                "max_files_per_tick": max_files,
                "bucket_cursor": b_cursor,
                "known_files": known_files,
            }

            parsed, res = self._invoke_inspector(
                alias=al,
                ssh_target=entry["ssh_target"],
                port=entry["port"],
                remote_os=entry["remote_os"],
                inspector_cfg=inspector_cfg,
                timeout_sec=timeout_sec,
            )

            if parsed is None:
                with self._lock:
                    self._offline_until[al] = time.monotonic() + self.offline_cooldown_sec
                item_res = {
                    "status": "remote_offline_skipped",
                    "alias": al,
                    "root_slug": root_slug,
                    "timed_out": bool(res.timed_out),
                }
                root_results.append(item_res)
                with self._lock:
                    self._last_alias_status[al] = item_res
                continue

            if not parsed.get("ok"):
                item_res = {
                    "status": "remote_invalid_path",
                    "alias": al,
                    "root_slug": root_slug,
                    "error": scrub_remote_text(str(parsed.get("error") or "invalid_path"), remote_user=remote_user),
                }
                root_results.append(item_res)
                with self._lock:
                    self._last_alias_status[al] = item_res
                continue

            with self._lock:
                self._offline_until.pop(al, None)

            skipped = int(parsed.get("skipped_unchanged") or 0)
            pruned = int(parsed.get("pruned_dirs") or 0)
            buckets_sampled = int(parsed.get("buckets_sampled") or 0)
            next_cursor = int(parsed.get("next_bucket_cursor") or 0)
            total_skipped += skipped
            total_pruned += pruned
            total_buckets += buckets_sampled

            raw_files = parsed.get("files") if isinstance(parsed.get("files"), list) else []
            batch: list[dict[str, Any]] = []
            for fitem in raw_files:
                if not isinstance(fitem, dict):
                    continue
                raw_rel = str(fitem.get("rel_path") or "").replace("\\", "/").strip("/")
                if not raw_rel:
                    continue
                clean_rel = _scrub_remote_rel_path(raw_rel, remote_user=remote_user)
                size_b = int(fitem.get("size_bytes") or 0)
                mtime_ns = int(fitem.get("mtime_ns") or 0)
                sha256 = str(fitem.get("sha256") or "")
                raw_text = str(fitem.get("text") or "")
                path_key = hashlib.sha256(f"{root_slug}:{raw_rel.lower()}".encode("utf-8")).hexdigest()
                existing_row = self.db.get_corpus_file(path_key)
                if (
                    existing_row is not None
                    and int(existing_row["size_bytes"]) == size_b
                    and int(existing_row["mtime_ns"]) == mtime_ns
                ):
                    total_skipped += 1
                    continue
                scrubbed = scrub_remote_text(raw_text, remote_user=remote_user)
                ext = os.path.splitext(clean_rel)[1].lower()
                extra_users = {remote_user} if remote_user else None
                genre, project_tag = classify_corpus_item(clean_rel, scrubbed, os_usernames=extra_users)
                batch.append(
                    {
                        "path_key": path_key,
                        "rel_path": clean_rel,
                        "size_bytes": size_b,
                        "mtime_ns": mtime_ns,
                        "content_sha256": sha256 or hashlib.sha256(raw_text.encode("utf-8")).hexdigest(),
                        "excerpt_summary": ReadOnlyCorpusLearner._summarize(scrubbed, ext, size_b, sha256),
                        "genre": genre,
                        "project_tag": project_tag,
                        "ingested_at": time.time(),
                    }
                )

            if not batch:
                item_res = {
                    "status": "ok",
                    "alias": al,
                    "root_slug": root_slug,
                    "processed_files": 0,
                    "skipped_unchanged": skipped,
                    "pruned_dirs": pruned,
                    "buckets_sampled": buckets_sampled,
                }
                root_results.append(item_res)
                with self._lock:
                    self._last_alias_status[al] = item_res
                continue

            # 書き込み直前のハードフロア再検査
            snap = self._freeze_snapshot()
            if snap is not None:
                return {
                    "status": "frozen_disk_floor",
                    "storage_freeze_active": True,
                    "storage_freeze_reason": str(
                        getattr(snap, "storage_freeze_reason", "disk_below_hard_floor")
                    ),
                    "processed_files": total_processed,
                    "skipped_unchanged": total_skipped,
                    "pruned_dirs": total_pruned,
                    "buckets_sampled": total_buckets,
                    "bytes_written": bytes_written,
                    "root_results": root_results,
                }

            outcome = self._crystallize_root(root_slug, batch)
            bytes_written += int(outcome.get("bytes_written", 0))
            if outcome.get("status") == "preempted_deferred":
                total_processed += int(outcome.get("new_files") or 0)
                for g_k, g_v in (outcome.get("genres_touched") or {}).items():
                    genres_touched_all[g_k] = genres_touched_all.get(g_k, 0) + int(g_v)
                for s_id in outcome.get("shards_updated") or []:
                    if s_id not in shards_updated_all:
                        shards_updated_all.append(s_id)
                return {
                    "status": "preempted_deferred",
                    "preempted": True,
                    "storage_freeze_active": False,
                    "processed_files": total_processed,
                    "skipped_unchanged": total_skipped,
                    "pruned_dirs": total_pruned,
                    "buckets_sampled": total_buckets,
                    "bytes_written": bytes_written,
                    "mods_updated": mods_updated,
                    "genres_touched": genres_touched_all,
                    "shards_updated": shards_updated_all,
                    "root_results": root_results,
                }
            if outcome.get("status") == "ok":
                total_processed += int(outcome.get("new_files", 0))
                mods_updated.append(outcome)
                for g_k, g_v in (outcome.get("genres_touched") or {}).items():
                    genres_touched_all[g_k] = genres_touched_all.get(g_k, 0) + int(g_v)
                for s_id in outcome.get("shards_updated") or []:
                    if s_id not in shards_updated_all:
                        shards_updated_all.append(s_id)
                with self.corpus_lock:
                    self._bucket_cursor[root_slug] = next_cursor
                    self._save_cursors()
            item_res = {
                "status": str(outcome.get("status") or "error"),
                "alias": al,
                "linked_mesh_node": str(entry.get("linked_mesh_node") or ""),
                "root_slug": root_slug,
                "processed_files": int(outcome.get("new_files", 0)),
                "skipped_unchanged": skipped,
                "pruned_dirs": pruned,
                "buckets_sampled": buckets_sampled,
                "mod_id": outcome.get("mod_id"),
                "genres_touched": dict(outcome.get("genres_touched") or {}),
                "shards_updated": list(outcome.get("shards_updated") or []),
            }
            root_results.append(item_res)
            with self._lock:
                self._last_alias_status[al] = item_res

        if mods_updated:
            self.engram.configure_mods_shelf(
                add_shelf_dir=str(self.managed_mods_dir.resolve()),
                rescan=True,
            )

        overall_status = "ok"
        if root_results and all(r.get("status") == "deferred_remote_busy" for r in root_results):
            overall_status = "deferred_remote_busy"
        elif root_results and all(
            r.get("status") in ("remote_offline_skipped", "remote_offline_cooldown")
            for r in root_results
        ):
            overall_status = str(root_results[0]["status"])

        return {
            "status": overall_status,
            "storage_freeze_active": False,
            "processed_files": total_processed,
            "skipped_unchanged": total_skipped,
            "pruned_dirs": total_pruned,
            "buckets_sampled": total_buckets,
            "bytes_written": bytes_written,
            "mods_updated": mods_updated,
            "genres_touched": genres_touched_all,
            "shards_updated": shards_updated_all,
            "root_results": root_results,
        }


__all__ = [
    "SshCommandResult",
    "SshRemoteCorpusLearner",
    "SshTransport",
    "SubprocessOpenSshTransport",
    "_REMOTE_READONLY_INSPECTOR_PY",
    "build_inspector_payload",
    "resolve_ssh_binary",
    "scrub_remote_text",
]
