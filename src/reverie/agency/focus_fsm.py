"""ユーザーの集中・ゲーム没入・小休止・離席状態を判定する有限状態機械（FSM）。"""

from __future__ import annotations

import threading
import time

from reverie.senses.win32_probe import WindowSnapshot

PRIVACY_SHIELD = "PRIVACY_SHIELD"
IMMERSIVE_LOCK = "IMMERSIVE_LOCK"
DEEP_FLOW = "DEEP_FLOW"
MICRO_PAUSE = "MICRO_PAUSE"
IDLE_REVERIE = "IDLE_REVERIE"

_IMMERSIVE_PATTERNS: tuple[str, ...] = (
    "godot",
    "eldenring",
    "ffxiv",
    "valorant",
    "genshin",
    "cyberpunk",
    "game",
    "unreal",
    "unity",
    "muvluv",
    "steamapps",
)


class UserFocusFSM:
    """前面窓スナップショットとプライバシー保護状態からユーザー集中状態を遷移させる FSM。"""

    def __init__(self, initial_state: str = MICRO_PAUSE) -> None:
        self._lock = threading.RLock()
        self._current_state: str = initial_state
        self._previous_state: str | None = None
        self._state_entered_at: float = time.time()

    @property
    def current_state(self) -> str:
        """現在の集中状態を返す。"""
        with self._lock:
            return self._current_state

    @property
    def previous_state(self) -> str | None:
        """直前の集中状態を返す。"""
        with self._lock:
            return self._previous_state

    @property
    def state_entered_at(self) -> float:
        """現在の状態へ遷移した UNIX タイムスタンプを返す。"""
        with self._lock:
            return self._state_entered_at

    def evaluate(
        self,
        snapshot: WindowSnapshot,
        privacy_blocked: bool,
        idle_reverie_sec: float = 300.0,
    ) -> str:
        """スナップショットから次の集中状態を判定し、変化があれば遷移を記録して返す。"""
        if privacy_blocked:
            next_state = PRIVACY_SHIELD
        elif snapshot.idle_sec >= idle_reverie_sec:
            next_state = IDLE_REVERIE
        elif snapshot.is_fullscreen_or_busy or _is_immersive_exe(snapshot.foreground_exe):
            next_state = IMMERSIVE_LOCK
        elif snapshot.idle_sec < 4.0 and (
            snapshot.typing_velocity > 0.0 or not snapshot.stuck_pause_detected
        ):
            next_state = DEEP_FLOW
        else:
            next_state = MICRO_PAUSE

        with self._lock:
            if next_state != self._current_state:
                self._previous_state = self._current_state
                self._current_state = next_state
                self._state_entered_at = time.time()
            return self._current_state


def _is_immersive_exe(exe_name: str) -> bool:
    exe_lower = (exe_name or "").lower()
    if not exe_lower:
        return False
    return any(pattern in exe_lower for pattern in _IMMERSIVE_PATTERNS)


__all__ = [
    "DEEP_FLOW",
    "IDLE_REVERIE",
    "IMMERSIVE_LOCK",
    "MICRO_PAUSE",
    "PRIVACY_SHIELD",
    "UserFocusFSM",
]
