"""WP1: 朝の作戦会議 ＆ 作業再開ブリーフィングエンジン（MorningBriefingEngine）。

- Python 標準ライブラリのみ（追加 pip 依存・LLM 呼び出しゼロで < 15 ms ローカル組み立て）。
- 持ち越しタスク（CommitmentLedger、`morning_digest` 優先）、前回のしおり（直近プロジェクト・未解決エラー・
  自己学習進捗）、当日フォーカス目標（EpisodesDB.daily_focus_plans）を統合し、
  日英パートナー発話文と :18080 NPU 注入用ブロック（< 550 文字）を生成する。
- C ドライブ 100.0 GB 床凍結（STORAGE_FLOOR_FREEZE）時はインメモリ退避でディスク書込 0 bytes を厳守。
- すべての出力・保存テキストはゼロ PII・OS ユーザー名除去・生 OS パス `<PATH>` 遮断済み。
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any

from reverie.memory.corpus_taxonomy import _strip_os_usernames_from_text
from reverie.senses.privacy_filter import scrub_sensitive_text

__all__ = [
    "MorningBriefingEngine",
    "parse_morning_briefing_intent",
    "parse_daily_focus_intent",
]

_WIN_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]+")
_POSIX_ABS_PATH_RE = re.compile(
    r"(?:^|(?<=[\s(\['\"]))/(?:home|Users|mnt|var|opt|srv|etc|root)/[^\s\"'<>|]+"
)
_MULTI_SPACE_RE = re.compile(r"\s+")

_BRIEFING_MORNING_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^(?:おはよう|おはようございます|おはよー|おはよ)[！!。．、,\s]*$",
        r"(?:おはよう|おはようございます).*(?:作戦会議|段取り|予定|何から|なにから|ブリーフィング)",
        r"朝の(?:作戦会議|ブリーフィング|段取り|予定)",
        r"\bgood\s+morning\b",
        r"\bmorning\s+briefing\b",
    )
)

_BRIEFING_MANUAL_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"作戦会議(?:しよう|お願い|して|をしよう|を始めよう|を始めて)?",
        r"今日(?:は|、|\s)*(?:まず)?(?:何から|なにから|どれから)(?:やろう|始めよう|進めよう|手をつけよう)",
        r"今日の(?:段取り|作戦|ブリーフィング)(?:を)?(?:教えて|確認|見せて|しよう)?",
        r"(?:作業)?再開ブリーフィング",
        r"\b(?:daily|resume)\s+briefing\b",
        r"\bwhat\s+should\s+i\s+(?:start|work\s+on|focus\s+on)\s+(?:first\s+)?today\b",
        r"\btoday'?s\s+(?:briefing|game\s*plan|kickoff)\b",
    )
)

_FOCUS_ACHIEVE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"今日の(?:目標|フォーカス|最優先)(?:を|は|が)?(?:完了|達成|終わった|おわった|クリア|片付いた)",
        r"(?:フォーカス|目標)(?:を|は)?(?:完了|達成)(?:した|！|!|。|\s)*$",
        r"(?:achieved|completed|finished|done\s+with)\s+(?:today'?s\s+)?(?:focus|goal)",
        r"today'?s\s+(?:focus|goal)\s+(?:is\s+)?(?:done|completed|achieved)",
    )
)

_FOCUS_SET_EXPLICIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"今日の(?:目標|フォーカス|最優先)(?:は|を)?\s*[:：]?\s*(.+?)(?:にする|にしよう|だよ|です|！|!|。|\s)*$"),
    re.compile(
        r"今日は(?:まず|最初(?:に|は))?\s*(.+?)(?:から(?:進める|進めよう|やる|やろう|始める|始めよう|取り組む)|を(?:進める|進めよう|やる|やろう|終わらせる|仕上げる|優先する))(?:よ|ね|！|!|。|\s)*$"
    ),
    re.compile(r"(?:today'?s\s+(?:focus|goal)|my\s+focus\s+today)\s*(?:is|:)\s*(.+?)[.!?\s]*$", re.IGNORECASE),
    re.compile(r"focus\s+today\s*[:：]\s*(.+?)[.!?\s]*$", re.IGNORECASE),
)

_FOCUS_SET_FOLLOWUP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^(?:じゃあ|よし|うん|とりあえず)?[、,\s]*(?:まずは|最初に)?\s*(.+?)(?:から(?:やる|やろう|進める|進めよう|始める|始めよう|いく|いこう)|にする|にしよう)(?:よ|ね|！|!|。|\s)*$"
    ),
    re.compile(r"^(?:let'?s\s+)?(?:start|begin)\s+with\s+(.+?)[.!\s]*$", re.IGNORECASE),
)

_PRIORITY_RANK = {"high": 0, "normal": 1, "low": 2}
_SILENT_PRESENCE_MODES = frozenset({"strict_silence", "silent_observer_rom"})


def _clean_text(text: str, *, max_len: int = 240) -> str:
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


def _plan_date_str(now_ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now_ts))


def _end_of_local_day_ts(now_ts: float) -> float:
    lt = time.localtime(now_ts)
    return float(
        time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 23, 59, 59, lt.tm_wday, lt.tm_yday, lt.tm_isdst))
    )


def parse_morning_briefing_intent(text: str) -> dict[str, Any] | None:
    """日英自然文から朝の作戦会議・再開ブリーフィング要求を判定する。"""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    if any(p.search(raw) for p in _BRIEFING_MORNING_PATTERNS):
        return {"kind": "morning"}
    if any(p.search(raw) for p in _BRIEFING_MANUAL_PATTERNS):
        return {"kind": "manual"}
    return None


def parse_daily_focus_intent(
    text: str,
    *,
    recent_briefing_active: bool = False,
) -> dict[str, Any] | None:
    """日英自然文から今日のフォーカス目標登録・達成報告を抽出する。"""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None

    if any(p.search(raw) for p in _FOCUS_ACHIEVE_PATTERNS):
        return {"action": "achieve", "focus_goal": ""}

    # 質問文（「今日の目標は何だっけ？」等）は目標登録に誤爆させない
    if raw.endswith("?") or raw.endswith("？"):
        return None

    for pat in _FOCUS_SET_EXPLICIT_PATTERNS:
        m = pat.search(raw)
        if m:
            goal = _clean_text(m.group(1).strip("「」『』\"'。.!！ "), max_len=140)
            if len(goal) >= 2 and goal not in ("何", "なに", "どれ", "what"):
                return {"action": "set", "focus_goal": goal}

    if recent_briefing_active:
        for pat in _FOCUS_SET_FOLLOWUP_PATTERNS:
            m = pat.search(raw)
            if m:
                goal = _clean_text(m.group(1).strip("「」『』\"'。.!！ "), max_len=140)
                if len(goal) >= 2 and goal not in ("何", "なに", "どれ", "what"):
                    return {"action": "set", "focus_goal": goal}

    return None


class MorningBriefingEngine:
    """朝の作戦会議・長時間離席再開ブリーフィング・日次フォーカス目標ピン留めエンジン。"""

    def __init__(
        self,
        *,
        db: Any,
        commitments: Any = None,
        working_memory: Any = None,
        policy: Any = None,
        telemetry: Any = None,
        event_bus: Any = None,
    ) -> None:
        self.db = db
        self.commitments = commitments
        self.working_memory = working_memory
        self.policy = policy
        self.telemetry = telemetry
        self.event_bus = event_bus

        self._lock = threading.RLock()
        self._mem_focus_plans: dict[str, dict[str, Any]] = {}
        self._last_briefed_at: float = 0.0
        self._last_briefing_emit_at: float = 0.0
        self._was_long_idle: bool = False

    def _is_storage_frozen(self, override: bool | None = None) -> bool:
        if override is not None:
            return bool(override)
        if self.telemetry is None:
            return False
        try:
            snap = self.telemetry.sample()
            return bool(getattr(snap, "storage_freeze_active", False))
        except Exception:
            return False

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_bus is None or not callable(getattr(self.event_bus, "publish", None)):
            return
        try:
            self.event_bus.publish(event_type, payload)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 日次フォーカス目標の取得・更新・ブリーフィング記録
    # ------------------------------------------------------------------
    def get_today_focus_plan(
        self,
        *,
        plan_date: str | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any] | None:
        now = float(now_ts) if now_ts is not None else time.time()
        pdate = str(plan_date or _plan_date_str(now)).strip()[:10]
        with self._lock:
            mem_entry = self._mem_focus_plans.get(pdate)
            if isinstance(mem_entry, dict):
                return dict(mem_entry)
        if self.db is not None and callable(getattr(self.db, "get_daily_focus_plan", None)):
            try:
                row = self.db.get_daily_focus_plan(pdate)
                if isinstance(row, dict):
                    return dict(row)
            except Exception:
                return None
        return None

    def set_today_focus_plan(
        self,
        focus_goal: str | None = None,
        *,
        project_tag: str = "",
        status: str = "active",
        plan_date: str | None = None,
        now_ts: float | None = None,
        storage_frozen: bool | None = None,
    ) -> dict[str, Any]:
        now = float(now_ts) if now_ts is not None else time.time()
        pdate = str(plan_date or _plan_date_str(now)).strip()[:10]
        frozen = self._is_storage_frozen(storage_frozen)
        existing = self.get_today_focus_plan(plan_date=pdate, now_ts=now) or {
            "plan_date": pdate,
            "focus_goal": "",
            "project_tag": "",
            "status": "active",
            "briefed_at": 0.0,
            "last_kind": "morning",
            "updated_at": now,
        }
        clean_goal = (
            _clean_text(focus_goal, max_len=160)
            if focus_goal is not None
            else str(existing.get("focus_goal") or "")
        )
        clean_proj = (
            _clean_text(project_tag, max_len=64)
            if project_tag
            else str(existing.get("project_tag") or "")
        )
        norm_status = str(status or existing.get("status") or "active").strip().lower()
        if norm_status not in ("active", "achieved", "carried_over"):
            norm_status = "active"

        if frozen:
            plan = {
                "plan_date": pdate,
                "focus_goal": clean_goal,
                "project_tag": clean_proj,
                "status": norm_status,
                "briefed_at": float(existing.get("briefed_at") or 0.0),
                "last_kind": str(existing.get("last_kind") or "morning"),
                "updated_at": now,
                "storage_freeze_active": True,
                "bytes_written": 0,
            }
            with self._lock:
                self._mem_focus_plans[pdate] = dict(plan)
        else:
            if self.db is not None and callable(getattr(self.db, "upsert_daily_focus_plan", None)):
                plan = self.db.upsert_daily_focus_plan(
                    plan_date=pdate,
                    focus_goal=clean_goal,
                    project_tag=clean_proj,
                    status=norm_status,
                    now_ts=now,
                )
            else:
                plan = {
                    "plan_date": pdate,
                    "focus_goal": clean_goal,
                    "project_tag": clean_proj,
                    "status": norm_status,
                    "briefed_at": float(existing.get("briefed_at") or 0.0),
                    "last_kind": str(existing.get("last_kind") or "morning"),
                    "updated_at": now,
                }
            plan = dict(plan)
            plan["storage_freeze_active"] = False
            with self._lock:
                self._mem_focus_plans[pdate] = dict(plan)

        if self.working_memory is not None and clean_goal and norm_status == "active":
            try:
                self.working_memory.set_focus_topic(
                    clean_goal,
                    active_project=clean_proj,
                    ttl_sec=14400.0,
                    now_ts=now,
                    storage_frozen=frozen,
                )
            except Exception:
                pass

        self._emit("daily_focus_updated", {"plan": dict(plan)})
        return plan

    def mark_briefed(
        self,
        *,
        kind: str = "morning",
        plan_date: str | None = None,
        now_ts: float | None = None,
        storage_frozen: bool | None = None,
    ) -> dict[str, Any]:
        now = float(now_ts) if now_ts is not None else time.time()
        pdate = str(plan_date or _plan_date_str(now)).strip()[:10]
        frozen = self._is_storage_frozen(storage_frozen)
        norm_kind = str(kind or "morning").strip().lower()
        if norm_kind not in ("morning", "resume", "manual"):
            norm_kind = "morning"

        existing = self.get_today_focus_plan(plan_date=pdate, now_ts=now) or {
            "plan_date": pdate,
            "focus_goal": "",
            "project_tag": "",
            "status": "active",
            "briefed_at": 0.0,
            "last_kind": norm_kind,
            "updated_at": now,
        }

        if frozen:
            plan = dict(existing)
            plan["briefed_at"] = now
            plan["last_kind"] = norm_kind
            plan["updated_at"] = now
            plan["storage_freeze_active"] = True
            plan["bytes_written"] = 0
        else:
            if self.db is not None and callable(getattr(self.db, "mark_daily_briefed", None)):
                plan = dict(self.db.mark_daily_briefed(plan_date=pdate, kind=norm_kind, now_ts=now))
            else:
                plan = dict(existing)
                plan["briefed_at"] = now
                plan["last_kind"] = norm_kind
                plan["updated_at"] = now
            plan["storage_freeze_active"] = False

        with self._lock:
            self._mem_focus_plans[pdate] = dict(plan)
            self._last_briefed_at = max(self._last_briefed_at, now)
            self._last_briefing_emit_at = now
        return plan

    def is_recent_briefing_active(
        self,
        *,
        now_ts: float | None = None,
        window_sec: float = 600.0,
    ) -> bool:
        now = float(now_ts) if now_ts is not None else time.time()
        with self._lock:
            if self._last_briefing_emit_at <= 0.0:
                return False
            return (now - self._last_briefing_emit_at) <= max(10.0, float(window_sec))

    # ------------------------------------------------------------------
    # < 15 ms 作戦会議パッケージ構築
    # ------------------------------------------------------------------
    def _collect_pending_commitments(self, now: float) -> list[dict[str, Any]]:
        raw_items: list[dict[str, Any]] = []
        try:
            if self.commitments is not None and callable(getattr(self.commitments, "list", None)):
                raw_items = list(self.commitments.list(status="open", limit=30) or [])
            elif self.db is not None and callable(getattr(self.db, "list_commitments", None)):
                raw_items = list(self.db.list_commitments(status="open", limit=30) or [])
        except Exception:
            raw_items = []

        eod = _end_of_local_day_ts(now)

        def _rank_key(item: dict[str, Any]) -> tuple[int, int, int, float]:
            tmode = str(item.get("trigger_mode") or "")
            is_morning = 0 if tmode == "morning_digest" else 1
            due_val = item.get("due_at")
            rem_val = item.get("remind_at")
            due_ts = float(due_val) if due_val is not None else None
            rem_ts = float(rem_val) if rem_val is not None else None
            nearest = min([x for x in (due_ts, rem_ts) if x is not None], default=None)
            is_due_or_overdue = 0 if (nearest is not None and nearest <= eod) else 1
            prio = _PRIORITY_RANK.get(str(item.get("priority") or "normal").lower(), 1)
            sort_ts = nearest if nearest is not None else float(item.get("created_at") or now)
            return (is_morning, is_due_or_overdue, prio, sort_ts)

        ranked = sorted([x for x in raw_items if isinstance(x, dict)], key=_rank_key)[:5]
        out: list[dict[str, Any]] = []
        for c in ranked:
            due_v = c.get("due_at")
            rem_v = c.get("remind_at")
            overdue = bool(
                (due_v is not None and float(due_v) < now)
                or (rem_v is not None and float(rem_v) < now)
            )
            out.append(
                {
                    "commitment_id": str(c.get("commitment_id") or ""),
                    "title": _clean_text(str(c.get("title") or ""), max_len=100),
                    "priority": str(c.get("priority") or "normal"),
                    "trigger_mode": str(c.get("trigger_mode") or "any_pause"),
                    "project_tag": _clean_text(str(c.get("project_tag") or ""), max_len=48),
                    "due_at": due_v,
                    "remind_at": rem_v,
                    "overdue": overdue,
                }
            )
        return out

    def _collect_continuity(self, now: float) -> dict[str, Any]:
        project_tag = ""
        if self.db is not None and callable(getattr(self.db, "list_recent_active_project_tags", None)):
            try:
                tags = self.db.list_recent_active_project_tags(hours=24.0, limit=2, now_ts=now) or []
                for t in tags:
                    cand = t.get("project_tag") if isinstance(t, dict) else str(t)
                    cand_clean = _clean_text(str(cand or ""), max_len=48)
                    if cand_clean and cand_clean not in ("general", "<PATH>"):
                        project_tag = cand_clean
                        break
            except Exception:
                project_tag = ""

        unresolved_error: dict[str, Any] | None = None
        last_finding: dict[str, Any] | None = None
        if self.working_memory is not None:
            try:
                if not project_tag and callable(getattr(self.working_memory, "get_focus_topic", None)):
                    ft = self.working_memory.get_focus_topic(now_ts=now)
                    if isinstance(ft, dict) and ft.get("active_project"):
                        project_tag = _clean_text(str(ft["active_project"]), max_len=48)
                if callable(getattr(self.working_memory, "get_last_error", None)):
                    le = self.working_memory.get_last_error(now_ts=now)
                    if isinstance(le, dict) and le.get("exception_line"):
                        unresolved_error = {
                            "fingerprint": str(le.get("fingerprint") or ""),
                            "error_kind": str(le.get("error_kind") or "generic_error"),
                            "exception_line": _clean_text(str(le.get("exception_line") or ""), max_len=140),
                            "file_hint": _clean_text(str(le.get("file_hint") or ""), max_len=80),
                            "line_no": le.get("line_no"),
                        }
                if callable(getattr(self.working_memory, "get_last_finding", None)):
                    lf = self.working_memory.get_last_finding(now_ts=now)
                    if isinstance(lf, dict) and lf.get("title"):
                        last_finding = {
                            "origin": str(lf.get("origin") or "research"),
                            "title": _clean_text(str(lf.get("title") or ""), max_len=100),
                        }
            except Exception:
                pass

        new_files = 0
        total_files = 0
        total_shards = 0
        if self.db is not None and callable(getattr(self.db, "get_corpus_growth_summary", None)):
            try:
                gr = self.db.get_corpus_growth_summary(hours=24.0, now_ts=now) or {}
                new_files = int(gr.get("new_or_updated_files") or 0)
                total_files = int(gr.get("total_indexed_files") or 0)
                total_shards = int(gr.get("total_shards") or 0)
            except Exception:
                pass

        return {
            "project_tag": project_tag,
            "unresolved_error": unresolved_error,
            "last_finding": last_finding,
            "self_study_new_files": new_files,
            "self_study_total_files": total_files,
            "self_study_total_shards": total_shards,
        }

    def build_briefing(
        self,
        *,
        kind: str = "morning",
        lang: str = "ja",
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """持ち越しタスク・前回しおり・今日の目標を < 15 ms で統合構築する。"""
        t0 = time.perf_counter()
        now = float(now_ts) if now_ts is not None else time.time()
        norm_lang = "ja" if str(lang or "ja").strip().lower().startswith("ja") else "en"
        norm_kind = str(kind or "morning").strip().lower()
        if norm_kind not in ("morning", "resume", "manual"):
            norm_kind = "morning"
        pdate = _plan_date_str(now)

        pending = self._collect_pending_commitments(now)
        continuity = self._collect_continuity(now)
        plan = self.get_today_focus_plan(plan_date=pdate, now_ts=now)
        active_goal = (
            _clean_text(str(plan.get("focus_goal") or ""), max_len=120)
            if isinstance(plan, dict) and str(plan.get("status") or "active") != "achieved"
            else ""
        )
        needs_focus_prompt = not bool(active_goal)

        is_ja = norm_lang == "ja"
        sentences: list[str] = []

        # 1) Greeting + pending commitments
        if norm_kind == "morning":
            greet = "おはよう！" if is_ja else "Good morning!"
        elif norm_kind == "resume":
            greet = "おかえりなさい！" if is_ja else "Welcome back!"
        else:
            greet = "作戦会議しよう！" if is_ja else "Let's check our game plan!"

        if pending:
            top_titles = [f"『{c['title']}』" if is_ja else f'"{c["title"]}"' for c in pending[:2]]
            joined = "・".join(top_titles) if is_ja else " and ".join(top_titles)
            if is_ja:
                sentences.append(f"{greet} 持ち越し・予定タスクは {len(pending)} 件あって、最優先は{joined}だよ。")
            else:
                sentences.append(f"{greet} You have {len(pending)} open task(s), led by {joined}.")
        else:
            if is_ja:
                sentences.append(f"{greet} 今は持ち越しタスクもすっきり片付いているよ。")
            else:
                sentences.append(f"{greet} Your commitment list is all clear right now.")

        # 2) Continuity: project / unresolved error / self-study growth
        cont_bits: list[str] = []
        proj = str(continuity.get("project_tag") or "")
        u_err = continuity.get("unresolved_error")
        new_f = int(continuity.get("self_study_new_files") or 0)
        if proj:
            cont_bits.append(f"前回は {proj} を進めていたね" if is_ja else f"you were last working on {proj}")
        if isinstance(u_err, dict) and u_err.get("exception_line"):
            el = str(u_err["exception_line"])[:60]
            cont_bits.append(f"未解決エラー（{el}）が残っているよ" if is_ja else f"unresolved error ({el}) is still on hand")
        if new_f > 0:
            cont_bits.append(
                f"裏での自己学習も新しく {new_f} 件増えているよ" if is_ja else f"background self-study added {new_f} file(s)"
            )
        if cont_bits:
            if is_ja:
                sentences.append("、".join(cont_bits) + "。")
            else:
                sentences.append("Also, " + "; ".join(cont_bits) + ".")

        # 3) Today's focus plan or kickoff prompt
        if active_goal:
            if is_ja:
                sentences.append(f"今日のフォーカス目標は『{active_goal}』でピン留め中だよ！")
            else:
                sentences.append(f'Today\'s pinned focus goal is "{active_goal}".')
        else:
            if is_ja:
                sentences.append("今日はまず何から進める？")
            else:
                sentences.append("What would you like to focus on first today?")

        narrative = _clean_text(" ".join(sentences), max_len=520)

        # Compact prompt block (< 550 chars) for :18080 NPU injection
        p_lines: list[str] = [f"[Briefing:{norm_kind} {pdate}]"]
        if active_goal:
            p_lines.append(f"- FocusGoal: {active_goal[:72]}")
        if pending:
            t_list = " / ".join(c["title"][:40] for c in pending[:3])
            p_lines.append(f"- Tasks({len(pending)}): {t_list}")
        if proj:
            p_lines.append(f"- LastProject: {proj[:40]}")
        if isinstance(u_err, dict) and u_err.get("exception_line"):
            p_lines.append(f"- UnresolvedErr: {str(u_err['exception_line'])[:72]}")
        if new_f > 0:
            p_lines.append(f"- SelfStudy24h: +{new_f} files")
        prompt_block = "\n".join(_clean_text(ln, max_len=140) for ln in p_lines)
        if len(prompt_block) > 540:
            prompt_block = prompt_block[:539].rstrip() + "…"

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "status": "ok",
            "kind": norm_kind,
            "plan_date": pdate,
            "lang": norm_lang,
            "generated_at": round(now, 3),
            "latency_ms": round(elapsed_ms, 3),
            "pending_commitments": pending,
            "last_session_continuity": continuity,
            "today_focus_plan": plan,
            "needs_focus_prompt": needs_focus_prompt,
            "narrative_summary": narrative,
            "prompt_briefing_block": prompt_block,
        }

    # ------------------------------------------------------------------
    # 邪魔をしない自動キックオフ判定
    # ------------------------------------------------------------------
    def maybe_emit_auto_briefing(
        self,
        *,
        focus_state: str,
        idle_sec: float,
        privacy_blocked: bool = False,
        presence_mode: str | None = None,
        lang: str = "ja",
        now_ts: float | None = None,
        local_hour: int | None = None,
        storage_frozen: bool | None = None,
    ) -> dict[str, Any] | None:
        """朝初回（1日1回）または3時間以上離席からの復帰時に距離感厳守で自動ブリーフィングする。"""
        now = float(now_ts) if now_ts is not None else time.time()
        idle = max(0.0, float(idle_sec or 0.0))

        # 無操作 3 時間以上の履歴はガード中でも追跡する
        if idle >= 10800.0:
            with self._lock:
                self._was_long_idle = True

        if self.policy is not None and not bool(getattr(self.policy, "auto_morning_briefing", True)):
            return None

        eff_presence = str(
            presence_mode
            if presence_mode is not None
            else (getattr(self.policy, "presence_mode", "adaptive_learned") if self.policy is not None else "adaptive_learned")
        ).strip().lower()

        # 距離感・没入・プライバシーガード（割り込みゼロ）
        if privacy_blocked or focus_state == "IMMERSIVE_LOCK" or eff_presence in _SILENT_PRESENCE_MODES:
            return None

        # ユーザーが操作アクティブになってから（idle_sec < 15s）のみ発火
        if idle >= 15.0:
            return None

        hour = int(local_hour) if local_hour is not None else int(time.localtime(now).tm_hour)
        pdate = _plan_date_str(now)
        plan = self.get_today_focus_plan(plan_date=pdate, now_ts=now)
        plan_briefed_at = float((plan or {}).get("briefed_at") or 0.0)
        with self._lock:
            last_briefed_any = max(self._last_briefed_at, plan_briefed_at)
            was_long_idle = self._was_long_idle

        fire_kind: str | None = None
        briefing: dict[str, Any] | None = None

        if 5 <= hour <= 13 and plan_briefed_at <= 0.0:
            fire_kind = "morning"
        elif was_long_idle and (now - last_briefed_any) >= 14400.0:
            cand = self.build_briefing(kind="resume", lang=lang, now_ts=now)
            has_items = bool(cand.get("pending_commitments")) or bool(
                (cand.get("last_session_continuity") or {}).get("unresolved_error")
            )
            if has_items:
                fire_kind = "resume"
                briefing = cand
            with self._lock:
                self._was_long_idle = False

        if fire_kind is None:
            return None

        if briefing is None:
            briefing = self.build_briefing(kind=fire_kind, lang=lang, now_ts=now)

        frozen = self._is_storage_frozen(storage_frozen)
        self.mark_briefed(kind=fire_kind, plan_date=pdate, now_ts=now, storage_frozen=frozen)
        with self._lock:
            self._was_long_idle = False

        if self.working_memory is not None:
            try:
                title = "朝の作戦会議" if (fire_kind == "morning" and str(lang).startswith("ja")) else (
                    "作業再開ブリーフィング" if str(lang).startswith("ja") else f"{fire_kind.title()} Briefing"
                )
                self.working_memory.set_last_finding(
                    origin="morning_briefing",
                    title=title,
                    summary=str(briefing.get("narrative_summary") or ""),
                    now_ts=now,
                    storage_frozen=frozen,
                )
            except Exception:
                pass

        is_murmur = eff_presence == "murmur_observer"
        if is_murmur:
            pending_cnt = len(briefing.get("pending_commitments") or [])
            if str(lang).startswith("ja"):
                one_line = (
                    f"おはよう！予定タスク {pending_cnt} 件あり。準備ができたら『作戦会議』で段取り見ようね。"
                    if fire_kind == "morning"
                    else f"おかえりなさい！やりかけ・予定タスク {pending_cnt} 件を整理してあるよ。"
                )
            else:
                one_line = (
                    f"Good morning! {pending_cnt} open task(s) ready whenever you want a briefing."
                    if fire_kind == "morning"
                    else f"Welcome back! {pending_cnt} pending item(s) ready to resume."
                )
            return {
                "kind": fire_kind,
                "delivery_mode": "murmur_silent",
                "speak_audio": False,
                "message": _clean_text(one_line, max_len=160),
                "briefing": briefing,
            }

        return {
            "kind": fire_kind,
            "delivery_mode": "partner_speech",
            "speak_audio": True,
            "message": str(briefing.get("narrative_summary") or ""),
            "briefing": briefing,
        }
