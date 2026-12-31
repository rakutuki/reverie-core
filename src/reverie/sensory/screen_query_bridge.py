"""画面質問ブリッジ (Track 1-C)。

「今の画面の右下のアリスがなんて言っているか翻訳して音声で教えて」のような
口頭/チャットの画面クエリを解釈し、プライバシー事前検査 -> OCR 翻訳 (engram :18080)
-> 任意の TTS 発声 -> HUD / 視線 / リップシンク用メタ返却までを 1 呼び出しで完結させる。

依存は Python 標準ライブラリのみ。engram 側コードには一切触れない (HTTP API 経由)。
"""

from __future__ import annotations

import importlib
import inspect
import re
import threading
import time
from typing import Any, Callable

__all__ = ["parse_screen_query_intent", "ScreenQueryBridge"]


# ---------------------------------------------------------------------------
# 意図解析
# ---------------------------------------------------------------------------

_REGION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("bottom-right", re.compile(r"右下|bottom[\s_-]?right", re.I)),
    ("bottom-left", re.compile(r"左下|bottom[\s_-]?left", re.I)),
    ("top-right", re.compile(r"右上|top[\s_-]?right", re.I)),
    ("top-left", re.compile(r"左上|top[\s_-]?left", re.I)),
    ("subtitle", re.compile(r"字幕|subtitles?|captions?", re.I)),
    ("bottom", re.compile(r"(?<!以)下(?!記)|\bbottom\b", re.I)),
    ("top", re.compile(r"(?<![以画])上(?!記)|\btop\b", re.I)),
]

_SCREEN_KEYWORDS = re.compile(
    r"画面|スクリーン|字幕|ディスプレイ|ダイアログ|\bscreen\b|\bsubtitles?\b|\bcaptions?\b|on[\s-]screen|\bdialog\b",
    re.I,
)
_ACTION_KEYWORDS = re.compile(
    r"訳|翻訳|言って|言っている|言ってる|言う|なんて|何て|何と|なんと|教えて|読んで|読み上げ|しゃべ|喋|話し|"
    r"見て|確認|診断|原因|直|解決|まとめ|要約|整理|"
    r"translate|saying|\bsays?\b|\bsaid\b|\bread\b|\btell\b|\bwhat\b|\bspeak\b|"
    r"\bcheck\b|\bdiagnose\b|\bfix\b|\bexplain\b|\bsummarize\b|\bsummary\b",
    re.I,
)
_ERROR_QUERY_KEYWORDS = re.compile(
    r"エラー|例外|失敗|クラッシュ|不具合|バグ|警告|ダイアログ|原因|どう直|直し方|解決|"
    r"\berror\b|\bexception\b|\bfail(?:ed|ure)?\b|\bcrash\b|\bdiagnose\b|\bdebug\b|\bfix\b|\btraceback\b",
    re.I,
)
_SUMMARIZE_QUERY_KEYWORDS = re.compile(
    r"要約|要点|まとめ|整理|内容を教えて|何が書い|何が表示|"
    r"\bsummarize\b|\bsummary\b|\bkey\s+points?\b|\bwhat['’]?s\s+on\s+(?:my\s+)?screen\b",
    re.I,
)
_TTS_KEYWORDS = re.compile(
    r"音声|声で|読み上げ|しゃべって|話して|\bspeak\b|read\s+aloud|\bvoice\b", re.I
)
_LITERAL_KEYWORDS = re.compile(r"直訳|\bliteral", re.I)
_TO_EN_KEYWORDS = re.compile(r"英語に|英語で|to\s+english|in\s+english", re.I)

_NAME_CHARS = "ァ-ヶー・一-龥A-Za-z0-9_"
_JP_QUOTED_SPEAKER = re.compile(r"[「『]([^」』]{1,40})[」』]\s*[がは]")
_JP_SPEAKER = re.compile(
    r"(?:^|(?<=[のはを、,\s「]))"
    rf"([{_NAME_CHARS}]+)"
    r"[がは](?:なんて|何て|何と|なんと|何を|なにを|なに|何)?(?:言|喋|しゃべ|話|いっ)"
)
_EN_NAME = r"([A-Za-z][A-Za-z0-9_'\-]*)"
_EN_SPEAKER_PATTERNS = [
    re.compile(
        r"what(?:['’]s|\s+is|\s+was|\s+are)?\s+" + _EN_NAME + r"\s+(?:saying|say|says|talking|speaking|telling)",
        re.I,
    ),
    re.compile(r"what\s+(?:did|does|do)\s+" + _EN_NAME + r"\s+say", re.I),
    re.compile(r"translate\s+what\s+" + _EN_NAME + r"\s+(?:is\s+saying|says|said)", re.I),
]
_SPEAKER_PREFIX_STRIP = re.compile(r"^(?:今の|今|この|画面|右下|左下|右上|左上|字幕|下|上)+")
_SPEAKER_STOPWORDS = {
    "", "誰", "だれ", "彼", "彼女", "みんな", "相手", "キャラ", "キャラクター", "人", "女性", "男性",
    "音声", "画面", "字幕", "何", "今",
    "the", "he", "she", "they", "everyone", "everybody", "someone", "anyone", "it", "that",
    "this", "people", "character", "npc", "who", "somebody",
}


def _detect_region(text: str) -> str:
    for name, pat in _REGION_PATTERNS:
        if pat.search(text):
            return name
    return "auto"


def _extract_speaker(text: str) -> str:
    candidates: list[str] = []
    for m in _JP_QUOTED_SPEAKER.finditer(text):
        candidates.append(m.group(1))
    for m in _JP_SPEAKER.finditer(text):
        candidates.append(m.group(1))
    for pat in _EN_SPEAKER_PATTERNS:
        for m in pat.finditer(text):
            candidates.append(m.group(1))
    for cand in candidates:
        name = _SPEAKER_PREFIX_STRIP.sub("", cand.strip())
        if name.lower() in _SPEAKER_STOPWORDS:
            continue
        return name
    return ""


def parse_screen_query_intent(text: str) -> dict[str, Any]:
    """画面クエリ文から意図を抽出する（v2: dialogue_translate / error_diagnose / screen_summarize）。"""
    text = text if isinstance(text, str) else ""
    region_hint = _detect_region(text)
    has_screen = bool(_SCREEN_KEYWORDS.search(text))
    has_action = bool(_ACTION_KEYWORDS.search(text))
    has_region = region_hint != "auto"
    is_query = has_action and (has_screen or has_region)
    if _ERROR_QUERY_KEYWORDS.search(text):
        query_mode = "error_diagnose"
    elif _SUMMARIZE_QUERY_KEYWORDS.search(text):
        query_mode = "screen_summarize"
    else:
        query_mode = "dialogue_translate"
    return {
        "is_screen_query": bool(is_query),
        "query_mode": query_mode,
        "window_query": "foreground",
        "region_hint": region_hint,
        "speaker_hint": _extract_speaker(text) if text else "",
        "target_lang": "en" if _TO_EN_KEYWORDS.search(text) else "ja",
        "style_mode": "literal_clean" if _LITERAL_KEYWORDS.search(text) else "persona_explain",
        "speak_tts": bool(_TTS_KEYWORDS.search(text)),
    }


# ---------------------------------------------------------------------------
# 内部ユーティリティ
# ---------------------------------------------------------------------------

_FALLBACK_SCRUB_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[REDACTED_KEY]"),
    (re.compile(r"\b(?:sk|pk|rk|ghp|gho|xox[abps])[-_][A-Za-z0-9_\-]{16,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{16,}"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|token)\b(\s*[:=：＝]\s*)\S+"), r"\1\2[REDACTED]"),
    (re.compile(r"\b[0-9a-fA-F]{40,}\b"), "[REDACTED_HEX]"),
]

_scrub_impl: Callable[[str], str] | None = None


def _fallback_scrub(text: str) -> str:
    for pat, rep in _FALLBACK_SCRUB_RULES:
        text = pat.sub(rep, text)
    return text


def scrub_sensitive_text(text: str) -> str:
    """プロジェクト既存のスクラバ（privacy_filter）を優先し、無ければ内蔵ルールで代替する。"""
    global _scrub_impl
    if _scrub_impl is None:
        impl: Callable[[str], str] = _fallback_scrub
        for mod_name in (
            "reverie.senses.privacy_filter",
            "reverie.privacy.scrub",
            "reverie.privacy",
            "reverie.sensory.privacy",
            "reverie.sensory.scrub",
            "reverie.scrub",
        ):
            try:
                fn = getattr(importlib.import_module(mod_name), "scrub_sensitive_text", None)
            except Exception:
                continue
            if callable(fn):
                impl = fn
                break
        _scrub_impl = impl
    try:
        return str(_scrub_impl(text))
    except Exception:
        return _fallback_scrub(text)


def _call_flex(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """シグネチャが受け付けるキーワードだけを渡して呼ぶ (DB 層の差異吸収用)。"""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(*args, **kwargs)
    return fn(*args, **{k: v for k, v in kwargs.items() if k in params})


def _field(obj: Any, *names: str) -> Any:
    for n in names:
        if isinstance(obj, dict):
            if n in obj:
                return obj[n]
        elif obj is not None and hasattr(obj, n):
            return getattr(obj, n)
    return None


_AUDIO_KEYS = (
    "rms_envelope_50hz", "viseme_peaks", "duration_ms", "voice_lang",
    "voice_name", "sample_rate", "peak_dbfs", "active_ratio",
)
_OFFLINE_STATUSES = {"offline", "offline_degraded", "error", "unreachable", "failed"}


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _extract_audio_meta(*sources: Any) -> dict[str, Any]:
    """TTS 応答 / hud_event / 翻訳応答から audio_meta を統合抽出する。"""
    meta: dict[str, Any] = {}
    candidates: list[dict[str, Any]] = []
    for src in sources:
        d = _as_dict(src)
        if not d:
            continue
        nested = d.get("audio_meta")
        if isinstance(nested, dict):
            candidates.append(nested)
        candidates.append(d)
    for cand in candidates:
        for key in _AUDIO_KEYS:
            if key not in meta and cand.get(key) is not None:
                meta[key] = cand[key]
    return meta


_ERROR_KEYWORDS = ("Error", "Exception", "Traceback", "FAILED", "TypeError", "SyntaxError")


def _block_text(block: Any) -> str:
    if isinstance(block, str):
        return block
    if isinstance(block, dict):
        for key in ("text", "content", "line"):
            v = block.get(key)
            if isinstance(v, str):
                return v
    return ""


def _collect_blocks(resp: dict[str, Any]) -> list[Any]:
    for key in ("blocks", "text_blocks", "lines", "ocr_blocks"):
        v = resp.get(key)
        if isinstance(v, list):
            return v
    ocr = resp.get("ocr")
    if isinstance(ocr, dict):
        for key in ("blocks", "lines"):
            v = ocr.get(key)
            if isinstance(v, list):
                return v
    return []


# ---------------------------------------------------------------------------
# ScreenQueryBridge
# ---------------------------------------------------------------------------

class ScreenQueryBridge:
    """画面質問 (翻訳/発声) と ambient 画面ダイジェストの橋渡し。"""

    def __init__(
        self,
        policy: Any,
        probe: Any,
        privacy: Any,
        engram: Any,
        prewarmer: Any,
        db: Any,
        glossary_curator: Any = None,
        event_sink: Callable[..., Any] | None = None,
        p2_retry_backoff_sec: float = 2.0,
        max_p2_retries: int = 3,
    ) -> None:
        self.policy = policy
        self.probe = probe
        self.privacy = privacy
        self.engram = engram
        self.prewarmer = prewarmer
        self.db = db
        self.glossary_curator = glossary_curator
        self.event_sink = event_sink
        self.p2_retry_backoff_sec = max(0.0, float(p2_retry_backoff_sec))
        self.max_p2_retries = max(0, int(max_p2_retries))
        self._lock = threading.Lock()
        self._last_tick_at: float | None = None
        self._last_signature: Any = None
        self._p2_retry_after_mono: float = 0.0
        self._p2_retry_count: int = 0
        self._p2_preempted_count: int = 0

    # -- 時刻 (テストで差し替え可能) ------------------------------------
    def _now(self) -> float:
        return time.monotonic()

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        sink = self.event_sink
        if not callable(sink):
            return
        try:
            sink(event_type, payload)
        except Exception:
            pass

    # -- 画面質問 ------------------------------------------------------
    def ask_screen(
        self,
        question: str = "",
        window_query: str = "foreground",
        region_hint: str = "auto",
        speaker_hint: str = "",
        target_lang: str = "ja",
        style_mode: str = "persona_explain",
        speak_tts: bool = False,
        play_audio: bool = False,
        scopes: Any = None,
        image_bmp_base64: str | None = None,
        precheck_mode: str | None = None,
        stream_tts: bool | None = None,
        priority: str = "p0",
        **extra: Any,
    ) -> dict[str, Any]:
        query_mode = str(extra.pop("query_mode", "") or "")
        if question:
            intent = parse_screen_query_intent(question)
            if not query_mode:
                query_mode = str(intent.get("query_mode") or "dialogue_translate")
            if region_hint in ("", "auto"):
                region_hint = intent["region_hint"]
            if not speaker_hint:
                speaker_hint = intent["speaker_hint"]
            if target_lang in ("", "ja") and intent["target_lang"] == "en":
                target_lang = "en"
            if style_mode in ("", "persona_explain") and intent["style_mode"] == "literal_clean":
                style_mode = "literal_clean"
            if not speak_tts:
                speak_tts = intent["speak_tts"]
        query_mode = query_mode or "dialogue_translate"
        region_hint = region_hint or "auto"
        style_mode = style_mode or "persona_explain"
        target_lang = target_lang or "ja"

        # 1) 事前検査 (最優先・HTTP 往復なし)
        decision = self.privacy.check_probe(self.probe, precheck_mode=precheck_mode)
        precheck_ms = getattr(decision, "elapsed_ms", 0.0)
        precheck_used = getattr(decision, "precheck_mode", precheck_mode)
        if getattr(decision, "blocked", False):
            result = {
                "status": "blocked",
                "reason": "privacy_shield_active",
                "matched_category": getattr(decision, "matched_category", None),
                "ocr_called": False,
                "precheck_ms": precheck_ms,
                "precheck_mode": precheck_used,
            }
            self._emit("screen_query_blocked", result)
            return result

        unlocked = bool(getattr(decision, "unlocked_by_delegation", False))

        # 2) 2-Slot LoRA 予算確保 (失敗しても質問は継続)
        if style_mode == "persona_explain" and self.prewarmer is not None:
            try:
                self.prewarmer.ensure_two_slot_budget()
            except Exception:
                pass

        # 3) OCR + 翻訳
        offline = False
        resp: dict[str, Any] = {}
        eff_stream_tts = bool(speak_tts if stream_tts is None else stream_tts)
        try:
            raw = self.engram.perception_translate_query(
                window_query=window_query,
                region_hint=region_hint,
                speaker_hint=speaker_hint,
                scopes=scopes,
                target_lang=target_lang,
                style_mode=style_mode,
                emit_hud=True,
                image_bmp_base64=image_bmp_base64,
                priority=priority,
                stream_tts=eff_stream_tts,
                play_audio=play_audio,
                **extra,
            )
            resp = _as_dict(raw)
            if not resp or str(resp.get("status", "")).lower() in _OFFLINE_STATUSES:
                offline = True
        except Exception as exc:  # :18080 オフライン等
            offline = True
            resp = {"error": f"{type(exc).__name__}: {exc}"}

        translation = resp.get("translation")
        trans_dict = _as_dict(translation)
        selected_block = resp.get("selected_block")
        translated_text = resp.get("translated_text")
        if not translated_text:
            if trans_dict:
                translated_text = trans_dict.get("translated_text") or trans_dict.get("text")
            elif isinstance(translation, str):
                translated_text = translation
        source_text = resp.get("source_text")
        if not source_text:
            source_text = trans_dict.get("source_text") or _block_text(selected_block) or None
        hud_event = resp.get("hud_event")
        gaze_target_xy = resp.get("gaze_target_xy")
        if gaze_target_xy is None:
            gaze_target_xy = _as_dict(hud_event).get("gaze_target_xy")
        translated_text = translated_text if isinstance(translated_text, str) else ""

        # 4) 任意 TTS (stream_tts が応答に含まれている場合は二重発声しない)
        resp_stream_tts = resp.get("stream_tts")
        has_stream_tts = isinstance(resp_stream_tts, dict) and bool(resp_stream_tts)
        tts: dict[str, Any] | None = None
        if has_stream_tts:
            tts = resp_stream_tts
        elif speak_tts and translated_text:
            region_tag = _as_dict(hud_event).get("region_tag") or region_hint
            try:
                tts_raw = self.engram.voice_tts_speak(
                    text=translated_text,
                    lang=target_lang,
                    play_audio=play_audio,
                    emit_hud=True,
                    persona_id="official.studio.persona_warm_partner",
                    speaker_label=speaker_hint,
                    style_mode=style_mode,
                    source_text=str(source_text or ""),
                    region_tag=region_tag,
                )
                tts = _as_dict(tts_raw) or None
                if tts is not None and hud_event is None and isinstance(tts.get("hud_event"), dict):
                    hud_event = tts["hud_event"]
            except Exception as exc:
                tts = {"status": "offline_degraded", "error": f"{type(exc).__name__}: {exc}"}
                offline = True

        audio_meta = _extract_audio_meta(tts, hud_event, resp)

        raw_ocr_candidates: list[str] = []
        for k in ("ocr_text", "raw_text", "detected_text", "source_text"):
            v = resp.get(k)
            if isinstance(v, str) and v.strip():
                raw_ocr_candidates.append(v.strip())
        if isinstance(source_text, str) and source_text.strip() and source_text.strip() not in raw_ocr_candidates:
            raw_ocr_candidates.append(source_text.strip())
        for blk in _collect_blocks(resp):
            bt = _block_text(blk).strip()
            if bt and bt not in raw_ocr_candidates:
                raw_ocr_candidates.append(bt)
        ocr_text = scrub_sensitive_text("\n".join(raw_ocr_candidates))[:4000] if raw_ocr_candidates else ""

        result = {
            "status": "offline_degraded" if offline else "ok",
            "query_mode": query_mode,
            "ocr_called": True,
            "precheck_ms": precheck_ms,
            "precheck_mode": precheck_used,
            "unlocked_by_delegation": unlocked,
            "region_hint": region_hint,
            "speaker_hint": speaker_hint,
            "style_mode": style_mode,
            "selected_block": selected_block,
            "translation": translation,
            "ocr_text": ocr_text,
            "speech_text": translated_text,
            "tts": tts,
            "hud_event": hud_event,
            "gaze_target_xy": gaze_target_xy,
            "audio_meta": audio_meta,
        }
        if has_stream_tts:
            result["stream_tts"] = resp_stream_tts
        self._emit("screen_query", result)
        return result

    # -- ambient 画面ダイジェスト ----------------------------------------
    def _window_signature(self, decision: Any) -> Any:
        parts: list[str] = []
        for src in (decision, self.probe):
            if src is None:
                continue
            obj = src
            if src is self.probe:
                for meth in (
                    "get_cached_window_snapshot",
                    "latest",
                    "snapshot",
                    "get_foreground",
                    "current",
                    "get_cached",
                ):
                    fn = getattr(src, meth, None)
                    if callable(fn):
                        try:
                            obj = fn()
                        except Exception:
                            obj = None
                        break
            exe = _field(obj, "foreground_exe", "app_exe", "exe", "process_name")
            title = _field(obj, "foreground_title", "window_title", "title")
            if exe or title:
                parts = [str(exe or ""), str(title or "")]
                break
        return tuple(parts) if parts else None

    def run_ambient_screen_digest_tick(
        self, force: bool = False, image_bmp_base64: str | None = None
    ) -> dict[str, Any]:
        if getattr(self.policy, "observation_mode", "metadata_only") != "ambient_screen_learn":
            return {"status": "skipped", "reason": "observation_mode_not_ambient", "ocr_called": False}

        decision = self.privacy.check_probe(self.probe)
        if getattr(decision, "blocked", False):
            return {
                "status": "blocked",
                "reason": "privacy_shield_active",
                "matched_category": getattr(decision, "matched_category", None),
                "ocr_called": False,
                "precheck_ms": getattr(decision, "elapsed_ms", 0.0),
                "precheck_mode": getattr(decision, "precheck_mode", None),
            }

        signature = self._window_signature(decision)
        interval = float(getattr(self.policy, "ambient_screen_interval_sec", 30.0) or 0.0)
        now = self._now()
        with self._lock:
            if not force and now < self._p2_retry_after_mono:
                return {
                    "status": "skipped",
                    "reason": "p2_backoff",
                    "ocr_called": False,
                    "retry_after_sec": round(self._p2_retry_after_mono - now, 3),
                }
            window_changed = signature is not None and signature != self._last_signature
            if (
                not force
                and not window_changed
                and self._last_tick_at is not None
                and (now - self._last_tick_at) < interval
            ):
                return {"status": "skipped", "reason": "interval_not_elapsed", "ocr_called": False}
            self._last_tick_at = now
            self._last_signature = signature

        try:
            resp = _as_dict(
                self.engram.perception_screen(
                    window_query="foreground",
                    image_bmp_base64=image_bmp_base64,
                    priority="p2",
                )
            )
        except Exception as exc:
            return {
                "status": "offline_degraded",
                "ocr_called": True,
                "error": f"{type(exc).__name__}: {exc}",
            }

        if resp.get("preempted") is True or str(resp.get("status", "")).lower() == "preempted":
            with self._lock:
                self._p2_preempted_count += 1
                self._p2_retry_count += 1
                retry_cnt = self._p2_retry_count
                self._p2_retry_after_mono = now + self.p2_retry_backoff_sec
                self._last_tick_at = None
            preempt_result = {
                "status": "preempted_deferred",
                "preempted": True,
                "ocr_called": True,
                "partial_text": str(resp.get("partial_text") or ""),
                "retry_after_sec": self.p2_retry_backoff_sec,
                "retry_count": retry_cnt,
                "max_retries_exceeded": retry_cnt > self.max_p2_retries,
            }
            self._emit("p2_preempted_retry", preempt_result)
            return preempt_result

        if not resp or resp.get("offline_degraded") or str(resp.get("status", "")).lower() in _OFFLINE_STATUSES:
            return {
                "status": "offline_degraded",
                "ocr_called": True,
                "error": str(resp.get("error") or "engram_offline"),
            }

        with self._lock:
            self._p2_retry_count = 0
            self._p2_retry_after_mono = 0.0

        blocks = _collect_blocks(resp)
        raw_text = "\n".join(t for t in (_block_text(b) for b in blocks) if t)
        digest_text = scrub_sensitive_text(raw_text)[:4000]

        error_hint = ""
        for line in digest_text.splitlines():
            if any(k in line for k in _ERROR_KEYWORDS):
                error_hint = line.strip()[:200]
                break

        app_exe = _field(decision, "foreground_exe", "app_exe", "exe")
        window_title = _field(decision, "foreground_title", "window_title", "title")
        if app_exe is None and signature:
            app_exe = signature[0]
            window_title = signature[1] if len(signature) > 1 else None
        safe_title = scrub_sensitive_text(str(window_title)) if isinstance(window_title, str) and window_title else None

        db_recorded = False
        if self.db is not None:
            try:
                self.db.record_screen_digest(
                    app_exe=str(app_exe or "unknown"),
                    active_project=safe_title,
                    summary=digest_text,
                    focus_state="MICRO_PAUSE",
                )
                db_recorded = True
            except Exception:
                db_recorded = False

        proposals: list[Any] = []
        if self.glossary_curator is not None and digest_text:
            try:
                proposals = list(self.glossary_curator.extract_and_propose_from_text(digest_text) or [])
            except Exception:
                proposals = []

        result = {
            "status": "ok",
            "ocr_called": True,
            "block_count": len(blocks),
            "digest_text": digest_text,
            "error_hint": error_hint,
            "db_recorded": db_recorded,
            "glossary_proposals": proposals,
            "precheck_ms": getattr(decision, "elapsed_ms", 0.0),
            "precheck_mode": getattr(decision, "precheck_mode", None),
        }
        self._emit("ambient_screen_digest", {k: v for k, v in result.items() if k != "digest_text"})
        return result
