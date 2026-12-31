"""軽量ビルド／エラーログウォッチャー v2（Path Jail ＋ O(1) インクリメンタル追記スキャン ＋ Head+Tail 捕捉）。

- 監視対象は登録済みワークスペースルートまたは ``runtime/`` 配下の ``.log`` / ``.txt`` のみ。
- 隠しファイル・認証／秘密鍵系ファイル名・``PrivacyFilter`` でブロックされる名前・``..`` や
  symlink によるルート脱出は :class:`LogWatcherSecurityError` で拒否する。
- 追記差分のみを ``seek(offset)`` で O(1) 読み出し（最大 ``max_chunk_bytes``）し、
  Python / C# / Rust / TypeScript・JS / C++・CMake / Go / エンジン・シェーダ / 汎用 ``FAILED`` を検知。
- トレースバック開始行は最大 40 行先まで走査して発生ファイル・行番号（相対名／ファイル名のみ）と
  末尾例外メッセージ行の両方を確実に抽出し、正規化 ``error_fingerprint`` と連続反復カウントを付与する。
- ``discover_project_logs`` は ``workspace_roots`` の浅い階層（深さ <= 2）から安全な直近ログを
  最大 8 件まで ``start_at_end=True`` で自動登録できる（``runtime/`` 内部ログ・隠し・秘密ファイル除外）。
依存は Python 標準ライブラリのみ。
"""

from __future__ import annotations

import hashlib
import os
import re
import stat as stat_mod
import threading
import time
from pathlib import Path
from typing import Any

from reverie.memory.corpus_taxonomy import _strip_os_usernames_from_text
from reverie.senses.privacy_filter import scrub_sensitive_text


class LogWatcherSecurityError(PermissionError):
    """ログ監視対象パスが Path Jail / プライバシー規則に違反した場合に送出される。"""


ALLOWED_LOG_EXTENSIONS = frozenset({".log", ".txt"})
MAX_READ_CHUNK_BYTES = 65536

_MAX_WATCHED_LOGS = 64
_MAX_DETECTIONS_PER_FILE_SCAN = 20
_MAX_SNIPPET_LINES = 8
_MAX_TRACEBACK_SCAN_LINES = 40
_MAX_LINE_CHARS = 400
_MAX_REPEAT_HISTORY = 128
_REPEAT_WINDOW_SEC = 1800.0

_SECRET_NAME_TOKENS = (
    ".env",
    "id_rsa",
    "id_ed25519",
    ".pem",
    ".pfx",
    ".netrc",
    "credentials",
    "secrets",
    "secret",
    "password",
    "token",
)

_DISCOVER_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        "runtime",
        "managed_mods",
        ".trash",
        "dist",
    }
)

# (pattern 名, 正規表現)。上から順に最初に一致したものを 1 行 1 件として採用する。
_ERROR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("python_traceback", re.compile(r"Traceback \(most recent call last\):")),
    ("csharp_error", re.compile(r"error CS\d+")),
    ("rust_error", re.compile(r"error\[E\d+\]")),
    ("ts_js_error", re.compile(r"error TS\d+:|ERR_MODULE_NOT_FOUND|(?:TypeError|ReferenceError|RangeError):")),
    ("cpp_cmake_error", re.compile(r"\berror C\d+:|\bfatal error:|\bCMake Error\b|undefined reference to")),
    ("go_panic", re.compile(r"^panic:|\bcompiler error:")),
    ("engine_script_error", re.compile(r"\bSCRIPT ERROR:|\bPARSE ERROR:|\bShader error\b|\bCL_BUILD_PROGRAM_FAILURE\b")),
    (
        "python_exception_line",
        re.compile(
            r"^(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)|SyntaxError|IndentationError|AssertionError):"
        ),
    ),
    ("build_failed", re.compile(r"Build FAILED")),
    ("failed", re.compile(r"\bFAILED\b")),
)

_PY_EXCEPTION_LINE_RE = re.compile(
    r"^\s*(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)|SyntaxError|IndentationError|AssertionError|KeyboardInterrupt|SystemExit)\s*:"
)
_PY_FRAME_RE = re.compile(r'File\s+"([^"]+)",\s+line\s+(\d+)')
_CS_TS_FRAME_RE = re.compile(r"([A-Za-z0-9_./\\-]+\.(?:cs|ts|tsx|js|jsx|cpp|cc|c|h|hpp))\s*\((\d+)(?:,\d+)?\)")
_COLON_FRAME_RE = re.compile(
    r"([A-Za-z0-9_./\\-]+\.(?:py|rs|ts|tsx|js|jsx|go|cpp|cc|c|h|hpp|cs|gd|glsl|hlsl|cmake)):(\d+)(?::\d+)?"
)
_HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]+")
_ISO_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b")
_CLOCK_TS_RE = re.compile(r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b")
_TEMP_NUM_RE = re.compile(r"\b\d{5,}\b")
_WIN_ABS_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]+")
_POSIX_ABS_PATH_RE = re.compile(
    r"(?:^|(?<=[\s(\['\"]))/(?:home|Users|mnt|var|opt|srv|etc|root)/[^\s\"'<>|]+"
)


class _WatchEntry:
    """1 ファイル分の監視状態。"""

    __slots__ = ("path", "offset", "error_count", "last_error_at", "registered_at", "auto_discovered")

    def __init__(self, path: Path, offset: int, *, auto_discovered: bool = False) -> None:
        self.path = path
        self.offset = offset
        self.error_count = 0
        self.last_error_at: float | None = None
        self.registered_at = time.time()
        self.auto_discovered = bool(auto_discovered)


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


def _sanitize_file_hint(raw_path: str, roots: list[Path]) -> str:
    """生フルパスを露出せず、ワークスペース相対パスまたはファイル名のみへ正規化する。"""
    s = str(raw_path or "").strip().strip('"').strip("'")
    if not s:
        return ""
    s = _strip_os_usernames_from_text(scrub_sensitive_text(s))
    try:
        p = Path(s)
        if p.is_absolute():
            resolved = p.resolve(strict=False)
            for root in roots:
                if _is_within(resolved, root):
                    try:
                        rel = resolved.relative_to(root).as_posix()
                        return rel[:120]
                    except ValueError:
                        pass
            return p.name[:80]
    except Exception:
        pass
    norm_s = s.replace("\\", "/")
    if norm_s.startswith("/") or re.match(r"^[A-Za-z]:/", norm_s):
        return Path(norm_s).name[:80]
    parts = [pt for pt in norm_s.split("/") if pt and pt not in (".", "..")]
    if len(parts) > 4:
        parts = parts[-3:]
    return "/".join(parts)[:120]


def _extract_location_from_line(line: str, roots: list[Path]) -> tuple[str, int | None]:
    """1 行から (file_hint, line_no) を抽出する。見つからなければ ('', None)。"""
    m = _PY_FRAME_RE.search(line)
    if m:
        try:
            ln = int(m.group(2))
        except ValueError:
            ln = None
        return _sanitize_file_hint(m.group(1), roots), ln

    m2 = _CS_TS_FRAME_RE.search(line)
    if m2:
        try:
            ln = int(m2.group(2))
        except ValueError:
            ln = None
        return _sanitize_file_hint(m2.group(1), roots), ln

    m3 = _COLON_FRAME_RE.search(line)
    if m3:
        try:
            ln = int(m3.group(2))
        except ValueError:
            ln = None
        return _sanitize_file_hint(m3.group(1), roots), ln

    return "", None


def compute_error_fingerprint(
    pattern: str,
    file_hint: str,
    line_no: int | None,
    exception_line: str,
) -> str:
    """日時・アドレス・一時数値を正規化した 12 文字 SHA-1 エラー指紋を算出する。"""
    norm_exc = str(exception_line or "").strip()
    norm_exc = _ISO_TS_RE.sub("<TS>", norm_exc)
    norm_exc = _CLOCK_TS_RE.sub("<TS>", norm_exc)
    norm_exc = _HEX_ADDR_RE.sub("0x<HEX>", norm_exc)
    norm_exc = _WIN_ABS_PATH_RE.sub("<PATH>", norm_exc)
    norm_exc = _POSIX_ABS_PATH_RE.sub("<PATH>", norm_exc)
    norm_exc = _TEMP_NUM_RE.sub("<N>", norm_exc)
    norm_exc = re.sub(r"\s+", " ", norm_exc).strip().lower()[:180]

    bucket = (int(line_no) // 5) * 5 if isinstance(line_no, int) and line_no > 0 else 0
    norm_file = str(file_hint or "").strip().lower().replace("\\", "/")
    core = f"{pattern.strip().lower()}|{norm_file}|{bucket}|{norm_exc}"
    return hashlib.sha1(core.encode("utf-8", errors="replace")).hexdigest()[:12]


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
        ws_roots: list[Path] = []
        for r in list(allowed_roots or []):
            resolved_r = Path(r).resolve(strict=False)
            if resolved_r not in ws_roots:
                ws_roots.append(resolved_r)
        self._workspace_roots = ws_roots
        self._runtime_dir = Path(runtime_dir).resolve(strict=False)
        self._roots = list(ws_roots) + ([self._runtime_dir] if self._runtime_dir not in ws_roots else [])
        self._watched: dict[str, _WatchEntry] = {}
        # fingerprint -> (repeat_count, last_seen_ts)
        self._fp_counts: dict[str, tuple[int, float]] = {}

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
    # 登録管理・自動発見
    # ------------------------------------------------------------------
    def register_log(
        self,
        path: Path | str,
        *,
        start_at_end: bool = False,
        auto_discovered: bool = False,
    ) -> dict[str, Any]:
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
            entry = _WatchEntry(resolved, offset, auto_discovered=auto_discovered)
            self._watched[key] = entry
            info = self._describe(entry)
            info["already_registered"] = False
            info["start_at_end"] = bool(start_at_end)
            return info

    def discover_project_logs(
        self,
        *,
        max_logs: int = 8,
        max_depth: int = 2,
        start_at_end: bool = True,
    ) -> list[dict[str, Any]]:
        """Path Jail 厳守で workspace_roots 配下の浅い階層から安全な直近ログを自動登録する。"""
        cap = max(1, min(16, int(max_logs)))
        depth_limit = max(0, min(3, int(max_depth)))
        candidates: list[tuple[float, Path]] = []

        for root in self._workspace_roots:
            if not root.is_dir():
                continue
            self._collect_log_candidates(root, root, 0, depth_limit, candidates)

        # 更新時刻が新しい順に最大 cap 件を登録
        candidates.sort(key=lambda item: item[0], reverse=True)
        registered: list[dict[str, Any]] = []
        for _mtime, path in candidates:
            if len(registered) >= cap:
                break
            try:
                info = self.register_log(path, start_at_end=start_at_end, auto_discovered=True)
                registered.append(info)
            except (LogWatcherSecurityError, ValueError):
                continue
        return registered

    def _collect_log_candidates(
        self,
        root: Path,
        current: Path,
        depth: int,
        max_depth: int,
        out: list[tuple[float, Path]],
    ) -> None:
        if len(out) >= 64:
            return
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            return
        for ent in entries:
            if len(out) >= 64:
                break
            name = ent.name
            if not name or name.startswith(".") or _has_secret_token(name):
                continue
            try:
                if ent.is_symlink():
                    continue
                if ent.is_dir(follow_symlinks=False):
                    if depth < max_depth and name.lower() not in _DISCOVER_SKIP_DIRS:
                        sub = Path(ent.path)
                        if _is_within(sub.resolve(strict=False), self._runtime_dir):
                            continue
                        self._collect_log_candidates(root, sub, depth + 1, max_depth, out)
                    continue
                if not ent.is_file(follow_symlinks=False):
                    continue
                if Path(name).suffix.lower() not in ALLOWED_LOG_EXTENSIONS:
                    continue
                fpath = Path(ent.path)
                # runtime/ 内部ログは自動発見対象から除外（明示登録のみ許可）
                if _is_within(fpath.resolve(strict=False), self._runtime_dir):
                    continue
                # README.txt 等の汎用文書 .txt を避け、.log またはログ系 .txt のみを自動発見対象にする
                low_name = name.lower()
                if low_name.endswith(".txt") and not any(
                    tok in low_name for tok in ("log", "build", "test", "err", "pytest", "output", "trace")
                ):
                    continue
                self.validate_log_path(fpath)
                st = ent.stat(follow_symlinks=False)
                out.append((float(st.st_mtime), fpath))
            except (OSError, LogWatcherSecurityError):
                continue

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
            "auto_discovered": entry.auto_discovered,
        }

    def _record_fingerprint_hit(self, fingerprint: str, now_ts: float) -> int:
        """同一指紋の連続反復回数を更新して返す（lock 保持下で呼び出す）。"""
        prev = self._fp_counts.get(fingerprint)
        if prev is not None and (now_ts - prev[1]) <= _REPEAT_WINDOW_SEC:
            cnt = prev[0] + 1
        else:
            cnt = 1
        self._fp_counts[fingerprint] = (cnt, now_ts)
        if len(self._fp_counts) > _MAX_REPEAT_HISTORY:
            # 古い指紋から整理
            oldest = sorted(self._fp_counts.items(), key=lambda kv: kv[1][1])[: len(self._fp_counts) - _MAX_REPEAT_HISTORY]
            for k, _ in oldest:
                self._fp_counts.pop(k, None)
        return cnt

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

    def _scan_traceback_block(
        self,
        lines: list[str],
        start_idx: int,
    ) -> tuple[str, str, int | None, str, int]:
        """Traceback 開始行から最大 40 行走査し、(snippet, file_hint, line_no, exception_line, end_idx) を返す。"""
        limit = min(len(lines), start_idx + _MAX_TRACEBACK_SCAN_LINES)
        last_file_hint = ""
        last_line_no: int | None = None
        last_frame_idx = start_idx
        exc_idx: int | None = None
        exc_line = ""
        extra_secret_lines: list[str] = []

        idx = start_idx + 1
        while idx < limit:
            ln = lines[idx]
            stripped = ln.strip()
            # 別のコンパイラエラー行や新トレースバックが始まったらここで区切る（後続の独立エラーを食い潰さない）
            if idx > start_idx + 1 and (
                _ERROR_PATTERNS[0][1].search(ln)
                or _ERROR_PATTERNS[1][1].search(ln)
                or _ERROR_PATTERNS[2][1].search(ln)
            ):
                break
            fh, lno = _extract_location_from_line(ln, self._roots)
            if fh:
                last_file_hint = fh
                last_line_no = lno
                last_frame_idx = idx
            if "<REDACTED_SECRET>" in ln:
                extra_secret_lines.append(ln[:_MAX_LINE_CHARS])
            if stripped and _PY_EXCEPTION_LINE_RE.match(ln):
                exc_idx = idx
                exc_line = stripped[:_MAX_LINE_CHARS]
                idx += 1
                break
            idx += 1

        # スニペットには先頭行・原因フレーム・最終例外行を必ず含める
        chosen_indices: list[int] = []
        for i in (max(0, start_idx - 1), start_idx):
            if i not in chosen_indices:
                chosen_indices.append(i)
        if last_frame_idx != start_idx:
            for i in range(last_frame_idx, min(limit, last_frame_idx + 2)):
                if i not in chosen_indices and (exc_idx is None or i < exc_idx):
                    chosen_indices.append(i)
        elif start_idx + 1 < limit and (exc_idx is None or start_idx + 1 < exc_idx):
            chosen_indices.append(start_idx + 1)

        if exc_idx is not None:
            if exc_idx not in chosen_indices:
                chosen_indices.append(exc_idx)
            next_idx = exc_idx + 1
        else:
            # 末尾例外行が見つからない場合（別エラー行と隣接・途中切断）は
            # 別エラー行をスキップせず、スニペットだけ既存互換の最大 5 行近傍を含める
            snippet_end = min(len(lines), max(0, start_idx - 1) + 5)
            for i in range(start_idx + 1, snippet_end):
                if i not in chosen_indices:
                    chosen_indices.append(i)
            exc_line = lines[min(len(lines) - 1, last_frame_idx)].strip()[:_MAX_LINE_CHARS]
            next_idx = max(start_idx + 1, idx)

        chosen_indices = sorted(set(chosen_indices))[:_MAX_SNIPPET_LINES]
        snippet_parts = [lines[i][:_MAX_LINE_CHARS] for i in chosen_indices]
        for red_ln in extra_secret_lines[:1]:
            if red_ln not in snippet_parts and len(snippet_parts) < _MAX_SNIPPET_LINES:
                snippet_parts.append(red_ln)
        snippet = "\n".join(snippet_parts)
        return snippet, last_file_hint, last_line_no, exc_line, next_idx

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

        text = _strip_os_usernames_from_text(scrub_sensitive_text(data.decode("utf-8", errors="replace")))
        lines = text.splitlines()
        detected_at = time.time()
        hits: list[dict[str, Any]] = []
        idx = 0
        while idx < len(lines) and len(hits) < _MAX_DETECTIONS_PER_FILE_SCAN:
            line = lines[idx]
            matched_name: str | None = None
            for name, rx in _ERROR_PATTERNS:
                if rx.search(line):
                    matched_name = name
                    break
            if matched_name is None:
                idx += 1
                continue

            if matched_name == "python_traceback":
                snippet, file_hint, line_no, exc_line, next_idx = self._scan_traceback_block(lines, idx)
                # もしトレースバック末尾行が独立エラーをまたいで進みすぎないように、
                # すぐ後ろに csharp_error 等がある場合は idx+1 から再走査できるよう end_idx を尊重する
                idx = next_idx
            else:
                win_start = max(0, idx - 1)
                win_end = min(len(lines), win_start + 5)
                snippet = "\n".join(ln[:_MAX_LINE_CHARS] for ln in lines[win_start:win_end])
                file_hint, line_no = _extract_location_from_line(line, self._roots)
                if not file_hint:
                    # 近傍行（Rust の `--> src/main.rs:10:5` 等）からも位置を探索
                    for probe_i in range(max(0, idx - 1), min(len(lines), idx + 4)):
                        fh2, lno2 = _extract_location_from_line(lines[probe_i], self._roots)
                        if fh2:
                            file_hint, line_no = fh2, lno2
                            break
                exc_line = line.strip()[:_MAX_LINE_CHARS]
                idx += 1

            fp = compute_error_fingerprint(matched_name, file_hint, line_no, exc_line)
            repeat_cnt = self._record_fingerprint_hit(fp, detected_at)
            hits.append(
                {
                    "log_name": entry.path.name,
                    "path_redacted": _strip_os_usernames_from_text(scrub_sensitive_text(str(entry.path))),
                    "pattern": matched_name,
                    "snippet": _strip_os_usernames_from_text(scrub_sensitive_text(snippet)),
                    "offset": entry.offset,
                    "bytes_read": len(data),
                    "detected_at": detected_at,
                    "error_fingerprint": fp,
                    "exception_line": _strip_os_usernames_from_text(scrub_sensitive_text(exc_line)),
                    "file_hint": file_hint,
                    "line_no": line_no,
                    "repeat_count": repeat_cnt,
                    "is_repeated_stuck": repeat_cnt >= 2,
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
    "compute_error_fingerprint",
]
