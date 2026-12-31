"""WP2: 明示トリガー限定・ゼロ常時監視の安全クリップボード連携（ClipboardAssist）。

- Python 標準ライブラリのみ（Win32 ctypes CF_UNICODETEXT オンデマンド単発読取・64-bit 安全バインディング）。
- 背景クリップボード常時監視（リスナー登録やポーリングスレッド）は物理ゼロ。
- 3 重プライバシー防衛ゲート:
    Gate 1: PolicyConfig.clipboard_assist_enabled
    Gate 2: PrivacyFilter.check_probe() 保護窓遮断（クリップボード未オープン）
    Gate 3: looks_like_raw_secret() による生秘密鍵・単体 API キー・高エントロピー生パスワードの 0 bytes 即破棄
- 4 種自動トリアージ:
    1) error_diagnose -> StuckDiagnosisEngine (< 25 ms 3 点突合) + WorkingMemory
    2) url_research   -> ResearchEngine (SSRF 完全防御 + 3 段 X 読解) + WorkingMemory
    3) commitment_add -> CommitmentLedger タスク登録
    4) text_explain_or_translate -> :18080 NPU（オフライン時は決定論的構造サマリー）+ WorkingMemory
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import math
import re
import sys
import time
from typing import Any, Callable

from reverie.agency.research_engine import ResearchEngine, SSRFBlockedError, extract_urls
from reverie.agency.stuck_assist import detect_stuck_chat_intent
from reverie.memory.corpus_taxonomy import _strip_os_usernames_from_text
from reverie.senses.privacy_filter import scrub_sensitive_text

__all__ = [
    "SafeClipboardReader",
    "ClipboardAssistEngine",
    "looks_like_raw_secret",
    "detect_clipboard_chat_intent",
]

CF_UNICODETEXT = 13

_WIN_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]+")
_POSIX_ABS_PATH_RE = re.compile(
    r"(?:^|(?<=[\s(\['\"]))/(?:home|Users|mnt|var|opt|srv|etc|root)/[^\s\"'<>|]+"
)
_MULTI_SPACE_RE = re.compile(r"\s+")

# --- Gate 3: 生秘密鍵・単体 API キー・高エントロピー生パスワード検出 ---
_PEM_BLOCK_RE = re.compile(r"-----BEGIN\s+[A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----", re.IGNORECASE)
_SINGLE_TOKEN_SECRET_RE = re.compile(
    r"^(?:(?:Bearer|Basic)\s+)?"
    r"(?:sk-[A-Za-z0-9_\-]{12,}|sk_(?:live|test)_[A-Za-z0-9_\-]{12,}|"
    r"ghp_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_\-]{16,}|"
    r"hf_[A-Za-z0-9]{16,}|npm_[A-Za-z0-9]{16,}|ya29\.[A-Za-z0-9_\-]{20,}|"
    r"AIza[A-Za-z0-9_\-]{20,}|xox[abps]-[A-Za-z0-9\-]{16,}|AKIA[0-9A-Z]{16}|"
    r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})$"
)
_STANDALONE_KV_SECRET_RE = re.compile(
    r"^[A-Za-z0-9_]*?(?:api_?key|password|passwd|pwd|secret(?:_?key)?|private_?key|access_?key|auth_?token|token)\s*[:=]\s*\S+$",
    re.IGNORECASE,
)

# --- 明示チャット意図パーサ ---
_CLIPBOARD_TRIGGER_RE = re.compile(
    r"コピーした(?:やつ|内容|もの|文章|テキスト|エラー|ログ|コード|URL|リンク|記事)|"
    r"クリップボード(?:の|を|に|から)?|"
    r"\b(?:my\s+)?clipboard\b|\bwhat\s+i\s+copied\b|\bcopied\s+(?:text|error|url|link|code|log)\b",
    re.IGNORECASE,
)
_MODE_TODO_RE = re.compile(
    r"タスク|やること|リマインド|あとでやる|覚えといて|覚えておいて|\bto-?do\b|\btask\b|\bremind\b",
    re.IGNORECASE,
)
_MODE_DIAG_RE = re.compile(
    r"エラー|診断|直し|原因|デバッグ|トレース|\berror\b|\bdiagnose\b|\bdebug\b|\bfix\b|\btraceback\b",
    re.IGNORECASE,
)
_MODE_TRANSLATE_RE = re.compile(r"翻訳|訳して|日本語に|英語に|\btranslate\b", re.IGNORECASE)
_MODE_SUMMARIZE_RE = re.compile(r"要約|まとめ|整理|要点|説明|\bsummarize\b|\bsummary\b|\bexplain\b", re.IGNORECASE)
_MODE_URL_RE = re.compile(r"\burl\b|リンク|調べて|リサーチ|\bresearch\b|\bfetch\b", re.IGNORECASE)


def _clean_text(text: str, *, max_len: int = 360) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    out = _strip_os_usernames_from_text(scrub_sensitive_text(raw))
    out = _WIN_DRIVE_PATH_RE.sub("<PATH>", out)
    out = _POSIX_ABS_PATH_RE.sub("<PATH>", out)
    out = _MULTI_SPACE_RE.sub(" ", out).strip()
    if max_len > 0 and len(out) > max_len:
        out = out[: max_len - 1].rstrip() + "…"
    return out


def _shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    freq: dict[str, int] = {}
    for ch in s:
        freq[ch] = freq.get(ch, 0) + 1
    n = float(len(s))
    return -sum((c / n) * math.log2(c / n) for c in freq.values())


def looks_like_raw_secret(text: str) -> tuple[bool, str]:
    """単体の秘密鍵・API トークン・高エントロピー生パスワードを検出する（0 bytes 保護ゲート）。"""
    if not isinstance(text, str):
        return False, ""
    stripped = text.strip()
    if not stripped:
        return False, ""

    # 1) PEM 秘密鍵ブロック
    if _PEM_BLOCK_RE.search(stripped):
        return True, "pem_private_key"

    # 2) 単体 API トークン / JWT / Bearer トークン
    if "\n" not in stripped and "\r" not in stripped and _SINGLE_TOKEN_SECRET_RE.match(stripped):
        return True, "api_token"

    # 3) 単体 1〜2 行の SECRET=... / PASSWORD=... 定義のみ
    non_empty_lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    if 1 <= len(non_empty_lines) <= 2 and all(_STANDALONE_KV_SECRET_RE.match(ln) for ln in non_empty_lines):
        return True, "secret_assignment"

    # 4) 空白を含まない高エントロピー単体パスワード文字列
    if (
        len(non_empty_lines) == 1
        and 12 <= len(stripped) <= 128
        and not any(ch.isspace() for ch in stripped)
    ):
        low = stripped.lower()
        # URL・ファイルパス・例外名・JSON 開始は除外
        if (
            low.startswith(("http://", "https://", "file://", "ftp://"))
            or "/" in stripped
            or "\\" in stripped
            or stripped.startswith(("{", "["))
            or re.search(r"(?:Error|Exception)$", stripped)
        ):
            return False, ""
        has_lower = any("a" <= c <= "z" for c in stripped)
        has_upper = any("A" <= c <= "Z" for c in stripped)
        has_digit = any("0" <= c <= "9" for c in stripped)
        has_sym = any(not c.isalnum() for c in stripped)
        classes = int(has_lower) + int(has_upper) + int(has_digit) + int(has_sym)
        if classes >= 3 and _shannon_entropy(stripped) >= 3.4:
            return True, "high_entropy_secret"

    return False, ""


def detect_clipboard_chat_intent(text: str) -> dict[str, Any] | None:
    """日英自然文から明示クリップボード補助要求を判定する。"""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw or not _CLIPBOARD_TRIGGER_RE.search(raw):
        return None

    if _MODE_TODO_RE.search(raw):
        mode = "todo"
    elif _MODE_DIAG_RE.search(raw):
        mode = "diagnose"
    elif _MODE_TRANSLATE_RE.search(raw):
        mode = "translate"
    elif _MODE_URL_RE.search(raw):
        mode = "url"
    elif _MODE_SUMMARIZE_RE.search(raw):
        mode = "summarize"
    else:
        mode = "auto"

    return {
        "is_clipboard_intent": True,
        "mode": mode,
        "instruction": raw,
    }


class SafeClipboardReader:
    """明示操作時の単発読み取り専用クリップボードリーダー（64-bit 安全 ctypes・背景監視ゼロ）。"""

    def __init__(
        self,
        *,
        clipboard_fn: Callable[[], str] | None = None,
        max_chars: int = 8000,
    ) -> None:
        self._clipboard_fn = clipboard_fn
        self.max_chars = max(256, int(max_chars))
        self._user32: Any = None
        self._kernel32: Any = None

    def _bind_win32(self) -> tuple[Any, Any]:
        if self._user32 is not None and self._kernel32 is not None:
            return self._user32, self._kernel32
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)

        u.OpenClipboard.argtypes = [wintypes.HWND]
        u.OpenClipboard.restype = wintypes.BOOL
        u.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        u.IsClipboardFormatAvailable.restype = wintypes.BOOL
        u.GetClipboardData.argtypes = [wintypes.UINT]
        u.GetClipboardData.restype = ctypes.c_void_p
        u.CloseClipboard.argtypes = []
        u.CloseClipboard.restype = wintypes.BOOL

        k.GlobalLock.argtypes = [ctypes.c_void_p]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalUnlock.argtypes = [ctypes.c_void_p]
        k.GlobalUnlock.restype = wintypes.BOOL

        self._user32 = u
        self._kernel32 = k
        return u, k

    def read_once(self) -> tuple[str, str | None]:
        """クリップボードの Unicode テキストを 1 回だけ安全に読み取る。"""
        if self._clipboard_fn is not None:
            try:
                val = self._clipboard_fn()
                return str(val or "")[: self.max_chars], None
            except Exception as exc:
                return "", f"{type(exc).__name__}: {exc}"

        if sys.platform != "win32":
            return "", "unsupported_platform"

        try:
            u, k = self._bind_win32()
        except Exception as exc:
            return "", f"win32_bind_failed: {type(exc).__name__}"

        opened = False
        for _ in range(3):
            if u.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.01)
        if not opened:
            return "", "clipboard_busy"

        handle = None
        locked = False
        try:
            if not u.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return "", None
            handle = u.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return "", None
            ptr = k.GlobalLock(handle)
            if not ptr:
                return "", "clipboard_lock_failed"
            locked = True
            text = ctypes.wstring_at(ptr)
            return str(text or "")[: self.max_chars], None
        except Exception as exc:
            return "", f"{type(exc).__name__}: {exc}"
        finally:
            if locked and handle:
                try:
                    k.GlobalUnlock(handle)
                except Exception:
                    pass
            try:
                u.CloseClipboard()
            except Exception:
                pass


class ClipboardAssistEngine:
    """3 重プライバシー遮断＋4 種自動トリアージを備えたオンデマンド安全クリップボード補助エンジン。"""

    def __init__(
        self,
        *,
        policy: Any,
        privacy: Any,
        probe: Any,
        stuck_diagnosis: Any = None,
        research_engine: Any = None,
        commitments: Any = None,
        working_memory: Any = None,
        engram: Any = None,
        reader: SafeClipboardReader | None = None,
        clipboard_fn: Callable[[], str] | None = None,
        event_bus: Any = None,
    ) -> None:
        self.policy = policy
        self.privacy = privacy
        self.probe = probe
        self.stuck_diagnosis = stuck_diagnosis
        self.research_engine = research_engine
        self.commitments = commitments
        self.working_memory = working_memory
        self.engram = engram
        self.reader = reader if reader is not None else SafeClipboardReader(clipboard_fn=clipboard_fn)
        self.event_bus = event_bus

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_bus is None or not callable(getattr(self.event_bus, "publish", None)):
            return
        try:
            self.event_bus.publish(event_type, payload)
        except Exception:
            pass

    @staticmethod
    def _is_single_url(text: str) -> str | None:
        s = text.strip()
        if not s or "\n" in s or "\r" in s or any(ch.isspace() for ch in s):
            return None
        if re.match(r"^https?://[^\s<>\"']+$", s, re.IGNORECASE):
            return s
        return None

    @staticmethod
    def _detect_content_kind(text: str) -> str:
        s = text.strip()
        if not s:
            return "text"
        if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
            try:
                json.loads(s)
                return "json"
            except Exception:
                pass
        if re.search(r"\b(?:def |class |import |function |const |let |public |private |fn |#include )", s):
            return "code"
        ascii_letters = sum(1 for c in s if "a" <= c.lower() <= "z")
        ja_chars = sum(1 for c in s if ("\u3040" <= c <= "\u30ff") or ("\u4e00" <= c <= "\u9fff"))
        if ascii_letters >= 20 and ascii_letters > ja_chars * 3:
            return "english_text"
        return "text"

    def _deterministic_text_summary(self, clean_text: str, *, mode: str, lang: str) -> str:
        is_ja = lang == "ja"
        lines = [ln.strip() for ln in clean_text.splitlines() if ln.strip()]
        line_cnt = max(1, len(lines))
        char_cnt = len(clean_text)
        kind = self._detect_content_kind(clean_text)
        kind_labels_ja = {"json": "JSONデータ", "code": "コード断片", "english_text": "英文テキスト", "text": "テキスト"}
        kind_labels_en = {"json": "JSON data", "code": "code snippet", "english_text": "English text", "text": "text"}
        lead = _clean_text(lines[0] if lines else clean_text, max_len=140)
        tail = _clean_text(lines[1], max_len=90) if len(lines) >= 2 else ""

        if is_ja:
            k_lbl = kind_labels_ja.get(kind, "テキスト")
            extra = f" / 続き: {tail}" if tail else ""
            if mode == "translate":
                return (
                    f"クリップボードの{k_lbl}（{line_cnt}行・{char_cnt}文字）を確認したよ。"
                    f"現在はオフライン縮退中のため原文要点のみ提示するね: 『{lead}』{extra}"
                )
            return (
                f"クリップボードの{k_lbl}（{line_cnt}行・{char_cnt}文字）の要点だよ: "
                f"『{lead}』{extra}（必要なら『それをノートに保存して』や『それをタスクに入れて』と言ってね！）"
            )
        k_lbl = kind_labels_en.get(kind, "text")
        extra = f" / next: {tail}" if tail else ""
        return (
            f"Clipboard {k_lbl} ({line_cnt} line(s), {char_cnt} chars): "
            f'"{lead}"{extra}. Say "save that to a note" or "add that to my todo list" anytime.'
        )

    def assist(
        self,
        *,
        instruction: str = "",
        mode: str = "auto",
        text_override: str | None = None,
        active_project: str = "",
        lang: str = "ja",
        storage_frozen: bool = False,
    ) -> dict[str, Any]:
        """明示トリガーでクリップボードを 1 回だけ安全読取し、最適エンジンへ自動トリアージする。"""
        t0 = time.perf_counter()
        norm_lang = "ja" if str(lang or "ja").strip().lower().startswith("ja") else "en"
        is_ja = norm_lang == "ja"
        norm_mode = str(mode or "auto").strip().lower()
        inst = str(instruction or "").strip()

        # Gate 1: Policy disabled
        if self.policy is not None and not bool(getattr(self.policy, "clipboard_assist_enabled", True)):
            return {
                "status": "disabled",
                "category": "none",
                "clipboard_opened": False,
                "stored_bytes": 0,
                "reply": (
                    "クリップボード補助は現在オフになっているよ。設定から有効にできるからね。"
                    if is_ja
                    else "Clipboard assist is currently disabled in policy settings."
                ),
            }

        # Gate 2: PrivacyFilter protected window check BEFORE touching clipboard
        if self.privacy is not None and self.probe is not None:
            try:
                decision = self.privacy.check_probe(self.probe)
                if getattr(decision, "blocked", False):
                    return {
                        "status": "blocked_privacy",
                        "category": "none",
                        "reason": "privacy_shield_active",
                        "matched_category": getattr(decision, "matched_category", None),
                        "clipboard_opened": False,
                        "stored_bytes": 0,
                        "reply": (
                            "今はプライバシー保護対象の画面が開いているため、クリップボードを読み取らず保護したよ。"
                            if is_ja
                            else "A privacy-protected window is active, so I did not read your clipboard."
                        ),
                    }
            except Exception:
                return {
                    "status": "blocked_privacy",
                    "category": "none",
                    "reason": "privacy_precheck_error",
                    "matched_category": None,
                    "clipboard_opened": False,
                    "stored_bytes": 0,
                    "reply": (
                        "プライバシー事前検査に失敗したため、安全のためクリップボードを読み取らず保護したよ。"
                        if is_ja
                        else "Privacy precheck failed, so I skipped reading the clipboard for safety."
                    ),
                }

        # On-demand single read (never background)
        clipboard_opened = text_override is None
        if text_override is not None:
            raw_text = str(text_override)[: self.reader.max_chars]
            read_err = None
        else:
            raw_text, read_err = self.reader.read_once()

        if read_err:
            return {
                "status": "read_error",
                "category": "none",
                "reason": read_err,
                "clipboard_opened": clipboard_opened,
                "stored_bytes": 0,
                "reply": (
                    "クリップボードを読み取れなかったよ。テキストをコピーしてからもう一度試してね。"
                    if is_ja
                    else "I could not read text from the clipboard. Please copy plain text and try again."
                ),
            }

        if not raw_text or not raw_text.strip():
            return {
                "status": "empty",
                "category": "none",
                "clipboard_opened": clipboard_opened,
                "stored_bytes": 0,
                "reply": (
                    "クリップボードにテキストが入っていないみたい。エラーや URL、文章をコピーしてから呼んでね。"
                    if is_ja
                    else "Your clipboard has no text right now. Copy an error, URL, or snippet and try again."
                ),
            }

        # Gate 3: Raw secret / password / private key -> immediate 0-byte discard!
        is_secret, secret_reason = looks_like_raw_secret(raw_text)
        if is_secret:
            raw_text = ""  # 即座に参照を切る
            return {
                "status": "blocked_secret",
                "category": "none",
                "reason": secret_reason,
                "clipboard_opened": clipboard_opened,
                "stored_bytes": 0,
                "reply": (
                    "パスワードや秘密鍵のような文字列だったため、読み取らず保護しました。"
                    if is_ja
                    else "That looks like a password or secret key, so I discarded it without storing anything."
                ),
            }

        # Scrubbed representation for triage (keep filename hints for error diagnosis via scrub_sensitive_text)
        scrubbed_for_diag = scrub_sensitive_text(raw_text)
        scrubbed_clean = _clean_text(raw_text, max_len=2400)
        single_url = self._is_single_url(raw_text)
        urls_in_text = extract_urls(raw_text)

        # Auto triage category decision
        if norm_mode == "todo" or (norm_mode == "auto" and inst and _MODE_TODO_RE.search(inst)):
            category = "commitment_add"
        elif (
            norm_mode == "diagnose"
            or (norm_mode == "auto" and inst and _MODE_DIAG_RE.search(inst))
            or (
                norm_mode == "auto"
                and (detect_stuck_chat_intent(scrubbed_for_diag) or {}).get("kind") == "pasted_error"
            )
        ):
            category = "error_diagnose"
        elif (
            norm_mode == "url"
            or (norm_mode == "auto" and single_url is not None)
            or (norm_mode == "auto" and inst and _MODE_URL_RE.search(inst) and bool(urls_in_text))
        ):
            category = "url_research"
        else:
            category = "text_explain_or_translate"

        result_payload: dict[str, Any] = {
            "status": "ok",
            "category": category,
            "clipboard_opened": clipboard_opened,
            "elapsed_ms": 0.0,
        }

        # --- Route 1: Commitment / Task registration ---
        if category == "commitment_add":
            first_line = next((ln.strip() for ln in scrubbed_clean.splitlines() if ln.strip()), scrubbed_clean)
            title = _clean_text(first_line, max_len=80) or ("クリップボードからのメモ" if is_ja else "Clipboard task")
            detail = _clean_text(scrubbed_clean, max_len=240)
            rec = None
            if self.commitments is not None and callable(getattr(self.commitments, "create", None)):
                rec = self.commitments.create(
                    title=title,
                    detail=detail,
                    project_tag=_clean_text(active_project, max_len=48),
                    source="clipboard",
                )
            if self.working_memory is not None:
                try:
                    self.working_memory.add_entities([title], storage_frozen=storage_frozen)
                except Exception:
                    pass
            reply = (
                f"コピー内容をタスク『{title}』としてやることリストに登録したよ！"
                if is_ja
                else f'Added your clipboard item as task "{title}"!'
            )
            result_payload.update({"reply": reply, "commitment": rec, "emotion": "cheerful"})

        # --- Route 2: Error / Traceback -> StuckDiagnosisEngine (< 25 ms 3-point join) ---
        elif category == "error_diagnose" and self.stuck_diagnosis is not None:
            report = self.stuck_diagnosis.diagnose_error(
                scrubbed_for_diag,
                active_project=active_project or None,
                lang=norm_lang,
            )
            rep_dict = report.to_dict()
            reply = str(rep_dict.get("quick_advice_ja") if is_ja else rep_dict.get("quick_advice_en") or "")
            if self.working_memory is not None:
                try:
                    self.working_memory.set_last_error(
                        {
                            "fingerprint": rep_dict.get("fingerprint", ""),
                            "error_kind": rep_dict.get("error_kind", "generic_error"),
                            "exception_line": rep_dict.get("exception_line", ""),
                            "file_hint": rep_dict.get("file_hint", ""),
                            "line_no": rep_dict.get("line_no"),
                            "log_name": "clipboard",
                            "candidate_fix": (
                                (rep_dict.get("past_resolution") or {}).get("resolution_note", "")
                                if isinstance(rep_dict.get("past_resolution"), dict)
                                else ""
                            ),
                        },
                        storage_frozen=storage_frozen,
                    )
                    self.working_memory.set_last_finding(
                        origin="stuck_diagnosis",
                        title=str(rep_dict.get("exception_line") or "Clipboard Error")[:80],
                        summary=reply,
                        storage_frozen=storage_frozen,
                    )
                except Exception:
                    pass
            result_payload.update(
                {
                    "reply": reply,
                    "diagnosis": rep_dict,
                    "emotion": "curious" if rep_dict.get("past_resolution") else "gentle",
                }
            )

        # --- Route 3: Public URL / X post -> ResearchEngine (SSRF protected) ---
        elif category == "url_research" and self.research_engine is not None:
            target_url = single_url or (urls_in_text[0] if urls_in_text else "")
            try:
                bundle = self.research_engine.research(
                    query=inst or target_url,
                    urls=[target_url] if target_url else None,
                    lang=norm_lang,
                )
                reply = ResearchEngine.synthesize_offline_answer(bundle, lang=norm_lang)
                sources = [it.to_source_dict() for it in (bundle.items or [])[:5]]
                blocked_urls = list(bundle.blocked_urls or [])
                if blocked_urls and not bundle.items:
                    result_payload["status"] = "blocked_url"
                if self.working_memory is not None and reply:
                    try:
                        title_u = (
                            str(bundle.items[0].title)[:80]
                            if bundle.items
                            else _clean_text(target_url, max_len=80)
                        )
                        self.working_memory.set_last_finding(
                            origin="research",
                            title=title_u,
                            summary=reply,
                            sources=sources,
                            storage_frozen=storage_frozen,
                        )
                        self.working_memory.add_entities([title_u], storage_frozen=storage_frozen)
                    except Exception:
                        pass
                result_payload.update(
                    {
                        "reply": reply,
                        "research": {
                            "url": _clean_text(target_url, max_len=160),
                            "sources": sources,
                            "blocked_urls": blocked_urls,
                        },
                        "emotion": "curious",
                    }
                )
            except SSRFBlockedError as exc:
                result_payload.update(
                    {
                        "status": "blocked_url",
                        "reason": str(exc),
                        "reply": (
                            "ローカル／プライベート IP や許可されていない URL はセキュリティ保護のため読み取りを遮断したよ。"
                            if is_ja
                            else "Blocked that URL for SSRF / private-network safety."
                        ),
                        "emotion": "gentle",
                    }
                )

        # --- Route 4: Code / Foreign Language / Text summarize or translate ---
        else:
            category = "text_explain_or_translate"
            result_payload["category"] = category
            reply = ""
            if self.engram is not None and callable(getattr(self.engram, "chat_completions", None)):
                try:
                    sys_msg = (
                        "You are Reverie, a concise desktop partner. Summarize or translate the scrubbed clipboard text in 2-4 helpful sentences."
                        if not is_ja
                        else "あなたはデスクトップ相棒Reverieです。マスク済みクリップボード内容を日本語で2〜4文で簡潔に要約・解説または翻訳してください。"
                    )
                    user_prompt = (
                        f"指示: {inst or ('翻訳して' if norm_mode == 'translate' else '要約して')}\n内容:\n{scrubbed_clean[:1200]}"
                        if is_ja
                        else f"Instruction: {inst or norm_mode}\nContent:\n{scrubbed_clean[:1200]}"
                    )
                    resp = self.engram.chat_completions(
                        messages=[
                            {"role": "system", "content": sys_msg},
                            {"role": "user", "content": user_prompt},
                        ],
                        ek_allow_upstream=False,
                        priority="p1",
                        max_new_tokens=160,
                    )
                    if isinstance(resp, dict) and not resp.get("offline_degraded"):
                        choices = resp.get("choices") or []
                        if choices and isinstance(choices[0], dict):
                            reply = _clean_text(
                                str((choices[0].get("message") or {}).get("content") or ""),
                                max_len=520,
                            )
                except Exception:
                    reply = ""

            if not reply:
                reply = self._deterministic_text_summary(scrubbed_clean, mode=norm_mode, lang=norm_lang)

            first_ln = next((ln.strip() for ln in scrubbed_clean.splitlines() if ln.strip()), "Clipboard")
            title_c = _clean_text(first_ln, max_len=80)
            if self.working_memory is not None:
                try:
                    self.working_memory.set_last_finding(
                        origin="clipboard_assist",
                        title=title_c,
                        summary=reply,
                        storage_frozen=storage_frozen,
                    )
                    self.working_memory.add_entities([title_c], storage_frozen=storage_frozen)
                except Exception:
                    pass
            result_payload.update({"reply": reply, "emotion": "warm"})

        result_payload["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
        self._emit(
            "clipboard_assist_done",
            {
                "status": result_payload.get("status", "ok"),
                "category": result_payload.get("category", category),
                "elapsed_ms": result_payload["elapsed_ms"],
            },
        )
        return result_payload
