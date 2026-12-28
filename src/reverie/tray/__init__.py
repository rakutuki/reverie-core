"""Reverie システムトレイ常駐パッケージ（stdlib ctypes のみ）。"""

from __future__ import annotations

from .win32_tray import (
    DEFAULT_HOTKEYS,
    MENU_COMMANDS,
    Win32TraySupervisor,
    get_current_process_gui_handles,
    is_windows,
)

__all__ = [
    "DEFAULT_HOTKEYS",
    "MENU_COMMANDS",
    "Win32TraySupervisor",
    "get_current_process_gui_handles",
    "is_windows",
]
