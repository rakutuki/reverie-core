"""読み取り専用コーパス自律学習（ROM 専クロール → スクラブ済みダイジェスト → 純粋データ .aimod）。

学習対象ルート（study_roots）配下は `os.scandir(follow_symlinks=False)` と `open(..., 'rb')`
のみで走査し、ルート内へは 1 バイトも書き込まない・作成しない・タッチしない。
生成物（ステージング Markdown / .aimod）は `runtime/` と `runtime/managed_mods/` にのみ出力する。
依存は Python 標準ライブラリのみ（スキャン対象外の Win32 依存なし）。
"""

from __future__ import annotations

import fnmatch
import getpass
import hashlib
import json
import os
import re
import stat
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from reverie.memory.corpus_taxonomy import (
    classify_corpus_item,
    extract_search_tokens,
    make_shard_mod_id,
)
from reverie.memory.self_study_config import (
    SelfStudyConfigError,
    _FORBIDDEN_EXTENSIONS as FORBIDDEN_EXTENSIONS,
    is_protected_skip_dir,
    make_root_slug,
    validate_study_root,
)
from reverie.senses.privacy_filter import scrub_sensitive_text

EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "target",
        "bin",
        "obj",
        "build",
        "dist",
        "runtime",
        ".trash",
        "appdata",
        "$recycle.bin",
        "system volume information",
        "recovery",
        "perflogs",
        "msocache",
        ".ssh",
        ".aws",
        ".gnupg",
        ".kube",
        ".azure",
        ".docker",
        ".pki",
        ".vs",
        ".idea",
        ".vscode-test",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".cache",
        ".npm",
        ".pnpm-store",
        ".yarn",
        ".nuget",
        ".cargo",
        ".rustup",
        ".gradle",
        ".m2",
        "site-packages",
        "bower_components",
        ".next",
        ".nuxt",
        ".turbo",
        "coverage",
        "htmlcov",
    }
)

SECRET_FILENAME_PATTERNS: tuple[str, ...] = (
    ".env*",
    "*secret*",
    "*credential*",
    "*password*",
    "*token*",
    "id_rsa*",
    "id_ed25519*",
    "*.pem",
    "*.key",
    "*.pfx",
    "*.kdbx",
    "*.sqlite*",
    "*.db*",
    "appsettings*.json",
    "hosts.yml",
    "kubeconfig*",
    "*.tfvars",
)

_RESERVED_DEVICE_NAMES: frozenset[str] = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_SHORTNAME_RE = re.compile(r"~\d+(?:\.|$)")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)
_SYMBOL_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?"
    r"(?:(?:public|private|protected|internal|static|abstract|sealed|partial|async)\s+)*"
    r"(?:class|def|function|interface|enum|struct|func|record)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.MULTILINE,
)
_DOC_EXTENSIONS: frozenset[str] = frozenset({".md", ".txt", ".rst"})
_WS_RE = re.compile(r"\s+")
_SLUG_VALID_RE = re.compile(r"^[a-z0-9_]{1,64}$")

_EXCERPT_MAX_CHARS = 600
_HEADING_MAX_COUNT = 8
_SYMBOL_MAX_COUNT = 12
_DIGEST_MAX_ENTRIES = 500
_DIGEST_FETCH_LIMIT = 5000
_MAX_DIGEST_CHARS_PER_SHARD = 96_000
_REJECT_CACHE_MAX = 20000
_BINARY_SNIFF_BYTES = 8192
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


# --- 共通ヘルパー（preference_profiler からも再利用） ---


def _os_username_set() -> frozenset[str]:
    names: set[str] = set()
    try:
        u = getpass.getuser().strip().lower()
        if u:
            names.add(u)
    except Exception:
        pass
    try:
        hn = Path.home().resolve(strict=False).name.strip().lower()
        if hn:
            names.add(hn)
    except (OSError, RuntimeError):
        pass
    return frozenset(names)


def _scrub_rel_path(rel_posix: str) -> str:
    """C:\\ や C:\\Users 広域走査時の相対パスに含まれる OS ユーザー名セグメントをマスクする。"""
    norm = str(rel_posix or "").replace("\\", "/").strip("/")
    if not norm:
        return norm
    users = _os_username_set()
    parts = norm.split("/")
    out_parts: list[str] = []
    i = 0
    while i < len(parts):
        seg = parts[i]
        low = seg.lower()
        if low == "users" and i + 1 < len(parts) and parts[i + 1].lower() in users:
            out_parts.append("<USER_HOME>")
            i += 2
            continue
        if i == 0 and low in users:
            out_parts.append("<USER_HOME>")
            i += 1
            continue
        if low in users:
            out_parts.append("<USER_DIR>")
            i += 1
            continue
        out_parts.append(seg)
        i += 1
    return scrub_text_and_home("/".join(out_parts))


def scrub_text_and_home(text: str) -> str:
    """OS ユーザーホームパス（区切り・大文字小文字の差異を含む）と秘密情報をマスクする。"""
    out = str(text) if text is not None else ""
    if not out:
        return out
    try:
        home = str(Path.home())
    except (RuntimeError, OSError):
        home = ""
    if home:
        back = home.replace("/", "\\")
        fwd = home.replace("\\", "/")
        variants = {home, back, fwd, back.replace("\\", "\\\\")}
        for variant in sorted((v for v in variants if v), key=len, reverse=True):
            out = re.sub(re.escape(variant), "<USER_HOME>", out, flags=re.IGNORECASE)
    for uname in sorted(_os_username_set(), key=len, reverse=True):
        out = re.sub(
            r"(?i)(?:^|(?<=[\s\"'(]))users[\\/]" + re.escape(uname) + r"(?=$|[\\/\"'\s)])",
            "<USER_HOME>",
            out,
        )
    return scrub_sensitive_text(out)


def _atomic_write_text(path: Path, text: str) -> int:
    """UTF-8（LF）でアトミックに書き込み、書き込みバイト数を返す。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    tmp_path = path.with_name(f".{path.name}.tmp")
    with tmp_path.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, path)
    return len(data)


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file() and not item.is_symlink():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def _is_preempted(res: Any) -> bool:
    if not isinstance(res, dict):
        return False
    return res.get("preempted") is True or str(res.get("status", "")).lower() == "preempted"


def _compile_failed(res: Any) -> bool:
    if not isinstance(res, dict):
        return True
    if res.get("offline_degraded"):
        return True
    if res.get("ok") is False:
        return True
    if str(res.get("status", "")).lower() in ("error", "failed", "offline_degraded"):
        return True
    http_code = res.get("http_status")
    return isinstance(http_code, int) and http_code >= 400


def _freeze_result(snap: Any, processed: int = 0, skipped_unchanged: int = 0, written: int = 0) -> dict[str, Any]:
    return {
        "status": "frozen_disk_floor",
        "storage_freeze_active": True,
        "storage_freeze_reason": str(getattr(snap, "storage_freeze_reason", "disk_below_hard_floor")),
        "processed_files": int(processed),
        "skipped_unchanged": int(skipped_unchanged),
        "pruned_dirs": 0,
        "buckets_sampled": 0,
        "bytes_written": int(written),
        "genres_touched": {},
        "shards_updated": [],
    }


def _is_foreign_mod_dir(mod_dir: Path) -> bool:
    """既存ディレクトリが reverie-core 著でない（上書き禁止対象）かを判定する。"""
    if not mod_dir.exists():
        return False
    if not mod_dir.is_dir():
        return True
    meta_path = mod_dir / "reverie_meta.json"
    if meta_path.is_file():
        try:
            with meta_path.open("r", encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            return True
        return not (isinstance(meta, dict) and meta.get("authored_by") == "reverie-core")
    try:
        return any(mod_dir.iterdir())
    except OSError:
        return True


class ReadOnlyCorpusLearner:
    """study_roots を読み取り専用で走査し、差分のみをスクラブ済み .aimod へ結晶化する。"""

    def __init__(
        self,
        config: Any,
        db: Any,
        engram: Any,
        governor: Any,
        telemetry: Any,
        runtime_dir: Path,
        managed_mods_dir: Path,
    ) -> None:
        self.config = config
        self.db = db
        self.engram = engram
        self.governor = governor
        self.telemetry = telemetry
        self.runtime_dir = Path(runtime_dir)
        self.managed_mods_dir = Path(managed_mods_dir)
        self._lock = threading.RLock()
        self._scan_guard = threading.Lock()
        self.corpus_lock = threading.RLock()
        self._last_scan_result: dict[str, Any] = {}
        self._rejected_cache: dict[str, tuple[int, int]] = {}
        self._bucket_cursor: dict[str, int] = {}
        self._root_cursor: int = 0
        self._load_cursors()

    def _cursors_path(self) -> Path:
        return self.runtime_dir / "rom_staging" / "cursors.json"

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
        rc = raw.get("root_cursor")
        if isinstance(rc, int) and rc >= 0:
            self._root_cursor = rc

    def _save_cursors(self) -> None:
        if self._freeze_snapshot() is not None:
            return
        with self.corpus_lock:
            payload = {
                "root_cursor": int(self._root_cursor),
                "buckets": {
                    k: int(v)
                    for k, v in sorted(self._bucket_cursor.items())
                    if isinstance(v, int) and v >= 0
                },
            }
        try:
            _atomic_write_text(self._cursors_path(), json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        except OSError:
            pass

    def forget_root_state(self, root_slug: str) -> None:
        """忘却されたルートのキャッシュと巡回カーソルを安全に消去する（凍結中は書き込まない）。"""
        with self.corpus_lock:
            self._rejected_cache.clear()
            removed = self._bucket_cursor.pop(root_slug, None) is not None
            if removed and self._cursors_path().is_file():
                self._save_cursors()

    # --- 状態 ---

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

    def get_status_summary(self) -> dict[str, Any]:
        """HUD / API 向けの学習状況サマリ（ルートの絶対パスは含めずスラッグのみ）。"""
        roots = list(getattr(self.config, "study_roots", []) or [])
        slugs = [make_root_slug(r) for r in roots]
        counts = self.db.count_corpus_files_by_root()
        return {
            "enabled": bool(getattr(self.config, "enabled", False)),
            "study_root_count": len(roots),
            "root_slugs": slugs,
            "indexed_files_by_root": counts,
            "indexed_files_total": int(sum(counts.values())),
            "last_scan_result": self.last_scan_result,
        }

    # --- Guard 1 / 2: パス・ファイル名検査 ---

    @staticmethod
    def _is_unsafe_name(name: str) -> bool:
        if _SHORTNAME_RE.search(name):
            return True
        base = name.split(".", 1)[0].rstrip(" ").upper()
        return base in _RESERVED_DEVICE_NAMES

    @staticmethod
    def _is_secret_filename(name: str) -> bool:
        lowered = name.lower()
        return any(fnmatch.fnmatchcase(lowered, pat) for pat in SECRET_FILENAME_PATTERNS)

    @staticmethod
    def _is_reparse_entry(entry: os.DirEntry[str], st: os.stat_result) -> bool:
        try:
            if entry.is_symlink():
                return True
        except OSError:
            return True
        is_junction = getattr(entry, "is_junction", None)
        if callable(is_junction):
            try:
                if is_junction():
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
        return bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)

    def _skip_dir_paths(self) -> set[Path]:
        skip: set[Path] = set()
        for p in (self.runtime_dir, self.managed_mods_dir):
            try:
                skip.add(p.resolve(strict=False))
            except OSError:
                continue
        return skip

    def _should_skip_child_dir(
        self,
        entry: os.DirEntry[str],
        resolved_root: Path,
        skip_dirs: set[Path],
    ) -> tuple[bool, Path | None]:
        """子ディレクトリ進入前に O(1) で除外・保護判定を行う。スキップ時は (True, None) を返す。"""
        if entry.name.lower() in EXCLUDED_DIR_NAMES:
            return True, None
        full_dir = Path(entry.path)
        try:
            resolved_dir = full_dir.resolve(strict=False)
        except OSError:
            return True, None
        if not resolved_dir.is_relative_to(resolved_root):
            return True, None
        if resolved_dir in skip_dirs:
            return True, None
        if is_protected_skip_dir(resolved_dir, self.runtime_dir, study_root=resolved_root):
            return True, None
        return False, full_dir

    def _entry_to_candidate(
        self,
        entry: os.DirEntry[str],
        st: os.stat_result,
        resolved_root: Path,
        allowed_exts: frozenset[str],
        max_bytes: int,
        stats: dict[str, int],
    ) -> tuple[Path, str, int, int] | None:
        """通常ファイル 1 件を Guard 1-3 で検査して候補タプルを返す。"""
        name = entry.name
        if self._is_secret_filename(name):
            stats["rejected"] += 1
            return None
        ext = os.path.splitext(name)[1].lower()
        if ext not in allowed_exts or ext in FORBIDDEN_EXTENSIONS:
            return None
        size_bytes = int(st.st_size)
        if size_bytes <= 0 or size_bytes > max_bytes:
            return None
        try:
            resolved = Path(entry.path).resolve(strict=False)
        except OSError:
            return None
        if not resolved.is_relative_to(resolved_root):
            stats["rejected"] += 1
            return None
        rel_posix = resolved.relative_to(resolved_root).as_posix()
        return resolved, rel_posix, size_bytes, int(st.st_mtime_ns)

    def _iter_subtree_files(
        self,
        resolved_root: Path,
        start_dir: Path,
        allowed_exts: frozenset[str],
        max_bytes: int,
        stats: dict[str, int],
        skip_dirs: set[Path],
    ) -> Iterator[tuple[Path, str, int, int]]:
        """1 つのトップレベル・サブディレクトリ配下を遅延走査する（保護・キャッシュ枝は O(1) スキップ）。"""
        stack: list[Path] = [start_dir]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as it:
                    entries = sorted(it, key=lambda e: e.name.lower())
            except OSError:
                continue
            sub_dirs: list[Path] = []
            for entry in entries:
                name = entry.name
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                is_dir = stat.S_ISDIR(st.st_mode)
                if self._is_unsafe_name(name):
                    stats["rejected"] += 1
                    if is_dir:
                        stats["pruned_dirs"] += 1
                    continue
                if self._is_reparse_entry(entry, st):
                    stats["rejected"] += 1
                    if is_dir:
                        stats["pruned_dirs"] += 1
                    continue
                if is_dir:
                    skip, full_dir = self._should_skip_child_dir(entry, resolved_root, skip_dirs)
                    if skip or full_dir is None:
                        stats["pruned_dirs"] += 1
                        continue
                    sub_dirs.append(full_dir)
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                cand = self._entry_to_candidate(entry, st, resolved_root, allowed_exts, max_bytes, stats)
                if cand is not None:
                    yield cand
            stack.extend(reversed(sub_dirs))

    def _build_root_buckets(
        self,
        resolved_root: Path,
        allowed_exts: frozenset[str],
        max_bytes: int,
        stats: dict[str, int],
        skip_dirs: set[Path],
    ) -> list[tuple[str, Iterator[tuple[Path, str, int, int]]]]:
        """1 ルートを直下ファイルバケット '.' + 各トップレベル対象サブフォルダバケットへ分割する。"""
        try:
            with os.scandir(resolved_root) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            return []

        root_files: list[tuple[Path, str, int, int]] = []
        sub_dirs: list[tuple[str, Path]] = []
        for entry in entries:
            name = entry.name
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            is_dir = stat.S_ISDIR(st.st_mode)
            if self._is_unsafe_name(name):
                stats["rejected"] += 1
                if is_dir:
                    stats["pruned_dirs"] += 1
                continue
            if self._is_reparse_entry(entry, st):
                stats["rejected"] += 1
                if is_dir:
                    stats["pruned_dirs"] += 1
                continue
            if is_dir:
                skip, full_dir = self._should_skip_child_dir(entry, resolved_root, skip_dirs)
                if skip or full_dir is None:
                    stats["pruned_dirs"] += 1
                    continue
                sub_dirs.append((name.lower(), full_dir))
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            cand = self._entry_to_candidate(entry, st, resolved_root, allowed_exts, max_bytes, stats)
            if cand is not None:
                root_files.append(cand)

        buckets: list[tuple[str, Iterator[tuple[Path, str, int, int]]]] = []
        if root_files:
            buckets.append((".", iter(root_files)))
        for sub_name, sub_dir in sub_dirs:
            buckets.append(
                (
                    sub_name,
                    self._iter_subtree_files(
                        resolved_root, sub_dir, allowed_exts, max_bytes, stats, skip_dirs
                    ),
                )
            )
        return buckets

    def _iter_candidates(
        self,
        resolved_root: Path,
        allowed_exts: frozenset[str],
        max_bytes: int,
        stats: dict[str, int],
    ) -> Iterator[tuple[Path, str, int, int]]:
        """互換ヘルパー: トップレベルバケットをラウンドロビン順に遅延列挙する。"""
        stats.setdefault("pruned_dirs", 0)
        skip_dirs = self._skip_dir_paths()
        buckets = self._build_root_buckets(resolved_root, allowed_exts, max_bytes, stats, skip_dirs)
        active = list(buckets)
        pos = 0
        while active:
            _bname, b_iter = active[pos]
            try:
                yield next(b_iter)
                pos = (pos + 1) % len(active)
            except StopIteration:
                active.pop(pos)
                if active:
                    pos %= len(active)

    # --- Guard 3 / 4: 読み取り・スクラブ・要約 ---

    @staticmethod
    def _read_pure_utf8(resolved: Path, max_bytes: int) -> tuple[bytes, str] | None:
        """純 UTF-8 テキストのみ受理する（NUL バイト・サイズ超過・デコード失敗は None）。"""
        try:
            with open(resolved, "rb") as fh:  # noqa: PTH123 - 厳格に rb のみ
                data = fh.read(max_bytes + 1)
        except OSError:
            return None
        if not data or len(data) > max_bytes:
            return None
        if b"\x00" in data[:_BINARY_SNIFF_BYTES]:
            return None
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return None
        return data, text.lstrip("\ufeff")

    @staticmethod
    def _summarize(scrubbed: str, ext: str, size_bytes: int, sha256: str) -> str:
        headings: list[str] = []
        symbols: list[str] = []
        if ext in _DOC_EXTENSIONS:
            for m in _HEADING_RE.finditer(scrubbed):
                title = _WS_RE.sub(" ", m.group(1)).strip()[:80]
                if title and title not in headings:
                    headings.append(title)
                if len(headings) >= _HEADING_MAX_COUNT:
                    break
        else:
            for m in _SYMBOL_RE.finditer(scrubbed):
                sym = m.group(1)
                if sym not in symbols:
                    symbols.append(sym)
                if len(symbols) >= _SYMBOL_MAX_COUNT:
                    break
        excerpt = _WS_RE.sub(" ", scrubbed).strip()[:_EXCERPT_MAX_CHARS]
        lines = [f"- size: {size_bytes} bytes / sha256: {sha256[:12]}"]
        if headings:
            lines.append(f"- headings: {'; '.join(headings)}")
        if symbols:
            lines.append(f"- symbols: {', '.join(symbols)}")
        lines.append(f"- excerpt: {excerpt}")
        return "\n".join(lines)

    def _freeze_snapshot(self) -> Any | None:
        """telemetry をサンプリングし、ハードフロア凍結中ならそのスナップショットを返す。"""
        if self.telemetry is None:
            return None
        snap = self.telemetry.sample()
        if getattr(snap, "storage_freeze_active", False):
            return snap
        return None

    # --- ダイジェスト構築・結晶化 ---

    @staticmethod
    def _build_digest(root_slug: str, entries: list[dict[str, Any]]) -> str:
        merged: dict[str, dict[str, Any]] = {}
        for item in entries:
            merged[str(item["path_key"])] = item
        ordered = sorted(
            merged.values(), key=lambda e: float(e.get("ingested_at", 0.0)), reverse=True
        )[:_DIGEST_MAX_ENTRIES]
        ordered.sort(key=lambda e: (str(e["rel_path"]), str(e["path_key"])))
        lines: list[str] = [
            f"# Reverie ROM Corpus Digest: {root_slug}",
            "",
            f"- Indexed files in digest: {len(ordered)}",
            f"- Generated at: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
            "- Source: read-only scrubbed excerpts (no raw files retained)",
            "",
            "## Files",
            "",
        ]
        for item in ordered:
            block = f"### {item['rel_path']}\n{item.get('excerpt_summary', '')}\n"
            if sum(len(x) + 1 for x in lines) + len(block) > _MAX_DIGEST_CHARS_PER_SHARD and len(lines) > 8:
                break
            lines.append(f"### {item['rel_path']}")
            lines.append(str(item.get("excerpt_summary", "")))
            lines.append("")
        return scrub_text_and_home("\n".join(lines))

    def _resolve_compiled_dir(self, res: dict[str, Any], default_dir: Path) -> Path | None:
        safe_expected = default_dir.resolve(strict=False)
        for key in ("out_path", "output_path", "mod_dir", "path"):
            raw = res.get(key)
            if not raw or not isinstance(raw, str):
                continue
            cand = Path(raw).resolve(strict=False)
            if cand == safe_expected and cand.is_dir() and not _is_foreign_mod_dir(cand):
                return cand
        if safe_expected.is_dir() and not _is_foreign_mod_dir(safe_expected):
            return safe_expected
        return None

    def _write_fallback_mod(self, mod_dir: Path, mod_id: str, digest: str, file_count: int) -> int:
        safe_dir = self.governor.assert_path_in_vault(mod_dir)
        safe_dir.mkdir(parents=True, exist_ok=True)
        written = _atomic_write_text(safe_dir / "knowledge.md", digest)
        manifest = {
            "mod_id": mod_id,
            "display_name": f"Reverie ROM Corpus: {mod_id}",
            "source": "rom_corpus_learner",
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
        """1 ルート分のバッチをステージング → コンパイル → 純粋データ検証 → インデックス確定まで実行する。"""
        with self.corpus_lock:
            active_slugs = {
                make_root_slug(r) for r in (getattr(self.config, "study_roots", []) or [])
            }
            if root_slug not in active_slugs:
                return {"status": "root_forgotten", "mod_id": f"reverie.rom.{root_slug}", "bytes_written": 0}
            return self._crystallize_root_locked(root_slug, batch)

    def _assign_batch_shards(
        self,
        root_slug: str,
        batch: list[dict[str, Any]],
    ) -> dict[tuple[str, str, int], list[dict[str, Any]]]:
        """バッチ内ファイルを (genre, project_tag, shard_index) マイクロシャードへ安定割り当てする。"""
        max_files = max(5, int(getattr(self.config, "max_files_per_shard", 40) or 40))
        max_chars = _MAX_DIGEST_CHARS_PER_SHARD
        shard_groups: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
        # (genre, project_tag) -> [cur_shard_idx, cur_files, cur_chars]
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
                return _freeze_result(snap, total_committed, 0, total_written)

            mod_id = make_shard_mod_id(root_slug, genre, project_tag, shard_index)
            default_mod_dir = self.managed_mods_dir / f"{mod_id}.aimod"
            safe_default = self.governor.assert_path_in_vault(default_mod_dir)
            if _is_foreign_mod_dir(safe_default):
                return {"status": "foreign_mod_protected", "mod_id": mod_id, "bytes_written": total_written}

            existing = self.db.list_corpus_shard_files(
                root_slug, genre, project_tag, shard_index, limit=max(500, max_files + 50)
            )
            digest = self._build_digest(f"{root_slug}/{genre}/{project_tag}/s{shard_index:02d}", [*existing, *shard_batch])

            staging_path = staging_dir / f"{root_slug}.{genre}.{project_tag}.s{shard_index:02d}.md"
            written = _atomic_write_text(staging_path, digest)
            total_written += written

            if engram_offline_in_tick:
                res: Any = {"status": "offline_degraded", "offline_degraded": True}
            else:
                res = self.engram.compile_mod(
                    source_path=str(staging_path),
                    mod_id=mod_id,
                    display_name=f"Reverie ROM Corpus: {root_slug} [{genre}/{project_tag} s{shard_index:02d}]",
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
            if not _compile_failed(res):
                mod_dir = self._resolve_compiled_dir(res, safe_default)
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
                action="rom_corpus_ingest",
                mod_id=mod_id,
                reason="rom_corpus_offline_fallback" if used_fallback else "rom_corpus_learn",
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

    # --- メインエントリ ---

    def scan_once(self) -> dict[str, Any]:
        """1 ティック分の差分走査を実行する（呼び出し側が enabled / idle 条件を判断する）。"""
        if not self._scan_guard.acquire(blocking=False):
            return {
                "status": "busy",
                "processed_files": 0,
                "skipped_unchanged": 0,
                "pruned_dirs": 0,
                "buckets_sampled": 0,
                "bytes_written": 0,
            }
        try:
            return self._set_last_scan_result(self._scan_once_locked())
        finally:
            self._scan_guard.release()

    def _scan_once_locked(self) -> dict[str, Any]:
        snap = self._freeze_snapshot()
        if snap is not None:
            return _freeze_result(snap)

        max_files = int(self.config.max_files_per_tick)
        max_bytes = int(self.config.max_file_kb) * 1024
        allowed_exts = frozenset(str(e).lower() for e in self.config.allowed_extensions)

        stats = {"rejected": 0, "pruned_dirs": 0}
        skipped_unchanged = 0
        errors: list[dict[str, Any]] = []
        batches: dict[str, list[dict[str, Any]]] = {}
        processed = 0
        truncated = False
        roots_scanned = 0
        sampled_buckets: set[tuple[str, str]] = set()
        skip_dirs = self._skip_dir_paths()

        configured_roots = list(self.config.study_roots)
        with self.corpus_lock:
            root_cursor_snap = self._root_cursor
            bucket_cursors_snap = dict(self._bucket_cursor)
        if configured_roots:
            root_start = root_cursor_snap % len(configured_roots)
            ordered_roots = configured_roots[root_start:] + configured_roots[:root_start]
        else:
            ordered_roots = []

        # 各ルートのトップレベル・バケットリングを構築し、ルート間＆バケット間ともにラウンドロビン巡回する
        root_rings: list[dict[str, Any]] = []
        for raw_root in ordered_roots:
            try:
                resolved_root = validate_study_root(raw_root, self.runtime_dir)
            except SelfStudyConfigError as exc:
                label = hashlib.sha256(str(raw_root).lower().encode("utf-8", "replace")).hexdigest()[:8]
                errors.append({"root": label, "error": scrub_text_and_home(str(exc))})
                continue
            root_slug = make_root_slug(resolved_root)
            roots_scanned += 1
            buckets = self._build_root_buckets(resolved_root, allowed_exts, max_bytes, stats, skip_dirs)
            if not buckets:
                continue
            total_buckets = len(buckets)
            b_start = bucket_cursors_snap.get(root_slug, 0) % total_buckets
            indexed_buckets = [(i, buckets[i][0], buckets[i][1]) for i in range(total_buckets)]
            active_buckets = indexed_buckets[b_start:] + indexed_buckets[:b_start]
            root_rings.append(
                {
                    "root_slug": root_slug,
                    "total_buckets": total_buckets,
                    "active": active_buckets,
                    "pos": 0,
                }
            )

        pending_bucket_cursors: dict[str, int] = {}
        r_pos = 0
        while root_rings and processed < max_files:
            ring = root_rings[r_pos]
            active = ring["active"]
            root_slug = ring["root_slug"]
            total_buckets = ring["total_buckets"]
            got_file_for_root = False

            while active and not got_file_for_root:
                b_pos = ring["pos"] % len(active)
                orig_idx, bucket_name, bucket_iter = active[b_pos]
                exhausted = False
                while True:
                    try:
                        resolved, rel_posix, size_bytes, mtime_ns = next(bucket_iter)
                    except StopIteration:
                        exhausted = True
                        break
                    path_key = hashlib.sha256(str(resolved).lower().encode("utf-8")).hexdigest()
                    row = self.db.get_corpus_file(path_key)
                    if (
                        row is not None
                        and int(row["size_bytes"]) == size_bytes
                        and int(row["mtime_ns"]) == mtime_ns
                    ):
                        skipped_unchanged += 1
                        continue
                    with self.corpus_lock:
                        rejected_sig = self._rejected_cache.get(path_key)
                    if rejected_sig == (size_bytes, mtime_ns):
                        continue
                    loaded = self._read_pure_utf8(resolved, max_bytes)
                    if loaded is None:
                        stats["rejected"] += 1
                        with self.corpus_lock:
                            if len(self._rejected_cache) >= _REJECT_CACHE_MAX:
                                self._rejected_cache.clear()
                            self._rejected_cache[path_key] = (size_bytes, mtime_ns)
                        continue
                    data, text = loaded
                    sha256 = hashlib.sha256(data).hexdigest()
                    scrubbed = scrub_text_and_home(text)
                    ext = os.path.splitext(resolved.name)[1].lower()
                    clean_rel = _scrub_rel_path(rel_posix)
                    genre, project_tag = classify_corpus_item(clean_rel, scrubbed)
                    batches.setdefault(root_slug, []).append(
                        {
                            "path_key": path_key,
                            "rel_path": clean_rel,
                            "size_bytes": size_bytes,
                            "mtime_ns": mtime_ns,
                            "content_sha256": sha256,
                            "excerpt_summary": self._summarize(scrubbed, ext, size_bytes, sha256),
                            "genre": genre,
                            "project_tag": project_tag,
                            "ingested_at": time.time(),
                        }
                    )
                    sampled_buckets.add((root_slug, bucket_name))
                    processed += 1
                    pending_bucket_cursors[root_slug] = (orig_idx + 1) % total_buckets
                    ring["pos"] = (b_pos + 1) % len(active)
                    got_file_for_root = True
                    break
                if exhausted:
                    active.pop(b_pos)
                    if active:
                        ring["pos"] = b_pos % len(active)

            if not active:
                root_rings.pop(r_pos)
                if root_rings:
                    r_pos %= len(root_rings)
            else:
                r_pos = (r_pos + 1) % len(root_rings)

        if processed >= max_files and root_rings:
            truncated = True

        committed = 0
        bytes_written = 0
        mods_updated: list[dict[str, Any]] = []
        genres_touched_all: dict[str, int] = {}
        shards_updated_all: list[str] = []
        offline_fallback_used = False
        committed_roots: set[str] = set()

        def _commit_cursors_and_shelf() -> Any:
            if committed_roots:
                with self.corpus_lock:
                    active_slugs = {
                        make_root_slug(r) for r in (getattr(self.config, "study_roots", []) or [])
                    }
                    for s_slug in committed_roots & active_slugs:
                        if s_slug in pending_bucket_cursors:
                            self._bucket_cursor[s_slug] = pending_bucket_cursors[s_slug]
                    if configured_roots:
                        self._root_cursor = (self._root_cursor + 1) % len(configured_roots)
                    self._save_cursors()
            if mods_updated:
                return self.engram.configure_mods_shelf(
                    add_shelf_dir=str(self.managed_mods_dir.resolve()),
                    rescan=True,
                )
            return None

        for root_slug, batch in batches.items():
            # 書き込み直前の再検査: 凍結中ならステージング/.aimod を 1 バイトも書かない。
            snap = self._freeze_snapshot()
            if snap is not None:
                return _freeze_result(snap, committed, skipped_unchanged, bytes_written)
            try:
                outcome = self._crystallize_root(root_slug, batch)
            except (OSError, ValueError, PermissionError) as exc:
                errors.append({"root": root_slug, "error": scrub_text_and_home(str(exc))})
                continue
            bytes_written += int(outcome.get("bytes_written", 0))
            status = outcome.get("status")
            if status == "preempted_deferred":
                committed += int(outcome.get("new_files") or 0)
                for g_k, g_v in (outcome.get("genres_touched") or {}).items():
                    genres_touched_all[g_k] = genres_touched_all.get(g_k, 0) + int(g_v)
                for s_id in outcome.get("shards_updated") or []:
                    if s_id not in shards_updated_all:
                        shards_updated_all.append(s_id)
                _commit_cursors_and_shelf()
                committed_buckets = sum(1 for rs, _ in sampled_buckets if rs in committed_roots)
                return {
                    "status": "preempted_deferred",
                    "preempted": True,
                    "storage_freeze_active": False,
                    "processed_files": committed,
                    "skipped_unchanged": skipped_unchanged,
                    "rejected_files": stats["rejected"],
                    "pruned_dirs": stats["pruned_dirs"],
                    "buckets_sampled": committed_buckets,
                    "bytes_written": bytes_written,
                    "mods_updated": mods_updated,
                    "genres_touched": genres_touched_all,
                    "shards_updated": shards_updated_all,
                    "deferred_root": root_slug,
                    "errors": errors,
                }
            if status == "frozen_disk_floor":
                return _freeze_result(self.telemetry.sample(), committed, skipped_unchanged, bytes_written)
            if status != "ok":
                errors.append({"root": root_slug, "error": str(status)})
                continue
            committed += int(outcome["new_files"])
            committed_roots.add(root_slug)
            offline_fallback_used = offline_fallback_used or bool(outcome["offline_fallback"])
            for g_k, g_v in (outcome.get("genres_touched") or {}).items():
                genres_touched_all[g_k] = genres_touched_all.get(g_k, 0) + int(g_v)
            for s_id in outcome.get("shards_updated") or []:
                if s_id not in shards_updated_all:
                    shards_updated_all.append(s_id)
            mods_updated.append(outcome)

        shelf_sync = _commit_cursors_and_shelf()

        return {
            "status": "ok",
            "storage_freeze_active": False,
            "roots_scanned": roots_scanned,
            "processed_files": committed,
            "skipped_unchanged": skipped_unchanged,
            "rejected_files": stats["rejected"],
            "pruned_dirs": stats["pruned_dirs"],
            "buckets_sampled": len(sampled_buckets),
            "bytes_written": bytes_written,
            "mods_updated": mods_updated,
            "genres_touched": genres_touched_all,
            "shards_updated": shards_updated_all,
            "offline_fallback_used": offline_fallback_used,
            "truncated": truncated,
            "errors": errors,
            "shelf_sync": shelf_sync,
        }


__all__ = ["ReadOnlyCorpusLearner", "scrub_text_and_home"]
