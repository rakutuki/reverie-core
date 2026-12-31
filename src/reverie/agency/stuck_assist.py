"""WP1: エラー・ログ詰まり検知からの < 25 ms ローカル 3 点根拠突合・解決策自己学習エンジン。

- 依存は Python 標準ライブラリのみ（追加 pip 依存・LLM 呼び出しゼロの決定論的突合）。
- [E1] EpisodesDB.error_resolutions（過去の自己解決メモ）
- [E2] workspace_roots 内の該当ソースファイル前後 ±10 行（Path Jail・秘密ファイル除外・読み取り専用）
- [E3] CorpusRecallRouter（1.7 万件ローカル/SSH 学習シャード）
- すべての出力・スニペットは PII スクラブ＋OS ユーザー名除去＋生フルパス遮断済み。
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reverie.memory.corpus_taxonomy import _strip_os_usernames_from_text
from reverie.senses.log_watcher import compute_error_fingerprint
from reverie.senses.privacy_filter import scrub_sensitive_text

__all__ = [
    "StuckDiagnosisReport",
    "StuckDiagnosisEngine",
    "parse_resolution_report_intent",
    "detect_stuck_chat_intent",
]

_SAFE_SOURCE_EXTENSIONS = frozenset(
    {
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".cs",
        ".rs",
        ".cpp",
        ".cc",
        ".c",
        ".h",
        ".hpp",
        ".go",
        ".java",
        ".md",
        ".txt",
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".ini",
        ".cfg",
        ".html",
        ".css",
        ".bat",
        ".sh",
        ".cmake",
        ".glsl",
        ".hlsl",
        ".gd",
    }
)
_SKIP_SOURCE_DIRS = frozenset(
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
        "build",
    }
)
_SECRET_TOKENS = (
    ".env",
    "secret",
    "token",
    "credential",
    "password",
    "id_rsa",
    "id_ed25519",
)
_FORBIDDEN_SUFFIXES = frozenset({".pem", ".key", ".pfx", ".p12"})
_MAX_SOURCE_READ_BYTES = 256 * 1024

_WIN_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]+")
_POSIX_ABS_PATH_RE = re.compile(
    r"(?:^|(?<=[\s(\['\"]))/(?:home|Users|mnt|var|opt|srv|etc|root)/[^\s\"'<>|]+"
)
_MULTI_SPACE_RE = re.compile(r"[ \t]+")

# エラー文字列パーサ（生トレースバック貼り付け用）
_RAW_TRACEBACK_RE = re.compile(r"Traceback \(most recent call last\):")
_RAW_CSHARP_RE = re.compile(r"error CS\d+")
_RAW_RUST_RE = re.compile(r"error\[E\d+\]")
_RAW_TS_RE = re.compile(r"error TS\d+:|ERR_MODULE_NOT_FOUND|(?:TypeError|ReferenceError|RangeError):")
_RAW_CPP_RE = re.compile(r"\berror C\d+:|\bfatal error:|\bCMake Error\b|undefined reference to")
_RAW_GO_RE = re.compile(r"^panic:|\bcompiler error:", re.MULTILINE)
_RAW_ENGINE_RE = re.compile(r"\bSCRIPT ERROR:|\bPARSE ERROR:|\bShader error\b|\bCL_BUILD_PROGRAM_FAILURE\b")
_RAW_PY_EXC_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)|SyntaxError|IndentationError|AssertionError)\s*:\s*.+$",
    re.MULTILINE,
)
_PY_FRAME_RE = re.compile(r'File\s+"([^"]+)",\s+line\s+(\d+)')
_CS_TS_FRAME_RE = re.compile(r"([A-Za-z0-9_./\\-]+\.(?:cs|ts|tsx|js|jsx|cpp|cc|c|h|hpp))\s*\((\d+)(?:,\d+)?\)")
_COLON_FRAME_RE = re.compile(
    r"([A-Za-z0-9_./\\-]+\.(?:py|rs|ts|tsx|js|jsx|go|cpp|cc|c|h|hpp|cs|gd|glsl|hlsl|cmake)):(\d+)(?::\d+)?"
)

# 解決策の自然言語学習パーサ（日英対応）
_RESOLUTION_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^(?:エラー)?解決(?:メモ|策)\s*[:：]\s*(.+)$",
        r"(?:直った|なおった|解決した)(?:よ|！|!|。|、|,|\s)+(?:原因は|理由としては)?(.+?)(?:だった(?:よ)?|でした|で解決した(?:よ)?|で直った(?:よ)?)[！!。．\s]*$",
        r"(?:さっき|先ほど|今|その|この)の(?:エラー|ビルド失敗|不具合|バグ)[、,\s]+(.+?)(?:したら|で)(?:解決|直った|なおった|治った)(?:した|よ|！|!|。|\s)*$",
        r"^(.+?)(?:に直したら|を直したら|を追加したら|に変えたら|したら)(?:エラー)?(?:が)?(?:解決した|直った|なおった)(?:よ|！|!|。|\s)*$",
        r"(?:直った|解決した)[！!。．\s]+(.+)$",
        r"^(?:resolution\s*note|error\s*fix|fix\s*note)\s*[:：]\s*(.+)$",
        r"^(?:i\s+)?(?:fixed|solved)\s+(?:that|the|this)\s+(?:error|issue|bug|build)\s*(?:by|with|:)\s*(.+)$",
        r"^(?:fixed|solved)\s+(?:it|that)\s*(?:by|with|:)\s*(.+)$",
        r"^(?:that|the|this)\s+(?:error|issue|bug)\s+was\s+caused\s+by\s+(.+)$",
    )
)

# エラー相談・診断チャット意図
_FOLLOWUP_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(?:今の|さっきの|直前の|この|その)(?:エラー|ビルド失敗|テスト失敗|例外|クラッシュ).*(?:詳しく|教えて|原因|直し|直す|解決|診断|見て|確認|調査|洗って)",
        r"(?:エラー|ビルド失敗|テスト失敗)(?:の)?(?:原因|直し方|解決策|詳細|ログ)(?:を)?(?:教えて|見せて|診断|確認)",
        r"(?:なんで|なぜ|どうして)(?:ビルド|テスト|さっきの)?.*(?:失敗|エラー|落ちた|こけた)",
        r"(?:how\s+(?:do\s+i|to)\s+fix|explain|diagnose|debug|check)\s+(?:that|this|the\s+last|the\s+recent)?\s*(?:error|traceback|failure|build\s+error|exception)",
        r"why\s+did\s+(?:it|the\s+build|the\s+test|tests?)\s+fail",
    )
)
_DEEP_DELEGATE_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(?:裏で|バックグラウンドで|徹底的に|じっくり|深掘り).*(?:調査|洗って|解析|調べ)",
        r"(?:investigate|analyze|deep\s*dive).*(?:in\s+the\s+background|thoroughly)",
    )
)


def _clean_text(text: str, *, max_len: int = 400, preserve_newlines: bool = False) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    out = _strip_os_usernames_from_text(scrub_sensitive_text(raw))
    out = _WIN_DRIVE_PATH_RE.sub("<PATH>", out)
    out = _POSIX_ABS_PATH_RE.sub("<PATH>", out)
    if preserve_newlines:
        lines = [_MULTI_SPACE_RE.sub(" ", ln).rstrip() for ln in out.splitlines()]
        out = "\n".join(lines).strip()
    else:
        out = re.sub(r"\s+", " ", out).strip()
    if max_len > 0 and len(out) > max_len:
        out = out[: max_len - 1].rstrip() + "…"
    return out


def _clean_file_hint(raw_path: str, roots: list[Path]) -> str:
    s = str(raw_path or "").strip().strip('"').strip("'")
    if not s:
        return ""
    s = _strip_os_usernames_from_text(scrub_sensitive_text(s))
    try:
        p = Path(s)
        if p.is_absolute():
            res = p.resolve(strict=False)
            for r in roots:
                if _is_within(res, r):
                    try:
                        return res.relative_to(r).as_posix()[:140]
                    except ValueError:
                        pass
            return p.name[:80]
    except Exception:
        pass
    norm_s = s.replace("\\", "/")
    if norm_s.startswith("/") or re.match(r"^[A-Za-z]:/", norm_s):
        return Path(norm_s).name[:80]
    parts = [pt for pt in norm_s.split("/") if pt and pt not in (".", "..")]
    if len(parts) > 5:
        parts = parts[-4:]
    return "/".join(parts)[:140]


def _norm_case(path: Path) -> str:
    return os.path.normcase(str(path))


def _is_within(child: Path, root: Path) -> bool:
    try:
        return Path(_norm_case(child)).is_relative_to(Path(_norm_case(root)))
    except (ValueError, OSError):
        return False


def _is_secret_name(name: str) -> bool:
    low = name.lower()
    if low.startswith("."):
        return True
    if Path(low).suffix in _FORBIDDEN_SUFFIXES:
        return True
    return any(tok in low for tok in _SECRET_TOKENS)


def parse_resolution_report_intent(text: str) -> dict[str, Any] | None:
    """日英自然文から「さっきのエラーを〇〇で直した」等の解決策報告を抽出する。"""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if len(raw) < 4:
        return None
    # 単なるタスク完了（エラー/解決/原因/直った等の語がない）を除外
    if not re.search(
        r"直った|なおった|解決|原因|エラー|fixed|solved|resolution|caused\s+by|fix\s*note",
        raw,
        re.IGNORECASE,
    ):
        return None
    # 質問文（「直った？」や「原因は？」）を除外
    if raw.endswith("?") or raw.endswith("？"):
        return None

    for pat in _RESOLUTION_PATTERNS:
        m = pat.search(raw)
        if m:
            note = _clean_text(m.group(1).strip("「」『』\"'。.!！ "), max_len=400)
            if len(note) >= 2:
                return {"resolution_note": note}
    return None


def detect_stuck_chat_intent(text: str, *, has_last_error: bool = False) -> dict[str, Any] | None:
    """発話が生エラー貼り付け、または直近エラーに対する診断・裏調査依頼かを判定する。"""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None

    delegate_bg = any(p.search(raw) for p in _DEEP_DELEGATE_ERROR_PATTERNS)

    # 1) 生トレースバック・コンパイラエラーの貼り付け
    is_pasted = bool(
        _RAW_TRACEBACK_RE.search(raw)
        or _RAW_CSHARP_RE.search(raw)
        or _RAW_RUST_RE.search(raw)
        or _RAW_TS_RE.search(raw)
        or _RAW_CPP_RE.search(raw)
        or _RAW_GO_RE.search(raw)
        or _RAW_ENGINE_RE.search(raw)
        or _RAW_PY_EXC_RE.search(raw)
    )
    if is_pasted:
        return {
            "kind": "pasted_error",
            "snippet": raw[:2000],
            "delegate_dual_brain": delegate_bg,
        }

    # 2) 直近エラーへの相談・診断要求
    if any(p.search(raw) for p in _FOLLOWUP_ERROR_PATTERNS):
        return {
            "kind": "followup_error",
            "snippet": "",
            "delegate_dual_brain": delegate_bg,
        }

    # 3) has_last_error 時に「そのエラーを裏で徹底調査して」等の表現
    if has_last_error and delegate_bg and re.search(r"エラー|失敗|バグ|error|fail|issue", raw, re.IGNORECASE):
        return {
            "kind": "followup_error",
            "snippet": "",
            "delegate_dual_brain": True,
        }

    return None


def _parse_raw_error_text(raw_text: str, roots: list[Path]) -> dict[str, Any]:
    """生スニペット文字列から構造化エラー情報を決定論的に抽出する。"""
    clean_raw = _strip_os_usernames_from_text(scrub_sensitive_text(str(raw_text or "")))
    lines = clean_raw.splitlines()

    error_kind = "generic_error"
    if _RAW_TRACEBACK_RE.search(clean_raw):
        error_kind = "python_traceback"
    elif _RAW_CSHARP_RE.search(clean_raw):
        error_kind = "csharp_error"
    elif _RAW_RUST_RE.search(clean_raw):
        error_kind = "rust_error"
    elif _RAW_TS_RE.search(clean_raw):
        error_kind = "ts_js_error"
    elif _RAW_CPP_RE.search(clean_raw):
        error_kind = "cpp_cmake_error"
    elif _RAW_GO_RE.search(clean_raw):
        error_kind = "go_panic"
    elif _RAW_ENGINE_RE.search(clean_raw):
        error_kind = "engine_script_error"
    elif _RAW_PY_EXC_RE.search(clean_raw):
        error_kind = "python_exception_line"

    file_hint = ""
    line_no: int | None = None
    exception_line = ""

    for ln in lines:
        m = _PY_FRAME_RE.search(ln)
        if m:
            file_hint = _clean_file_hint(m.group(1), roots)
            try:
                line_no = int(m.group(2))
            except ValueError:
                line_no = None
            continue
        m2 = _CS_TS_FRAME_RE.search(ln)
        if m2:
            file_hint = _clean_file_hint(m2.group(1), roots)
            try:
                line_no = int(m2.group(2))
            except ValueError:
                line_no = None
            if not exception_line and ("error" in ln.lower()):
                exception_line = ln.strip()
            continue
        m3 = _COLON_FRAME_RE.search(ln)
        if m3:
            file_hint = _clean_file_hint(m3.group(1), roots)
            try:
                line_no = int(m3.group(2))
            except ValueError:
                line_no = None

    m_exc = list(_RAW_PY_EXC_RE.finditer(clean_raw))
    if m_exc:
        exception_line = m_exc[-1].group(0).strip()
    elif not exception_line:
        for ln in lines:
            s = ln.strip()
            if s and any(
                rx.search(s)
                for rx in (_RAW_CSHARP_RE, _RAW_RUST_RE, _RAW_TS_RE, _RAW_CPP_RE, _RAW_GO_RE, _RAW_ENGINE_RE)
            ):
                exception_line = s
                break
    if not exception_line:
        non_empty = [ln.strip() for ln in lines if ln.strip()]
        exception_line = non_empty[-1] if non_empty else "error"

    exception_line = _clean_text(exception_line, max_len=280)
    fp = compute_error_fingerprint(error_kind, file_hint, line_no, exception_line)
    return {
        "error_fingerprint": fp,
        "pattern": error_kind,
        "exception_line": exception_line,
        "file_hint": file_hint,
        "line_no": line_no,
        "log_name": "pasted",
        "snippet": _clean_text(clean_raw, max_len=600, preserve_newlines=True),
        "repeat_count": 1,
        "is_repeated_stuck": False,
    }


@dataclass
class StuckDiagnosisReport:
    """ローカル 3 点根拠突合の結果カード（すべてゼロ PII・生フルパス除去済）。"""

    fingerprint: str
    error_kind: str
    exception_line: str
    file_hint: str = ""
    line_no: int | None = None
    log_name: str = ""
    repeat_count: int = 1
    is_repeated_stuck: bool = False
    past_resolution: dict[str, Any] | None = None
    source_snippet: str = ""
    source_file: str = ""
    corpus_hits: list[dict[str, Any]] = field(default_factory=list)
    quick_advice_ja: str = ""
    quick_advice_en: str = ""
    prompt_evidence_block: str = ""
    elapsed_ms: float = 0.0
    diagnosed_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fingerprint": self.fingerprint,
            "error_kind": self.error_kind,
            "exception_line": self.exception_line,
            "file_hint": self.file_hint,
            "line_no": self.line_no,
            "log_name": self.log_name,
            "repeat_count": self.repeat_count,
            "is_repeated_stuck": self.is_repeated_stuck,
            "past_resolution": dict(self.past_resolution) if isinstance(self.past_resolution, dict) else None,
            "source_snippet": self.source_snippet,
            "source_file": self.source_file,
            "corpus_hits": [dict(h) for h in self.corpus_hits],
            "quick_advice_ja": self.quick_advice_ja,
            "quick_advice_en": self.quick_advice_en,
            "prompt_evidence_block": self.prompt_evidence_block,
            "elapsed_ms": round(float(self.elapsed_ms), 3),
            "diagnosed_at": float(self.diagnosed_at),
        }


class StuckDiagnosisEngine:
    """エラー・詰まり検知からの < 25 ms ローカル 3 点根拠突合＋解決策自己学習エンジン。"""

    def __init__(
        self,
        *,
        config: Any,
        db: Any,
        corpus_recall: Any = None,
        privacy: Any = None,
    ) -> None:
        self.config = config
        self.db = db
        self.corpus_recall = corpus_recall
        self.privacy = privacy
        self._lock = threading.RLock()
        self._last_report: StuckDiagnosisReport | None = None
        self._proactive_cooldowns: dict[str, float] = {}

    def _workspace_roots(self) -> list[Path]:
        raw_roots = getattr(self.config, "workspace_roots", None) or []
        out: list[Path] = []
        for r in raw_roots:
            try:
                p = Path(r).resolve(strict=False)
                if p not in out:
                    out.append(p)
            except Exception:
                continue
        return out

    # ------------------------------------------------------------------
    # [E2] Path Jail 厳守の該当ソースコード前後 ±10 行抽出
    # ------------------------------------------------------------------
    def _validate_source_file(self, candidate: Path, roots: list[Path]) -> tuple[Path, str] | None:
        try:
            resolved = candidate.resolve(strict=False)
        except (OSError, ValueError, RuntimeError):
            return None
        for nm in (candidate.name, resolved.name):
            if not nm or _is_secret_name(nm):
                return None
            if Path(nm).suffix.lower() not in _SAFE_SOURCE_EXTENSIONS:
                return None
        if not resolved.is_file():
            return None

        matched_root: Path | None = None
        for root in roots:
            if _is_within(resolved, root):
                matched_root = root
                break
        if matched_root is None:
            return None
        try:
            rel = resolved.relative_to(matched_root)
        except ValueError:
            return None
        for part in rel.parts[:-1]:
            if _is_secret_name(part) or part.lower() in _SKIP_SOURCE_DIRS:
                return None
        if self.privacy is not None:
            try:
                match_fn = getattr(self.privacy, "_match_category", None)
                if callable(match_fn) and match_fn("stuck_assist", resolved.name) is not None:
                    return None
            except Exception:
                return None
        return resolved, rel.as_posix()

    def _locate_source_file(self, file_hint: str, roots: list[Path]) -> tuple[Path, str] | None:
        hint = str(file_hint or "").strip().replace("\\", "/")
        if not hint or not roots:
            return None
        hint_p = Path(hint)
        if _is_secret_name(hint_p.name) or hint_p.suffix.lower() not in _SAFE_SOURCE_EXTENSIONS:
            return None

        # 1) Direct relative path match under each workspace_root (O(1))
        if not hint_p.is_absolute():
            for root in roots:
                cand = root / hint_p
                valid = self._validate_source_file(cand, roots)
                if valid is not None:
                    return valid
                # Try under src/ as common layout shortcut
                cand_src = root / "src" / hint_p
                valid_src = self._validate_source_file(cand_src, roots)
                if valid_src is not None:
                    return valid_src

        # 2) Shallow basename fallback search (depth <= 3, deadline 6 ms)
        target_name = hint_p.name.lower()
        deadline = time.perf_counter() + 0.006
        visited = 0
        for root in roots:
            if not root.is_dir():
                continue
            stack: list[tuple[Path, int]] = [(root, 0)]
            while stack and time.perf_counter() < deadline and visited < 220:
                cur, depth = stack.pop()
                try:
                    with os.scandir(cur) as it:
                        for ent in it:
                            visited += 1
                            if visited >= 220 or time.perf_counter() >= deadline:
                                break
                            name = ent.name
                            if not name or name.startswith(".") or _is_secret_name(name):
                                continue
                            try:
                                if ent.is_symlink():
                                    continue
                                if ent.is_dir(follow_symlinks=False):
                                    if depth < 3 and name.lower() not in _SKIP_SOURCE_DIRS:
                                        stack.append((Path(ent.path), depth + 1))
                                elif ent.is_file(follow_symlinks=False) and name.lower() == target_name:
                                    valid = self._validate_source_file(Path(ent.path), roots)
                                    if valid is not None:
                                        return valid
                            except OSError:
                                continue
                except OSError:
                    continue
        return None

    def _extract_source_context(self, file_hint: str, line_no: int | None) -> tuple[str, str]:
        """該当ファイル line_no の前後 ±10 行を読み取り専用で抽出し (rel_file, snippet) を返す。"""
        if not file_hint:
            return "", ""
        roots = self._workspace_roots()
        located = self._locate_source_file(file_hint, roots)
        if located is None:
            return "", ""
        resolved, rel_path = located
        try:
            with open(resolved, "rb") as fh:
                raw = fh.read(_MAX_SOURCE_READ_BYTES)
        except OSError:
            return "", ""
        if b"\x00" in raw[:1024]:
            return "", ""
        lines = raw.decode("utf-8", errors="replace").splitlines()
        if not lines:
            return rel_path, ""
        target = int(line_no) if (isinstance(line_no, int) and line_no > 0) else 1
        target = max(1, min(len(lines), target))
        start_ln = max(1, target - 10)
        end_ln = min(len(lines), target + 10)
        formatted: list[str] = []
        for idx in range(start_ln, end_ln + 1):
            marker = ">>" if idx == target else "  "
            text_ln = _clean_text(lines[idx - 1], max_len=140)
            formatted.append(f"{marker}{idx:4d}: {text_ln}")
        snippet = "\n".join(formatted)
        return rel_path, _clean_text(snippet, max_len=950, preserve_newlines=True)

    # ------------------------------------------------------------------
    # < 25 ms ローカル 3 点根拠突合
    # ------------------------------------------------------------------
    def diagnose_error(
        self,
        error_event: dict[str, Any] | str,
        *,
        active_project: str | None = None,
        lang: str = "ja",
    ) -> StuckDiagnosisReport:
        """エラー情報から [E1] 過去解決メモ + [E2] 該当コード前後行 + [E3] 17k コーパスを < 25 ms で突合する。"""
        t0 = time.perf_counter()
        roots = self._workspace_roots()
        if isinstance(error_event, str):
            ev = _parse_raw_error_text(error_event, roots)
        elif isinstance(error_event, dict):
            ev = dict(error_event)
            # 生スニペットしか渡されなかった場合は補完解析
            if not ev.get("exception_line") and ev.get("snippet"):
                parsed = _parse_raw_error_text(str(ev.get("snippet") or ""), roots)
                for k, v in parsed.items():
                    if not ev.get(k):
                        ev[k] = v
        else:
            ev = _parse_raw_error_text("", roots)

        error_kind = _clean_text(str(ev.get("pattern") or ev.get("error_kind") or "generic_error"), max_len=64)
        exception_line = _clean_text(
            str(ev.get("exception_line") or ev.get("summary") or ev.get("snippet") or error_kind),
            max_len=280,
        )
        file_hint = _clean_file_hint(str(ev.get("file_hint") or ""), roots)
        raw_lno = ev.get("line_no")
        try:
            line_no: int | None = int(raw_lno) if raw_lno is not None else None
        except (TypeError, ValueError):
            line_no = None
        log_name = _clean_text(str(ev.get("log_name") or ""), max_len=80)
        repeat_count = max(1, int(ev.get("repeat_count") or 1))
        is_repeated = bool(ev.get("is_repeated_stuck")) or repeat_count >= 2
        fp = _clean_text(
            str(ev.get("error_fingerprint") or ev.get("fingerprint") or ""),
            max_len=32,
        )
        if not fp:
            fp = compute_error_fingerprint(error_kind, file_hint, line_no, exception_line)

        # [E1] Past Resolution Memory (< 2 ms)
        past_res: dict[str, Any] | None = None
        if self.db is not None and callable(getattr(self.db, "find_error_resolution", None)):
            try:
                found = self.db.find_error_resolution(
                    fingerprint=fp,
                    error_kind=error_kind,
                    error_summary=exception_line,
                )
                if isinstance(found, dict):
                    past_res = {
                        "fingerprint": str(found.get("fingerprint") or ""),
                        "error_kind": str(found.get("error_kind") or ""),
                        "error_summary": _clean_text(str(found.get("error_summary") or ""), max_len=200),
                        "file_hint": _clean_text(str(found.get("file_hint") or ""), max_len=120),
                        "resolution_note": _clean_text(str(found.get("resolution_note") or ""), max_len=400),
                        "hit_count": int(found.get("hit_count") or 1),
                        "match_type": str(found.get("match_type") or "exact_fingerprint"),
                    }
            except Exception:
                past_res = None

        # [E2] Pinpoint Source Context ±10 lines (< 5 ms)
        source_file, source_snippet = self._extract_source_context(file_hint, line_no)

        # [E3] 17k Corpus Recall (< 15 ms)
        corpus_hits: list[dict[str, Any]] = []
        if self.corpus_recall is not None and callable(getattr(self.corpus_recall, "recall", None)):
            try:
                q = f"{exception_line} {file_hint}".strip()
                if q:
                    rec = self.corpus_recall.recall(
                        q,
                        active_project=active_project,
                        limit=3,
                        lang=lang,
                    )
                    for h in (rec.get("hits") or [])[:3]:
                        if not isinstance(h, dict):
                            continue
                        corpus_hits.append(
                            {
                                "rel_path": _clean_text(str(h.get("rel_path") or ""), max_len=120),
                                "mod_id": _clean_text(str(h.get("mod_id") or ""), max_len=80),
                                "genre": _clean_text(str(h.get("genre") or "general"), max_len=32),
                                "excerpt": _clean_text(str(h.get("excerpt") or h.get("excerpt_summary") or ""), max_len=180),
                                "score": round(float(h.get("score") or 0.0), 3),
                            }
                        )
            except Exception:
                corpus_hits = []

        # Build concise JA / EN quick advice (prioritize past_resolution)
        loc_str = f"{source_file or file_hint}:{line_no}" if (source_file or file_hint) and line_no else (source_file or file_hint)
        loc_ja = f"（{loc_str}）" if loc_str else ""
        loc_en = f" ({loc_str})" if loc_str else ""
        short_exc = _clean_text(exception_line, max_len=120)

        if past_res is not None:
            note = past_res["resolution_note"]
            advice_ja = (
                f"前にも同じエラー{loc_ja}が出て、その時は『{note}』で解決したよ！"
                f"今回の例外: {short_exc}"
            )
            advice_en = (
                f'You hit a similar error{loc_en} before and resolved it with: "{note}". '
                f"Current error: {short_exc}"
            )
        else:
            extra_ja_parts: list[str] = []
            extra_en_parts: list[str] = []
            if source_snippet:
                extra_ja_parts.append(f"{source_file} 該当箇所の前後行を確認済み")
                extra_en_parts.append(f"inspected surrounding lines in {source_file}")
            if corpus_hits:
                extra_ja_parts.append(f"関連コーパス {len(corpus_hits)} 件ヒット")
                extra_en_parts.append(f"{len(corpus_hits)} related corpus hit(s)")
            if is_repeated:
                extra_ja_parts.append(f"同一エラー {repeat_count} 回連続検知")
                extra_en_parts.append(f"repeated {repeat_count}x")
            suffix_ja = f"（{' / '.join(extra_ja_parts)}）" if extra_ja_parts else ""
            suffix_en = f" ({'; '.join(extra_en_parts)})" if extra_en_parts else ""
            advice_ja = f"{short_exc}{loc_ja} を検知したよ{suffix_ja}。直ったら『直った！原因は〇〇』と教えてくれれば次から即答するね。"
            advice_en = f"Detected {short_exc}{loc_en}{suffix_en}. Tell me how you fixed it and I will remember it next time."

        # Build compact prompt evidence block (<= 900 chars)
        ev_lines: list[str] = [f"Error[{fp}] ({error_kind}): {short_exc}" + (f" @ {loc_str}" if loc_str else "")]
        if past_res is not None:
            ev_lines.append(f"[E1 PastFix] {past_res['resolution_note'][:220]}")
        if source_snippet:
            # 対象行の前後数行を優先して圧縮
            src_lines = source_snippet.splitlines()
            compact_src = "\n".join(src_lines[:9])
            ev_lines.append(f"[E2 Source:{source_file}]\n{compact_src[:340]}")
        if corpus_hits:
            c_parts = [f"{h['rel_path']}: {h['excerpt'][:90]}" for h in corpus_hits[:2]]
            ev_lines.append("[E3 Corpus] " + " | ".join(c_parts))
        prompt_block = "\n".join(ev_lines)
        if len(prompt_block) > 900:
            prompt_block = prompt_block[:899].rstrip() + "…"

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        report = StuckDiagnosisReport(
            fingerprint=fp,
            error_kind=error_kind,
            exception_line=exception_line,
            file_hint=source_file or file_hint,
            line_no=line_no,
            log_name=log_name,
            repeat_count=repeat_count,
            is_repeated_stuck=is_repeated,
            past_resolution=past_res,
            source_snippet=source_snippet,
            source_file=source_file,
            corpus_hits=corpus_hits,
            quick_advice_ja=_clean_text(advice_ja, max_len=360),
            quick_advice_en=_clean_text(advice_en, max_len=360),
            prompt_evidence_block=prompt_block,
            elapsed_ms=elapsed_ms,
            diagnosed_at=time.time(),
        )
        with self._lock:
            self._last_report = report
        return report

    def get_last_report(self) -> dict[str, Any] | None:
        with self._lock:
            return self._last_report.to_dict() if self._last_report is not None else None

    # ------------------------------------------------------------------
    # 同一指紋クールダウン（既定 300 秒）
    # ------------------------------------------------------------------
    def should_emit_proactive(
        self,
        fingerprint: str,
        *,
        cooldown_sec: float = 300.0,
        now_ts: float | None = None,
    ) -> bool:
        fp = str(fingerprint or "").strip()
        if not fp:
            return True
        now = float(now_ts) if now_ts is not None else time.time()
        cd = max(0.0, float(cooldown_sec))
        with self._lock:
            last = self._proactive_cooldowns.get(fp)
            if last is not None and (now - last) < cd:
                return False
            return True

    def mark_proactive_emitted(self, fingerprint: str, *, now_ts: float | None = None) -> None:
        fp = str(fingerprint or "").strip()
        if not fp:
            return
        now = float(now_ts) if now_ts is not None else time.time()
        with self._lock:
            self._proactive_cooldowns[fp] = now
            if len(self._proactive_cooldowns) > 128:
                oldest = sorted(self._proactive_cooldowns.items(), key=lambda kv: kv[1])[: len(self._proactive_cooldowns) - 128]
                for k, _ in oldest:
                    self._proactive_cooldowns.pop(k, None)

    # ------------------------------------------------------------------
    # 解決策メモの学習保存（C: 100GB 床保護付き）
    # ------------------------------------------------------------------
    def learn_resolution(
        self,
        *,
        fingerprint: str,
        error_kind: str,
        error_summary: str,
        resolution_note: str,
        file_hint: str = "",
        project_tag: str = "",
        storage_frozen: bool = False,
    ) -> dict[str, Any]:
        clean_note = _clean_text(resolution_note, max_len=500)
        if not clean_note:
            raise ValueError("resolution_note must be non-empty")
        fp = _clean_text(fingerprint, max_len=64)
        if not fp:
            fp = compute_error_fingerprint(error_kind or "generic_error", file_hint, None, error_summary or clean_note)
        if storage_frozen:
            return {
                "saved": False,
                "storage_freeze_active": True,
                "fingerprint": fp,
                "resolution_note": clean_note,
            }
        rec = self.db.upsert_error_resolution(
            fingerprint=fp,
            error_kind=error_kind or "generic_error",
            error_summary=_clean_text(error_summary or error_kind or "error", max_len=280),
            resolution_note=clean_note,
            file_hint=_clean_text(file_hint, max_len=140),
            project_tag=_clean_text(project_tag, max_len=64),
        )
        return {
            "saved": True,
            "storage_freeze_active": False,
            "fingerprint": fp,
            "resolution": rec,
        }

    # ------------------------------------------------------------------
    # murmur_observer 用 1 行テキスト助け舟
    # ------------------------------------------------------------------
    def build_murmur_hint(self, report: StuckDiagnosisReport, *, lang: str = "ja") -> str:
        log_lbl = report.log_name or "build.log"
        short_exc = _clean_text(report.exception_line, max_len=72)
        loc = f"{report.file_hint}:{report.line_no}" if (report.file_hint and report.line_no) else report.file_hint
        loc_part = f" ({loc})" if loc else ""
        if str(lang or "ja").startswith("ja"):
            if report.past_resolution is not None:
                return f"💡 {log_lbl} で {short_exc}{loc_part} を検知 — 過去の解決メモあり"
            if report.source_snippet:
                return f"💡 {log_lbl} で {short_exc}{loc_part} を検知 — 該当コード前後を確認済み"
            return f"💡 {log_lbl} で {short_exc}{loc_part} を検知"
        if report.past_resolution is not None:
            return f"💡 {log_lbl}: {short_exc}{loc_part} — past fix memory found"
        if report.source_snippet:
            return f"💡 {log_lbl}: {short_exc}{loc_part} — source context ready"
        return f"💡 {log_lbl}: {short_exc}{loc_part}"
