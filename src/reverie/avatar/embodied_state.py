"""WP3: 頭脳と 2D/3D 身体を直結する `embodied_state`（行動意図ステートバス）コントローラ。

- 純粋 Python 標準ライブラリのみ・スレッドセーフ。
- 8 標準ステート（`idle_relax`, `idle_wander`, `listening`, `searching`, `thinking`,
  `eureka`, `speaking`, `consolidating`）の優先度・TTL 自動減衰・単調増加 `seq` 管理。
- `detail` フィールドに URL・OS パス・OS ユーザー名・秘密情報を絶対に通さないゼロ PII サニタイズ。
"""

from __future__ import annotations

import contextlib
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterator

__all__ = [
    "EMBODIED_STATES",
    "STATE_SPECS",
    "EmbodiedStateSpec",
    "EmbodiedStateController",
    "sanitize_detail_tag",
]


@dataclass(frozen=True)
class EmbodiedStateSpec:
    state: str
    priority: int
    default_ttl_sec: float
    emotion_hint: str
    gaze_mode: str
    badge_ja: str
    badge_en: str


EMBODIED_STATES: tuple[str, ...] = (
    "idle_relax",
    "idle_wander",
    "listening",
    "searching",
    "thinking",
    "eureka",
    "speaking",
    "consolidating",
)

STATE_SPECS: dict[str, EmbodiedStateSpec] = {
    "speaking": EmbodiedStateSpec("speaking", 70, 12.0, "gentle", "user_lock", "発話中", "Speaking"),
    "eureka": EmbodiedStateSpec("eureka", 60, 3.5, "sparkle", "perk_center", "発見！", "Eureka!"),
    "thinking": EmbodiedStateSpec("thinking", 50, 20.0, "curious", "think_up_diagonal", "思考中...", "Thinking..."),
    "searching": EmbodiedStateSpec("searching", 45, 15.0, "serious", "scan_horizontal", "調査中...", "Searching..."),
    "listening": EmbodiedStateSpec("listening", 40, 6.0, "gentle", "user_lock", "聞き取り中", "Listening"),
    "consolidating": EmbodiedStateSpec("consolidating", 30, 12.0, "sleepy", "down_calm", "記憶整理中", "Consolidating"),
    "idle_wander": EmbodiedStateSpec("idle_wander", 10, 8.0, "relaxed", "wander_side", "", ""),
    "idle_relax": EmbodiedStateSpec("idle_relax", 0, 0.0, "neutral", "natural_idle", "", ""),
}

_SAFE_DETAIL_RE = re.compile(r"[^a-z0-9_+:\-]")
_FORBIDDEN_DETAIL_RE = re.compile(r"://|\\|/|[A-Za-z]:|@|\?|&|=")


def sanitize_detail_tag(detail: str) -> str:
    """`detail` を抽象タグ `[a-z0-9_+:-]`（最大 48 文字）のみに厳格制限し、PII/URL/パスを 100% 遮断する。"""
    raw = str(detail or "").strip()
    if not raw:
        return ""
    if _FORBIDDEN_DETAIL_RE.search(raw):
        return ""
    slug = _SAFE_DETAIL_RE.sub("_", raw.lower()).strip("_")
    slug = re.sub(r"_+", "_", slug)
    return slug[:48]


class EmbodiedStateController:
    """行動意図ステートマシン＋SSE `embodied_state` ブロードキャスタ。"""

    def __init__(
        self,
        event_bus: Any = None,
        *,
        idle_wander_after_sec: float = 180.0,
        idle_wander_interval_sec: float = 90.0,
    ) -> None:
        self.event_bus = event_bus
        self.idle_wander_after_sec = max(10.0, float(idle_wander_after_sec))
        self.idle_wander_interval_sec = max(10.0, float(idle_wander_interval_sec))
        self._lock = threading.RLock()
        self._seq: int = 0
        self._state: str = "idle_relax"
        self._emotion_hint: str = STATE_SPECS["idle_relax"].emotion_hint
        self._detail: str = ""
        self._ttl_sec: float = 0.0
        self._expires_at_mono: float = 0.0
        self._ts: float = time.time()
        self._last_wander_mono: float = 0.0

    def _build_payload_locked(self) -> dict[str, Any]:
        spec = STATE_SPECS[self._state]
        return {
            "state": spec.state,
            "emotion_hint": self._emotion_hint,
            "gaze_mode": spec.gaze_mode,
            "badge_ja": spec.badge_ja,
            "badge_en": spec.badge_en,
            "detail": self._detail,
            "ttl_sec": round(self._ttl_sec, 2),
            "seq": self._seq,
            "ts": round(self._ts, 3),
        }

    def _publish(self, payload: dict[str, Any]) -> None:
        if self.event_bus is None:
            return
        try:
            self.event_bus.publish("embodied_state", dict(payload))
        except Exception:
            pass

    def _expire_if_needed_locked(self, now_mono: float, now_ts: float) -> dict[str, Any] | None:
        if self._state != "idle_relax" and self._expires_at_mono > 0.0 and now_mono >= self._expires_at_mono:
            self._state = "idle_relax"
            self._emotion_hint = STATE_SPECS["idle_relax"].emotion_hint
            self._detail = "ttl_expired"
            self._ttl_sec = 0.0
            self._expires_at_mono = 0.0
            self._ts = now_ts
            self._seq += 1
            return self._build_payload_locked()
        return None

    def set_state(
        self,
        state: str,
        *,
        detail: str = "",
        emotion_hint: str | None = None,
        ttl_sec: float | None = None,
        force: bool = False,
        now_mono: float | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """ステートを遷移させ、変化または強制時に SSE `embodied_state` を配信する。"""
        st = str(state or "").strip().lower()
        if st not in STATE_SPECS:
            raise ValueError(f"Unknown embodied_state: {state!r}; expected one of {EMBODIED_STATES}")

        mono = time.monotonic() if now_mono is None else float(now_mono)
        ts = time.time() if now_ts is None else float(now_ts)
        clean_detail = sanitize_detail_tag(detail)
        spec = STATE_SPECS[st]
        eff_ttl = spec.default_ttl_sec if ttl_sec is None else max(0.0, min(120.0, float(ttl_sec)))
        eff_emotion = str(emotion_hint).strip().lower() if emotion_hint else spec.emotion_hint

        to_publish: list[dict[str, Any]] = []
        with self._lock:
            expired = self._expire_if_needed_locked(mono, ts)
            if expired is not None:
                to_publish.append(expired)

            cur_spec = STATE_SPECS[self._state]
            if not force and st != "idle_relax" and cur_spec.priority > spec.priority:
                payload = self._build_payload_locked()
            else:
                self._state = st
                self._emotion_hint = eff_emotion or spec.emotion_hint
                self._detail = clean_detail
                self._ttl_sec = 0.0 if st == "idle_relax" else eff_ttl
                self._expires_at_mono = 0.0 if (st == "idle_relax" or eff_ttl <= 0.0) else (mono + eff_ttl)
                self._ts = ts
                self._seq += 1
                if st == "idle_wander":
                    self._last_wander_mono = mono
                payload = self._build_payload_locked()
                to_publish.append(payload)

        for ev in to_publish:
            self._publish(ev)
        return payload

    def clear_state(
        self,
        expected_state: str | None = None,
        *,
        detail: str = "",
        now_mono: float | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """現在のステートが expected_state（None なら無条件）の場合に `idle_relax` へ戻す。"""
        mono = time.monotonic() if now_mono is None else float(now_mono)
        ts = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            if expected_state is not None and self._state != str(expected_state).strip().lower():
                expired = self._expire_if_needed_locked(mono, ts)
                payload = self._build_payload_locked()
                should_pub = expired is not None
            elif self._state == "idle_relax":
                payload = self._build_payload_locked()
                should_pub = False
            else:
                self._state = "idle_relax"
                self._emotion_hint = STATE_SPECS["idle_relax"].emotion_hint
                self._detail = sanitize_detail_tag(detail)
                self._ttl_sec = 0.0
                self._expires_at_mono = 0.0
                self._ts = ts
                self._seq += 1
                payload = self._build_payload_locked()
                should_pub = True
        if should_pub:
            self._publish(payload)
        return payload

    def get_state(
        self,
        *,
        now_mono: float | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """現在のステートスナップショットを返す（TTL 満了時は自動で `idle_relax` へ復帰）。"""
        mono = time.monotonic() if now_mono is None else float(now_mono)
        ts = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            expired = self._expire_if_needed_locked(mono, ts)
            payload = self._build_payload_locked()
        if expired is not None:
            self._publish(expired)
        return payload

    def tick(
        self,
        *,
        idle_sec: float = 0.0,
        now_mono: float | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any] | None:
        """定期ティック: TTL 満了復帰および長時間静穏時の周期的 `idle_wander` を処理する。"""
        mono = time.monotonic() if now_mono is None else float(now_mono)
        ts = time.time() if now_ts is None else float(now_ts)
        published: dict[str, Any] | None = None
        with self._lock:
            expired = self._expire_if_needed_locked(mono, ts)
            if expired is not None:
                published = expired
            elif (
                self._state == "idle_relax"
                and float(idle_sec) >= self.idle_wander_after_sec
                and (self._last_wander_mono <= 0.0 or (mono - self._last_wander_mono) >= self.idle_wander_interval_sec)
            ):
                spec = STATE_SPECS["idle_wander"]
                self._state = "idle_wander"
                self._emotion_hint = spec.emotion_hint
                self._detail = "idle_breather"
                self._ttl_sec = spec.default_ttl_sec
                self._expires_at_mono = mono + spec.default_ttl_sec
                self._ts = ts
                self._seq += 1
                self._last_wander_mono = mono
                published = self._build_payload_locked()
        if published is not None:
            self._publish(published)
        return published

    @contextlib.contextmanager
    def scoped(
        self,
        state: str,
        *,
        detail: str = "",
        emotion_hint: str | None = None,
        ttl_sec: float | None = None,
        clear_on_exit: bool = True,
        force: bool = True,
    ) -> Iterator[dict[str, Any]]:
        """例外発生時でもステートが永久スタックしないスコープ管理コンテキストマネージャ。"""
        snap = self.set_state(
            state,
            detail=detail,
            emotion_hint=emotion_hint,
            ttl_sec=ttl_sec,
            force=force,
        )
        try:
            yield snap
        finally:
            if clear_on_exit:
                self.clear_state(expected_state=state)
