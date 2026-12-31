"""Win32 システムトレイ常駐スーパーバイザ（stdlib ctypes のみ、追加依存ゼロ）。

- 通知領域アイコン / 右クリックメニュー / グローバルホットキーを 1 本の
  メッセージループスレッドで運用する。
- ``headless_dry_run``      : Win32 リソースを一切作らず、ホットキー登録結果のみ記録する。
- ``offscreen_window_only`` : 非表示ウィンドウ + メモリ上アイコン + テストメニューのみ生成し、
                              ``Shell_NotifyIconW(NIM_ADD)`` / ``RegisterHotKey`` は呼ばない
                              （GDI / USER ハンドルのリークなしを検証するためのモード）。
- 通常モード               : トレイアイコン追加 + ホットキー登録 + コンテキストメニュー。
  終了時は ``finally`` で全ハンドルを解放する。
"""

from __future__ import annotations

import copy
import ctypes
import sys
import threading
import time
import uuid
import webbrowser
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable

from reverie.gui import launch_avatar_window, spawn_native_gui
from reverie.ui_i18n import load_ui_prefs, normalize_lang, save_ui_prefs, t

__all__ = [
    "DEFAULT_HOTKEYS",
    "MENU_COMMANDS",
    "Win32TraySupervisor",
    "get_current_process_gui_handles",
    "is_windows",
]

_IS_WINDOWS = sys.platform == "win32"


def is_windows() -> bool:
    """Windows 上で実行しているか。"""
    return _IS_WINDOWS


# ---------------------------------------------------------------------------
# 64-bit 安全な基本型
# ---------------------------------------------------------------------------
LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t
UINT_PTR = ctypes.c_size_t

if _IS_WINDOWS:
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)
else:  # pragma: no cover - 非 Windows ではシグネチャ定義のみ
    WNDPROC = ctypes.CFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", wintypes.DWORD),
        ("pt", POINT),
        ("lPrivate", wintypes.DWORD),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


# ---------------------------------------------------------------------------
# Win32 定数
# ---------------------------------------------------------------------------
WM_NULL = 0x0000
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_HOTKEY = 0x0312
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_TRAY_CALLBACK = 0x8001  # WM_APP + 1

WS_POPUP = 0x80000000
WS_EX_TOOLWINDOW = 0x00000080

NIM_ADD = 0x0
NIM_MODIFY = 0x1
NIM_DELETE = 0x2
NIF_MESSAGE = 0x1
NIF_ICON = 0x2
NIF_TIP = 0x4

MF_STRING = 0x0
MF_CHECKED = 0x8
MF_GRAYED = 0x1
MF_SEPARATOR = 0x800
TPM_RIGHTBUTTON = 0x2
TPM_RETURNCMD = 0x100

BI_RGB = 0
DIB_RGB_COLORS = 0
GR_GDIOBJECTS = 0
GR_USEROBJECTS = 1

ERROR_HOTKEY_ALREADY_REGISTERED = 1409

_MOD_FLAGS = 0x0001 | 0x0004 | 0x4000  # MOD_ALT | MOD_SHIFT | MOD_NOREPEAT
_TRAY_UID = 1
_TRAY_TIP = "Reverie"
_ICON_SIZE = 16

# ---------------------------------------------------------------------------
# 公開定数
# ---------------------------------------------------------------------------
DEFAULT_HOTKEYS: dict[str, dict[str, Any]] = {
    "quick_chat": {"id": 101, "label": "Alt+Shift+R", "modifiers": _MOD_FLAGS, "vk": 0x52, "enabled": True},
    "screen_ask": {"id": 102, "label": "Alt+Shift+Q", "modifiers": _MOD_FLAGS, "vk": 0x51, "enabled": True},
    "barge_in": {"id": 103, "label": "Alt+Shift+X", "modifiers": _MOD_FLAGS, "vk": 0x58, "enabled": True},
    "open_avatar": {"id": 104, "label": "Alt+Shift+A", "modifiers": _MOD_FLAGS, "vk": 0x41, "enabled": True},
    "toggle_overlay_lock": {"id": 105, "label": "Alt+Shift+L", "modifiers": _MOD_FLAGS, "vk": 0x4C, "enabled": True},
    "clipboard_assist": {"id": 106, "label": "Alt+Shift+C", "modifiers": _MOD_FLAGS, "vk": 0x43, "enabled": True},
}

MENU_COMMANDS: list[tuple[int, str, str]] = [
    (1001, "open_hud", "Open Ambient HUD (/hud)"),
    (1002, "open_avatar", "Open Avatar Stage (/avatar)"),
    (1003, "presence_adaptive", "Presence: Adaptive"),
    (1004, "presence_companion", "Presence: Companion Chat"),
    (1005, "presence_silent", "Presence: Strict Silence"),
    (1006, "screen_ask", "Screen Ask (stream_tts)"),
    (1007, "barge_in", "Barge-In Stop TTS"),
    (1008, "sleep_consolidate", "Trigger Sleep Consolidation"),
    (1009, "revoke_unlocks", "Revoke Privacy Unlocks"),
    (1010, "exit", "Exit Reverie"),
]

_PRESENCE_MODES: dict[str, str] = {
    "presence_adaptive": "adaptive_learned",
    "presence_companion": "companion_chat",
    "presence_silent": "strict_silence",
    "presence_rom": "silent_observer_rom",
    "presence_murmur": "murmur_observer",
}

# メニュー内の区切り線を挿入する直前のコマンドキー
_SEPARATOR_AFTER = {"open_avatar", "presence_silent", "revoke_unlocks"}

_DEFAULT_BASE_URL = "http://127.0.0.1:18090"


# ---------------------------------------------------------------------------
# Win32 API バインディング（argtypes / restype を全関数で明示）
# ---------------------------------------------------------------------------
class _Api:
    """user32 / shell32 / kernel32 / gdi32 のバインド済みハンドル集合。"""

    def __init__(self) -> None:
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._bind()

    def _bind(self) -> None:
        u, s, k, g = self.user32, self.shell32, self.kernel32, self.gdi32

        u.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        u.RegisterClassExW.restype = wintypes.ATOM
        u.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        u.UnregisterClassW.restype = wintypes.BOOL
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        u.CreateWindowExW.restype = wintypes.HWND
        u.DestroyWindow.argtypes = [wintypes.HWND]
        u.DestroyWindow.restype = wintypes.BOOL
        u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
        u.DefWindowProcW.restype = LRESULT
        u.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u.GetMessageW.restype = wintypes.BOOL
        u.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        u.TranslateMessage.restype = wintypes.BOOL
        u.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        u.DispatchMessageW.restype = LRESULT
        u.PostQuitMessage.argtypes = [ctypes.c_int]
        u.PostQuitMessage.restype = None
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
        u.PostMessageW.restype = wintypes.BOOL
        u.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        u.RegisterHotKey.restype = wintypes.BOOL
        u.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        u.UnregisterHotKey.restype = wintypes.BOOL
        u.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        u.RegisterWindowMessageW.restype = wintypes.UINT
        u.CreatePopupMenu.argtypes = []
        u.CreatePopupMenu.restype = wintypes.HMENU
        u.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, UINT_PTR, wintypes.LPCWSTR]
        u.AppendMenuW.restype = wintypes.BOOL
        u.DestroyMenu.argtypes = [wintypes.HMENU]
        u.DestroyMenu.restype = wintypes.BOOL
        u.TrackPopupMenu.argtypes = [
            wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wintypes.HWND, wintypes.LPVOID,
        ]
        u.TrackPopupMenu.restype = wintypes.BOOL
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        u.GetCursorPos.restype = wintypes.BOOL
        u.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
        u.CreateIconIndirect.restype = wintypes.HICON
        u.DestroyIcon.argtypes = [wintypes.HICON]
        u.DestroyIcon.restype = wintypes.BOOL
        u.GetGuiResources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        u.GetGuiResources.restype = wintypes.DWORD

        s.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        s.Shell_NotifyIconW.restype = wintypes.BOOL

        k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k.GetModuleHandleW.restype = wintypes.HMODULE
        k.GetCurrentProcess.argtypes = []
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.GetCurrentThreadId.argtypes = []
        k.GetCurrentThreadId.restype = wintypes.DWORD

        g.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.UINT, wintypes.LPCVOID]
        g.CreateBitmap.restype = wintypes.HBITMAP
        g.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.POINTER(BITMAPINFOHEADER), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        g.CreateDIBSection.restype = wintypes.HBITMAP
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.DeleteObject.restype = wintypes.BOOL


_api_lock = threading.Lock()
_api_singleton: _Api | None = None


def _get_api() -> _Api:
    global _api_singleton
    if not _IS_WINDOWS:
        raise OSError("Win32 API is only available on Windows")
    with _api_lock:
        if _api_singleton is None:
            _api_singleton = _Api()
        return _api_singleton


def get_current_process_gui_handles() -> tuple[int, int]:
    """現在プロセスの ``(GDI オブジェクト数, USER オブジェクト数)`` を返す。非 Windows は ``(0, 0)``。"""
    if not _IS_WINDOWS:
        return (0, 0)
    try:
        api = _get_api()
        proc = api.kernel32.GetCurrentProcess()
        gdi = int(api.user32.GetGuiResources(proc, GR_GDIOBJECTS))
        user = int(api.user32.GetGuiResources(proc, GR_USEROBJECTS))
        return (gdi, user)
    except Exception:
        return (0, 0)


def _create_memory_icon(api: _Api) -> int | None:
    """16x16 のメモリ上アイコンを生成する。一時ビットマップは必ず ``DeleteObject`` で解放する。"""
    size = _ICON_SIZE
    header = BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    header.biWidth = size
    header.biHeight = -size  # top-down
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = BI_RGB

    bits = ctypes.c_void_p()
    hbm_color = api.gdi32.CreateDIBSection(None, ctypes.byref(header), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
    if not hbm_color or not bits.value:
        if hbm_color:
            api.gdi32.DeleteObject(hbm_color)
        return None

    # 円形ピクセルデータ (BGRA)
    pixels = bytearray(size * size * 4)
    center = (size - 1) / 2.0
    for y in range(size):
        for x in range(size):
            dist2 = (x - center) ** 2 + (y - center) ** 2
            off = (y * size + x) * 4
            if dist2 <= 2.0 ** 2:
                pixels[off:off + 4] = bytes((0xFF, 0xFF, 0xFF, 0xFF))
            elif dist2 <= 7.2 ** 2:
                pixels[off:off + 4] = bytes((0xAA, 0xB2, 0x20, 0xFF))
    ctypes.memmove(bits.value, bytes(pixels), len(pixels))

    mask_bytes = (ctypes.c_ubyte * (size * 2))()  # 1bpp / 16px = 2 bytes per row, all zero
    hbm_mask = api.gdi32.CreateBitmap(size, size, 1, 1, ctypes.cast(mask_bytes, ctypes.c_void_p))
    if not hbm_mask:
        api.gdi32.DeleteObject(hbm_color)
        return None

    info = ICONINFO()
    info.fIcon = True
    info.xHotspot = 0
    info.yHotspot = 0
    info.hbmMask = hbm_mask
    info.hbmColor = hbm_color
    try:
        hicon = api.user32.CreateIconIndirect(ctypes.byref(info))
    finally:
        api.gdi32.DeleteObject(hbm_mask)
        api.gdi32.DeleteObject(hbm_color)
    return int(hicon) if hicon else None


# ---------------------------------------------------------------------------
# Supervisor
# ---------------------------------------------------------------------------
class Win32TraySupervisor:
    """トレイアイコン / メニュー / グローバルホットキーのライフサイクル管理。"""

    def __init__(
        self,
        daemon: Any,
        *,
        enable_hotkeys: bool = True,
        hotkeys_config: dict[str, Any] | None = None,
        headless_dry_run: bool = False,
        offscreen_window_only: bool = False,
        simulated_hotkey_conflicts: set[str] | None = None,
        open_url_cb: Any = None,
        open_gui_cb: Any = None,
        on_exit_cb: Any = None,
        play_audio_default: bool = False,
        enable_native_gui_menu: bool = False,
    ) -> None:
        self.daemon = daemon
        self.enable_hotkeys = bool(enable_hotkeys)
        self.headless_dry_run = bool(headless_dry_run)
        self.offscreen_window_only = bool(offscreen_window_only)
        self.simulated_hotkey_conflicts: set[str] = set(simulated_hotkey_conflicts or ())
        self.open_url_cb = open_url_cb
        self.open_gui_cb = open_gui_cb
        self.on_exit_cb = on_exit_cb
        self.play_audio_default = bool(play_audio_default)
        self.enable_native_gui_menu = bool(enable_native_gui_menu)

        self.hotkeys: dict[str, dict[str, Any]] = copy.deepcopy(DEFAULT_HOTKEYS)
        for name, override in (hotkeys_config or {}).items():
            if name not in self.hotkeys:
                continue
            if isinstance(override, dict):
                for key in ("label", "modifiers", "vk", "enabled"):
                    if key in override:
                        self.hotkeys[name][key] = override[key]
            elif isinstance(override, bool):
                self.hotkeys[name]["enabled"] = override

        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._done = threading.Event()
        self._done.set()
        self._stop_requested = threading.Event()
        self._exit_requested = False
        self._running = False
        self._stopping = False

        self._hwnd: int | None = None
        self._hicon: int | None = None
        self._icon_added = False
        self._wndproc_ref: Any = None
        self._taskbar_created_msg = 0
        self._cmd_by_id = {cid: key for cid, key, _ in MENU_COMMANDS}
        self._cmd_by_id[1000] = "open_gui"
        self._cmd_by_id[1011] = "toggle_lang"
        self._cmd_by_id[1012] = "presence_rom"
        self._cmd_by_id[1013] = "presence_murmur"
        self._cmd_by_id[1014] = "toggle_overlay"
        self._cmd_by_id[1015] = "toggle_overlay_lock"
        self._hotkey_by_id = {int(cfg["id"]): name for name, cfg in self.hotkeys.items()}
        self._last_presence: str | None = None
        self._ui_lang: str = load_ui_prefs(self._runtime_dir()).get("lang", "ja")

        self.registered_hotkeys: list[str] = []
        self.skipped_hotkeys: list[dict[str, Any]] = []
        self.opened_urls: list[str] = []
        self.menu_probe_ok = False
        self.last_error: str | None = None
        self.gui_baseline: tuple[int, int] = (0, 0)
        self.gui_after_stop: tuple[int, int] | None = None
        self.started_at: float | None = None

    # ------------------------------------------------------------------
    # 内部ユーティリティ
    # ------------------------------------------------------------------
    @property
    def mode(self) -> str:
        if self.headless_dry_run:
            return "headless_dry_run"
        if self.offscreen_window_only:
            return "offscreen_window_only"
        return "win32"

    @property
    def base_url(self) -> str:
        url = getattr(self.daemon, "base_url", None)
        if callable(url):
            try:
                url = url()
            except Exception:
                url = None
        return str(url or _DEFAULT_BASE_URL).rstrip("/")

    def _publish(self, topic: str, payload: dict[str, Any] | None = None) -> bool:
        bus = getattr(self.daemon, "event_bus", None)
        if bus is None:
            return False
        data = dict(payload or {})
        try:
            bus.publish(topic, data)
            return True
        except TypeError:
            try:
                bus.publish({"type": topic, **data})
                return True
            except Exception:
                return False
        except Exception:
            return False

    def _runtime_dir(self) -> Path | None:
        cfg = getattr(self.daemon, "config", None)
        rt = getattr(cfg, "runtime_dir", None) if cfg is not None else None
        return Path(rt) if rt is not None else None

    def _get_lang(self) -> str:
        try:
            self._ui_lang = normalize_lang(load_ui_prefs(self._runtime_dir()).get("lang"))
        except Exception:
            pass
        return self._ui_lang

    def _daemon_host_port(self) -> tuple[str, int]:
        host = str(getattr(self.daemon, "_bound_host", "127.0.0.1") or "127.0.0.1")
        port = int(getattr(self.daemon, "bound_port", 18090) or 18090)
        return host, port

    def _open_url(self, url: str, *, prefer_app_window: bool = False) -> dict[str, Any]:
        self.opened_urls.append(url)
        del self.opened_urls[:-32]
        if self.open_url_cb is not None:
            self.open_url_cb(url)
        elif not self.headless_dry_run:
            if prefer_app_window:
                launch_avatar_window(url)
            else:
                webbrowser.open(url)
        return {"ok": True, "url": url}

    def _current_presence_mode(self) -> str | None:
        policy = getattr(self.daemon, "policy", None)
        if policy is not None:
            for reader in (
                lambda: policy.get("presence_mode"),
                lambda: getattr(policy, "presence_mode"),
                lambda: policy.snapshot().get("presence_mode"),
            ):
                try:
                    value = reader()
                except Exception:
                    continue
                if isinstance(value, str) and value:
                    return value
        return self._last_presence

    # ------------------------------------------------------------------
    # メニュー仕様
    # ------------------------------------------------------------------
    def build_menu_spec(self) -> list[dict[str, Any]]:
        """右クリックメニュー仕様（区切り線含む順序付きリスト）を返す。"""
        current = self._current_presence_mode()
        if not self.enable_native_gui_menu:
            spec: list[dict[str, Any]] = []
            for cmd_id, key, label in MENU_COMMANDS:
                checked = key in _PRESENCE_MODES and _PRESENCE_MODES[key] == current
                spec.append(
                    {"type": "item", "id": cmd_id, "key": key, "label": label, "checked": checked, "enabled": True}
                )
                if key in _SEPARATOR_AFTER:
                    spec.append({"type": "separator"})
            return spec

        lang = self._get_lang()
        overlay_locked = False
        get_ov = getattr(self.daemon, "get_overlay_status", None)
        if callable(get_ov):
            try:
                ov_st = get_ov()
                overlay_locked = bool((ov_st.get("config") or {}).get("locked", False))
            except Exception:
                overlay_locked = False
        native_items: list[tuple[int, str, str]] = [
            (1000, "open_gui", t("tray_open_gui", lang)),
            (1014, "toggle_overlay", t("tray_toggle_overlay", lang)),
            (1015, "toggle_overlay_lock", t("tray_toggle_overlay_lock", lang)),
            (1002, "open_avatar", t("tray_open_avatar", lang)),
            (1001, "open_hud", t("tray_open_hud", lang)),
            (1003, "presence_adaptive", t("tray_presence_adaptive", lang)),
            (1004, "presence_companion", t("tray_presence_companion", lang)),
            (1005, "presence_silent", t("tray_presence_silent", lang)),
            (1012, "presence_rom", t("tray_presence_rom", lang)),
            (1013, "presence_murmur", t("tray_presence_murmur", lang)),
            (1006, "screen_ask", t("tray_screen_ask", lang)),
            (1007, "barge_in", t("tray_barge_in", lang)),
            (1008, "sleep_consolidate", t("tray_sleep_consolidate", lang)),
            (1009, "revoke_unlocks", t("tray_revoke_unlocks", lang)),
            (1011, "toggle_lang", t("tray_lang_toggle", lang)),
            (1010, "exit", t("tray_exit", lang)),
        ]
        native_sep_after = {"open_hud", "presence_murmur", "revoke_unlocks", "toggle_lang"}
        spec = []
        for cmd_id, key, label in native_items:
            checked = (key in _PRESENCE_MODES and _PRESENCE_MODES[key] == current) or (
                key == "toggle_overlay_lock" and overlay_locked
            )
            spec.append(
                {"type": "item", "id": cmd_id, "key": key, "label": label, "checked": checked, "enabled": True}
            )
            if key in native_sep_after:
                spec.append({"type": "separator"})
        return spec

    # ------------------------------------------------------------------
    # コマンド / ホットキー ディスパッチ
    # ------------------------------------------------------------------
    def dispatch_command(self, cmd_key: str) -> dict[str, Any]:
        """メニュー／ホットキーから呼ばれる単一ディスパッチ口。例外は ``ok=False`` に変換する。"""
        result: dict[str, Any] = {"ok": False, "command": cmd_key}
        try:
            d = self.daemon
            if cmd_key == "open_gui":
                if self.open_gui_cb is not None:
                    self.open_gui_cb()
                    result.update({"ok": True, "spawned": True})
                elif not self.headless_dry_run:
                    h, p = self._daemon_host_port()
                    spawned = spawn_native_gui(host=h, port=p, runtime_dir=self._runtime_dir())
                    result.update({"ok": bool(spawned), "spawned": bool(spawned)})
                else:
                    result.update({"ok": True, "spawned": False})
            elif cmd_key == "open_hud":
                result.update(self._open_url(f"{self.base_url}/hud"))
            elif cmd_key == "open_avatar":
                result.update(
                    self._open_url(f"{self.base_url}/avatar", prefer_app_window=self.enable_native_gui_menu)
                )
            elif cmd_key in ("toggle_overlay", "toggle_overlay_lock"):
                action = "toggle" if cmd_key == "toggle_overlay" else "toggle_lock"
                handler = getattr(d, "handle_overlay_action", None)
                if callable(handler):
                    res = handler(action, spawn_process=not self.headless_dry_run)
                    result.update({"ok": True, "result": res})
                else:
                    result["error"] = "overlay_unsupported"
            elif cmd_key == "toggle_lang":
                cur_lang = self._get_lang()
                nxt_lang = "en" if cur_lang == "ja" else "ja"
                saved_prefs = save_ui_prefs(self._runtime_dir(), {"lang": nxt_lang})
                self._ui_lang = nxt_lang
                self._publish("ui_prefs_updated", {**saved_prefs, "source": "tray"})
                if self._icon_added and self._hwnd and self._hicon and _IS_WINDOWS:
                    try:
                        api = _get_api()
                        nid = self._notify_data(self._hwnd, self._hicon)
                        api.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
                    except Exception:
                        pass
                result.update({"ok": True, "lang": nxt_lang})
            elif cmd_key in _PRESENCE_MODES:
                mode = _PRESENCE_MODES[cmd_key]
                d.policy.update({"presence_mode": mode})
                self._last_presence = mode
                self._publish("policy_change", {"presence_mode": mode, "source": "tray"})
                result.update({"ok": True, "presence_mode": mode})
            elif cmd_key == "screen_ask":
                handler_sa = getattr(d, "handle_screen_ask", None)
                if callable(handler_sa):
                    res = handler_sa(
                        {
                            "question": "今見ている画面を教えて",
                            "speak_tts": True,
                            "stream_tts": True,
                            "play_audio": self.play_audio_default,
                        }
                    )
                else:
                    res = d.screen_bridge.ask_screen(
                        question="今見ている画面を教えて",
                        speak_tts=True,
                        stream_tts=True,
                        play_audio=self.play_audio_default,
                    )
                result.update({"ok": True, "result": res})
            elif cmd_key == "clipboard_assist":
                handler_ca = getattr(d, "handle_clipboard_assist", None)
                if callable(handler_ca):
                    res = handler_ca(
                        {
                            "instruction": "",
                            "mode": "auto",
                            "play_audio": self.play_audio_default,
                            "source": "hotkey",
                        }
                    )
                    result.update({"ok": True, "result": res})
                else:
                    result["error"] = "clipboard_assist_unavailable"
            elif cmd_key == "barge_in":
                stopper = getattr(d, "stop_voice_speech", None)
                if callable(stopper):
                    res = stopper(reason="tray_barge_in")
                else:
                    res = d.voice_relay.stop_tts(reason="tray_barge_in")
                result.update({"ok": True, "result": res})
            elif cmd_key == "sleep_consolidate":
                res = d.sleep.run_sleep_cycle(glossary_curator=d.glossary)
                result.update({"ok": True, "result": res})
            elif cmd_key == "revoke_unlocks":
                res = d.privacy.revoke_unlock(None)
                self._publish("privacy_unlock_change", {"action": "revoke_all", "source": "tray"})
                result.update({"ok": True, "result": res})
            elif cmd_key == "exit":
                self._exit_requested = True
                if self.on_exit_cb is not None:
                    try:
                        self.on_exit_cb()
                    except Exception as exc:  # 終了処理は止めない
                        result["on_exit_error"] = repr(exc)
                self.stop()
                result["ok"] = True
            else:
                result["error"] = "unknown_command"
        except Exception as exc:
            result["ok"] = False
            result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    def dispatch_hotkey(self, hotkey_name: str) -> dict[str, Any]:
        """ホットキー名に対応する動作を実行する。"""
        if hotkey_name == "quick_chat":
            self._publish("tray_quick_chat", {"source": "hotkey"})
            res = self.dispatch_command("open_hud")
            res["hotkey"] = hotkey_name
            return res
        if hotkey_name == "toggle_overlay_lock":
            res = self.dispatch_command("toggle_overlay_lock")
            res["hotkey"] = hotkey_name
            return res
        if hotkey_name == "open_avatar":
            if (
                self.enable_native_gui_menu
                and self.open_url_cb is None
                and callable(getattr(self.daemon, "handle_overlay_action", None))
            ):
                res = self.dispatch_command("toggle_overlay")
            else:
                res = self.dispatch_command("open_avatar")
            res["hotkey"] = hotkey_name
            return res
        if hotkey_name in ("screen_ask", "barge_in", "clipboard_assist"):
            res = self.dispatch_command(hotkey_name)
            res["hotkey"] = hotkey_name
            return res
        return {"ok": False, "hotkey": hotkey_name, "error": "unknown_hotkey"}

    def _dispatch_async(self, fn: Callable[..., Any], *args: Any) -> None:
        """ブロッキングし得る処理（ネットワーク等）でメッセージループを止めないため別スレッドで実行。"""
        t = threading.Thread(target=fn, args=args, name="reverie-tray-dispatch", daemon=True)
        t.start()

    # ------------------------------------------------------------------
    # ホットキー計画（dry-run 用）
    # ------------------------------------------------------------------
    def _plan_hotkeys_dry(self) -> None:
        self.registered_hotkeys = []
        self.skipped_hotkeys = []
        if not self.enable_hotkeys:
            return
        for name, cfg in self.hotkeys.items():
            if not cfg.get("enabled", True):
                self.skipped_hotkeys.append({"name": name, "label": cfg["label"], "reason": "disabled"})
            elif name in self.simulated_hotkey_conflicts:
                self.skipped_hotkeys.append({"name": name, "label": cfg["label"], "reason": "simulated_conflict"})
            else:
                self.registered_hotkeys.append(name)

    # ------------------------------------------------------------------
    # ライフサイクル
    # ------------------------------------------------------------------
    def start(self) -> dict[str, Any]:
        with self._lock:
            if self._running:
                return self.get_status()
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("previous tray window thread is still shutting down")
            self._stop_requested.clear()
            self._exit_requested = False
            self._stopping = False
            self._done.clear()
            self._ready.clear()
            self.last_error = None
            self.gui_after_stop = None
            self.registered_hotkeys = []
            self.skipped_hotkeys = []
            self.menu_probe_ok = False
            self.started_at = time.time()

            if self.headless_dry_run:
                self._plan_hotkeys_dry()
                self._running = True
                return self.get_status()

            if not _IS_WINDOWS:
                self.last_error = "unsupported_platform"
                self._done.set()
                status = self.get_status()
                status["ok"] = False
                return status

            self.gui_baseline = get_current_process_gui_handles()
            self._thread = threading.Thread(target=self._window_thread_main, name="reverie-tray-win32", daemon=True)
            self._running = True
            self._thread.start()

        self._ready.wait(timeout=5.0)
        status = self.get_status()
        status["ok"] = self.last_error is None and self._hwnd is not None
        return status

    def stop(self, timeout_sec: float = 1.5) -> None:
        """冪等な停止。ウィンドウスレッドへ ``WM_CLOSE`` を送り、ループ終了と全ハンドル解放を待つ。"""
        with self._lock:
            if self._stopping:
                return
            self._stopping = True
            self._stop_requested.set()
            thread = self._thread
            hwnd = self._hwnd

        if self.headless_dry_run or thread is None:
            self._running = False
            self._done.set()
            return

        if hwnd and _IS_WINDOWS and thread.is_alive():
            try:
                _get_api().user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception as exc:
                self.last_error = f"post_close_failed: {exc!r}"

        if thread is not threading.current_thread():
            thread.join(timeout=max(0.0, float(timeout_sec)))
            if thread.is_alive():
                self.last_error = "stop_timeout"
            else:
                self.gui_after_stop = get_current_process_gui_handles()
        self._running = False

    def wait(self, timeout: float | None = None) -> bool:
        """停止（終了）まで待機する。停止済みなら ``True``、タイムアウトなら ``False``。"""
        return self._done.wait(timeout)

    def get_status(self) -> dict[str, Any]:
        gdi_now, user_now = get_current_process_gui_handles()
        delta: dict[str, int] | None = None
        if self.gui_after_stop is not None:
            delta = {
                "gdi": self.gui_after_stop[0] - self.gui_baseline[0],
                "user": self.gui_after_stop[1] - self.gui_baseline[1],
            }
        thread = self._thread
        return {
            "running": self._running and not self._done.is_set(),
            "mode": self.mode,
            "platform_windows": _IS_WINDOWS,
            "hwnd": self._hwnd,
            "thread_alive": bool(thread and thread.is_alive()),
            "icon_created": self._hicon is not None,
            "icon_added": self._icon_added,
            "menu_probe_ok": self.menu_probe_ok,
            "hotkeys_enabled": self.enable_hotkeys,
            "registered_hotkeys": list(self.registered_hotkeys),
            "skipped_hotkeys": [dict(x) for x in self.skipped_hotkeys],
            "exit_requested": self._exit_requested,
            "opened_urls": list(self.opened_urls),
            "gui_handles": {"gdi": gdi_now, "user": user_now},
            "gui_baseline": {"gdi": self.gui_baseline[0], "user": self.gui_baseline[1]},
            "gui_delta_after_stop": delta,
            "last_error": self.last_error,
            "started_at": self.started_at,
        }

    # ------------------------------------------------------------------
    # Win32 ウィンドウスレッド
    # ------------------------------------------------------------------
    def _notify_data(self, hwnd: int, hicon: int | None) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = _TRAY_UID
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY_CALLBACK
        nid.hIcon = hicon
        if self.enable_native_gui_menu:
            _h, port = self._daemon_host_port()
            tip = t("tray_tip", self._get_lang(), port=port)
            nid.szTip = tip[:127]
        else:
            nid.szTip = _TRAY_TIP
        return nid

    def _add_tray_icon(self, api: _Api) -> bool:
        if not self._hwnd or not self._hicon:
            return False
        nid = self._notify_data(self._hwnd, self._hicon)
        ok = bool(api.shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        self._icon_added = ok
        if not ok:
            self.last_error = "tray_icon_add_failed"
        return ok

    def _remove_tray_icon(self, api: _Api) -> None:
        if self._icon_added and self._hwnd:
            nid = self._notify_data(self._hwnd, None)
            try:
                api.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            finally:
                self._icon_added = False

    def _register_hotkeys(self, api: _Api) -> None:
        self.registered_hotkeys = []
        self.skipped_hotkeys = []
        if not self.enable_hotkeys:
            return
        for name, cfg in self.hotkeys.items():
            if not cfg.get("enabled", True):
                self.skipped_hotkeys.append({"name": name, "label": cfg["label"], "reason": "disabled"})
                continue
            if name in self.simulated_hotkey_conflicts:
                self.skipped_hotkeys.append({"name": name, "label": cfg["label"], "reason": "simulated_conflict"})
                continue
            ok = api.user32.RegisterHotKey(self._hwnd, int(cfg["id"]), int(cfg["modifiers"]), int(cfg["vk"]))
            if ok:
                self.registered_hotkeys.append(name)
            else:
                err = ctypes.get_last_error()
                reason = "already_registered" if err == ERROR_HOTKEY_ALREADY_REGISTERED else "register_failed"
                self.skipped_hotkeys.append(
                    {"name": name, "label": cfg["label"], "reason": reason, "error_code": int(err)}
                )

    def _unregister_hotkeys(self, api: _Api) -> None:
        for name in list(self.registered_hotkeys):
            cfg = self.hotkeys.get(name)
            if cfg and self._hwnd:
                try:
                    api.user32.UnregisterHotKey(self._hwnd, int(cfg["id"]))
                except Exception:
                    pass

    def _build_popup_menu(self, api: _Api) -> int | None:
        hmenu = api.user32.CreatePopupMenu()
        if not hmenu:
            return None
        try:
            for entry in self.build_menu_spec():
                if entry["type"] == "separator":
                    api.user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                    continue
                flags = MF_STRING
                if entry["checked"]:
                    flags |= MF_CHECKED
                if not entry["enabled"]:
                    flags |= MF_GRAYED
                api.user32.AppendMenuW(hmenu, flags, int(entry["id"]), entry["label"])
        except Exception:
            api.user32.DestroyMenu(hmenu)
            raise
        return int(hmenu)

    def _show_context_menu(self, api: _Api) -> None:
        hwnd = self._hwnd
        if not hwnd:
            return
        hmenu = self._build_popup_menu(api)
        if not hmenu:
            return
        try:
            pt = POINT()
            api.user32.GetCursorPos(ctypes.byref(pt))
            api.user32.SetForegroundWindow(hwnd)
            cmd = api.user32.TrackPopupMenu(
                hmenu, TPM_RIGHTBUTTON | TPM_RETURNCMD, pt.x, pt.y, 0, hwnd, None
            )
            api.user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            api.user32.DestroyMenu(hmenu)
        if cmd:
            key = self._cmd_by_id.get(int(cmd))
            if key:
                self._dispatch_async(self.dispatch_command, key)

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        api = _get_api()
        try:
            if msg == WM_HOTKEY:
                name = self._hotkey_by_id.get(int(wparam))
                if name:
                    self._dispatch_async(self.dispatch_hotkey, name)
                return 0
            if msg == WM_TRAY_CALLBACK:
                event = int(lparam) & 0xFFFF
                if event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_context_menu(api)
                elif event == WM_LBUTTONDBLCLK:
                    dbl_cmd = "open_gui" if self.enable_native_gui_menu else "open_hud"
                    self._dispatch_async(self.dispatch_command, dbl_cmd)
                return 0
            if msg == WM_COMMAND:
                key = self._cmd_by_id.get(int(wparam) & 0xFFFF)
                if key:
                    self._dispatch_async(self.dispatch_command, key)
                return 0
            if msg == WM_CLOSE:
                # DestroyWindow はスレッド終了後の finally で行う（ここではループ終了のみ要求）
                api.user32.PostQuitMessage(0)
                return 0
            if self._taskbar_created_msg and msg == self._taskbar_created_msg:
                if not self.offscreen_window_only:
                    self._icon_added = False
                    self._add_tray_icon(api)
                return 0
        except Exception as exc:
            self.last_error = f"wnd_proc_error: {exc!r}"
        return api.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _window_thread_main(self) -> None:
        api = _get_api()
        hinst: int | None = None
        class_name = f"ReverieTrayWnd_{uuid.uuid4().hex[:12]}"
        class_registered = False
        local_hwnd: int | None = None
        local_hicon: int | None = None
        try:
            self._thread_id = int(api.kernel32.GetCurrentThreadId())
            hinst = api.kernel32.GetModuleHandleW(None)
            self._taskbar_created_msg = int(api.user32.RegisterWindowMessageW("TaskbarCreated"))
            self._wndproc_ref = WNDPROC(self._wnd_proc)

            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.style = 0
            wc.lpfnWndProc = self._wndproc_ref
            wc.cbClsExtra = 0
            wc.cbWndExtra = 0
            wc.hInstance = hinst
            wc.hIcon = None
            wc.hCursor = None
            wc.hbrBackground = None
            wc.lpszMenuName = None
            wc.lpszClassName = class_name
            wc.hIconSm = None
            if not api.user32.RegisterClassExW(ctypes.byref(wc)):
                raise OSError(f"RegisterClassExW failed (err={ctypes.get_last_error()})")
            class_registered = True

            hwnd = api.user32.CreateWindowExW(
                WS_EX_TOOLWINDOW, class_name, "Reverie Tray", WS_POPUP, 0, 0, 0, 0, None, None, hinst, None
            )
            if not hwnd:
                raise OSError(f"CreateWindowExW failed (err={ctypes.get_last_error()})")
            local_hwnd = int(hwnd)
            self._hwnd = local_hwnd

            hicon = _create_memory_icon(api)
            if not hicon:
                raise OSError("tray icon creation failed")
            local_hicon = int(hicon)
            self._hicon = local_hicon

            if self.offscreen_window_only:
                # メニュー生成・破棄のみ検証（可視アイコン / グローバルホットキーなし）
                hmenu = self._build_popup_menu(api)
                self.menu_probe_ok = bool(hmenu)
                if hmenu:
                    api.user32.DestroyMenu(hmenu)
                if self.enable_hotkeys:
                    for name, cfg in self.hotkeys.items():
                        self.skipped_hotkeys.append(
                            {"name": name, "label": cfg["label"], "reason": "offscreen_window_only"}
                        )
            else:
                self._add_tray_icon(api)
                self._register_hotkeys(api)

            self._ready.set()

            msg = MSG()
            while not self._stop_requested.is_set():
                ret = api.user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:  # 0 = WM_QUIT, -1 = error
                    break
                api.user32.TranslateMessage(ctypes.byref(msg))
                api.user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                self._unregister_hotkeys(api)
            except Exception:
                pass
            try:
                self._remove_tray_icon(api)
            except Exception:
                pass
            if local_hicon:
                try:
                    api.user32.DestroyIcon(local_hicon)
                except Exception:
                    pass
                if self._hicon == local_hicon:
                    self._hicon = None
            if local_hwnd:
                try:
                    api.user32.DestroyWindow(local_hwnd)
                except Exception:
                    pass
                if self._hwnd == local_hwnd:
                    self._hwnd = None
            if class_registered:
                try:
                    api.user32.UnregisterClassW(class_name, hinst)
                except Exception:
                    pass
            self._wndproc_ref = None
            self._running = False
            self._ready.set()
            self._done.set()
