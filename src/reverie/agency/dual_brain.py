"""Track 2-B: 非同期デュアルブレイン協調エンジン（標準ライブラリのみ）。

- System 1（Fast Reflex Lane）: 重作業依頼を軽量トリアージし、P0 の 1 文引き受け相槌を即返却して NPU を解放する。
- System 2（Background Worker Lane）: 上限付きデーモンワーカープールで 3 段階ワーカー
  （deep_cortex_remote / local_non_game_subworker / npu_p2_slice）を自動選択して裏で実行する。
- TurnTakingCallbackGate: VAD・発話中・直近発話終了からの間隔・プライバシーシールド・presence_mode を見て、
  会話の切れ目まで完了報告をホールドし、条件が揃ったら音声／HUD カードで配信する。
"""

from __future__ import annotations

import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from reverie.senses.privacy_filter import scrub_sensitive_text

__all__ = [
    "classify_dual_brain_request",
    "is_job_status_query",
    "BackgroundJob",
    "BackgroundJobRegistry",
    "TurnTakingCallbackGate",
    "DualBrainCoordinator",
]

# ---------------------------------------------------------------------------
# 定数
# ---------------------------------------------------------------------------
JOB_KINDS: tuple[str, ...] = ("log_analysis", "workspace_search", "comparison_report", "deep_research")
JOB_STATES: tuple[str, ...] = (
    "queued",
    "running",
    "waiting_callback",
    "completed",
    "cancelled",
    "failed",
)
_ACTIVE_STATES = frozenset({"queued", "running", "waiting_callback"})
_TERMINAL_STATES = frozenset({"completed", "cancelled", "failed"})
WORKER_TIERS: tuple[str, ...] = ("deep_cortex_remote", "local_non_game_subworker", "npu_p2_slice")

_BRIEF_TOPIC_MAX = 80
_MAX_QUERY_CHARS = 2000
_MAX_SUMMARY_CHARS = 4000
_MAX_SIMULATED_DELAY_SEC = 5.0
_DEFAULT_MAX_ACTIVE_JOBS = 16
_DEFAULT_MAX_RETAINED_JOBS = 200

_STATE_LABEL_JA = {
    "queued": "待機中",
    "running": "実行中",
    "waiting_callback": "報告待ち",
    "completed": "完了",
    "cancelled": "キャンセル",
    "failed": "失敗",
}
_KIND_LABEL_JA = {
    "log_analysis": "ログ解析",
    "workspace_search": "ワークスペース横断検索",
    "comparison_report": "比較レポート",
    "deep_research": "詳細調査",
}
_ACK_TEMPLATES = {
    "log_analysis": "了解、裏でログと原因を洗っておくね！終わったら声をかけるから、そのまま作業を続けてて。",
    "workspace_search": "了解、ワークスペースを横断して探しておくね！終わったら声をかけるから、そのまま続けてて。",
    "comparison_report": "了解、比較レポートにまとめておくね！終わったら声をかけるから、そのまま作業を続けてて。",
    "deep_research": "了解、裏でじっくり調べておくね！終わったら声をかけるから、そのまま作業を続けてて。",
}

# ---------------------------------------------------------------------------
# 重作業トリアージ
# ---------------------------------------------------------------------------
_HEAVY_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE | re.DOTALL)
    for p in (
        r"裏で.*(調べ|調査|洗|探|比較|解析|分析|まとめ|確認)",
        r"(ビルドログ|エラー原因|ログ(?!イン)|ワークスペース|コードベース).*(詳しく|横断|洗|調査|解析|分析|比較|まとめ)",
        r"(あとで|バックグラウンドで|非同期で).*(調査|比較|レポート|まとめ|調べ|洗)",
        r"(比較レポート|詳細調査|徹底調査|横断検索|原因を詳しく|ログを洗って)",
        r"in the background",
        r"background job",
        r"deep[\s-]?dive",
        r"compare .* report",
        r"search across (?:the )?workspace",
        r"investigate .* log",
    )
)

_STATUS_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE | re.DOTALL)
    for p in (
        r"さっき.*(頼んだ|調査|作業|ジョブ).*どう",
        r"(裏|バックグラウンド).*(調査|作業|ジョブ).*(どう|進捗|進み|終わ)",
        r"(調査|ジョブ|裏作業).*(進捗|どうなった|終わった|進み具合|状況)",
        r"how is the (?:background )?(?:job|research|task)",
        r"job status",
    )
)

_EXCLUDE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE | re.DOTALL)
    for p in (
        # 画面翻訳・画面解説
        r"(画面|スクリーン|右下|左下|右上|左上|字幕).*(翻訳|なんて言|何て言|教えて|読んで|訳)",
        r"translate (?:this|the) screen",
        # 用語集登録
        r"用語集|glossary|用語.*(登録|追加|覚え)",
        # 口頭プライバシーアンロック
        r"アンロック|unlock|ロック(?:を)?解除|(?:パスワード|ログイン).*(見て|手伝|代行|任せ)"
        r"|help me (?:login|log in|sign in)|1password|bitwarden|keepass",
    )
)

_KIND_COMPARE_RE = re.compile(r"比較|\bcompare\b", re.IGNORECASE)
_KIND_LOG_RE = re.compile(r"ログ(?!イン)|\blogs?\b|エラー|\berrors?\b|ビルド|\bbuild\b", re.IGNORECASE)
_KIND_CROSS_RE = re.compile(r"横断|search across", re.IGNORECASE)
_KIND_WORKSPACE_RE = re.compile(r"ワークスペース|コードベース|\bworkspace\b|\bcodebase\b|探", re.IGNORECASE)
_TOPIC_LEAD_RE = re.compile(r"^(?:裏で|バックグラウンドで|非同期で|あとで)\s*")


def is_job_status_query(text: str) -> bool:
    """「さっきの調査どうなった？」等のジョブ進捗質問かどうかを判定する。"""
    if not isinstance(text, str) or not text.strip():
        return False
    return any(p.search(text) for p in _STATUS_PATTERNS)


def _make_brief_topic(text: str) -> str:
    """スクラブ済みの簡潔な話題スニペット（80 文字以内）を返す。"""
    clean = scrub_sensitive_text(str(text or ""))
    clean = re.sub(r"\s+", " ", clean).strip()
    clean = _TOPIC_LEAD_RE.sub("", clean).strip()
    if len(clean) > _BRIEF_TOPIC_MAX:
        clean = clean[: _BRIEF_TOPIC_MAX - 1].rstrip() + "…"
    return clean


def _infer_job_kind(text: str) -> str:
    if _KIND_COMPARE_RE.search(text):
        return "comparison_report"
    if _KIND_LOG_RE.search(text) and not _KIND_CROSS_RE.search(text):
        return "log_analysis"
    if _KIND_CROSS_RE.search(text) or _KIND_WORKSPACE_RE.search(text):
        return "workspace_search"
    return "deep_research"


def classify_dual_brain_request(text: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """重作業（裏ジョブ）として扱うべき依頼かを軽量判定する。"""
    raw = text if isinstance(text, str) else ""
    explicit = isinstance(body, dict) and body.get("async_job") is True
    result: dict[str, Any] = {"needs_background_job": False, "job_kind": "deep_research", "brief_topic": ""}

    if explicit:
        result["needs_background_job"] = True
    else:
        if not raw.strip() or is_job_status_query(raw):
            return result
        if not any(p.search(raw) for p in _HEAVY_PATTERNS):
            return result
        if any(p.search(raw) for p in _EXCLUDE_PATTERNS):
            return result
        result["needs_background_job"] = True

    result["job_kind"] = _infer_job_kind(raw)
    result["brief_topic"] = _make_brief_topic(raw)
    return result


# ---------------------------------------------------------------------------
# BackgroundJob / Registry
# ---------------------------------------------------------------------------
@dataclass
class BackgroundJob:
    """裏ジョブ 1 件の状態。"""

    job_id: str
    query: str
    job_kind: str = "deep_research"
    brief_topic: str = ""
    active_project: str | None = None
    state: str = "queued"
    stage: str = "initializing"
    progress_pct: int = 0
    worker_tier: str = ""
    preempt_yield_count: int = 0
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    completed_at: float | None = None
    result_summary: str = ""
    recommended_action: dict[str, Any] | None = None
    error: str | None = None
    callback_delivered: bool = False
    silent_card_only: bool = False
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False, compare=False)

    def to_dict(self, now: float | None = None) -> dict[str, Any]:
        ts = time.time() if now is None else now
        if self.completed_at is not None:
            elapsed = max(0.0, self.completed_at - self.created_at)
        else:
            elapsed = max(0.0, ts - (self.started_at or self.created_at))
        return {
            "job_id": self.job_id,
            "query": self.query,
            "job_kind": self.job_kind,
            "brief_topic": self.brief_topic,
            "active_project": self.active_project,
            "state": self.state,
            "stage": self.stage,
            "progress_pct": self.progress_pct,
            "worker_tier": self.worker_tier,
            "preempt_yield_count": self.preempt_yield_count,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "result_summary": self.result_summary,
            "recommended_action": dict(self.recommended_action) if isinstance(self.recommended_action, dict) else None,
            "error": self.error,
            "callback_delivered": self.callback_delivered,
            "silent_card_only": self.silent_card_only,
            "elapsed_sec": round(elapsed, 2),
        }


_UPDATABLE_FIELDS = frozenset(
    {
        "state",
        "stage",
        "progress_pct",
        "worker_tier",
        "preempt_yield_count",
        "started_at",
        "completed_at",
        "result_summary",
        "recommended_action",
        "error",
        "callback_delivered",
        "silent_card_only",
        "brief_topic",
        "job_kind",
        "active_project",
    }
)


class BackgroundJobRegistry:
    """スレッドセーフな裏ジョブ台帳＋上限付きワーカースレッド管理。"""

    def __init__(
        self,
        max_concurrent_jobs: int = 2,
        max_active_jobs: int = _DEFAULT_MAX_ACTIVE_JOBS,
        max_retained_jobs: int = _DEFAULT_MAX_RETAINED_JOBS,
    ) -> None:
        self.max_concurrent_jobs = max(1, int(max_concurrent_jobs))
        self.max_active_jobs = max(1, int(max_active_jobs))
        self.max_retained_jobs = max(8, int(max_retained_jobs))
        self._lock = threading.RLock()
        self._jobs: dict[str, BackgroundJob] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._sem = threading.Semaphore(self.max_concurrent_jobs)
        self._stop_event = threading.Event()

    # --- 台帳操作 -------------------------------------------------------
    @property
    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def _prune_locked(self) -> None:
        if len(self._jobs) <= self.max_retained_jobs:
            return
        for jid in list(self._jobs.keys()):
            if len(self._jobs) <= self.max_retained_jobs:
                break
            job = self._jobs[jid]
            if job.state in _TERMINAL_STATES and jid not in self._threads:
                del self._jobs[jid]

    def create_job(
        self,
        query: str,
        job_kind: str = "deep_research",
        brief_topic: str = "",
        active_project: str | None = None,
        worker_tier: str = "",
        silent_card_only: bool = False,
    ) -> dict[str, Any]:
        """新規ジョブを `queued` で登録して dict を返す。"""
        kind = job_kind if job_kind in JOB_KINDS else "deep_research"
        with self._lock:
            if self._stop_event.is_set():
                raise RuntimeError("registry_stopped")
            active = sum(1 for j in self._jobs.values() if j.state in _ACTIVE_STATES)
            if active >= self.max_active_jobs:
                raise RuntimeError("too_many_active_jobs")
            job_id = f"job_{uuid.uuid4().hex[:10]}"
            while job_id in self._jobs:
                job_id = f"job_{uuid.uuid4().hex[:10]}"
            job = BackgroundJob(
                job_id=job_id,
                query=str(query or "")[:_MAX_QUERY_CHARS],
                job_kind=kind,
                brief_topic=str(brief_topic or "")[:_BRIEF_TOPIC_MAX],
                active_project=active_project,
                worker_tier=str(worker_tier or ""),
                silent_card_only=bool(silent_card_only),
            )
            self._jobs[job_id] = job
            self._prune_locked()
            return job.to_dict()

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        """ジョブのフィールドを更新する。`cancelled` 済みジョブは凍結（変更しない）。"""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            unknown = set(fields) - _UPDATABLE_FIELDS
            if unknown:
                raise ValueError(f"unknown job fields: {sorted(unknown)}")
            if job.state == "cancelled":
                return job.to_dict()
            if "state" in fields and fields["state"] not in JOB_STATES:
                raise ValueError(f"invalid job state: {fields['state']!r}")
            for key, value in fields.items():
                if key == "progress_pct":
                    value = int(round(max(0.0, min(100.0, float(value)))))
                elif key == "preempt_yield_count":
                    value = max(0, int(value))
                elif key in ("callback_delivered", "silent_card_only"):
                    value = bool(value)
                setattr(job, key, value)
            return job.to_dict()

    def incr_preempt_yield(self, job_id: str) -> int:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.state == "cancelled":
                return 0
            job.preempt_yield_count += 1
            return job.preempt_yield_count

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.to_dict() if job is not None else None

    def get_cancel_event(self, job_id: str) -> threading.Event | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.cancel_event if job is not None else None

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        """新しい順にジョブ一覧を返す。"""
        try:
            n = max(0, int(limit))
        except (TypeError, ValueError):
            n = 20
        with self._lock:
            now = time.time()
            jobs = sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)
            return [j.to_dict(now) for j in jobs[:n]]

    def active_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            now = time.time()
            jobs = sorted(
                (j for j in self._jobs.values() if j.state in _ACTIVE_STATES),
                key=lambda j: j.created_at,
            )
            return [j.to_dict(now) for j in jobs]

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return {"status": "not_found", "job_id": job_id, "cancelled": False, "job": None}
            if job.state in _TERMINAL_STATES:
                return {
                    "status": "already_finished",
                    "job_id": job_id,
                    "cancelled": False,
                    "job": job.to_dict(),
                }
            job.cancel_event.set()
            job.state = "cancelled"
            job.stage = "cancelled"
            job.completed_at = time.time()
            return {"status": "ok", "job_id": job_id, "cancelled": True, "job": job.to_dict()}

    # --- コンテキストスニペット ------------------------------------------
    def build_context_snippet(self) -> str:
        """進行中・報告待ち・直近完了ジョブを 1〜2 行の日本語で要約する。"""
        with self._lock:
            now = time.time()
            active = sorted(
                (j for j in self._jobs.values() if j.state in _ACTIVE_STATES),
                key=lambda j: j.created_at,
            )
            done = sorted(
                (j for j in self._jobs.values() if j.state == "completed"),
                key=lambda j: j.completed_at or j.created_at,
                reverse=True,
            )
            lines: list[str] = []
            if active:
                parts = []
                for j in active[:3]:
                    elapsed = int(max(0.0, now - (j.started_at or j.created_at)))
                    parts.append(
                        f"{j.job_id}「{j.brief_topic}」{_STATE_LABEL_JA.get(j.state, j.state)}"
                        f"（{j.stage} {j.progress_pct}%・経過{elapsed}秒）"
                    )
                extra = f" ほか{len(active) - 3}件" if len(active) > 3 else ""
                lines.append("裏ジョブ: " + " / ".join(parts) + extra)
            if done:
                j = done[0]
                elapsed = int(max(0.0, (j.completed_at or now) - j.created_at))
                lines.append(
                    f"直近の完了: {j.job_id}「{j.brief_topic}」{_STATE_LABEL_JA['completed']}"
                    f"（{j.stage} {j.progress_pct}%・所要{elapsed}秒）"
                )
            return "\n".join(lines)

    def format_active_summary(self) -> str:
        return self.build_context_snippet()

    # --- ワーカースレッド管理 ---------------------------------------------
    def spawn(self, job_id: str, target: Callable[[], None]) -> bool:
        """同時実行数上限付きでデーモンワーカースレッドを起動する。"""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or self._stop_event.is_set():
                return False
            thread = threading.Thread(
                target=self._thread_main,
                args=(job_id, job.cancel_event, target),
                name=f"reverie-job-{job_id}",
                daemon=True,
            )
            self._threads[job_id] = thread
        thread.start()
        return True

    def _thread_main(self, job_id: str, cancel_event: threading.Event, target: Callable[[], None]) -> None:
        acquired = False
        try:
            while not self._stop_event.is_set() and not cancel_event.is_set():
                if self._sem.acquire(timeout=0.05):
                    acquired = True
                    break
            if not acquired:
                return
            if self._stop_event.is_set() or cancel_event.is_set():
                return
            target()
        except Exception as exc:  # ワーカー例外で台帳を壊さない
            self.update_job_safe_fail(job_id, exc)
        finally:
            if acquired:
                self._sem.release()
            with self._lock:
                th = self._threads.get(job_id)
                if th is threading.current_thread():
                    del self._threads[job_id]

    def update_job_safe_fail(self, job_id: str, exc: BaseException) -> None:
        try:
            self.update_job(
                job_id,
                state="failed",
                stage="failed",
                error=scrub_sensitive_text(f"{type(exc).__name__}: {exc}")[:300],
                completed_at=time.time(),
            )
        except Exception:
            pass

    def alive_thread_count(self) -> int:
        with self._lock:
            threads = list(self._threads.values())
        return sum(1 for t in threads if t.is_alive())

    def stop(self, timeout_sec: float = 1.0) -> int:
        """全ジョブをキャンセルし全ワーカースレッドを join する。生存スレッド数（0 が正常）を返す。"""
        self._stop_event.set()
        with self._lock:
            now = time.time()
            for job in self._jobs.values():
                job.cancel_event.set()
                if job.state in _ACTIVE_STATES:
                    job.state = "cancelled"
                    job.stage = "cancelled"
                    job.completed_at = now
            threads = list(self._threads.values())
        try:
            budget = max(0.0, float(timeout_sec))
        except (TypeError, ValueError):
            budget = 1.0
        deadline = time.monotonic() + budget
        me = threading.current_thread()
        for t in threads:
            if t is me:
                continue
            t.join(timeout=max(0.0, deadline - time.monotonic()))
        return self.alive_thread_count()


# ---------------------------------------------------------------------------
# TurnTakingCallbackGate
# ---------------------------------------------------------------------------
def _safe_publish(event_bus: Any, event_type: str, payload: dict[str, Any]) -> None:
    if event_bus is None:
        return
    try:
        event_bus.publish(event_type, payload)
    except Exception:
        pass


def _clip(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


class TurnTakingCallbackGate:
    """会話の切れ目まで完了コールバックをホールドして配信するゲート。"""

    def __init__(
        self,
        policy: Any,
        voice_relay: Any,
        engram: Any,
        event_bus: Any,
        registry: BackgroundJobRegistry,
        min_turn_gap_sec: float = 1.5,
        play_audio: bool = False,
    ) -> None:
        self.policy = policy
        self.voice_relay = voice_relay
        self.engram = engram
        self.event_bus = event_bus
        self.registry = registry
        self.min_turn_gap_sec = max(0.0, float(min_turn_gap_sec))
        self.play_audio = bool(play_audio)
        self._lock = threading.Lock()
        self._pending: deque[str] = deque()

    # --- キュー ---------------------------------------------------------
    def enqueue_completed(self, job_id: str) -> None:
        with self._lock:
            if job_id not in self._pending:
                self._pending.append(job_id)

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def pending_job_ids(self) -> list[str]:
        with self._lock:
            return list(self._pending)

    def clear(self) -> None:
        with self._lock:
            self._pending.clear()

    def _pop_all(self) -> list[str]:
        with self._lock:
            items = list(self._pending)
            self._pending.clear()
            return items

    def _requeue_front(self, job_ids: list[str]) -> None:
        with self._lock:
            for jid in reversed(job_ids):
                if jid not in self._pending:
                    self._pending.appendleft(jid)

    # --- 判定 -----------------------------------------------------------
    def can_deliver_voice(
        self,
        focus_state: str = "MICRO_PAUSE",
        vad_active: bool = False,
        now_mono: float | None = None,
    ) -> tuple[bool, str]:
        now = time.monotonic() if now_mono is None else float(now_mono)
        if focus_state == "PRIVACY_SHIELD":
            return False, "privacy_shield"
        mode = getattr(self.policy, "presence_mode", "")
        if mode in ("silent_observer_rom", "murmur_observer"):
            return False, f"{mode}_suppressed"
        if vad_active or bool(getattr(self.voice_relay, "vad_active", False)):
            return False, "vad_active"
        is_speaking = getattr(self.voice_relay, "is_speaking_active", None)
        if callable(is_speaking) and bool(is_speaking(now_mono)):
            return False, "tts_speaking"
        last_end = float(getattr(self.voice_relay, "last_speech_end_mono", 0.0) or 0.0)
        if last_end > 0.0 and (now - last_end) < self.min_turn_gap_sec:
            return False, "turn_gap_too_short"
        if mode == "strict_silence":
            return False, "strict_silence_card_only"
        return True, "ready"

    # --- 配信 -----------------------------------------------------------
    @staticmethod
    def _completion_prompt(job: dict[str, Any]) -> str:
        topic = scrub_sensitive_text(str(job.get("brief_topic") or ""))
        head = _clip(re.sub(r"\s+", " ", scrub_sensitive_text(str(job.get("result_summary") or ""))), 160)
        return (
            "相棒口調で、裏で頼まれていた調査が終わったことを1〜2文で短く報告して。"
            "詳しい内容は画面のカードを見てね、と添えて。"
            f"調査テーマ: {topic}。要点: {head}"
        )

    def _card_payload(
        self,
        job: dict[str, Any],
        tts_spoken: bool,
        silent_card_only: bool,
        speak_result: dict[str, Any] | None,
    ) -> dict[str, Any]:
        return {
            "job_id": job["job_id"],
            "job_kind": job.get("job_kind"),
            "brief_topic": job.get("brief_topic", ""),
            "summary": scrub_sensitive_text(str(job.get("result_summary") or "")),
            "recommended_action": job.get("recommended_action"),
            "tts_spoken": bool(tts_spoken),
            "silent_card_only": bool(silent_card_only),
            "speak_result": speak_result,
        }

    def _deliver_card(self, job_id: str) -> dict[str, Any] | None:
        job = self.registry.get_job(job_id)
        if job is None or job["state"] == "cancelled":
            return None
        self.registry.update_job(job_id, state="completed", callback_delivered=True, silent_card_only=True)
        job = self.registry.get_job(job_id) or job
        payload = self._card_payload(job, False, True, None)
        _safe_publish(self.event_bus, "job_completed_callback", payload)
        return payload

    def _deliver_voice(self, job_id: str, focus_state: str, play_audio: bool) -> dict[str, Any] | None:
        job = self.registry.get_job(job_id)
        if job is None or job["state"] == "cancelled":
            return None
        speak_result: dict[str, Any] | None
        try:
            raw = self.voice_relay.speak_stream(
                prompt=self._completion_prompt(job),
                priority="p0",
                max_new_tokens=96,
                play_audio=play_audio,
                emit_hud=True,
                emotion_hint="warm",
                focus_state=focus_state,
                proactive=False,
            )
            speak_result = dict(raw) if isinstance(raw, dict) else {"status": "ok", "response": raw}
        except Exception as exc:
            speak_result = {"status": "offline_degraded", "error": f"{type(exc).__name__}: {exc}"}
        status = str(speak_result.get("status", "")).lower()
        tts_spoken = status not in ("offline_degraded", "suppressed", "error") and speak_result.get(
            "tts_spoken", True
        ) is not False
        self.registry.update_job(job_id, state="completed", callback_delivered=True, silent_card_only=False)
        job = self.registry.get_job(job_id) or job
        payload = self._card_payload(job, tts_spoken, False, speak_result)
        _safe_publish(self.event_bus, "job_completed_callback", payload)
        return payload

    def poll_callbacks(
        self,
        focus_state: str = "MICRO_PAUSE",
        vad_active: bool = False,
        now_mono: float | None = None,
        play_audio: bool | None = None,
    ) -> list[dict[str, Any]]:
        """保留中の完了コールバックを、条件が揃っていれば配信する。"""
        if focus_state == "PRIVACY_SHIELD":
            return []
        if getattr(self.policy, "presence_mode", "") in ("silent_observer_rom", "murmur_observer"):
            return []
        if self.pending_count() == 0:
            return []

        if getattr(self.policy, "presence_mode", "") == "strict_silence":
            delivered: list[dict[str, Any]] = []
            for jid in self._pop_all():
                payload = self._deliver_card(jid)
                if payload is not None:
                    delivered.append(payload)
            return delivered

        eff_play_audio = self.play_audio if play_audio is None else bool(play_audio)
        ok, _reason = self.can_deliver_voice(focus_state, vad_active, now_mono)
        if not ok:
            return []

        pending = self._pop_all()
        delivered = []
        for idx, jid in enumerate(pending):
            if idx > 0:
                # 直前の発話と重ならないよう、次のジョブ前に切れ目を再確認する
                ready, _ = self.can_deliver_voice(focus_state, vad_active, now_mono)
                if not ready:
                    self._requeue_front(pending[idx:])
                    break
            payload = self._deliver_voice(jid, focus_state, eff_play_audio)
            if payload is not None:
                delivered.append(payload)
        return delivered


# ---------------------------------------------------------------------------
# DualBrainCoordinator
# ---------------------------------------------------------------------------
_STOP_TOKENS = frozenset(
    {
        "調査", "調べ", "裏で", "洗って", "まとめ", "比較", "レポート", "詳しく", "確認", "解析", "分析",
        "background", "report", "compare", "investigate", "search", "across", "workspace", "deep", "dive",
        "the", "and", "job",
    }
)
_TOKEN_RE = re.compile(r"[ァ-ヴー]{2,}|[一-龥]{2,}|[A-Za-z0-9_.\-]{3,}")
_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", "runtime", ".trash", "dist", "build"})
_SKIP_FILE_HINTS = ("secret", "credential", "password", "token", ".env")


def _extract_text(resp: Any) -> str:
    """多様な応答形式（OpenAI 互換・engram・単純 dict/str）から本文を取り出す。"""
    if isinstance(resp, str):
        return resp.strip()
    if not isinstance(resp, dict):
        return ""
    choices = resp.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            msg = first.get("message")
            if isinstance(msg, dict) and isinstance(msg.get("content"), str) and msg["content"].strip():
                return msg["content"].strip()
            if isinstance(first.get("text"), str) and first["text"].strip():
                return first["text"].strip()
    for key in ("full_text", "result_summary", "summary", "text", "content", "reply", "response_text", "response", "output"):
        val = resp.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


class DualBrainCoordinator:
    """Fast Reflex Lane と Background Worker Lane を協調させるコーディネータ。"""

    def __init__(
        self,
        config: Any,
        policy: Any,
        engram: Any,
        voice_relay: Any,
        db: Any,
        event_bus: Any,
        action_runner: Any = None,
        remote_worker_fn: Callable[[dict[str, Any]], Any] | None = None,
        research_engine: Any = None,
        embodied_state: Any = None,
        working_memory: Any = None,
        min_turn_gap_sec: float | None = None,
        p2_retry_backoff_sec: float = 0.35,
        max_p2_retries: int = 4,
        play_audio: bool = False,
    ) -> None:
        self.config = config
        self.policy = policy
        self.engram = engram
        self.voice_relay = voice_relay
        self.db = db
        self.event_bus = event_bus
        self.action_runner = action_runner
        self.remote_worker_fn = remote_worker_fn
        self.research_engine = research_engine
        self.embodied_state = embodied_state
        self.working_memory = working_memory
        self.p2_retry_backoff_sec = max(0.0, min(5.0, float(p2_retry_backoff_sec)))
        self.max_p2_retries = max(0, int(max_p2_retries))
        self.play_audio = bool(play_audio)

        max_jobs = int(getattr(config, "max_concurrent_jobs", 2) or 2)
        self.registry = BackgroundJobRegistry(max_concurrent_jobs=max_jobs)
        gap = (
            float(min_turn_gap_sec)
            if min_turn_gap_sec is not None
            else float(getattr(config, "callback_min_turn_gap_sec", 1.5) or 1.5)
        )
        self.callback_gate = TurnTakingCallbackGate(
            policy=policy,
            voice_relay=voice_relay,
            engram=engram,
            event_bus=event_bus,
            registry=self.registry,
            min_turn_gap_sec=gap,
            play_audio=play_audio,
        )

    # --- SSE ------------------------------------------------------------
    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        _safe_publish(self.event_bus, event_type, payload)

    def _progress(
        self,
        job_id: str,
        stage: str,
        pct: int,
        **fields: Any,
    ) -> dict[str, Any] | None:
        job = self.registry.update_job(job_id, stage=stage, progress_pct=pct, **fields)
        if job is None or job["state"] == "cancelled":
            return job
        self._publish(
            "job_progress",
            {
                "job_id": job_id,
                "state": job["state"],
                "stage": stage,
                "progress_pct": job["progress_pct"],
                "worker_tier": job["worker_tier"],
                "brief_topic": job["brief_topic"],
                "preempt_yield_count": job["preempt_yield_count"],
            },
        )
        return job

    # --- ワーカー選択 ---------------------------------------------------
    def _probe_deep_cortex(self) -> bool:
        url = getattr(self.config, "deep_cortex_url", None)
        if not url:
            return False
        try:
            parts = urlsplit(str(url))
            if parts.scheme not in ("http", "https") or not parts.hostname:
                return False
            port = parts.port or (443 if parts.scheme == "https" else 80)
            conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
            conn = conn_cls(parts.hostname, port, timeout=0.6)
        except (ValueError, OSError):
            return False
        try:
            conn.request("GET", "/")
            conn.getresponse().read(1)
            return True
        except (OSError, http.client.HTTPException, ValueError):
            return False
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _detected_games(self) -> list[Any]:
        try:
            status = self.engram.status()
        except Exception:
            return []
        if not isinstance(status, dict):
            return []
        auto_game = status.get("auto_game")
        if not isinstance(auto_game, dict):
            return []
        games = auto_game.get("detected_games")
        return list(games) if isinstance(games, (list, tuple)) else []

    def select_worker_tier(self, focus_state: str = "MICRO_PAUSE", force_tier: str | None = None) -> str:
        if force_tier in WORKER_TIERS:
            return str(force_tier)
        if self.remote_worker_fn is not None or self._probe_deep_cortex():
            return "deep_cortex_remote"
        if focus_state != "IMMERSIVE_LOCK" and not self._detected_games():
            return "local_non_game_subworker"
        return "npu_p2_slice"

    # --- ローカル文脈収集 -------------------------------------------------
    @staticmethod
    def _query_tokens(query: str) -> list[str]:
        seen: list[str] = []
        for m in _TOKEN_RE.findall(query or ""):
            tok = m.lower()
            if tok in _STOP_TOKENS or tok in seen:
                continue
            seen.append(tok)
            if len(seen) >= 8:
                break
        return seen

    def _gather_episodes(self, query: str) -> list[str]:
        lines: list[str] = []
        try:
            rows = self.db.search_episodes(query, limit=6) if self.db is not None else []
        except Exception:
            rows = []
        for row in list(rows or [])[:6]:
            try:
                data = dict(row) if not isinstance(row, dict) else row
                app = str(data.get("app_exe") or "")
                title = str(data.get("window_title") or "")
                summary = str(data.get("summary") or "")
                text = " / ".join(p for p in (app, title, summary) if p)
            except Exception:
                text = str(row)
            text = _clip(re.sub(r"\s+", " ", scrub_sensitive_text(text)).strip(), 160)
            if text:
                lines.append(text)
        return lines

    def _scan_workspace(self, tokens: list[str], cancel_event: threading.Event) -> list[str]:
        hits: list[str] = []
        if not tokens:
            return hits
        max_hits, max_files, max_bytes, max_depth = 6, 80, 24_000, 4
        deadline = time.monotonic() + 1.5
        files_seen = 0
        roots = list(getattr(self.config, "workspace_roots", None) or [])[:4]
        for root in roots:
            try:
                root_path = Path(root)
                if not root_path.is_dir():
                    continue
                base_depth = len(root_path.parts)
                for dirpath, dirnames, filenames in os.walk(root_path):
                    if cancel_event.is_set() or time.monotonic() > deadline:
                        return hits
                    depth = len(Path(dirpath).parts) - base_depth
                    if depth >= max_depth:
                        dirnames[:] = []
                    else:
                        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
                    for fname in sorted(filenames):
                        low_name = fname.lower()
                        if not low_name.endswith(".md") or any(h in low_name for h in _SKIP_FILE_HINTS):
                            continue
                        files_seen += 1
                        if files_seen > max_files or len(hits) >= max_hits:
                            return hits
                        fpath = Path(dirpath) / fname
                        if fpath.is_symlink():
                            continue
                        try:
                            with fpath.open("rb") as fh:
                                raw = fh.read(max_bytes)
                        except OSError:
                            continue
                        for line in raw.decode("utf-8", errors="replace").splitlines():
                            low = line.lower()
                            if any(tok in low for tok in tokens):
                                rel = f"{root_path.name}/{fpath.relative_to(root_path).as_posix()}"
                                snippet = _clip(re.sub(r"\s+", " ", scrub_sensitive_text(line)).strip(), 140)
                                hits.append(scrub_sensitive_text(f"{rel}: {snippet}"))
                                break
            except (OSError, ValueError):
                continue
        return hits

    def _local_summary(
        self,
        job: dict[str, Any],
        episodes: list[str],
        notes: list[str],
        note: str = "",
        evidence_bundle: Any = None,
    ) -> str:
        label = _KIND_LABEL_JA.get(job.get("job_kind", ""), "詳細調査")
        lines = [f"【{label}】{job.get('brief_topic', '')}"]
        if note:
            lines.append(f"- 実行メモ: {note}")
        ev_items = list(getattr(evidence_bundle, "items", None) or [])
        if ev_items:
            ev_mode = str(getattr(evidence_bundle, "mode", "local_only"))
            lines.append(f"- 横断リサーチ根拠（{ev_mode}）: {len(ev_items)}件")
            for it in ev_items[:8]:
                lines.append(f"  ・[{it.id}][{it.kind}] {it.title}: {_clip(it.snippet, 120)}")
        lines.append(f"- 関連エピソード: {len(episodes)}件")
        lines.extend(f"  ・{e}" for e in episodes[:6])
        lines.append(f"- ワークスペース該当: {len(notes)}件")
        lines.extend(f"  ・{n}" for n in notes[:6])
        if not episodes and not notes and not ev_items:
            lines.append("- 所見: ローカルの記録からは直接の手がかりが見つかりませんでした。対象を絞って再調査を推奨します。")
        else:
            lines.append("- 所見: 上記の根拠を起点に確認するのが近道です。詳細は調査ノートとして保存できます。")
        return "\n".join(lines)

    # --- Tier 実行 -------------------------------------------------------
    def _run_tier1(self, job: dict[str, Any], evidence_block: str = "", sources: list[dict[str, Any]] | None = None) -> str:
        query = scrub_sensitive_text(job.get("query", ""))
        clean_evidence = _clip(scrub_sensitive_text(evidence_block), 2800) if evidence_block else ""
        user_content = f"{query}\n\n[収集済み根拠]\n{clean_evidence}" if clean_evidence else query
        payload = {
            "job_id": job["job_id"],
            "job_kind": job.get("job_kind"),
            "brief_topic": job.get("brief_topic", ""),
            "active_project": scrub_sensitive_text(str(job.get("active_project") or "")) or None,
            "query": query,
            "evidence_block": clean_evidence,
            "sources": list(sources or []),
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "あなたは裏ワーカーです。提示された収集済み根拠（[S1]等）を優先的に参照し、"
                        "調査依頼を日本語で簡潔かつ正確に要約して次の一手を示してください。"
                    ),
                },
                {"role": "user", "content": user_content},
            ],
            "max_tokens": 700,
        }
        if self.remote_worker_fn is not None:
            return _extract_text(self.remote_worker_fn(payload))
        url = str(getattr(self.config, "deep_cortex_url", "") or "")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("deep_cortex_url_invalid")
        if parts.path in ("", "/"):
            url = url.rstrip("/") + "/v1/chat/completions"
        data = json.dumps(
            {"messages": payload["messages"], "max_tokens": payload["max_tokens"], "stream": False},
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8", "Accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            body = resp.read(1 << 20).decode("utf-8", errors="replace")
        return _extract_text(json.loads(body))

    def _run_tier3(
        self,
        job: dict[str, Any],
        context_lines: list[str],
        cancel_event: threading.Event,
    ) -> str | None:
        """P2 で投入。v0.6.0 直接生成 API（1トークン境界プリエンプション対応）を優先し、preempted は非エラーとして再試行する。"""
        job_id = job["job_id"]
        system_prompt = (
            "あなたは裏ワーカーです。調査依頼とローカル文脈から、日本語で要点を3点以内＋次の一手で簡潔にまとめてください。"
        )
        user_prompt = _clip(
            f"依頼: {scrub_sensitive_text(job.get('query', ''))}\n文脈:\n" + "\n".join(context_lines),
            1800,
        )
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        use_speak_stream = callable(getattr(self.engram, "voice_speak_stream", None))
        for attempt in range(self.max_p2_retries + 1):
            if cancel_event.is_set():
                return None
            try:
                if use_speak_stream:
                    resp = self.engram.voice_speak_stream(
                        prompt=user_prompt,
                        system_prompt=system_prompt,
                        priority="p2",
                        max_new_tokens=160,
                        lang="ja",
                        play_audio=False,
                        emit_hud=False,
                        timeout_sec=20.0,
                    )
                    if isinstance(resp, dict) and resp.get("http_status") == 404:
                        use_speak_stream = False
                        resp = self.engram.chat_completions(
                            messages=messages,
                            ek_allow_upstream=False,
                            priority="p2",
                            max_new_tokens=160,
                            timeout_sec=20.0,
                        )
                else:
                    try:
                        resp = self.engram.chat_completions(
                            messages=messages,
                            ek_allow_upstream=False,
                            priority="p2",
                            max_new_tokens=160,
                            timeout_sec=20.0,
                        )
                    except TypeError:
                        resp = self.engram.chat_completions(
                            messages=messages,
                            ek_allow_upstream=False,
                            priority="p2",
                            max_new_tokens=160,
                        )
            except Exception:
                return None
            if not isinstance(resp, dict):
                return _extract_text(resp) or None
            preempted = resp.get("preempted") is True or str(resp.get("status", "")).lower() == "preempted"
            if preempted:
                count = self.registry.incr_preempt_yield(job_id)
                self._progress(job_id, "yielded_to_p0_chat", 60)
                self._publish(
                    "p2_preempted_retry",
                    {
                        "job_id": job_id,
                        "attempt": attempt + 1,
                        "max_retries": self.max_p2_retries,
                        "retry_in_sec": self.p2_retry_backoff_sec,
                        "preempt_yield_count": count,
                    },
                )
                if attempt >= self.max_p2_retries:
                    return None
                if cancel_event.wait(self.p2_retry_backoff_sec):
                    return None
                self._progress(job_id, "analyzing", 60)
                continue
            if resp.get("offline_degraded") is True or str(resp.get("status", "")).lower() in (
                "offline_degraded",
                "error",
            ):
                return None
            return _extract_text(resp) or None
        return None

    # --- ワーカー本体 ----------------------------------------------------
    def _worker(
        self,
        job_id: str,
        focus_state: str,
        force_tier: str | None,
        simulate_work_delay_sec: float,
    ) -> None:
        cancel_event = self.registry.get_cancel_event(job_id)
        if cancel_event is None:
            return
        try:
            tier = self.select_worker_tier(focus_state, force_tier)
            if cancel_event.is_set():
                return
            self._progress(job_id, "initializing", 10, state="running", worker_tier=tier, started_at=time.time())
            if simulate_work_delay_sec > 0.0 and cancel_event.wait(simulate_work_delay_sec):
                return

            self._progress(job_id, "gathering_context", 30)
            if self.embodied_state is not None:
                try:
                    self.embodied_state.set_state("searching", detail="dual_brain_gather")
                except Exception:
                    pass
            job = self.registry.get_job(job_id)
            if job is None or cancel_event.is_set():
                return
            query = job["query"]
            evidence_bundle: Any = None
            evidence_block = ""
            evidence_sources: list[dict[str, Any]] = []
            if self.research_engine is not None:
                try:
                    evidence_bundle = self.research_engine.research(
                        query,
                        allow_web=None,
                        active_project=job.get("active_project"),
                        max_block_chars=2800,
                        cancel_event=cancel_event,
                    )
                    evidence_block = str(getattr(evidence_bundle, "evidence_block", "") or "")
                    evidence_sources = list(evidence_bundle.to_context_dict().get("sources") or [])
                except Exception:
                    evidence_bundle = None
            episodes = self._gather_episodes(query)
            notes = self._scan_workspace(self._query_tokens(query), cancel_event) if (evidence_bundle is None and tier != "deep_cortex_remote") else []
            if cancel_event.is_set():
                return

            self._progress(job_id, "analyzing", 60)
            if self.embodied_state is not None:
                try:
                    self.embodied_state.set_state("thinking", detail="dual_brain_analyze", force=True)
                except Exception:
                    pass
            text: str | None = None
            note = ""
            if tier == "deep_cortex_remote":
                try:
                    text = self._run_tier1(job, evidence_block=evidence_block, sources=evidence_sources) or None
                except Exception:
                    text = None
                if text is None:
                    note = "リモートワーカー不達のためローカル要約へ縮退"
                    episodes = episodes or self._gather_episodes(query)
                    if not evidence_block:
                        notes = self._scan_workspace(self._query_tokens(query), cancel_event)
            elif tier == "npu_p2_slice":
                p2_ctx = ([evidence_block] if evidence_block else []) + episodes + notes
                text = self._run_tier3(job, p2_ctx, cancel_event)
                if cancel_event.is_set():
                    return
                if text is None:
                    note = "NPU P2 スライスが利用できないためローカル要約へ縮退"
            if cancel_event.is_set():
                return

            self._progress(job_id, "synthesizing", 85)
            if text:
                label = _KIND_LABEL_JA.get(job["job_kind"], "詳細調査")
                summary = f"【{label}】{job['brief_topic']}\n{text}"
            else:
                summary = self._local_summary(job, episodes, notes, note, evidence_bundle=evidence_bundle)
            summary = _clip(scrub_sensitive_text(summary), _MAX_SUMMARY_CHARS)

            if self.research_engine is not None:
                try:
                    self.research_engine.record_result(
                        query=query,
                        summary=summary,
                        mode=str(getattr(evidence_bundle, "mode", "local_only") if evidence_bundle is not None else "local_only"),
                        sources=evidence_sources,
                        job_id=job_id,
                    )
                except Exception:
                    pass
            if self.working_memory is not None:
                try:
                    self.working_memory.set_last_finding(
                        origin="dual_brain",
                        title=str(job.get("brief_topic") or query[:80]),
                        summary=summary,
                        sources=evidence_sources,
                    )
                except Exception:
                    pass

            recommended = self._propose_note(job, summary)
            if cancel_event.is_set():
                return
            done = self.registry.update_job(
                job_id,
                result_summary=summary,
                recommended_action=recommended,
                state="waiting_callback",
                stage="waiting_callback",
                progress_pct=100,
                completed_at=time.time(),
            )
            if done is None or done["state"] == "cancelled" or cancel_event.is_set():
                return
            if self.embodied_state is not None:
                try:
                    self.embodied_state.set_state("eureka", detail="dual_brain_done", force=True)
                except Exception:
                    pass
            self._publish(
                "job_progress",
                {
                    "job_id": job_id,
                    "state": "waiting_callback",
                    "stage": "waiting_callback",
                    "progress_pct": 100,
                    "worker_tier": done["worker_tier"],
                    "brief_topic": done["brief_topic"],
                    "preempt_yield_count": done["preempt_yield_count"],
                },
            )
            self.callback_gate.enqueue_completed(job_id)
        except Exception as exc:
            self.registry.update_job_safe_fail(job_id, exc)
            if not cancel_event.is_set():
                self._publish("job_failed", {"job_id": job_id, "error": scrub_sensitive_text(str(exc))[:300]})
        finally:
            if self.embodied_state is not None:
                try:
                    self.embodied_state.clear_state(expected_state="searching")
                    self.embodied_state.clear_state(expected_state="thinking")
                except Exception:
                    pass

    def _propose_note(self, job: dict[str, Any], summary: str) -> dict[str, Any] | None:
        if self.action_runner is None:
            return None
        try:
            res = self.action_runner.propose_action(
                action_kind="save_research_note",
                params={
                    "slug": f"research_{job['job_id']}",
                    "title": job.get("brief_topic") or "research note",
                    "content": summary,
                },
                target_summary=_clip(f"調査ノート保存: {job.get('brief_topic', '')}", 120),
            )
        except Exception:
            return None
        if isinstance(res, dict):
            return dict(res)
        return {"action_kind": "save_research_note", "proposal": str(res)} if res is not None else None

    # --- 公開 API --------------------------------------------------------
    def enqueue_job(
        self,
        query: str,
        job_kind: str = "deep_research",
        active_project: str | None = None,
        focus_state: str = "MICRO_PAUSE",
        worker_tier: str | None = None,
        simulate_work_delay_sec: float = 0.0,
    ) -> dict[str, Any]:
        """ジョブを登録してワーカーを非同期起動し、`queued` スナップショットを返す。"""
        raw_query = str(query or "")[:_MAX_QUERY_CHARS]
        clean_query = scrub_sensitive_text(raw_query)
        kind = job_kind if job_kind in JOB_KINDS else "deep_research"
        force_tier = worker_tier if worker_tier in WORKER_TIERS else None
        try:
            delay = float(simulate_work_delay_sec or 0.0)
        except (TypeError, ValueError):
            delay = 0.0
        if delay != delay:  # NaN
            delay = 0.0
        delay = max(0.0, min(_MAX_SIMULATED_DELAY_SEC, delay))
        try:
            job = self.registry.create_job(
                query=clean_query,
                job_kind=kind,
                brief_topic=_make_brief_topic(raw_query),
                active_project=scrub_sensitive_text(active_project) if isinstance(active_project, str) else None,
                worker_tier=force_tier or "",
                silent_card_only=getattr(self.policy, "presence_mode", "") == "strict_silence",
            )
        except RuntimeError as exc:
            return {"status": "error", "error": str(exc)}
        job_id = job["job_id"]
        self._publish(
            "job_queued",
            {
                "job_id": job_id,
                "job_kind": job["job_kind"],
                "brief_topic": job["brief_topic"],
                "state": "queued",
                "stage": "initializing",
                "progress_pct": 0,
            },
        )
        launched = self.registry.spawn(
            job_id, lambda: self._worker(job_id, focus_state, force_tier, delay)
        )
        if not launched:
            self.registry.update_job(job_id, state="failed", stage="failed", error="spawn_failed", completed_at=time.time())
        return self.registry.get_job(job_id) or job

    def _ack_template(self, kind: str) -> str:
        return _ACK_TEMPLATES.get(kind, _ACK_TEMPLATES["deep_research"])

    @staticmethod
    def _first_audio_ms(speak_res: dict[str, Any]) -> float | None:
        candidates: list[Any] = [speak_res.get("first_audio_ready_ms")]
        for key in ("timing", "timings", "metrics", "stats"):
            sub = speak_res.get(key)
            if isinstance(sub, dict):
                candidates.append(sub.get("first_audio_ready_ms"))
        hud = speak_res.get("hud_event")
        if isinstance(hud, dict):
            candidates.append(hud.get("first_audio_ready_ms"))
        for c in candidates:
            if isinstance(c, bool):
                continue
            if isinstance(c, (int, float)) and c >= 0:
                return float(c)
        return None

    def accept_and_dispatch(
        self,
        text: str,
        body: dict[str, Any] | None = None,
        focus_state: str = "MICRO_PAUSE",
        active_project: str | None = None,
        play_audio: bool = False,
    ) -> dict[str, Any]:
        """重作業依頼を受理し、ワーカー完了を待たずに引き受け相槌を即返す。"""
        t0 = time.perf_counter()
        cls = classify_dual_brain_request(text, body)
        if not cls["needs_background_job"]:
            return {
                "status": "ok",
                "route": "not_dual_brain",
                "needs_background_job": False,
                "job_id": None,
                "job": None,
                "reply": "",
                "ack_reply": "",
                "first_audio_ready_ms": None,
                "speak_result": None,
            }

        hook_delay = 0.0
        hook_tier: str | None = None
        if isinstance(body, dict):
            raw_delay = body.get("simulate_work_delay_sec", 0.0)
            if isinstance(raw_delay, (int, float)) and not isinstance(raw_delay, bool):
                hook_delay = float(raw_delay)
            raw_tier = body.get("worker_tier")
            hook_tier = raw_tier if isinstance(raw_tier, str) and raw_tier in WORKER_TIERS else None

        job = self.enqueue_job(
            query=text,
            job_kind=cls["job_kind"],
            active_project=active_project,
            focus_state=focus_state,
            worker_tier=hook_tier,
            simulate_work_delay_sec=hook_delay,
        )
        if job.get("status") == "error" and "job_id" not in job:
            return {
                "status": "error",
                "route": "dual_brain_rejected",
                "error": job.get("error", "enqueue_failed"),
                "reply": "",
                "ack_reply": "",
                "job_id": None,
                "job": None,
                "first_audio_ready_ms": None,
                "speak_result": None,
            }
        job_id = job["job_id"]
        topic = job.get("brief_topic", "")
        template = self._ack_template(job["job_kind"])

        speak_res: dict[str, Any]
        ack_reply = template
        if getattr(self.policy, "presence_mode", "") == "strict_silence":
            speak_res = {"status": "suppressed", "reason": "strict_silence", "tts_spoken": False}
        else:
            prompt = (
                "相棒口調で、重い調査を裏で引き受けたことを1文だけで短く答えて"
                "（終わったら声をかけると添える）。"
                f"調査テーマ: {topic}"
            )
            try:
                raw = self.voice_relay.speak_stream(
                    prompt=prompt,
                    priority="p0",
                    max_new_tokens=48,
                    play_audio=play_audio,
                    emit_hud=True,
                    emotion_hint="warm",
                    focus_state=focus_state,
                    proactive=False,
                )
                speak_res = dict(raw) if isinstance(raw, dict) else {"status": "ok", "response": raw}
            except Exception as exc:
                speak_res = {"status": "offline_degraded", "error": f"{type(exc).__name__}: {exc}"}
            status = str(speak_res.get("status", "")).lower()
            if status not in ("offline_degraded", "suppressed", "error"):
                gen = _extract_text(speak_res)
                if not gen:
                    hud = speak_res.get("hud_event")
                    if isinstance(hud, dict):
                        gen = str(hud.get("committed_text") or hud.get("text") or "").strip()
                if not gen:
                    for key in ("committed_text", "reply_text", "spoken_text"):
                        val = speak_res.get(key)
                        if isinstance(val, str) and val.strip():
                            gen = val.strip()
                            break
                if gen:
                    ack_reply = _clip(scrub_sensitive_text(gen), 240)

        wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        first_audio_ready_ms = self._first_audio_ms(speak_res)
        if first_audio_ready_ms is None:
            first_audio_ready_ms = wall_ms

        return {
            "status": "ok",
            "route": "dual_brain_accepted",
            "job_id": job_id,
            "job": job,
            "reply": ack_reply,
            "ack_reply": ack_reply,
            "first_audio_ready_ms": first_audio_ready_ms,
            "speak_result": speak_res,
        }

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        res = self.registry.cancel_job(job_id)
        if res.get("cancelled"):
            self._publish("job_cancelled", {"job_id": job_id})
        return res

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.registry.list_jobs(limit)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        return self.registry.get_job(job_id)

    def poll_callbacks(
        self,
        focus_state: str = "MICRO_PAUSE",
        vad_active: bool = False,
        now_mono: float | None = None,
        play_audio: bool | None = None,
    ) -> list[dict[str, Any]]:
        return self.callback_gate.poll_callbacks(
            focus_state=focus_state,
            vad_active=vad_active,
            now_mono=now_mono,
            play_audio=self.play_audio if play_audio is None else play_audio,
        )

    def build_context_snippet(self) -> str:
        return self.registry.build_context_snippet()

    def stop(self, timeout_sec: float = 1.0) -> None:
        self.registry.stop(timeout_sec)
        self.callback_gate.clear()
