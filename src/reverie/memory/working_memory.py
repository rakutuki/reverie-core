"""WP2: ルート横断 5 スロット構造化ワーキングメモリ（WorkingMemoryScratchpad）＆ 指示語連携。

- Python 標準ライブラリのみ（追加 pip 依存ゼロ・合計インメモリフットプリント <= 32 KB）。
- 5 スロット＋TTL 自動減衰:
    1. focus_topic (45 分)
    2. last_error_context (60 分)
    3. last_finding (60 分: research / dual_brain / stuck_diagnosis / screen_query / daily_digest)
    4. recent_entities (45 分, 最大 12 件ユニーク)
    5. session_constraints (90 分, 最大 4 件ユニーク)
- 全書き込みで PII スクラブ・OS ユーザー名除去・生フルパス `<PATH>` マスクを強制。
- EpisodesDB.working_memory_state へ軽量永続化し再起動復元（C ドライブ < 100.0 GB 凍結時は DB 書込 0 bytes）。
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Sequence

from reverie.memory.corpus_taxonomy import _strip_os_usernames_from_text
from reverie.senses.privacy_filter import scrub_sensitive_text

__all__ = [
    "VALID_WORKING_SLOTS",
    "VALID_FINDING_ORIGINS",
    "WorkingMemoryScratchpad",
    "parse_working_context_reset_intent",
    "parse_session_constraint_intent",
    "is_save_last_finding_intent",
]

VALID_WORKING_SLOTS: tuple[str, ...] = (
    "focus_topic",
    "last_error_context",
    "last_finding",
    "recent_entities",
    "session_constraints",
)
VALID_FINDING_ORIGINS: tuple[str, ...] = (
    "research",
    "dual_brain",
    "stuck_diagnosis",
    "screen_query",
    "daily_digest",
    "clipboard_assist",
    "morning_briefing",
)

_MAX_ENTITIES = 12
_MAX_CONSTRAINTS = 4
_MAX_TOTAL_BYTES = 32_768

_WIN_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]+")
_POSIX_ABS_PATH_RE = re.compile(
    r"(?:^|(?<=[\s(\['\"]))/(?:home|Users|mnt|var|opt|srv|etc|root)/[^\s\"'<>|]+"
)

# --- 文脈リセット意図 ---
_RESET_CONSTRAINTS_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(?:短期)?(?:制約|ルール|縛り)(?:を|は)?(?:解除|クリア|リセット|消して|やめて)",
        r"普通の(?:長さ|口調|形式)に戻して",
        r"(?:clear|reset|remove|drop)\s+(?:the\s+)?(?:session\s+)?constraints?",
    )
)
_RESET_TOPIC_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(?:今の|現在の)?話題(?:は|を)?(?:クリア|リセット)",
        r"(?:clear|reset)\s+(?:the\s+)?(?:current\s+)?topic",
    )
)
_RESET_ALL_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(?:会話の|作業)?(?:文脈|コンテキスト|ワーキングメモリ)(?:を|は)?(?:リセット|クリア|初期化|忘れ)",
        r"(?:reset|clear)\s+(?:the\s+)?(?:working\s+)?context",
        r"(?:reset|clear)\s+working\s+memory",
    )
)

# --- 短期セッション制約パーサ ---
_CONSTRAINT_JA_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(?:ここからは|これからは|今は|しばらく|以後|今後)[、,\s]*(.+?(?:以内で|だけで|のみで|縛りで|英語で|日本語で|簡潔に|箇条書きで|短く)(?:答えて|返して|返答して|考えて|まとめて|お願い)?)[。！!\s]*(.*)$"),
    re.compile(r"^((?:結論だけ|要点だけ|3行以内|３行以内|\d+\s*行以内|標準ライブラリ(?:のみ|だけ|縛り)|英語|日本語|箇条書き)(?:で|に)?(?:短く)?(?:答えて|返して|返答して|考えて|まとめて|お願い))[。！!\s]*(.*)$"),
)
_CONSTRAINT_EN_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^(?:from\s+now\s+on[,\s]+)?(keep\s+answers?\s+(?:under|within)\s+\d+\s+lines?|answer\s+in\s+(?:under\s+)?\d+\s+lines?|use\s+stdlib\s+only|reply\s+in\s+(?:english|japanese)|keep\s+it\s+(?:brief|concise|short))[.!\s]*(.*)$",
    )
)

# --- 全ルート統一「さっきの結果をノートに保存して」 ---
_SAVE_LAST_FINDING_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(?:さっき|先ほど|今|直前|この|その)(?:の)?(?:調査|リサーチ|検索|診断|解析|ふりかえり|ダイジェスト|要約|結果|内容|レポート|やつ|画面メモ|ブリーフィング)(?:結果|内容|レポート)?.*(?:ノート|メモ|ファイル).*(?:保存|残し|書き出し)",
        r"(?:それ|これ|今の画面メモ|画面メモ|コピー内容)(?:を|も)?.*(?:ノート|メモ|ファイル)に?(?:保存|残し|書き出し)",
        r"(?:調査|リサーチ|診断|解析)(?:結果|レポート)(?:を)?(?:ノート|メモ)に(?:保存|残して)",
        r"save\s+(?:the\s+|that\s+|this\s+|last\s+)?(?:research|diagnosis|report|digest|summary|result|findings?|note|it|that|this)\s+(?:to\s+)?(?:a\s+)?note",
    )
)

# --- 指示語付きタスク・リマインド展開 ---
_COMMITMENT_CUE_RE = re.compile(
    r"覚えといて|覚えておいて|覚えてて|メモしといて|リマインド|声かけて|声をかけて|タスク|やること|あとで|後で|"
    r"\bremind\s+me\b|\bremember\s+to\b|\bto-?do\b|\btask\s*list\b|\badd\b.*\blist\b",
    re.IGNORECASE,
)
_DEICTIC_ERROR_RE = re.compile(
    r"(?:この|その|さっきの|今の|直前の)(?:エラー|ビルド失敗|テスト失敗|例外|不具合)|"
    r"\b(?:this|that|the\s+last)\s+(?:error|bug|issue|failure)\b",
    re.IGNORECASE,
)
_DEICTIC_FINDING_RE = re.compile(
    r"(?:さっきの|先ほどの|今の|直前の)(?:調査|リサーチ|結果|レポート|診断|ふりかえり)|"
    r"\b(?:the\s+last|that|this)\s+(?:research|report|finding|diagnosis|result)\b",
    re.IGNORECASE,
)
_DEICTIC_GENERIC_JA_RE = re.compile(r"(?:それ|これ)(?=を|の|は|も|、|,|\s)")
_DEICTIC_GENERIC_EN_RE = re.compile(r"\b(?:that|this)\b", re.IGNORECASE)


def _clean_text(text: str, *, max_len: int = 320) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    out = _strip_os_usernames_from_text(scrub_sensitive_text(raw))
    out = _WIN_DRIVE_PATH_RE.sub("<PATH>", out)
    out = _POSIX_ABS_PATH_RE.sub("<PATH>", out)
    out = re.sub(r"\s+", " ", out).strip()
    if max_len > 0 and len(out) > max_len:
        out = out[: max_len - 1].rstrip() + "…"
    return out


def parse_working_context_reset_intent(text: str) -> dict[str, Any] | None:
    """日英自然文からワーキングメモリ／短期制約のリセット要求を判定する。"""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    if any(p.search(raw) for p in _RESET_CONSTRAINTS_PATTERNS):
        return {"slot": "session_constraints"}
    if any(p.search(raw) for p in _RESET_TOPIC_PATTERNS):
        return {"slot": "focus_topic"}
    if any(p.search(raw) for p in _RESET_ALL_PATTERNS):
        return {"slot": "all"}
    return None


def parse_session_constraint_intent(text: str) -> dict[str, Any] | None:
    """日英自然文から短期セッション制約（「3行以内で答えて」等）を抽出する。"""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    for pat in _CONSTRAINT_JA_PATTERNS:
        m = pat.match(raw)
        if m:
            c = _clean_text(m.group(1), max_len=120)
            residual = _clean_text(m.group(2), max_len=400) if m.lastindex and m.lastindex >= 2 else ""
            if c:
                return {
                    "constraint": c,
                    "residual_text": residual,
                    "only_constraint": not bool(residual),
                }
    for pat in _CONSTRAINT_EN_PATTERNS:
        m = pat.match(raw)
        if m:
            c = _clean_text(m.group(1), max_len=120)
            residual = _clean_text(m.group(2), max_len=400) if m.lastindex and m.lastindex >= 2 else ""
            if c:
                return {
                    "constraint": c,
                    "residual_text": residual,
                    "only_constraint": not bool(residual),
                }
    return None


def is_save_last_finding_intent(text: str) -> bool:
    """全ルート（Research / DualBrain / StuckDiagnosis / DailyDigest）統一のノート保存要求を判定する。"""
    if not isinstance(text, str):
        return False
    raw = text.strip()
    if not raw:
        return False
    return any(p.search(raw) for p in _SAVE_LAST_FINDING_PATTERNS)


class WorkingMemoryScratchpad:
    """全ルート共通の 5 スロット構造化ワーキングメモリ（スレッドセーフ・TTL 自動減衰・<= 32 KB）。"""

    def __init__(self, *, db: Any = None, telemetry: Any = None) -> None:
        self._db = db
        self._telemetry = telemetry
        self._lock = threading.RLock()
        # slot_key -> {"payload": dict, "expires_at": float, "updated_at": float}
        self._slots: dict[str, dict[str, Any]] = {}
        self._restore_from_db()

    def _is_storage_frozen(self, override: bool | None = None) -> bool:
        if override is not None:
            return bool(override)
        if self._telemetry is None:
            return False
        try:
            snap = self._telemetry.sample()
            return bool(getattr(snap, "storage_freeze_active", False))
        except Exception:
            return False

    def _restore_from_db(self) -> None:
        if self._db is None or not callable(getattr(self._db, "load_working_memory_slots", None)):
            return
        try:
            loaded = self._db.load_working_memory_slots(now_ts=time.time())
            if not isinstance(loaded, dict):
                return
            with self._lock:
                for key, entry in loaded.items():
                    if key in VALID_WORKING_SLOTS and isinstance(entry, dict) and isinstance(entry.get("payload"), dict):
                        self._slots[key] = {
                            "payload": dict(entry["payload"]),
                            "expires_at": float(entry.get("expires_at") or 0.0),
                            "updated_at": float(entry.get("updated_at") or time.time()),
                        }
        except Exception:
            pass

    def _persist_slot(
        self,
        slot_key: str,
        payload: dict[str, Any],
        expires_at: float,
        updated_at: float,
        *,
        storage_frozen: bool | None = None,
    ) -> None:
        if self._is_storage_frozen(storage_frozen):
            return
        if self._db is None or not callable(getattr(self._db, "upsert_working_memory_slot", None)):
            return
        try:
            self._db.upsert_working_memory_slot(
                slot_key,
                payload,
                expires_at,
                updated_at=updated_at,
            )
        except Exception:
            pass

    def _evict_expired_locked(self, now: float) -> None:
        expired = [k for k, v in self._slots.items() if float(v.get("expires_at", 0.0)) <= now]
        for k in expired:
            self._slots.pop(k, None)

    def _enforce_size_cap_locked(self) -> None:
        """合計シリアライズ容量が <= 32 KB に収まるよう古い補助テキストをトリムする。"""
        try:
            raw = json.dumps(self._slots, ensure_ascii=False).encode("utf-8")
            if len(raw) <= _MAX_TOTAL_BYTES:
                return
            lf = self._slots.get("last_finding")
            if isinstance(lf, dict) and isinstance(lf.get("payload"), dict):
                lf["payload"]["summary"] = str(lf["payload"].get("summary") or "")[:600]
                lf["payload"]["sources"] = list(lf["payload"].get("sources") or [])[:4]
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Setters
    # ------------------------------------------------------------------
    def set_focus_topic(
        self,
        topic: str,
        *,
        active_project: str = "",
        keywords: Sequence[str] | None = None,
        ttl_sec: float = 2700.0,
        now_ts: float | None = None,
        storage_frozen: bool | None = None,
    ) -> dict[str, Any]:
        now = float(now_ts) if now_ts is not None else time.time()
        clean_topic = _clean_text(topic, max_len=160)
        clean_proj = _clean_text(active_project, max_len=64)
        kw_list: list[str] = []
        for kw in list(keywords or [])[:8]:
            ck = _clean_text(str(kw), max_len=40)
            if ck and ck not in kw_list:
                kw_list.append(ck)
        payload = {
            "topic": clean_topic,
            "active_project": clean_proj,
            "keywords": kw_list,
            "ts": now,
        }
        exp = now + max(30.0, float(ttl_sec))
        with self._lock:
            self._slots["focus_topic"] = {"payload": payload, "expires_at": exp, "updated_at": now}
            self._enforce_size_cap_locked()
        self._persist_slot("focus_topic", payload, exp, now, storage_frozen=storage_frozen)
        return dict(payload)

    def set_last_error(
        self,
        error_ctx: dict[str, Any],
        *,
        ttl_sec: float = 3600.0,
        now_ts: float | None = None,
        storage_frozen: bool | None = None,
    ) -> dict[str, Any]:
        now = float(now_ts) if now_ts is not None else time.time()
        ctx = dict(error_ctx or {})
        raw_lno = ctx.get("line_no")
        try:
            line_no: int | None = int(raw_lno) if raw_lno is not None else None
        except (TypeError, ValueError):
            line_no = None
        exc_line = _clean_text(
            str(ctx.get("exception_line") or ctx.get("summary") or ctx.get("snippet") or ""),
            max_len=240,
        )
        file_hint = _clean_text(str(ctx.get("file_hint") or ctx.get("source_file") or ""), max_len=140)
        log_name = _clean_text(str(ctx.get("log_name") or ""), max_len=80)
        payload = {
            "fingerprint": _clean_text(str(ctx.get("fingerprint") or ctx.get("error_fingerprint") or ""), max_len=32),
            "error_kind": _clean_text(str(ctx.get("error_kind") or ctx.get("pattern") or "generic_error"), max_len=64),
            "summary": _clean_text(str(ctx.get("summary") or exc_line), max_len=260),
            "exception_line": exc_line,
            "file_hint": file_hint,
            "line_no": line_no,
            "log_name": log_name,
            "candidate_fix": _clean_text(str(ctx.get("candidate_fix") or ""), max_len=300),
            "repeat_count": max(1, int(ctx.get("repeat_count") or 1)),
            "is_repeated_stuck": bool(ctx.get("is_repeated_stuck")) or int(ctx.get("repeat_count") or 1) >= 2,
            "ts": now,
        }
        exp = now + max(30.0, float(ttl_sec))
        with self._lock:
            self._slots["last_error_context"] = {"payload": payload, "expires_at": exp, "updated_at": now}
            self._enforce_size_cap_locked()
        self._persist_slot("last_error_context", payload, exp, now, storage_frozen=storage_frozen)

        ents = [x for x in (file_hint, log_name) if x]
        if ents:
            self.add_entities(ents, now_ts=now, storage_frozen=storage_frozen)
        return dict(payload)

    def set_last_finding(
        self,
        *,
        origin: str,
        title: str,
        summary: str,
        sources: Sequence[Any] | None = None,
        ttl_sec: float = 3600.0,
        now_ts: float | None = None,
        storage_frozen: bool | None = None,
    ) -> dict[str, Any]:
        now = float(now_ts) if now_ts is not None else time.time()
        norm_origin = str(origin or "research").strip().lower()
        if norm_origin not in VALID_FINDING_ORIGINS:
            norm_origin = "research"
        clean_sources: list[Any] = []
        for s in list(sources or [])[:8]:
            if isinstance(s, dict):
                clean_sources.append(
                    {
                        str(k)[:32]: _clean_text(str(v), max_len=160)
                        for k, v in list(s.items())[:6]
                    }
                )
            else:
                cs = _clean_text(str(s), max_len=160)
                if cs:
                    clean_sources.append(cs)
        payload = {
            "origin": norm_origin,
            "title": _clean_text(title or norm_origin, max_len=160),
            "summary": _clean_text(summary, max_len=1800),
            "sources": clean_sources,
            "ts": now,
        }
        exp = now + max(30.0, float(ttl_sec))
        with self._lock:
            self._slots["last_finding"] = {"payload": payload, "expires_at": exp, "updated_at": now}
            self._enforce_size_cap_locked()
        self._persist_slot("last_finding", payload, exp, now, storage_frozen=storage_frozen)
        return dict(payload)

    def add_entities(
        self,
        entities: Sequence[str],
        *,
        ttl_sec: float = 2700.0,
        now_ts: float | None = None,
        storage_frozen: bool | None = None,
    ) -> list[str]:
        now = float(now_ts) if now_ts is not None else time.time()
        cleaned: list[str] = []
        for e in entities:
            ce = _clean_text(str(e), max_len=100)
            if ce and ce not in cleaned:
                cleaned.append(ce)
        if not cleaned:
            return self.get_recent_entities(now_ts=now)

        exp = now + max(30.0, float(ttl_sec))
        with self._lock:
            self._evict_expired_locked(now)
            cur_slot = self._slots.get("recent_entities")
            existing = list((cur_slot or {}).get("payload", {}).get("items") or [])
            merged: list[str] = []
            for item in cleaned + existing:
                if item and item not in merged:
                    merged.append(item)
                if len(merged) >= _MAX_ENTITIES:
                    break
            payload = {"items": merged, "ts": now}
            self._slots["recent_entities"] = {"payload": payload, "expires_at": exp, "updated_at": now}
            self._enforce_size_cap_locked()
        self._persist_slot("recent_entities", payload, exp, now, storage_frozen=storage_frozen)
        return list(merged)

    def add_session_constraint(
        self,
        constraint: str,
        *,
        ttl_sec: float = 5400.0,
        now_ts: float | None = None,
        storage_frozen: bool | None = None,
    ) -> list[str]:
        now = float(now_ts) if now_ts is not None else time.time()
        cc = _clean_text(constraint, max_len=120)
        if not cc:
            return self.get_session_constraints(now_ts=now)

        exp = now + max(30.0, float(ttl_sec))
        with self._lock:
            self._evict_expired_locked(now)
            cur_slot = self._slots.get("session_constraints")
            existing = list((cur_slot or {}).get("payload", {}).get("items") or [])
            merged = [cc] + [x for x in existing if x != cc]
            merged = merged[:_MAX_CONSTRAINTS]
            payload = {"items": merged, "ts": now}
            self._slots["session_constraints"] = {"payload": payload, "expires_at": exp, "updated_at": now}
            self._enforce_size_cap_locked()
        self._persist_slot("session_constraints", payload, exp, now, storage_frozen=storage_frozen)
        return list(merged)

    # ------------------------------------------------------------------
    # Getters & Clear
    # ------------------------------------------------------------------
    def get_slot(self, slot_key: str, *, now_ts: float | None = None) -> dict[str, Any] | None:
        now = float(now_ts) if now_ts is not None else time.time()
        with self._lock:
            self._evict_expired_locked(now)
            entry = self._slots.get(slot_key)
            if not isinstance(entry, dict):
                return None
            return dict(entry.get("payload") or {})

    def get_focus_topic(self, *, now_ts: float | None = None) -> dict[str, Any] | None:
        return self.get_slot("focus_topic", now_ts=now_ts)

    def get_last_error(self, *, now_ts: float | None = None) -> dict[str, Any] | None:
        return self.get_slot("last_error_context", now_ts=now_ts)

    def get_last_finding(self, *, now_ts: float | None = None) -> dict[str, Any] | None:
        return self.get_slot("last_finding", now_ts=now_ts)

    def get_recent_entities(self, *, now_ts: float | None = None) -> list[str]:
        slot = self.get_slot("recent_entities", now_ts=now_ts)
        return list((slot or {}).get("items") or [])

    def get_session_constraints(self, *, now_ts: float | None = None) -> list[str]:
        slot = self.get_slot("session_constraints", now_ts=now_ts)
        return list((slot or {}).get("items") or [])

    def clear(self, slot: str = "all", *, storage_frozen: bool | None = None) -> dict[str, Any]:
        target = str(slot or "all").strip()
        if target != "all" and target not in VALID_WORKING_SLOTS:
            raise ValueError(f"Invalid working memory slot: {target!r}")
        frozen = self._is_storage_frozen(storage_frozen)
        with self._lock:
            if target == "all":
                cleared = sorted(self._slots.keys())
                self._slots.clear()
            else:
                cleared = [target] if self._slots.pop(target, None) is not None else []
        if not frozen and self._db is not None:
            try:
                if target == "all" and callable(getattr(self._db, "clear_working_memory_slots", None)):
                    self._db.clear_working_memory_slots()
                elif target != "all" and callable(getattr(self._db, "delete_working_memory_slot", None)):
                    self._db.delete_working_memory_slot(target)
            except Exception:
                pass
        return {
            "cleared": cleared,
            "slot": target,
            "storage_freeze_active": frozen,
        }

    def snapshot(self, *, now_ts: float | None = None) -> dict[str, Any]:
        now = float(now_ts) if now_ts is not None else time.time()
        with self._lock:
            self._evict_expired_locked(now)
            slots_out: dict[str, Any] = {}
            for key in VALID_WORKING_SLOTS:
                ent = self._slots.get(key)
                if isinstance(ent, dict) and isinstance(ent.get("payload"), dict):
                    slots_out[key] = dict(ent["payload"])
                else:
                    slots_out[key] = None
            approx_bytes = len(json.dumps(slots_out, ensure_ascii=False).encode("utf-8"))
            constraints = list((slots_out.get("session_constraints") or {}).get("items") or [])
            return {
                "slots": slots_out,
                "focus_topic": slots_out["focus_topic"],
                "last_error_context": slots_out["last_error_context"],
                "last_finding": slots_out["last_finding"],
                "recent_entities": list((slots_out.get("recent_entities") or {}).get("items") or []),
                "session_constraints": constraints,
                "active_slot_count": sum(1 for v in slots_out.values() if v is not None),
                "active_constraints_count": len(constraints),
                "has_error_context": slots_out["last_error_context"] is not None,
                "has_last_finding": slots_out["last_finding"] is not None,
                "approx_bytes": approx_bytes,
            }

    # ------------------------------------------------------------------
    # Prompt Block Builder (<= 260 chars hard cap)
    # ------------------------------------------------------------------
    def build_prompt_block(
        self,
        *,
        max_chars: int = 260,
        query: str = "",
        lang: str = "ja",
        now_ts: float | None = None,
        daily_focus_goal: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """NPU 1,600 文字予算内の Working Context Block (<= max_chars) を構築する。"""
        cap = max(0, int(max_chars))
        now = float(now_ts) if now_ts is not None else time.time()
        snap = self.snapshot(now_ts=now)
        constraints: list[str] = list(snap["session_constraints"])
        ft = snap["focus_topic"] or {}
        topic_str = str(ft.get("topic") or "").strip()
        err = snap["last_error_context"]
        finding = snap["last_finding"]

        focus_goal_str = _clean_text(str(daily_focus_goal or ""), max_len=80) if daily_focus_goal is not None else ""
        if daily_focus_goal is None and self._db is not None and callable(getattr(self._db, "get_daily_focus_plan", None)):
            try:
                pdate = time.strftime("%Y-%m-%d", time.localtime(now))
                plan = self._db.get_daily_focus_plan(pdate)
                if isinstance(plan, dict) and plan.get("focus_goal") and str(plan.get("status") or "active") == "active":
                    focus_goal_str = _clean_text(str(plan.get("focus_goal") or ""), max_len=80)
            except Exception:
                focus_goal_str = ""

        parts: list[str] = []
        used_error = False

        # 1) Session constraints (highest priority)
        if constraints:
            c_txt = " / ".join(constraints[:_MAX_CONSTRAINTS])
            parts.append(f"制約: {c_txt}" if str(lang).startswith("ja") else f"Rules: {c_txt}")

        # 1.5) Today's pinned focus goal (if distinct from topic)
        if focus_goal_str:
            parts.append(
                f"今日の目標: {focus_goal_str[:64]}" if str(lang).startswith("ja") else f"TodayFocus: {focus_goal_str[:64]}"
            )

        # 2) Focus topic
        if topic_str and topic_str.lower() != focus_goal_str.lower():
            parts.append(f"話題: {topic_str[:70]}" if str(lang).startswith("ja") else f"Topic: {topic_str[:70]}")

        # 3) Error context if recent or query hints at error
        q_low = str(query or "").lower()
        if isinstance(err, dict) and err.get("exception_line"):
            is_recent_err = (now - float(err.get("ts") or 0.0)) <= 900.0
            q_mentions_err = bool(
                re.search(r"エラー|失敗|直|バグ|error|fail|fix|bug|trace", q_low)
            )
            if is_recent_err or q_mentions_err:
                loc = f"({err['file_hint']}:{err['line_no']})" if (err.get("file_hint") and err.get("line_no")) else ""
                err_brief = f"{str(err['exception_line'])[:70]} {loc}".strip()
                parts.append(f"直近エラー: {err_brief}" if str(lang).startswith("ja") else f"LastError: {err_brief}")
                used_error = True

        # 4) Last finding brief
        if isinstance(finding, dict) and finding.get("title"):
            f_brief = f"[{finding.get('origin', 'research')}] {str(finding['title'])[:60]}"
            parts.append(f"直近知見: {f_brief}" if str(lang).startswith("ja") else f"LastFinding: {f_brief}")

        block = "\n".join(parts)
        if cap == 0:
            block = ""
        elif len(block) > cap:
            block = block[: max(1, cap - 1)].rstrip() + "…" if cap > 1 else block[:cap]

        meta = {
            "working_topic": topic_str,
            "daily_focus_goal": focus_goal_str,
            "active_constraints_count": len(constraints),
            "used_error_context": used_error and bool(block),
            "constraints": constraints,
        }
        return block, meta

    # ------------------------------------------------------------------
    # < 1 ms 決定論的 指示語・ルート横断ハンドオフ解決
    # ------------------------------------------------------------------
    @staticmethod
    def _format_error_label(err: dict[str, Any]) -> str:
        exc = str(err.get("exception_line") or err.get("summary") or err.get("error_kind") or "error").strip()
        # 例外型 + 簡潔なメッセージ先頭
        short_exc = exc.split("\n")[0][:60].strip()
        fh = str(err.get("file_hint") or "").strip()
        lno = err.get("line_no")
        if fh and lno:
            return f"{short_exc} ({fh}:{lno})"
        if fh:
            return f"{short_exc} ({fh})"
        return short_exc

    @staticmethod
    def _format_finding_label(finding: dict[str, Any]) -> str:
        title = str(finding.get("title") or "").strip()[:80]
        return title or str(finding.get("origin") or "research")

    def resolve_working_reference(
        self,
        text: str,
        *,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """handle_chat のルート分岐前に呼ぶ < 1 ms 決定論的ハンドオフ解決器。"""
        now = float(now_ts) if now_ts is not None else time.time()
        raw = str(text or "").strip()
        reset_intent = parse_working_context_reset_intent(raw)
        constraint_intent = parse_session_constraint_intent(raw) if reset_intent is None else None
        save_intent = is_save_last_finding_intent(raw)
        last_err = self.get_last_error(now_ts=now)
        last_find = self.get_last_finding(now_ts=now)

        expanded_cmt: str | None = None
        resolved_from: str | None = None

        if raw and _COMMITMENT_CUE_RE.search(raw):
            has_err_ref = bool(_DEICTIC_ERROR_RE.search(raw))
            has_find_ref = bool(_DEICTIC_FINDING_RE.search(raw))
            has_gen_ja = bool(_DEICTIC_GENERIC_JA_RE.search(raw))
            has_gen_en = bool(_DEICTIC_GENERIC_EN_RE.search(raw))

            chosen_label = ""
            if has_err_ref and last_err is not None:
                chosen_label = self._format_error_label(last_err)
                resolved_from = "last_error_context"
                expanded_cmt = _DEICTIC_ERROR_RE.sub(chosen_label, raw, count=1)
            elif has_find_ref and last_find is not None:
                chosen_label = self._format_finding_label(last_find)
                resolved_from = "last_finding"
                expanded_cmt = _DEICTIC_FINDING_RE.sub(chosen_label, raw, count=1)
            elif has_gen_ja or has_gen_en:
                # 直近の last_error_context と last_finding のうち新しい方（または直し/fix 語があれば error 優先）
                prefer_err = bool(re.search(r"直|修正|デバッグ|fix|debug", raw, re.IGNORECASE))
                err_ts = float((last_err or {}).get("ts") or 0.0)
                find_ts = float((last_find or {}).get("ts") or 0.0)
                if last_err is not None and (last_find is None or prefer_err or err_ts >= find_ts):
                    chosen_label = self._format_error_label(last_err)
                    resolved_from = "last_error_context"
                elif last_find is not None:
                    chosen_label = self._format_finding_label(last_find)
                    resolved_from = "last_finding"
                if chosen_label:
                    if has_gen_ja:
                        expanded_cmt = _DEICTIC_GENERIC_JA_RE.sub(chosen_label, raw, count=1)
                    else:
                        expanded_cmt = _DEICTIC_GENERIC_EN_RE.sub(chosen_label, raw, count=1)

        return {
            "reset_intent": reset_intent,
            "constraint_intent": constraint_intent,
            "expanded_commitment_text": expanded_cmt,
            "resolved_from": resolved_from,
            "save_finding_intent": save_intent,
            "last_finding": last_find,
            "last_error": last_err,
        }
