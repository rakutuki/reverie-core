"""Win32 フォアグラウンド窓・アイドル時間・操作リズムの超軽量プローブ。"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, replace
from typing import Any, Protocol

import psutil

_MONITOR_DEFAULTTONEAREST = 2
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    ]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]


@dataclass(frozen=True)
class WindowSnapshot:
    """フォアグラウンドウィンドウと入力アイドル状態のスナップショット。"""

    hwnd: int
    pid: int
    foreground_exe: str
    foreground_title: str
    idle_sec: float
    is_fullscreen_or_busy: bool
    captured_at: float
    typing_velocity: float = 0.0
    stuck_pause_detected: bool = False


class IInputAssistPlugin(Protocol):
    """許可されたアプリ上で操作リズムを受け取る拡張プラグインの契約。"""

    allowed_apps: tuple[str, ...]

    def on_input_rhythm(
        self, snapshot: WindowSnapshot, metrics: dict[str, Any]
    ) -> dict[str, Any] | None: ...


class InputHabitTracker:
    """入力バーストの連続性と「詰まり小休止」を軽量統計で追跡する。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._plugins: list[IInputAssistPlugin] = []
        self._last_hwnd: int | None = None
        self._last_exe: str = ""
        self._active_burst_count: int = 0
        self._peak_burst_count: int = 0
        self._total_samples: int = 0
        self._active_samples: int = 0
        self._stuck_pause_count: int = 0
        self._typing_velocity: float = 0.0
        self._last_stuck_pause: bool = False

    def register_plugin(self, plugin: IInputAssistPlugin) -> None:
        """操作リズム補助プラグインを登録する。"""
        with self._lock:
            self._plugins.append(plugin)

    def update(
        self,
        snapshot: WindowSnapshot,
        observation_mode: str = "metadata_only",
    ) -> tuple[float, bool, list[dict[str, Any]]]:
        """スナップショットから入力速度・詰まり検知を更新し、許可時のみプラグインを呼ぶ。"""
        with self._lock:
            self._total_samples += 1
            same_window = (
                self._last_hwnd == snapshot.hwnd
                and self._last_exe == snapshot.foreground_exe.lower()
            )
            if not same_window:
                self._active_burst_count = 0
                self._typing_velocity = 0.0
                self._last_hwnd = snapshot.hwnd
                self._last_exe = snapshot.foreground_exe.lower()

            stuck_pause = False
            if snapshot.idle_sec < 2.0:
                self._active_samples += 1
                self._active_burst_count += 1
                if self._active_burst_count > self._peak_burst_count:
                    self._peak_burst_count = self._active_burst_count
                instant_velocity = min(1.0, self._active_burst_count / 5.0)
                self._typing_velocity = round(
                    self._typing_velocity * 0.5 + instant_velocity * 0.5, 4
                )
            else:
                if (
                    same_window
                    and self._active_burst_count >= 2
                    and 4.0 <= snapshot.idle_sec <= 45.0
                ):
                    stuck_pause = True
                    self._stuck_pause_count += 1
                if snapshot.idle_sec > 45.0 or not same_window:
                    self._active_burst_count = 0
                self._typing_velocity = round(self._typing_velocity * 0.6, 4)

            self._last_stuck_pause = stuck_pause
            velocity = self._typing_velocity
            metrics = self.get_metrics()
            plugins = list(self._plugins)

        outputs: list[dict[str, Any]] = []
        if observation_mode == "input_habit_and_assist" and plugins:
            exe_lower = snapshot.foreground_exe.lower()
            enriched = replace(
                snapshot,
                typing_velocity=velocity,
                stuck_pause_detected=stuck_pause,
            )
            for plugin in plugins:
                allowed = {app.lower() for app in plugin.allowed_apps}
                if exe_lower in allowed:
                    try:
                        res = plugin.on_input_rhythm(enriched, metrics)
                    except Exception:
                        res = None
                    if isinstance(res, dict):
                        outputs.append(res)

        return velocity, stuck_pause, outputs

    def get_metrics(self) -> dict[str, Any]:
        """現在の入力習慣・操作リズム統計を返す。"""
        with self._lock:
            return {
                "total_samples": self._total_samples,
                "active_samples": self._active_samples,
                "active_burst_count": self._active_burst_count,
                "peak_burst_count": self._peak_burst_count,
                "typing_velocity": self._typing_velocity,
                "stuck_pause_count": self._stuck_pause_count,
                "last_stuck_pause": self._last_stuck_pause,
                "plugin_count": len(self._plugins),
            }


def _configure_win32() -> tuple[Any, Any, Any] | None:
    """Windows 64-bit 安全な argtypes/restype 付きで user32/kernel32/shell32 を初期化する。"""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = getattr(ctypes.windll, "shell32", None)

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND

        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int

        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
        user32.GetLastInputInfo.restype = wintypes.BOOL

        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL

        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HANDLE

        user32.GetMonitorInfoW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(MONITORINFO),
        ]
        user32.GetMonitorInfoW.restype = wintypes.BOOL

        kernel32.GetTickCount64.argtypes = []
        kernel32.GetTickCount64.restype = ctypes.c_uint64

        kernel32.GetTickCount.argtypes = []
        kernel32.GetTickCount.restype = wintypes.DWORD

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = ctypes.c_void_p

        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = wintypes.BOOL

        if shell32 is not None and hasattr(shell32, "SHQueryUserNotificationState"):
            shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]
            shell32.SHQueryUserNotificationState.restype = ctypes.c_long

        return user32, kernel32, shell32
    except Exception:
        return None


def _empty_snapshot() -> WindowSnapshot:
    return WindowSnapshot(
        hwnd=0,
        pid=0,
        foreground_exe="",
        foreground_title="",
        idle_sec=0.0,
        is_fullscreen_or_busy=False,
        captured_at=time.time(),
        typing_velocity=0.0,
        stuck_pause_detected=False,
    )


class Win32Probe:
    """Win32 前面窓キャッシュと操作リズム追跡を提供する常駐プローブ。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._win32 = _configure_win32()
        self._cached_snapshot: WindowSnapshot = _empty_snapshot()
        self._synthetic_snapshot: WindowSnapshot | None = None
        self._pid_name_cache: dict[int, str] = {}
        self.habit_tracker = InputHabitTracker()
        self.last_plugin_outputs: list[dict[str, Any]] = []

    def _resolve_exe_name(self, pid: int) -> str:
        if pid <= 0:
            return ""
        with self._lock:
            cached = self._pid_name_cache.get(pid)
        if cached is not None:
            return cached
        name = ""
        try:
            name = psutil.Process(pid).name()
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess, OSError):
            name = ""
        if name:
            with self._lock:
                if len(self._pid_name_cache) > 512:
                    self._pid_name_cache.clear()
                self._pid_name_cache[pid] = name
        return name

    def _get_idle_sec(self) -> float:
        if self._win32 is None:
            return 0.0
        user32, kernel32, _ = self._win32
        try:
            lii = LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
            if not user32.GetLastInputInfo(ctypes.byref(lii)):
                return 0.0
            tick = kernel32.GetTickCount()
            elapsed_ms = (int(tick) - int(lii.dwTime)) & 0xFFFFFFFF
            return max(0.0, elapsed_ms / 1000.0)
        except Exception:
            return 0.0

    def _is_fullscreen_or_busy(self, hwnd: int) -> bool:
        if self._win32 is None or not hwnd:
            return False
        user32, _, shell32 = self._win32
        try:
            if shell32 is not None and hasattr(shell32, "SHQueryUserNotificationState"):
                state = ctypes.c_int(0)
                if shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0:
                    # 2: QUNS_BUSY, 3: QUNS_RUNNING_D3D_FULL_SCREEN, 4: QUNS_PRESENTATION_MODE
                    if state.value in (2, 3, 4):
                        return True
        except Exception:
            pass

        try:
            win_rect = RECT()
            if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(win_rect)):
                return False
            hmon = user32.MonitorFromWindow(wintypes.HWND(hwnd), _MONITOR_DEFAULTTONEAREST)
            if not hmon:
                return False
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                return False
            mr = mi.rcMonitor
            return (
                win_rect.left <= mr.left
                and win_rect.top <= mr.top
                and win_rect.right >= mr.right
                and win_rect.bottom >= mr.bottom
            )
        except Exception:
            return False

    def query_live_window_lightweight(self) -> WindowSnapshot:
        """インプロセス Win32 API で前面窓を即時取得する（HTTP 往復なし）。"""
        with self._lock:
            synthetic = self._synthetic_snapshot
        if synthetic is not None:
            return synthetic

        now = time.time()
        if self._win32 is None:
            return _empty_snapshot()

        user32, _, _ = self._win32
        try:
            hwnd_raw = user32.GetForegroundWindow()
            hwnd = int(hwnd_raw) if hwnd_raw else 0
            if not hwnd:
                return WindowSnapshot(
                    hwnd=0,
                    pid=0,
                    foreground_exe="",
                    foreground_title="",
                    idle_sec=self._get_idle_sec(),
                    is_fullscreen_or_busy=False,
                    captured_at=now,
                )

            title_len = int(user32.GetWindowTextLengthW(wintypes.HWND(hwnd)))
            title = ""
            if title_len > 0:
                buf = ctypes.create_unicode_buffer(title_len + 1)
                copied = user32.GetWindowTextW(wintypes.HWND(hwnd), buf, title_len + 1)
                if copied > 0:
                    title = buf.value

            pid_dword = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid_dword))
            pid = int(pid_dword.value)
            exe = self._resolve_exe_name(pid)
            idle_sec = self._get_idle_sec()
            busy = self._is_fullscreen_or_busy(hwnd)

            return WindowSnapshot(
                hwnd=hwnd,
                pid=pid,
                foreground_exe=exe,
                foreground_title=title,
                idle_sec=idle_sec,
                is_fullscreen_or_busy=busy,
                captured_at=now,
            )
        except Exception:
            return _empty_snapshot()

    def sample(self, observation_mode: str = "metadata_only") -> WindowSnapshot:
        """現在の前面窓をサンプリングし、入力習慣・プラグイン・キャッシュを更新する。"""
        base = self.query_live_window_lightweight()
        velocity, stuck_pause, plugin_outputs = self.habit_tracker.update(
            base, observation_mode=observation_mode
        )
        snap = replace(
            base,
            typing_velocity=velocity,
            stuck_pause_detected=stuck_pause,
        )
        with self._lock:
            self._cached_snapshot = snap
            self.last_plugin_outputs = plugin_outputs
        return snap

    def get_cached_window_snapshot(self) -> WindowSnapshot:
        """メモリ上の最新フォアグラウンド窓キャッシュを O(1) で返す。"""
        with self._lock:
            return self._cached_snapshot

    def set_synthetic_snapshot(self, snapshot: WindowSnapshot) -> None:
        """テスト・シミュレーション用に合成スナップショットを注入する。"""
        with self._lock:
            self._synthetic_snapshot = snapshot
            self._cached_snapshot = snapshot

    def clear_synthetic_snapshot(self) -> None:
        """合成スナップショットの注入を解除する。"""
        with self._lock:
            self._synthetic_snapshot = None


__all__ = [
    "IInputAssistPlugin",
    "InputHabitTracker",
    "LASTINPUTINFO",
    "MONITORINFO",
    "RECT",
    "Win32Probe",
    "WindowSnapshot",
]
