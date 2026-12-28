"""軽量ビルド／エラーログウォッチャー（Path Jail ＋ O(1) インクリメンタル追記スキャン）。

- 監視対象は登録済みワークスペースルートまたは ``runtime/`` 配下の ``.log`` / ``.txt`` のみ。
- 隠しファイル・認証／秘密鍵系ファイル名・``PrivacyFilter`` でブロックされる名前・``..`` や
  symlink によるルート脱出は :class:`LogWatcherSecurityError` で拒否する。
- 追記差分のみを ``seek(offset)`` で O(1) 読み出し（最大 ``max_chunk_bytes``）し、
  Python / C# / Rust / 汎用 ``FAILED`` パターンを検知して ``scrub_sensitive_text`` で
  サニタイズしたスニペットだけを返す。生ログ全文は保持しない。
依存は Python 標準ライブラリのみ。
"""

from __future__ import annotations

import os
import re
import stat as stat_mod
import threading
import time
from pathlib import Path
from typing import Any

from reverie.senses.privacy_filter import scrub_sensitive_text


class LogWatcherSecurityError(PermissionError):
    """ログ監視対象パスが Path Jail / プライバシー規則に違反した場合に送出される。"""


ALLOWED_LOG_EXTENSIONS = frozenset({".log", ".txt"})
MAX_READ_CHUNK_BYTES = 65536

_MAX_WATCHED_LOGS = 64
_MAX_DETECTIONS_PER_FILE_SCAN = 20
_MAX_SNIPPET_LINES = 5
_MAX_LINE_CHARS = 400

_SECRET_NAME_TOKENS = (
    ".env",
    "id_rsa",
    "id_ed25519",
    ".pem",
    ".pfx",
    ".netrc",
    "credentials",
    "secrets",
    "password",
)

# (pattern 名, 正規表現)。上から順に最初に一致したものを 1 行 1 件として採用する。
_ERROR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("python_traceback", re.compile(r"Traceback \(most recent call last\):")),
    ("csharp_error", re.compile(r"error CS\d+")),
    ("rust_error", re.compile(r"error\[E\d+\]")),
    ("build_failed", re.compile(r"Build FAILED")),
    ("failed", re.compile(r"\bFAILED\b")),
)


class _WatchEntry:
    """1 ファイル分の監視状態。"""

    __slots__ = ("path", "offset", "error_count", "last_error_at", "registered_at")

    def __init__(self, path: Path, offset: int) -> None:
        self.path = path
        self.offset = offset
        self.error_count = 0
        self.last_error_at: float | None = None
        self.registered_at = time.time()


def _norm(path: Path) -> str:
    return os.path.normcase(str(path))


def _is_within(child: Path, root: Path) -> bool:
    try:
        return Path(_norm(child)).is_relative_to(Path(_norm(root)))
    except (ValueError, OSError):
        return False


def _has_secret_token(name: str) -> bool:
    lower = name.lower()
    return any(tok in lower for tok in _SECRET_NAME_TOKENS)


class BuildLogWatcher:
    """許可ルート限定のインクリメンタル・ビルド／エラーログ検知器（スレッドセーフ）。"""

    def __init__(
        self,
        allowed_roots: list[Path],
        runtime_dir: Path,
        privacy: Any = None,
        max_chunk_bytes: int = MAX_READ_CHUNK_BYTES,
    ) -> None:
        if isinstance(max_chunk_bytes, bool) or not isinstance(max_chunk_bytes, int) or max_chunk_bytes <= 0:
            raise ValueError(f"max_chunk_bytes must be a positive int, got {max_chunk_bytes!r}")
        self._lock = threading.RLock()
        self._privacy = privacy
        self._max_chunk_bytes = int(max_chunk_bytes)
        roots: list[Path] = []
        for r in list(allowed_roots or []):
            roots.append(Path(r).resolve(strict=False))
        self._runtime_dir = Path(runtime_dir).resolve(strict=False)
        roots.append(self._runtime_dir)
        self._roots = roots
        self._watched: dict[str, _WatchEntry] = {}

    # ------------------------------------------------------------------
    # Path Jail
    # ------------------------------------------------------------------
    def validate_log_path(self, path: Path | str) -> Path:
        """監視可能なログパスか検証し、解決済み絶対パスを返す（違反時は例外）。"""
        if isinstance(path, Path):
            raw = str(path)
        elif isinstance(path, str):
            raw = path
        else:
            raise LogWatcherSecurityError("log path must be str or Path")
        if "\x00" in raw:
            raise LogWatcherSecurityError("log path contains NUL byte")
        raw = raw.strip()
        if not raw:
            raise LogWatcherSecurityError("log path is empty")

        try:
            candidate = Path(raw)
            resolved = candidate.resolve(strict=False)
        except (OSError, ValueError, RuntimeError) as exc:
            raise LogWatcherSecurityError(f"log path cannot be resolved: {type(exc).__name__}") from exc

        # 名前検査は「指定名」と「symlink 解決後の実名」の両方に適用する。
        for name in {candidate.name, resolved.name}:
            if not name:
                raise LogWatcherSecurityError("log path has no file name")
            if ":" in name:
                raise LogWatcherSecurityError("alternate data streams / drive-like names are not allowed")
            if name.startswith("."):
                raise LogWatcherSecurityError("hidden files are not allowed")
            if Path(name).suffix.lower() not in ALLOWED_LOG_EXTENSIONS:
                raise LogWatcherSecurityError("only .log / .txt files are allowed")
            if _has_secret_token(name):
                raise LogWatcherSecurityError("secret / credential file names are not allowed")

            if self._privacy is not None:
                try:
                    match_fn = getattr(self._privacy, "_match_category", None)
                    if callable(match_fn):
                        blocked = match_fn("log_watcher", name) is not None
                    else:
                        blocked = bool(
                            self._privacy.check_window(
                                "log_watcher", name, precheck_mode="cached_fast"
                            ).blocked
                        )
                except Exception as exc:  # fail closed
                    raise LogWatcherSecurityError("privacy check failed") from exc
                if blocked:
                    raise LogWatcherSecurityError("blocked by privacy shield")

        matched_root: Path | None = None
        for root in self._roots:
            if _is_within(resolved, root):
                matched_root = root
                break
        if matched_root is None:
            raise LogWatcherSecurityError("log path is outside allowed roots")

        try:
            rel_parts = Path(_norm(resolved)).relative_to(Path(_norm(matched_root))).parts
        except ValueError as exc:
            raise LogWatcherSecurityError("log path is outside allowed roots") from exc
        for part in rel_parts[:-1]:
            if part.startswith(".") or _has_secret_token(part):
                raise LogWatcherSecurityError("hidden / secret directories are not allowed")

        return resolved

    # ------------------------------------------------------------------
    # 登録管理
    # ------------------------------------------------------------------
    def register_log(self, path: Path | str, *, start_at_end: bool = False) -> dict[str, Any]:
        """ログファイルを監視登録する。``start_at_end=True`` で既存内容をスキップする。"""
        resolved = self.validate_log_path(path)
        key = _norm(resolved)
        try:
            st = resolved.stat()
        except FileNotFoundError:
            st = None
        except OSError as exc:
            raise LogWatcherSecurityError(f"cannot stat log path: {type(exc).__name__}") from exc
        if st is not None and not stat_mod.S_ISREG(st.st_mode):
            raise LogWatcherSecurityError("log path is not a regular file")

        with self._lock:
            existing = self._watched.get(key)
            if existing is not None:
                info = self._describe(existing)
                info["already_registered"] = True
                return info
            if len(self._watched) >= _MAX_WATCHED_LOGS:
                raise ValueError(f"too many watched logs (max {_MAX_WATCHED_LOGS})")
            offset = int(st.st_size) if (st is not None and start_at_end) else 0
            entry = _WatchEntry(resolved, offset)
            self._watched[key] = entry
            info = self._describe(entry)
            info["already_registered"] = False
            info["start_at_end"] = bool(start_at_end)
            return info

    def unregister_log(self, path: Path | str) -> bool:
        """監視登録を解除する。登録がなければ False。"""
        if isinstance(path, Path):
            raw = str(path)
        elif isinstance(path, str):
            raw = path
        else:
            return False
        raw = raw.strip()
        if not raw or "\x00" in raw:
            return False
        try:
            key = _norm(Path(raw).resolve(strict=False))
        except (OSError, ValueError, RuntimeError):
            return False
        with self._lock:
            return self._watched.pop(key, None) is not None

    def list_watched_logs(self) -> list[dict[str, Any]]:
        """監視中ログの一覧（パスは ``scrub_sensitive_text`` 済み）。"""
        with self._lock:
            return [self._describe(e) for e in self._watched.values()]

    @staticmethod
    def _describe(entry: _WatchEntry) -> dict[str, Any]:
        return {
            "log_name": entry.path.name,
            "path_redacted": scrub_sensitive_text(str(entry.path)),
            "offset": entry.offset,
            "error_count": entry.error_count,
            "last_error_at": entry.last_error_at,
            "registered_at": entry.registered_at,
        }

    # ------------------------------------------------------------------
    # インクリメンタルスキャン
    # ------------------------------------------------------------------
    def scan_incremental(self) -> list[dict[str, Any]]:
        """全監視ログの追記差分のみを検査し、検知結果（サニタイズ済み）を返す。"""
        results: list[dict[str, Any]] = []
        with self._lock:
            for entry in list(self._watched.values()):
                try:
                    # symlink 差し替え等への再検証（TOCTOU 緩和）
                    self.validate_log_path(entry.path)
                except LogWatcherSecurityError:
                    continue
                results.extend(self._scan_entry(entry))
        return results

    def _scan_entry(self, entry: _WatchEntry) -> list[dict[str, Any]]:
        try:
            with open(entry.path, "rb") as f:
                size = os.fstat(f.fileno()).st_size
                if size < entry.offset:
                    entry.offset = 0  # ローテーション／truncate
                if size <= entry.offset:
                    return []
                delta = size - entry.offset
                if delta > self._max_chunk_bytes:
                    start = size - self._max_chunk_bytes
                else:
                    start = entry.offset
                f.seek(start)
                data = f.read(size - start)
        except OSError:
            return []  # 欠損・ロック中はスキップ

        entry.offset = start + len(data)
        if not data:
            return []

        text = scrub_sensitive_text(data.decode("utf-8", errors="replace"))
        lines = text.splitlines()
        detected_at = time.time()
        hits: list[dict[str, Any]] = []
        for idx, line in enumerate(lines):
            if len(hits) >= _MAX_DETECTIONS_PER_FILE_SCAN:
                break
            matched_name: str | None = None
            for name, rx in _ERROR_PATTERNS:
                if rx.search(line):
                    matched_name = name
                    break
            if matched_name is None:
                continue
            win_start = max(0, idx - 1)
            win_end = min(len(lines), win_start + _MAX_SNIPPET_LINES)
            snippet = "\n".join(ln[:_MAX_LINE_CHARS] for ln in lines[win_start:win_end])
            hits.append(
                {
                    "log_name": entry.path.name,
                    "path_redacted": scrub_sensitive_text(str(entry.path)),
                    "pattern": matched_name,
                    "snippet": scrub_sensitive_text(snippet),
                    "offset": entry.offset,
                    "bytes_read": len(data),
                    "detected_at": detected_at,
                }
            )

        if hits:
            entry.error_count += len(hits)
            entry.last_error_at = detected_at
        return hits


__all__ = [
    "ALLOWED_LOG_EXTENSIONS",
    "MAX_READ_CHUNK_BYTES",
    "BuildLogWatcher",
    "LogWatcherSecurityError",
]
