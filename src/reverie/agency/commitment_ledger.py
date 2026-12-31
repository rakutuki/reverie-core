"""WP2: 秘書の「約束・タスク・リマインド帳」（CommitmentLedger & 日英自然言語パーサ）。

- 純粋 Python 標準ライブラリのみ（LLM 呼び出し不要・決定論的パーサ `< 1 ms`）。
- EpisodesDB の `secretary_commitments` テーブルへ全文字列スクラブ済で永続化。
- FocusFSM（`strict_silence`, `IMMERSIVE_LOCK`, `MICRO_PAUSE`, `IDLE_DRIFT`）配慮型プロアクティブ声かけ、
  同一タスク 30 分／全体 180 秒クールダウン、`STORAGE_FLOOR_FREEZE` 時の DB 書込 0 bytes 保護を担保する。
"""

from __future__ import annotations

import datetime
import re
import secrets
import threading
import time
from typing import Any

from reverie.memory.corpus_taxonomy import _strip_os_usernames_from_text
from reverie.senses.privacy_filter import scrub_sensitive_text

__all__ = [
    "CommitmentLedger",
    "parse_commitment_intent",
]

_HIGH_PRIORITY_RE = re.compile(r"急ぎ|最優先|重要|必ず|絶対|\burgent\b|\bhigh\s*priority\b|\basap\b", re.IGNORECASE)

# --- 一覧照会 ---
_LIST_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(?:やること|タスク|約束|リマインド)(?:リスト|一覧)?.*(?:見せ|教え|確認|何があった|残って|あるっけ|ある？)",
        r"(?:残って(?:い)?る|未完了の)(?:タスク|やること|約束|リマインド)",
        r"(?:今日|いま|今)の(?:タスク|やること|リマインド|約束)(?:は|何|教えて|見せて)",
        r"(?:what'?s|what\s+is)\s+on\s+my\s+(?:todo|to-do|task)\s*list",
        r"(?:show|list|check)\s+(?:my\s+)?(?:todos?|to-dos?|tasks?|reminders?|commitments?)",
        r"\bpending\s+(?:todos?|tasks?|reminders?)\b",
    )
)

# --- スヌーズ ---
_SNOOZE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(?:リマインド|タスク|約束|さっきの)?.*?(?:(\d+)\s*(?:分|時間)\s*(?:後|だけ)?(?:に)?)?(?:スヌーズ|延期|あと回し|先送り)",
        r"snooze(?:\s+(?:reminder|task|it))?(?:\s+(?:for\s+)?(\d+)\s*(?:m|min|mins|minute|minutes|h|hr|hrs|hour|hours))?",
    )
)

# --- 完了 ---
_COMPLETE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^(?:一番上|1番上|最初|先頭|さっき)の(?:タスク|やること|約束|リマインド)(?:を)?(?:完了|終わ|済|チェック)",
        r"^(.+?)(?:は|を)?(?:終わったよ|終わりました|終わった|完了したよ|完了にして|完了にした|済んだよ|片付いたよ)[！!。．\s]*$",
        r"^(?:完了|タスク完了)[:：]\s*(.+)$",
        r"^(?:mark\s+)?(?:the\s+)?(?:top|first)\s+(?:task|todo|reminder)\s+(?:as\s+)?(?:done|complete|completed)$",
        r"^(?:complete|finish|mark)\s+(?:task\s+|todo\s+|reminder\s+)?(.+?)(?:\s+(?:as\s+)?(?:done|complete|completed))?$",
        r"^(?:i\s+)?finished\s+(.+?)[!.\s]*$",
    )
)

# --- 取消・削除 ---
_CANCEL_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(?:タスク|やること|リマインド|約束)?[『「\"](.+?)[』」\"](?:を|は)?(?:消して|削除|キャンセル|取り消)",
        r"(.+?)(?:の(?:タスク|リマインド|約束))?(?:を|は)?(?:消して|削除して|キャンセルして|取り消して)[！!。．\s]*$",
        r"^(?:cancel|delete|remove)\s+(?:task\s+|todo\s+|reminder\s+)?(.+?)[!.\s]*$",
    )
)

# --- 登録 ---
_CREATE_PREFIX_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^(?:やること|タスク|todo|to-do|リマインド|約束)(?:を)?(?:追加|登録)?[:：]\s*(.+)$",
        r"^(?:add\s+(?:todo|to-do|task|reminder)|todo|task)\s*[:：]\s*(.+)$",
        r"^add\s+(.+?)\s+to\s+(?:my\s+)?(?:todo|to-do|task)\s*list[!.\s]*$",
        r"^remind\s+me\s+(.+)$",
        r"^remember\s+to\s+(.+)$",
    )
)
_CREATE_JA_SUFFIX_RE = re.compile(
    r"(?:って|のを|ことを|こと)?(?:覚えといて|覚えておいて|覚えてて|メモしといて|リマインドして|声かけて|声をかけて|教えて|通知して|タスクに追加して|やることに入れて)[！!。．\s]*$"
)
_CREATE_JA_ATODE_RE = re.compile(r"^(?:あとで|後で|またあとで)\s*(.+)$")

# --- 時刻抽出 ---
_REL_MIN_JA_RE = re.compile(r"(\d+)\s*分後(?:に|で)?")
_REL_HOUR_JA_RE = re.compile(r"(\d+)\s*時間後(?:に|で)?")
_REL_EN_RE = re.compile(r"\bin\s+(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours)\b", re.IGNORECASE)
_CLOCK_COLON_RE = re.compile(r"(?:at\s+)?(\d{1,2}):(\d{2})(?:に|頃)?", re.IGNORECASE)
_CLOCK_JA_RE = re.compile(r"(\d{1,2})時(?:(\d{1,2})分)?(?:に|頃)?")
_TOMORROW_MORNING_RE = re.compile(r"明日の朝(?:に|、|,)?|\btomorrow\s+morning\b", re.IGNORECASE)
_DURATION_SNOOZE_RE = re.compile(r"(\d+)\s*(分|時間|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)", re.IGNORECASE)

_NON_COMMITMENT_EXCLUDES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"用語集|glossary",
        r"画面.*(?:翻訳|なんて言|何て言|読)",
        r"アンロック|unlock|1password|bitwarden|keepass",
        r"さっき.*(?:調査|ジョブ).*(?:どう|進捗)",
        r"今日のふりかえり|今日.*何した|ダイジェスト",
    )
)


def _clean_str(text: str, max_len: int = 240) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    out = _strip_os_usernames_from_text(scrub_sensitive_text(raw))
    out = re.sub(r"\s+", " ", out).strip()
    if max_len > 0 and len(out) > max_len:
        out = out[: max_len - 1].rstrip() + "…"
    return out


def _extract_time_spec(text: str, now_ts: float) -> tuple[float | None, str, str]:
    """テキストから (remind_at, trigger_mode, cleaned_title_body) を抽出する。"""
    s = text

    # 1) 明日の朝 -> 翌 09:00 ローカル時刻
    m_tm = _TOMORROW_MORNING_RE.search(s)
    if m_tm:
        dt = datetime.datetime.fromtimestamp(now_ts)
        target = (dt + datetime.timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        cleaned = (s[: m_tm.start()] + " " + s[m_tm.end() :]).strip()
        return target.timestamp(), "time_due", cleaned

    # 2) 相対時刻 (JA 分 / 時間)
    m_mj = _REL_MIN_JA_RE.search(s)
    if m_mj:
        mins = max(1, min(1440, int(m_mj.group(1))))
        cleaned = (s[: m_mj.start()] + " " + s[m_mj.end() :]).strip()
        return now_ts + mins * 60.0, "time_due", cleaned

    m_hj = _REL_HOUR_JA_RE.search(s)
    if m_hj:
        hrs = max(1, min(168, int(m_hj.group(1))))
        cleaned = (s[: m_hj.start()] + " " + s[m_hj.end() :]).strip()
        return now_ts + hrs * 3600.0, "time_due", cleaned

    # 3) 相対時刻 (EN in N min/hours)
    m_en = _REL_EN_RE.search(s)
    if m_en:
        val = max(1, int(m_en.group(1)))
        unit = m_en.group(2).lower()
        sec = val * 3600.0 if unit.startswith("h") else val * 60.0
        cleaned = (s[: m_en.start()] + " " + s[m_en.end() :]).strip()
        return now_ts + min(sec, 168 * 3600.0), "time_due", cleaned

    # 4) 時刻指定 HH:MM または HH時(MM分)
    m_col = _CLOCK_COLON_RE.search(s)
    if m_col:
        hh, mm = int(m_col.group(1)), int(m_col.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            dt = datetime.datetime.fromtimestamp(now_ts)
            target = dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if target.timestamp() <= now_ts:
                target += datetime.timedelta(days=1)
            cleaned = (s[: m_col.start()] + " " + s[m_col.end() :]).strip()
            return target.timestamp(), "time_due", cleaned

    m_cj = _CLOCK_JA_RE.search(s)
    if m_cj:
        hh = int(m_cj.group(1))
        mm = int(m_cj.group(2)) if m_cj.group(2) is not None else 0
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            dt = datetime.datetime.fromtimestamp(now_ts)
            target = dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if target.timestamp() <= now_ts:
                target += datetime.timedelta(days=1)
            cleaned = (s[: m_cj.start()] + " " + s[m_cj.end() :]).strip()
            return target.timestamp(), "time_due", cleaned

    return None, "micro_pause", s


def _tidy_title(raw_title: str) -> str:
    t = str(raw_title or "").strip()
    t = _CREATE_JA_SUFFIX_RE.sub("", t).strip()
    t = re.sub(r"^(?:あとで|後で|またあとで|to\s+|that\s+)", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"^(?:[、,：:\-]\s*)", "", t).strip()
    t = re.sub(r"(?:する|やる|確認する)?(?:って|のを|ことを)$", "", t).strip() or t
    t = t.strip("『』「」\"' ")
    return _clean_str(t, max_len=200)


def parse_commitment_intent(text: str, *, now_ts: float | None = None) -> dict[str, Any] | None:
    """日英自然文から約束・タスク操作の意図を `< 1 ms` で決定論的解析する。"""
    if not isinstance(text, str) or not text.strip():
        return None
    raw = text.strip()
    now = float(now_ts) if now_ts is not None else time.time()

    if any(p.search(raw) for p in _NON_COMMITMENT_EXCLUDES):
        return None

    # 1) 一覧照会
    if any(p.search(raw) for p in _LIST_PATTERNS):
        return {"action": "list"}

    # 2) スヌーズ
    if any(p.search(raw) for p in _SNOOZE_PATTERNS):
        mins = 30.0
        m_dur = _DURATION_SNOOZE_RE.search(raw)
        if m_dur:
            val = max(1, int(m_dur.group(1)))
            unit = m_dur.group(2).lower()
            mins = float(val * 60 if (unit == "時間" or unit.startswith("h")) else val)
        return {"action": "snooze", "snooze_minutes": min(mins, 1440.0), "target_query": ""}

    # 3) 取消・削除（登録より先に判定）
    for pat in _CANCEL_PATTERNS:
        m = pat.search(raw)
        if m:
            target = _clean_str(m.group(1).strip("『』「」\"' "), max_len=120)
            if target and not re.search(r"履歴|ログ|アクティビティ", target):
                return {"action": "cancel", "target_query": target}

    # 4) 完了
    for idx, pat in enumerate(_COMPLETE_PATTERNS):
        m = pat.search(raw)
        if m:
            if idx in (0, 3):
                return {"action": "complete", "target_query": "", "select_top": True}
            target = _clean_str(m.group(1).strip("『』「」\"' "), max_len=120)
            if target and len(target) <= 80:
                return {"action": "complete", "target_query": target, "select_top": False}

    # 5) 登録（明示プレフィックス）
    priority = "high" if _HIGH_PRIORITY_RE.search(raw) else "normal"
    for pat in _CREATE_PREFIX_PATTERNS:
        m = pat.match(raw)
        if m:
            body = m.group(1).strip()
            remind_at, trig, rem_body = _extract_time_spec(body, now)
            title = _tidy_title(rem_body)
            if title:
                return {
                    "action": "create",
                    "title": title,
                    "priority": priority,
                    "remind_at": remind_at,
                    "due_at": remind_at,
                    "trigger_mode": trig,
                }

    # 6) 登録（日本語末尾キュー：「〇〇覚えといて」「30分後に〇〇リマインドして」「明日の朝〇〇教えて」）
    if _CREATE_JA_SUFFIX_RE.search(raw):
        remind_at, trig, rem_body = _extract_time_spec(raw, now)
        # 単なる質問「〜教えて」と誤認しないよう、時刻指定か「覚えといて/リマインド/声かけて/タスク/あとで」を要求
        has_strong_cue = bool(
            remind_at is not None
            or re.search(r"覚えといて|覚えておいて|覚えてて|リマインド|声かけて|声をかけて|タスク|やること|あとで|後で", raw)
        )
        if has_strong_cue:
            title = _tidy_title(rem_body)
            if title:
                return {
                    "action": "create",
                    "title": title,
                    "priority": priority,
                    "remind_at": remind_at,
                    "due_at": remind_at,
                    "trigger_mode": trig,
                }

    # 7) 登録（「あとで〇〇やる」系）
    m_atode = _CREATE_JA_ATODE_RE.match(raw)
    if m_atode and re.search(r"(?:やる|する|見直す|確認|片付け|書く|直す|チェック)", raw):
        remind_at, trig, rem_body = _extract_time_spec(m_atode.group(1), now)
        title = _tidy_title(rem_body)
        if title:
            return {
                "action": "create",
                "title": title,
                "priority": priority,
                "remind_at": remind_at,
                "due_at": remind_at,
                "trigger_mode": trig,
            }

    return None


def _fmt_remind_time(ts: float | None, lang: str) -> str:
    if ts is None:
        return "一息ついたとき" if lang == "ja" else "at your next pause"
    dt = datetime.datetime.fromtimestamp(float(ts))
    return dt.strftime("%m/%d %H:%M")


class CommitmentLedger:
    """秘書の約束・タスク・リマインド管理台帳（スレッドセーフ・FocusFSM 配慮）。"""

    def __init__(self, db: Any, event_bus: Any = None) -> None:
        self.db = db
        self.event_bus = event_bus
        self._lock = threading.RLock()
        self._last_listed_ids: list[str] = []
        self._last_reminded_id: str | None = None
        self._last_global_remind_ts: float = 0.0
        self._mem_reminded_at: dict[str, float] = {}

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_bus is None:
            return
        try:
            self.event_bus.publish(event_type, payload)
        except Exception:
            pass

    def create(
        self,
        title: str,
        *,
        detail: str = "",
        priority: str = "normal",
        due_at: float | None = None,
        remind_at: float | None = None,
        trigger_mode: str | None = None,
        project_tag: str = "",
        source: str = "chat",
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        clean_title = _clean_str(title, max_len=240)
        if not clean_title:
            raise ValueError("title must be non-empty")
        cid = f"cmt_{secrets.token_hex(5)}"
        trig = trigger_mode or ("time_due" if remind_at is not None else "micro_pause")
        rec = self.db.create_commitment(
            commitment_id=cid,
            title=clean_title,
            detail=_clean_str(detail, max_len=800),
            status="open",
            priority=priority if priority in ("high", "normal", "low") else "normal",
            due_at=due_at,
            remind_at=remind_at,
            trigger_mode=trig,
            project_tag=_clean_str(project_tag, max_len=64),
            source=source,
            created_at=now_ts,
        )
        with self._lock:
            self._last_listed_ids = [cid] + [x for x in self._last_listed_ids if x != cid][:15]
        self._emit("commitment_updated", {"action": "created", "commitment": rec})
        return rec

    def list(self, *, status: str = "open", limit: int = 30) -> list[dict[str, Any]]:
        rows = self.db.list_commitments(status=status, limit=limit)
        if status == "open":
            with self._lock:
                self._last_listed_ids = [str(r.get("commitment_id") or "") for r in rows if r.get("commitment_id")]
        return rows

    def get(self, commitment_id: str) -> dict[str, Any] | None:
        return self.db.get_commitment(commitment_id)

    def update(
        self,
        commitment_id: str,
        action: str,
        *,
        snooze_minutes: float = 30.0,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        now = float(now_ts) if now_ts is not None else time.time()
        act = str(action or "").strip().lower()
        existing = self.db.get_commitment(commitment_id)
        if existing is None:
            return {"status": "not_found", "commitment_id": commitment_id, "commitment": None}

        if act == "delete":
            deleted = self.db.delete_commitment(commitment_id)
            self._emit("commitment_updated", {"action": "deleted", "commitment_id": commitment_id})
            return {"status": "ok" if deleted else "not_found", "action": "delete", "commitment_id": commitment_id, "commitment": None}

        if act == "complete":
            updated = self.db.update_commitment_status(
                commitment_id,
                status="done",
                completed_at=now,
                updated_at=now,
            )
        elif act == "snooze":
            mins = max(1.0, min(1440.0, float(snooze_minutes or 30.0)))
            next_ts = now + mins * 60.0
            updated = self.db.update_commitment_status(
                commitment_id,
                status="snoozed",
                remind_at=next_ts,
                trigger_mode="time_due",
                updated_at=now,
            )
        elif act == "reopen":
            updated = self.db.update_commitment_status(
                commitment_id,
                status="open",
                clear_completed_at=True,
                updated_at=now,
            )
        elif act == "cancel":
            updated = self.db.update_commitment_status(
                commitment_id,
                status="cancelled",
                updated_at=now,
            )
        else:
            raise ValueError(f"Unsupported commitment action: {action!r}")

        self._emit("commitment_updated", {"action": act, "commitment": updated})
        return {"status": "ok", "action": act, "commitment_id": commitment_id, "commitment": updated}

    def _find_matching_open(self, target_query: str, *, select_top: bool = False) -> dict[str, Any] | None:
        open_items = self.db.list_commitments(status="open", limit=30)
        if not open_items:
            return None
        if select_top or not target_query:
            with self._lock:
                pref_id = self._last_reminded_id or (self._last_listed_ids[0] if self._last_listed_ids else None)
            if pref_id:
                for it in open_items:
                    if it.get("commitment_id") == pref_id:
                        return it
            return open_items[0]
        q_low = target_query.strip().lower()
        for it in open_items:
            title_l = str(it.get("title") or "").lower()
            if q_low in title_l or title_l in q_low:
                return it
        # 部分トークン一致
        q_tokens = [t for t in re.split(r"[\s　・,/]+", q_low) if len(t) >= 2]
        for it in open_items:
            title_l = str(it.get("title") or "").lower()
            if q_tokens and any(tok in title_l for tok in q_tokens):
                return it
        return None

    def handle_chat_intent(
        self,
        text: str,
        *,
        active_project: str | None = None,
        lang: str = "ja",
        now_ts: float | None = None,
    ) -> dict[str, Any] | None:
        """チャット自然文がタスク操作意図なら即時処理して応答辞書を返す。非該当なら None。"""
        intent = parse_commitment_intent(text, now_ts=now_ts)
        if intent is None:
            return None
        is_ja = str(lang or "ja").strip().lower().startswith("ja")
        norm_lang = "ja" if is_ja else "en"
        act = intent["action"]

        if act == "create":
            rec = self.create(
                title=intent["title"],
                priority=intent.get("priority", "normal"),
                due_at=intent.get("due_at"),
                remind_at=intent.get("remind_at"),
                trigger_mode=intent.get("trigger_mode", "micro_pause"),
                project_tag=str(active_project or ""),
                source="chat",
                now_ts=now_ts,
            )
            when = _fmt_remind_time(rec.get("remind_at"), norm_lang)
            if is_ja:
                reply = f"了解！『{rec['title']}』を約束リストに控えておいたよ（リマインド: {when}）。"
            else:
                reply = f'Got it! Saved "{rec["title"]}" to your reminders ({when}).'
            return {
                "handled": True,
                "action": "create",
                "commitment": rec,
                "commitments": self.list(status="open", limit=10),
                "reply": reply,
                "emotion": "cheerful",
                "embodied_state_hint": "eureka",
            }

        if act == "list":
            items = self.list(status="open", limit=10)
            if not items:
                reply = "今預かっている未完了の約束やリマインドはないよ！スッキリしてるね。" if is_ja else "You have no open tasks or reminders right now!"
            else:
                lines = [
                    f"今預かっている約束・タスクは {len(items)} 件だよ：" if is_ja else f"You have {len(items)} open task(s):"
                ]
                for i, it in enumerate(items[:8], 1):
                    when = _fmt_remind_time(it.get("remind_at"), norm_lang)
                    p_mark = "★" if it.get("priority") == "high" else ""
                    lines.append(f"{i}. {p_mark}{it['title']}（{when}）" if is_ja else f"{i}. {p_mark}{it['title']} ({when})")
                reply = "\n".join(lines)
            return {
                "handled": True,
                "action": "list",
                "commitment": None,
                "commitments": items,
                "reply": reply,
                "emotion": "gentle",
                "embodied_state_hint": "eureka",
            }

        if act == "complete":
            target = self._find_matching_open(intent.get("target_query", ""), select_top=bool(intent.get("select_top")))
            if target is None:
                reply = "該当する未完了タスクが見つからなかったよ。タスク名をもう少し詳しく教えてもらえる？" if is_ja else "I couldn't find a matching open task."
                return {
                    "handled": True,
                    "action": "complete_not_found",
                    "commitment": None,
                    "commitments": self.list(status="open", limit=10),
                    "reply": reply,
                    "emotion": "curious",
                    "embodied_state_hint": "idle_relax",
                }
            res = self.update(target["commitment_id"], "complete", now_ts=now_ts)
            done_item = res.get("commitment") or target
            reply = f"おつかれさま！『{done_item['title']}』を完了にしておいたよ。" if is_ja else f'Nice work! Marked "{done_item["title"]}" as done.'
            return {
                "handled": True,
                "action": "complete",
                "commitment": done_item,
                "commitments": self.list(status="open", limit=10),
                "reply": reply,
                "emotion": "sparkle",
                "embodied_state_hint": "eureka",
            }

        if act == "snooze":
            target = self._find_matching_open(intent.get("target_query", ""), select_top=True)
            mins = float(intent.get("snooze_minutes") or 30.0)
            if target is None:
                reply = "スヌーズする未完了リマインドが見つからなかったよ。" if is_ja else "No open reminder to snooze."
                return {
                    "handled": True,
                    "action": "snooze_not_found",
                    "commitment": None,
                    "commitments": [],
                    "reply": reply,
                    "emotion": "curious",
                    "embodied_state_hint": "idle_relax",
                }
            res = self.update(target["commitment_id"], "snooze", snooze_minutes=mins, now_ts=now_ts)
            upd = res.get("commitment") or target
            reply = f"了解！『{upd['title']}』を {int(round(mins))} 分後にスヌーズしておいたよ。" if is_ja else f'Snoozed "{upd["title"]}" for {int(round(mins))} minutes.'
            return {
                "handled": True,
                "action": "snooze",
                "commitment": upd,
                "commitments": self.list(status="open", limit=10),
                "reply": reply,
                "emotion": "gentle",
                "embodied_state_hint": "eureka",
            }

        if act == "cancel":
            target = self._find_matching_open(intent.get("target_query", ""), select_top=False)
            if target is None:
                reply = "取り消す対象のタスクが見つからなかったよ。" if is_ja else "Could not find a matching task to cancel."
                return {
                    "handled": True,
                    "action": "cancel_not_found",
                    "commitment": None,
                    "commitments": self.list(status="open", limit=10),
                    "reply": reply,
                    "emotion": "curious",
                    "embodied_state_hint": "idle_relax",
                }
            res = self.update(target["commitment_id"], "cancel", now_ts=now_ts)
            upd = res.get("commitment") or target
            reply = f"わかった、『{upd['title']}』を取り消しておいたよ。" if is_ja else f'Cancelled "{upd["title"]}".'
            return {
                "handled": True,
                "action": "cancel",
                "commitment": upd,
                "commitments": self.list(status="open", limit=10),
                "reply": reply,
                "emotion": "gentle",
                "embodied_state_hint": "idle_relax",
            }

        return None

    def pick_proactive_reminder(
        self,
        *,
        focus_state: str,
        presence_mode: str,
        now_ts: float | None = None,
        storage_frozen: bool = False,
        task_cooldown_sec: float = 1800.0,
        global_cooldown_sec: float = 180.0,
        lang: str = "ja",
    ) -> dict[str, Any] | None:
        """FocusFSM・プレゼンス・クールダウン・C: 100GB 床凍結を厳守して声かけ対象を選ぶ。"""
        if presence_mode in ("strict_silence", "silent_observer_rom") or focus_state == "PRIVACY_SHIELD":
            return None

        now = float(now_ts) if now_ts is not None else time.time()
        with self._lock:
            if self._last_global_remind_ts > 0.0 and (now - self._last_global_remind_ts) < float(global_cooldown_sec):
                return None

        # IMMERSIVE_LOCK（3D ゲーム中）: micro_pause 絶対非割り込み。time_due かつ high のみ許可。
        if focus_state == "IMMERSIVE_LOCK":
            candidates = self.db.due_commitments_for_reminder(
                now,
                include_micro_pause=False,
                cooldown_sec=task_cooldown_sec,
                limit=10,
            )
            candidates = [
                c
                for c in candidates
                if c.get("trigger_mode") == "time_due" and c.get("priority") == "high"
            ]
        elif focus_state in ("MICRO_PAUSE", "IDLE_DRIFT"):
            candidates = self.db.due_commitments_for_reminder(
                now,
                include_micro_pause=True,
                cooldown_sec=task_cooldown_sec,
                limit=10,
            )
        elif focus_state == "DEEP_FLOW":
            candidates = self.db.due_commitments_for_reminder(
                now,
                include_micro_pause=False,
                cooldown_sec=task_cooldown_sec,
                limit=10,
            )
            if presence_mode != "companion_chat":
                candidates = [c for c in candidates if c.get("priority") == "high"]
        else:
            return None

        chosen: dict[str, Any] | None = None
        with self._lock:
            for c in candidates:
                cid = str(c.get("commitment_id") or "")
                mem_last = self._mem_reminded_at.get(cid, 0.0)
                if mem_last > 0.0 and (now - mem_last) < float(task_cooldown_sec):
                    continue
                chosen = c
                break
            if chosen is None:
                return None
            cid = str(chosen["commitment_id"])
            self._last_global_remind_ts = now
            self._mem_reminded_at[cid] = now
            self._last_reminded_id = cid

        persisted = False
        if not storage_frozen:
            updated = self.db.update_commitment_status(
                cid,
                remind_count_delta=1,
                last_reminded_at=now,
                updated_at=now,
            )
            if updated is not None:
                chosen = updated
                persisted = True

        is_ja = str(lang or "ja").strip().lower().startswith("ja")
        title = str(chosen.get("title") or "")
        if chosen.get("trigger_mode") == "time_due":
            msg = (
                f"あ、約束の時間だよ！『{title}』、そろそろ確認する？"
                if is_ja
                else f'Reminder: it is time for "{title}"!'
            )
        else:
            msg = (
                f"一息ついたかな？さっき預かってた『{title}』、今どうする？"
                if is_ja
                else f'Taking a breather? You asked me to remind you about "{title}".'
            )

        payload = {
            "commitment": chosen,
            "message": msg,
            "emotion": "sparkle",
            "embodied_state": "eureka",
            "persisted": persisted,
            "storage_frozen": bool(storage_frozen),
        }
        self._emit("commitment_reminder", payload)
        return payload
