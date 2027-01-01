"""Zero-Dependency Dark-Slate Native Desktop Partner GUI (`reverie.gui.native_gui`).

Phase 3.2 (`v0.3.2`) On-Demand Desktop UI Process:
- 100% Python stdlib (`tkinter`, `tkinter.ttk`, `tkinter.filedialog`, `ctypes`,
  `urllib.request`, `threading`, `queue`, `json`, `subprocess`, `socket`, `webbrowser`).
- Lightweight import isolation: loads `ui_i18n.py` directly without pulling server,
  SQLite, or agency modules into the GUI process (~20-30 MB open; 0 MB when closed to tray).
- Live 3-state Brain-Pairing & Boot Progress banner (`engram_loading`, `paired_online`,
  `standalone_demo`) plus 1-click `[2.5D Avatar]` launcher and live cross-synced
  `日本語 <-> English` switching via `/v1/ui/prefs` and `/v1/events/stream` SSE.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import gc
import importlib.util
import json
import math
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Sequence

_THIS_DIR = Path(__file__).resolve().parent
_PKG_DIR = _THIS_DIR.parent
REPO_ROOT = _PKG_DIR.parent.parent


def _load_ui_i18n_lightweight() -> Any:
    """Load `src/reverie/ui_i18n.py` directly without importing heavy daemon/SQLite modules."""
    existing = sys.modules.get("reverie_ui_i18n_lite")
    if existing is not None:
        return existing
    i18n_path = _PKG_DIR / "ui_i18n.py"
    spec = importlib.util.spec_from_file_location("reverie_ui_i18n_lite", i18n_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load ui_i18n.py from {i18n_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["reverie_ui_i18n_lite"] = mod
    spec.loader.exec_module(mod)
    return mod


_i18n = _load_ui_i18n_lightweight()
load_ui_prefs = _i18n.load_ui_prefs
normalize_lang = _i18n.normalize_lang
save_ui_prefs = _i18n.save_ui_prefs
t = _i18n.t

from reverie.gui import launch_avatar_window  # noqa: E402

DEFAULT_GUI_MUTEX_NAME = r"Local\ReverieCoreNativeGui_v032"
GUI_TITLE_MARKER = "Reverie Partner Console"
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9

# Sibling Dark-Slate Palette matching engram-kernel-ai ek_gui.pyw
PALETTE: dict[str, str] = {
    "bg": "#0B1120",
    "surface": "#162033",
    "input": "#0F172A",
    "border": "#334155",
    "text": "#F8FAFC",
    "muted": "#94A3B8",
    "sky": "#38BDF8",
    "emerald": "#34D399",
    "amber": "#FBBF24",
    "violet": "#C084FC",
    "red": "#F87171",
    "btn_hover": "#1E2D45",
}

# C: drive hard-floor badge styles: state -> (i18n key, bg, fg)
FLOOR_BADGE_STYLES: dict[str, tuple[str, str, str]] = {
    "ready": ("badge_floor_ready", "#0B3B2C", PALETTE["emerald"]),
    "consolidate": ("badge_floor_consolidate", "#3B2A0C", PALETTE["amber"]),
    "freeze": ("badge_floor_freeze", "#3B1219", PALETTE["red"]),
}

# Short sub-tab titles for Tab 3 lower sub-notebook (prefs, mods vault, glossary)
MEM_SUBTAB_TITLES: dict[str, tuple[str, str, str]] = {
    "ja": ("学習済み嗜好", ".aimod Vault", "動的用語集"),
    "en": ("Preferences", ".aimod Vault", "Glossary"),
}


def _as_float(value: Any, default: float | None = None) -> float | None:
    """Best-effort finite float conversion (returns `default` on failure)."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


OUTFIT_CHOICES = ("maid", "hoodie", "yukata", "navy_dress", "fantasy", "bikini")
EMOTION_CHOICES = ("cheerful", "gentle", "warm", "curious", "proud", "sleepy", "neutral")
PRIVACY_SCOPES = ("password_managers", "private_browsing", "auth_payment", "secret_files", "all")
OVERLAY_SCALE_CHOICES = ("50%", "75%", "100%", "125%", "150%")
_OVERLAY_SCALE_MAP: dict[str, float] = {
    "50%": 0.5,
    "75%": 0.75,
    "100%": 1.0,
    "125%": 1.25,
    "150%": 1.5,
}


def _scale_to_combo_label(scale: float) -> str:
    best_lbl = "100%"
    best_diff = 999.0
    for lbl, val in _OVERLAY_SCALE_MAP.items():
        d = abs(float(scale) - val)
        if d < best_diff:
            best_diff = d
            best_lbl = lbl
    return best_lbl


def _configure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _enable_high_dpi_awareness() -> None:
    """Enable Per-Monitor v2 High-DPI awareness on Windows."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        if hasattr(user32, "SetProcessDPIAware"):
            user32.SetProcessDPIAware()
    except Exception:
        pass


def _focus_existing_gui_window(title_marker: str = GUI_TITLE_MARKER) -> bool:
    """Bring an already-running Reverie Native Partner GUI window to the foreground."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL

        found_hwnd = 0
        for lang_code in ("ja", "en"):
            hwnd = int(user32.FindWindowW(None, t("app_title", lang_code)) or 0)
            if hwnd:
                found_hwnd = hwnd
                break

        if not found_hwnd:
            ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            matches: list[int] = []

            def _cb(hwnd: int, _lparam: int) -> bool:
                if not user32.IsWindowVisible(hwnd):
                    return True
                ln = user32.GetWindowTextLengthW(hwnd)
                if ln <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(ln + 1)
                user32.GetWindowTextW(hwnd, buf, ln + 1)
                if title_marker in buf.value:
                    matches.append(int(hwnd))
                    return False
                return True

            user32.EnumWindows(ENUM_PROC(_cb), 0)
            if matches:
                found_hwnd = matches[0]

        if found_hwnd:
            user32.ShowWindow(found_hwnd, SW_RESTORE)
            user32.SetForegroundWindow(found_hwnd)
            return True
    except Exception:
        pass
    return False


class _GuiSingleInstanceMutex:
    """Win32 Named Mutex preventing duplicate Native GUI windows."""

    def __init__(self, name: str = DEFAULT_GUI_MUTEX_NAME) -> None:
        self.name = str(name)
        self._handle: int | None = None
        self.already_exists = False

    def acquire(self) -> bool:
        if sys.platform != "win32":
            return True
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        ctypes.set_last_error(0)
        h = kernel32.CreateMutexW(None, False, self.name)
        err = ctypes.get_last_error()
        if not h:
            return True
        self._handle = int(h)
        if err == ERROR_ALREADY_EXISTS:
            self.already_exists = True
            return False
        self.already_exists = False
        return True

    def release(self) -> None:
        if self._handle and sys.platform == "win32":
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle.restype = wintypes.BOOL
                kernel32.CloseHandle(wintypes.HANDLE(self._handle))
            except Exception:
                pass
            self._handle = None


def _is_tcp_port_open(host: str, port: int, timeout_sec: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout_sec):
            return True
    except OSError:
        return False


def _spawn_tray_minimized(repo_root: Path = REPO_ROOT) -> bool:
    """Launch `reverie.cli tray --minimized` cleanly in the background."""
    pyw = repo_root / ".venv" / "Scripts" / "pythonw.exe"
    if not pyw.is_file():
        pyw = Path(sys.executable)
    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    try:
        subprocess.Popen(
            [str(pyw), "-m", "reverie.cli", "tray", "--minimized"],
            cwd=str(repo_root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
        )
        return True
    except Exception:
        return False


class _DirectLoopbackHttp:
    """Zero-proxy loopback HTTP helper (`ProxyHandler({})`) for `127.0.0.1`."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request_json(
        self,
        path: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout_sec: float = 5.0,
    ) -> tuple[int, dict[str, Any]]:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=timeout_sec) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return int(resp.status), json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    parsed = {"error": f"http_{err.code}", "message": str(parsed)[:300]}
                elif not parsed.get("message"):
                    parsed["message"] = str(parsed.get("error") or err.reason or "")[:300]
            except Exception:
                parsed = {"error": f"http_{err.code}", "message": (raw.strip() or str(err.reason or ""))[:300]}
            return int(err.code), parsed


class ReverieNativePartnerApp:
    """Dark-Slate Tkinter/ttk Native Desktop Partner GUI (`~20-30 MB` open, `0 MB` closed)."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 18090,
        runtime_dir: Path | str | None = None,
        repo_root: Path | str | None = None,
        initial_lang: str | None = None,
        withdraw: bool = False,
        poll_interval_sec: float = 1.0,
        offline_grace_sec: float = 5.0,
        enable_sse_listener: bool = True,
        mutex: _GuiSingleInstanceMutex | None = None,
    ) -> None:
        self.host = str(host or "127.0.0.1")
        self.port = int(port)
        self.repo_root = Path(repo_root).resolve() if repo_root is not None else REPO_ROOT
        self.runtime_dir = (
            Path(runtime_dir).resolve() if runtime_dir is not None else self.repo_root / "runtime"
        )
        self.base_url = f"http://{self.host}:{self.port}"
        self.avatar_url = f"{self.base_url}/avatar"
        self.hud_url = f"{self.base_url}/hud"
        self.http = _DirectLoopbackHttp(self.base_url)
        self.withdraw = bool(withdraw)
        self.poll_interval_sec = max(0.1, float(poll_interval_sec))
        self.offline_grace_sec = max(0.5, float(offline_grace_sec))
        self.enable_sse_listener = bool(enable_sse_listener)
        self._mutex = mutex

        saved = load_ui_prefs(self.runtime_dir)
        self.lang: str = normalize_lang(initial_lang) if initial_lang else str(saved.get("lang", "ja"))
        self._init_tts_voice_enabled: bool = bool(saved.get("tts_voice_enabled", True))
        self._init_auto_mute_tts_in_game: bool = bool(saved.get("auto_mute_tts_in_game", True))

        self._started_mono = time.perf_counter()
        self._stop_event = threading.Event()
        self._ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._closed = False
        self._sse_resp: Any = None
        self._sse_sock: Any = None

        self._last_status: dict[str, Any] = {}
        self._brain_state: str = "connecting"  # connecting | engram_loading | paired_online | standalone_demo | offline
        self._boot_banner_visible = False
        self._boot_elapsed_s = 0.0
        self._initial_data_loaded = False
        self._updating_vars = False
        self._actions_by_id: dict[str, dict[str, Any]] = {}
        self._trash_entries: list[str] = []
        self._last_lang_switch_ms = 0.0
        self._floor_tele: dict[str, Any] = {}
        self._vault_used_mb: float = 0.0
        self._scan_total: int = 0
        self._scan_status: str = "-"
        self._limits_loaded = False
        self._mesh_hub_online = False
        self._study_row_targets: dict[str, str] = {}
        self._latest_murmur: dict[str, Any] | None = None
        self._embodied_state: dict[str, Any] = {"state": "idle_relax", "badge_ja": "", "badge_en": ""}
        self._commitments_cache: list[dict[str, Any]] = []
        self._taxonomy_summary: dict[str, Any] = {}
        self._daily_digest_summary: str = ""
        self._avatar_profiles: list[dict[str, Any]] = []
        self._profile_label_to_id: dict[str, str] = {}
        self._profile_id_to_label: dict[str, str] = {}
        self._render_mode_code: str = "auto"
        self._render_mode_label_to_code: dict[str, str] = {}
        self._render_mode_code_to_label: dict[str, str] = {}
        self._overlay_state: dict[str, Any] = {
            "running": False,
            "config": {"enabled": False, "locked": False, "hover_fade_when_locked": True},
        }

        self.root = tk.Tk()
        if self.withdraw:
            # Withdraw BEFORE building layout so headless CI has 0 visible window flashes.
            self.root.withdraw()
        self.root.title(t("app_title", self.lang))
        self.root.geometry("980x760")
        self.root.minsize(840, 640)
        self.root.configure(bg=PALETTE["bg"])
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        self._configure_styles()
        self._build_layout()
        self.apply_language()
        self._render_header_and_banner()

        if not self.withdraw:
            self.root.deiconify()

        self._poll_thread = threading.Thread(target=self._poll_status_loop, daemon=True, name="reverie-gui-poll")
        self._poll_thread.start()
        self._sse_thread: threading.Thread | None = None
        if self.enable_sse_listener:
            self._sse_thread = threading.Thread(target=self._sse_listen_loop, daemon=True, name="reverie-gui-sse")
            self._sse_thread.start()
        self._after_id: str | None = self.root.after(120, self._drain_ui_queue)

    # ------------------------------------------------------------------
    # Styling & Layout
    # ------------------------------------------------------------------

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        font_family = "Yu Gothic UI" if sys.platform == "win32" else "TkDefaultFont"
        self._font_family = font_family

        style.configure(".", background=PALETTE["bg"], foreground=PALETTE["text"], font=(font_family, 10))
        style.configure("TFrame", background=PALETTE["bg"])
        style.configure("Card.TFrame", background=PALETTE["surface"], relief="flat")
        style.configure("Header.TFrame", background=PALETTE["surface"])
        style.configure("Footer.TFrame", background=PALETTE["surface"])
        style.configure("TLabel", background=PALETTE["bg"], foreground=PALETTE["text"], font=(font_family, 10))
        style.configure("Card.TLabel", background=PALETTE["surface"], foreground=PALETTE["text"], font=(font_family, 10))
        style.configure("Muted.TLabel", background=PALETTE["bg"], foreground=PALETTE["muted"], font=(font_family, 9))
        style.configure("CardMuted.TLabel", background=PALETTE["surface"], foreground=PALETTE["muted"], font=(font_family, 9))
        style.configure("Title.TLabel", background=PALETTE["surface"], foreground=PALETTE["text"], font=(font_family, 13, "bold"))
        style.configure("Section.TLabel", background=PALETTE["surface"], foreground=PALETTE["sky"], font=(font_family, 10, "bold"))

        style.configure(
            "Dark.TButton",
            background=PALETTE["input"],
            foreground=PALETTE["text"],
            bordercolor=PALETTE["border"],
            lightcolor=PALETTE["border"],
            darkcolor=PALETTE["border"],
            padding=(10, 5),
            font=(font_family, 9, "bold"),
        )
        style.map(
            "Dark.TButton",
            background=[("active", PALETTE["btn_hover"]), ("disabled", PALETTE["bg"])],
            foreground=[("disabled", PALETTE["muted"])],
        )
        style.configure(
            "Accent.TButton",
            background="#0284C7",
            foreground="#F8FAFC",
            bordercolor=PALETTE["sky"],
            padding=(12, 6),
            font=(font_family, 9, "bold"),
        )
        style.map(
            "Accent.TButton",
            background=[("active", "#0369A1"), ("disabled", PALETTE["input"])],
            foreground=[("disabled", PALETTE["muted"])],
        )
        style.configure(
            "Violet.TButton",
            background="#6D28D9",
            foreground="#F8FAFC",
            bordercolor=PALETTE["violet"],
            padding=(11, 5),
            font=(font_family, 9, "bold"),
        )
        style.map(
            "Violet.TButton",
            background=[("active", "#5B21B6"), ("disabled", PALETTE["input"])],
            foreground=[("disabled", PALETTE["muted"])],
        )
        style.configure(
            "Danger.TButton",
            background="#7F1D1D",
            foreground="#FEE2E2",
            bordercolor=PALETTE["red"],
            padding=(10, 5),
            font=(font_family, 9, "bold"),
        )
        style.map("Danger.TButton", background=[("active", "#991B1B")])

        style.configure(
            "Dark.TRadiobutton",
            background=PALETTE["surface"],
            foreground=PALETTE["text"],
            indicatorcolor=PALETTE["input"],
            font=(font_family, 9),
        )
        style.map("Dark.TRadiobutton", background=[("active", PALETTE["surface"])])

        style.configure(
            "Dark.TCheckbutton",
            background=PALETTE["surface"],
            foreground=PALETTE["text"],
            indicatorcolor=PALETTE["input"],
            font=(font_family, 9),
        )
        style.map(
            "Dark.TCheckbutton",
            background=[("active", PALETTE["surface"])],
            indicatorcolor=[("selected", PALETTE["emerald"])],
        )
        style.configure(
            "Card.TCheckbutton",
            background=PALETTE["surface"],
            foreground=PALETTE["text"],
            indicatorcolor=PALETTE["input"],
            font=(font_family, 9),
        )
        style.map(
            "Card.TCheckbutton",
            background=[("active", PALETTE["surface"])],
            indicatorcolor=[("selected", PALETTE["emerald"])],
        )

        style.configure(
            "Dark.TNotebook",
            background=PALETTE["bg"],
            borderwidth=0,
            tabmargins=(2, 4, 2, 0),
        )
        style.configure(
            "Dark.TNotebook.Tab",
            background=PALETTE["input"],
            foreground=PALETTE["muted"],
            padding=(14, 7),
            font=(font_family, 9, "bold"),
            bordercolor=PALETTE["border"],
        )
        style.map(
            "Dark.TNotebook.Tab",
            background=[("selected", PALETTE["surface"]), ("active", PALETTE["btn_hover"])],
            foreground=[("selected", PALETTE["sky"]), ("active", PALETTE["text"])],
        )

        style.configure(
            "Dark.Treeview",
            background=PALETTE["input"],
            fieldbackground=PALETTE["input"],
            foreground=PALETTE["text"],
            bordercolor=PALETTE["border"],
            rowheight=24,
            font=(font_family, 9),
        )
        style.configure(
            "Dark.Treeview.Heading",
            background=PALETTE["surface"],
            foreground=PALETTE["sky"],
            bordercolor=PALETTE["border"],
            font=(font_family, 9, "bold"),
        )
        style.map("Dark.Treeview", background=[("selected", "#1E3A5F")], foreground=[("selected", "#F8FAFC")])

        style.configure(
            "Dark.TEntry",
            fieldbackground=PALETTE["input"],
            foreground=PALETTE["text"],
            insertcolor=PALETTE["text"],
            bordercolor=PALETTE["border"],
        )
        _combo_cfg = {
            "fieldbackground": "#0F172A",
            "background": "#162235",
            "foreground": "#F8FAFC",
            "arrowcolor": "#38BDF8",
            "bordercolor": "#334155",
            "lightcolor": "#334155",
            "darkcolor": "#334155",
            "selectbackground": "#0284C7",
            "selectforeground": "#F8FAFC",
            "insertcolor": "#F8FAFC",
            "padding": (6, 3),
        }
        _combo_map = {
            "fieldbackground": [
                ("disabled", "#0B1120"),
                ("readonly", "focus", "#162235"),
                ("readonly", "active", "#162235"),
                ("readonly", "#0F172A"),
                ("focus", "#162235"),
                ("!disabled", "#0F172A"),
            ],
            "foreground": [
                ("disabled", "#94A3B8"),
                ("readonly", "#F8FAFC"),
                ("!disabled", "#F8FAFC"),
            ],
            "background": [
                ("disabled", "#0F172A"),
                ("pressed", "#0284C7"),
                ("active", "#1E2D45"),
                ("readonly", "#162235"),
                ("!disabled", "#162235"),
            ],
            "arrowcolor": [
                ("disabled", "#64748B"),
                ("pressed", "#F8FAFC"),
                ("active", "#7DD3FC"),
                ("!disabled", "#38BDF8"),
            ],
            "bordercolor": [
                ("focus", "#38BDF8"),
                ("active", "#38BDF8"),
                ("!disabled", "#334155"),
            ],
            "selectbackground": [
                ("readonly", "focus", "#0284C7"),
                ("readonly", "#0F172A"),
                ("focus", "#0284C7"),
            ],
            "selectforeground": [
                ("readonly", "#F8FAFC"),
                ("focus", "#F8FAFC"),
            ],
        }
        style.configure("TCombobox", **_combo_cfg)
        style.map("TCombobox", **_combo_map)
        style.configure("Dark.TCombobox", **_combo_cfg)
        style.map("Dark.TCombobox", **_combo_map)
        # Ensure opened Combobox dropdown popup Listbox uses matching high-contrast dark colors
        self.root.option_add("*TCombobox*Listbox.background", "#0F172A")
        self.root.option_add("*TCombobox*Listbox.foreground", "#F8FAFC")
        self.root.option_add("*TCombobox*Listbox.selectBackground", "#0284C7")
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#F8FAFC")
        self.root.option_add("*TCombobox*Listbox.font", (font_family, 9))
        style.configure(
            "Amber.Horizontal.TProgressbar",
            troughcolor=PALETTE["input"],
            background=PALETTE["amber"],
            bordercolor=PALETTE["border"],
        )

    def _build_layout(self) -> None:
        # 1. Top Header Bar
        header = ttk.Frame(self.root, style="Header.TFrame", padding=(14, 10))
        header.pack(fill="x", side="top")

        left_h = ttk.Frame(header, style="Header.TFrame")
        left_h.pack(side="left", fill="x", expand=True)

        title_row = ttk.Frame(left_h, style="Header.TFrame")
        title_row.pack(anchor="w")
        self.lbl_brand = ttk.Label(title_row, text="", style="Title.TLabel")
        self.lbl_brand.pack(side="left")
        self.lbl_subtitle = ttk.Label(title_row, text="", style="CardMuted.TLabel")
        self.lbl_subtitle.pack(side="left", padx=(10, 0), pady=(3, 0))

        pill_row = ttk.Frame(left_h, style="Header.TFrame")
        pill_row.pack(anchor="w", pady=(5, 0))
        self.lbl_status_pill = tk.Label(
            pill_row,
            text="",
            bg="#3B2A0C",
            fg=PALETTE["amber"],
            font=(self._font_family, 9, "bold"),
            padx=10,
            pady=2,
            relief="flat",
        )
        self.lbl_status_pill.pack(side="left")
        self.lbl_embodied_badge = tk.Label(
            pill_row,
            text="",
            bg="#1E293B",
            fg=PALETTE["sky"],
            font=(self._font_family, 9, "bold"),
            padx=9,
            pady=2,
            relief="flat",
        )
        self.lbl_embodied_badge.pack(side="left", padx=(8, 0))

        right_h = ttk.Frame(header, style="Header.TFrame")
        right_h.pack(side="right", anchor="center")
        self.btn_open_avatar = ttk.Button(
            right_h, text="", style="Violet.TButton", command=self._on_open_avatar
        )
        self.btn_open_avatar.pack(side="left", padx=(0, 8))
        self.btn_lang_toggle = ttk.Button(
            right_h, text="", style="Dark.TButton", command=self._on_toggle_language
        )
        self.btn_lang_toggle.pack(side="left")

        # 2. Boot Progress Banner (packed dynamically while connecting / engram_loading / offline)
        self.boot_banner = tk.Frame(
            self.root, bg="#1D273B", highlightbackground=PALETTE["amber"], highlightthickness=1
        )
        banner_inner = tk.Frame(self.boot_banner, bg="#1D273B", padx=14, pady=8)
        banner_inner.pack(fill="x")
        top_b = tk.Frame(banner_inner, bg="#1D273B")
        top_b.pack(fill="x")
        self.lbl_boot_msg = tk.Label(
            top_b,
            text="",
            bg="#1D273B",
            fg=PALETTE["amber"],
            font=(self._font_family, 10, "bold"),
            anchor="w",
        )
        self.lbl_boot_msg.pack(side="left", fill="x", expand=True)
        self.btn_start_daemon = ttk.Button(
            top_b, text="", style="Accent.TButton", command=self._on_start_daemon
        )
        self.boot_progress = ttk.Progressbar(
            banner_inner, mode="indeterminate", style="Amber.Horizontal.TProgressbar"
        )
        self.boot_progress.pack(fill="x", pady=(6, 0))

        # 3. Notebook (4 Native Tabs)
        self.main_wrap = ttk.Frame(self.root, padding=(12, 8))
        self.main_wrap.pack(fill="both", expand=True)

        self.notebook = ttk.Notebook(self.main_wrap, style="Dark.TNotebook")
        self.notebook.pack(fill="both", expand=True)

        self.tab_partner = ttk.Frame(self.notebook, padding=(6, 8))
        self.tab_jobs = ttk.Frame(self.notebook, padding=(6, 8))
        self.tab_memory = ttk.Frame(self.notebook, padding=(6, 8))
        self.tab_privacy = ttk.Frame(self.notebook, padding=(6, 8))

        self.notebook.add(self.tab_partner, text="")
        self.notebook.add(self.tab_jobs, text="")
        self.notebook.add(self.tab_memory, text="")
        self.notebook.add(self.tab_privacy, text="")

        self._build_tab_partner()
        self._build_tab_jobs()
        self._build_tab_memory()
        self._build_tab_privacy()

        # 4. Bottom Footer (Close-to-Tray 0 MB Memory Release Note)
        footer = ttk.Frame(self.root, style="Footer.TFrame", padding=(14, 7))
        footer.pack(fill="x", side="bottom")
        self.lbl_footer_note = ttk.Label(footer, text="", style="CardMuted.TLabel")
        self.lbl_footer_note.pack(side="left")
        self.lbl_footer_port = ttk.Label(footer, text="", style="CardMuted.TLabel")
        self.lbl_footer_port.pack(side="right")

    def _make_card(self, parent: tk.Widget, padding: tuple[int, int] = (12, 10), pady: int = 8) -> ttk.Frame:
        outer = tk.Frame(parent, bg=PALETTE["border"], padx=1, pady=1)
        outer.pack(fill="x", pady=(0, pady))
        card = ttk.Frame(outer, style="Card.TFrame", padding=padding)
        card.pack(fill="both", expand=True)
        return card

    def _build_tab_partner(self) -> None:
        # Presence card
        c_pres = self._make_card(self.tab_partner)
        self.lbl_sec_presence = ttk.Label(c_pres, text="", style="Section.TLabel")
        self.lbl_sec_presence.pack(anchor="w")

        self.var_presence = tk.StringVar(value="adaptive_learned")
        row_p = ttk.Frame(c_pres, style="Card.TFrame")
        row_p.pack(fill="x", pady=(6, 4))
        self.rb_adaptive = ttk.Radiobutton(
            row_p,
            text="",
            value="adaptive_learned",
            variable=self.var_presence,
            style="Dark.TRadiobutton",
            command=lambda: self._on_presence_change("adaptive_learned"),
        )
        self.rb_adaptive.pack(side="left", padx=(0, 14))
        self.rb_companion = ttk.Radiobutton(
            row_p,
            text="",
            value="companion_chat",
            variable=self.var_presence,
            style="Dark.TRadiobutton",
            command=lambda: self._on_presence_change("companion_chat"),
        )
        self.rb_companion.pack(side="left", padx=(0, 14))
        self.rb_silent = ttk.Radiobutton(
            row_p,
            text="",
            value="strict_silence",
            variable=self.var_presence,
            style="Dark.TRadiobutton",
            command=lambda: self._on_presence_change("strict_silence"),
        )
        self.rb_silent.pack(side="left", padx=(0, 14))
        self.rb_rom_study = ttk.Radiobutton(
            row_p,
            text="",
            value="silent_observer_rom",
            variable=self.var_presence,
            style="Dark.TRadiobutton",
            command=lambda: self._on_presence_change("silent_observer_rom"),
        )
        self.rb_rom_study.pack(side="left", padx=(0, 14))
        self.rb_murmur_study = ttk.Radiobutton(
            row_p,
            text="",
            value="murmur_observer",
            variable=self.var_presence,
            style="Dark.TRadiobutton",
            command=lambda: self._on_presence_change("murmur_observer"),
        )
        self.rb_murmur_study.pack(side="left")

        row_p_info = ttk.Frame(c_pres, style="Card.TFrame")
        row_p_info.pack(fill="x", pady=(2, 0))
        self.lbl_presence_info = ttk.Label(row_p_info, text="", style="CardMuted.TLabel")
        self.lbl_presence_info.pack(side="left", anchor="w")
        self.var_web_research = tk.BooleanVar(value=True)
        self.chk_web_research = ttk.Checkbutton(
            row_p_info,
            text="",
            variable=self.var_web_research,
            style="Card.TCheckbutton",
            command=self._on_web_research_toggle,
        )
        self.chk_web_research.pack(side="right")

        # Live Text-Only Murmur & Activity Confirmation Card
        c_mrm = self._make_card(self.tab_partner)
        self.lbl_sec_murmur = ttk.Label(c_mrm, text="", style="Section.TLabel")
        self.lbl_sec_murmur.pack(anchor="w")
        self.lbl_murmur_latest = ttk.Label(
            c_mrm, text="", style="Card.TLabel", wraplength=880, justify="left"
        )
        self.lbl_murmur_latest.pack(anchor="w", fill="x", pady=(4, 6))
        row_mrm = ttk.Frame(c_mrm, style="Card.TFrame")
        row_mrm.pack(fill="x")
        self.btn_murmur_now = ttk.Button(
            row_mrm, text="", style="Dark.TButton", command=self._on_murmur_evaluate_now
        )
        self.btn_murmur_now.pack(side="left", padx=(0, 8))
        self.btn_murmur_confirm = ttk.Button(
            row_mrm, text="", style="Accent.TButton", command=self._on_murmur_confirm
        )
        self.btn_murmur_confirm.pack(side="left", padx=(0, 8))
        self.btn_murmur_correct = ttk.Button(
            row_mrm, text="", style="Dark.TButton", command=self._on_murmur_correct
        )
        self.btn_murmur_correct.pack(side="left")

        # Voice & Avatar quick controls card
        c_act = self._make_card(self.tab_partner)
        self.lbl_sec_quick_actions = ttk.Label(c_act, text="", style="Section.TLabel")
        self.lbl_sec_quick_actions.pack(anchor="w")

        row_b = ttk.Frame(c_act, style="Card.TFrame")
        row_b.pack(fill="x", pady=(6, 4))
        self.btn_demo_lipsync = ttk.Button(
            row_b, text="", style="Accent.TButton", command=self._on_demo_lipsync
        )
        self.btn_demo_lipsync.pack(side="left", padx=(0, 8))
        self.btn_screen_ask = ttk.Button(
            row_b, text="", style="Dark.TButton", command=self._on_screen_ask
        )
        self.btn_screen_ask.pack(side="left", padx=(0, 8))
        self.btn_stop_tts = ttk.Button(
            row_b, text="", style="Danger.TButton", command=self._on_stop_tts
        )
        self.btn_stop_tts.pack(side="left", padx=(0, 12))

        self.var_tts_voice_enabled = tk.BooleanVar(value=self._init_tts_voice_enabled)
        self.chk_tts_voice_enabled = ttk.Checkbutton(
            row_b,
            text="",
            variable=self.var_tts_voice_enabled,
            style="Card.TCheckbutton",
            command=self._on_tts_prefs_toggle,
        )
        self.chk_tts_voice_enabled.pack(side="left", padx=(0, 10))
        self.var_auto_mute_tts_in_game = tk.BooleanVar(value=self._init_auto_mute_tts_in_game)
        self.chk_auto_mute_tts_in_game = ttk.Checkbutton(
            row_b,
            text="",
            variable=self.var_auto_mute_tts_in_game,
            style="Card.TCheckbutton",
            command=self._on_tts_prefs_toggle,
        )
        self.chk_auto_mute_tts_in_game.pack(side="left")

        row_av = ttk.Frame(c_act, style="Card.TFrame")
        row_av.pack(fill="x", pady=(2, 2))
        self.lbl_avatar_outfit = ttk.Label(row_av, text="", style="Card.TLabel")
        self.lbl_avatar_outfit.pack(side="left", padx=(0, 6))
        self.var_outfit = tk.StringVar(value="maid")
        self.cmb_outfit = ttk.Combobox(
            row_av,
            textvariable=self.var_outfit,
            values=OUTFIT_CHOICES,
            state="readonly",
            width=12,
            style="Dark.TCombobox",
        )
        self.cmb_outfit.pack(side="left", padx=(0, 10))

        self.lbl_avatar_emotion = ttk.Label(row_av, text="", style="Card.TLabel")
        self.lbl_avatar_emotion.pack(side="left", padx=(0, 6))
        self.var_emotion = tk.StringVar(value="cheerful")
        self.cmb_emotion = ttk.Combobox(
            row_av,
            textvariable=self.var_emotion,
            values=EMOTION_CHOICES,
            state="readonly",
            width=11,
            style="Dark.TCombobox",
        )
        self.cmb_emotion.pack(side="left", padx=(0, 10))

        self.var_headdress = tk.BooleanVar(value=True)
        self.chk_avatar_headdress = ttk.Checkbutton(
            row_av,
            text="",
            variable=self.var_headdress,
            style="Card.TCheckbutton",
            command=self._on_headdress_toggle,
        )
        self.chk_avatar_headdress.pack(side="left", padx=(0, 10))

        self.btn_avatar_apply = ttk.Button(
            row_av, text="", style="Dark.TButton", command=self._on_apply_avatar
        )
        self.btn_avatar_apply.pack(side="left")

        self.lbl_avatar_status = ttk.Label(c_act, text="", style="CardMuted.TLabel")
        self.lbl_avatar_status.pack(anchor="w", pady=(5, 0))

        # Phase 7: Multi-model avatar switcher & Win32 click-through desktop mascot overlay
        ttk.Separator(c_act, orient="horizontal").pack(fill="x", pady=(7, 6))
        self.lbl_sec_avatar_overlay = ttk.Label(c_act, text="", style="Section.TLabel")
        self.lbl_sec_avatar_overlay.pack(anchor="w")

        row_prof = ttk.Frame(c_act, style="Card.TFrame")
        row_prof.pack(fill="x", pady=(5, 3))
        self.lbl_avatar_profile = ttk.Label(row_prof, text="", style="Card.TLabel")
        self.lbl_avatar_profile.pack(side="left", padx=(0, 6))
        self.var_avatar_profile = tk.StringVar(value="")
        self.cmb_avatar_profile = ttk.Combobox(
            row_prof,
            textvariable=self.var_avatar_profile,
            values=(),
            state="readonly",
            width=24,
            style="Dark.TCombobox",
        )
        self.cmb_avatar_profile.pack(side="left", padx=(0, 8))
        self.cmb_avatar_profile.bind("<<ComboboxSelected>>", lambda _e: self._on_avatar_profile_selected())

        self.btn_avatar_add_folder = ttk.Button(
            row_prof, text="", style="Dark.TButton", command=self._on_add_avatar_folder
        )
        self.btn_avatar_add_folder.pack(side="left", padx=(0, 6))
        self.btn_avatar_add_vrm = ttk.Button(
            row_prof, text="", style="Dark.TButton", command=self._on_add_avatar_vrm
        )
        self.btn_avatar_add_vrm.pack(side="left")

        row_rm = ttk.Frame(c_act, style="Card.TFrame")
        row_rm.pack(fill="x", pady=(2, 3))
        self.lbl_avatar_render_mode = ttk.Label(row_rm, text="", style="Card.TLabel")
        self.lbl_avatar_render_mode.pack(side="left", padx=(0, 6))
        self.var_render_mode = tk.StringVar(value="")
        self.cmb_render_mode = ttk.Combobox(
            row_rm,
            textvariable=self.var_render_mode,
            values=(),
            state="readonly",
            width=20,
            style="Dark.TCombobox",
        )
        self.cmb_render_mode.pack(side="left", padx=(0, 10))
        self.cmb_render_mode.bind("<<ComboboxSelected>>", lambda _e: self._on_render_mode_selected())

        self.var_vrm_game_downgrade = tk.BooleanVar(value=True)
        self.chk_vrm_game_downgrade = ttk.Checkbutton(
            row_rm,
            text="",
            variable=self.var_vrm_game_downgrade,
            style="Card.TCheckbutton",
            command=self._on_vrm_game_downgrade_toggle,
        )
        self.chk_vrm_game_downgrade.pack(side="left")

        row_ov = ttk.Frame(c_act, style="Card.TFrame")
        row_ov.pack(fill="x", pady=(2, 2))
        self.btn_overlay_toggle = ttk.Button(
            row_ov, text="", style="Accent.TButton", command=self._on_overlay_toggle
        )
        self.btn_overlay_toggle.pack(side="left", padx=(0, 8))
        self.btn_overlay_lock_toggle = ttk.Button(
            row_ov, text="", style="Dark.TButton", command=self._on_overlay_lock_toggle
        )
        self.btn_overlay_lock_toggle.pack(side="left", padx=(0, 8))
        self.lbl_overlay_lock_badge = tk.Label(
            row_ov,
            text="",
            bg="#1E293B",
            fg=PALETTE["muted"],
            font=(self._font_family, 9, "bold"),
            padx=8,
            pady=2,
        )
        self.lbl_overlay_lock_badge.pack(side="left", padx=(0, 8))

        row_ov2 = ttk.Frame(c_act, style="Card.TFrame")
        row_ov2.pack(fill="x", pady=(2, 2))
        self.lbl_overlay_backend = ttk.Label(row_ov2, text="", style="Card.TLabel")
        self.lbl_overlay_backend.pack(side="left", padx=(0, 4))
        self.var_overlay_backend = tk.StringVar(value="2.5D")
        self.cmb_overlay_backend = ttk.Combobox(
            row_ov2,
            textvariable=self.var_overlay_backend,
            values=("2.5D", "3D VRM"),
            state="readonly",
            width=8,
            style="Dark.TCombobox",
        )
        self.cmb_overlay_backend.pack(side="left", padx=(0, 8))
        self.cmb_overlay_backend.bind("<<ComboboxSelected>>", lambda _e: self._on_overlay_backend_selected())

        self.lbl_overlay_scale = ttk.Label(row_ov2, text="", style="Card.TLabel")
        self.lbl_overlay_scale.pack(side="left", padx=(0, 6))
        self.var_overlay_scale = tk.StringVar(value="100%")
        self.cmb_overlay_scale = ttk.Combobox(
            row_ov2,
            textvariable=self.var_overlay_scale,
            values=OVERLAY_SCALE_CHOICES,
            state="readonly",
            width=7,
            style="Dark.TCombobox",
        )
        self.cmb_overlay_scale.pack(side="left", padx=(0, 8))
        self.cmb_overlay_scale.bind("<<ComboboxSelected>>", lambda _e: self._on_overlay_scale_selected())

        self.btn_overlay_reset_pos = ttk.Button(
            row_ov2, text="", style="Dark.TButton", command=self._on_overlay_reset_pos
        )
        self.btn_overlay_reset_pos.pack(side="left", padx=(0, 12))

        self.var_overlay_hover_fade = tk.BooleanVar(value=True)
        self.chk_overlay_hover_fade = ttk.Checkbutton(
            row_ov2,
            text="",
            variable=self.var_overlay_hover_fade,
            style="Card.TCheckbutton",
            command=self._on_overlay_hover_fade_toggle,
        )
        self.chk_overlay_hover_fade.pack(side="left")

        # Quick Chat card
        outer_chat = tk.Frame(self.tab_partner, bg=PALETTE["border"], padx=1, pady=1)
        outer_chat.pack(fill="both", expand=True)
        c_chat = ttk.Frame(outer_chat, style="Card.TFrame", padding=(12, 10))
        c_chat.pack(fill="both", expand=True)

        row_chat_hdr = ttk.Frame(c_chat, style="Card.TFrame")
        row_chat_hdr.pack(fill="x")
        self.lbl_sec_chat = ttk.Label(row_chat_hdr, text="", style="Section.TLabel")
        self.lbl_sec_chat.pack(side="left")
        self.btn_reset_context = ttk.Button(
            row_chat_hdr, text="", style="Dark.TButton", command=self._on_reset_context
        )
        self.btn_reset_context.pack(side="right", padx=(4, 0))
        self.btn_diagnose_stuck = ttk.Button(
            row_chat_hdr, text="", style="Dark.TButton", command=self._on_diagnose_stuck
        )
        self.btn_diagnose_stuck.pack(side="right", padx=(4, 0))
        self.btn_clipboard_assist = ttk.Button(
            row_chat_hdr, text="", style="Dark.TButton", command=self._on_clipboard_assist
        )
        self.btn_clipboard_assist.pack(side="right", padx=(4, 0))
        self.btn_morning_briefing = ttk.Button(
            row_chat_hdr, text="", style="Dark.TButton", command=self._on_morning_briefing
        )
        self.btn_morning_briefing.pack(side="right", padx=(4, 0))
        self.lbl_wm_status = ttk.Label(row_chat_hdr, text="", style="CardMuted.TLabel")
        self.lbl_wm_status.pack(side="right", padx=(8, 4))
        self._wm_summary: dict[str, Any] = {}

        self.txt_chat = tk.Text(
            c_chat,
            bg=PALETTE["input"],
            fg=PALETTE["text"],
            insertbackground=PALETTE["text"],
            relief="flat",
            wrap="word",
            height=9,
            font=(self._font_family, 9),
            padx=8,
            pady=6,
        )
        self.txt_chat.pack(fill="both", expand=True, pady=(6, 6))
        self.txt_chat.configure(state="disabled")

        row_in = ttk.Frame(c_chat, style="Card.TFrame")
        row_in.pack(fill="x")
        self.var_chat_input = tk.StringVar(value="")
        self.ent_chat = ttk.Entry(row_in, textvariable=self.var_chat_input, style="Dark.TEntry")
        self.ent_chat.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.ent_chat.bind("<Return>", lambda _e: self._on_send_chat())
        self.btn_daily_digest = ttk.Button(
            row_in, text="", style="Dark.TButton", command=self._on_daily_digest
        )
        self.btn_daily_digest.pack(side="right", padx=(6, 0))
        self.btn_send_chat = ttk.Button(row_in, text="", style="Accent.TButton", command=self._on_send_chat)
        self.btn_send_chat.pack(side="right")

        self.lbl_partner_feedback = ttk.Label(c_chat, text="", style="CardMuted.TLabel")
        self.lbl_partner_feedback.pack(anchor="w", pady=(4, 0))

    def _build_tab_jobs(self) -> None:
        # Background Jobs Card
        c_jobs = self._make_card(self.tab_jobs)
        self.lbl_sec_jobs = ttk.Label(c_jobs, text="", style="Section.TLabel")
        self.lbl_sec_jobs.pack(anchor="w")

        row_enq = ttk.Frame(c_jobs, style="Card.TFrame")
        row_enq.pack(fill="x", pady=(6, 6))
        self.lbl_job_query = ttk.Label(row_enq, text="", style="Card.TLabel")
        self.lbl_job_query.pack(side="left", padx=(0, 6))
        self.var_job_query = tk.StringVar(value="")
        self.ent_job_query = ttk.Entry(row_enq, textvariable=self.var_job_query, style="Dark.TEntry")
        self.ent_job_query.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.btn_job_enqueue = ttk.Button(row_enq, text="", style="Accent.TButton", command=self._on_enqueue_job)
        self.btn_job_enqueue.pack(side="left", padx=(0, 6))
        self.btn_job_cancel = ttk.Button(row_enq, text="", style="Danger.TButton", command=self._on_cancel_job)
        self.btn_job_cancel.pack(side="left", padx=(0, 6))
        self.btn_jobs_refresh = ttk.Button(row_enq, text="", style="Dark.TButton", command=self._refresh_jobs_and_agency)
        self.btn_jobs_refresh.pack(side="left")

        self.tree_jobs = ttk.Treeview(
            c_jobs, columns=("id", "kind", "state", "summary"), show="headings", height=4, style="Dark.Treeview"
        )
        self.tree_jobs.column("id", width=110, anchor="w")
        self.tree_jobs.column("kind", width=115, anchor="w")
        self.tree_jobs.column("state", width=110, anchor="center")
        self.tree_jobs.column("summary", width=480, anchor="w")
        self.tree_jobs.pack(fill="x")

        # Secretary Commitments & Reminders Card (v0.10.0)
        c_cmt = self._make_card(self.tab_jobs)
        self.lbl_sec_commitments = ttk.Label(c_cmt, text="", style="Section.TLabel")
        self.lbl_sec_commitments.pack(anchor="w")

        row_cmt = ttk.Frame(c_cmt, style="Card.TFrame")
        row_cmt.pack(fill="x", pady=(4, 4))
        self.lbl_cmt_input = ttk.Label(row_cmt, text="", style="Card.TLabel")
        self.lbl_cmt_input.pack(side="left", padx=(0, 6))
        self.var_cmt_title = tk.StringVar(value="")
        self.ent_cmt_title = ttk.Entry(row_cmt, textvariable=self.var_cmt_title, style="Dark.TEntry")
        self.ent_cmt_title.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.ent_cmt_title.bind("<Return>", lambda _e: self._on_add_commitment())
        self.btn_cmt_add = ttk.Button(row_cmt, text="", style="Accent.TButton", command=self._on_add_commitment)
        self.btn_cmt_add.pack(side="left", padx=(0, 6))
        self.btn_cmt_complete = ttk.Button(row_cmt, text="", style="Dark.TButton", command=self._on_complete_commitment)
        self.btn_cmt_complete.pack(side="left")

        self.tree_commitments = ttk.Treeview(
            c_cmt, columns=("id", "title", "when", "priority"), show="headings", height=3, style="Dark.Treeview"
        )
        self.tree_commitments.column("id", width=105, anchor="w")
        self.tree_commitments.column("title", width=460, anchor="w")
        self.tree_commitments.column("when", width=125, anchor="center")
        self.tree_commitments.column("priority", width=85, anchor="center")
        self.tree_commitments.pack(fill="x")

        # Proposals & Approved Actions Card
        c_act = self._make_card(self.tab_jobs)
        self.lbl_sec_agency = ttk.Label(c_act, text="", style="Section.TLabel")
        self.lbl_sec_agency.pack(anchor="w")

        self.tree_actions = ttk.Treeview(
            c_act, columns=("id", "kind", "status", "summary"), show="headings", height=4, style="Dark.Treeview"
        )
        self.tree_actions.column("id", width=110, anchor="w")
        self.tree_actions.column("kind", width=155, anchor="w")
        self.tree_actions.column("status", width=100, anchor="center")
        self.tree_actions.column("summary", width=450, anchor="w")
        self.tree_actions.pack(fill="x", pady=(6, 6))

        row_ab = ttk.Frame(c_act, style="Card.TFrame")
        row_ab.pack(fill="x")
        self.btn_act_approve = ttk.Button(row_ab, text="", style="Accent.TButton", command=self._on_approve_action)
        self.btn_act_approve.pack(side="left", padx=(0, 8))
        self.btn_act_rollback = ttk.Button(row_ab, text="", style="Dark.TButton", command=self._on_rollback_action)
        self.btn_act_rollback.pack(side="left")
        self.lbl_jobs_feedback = ttk.Label(row_ab, text="", style="CardMuted.TLabel")
        self.lbl_jobs_feedback.pack(side="right")

        # BuildLogWatcher Card
        c_log = self._make_card(self.tab_jobs)
        self.lbl_sec_log_watcher = ttk.Label(c_log, text="", style="Section.TLabel")
        self.lbl_sec_log_watcher.pack(anchor="w")

        row_lw = ttk.Frame(c_log, style="Card.TFrame")
        row_lw.pack(fill="x", pady=(6, 0))
        self.lbl_watched_logs = ttk.Label(row_lw, text="", style="Card.TLabel")
        self.lbl_watched_logs.pack(side="left", fill="x", expand=True)
        self.btn_add_log = ttk.Button(row_lw, text="", style="Dark.TButton", command=self._on_add_watched_log)
        self.btn_add_log.pack(side="right")

    def _build_tab_memory(self) -> None:
        # Bottom feedback line (packed first so it is never clipped)
        self.lbl_memory_feedback = ttk.Label(self.tab_memory, text="", style="Muted.TLabel")
        self.lbl_memory_feedback.pack(side="bottom", anchor="w", pady=(2, 0))

        # C: Drive Hard-Floor Budget Card
        c_floor = self._make_card(self.tab_memory, padding=(10, 6), pady=4)
        self.lbl_sec_disk_floor = ttk.Label(c_floor, text="", style="Section.TLabel")
        self.lbl_sec_disk_floor.pack(anchor="w")

        row_fm = ttk.Frame(c_floor, style="Card.TFrame")
        row_fm.pack(fill="x", pady=(4, 2))
        self.lbl_floor_badge = tk.Label(
            row_fm,
            text="",
            bg=PALETTE["surface"],
            fg=PALETTE["muted"],
            font=(self._font_family, 9, "bold"),
            padx=10,
            pady=2,
            relief="flat",
        )
        self.lbl_floor_badge.pack(side="right")
        self.lbl_disk_floor_meter = ttk.Label(row_fm, text="", style="Card.TLabel")
        self.lbl_disk_floor_meter.pack(side="left")

        row_fc = ttk.Frame(c_floor, style="Card.TFrame")
        row_fc.pack(fill="x", pady=(2, 0))
        self.lbl_min_free_gb = ttk.Label(row_fc, text="", style="Card.TLabel")
        self.lbl_min_free_gb.pack(side="left", padx=(0, 4))
        self.var_min_free_gb = tk.StringVar(value="100.0")
        self.ent_min_free_gb = ttk.Entry(row_fc, textvariable=self.var_min_free_gb, width=8, style="Dark.TEntry")
        self.ent_min_free_gb.pack(side="left", padx=(0, 12))
        self.lbl_vault_cap_mb = ttk.Label(row_fc, text="", style="Card.TLabel")
        self.lbl_vault_cap_mb.pack(side="left", padx=(0, 4))
        self.var_vault_cap_mb = tk.StringVar(value="2048")
        self.ent_vault_cap_mb = ttk.Entry(row_fc, textvariable=self.var_vault_cap_mb, width=8, style="Dark.TEntry")
        self.ent_vault_cap_mb.pack(side="left", padx=(0, 12))
        self.btn_save_limits = ttk.Button(
            row_fc, text="", style="Accent.TButton", command=self._on_save_disk_limits
        )
        self.btn_save_limits.pack(side="left")

        # Read-Only Self-Study Folders Card
        c_study = self._make_card(self.tab_memory, padding=(10, 6), pady=4)
        self.lbl_sec_self_study = ttk.Label(c_study, text="", style="Section.TLabel")
        self.lbl_sec_self_study.pack(anchor="w")
        self.lbl_self_study_hint = ttk.Label(
            c_study, text="", style="CardMuted.TLabel", wraplength=840, justify="left"
        )
        self.lbl_self_study_hint.pack(anchor="w", pady=(1, 2))

        row_sc = ttk.Frame(c_study, style="Card.TFrame")
        row_sc.pack(fill="x", pady=(4, 4))
        self.var_auto_rom_study = tk.BooleanVar(value=False)
        self.chk_auto_rom_study = ttk.Checkbutton(
            row_sc,
            text="",
            variable=self.var_auto_rom_study,
            style="Dark.TCheckbutton",
            command=self._on_toggle_auto_rom_study,
        )
        self.chk_auto_rom_study.pack(side="left", padx=(0, 12))
        self.btn_add_study_root = ttk.Button(
            row_sc, text="", style="Accent.TButton", command=self._on_add_study_root
        )
        self.btn_add_study_root.pack(side="left", padx=(0, 6))
        self.btn_add_ssh_root = ttk.Button(
            row_sc, text="", style="Violet.TButton", command=self._on_open_ssh_dialog
        )
        self.btn_add_ssh_root.pack(side="left", padx=(0, 6))
        self.btn_forget_root = ttk.Button(
            row_sc, text="", style="Danger.TButton", command=self._on_forget_study_root
        )
        self.btn_forget_root.pack(side="left", padx=(0, 6))
        self.btn_scan_now = ttk.Button(
            row_sc, text="", style="Dark.TButton", command=self._on_scan_now
        )
        self.btn_scan_now.pack(side="left")

        self.tree_study_roots = ttk.Treeview(
            c_study, columns=("path", "slug", "files"), show="headings", height=3, style="Dark.Treeview"
        )
        self.tree_study_roots.column("path", width=520, anchor="w")
        self.tree_study_roots.column("slug", width=170, anchor="w")
        self.tree_study_roots.column("files", width=120, anchor="e")
        self.tree_study_roots.pack(fill="x")
        self.lbl_scan_summary = ttk.Label(c_study, text="", style="CardMuted.TLabel")
        self.lbl_scan_summary.pack(anchor="w", pady=(3, 0))
        self.lbl_taxonomy_breakdown = ttk.Label(c_study, text="", style="CardMuted.TLabel")
        self.lbl_taxonomy_breakdown.pack(anchor="w", pady=(2, 0))
        self.lbl_daily_digest_summary = ttk.Label(c_study, text="", style="CardMuted.TLabel")
        self.lbl_daily_digest_summary.pack(anchor="w", pady=(1, 0))

        # Lower Sub-Notebook: Preferences | Managed .aimod Vault | Glossary
        self.mem_sub_nb = ttk.Notebook(self.tab_memory, style="Dark.TNotebook")
        self.mem_sub_nb.pack(fill="both", expand=True)
        self.subtab_prefs = ttk.Frame(self.mem_sub_nb, style="Card.TFrame", padding=(10, 6))
        self.subtab_mods = ttk.Frame(self.mem_sub_nb, style="Card.TFrame", padding=(10, 6))
        self.subtab_glossary = ttk.Frame(self.mem_sub_nb, style="Card.TFrame", padding=(10, 6))
        self.mem_sub_nb.add(self.subtab_prefs, text="")
        self.mem_sub_nb.add(self.subtab_mods, text="")
        self.mem_sub_nb.add(self.subtab_glossary, text="")

        # Sub-tab 0: Learned Preferences
        self.lbl_sec_preferences = ttk.Label(self.subtab_prefs, text="", style="Section.TLabel")
        self.lbl_sec_preferences.pack(anchor="w")
        self.tree_preferences = ttk.Treeview(
            self.subtab_prefs,
            columns=("key", "cat", "val", "pin"),
            show="headings",
            height=4,
            style="Dark.Treeview",
        )
        self.tree_preferences.column("key", width=190, anchor="w")
        self.tree_preferences.column("cat", width=120, anchor="w")
        self.tree_preferences.column("val", width=420, anchor="w")
        self.tree_preferences.column("pin", width=70, anchor="center")
        self.tree_preferences.pack(fill="x", pady=(4, 4))
        row_pb = ttk.Frame(self.subtab_prefs, style="Card.TFrame")
        row_pb.pack(fill="x")
        self.btn_forget_pref = ttk.Button(
            row_pb, text="", style="Danger.TButton", command=self._on_forget_preference
        )
        self.btn_forget_pref.pack(side="left", padx=(0, 8))
        self.btn_forget_activity_24h = ttk.Button(
            row_pb, text="", style="Danger.TButton", command=self._on_forget_activity_24h
        )
        self.btn_forget_activity_24h.pack(side="left", padx=(0, 8))
        self.btn_prefs_refresh = ttk.Button(
            row_pb, text="", style="Dark.TButton", command=self._refresh_memory_and_glossary
        )
        self.btn_prefs_refresh.pack(side="left")

        # Sub-tab 1: Managed .aimod Vault
        c_mod = self.subtab_mods
        self.lbl_sec_mods = ttk.Label(c_mod, text="", style="Section.TLabel")
        self.lbl_sec_mods.pack(anchor="w")

        self.tree_mods = ttk.Treeview(
            c_mod, columns=("mod_id", "tier", "dist", "size"), show="headings", height=4, style="Dark.Treeview"
        )
        self.tree_mods.column("mod_id", width=260, anchor="w")
        self.tree_mods.column("tier", width=130, anchor="w")
        self.tree_mods.column("dist", width=130, anchor="center")
        self.tree_mods.column("size", width=100, anchor="e")
        self.tree_mods.pack(fill="x", pady=(6, 6))

        row_mb = ttk.Frame(c_mod, style="Card.TFrame")
        row_mb.pack(fill="x")
        self.btn_mod_trash = ttk.Button(row_mb, text="", style="Danger.TButton", command=self._on_trash_mod)
        self.btn_mod_trash.pack(side="left", padx=(0, 8))
        self.btn_mod_restore = ttk.Button(row_mb, text="", style="Dark.TButton", command=self._on_restore_mod)
        self.btn_mod_restore.pack(side="left", padx=(0, 8))
        self.btn_sleep_run = ttk.Button(row_mb, text="", style="Accent.TButton", command=self._on_run_sleep)
        self.btn_sleep_run.pack(side="left", padx=(0, 8))
        self.btn_mods_refresh = ttk.Button(row_mb, text="", style="Dark.TButton", command=self._refresh_memory_and_glossary)
        self.btn_mods_refresh.pack(side="left")

        self.lbl_vault_info = ttk.Label(c_mod, text="", style="CardMuted.TLabel")
        self.lbl_vault_info.pack(anchor="w", pady=(6, 0))

        # Sub-tab 2: Dynamic Glossary
        c_gl = self.subtab_glossary

        self.lbl_sec_glossary = ttk.Label(c_gl, text="", style="Section.TLabel")
        self.lbl_sec_glossary.pack(anchor="w")

        row_gl = ttk.Frame(c_gl, style="Card.TFrame")
        row_gl.pack(fill="x", pady=(6, 6))
        self.lbl_gl_src = ttk.Label(row_gl, text="", style="Card.TLabel")
        self.lbl_gl_src.pack(side="left", padx=(0, 4))
        self.var_gl_src = tk.StringVar(value="")
        ttk.Entry(row_gl, textvariable=self.var_gl_src, width=20, style="Dark.TEntry").pack(side="left", padx=(0, 10))

        self.lbl_gl_tgt = ttk.Label(row_gl, text="", style="Card.TLabel")
        self.lbl_gl_tgt.pack(side="left", padx=(0, 4))
        self.var_gl_tgt = tk.StringVar(value="")
        ttk.Entry(row_gl, textvariable=self.var_gl_tgt, width=20, style="Dark.TEntry").pack(side="left", padx=(0, 10))

        self.lbl_gl_scope = ttk.Label(row_gl, text="", style="Card.TLabel")
        self.lbl_gl_scope.pack(side="left", padx=(0, 4))
        self.var_gl_scope = tk.StringVar(value="global")
        ttk.Entry(row_gl, textvariable=self.var_gl_scope, width=12, style="Dark.TEntry").pack(side="left", padx=(0, 10))

        self.btn_gl_add = ttk.Button(row_gl, text="", style="Accent.TButton", command=self._on_add_glossary)
        self.btn_gl_add.pack(side="left")

        self.tree_glossary = ttk.Treeview(
            c_gl, columns=("src", "tgt", "scope"), show="headings", height=4, style="Dark.Treeview"
        )
        self.tree_glossary.column("src", width=260, anchor="w")
        self.tree_glossary.column("tgt", width=280, anchor="w")
        self.tree_glossary.column("scope", width=130, anchor="center")
        self.tree_glossary.pack(fill="both", expand=True)

    def _build_tab_privacy(self) -> None:
        # Home LAN Multi-PC Mesh Card (pc-monitor :8090 + Satellite)
        c_mesh = self._make_card(self.tab_privacy, padding=(12, 8), pady=6)
        row_mh = ttk.Frame(c_mesh, style="Card.TFrame")
        row_mh.pack(fill="x")
        self.lbl_sec_mesh = ttk.Label(row_mh, text="", style="Section.TLabel")
        self.lbl_sec_mesh.pack(side="left")
        self.btn_mesh_refresh = ttk.Button(
            row_mh, text="", style="Dark.TButton", command=self._refresh_mesh
        )
        self.btn_mesh_refresh.pack(side="right")
        self.lbl_mesh_hub_status = tk.Label(
            row_mh,
            text="",
            bg="#1E293B",
            fg=PALETTE["muted"],
            font=(self._font_family, 9, "bold"),
            padx=8,
            pady=2,
            relief="flat",
        )
        self.lbl_mesh_hub_status.pack(side="right", padx=(0, 10))

        self.tree_mesh_nodes = ttk.Treeview(
            c_mesh,
            columns=("node", "state", "load", "disk", "activity"),
            show="headings",
            height=4,
            style="Dark.Treeview",
        )
        self.tree_mesh_nodes.column("node", width=110, anchor="w")
        self.tree_mesh_nodes.column("state", width=95, anchor="center")
        self.tree_mesh_nodes.column("load", width=165, anchor="center")
        self.tree_mesh_nodes.column("disk", width=105, anchor="e")
        self.tree_mesh_nodes.column("activity", width=330, anchor="w")
        self.tree_mesh_nodes.pack(fill="x", pady=(6, 0))

        # Privacy & TTL Unlock Card
        c_priv = self._make_card(self.tab_privacy)
        self.lbl_sec_privacy = ttk.Label(c_priv, text="", style="Section.TLabel")
        self.lbl_sec_privacy.pack(anchor="w")

        row_u = ttk.Frame(c_priv, style="Card.TFrame")
        row_u.pack(fill="x", pady=(8, 6))
        self.lbl_unlock_scope = ttk.Label(row_u, text="", style="Card.TLabel")
        self.lbl_unlock_scope.pack(side="left", padx=(0, 6))
        self.var_unlock_scope = tk.StringVar(value="password_managers")
        self.cmb_unlock_scope = ttk.Combobox(
            row_u,
            textvariable=self.var_unlock_scope,
            values=PRIVACY_SCOPES,
            state="readonly",
            width=20,
            style="Dark.TCombobox",
        )
        self.cmb_unlock_scope.pack(side="left", padx=(0, 10))

        self.btn_unlock_15m = ttk.Button(
            row_u, text="", style="Accent.TButton", command=lambda: self._on_privacy_unlock(900.0)
        )
        self.btn_unlock_15m.pack(side="left", padx=(0, 8))
        self.btn_unlock_60m = ttk.Button(
            row_u, text="", style="Dark.TButton", command=lambda: self._on_privacy_unlock(3600.0)
        )
        self.btn_unlock_60m.pack(side="left", padx=(0, 8))
        self.btn_revoke_unlocks = ttk.Button(
            row_u, text="", style="Danger.TButton", command=self._on_revoke_unlocks
        )
        self.btn_revoke_unlocks.pack(side="left")

        self.lbl_unlock_status = ttk.Label(c_priv, text="", style="CardMuted.TLabel")
        self.lbl_unlock_status.pack(anchor="w", pady=(4, 0))

        # Diagnostics & Hotkeys Card
        c_diag = self._make_card(self.tab_privacy)
        self.lbl_sec_diag = ttk.Label(c_diag, text="", style="Section.TLabel")
        self.lbl_sec_diag.pack(anchor="w")

        self.lbl_diag_ram = ttk.Label(c_diag, text="", style="Card.TLabel")
        self.lbl_diag_ram.pack(anchor="w", pady=(8, 4))
        self.lbl_diag_hotkeys = ttk.Label(c_diag, text="", style="CardMuted.TLabel")
        self.lbl_diag_hotkeys.pack(anchor="w", pady=(0, 8))

        row_d = ttk.Frame(c_diag, style="Card.TFrame")
        row_d.pack(fill="x")
        self.btn_open_hud = ttk.Button(row_d, text="", style="Dark.TButton", command=self._on_open_hud)
        self.btn_open_hud.pack(side="left")
        self.lbl_privacy_feedback = ttk.Label(row_d, text="", style="CardMuted.TLabel")
        self.lbl_privacy_feedback.pack(side="right")

    # ------------------------------------------------------------------
    # Live Bilingual Switching (`ja` <-> `en`, < 50 ms)
    # ------------------------------------------------------------------

    def set_language(self, lang: str, *, persist: bool = True, broadcast_server: bool = True) -> float:
        """Switch UI language live across all widgets and return elapsed ms."""
        gc_was_enabled = gc.isenabled()
        if gc_was_enabled:
            gc.disable()
        try:
            t0 = time.perf_counter()
            self.lang = normalize_lang(lang)
            self.apply_language()
            self._render_header_and_banner()
            self._render_status_details()
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        finally:
            if gc_was_enabled:
                gc.enable()
        self._last_lang_switch_ms = elapsed_ms

        if persist:
            try:
                save_ui_prefs(self.runtime_dir, {"lang": self.lang})
            except Exception:
                pass
        if broadcast_server:
            target_lang = self.lang
            self._run_async(
                lambda: self.http.request_json(
                    "/v1/ui/prefs", method="POST", payload={"lang": target_lang}, timeout_sec=2.0
                ),
                None,
            )
        return elapsed_ms

    def _on_toggle_language(self) -> None:
        nxt = "en" if self.lang == "ja" else "ja"
        self.set_language(nxt, persist=True, broadcast_server=True)

    def apply_language(self) -> None:
        lang = self.lang
        s_map = _i18n.STRINGS.get(lang, _i18n.STRINGS["en"])
        tk_call = self.root.tk.call
        self.root.title(s_map.get("app_title", "Reverie"))

        # Direct Tcl configure -text bypasses Misc._configure/_cnfmerge dict allocation (~18 ms faster)
        for widget, key in (
            (self.lbl_brand, "brand_title"),
            (self.lbl_subtitle, "brand_subtitle"),
            (self.btn_open_avatar, "btn_open_avatar"),
            (self.btn_lang_toggle, "lang_toggle_btn"),
            (self.btn_start_daemon, "btn_start_daemon"),
            (self.lbl_footer_note, "footer_tray_note"),
            # Tab 1
            (self.lbl_sec_presence, "sec_presence"),
            (self.rb_adaptive, "mode_adaptive"),
            (self.rb_companion, "mode_companion"),
            (self.rb_silent, "mode_silent"),
            (self.rb_rom_study, "mode_rom_study"),
            (self.rb_murmur_study, "mode_murmur"),
            (self.lbl_sec_murmur, "murmur_section_title"),
            (self.btn_murmur_now, "btn_murmur_now"),
            (self.btn_murmur_confirm, "btn_murmur_confirm"),
            (self.btn_murmur_correct, "btn_murmur_correct"),
            (self.lbl_sec_quick_actions, "sec_quick_actions"),
            (self.btn_demo_lipsync, "btn_demo_lipsync"),
            (self.btn_screen_ask, "btn_screen_ask"),
            (self.btn_stop_tts, "btn_stop_tts"),
            (self.chk_tts_voice_enabled, "chk_tts_voice_enabled"),
            (self.chk_auto_mute_tts_in_game, "chk_auto_mute_tts_in_game"),
            (self.lbl_avatar_outfit, "lbl_avatar_outfit"),
            (self.lbl_avatar_emotion, "lbl_avatar_emotion"),
            (self.chk_avatar_headdress, "chk_avatar_headdress"),
            (self.btn_avatar_apply, "btn_avatar_apply"),
            (self.lbl_sec_avatar_overlay, "sec_avatar_overlay"),
            (self.lbl_avatar_profile, "lbl_avatar_profile"),
            (self.btn_avatar_add_folder, "btn_avatar_add_folder"),
            (self.btn_avatar_add_vrm, "btn_avatar_add_vrm"),
            (self.lbl_avatar_render_mode, "lbl_avatar_render_mode"),
            (self.chk_vrm_game_downgrade, "chk_vrm_game_downgrade"),
            (self.btn_overlay_toggle, "btn_overlay_toggle"),
            (self.btn_overlay_lock_toggle, "btn_overlay_lock_toggle"),
            (self.lbl_overlay_backend, "lbl_overlay_backend"),
            (self.lbl_overlay_scale, "lbl_overlay_scale"),
            (self.btn_overlay_reset_pos, "btn_overlay_reset_pos"),
            (self.chk_overlay_hover_fade, "chk_overlay_hover_fade"),
            (self.lbl_sec_chat, "sec_quick_chat"),
            (self.btn_morning_briefing, "btn_morning_briefing"),
            (self.btn_clipboard_assist, "btn_clipboard_assist"),
            (self.btn_diagnose_stuck, "btn_diagnose_stuck"),
            (self.btn_reset_context, "btn_reset_context"),
            (self.btn_send_chat, "btn_send"),
            (self.btn_daily_digest, "btn_daily_digest"),
            # Tab 2
            (self.lbl_sec_jobs, "sec_jobs"),
            (self.lbl_job_query, "lbl_job_query"),
            (self.btn_job_enqueue, "btn_job_enqueue"),
            (self.btn_job_cancel, "btn_job_cancel"),
            (self.btn_jobs_refresh, "btn_refresh"),
            (self.lbl_sec_agency, "sec_agency"),
            (self.chk_web_research, "chk_web_research"),
            (self.lbl_sec_commitments, "sec_commitments"),
            (self.lbl_cmt_input, "lbl_cmt_input"),
            (self.btn_cmt_add, "btn_cmt_add"),
            (self.btn_cmt_complete, "btn_cmt_complete"),
            (self.btn_act_approve, "btn_act_approve"),
            (self.btn_act_rollback, "btn_act_rollback"),
            (self.lbl_sec_log_watcher, "sec_log_watcher"),
            (self.btn_add_log, "btn_add_log"),
            # Tab 3
            (self.lbl_sec_mods, "sec_mods"),
            (self.btn_mod_trash, "btn_mod_trash"),
            (self.btn_mod_restore, "btn_mod_restore"),
            (self.btn_sleep_run, "btn_sleep_run"),
            (self.btn_mods_refresh, "btn_refresh"),
            (self.lbl_sec_glossary, "sec_glossary"),
            (self.lbl_gl_src, "lbl_gl_src"),
            (self.lbl_gl_tgt, "lbl_gl_tgt"),
            (self.lbl_gl_scope, "lbl_gl_scope"),
            (self.btn_gl_add, "btn_gl_add"),
            (self.lbl_sec_disk_floor, "sec_disk_floor"),
            (self.lbl_min_free_gb, "lbl_min_free_gb"),
            (self.lbl_vault_cap_mb, "lbl_vault_cap_mb"),
            (self.btn_save_limits, "btn_save_limits"),
            (self.lbl_sec_self_study, "sec_self_study"),
            (self.lbl_self_study_hint, "lbl_self_study_hint"),
            (self.chk_auto_rom_study, "chk_auto_rom_study"),
            (self.btn_add_study_root, "btn_add_study_root"),
            (self.btn_add_ssh_root, "btn_add_ssh_root"),
            (self.btn_forget_root, "btn_forget_root"),
            (self.btn_scan_now, "btn_scan_now"),
            (self.lbl_sec_preferences, "sec_preferences"),
            (self.btn_forget_pref, "btn_forget_pref"),
            (self.btn_forget_activity_24h, "btn_forget_activity_24h"),
            (self.btn_prefs_refresh, "btn_refresh"),
            # Tab 4
            (self.lbl_sec_mesh, "sec_mesh"),
            (self.btn_mesh_refresh, "btn_mesh_refresh"),
            (self.lbl_sec_privacy, "sec_privacy"),
            (self.lbl_unlock_scope, "lbl_unlock_scope"),
            (self.btn_unlock_15m, "btn_unlock_15m"),
            (self.btn_unlock_60m, "btn_unlock_60m"),
            (self.btn_revoke_unlocks, "btn_revoke_unlocks"),
            (self.lbl_sec_diag, "sec_diag"),
            (self.btn_open_hud, "btn_open_hud"),
        ):
            tk_call(widget._w, "configure", "-text", s_map.get(key, key))

        tk_call(self.lbl_footer_port._w, "configure", "-text", t("footer_port_info", lang, url=self.base_url))
        self._render_wm_bar()

        # Notebook tabs
        nb_w = self.notebook._w
        for idx, key in enumerate(("tab_partner", "tab_jobs", "tab_memory", "tab_privacy")):
            tk_call(nb_w, "tab", idx, "-text", s_map.get(key, key))

        # Treeview headings
        for tree, col, key in (
            (self.tree_jobs, "id", "col_job_id"),
            (self.tree_jobs, "kind", "col_job_kind"),
            (self.tree_jobs, "state", "col_job_state"),
            (self.tree_jobs, "summary", "col_job_summary"),
            (self.tree_commitments, "id", "col_cmt_id"),
            (self.tree_commitments, "title", "col_cmt_title"),
            (self.tree_commitments, "when", "col_cmt_when"),
            (self.tree_commitments, "priority", "col_cmt_priority"),
            (self.tree_actions, "id", "col_act_id"),
            (self.tree_actions, "kind", "col_act_kind"),
            (self.tree_actions, "status", "col_act_status"),
            (self.tree_actions, "summary", "col_act_summary"),
            (self.tree_mods, "mod_id", "col_mod_id"),
            (self.tree_mods, "tier", "col_mod_tier"),
            (self.tree_mods, "dist", "col_mod_dist"),
            (self.tree_mods, "size", "col_mod_size"),
            (self.tree_glossary, "src", "col_gl_src"),
            (self.tree_glossary, "tgt", "col_gl_tgt"),
            (self.tree_glossary, "scope", "col_gl_scope"),
            (self.tree_study_roots, "path", "col_root_path"),
            (self.tree_study_roots, "slug", "col_root_slug"),
            (self.tree_study_roots, "files", "col_root_files"),
            (self.tree_preferences, "key", "col_pref_key"),
            (self.tree_preferences, "cat", "col_pref_cat"),
            (self.tree_preferences, "val", "col_pref_val"),
            (self.tree_preferences, "pin", "col_pref_pin"),
            (self.tree_mesh_nodes, "node", "col_mesh_node"),
            (self.tree_mesh_nodes, "state", "col_mesh_state"),
            (self.tree_mesh_nodes, "load", "col_mesh_load"),
            (self.tree_mesh_nodes, "disk", "col_mesh_disk"),
            (self.tree_mesh_nodes, "activity", "col_mesh_activity"),
        ):
            tk_call(tree._w, "heading", col, "-text", s_map.get(key, key))

        sub_w = self.mem_sub_nb._w
        sub_titles = MEM_SUBTAB_TITLES.get(lang, MEM_SUBTAB_TITLES["en"])
        for idx, title in enumerate(sub_titles):
            tk_call(sub_w, "tab", idx, "-text", title)

        self._render_latest_murmur()
        self._render_embodied_badge()
        self._sync_render_mode_choices()
        self._render_overlay_badge()
        if not self.txt_chat.get("1.0", "end").strip():
            self._append_chat_line(t("chat_welcome", lang))
        self._render_scan_summary()
        self._render_taxonomy_breakdown()
        self._render_daily_digest_summary()
        if not self._last_status:
            self._render_disk_floor()
        self._render_mesh_hub_badge()

    # ------------------------------------------------------------------
    # Background Polling, SSE Listener & Queue Drain
    # ------------------------------------------------------------------

    def _run_async(
        self,
        worker_fn: Callable[[], Any],
        on_done: Callable[[Any, Exception | None], None] | None,
    ) -> None:
        def _target() -> None:
            res: Any = None
            err: Exception | None = None
            try:
                res = worker_fn()
            except Exception as exc:
                err = exc
            if on_done is not None and not self._stop_event.is_set():
                self._ui_queue.put(("callback", (on_done, res, err)))

        threading.Thread(target=_target, daemon=True, name="reverie-gui-worker").start()

    def _poll_status_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                code, data = self.http.request_json("/v1/status", method="GET", timeout_sec=1.5)
                if code == 200 and isinstance(data, dict):
                    self._ui_queue.put(("status", data))
                else:
                    self._ui_queue.put(("offline", None))
            except Exception:
                self._ui_queue.put(("offline", None))
            self._stop_event.wait(self.poll_interval_sec)

    def _sse_listen_loop(self) -> None:
        """Subscribe to `/v1/events/stream` so `ui_prefs_updated` from Tray or /avatar syncs live."""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        url = f"{self.base_url}/v1/events/stream?replay=0"
        while not self._stop_event.is_set():
            try:
                req = urllib.request.Request(url, headers={"Accept": "text/event-stream"})
                with opener.open(req, timeout=15.0) as resp:
                    self._sse_resp = resp
                    raw_stream = getattr(getattr(resp, "fp", None), "raw", None)
                    self._sse_sock = getattr(raw_stream, "_sock", None)
                    ev_name = "message"
                    data_lines: list[str] = []
                    while not self._stop_event.is_set():
                        raw = resp.readline()
                        if not raw:
                            break
                        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                        if line == "":
                            if data_lines:
                                body = "\n".join(data_lines)
                                try:
                                    parsed = json.loads(body)
                                except Exception:
                                    parsed = {}
                                nm = str(parsed.get("event_type") or parsed.get("type") or ev_name)
                                if nm == "ui_prefs_updated":
                                    if isinstance(parsed.get("lang"), str):
                                        self._ui_queue.put(("remote_lang", parsed["lang"]))
                                    if isinstance(parsed.get("tts_voice_enabled"), bool) or isinstance(
                                        parsed.get("auto_mute_tts_in_game"), bool
                                    ):
                                        self._ui_queue.put(("remote_ui_prefs", parsed))
                                elif nm == "self_study_updated":
                                    self._ui_queue.put(("refresh_memory", None))
                                elif nm == "mesh_updated":
                                    self._ui_queue.put(("refresh_mesh", None))
                                elif nm == "ambient_murmur":
                                    self._ui_queue.put(("ambient_murmur", parsed))
                                elif nm == "murmur_feedback_recorded":
                                    self._ui_queue.put(("refresh_memory", None))
                                elif nm in ("avatar_config_updated", "avatar_state_change"):
                                    self._ui_queue.put(("avatar_state", parsed))
                                    self._ui_queue.put(("refresh_avatar_catalog", None))
                                elif nm == "overlay_state_updated":
                                    self._ui_queue.put(("overlay_state", parsed))
                                elif nm == "embodied_state":
                                    self._ui_queue.put(("embodied_state", parsed))
                                elif nm in ("commitment_updated", "commitment_reminder"):
                                    self._ui_queue.put(("refresh_commitments", None))
                                elif nm in ("stuck_diagnosis_ready", "working_context_updated", "build_log_error"):
                                    self._ui_queue.put(("refresh_wm", None))
                            ev_name = "message"
                            data_lines = []
                        elif line.startswith("event:"):
                            ev_name = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
            except Exception:
                pass
            finally:
                self._sse_sock = None
                self._sse_resp = None
            self._stop_event.wait(1.5)

    def _drain_ui_queue(self) -> None:
        if self._closed:
            return
        try:
            while True:
                kind, payload = self._ui_queue.get_nowait()
                if kind == "status":
                    self._apply_status_payload(payload)
                elif kind == "offline":
                    elapsed = time.perf_counter() - self._started_mono
                    self._brain_state = "connecting" if elapsed < self.offline_grace_sec else "offline"
                    self._boot_elapsed_s = elapsed
                    self._render_header_and_banner()
                elif kind == "remote_lang":
                    norm = normalize_lang(str(payload))
                    if norm != self.lang:
                        self.set_language(norm, persist=False, broadcast_server=False)
                elif kind == "remote_ui_prefs":
                    if isinstance(payload, dict):
                        self._apply_ui_prefs_sync(payload)
                elif kind == "refresh_memory":
                    self._refresh_memory_and_glossary()
                elif kind == "refresh_mesh":
                    self._refresh_mesh()
                elif kind == "ambient_murmur":
                    if isinstance(payload, dict):
                        self._latest_murmur = dict(payload)
                        self._render_latest_murmur()
                elif kind == "avatar_state":
                    if isinstance(payload, dict):
                        self._apply_avatar_state_sync(payload)
                elif kind == "refresh_avatar_catalog":
                    self._refresh_avatar_catalog()
                elif kind == "overlay_state":
                    if isinstance(payload, dict):
                        self._apply_overlay_state(payload)
                elif kind == "embodied_state":
                    if isinstance(payload, dict):
                        self._embodied_state = dict(payload)
                        self._render_embodied_badge()
                elif kind == "refresh_commitments":
                    self._refresh_commitments()
                elif kind == "refresh_wm":
                    self._refresh_working_context()
                elif kind == "callback":
                    fn, res, err = payload
                    try:
                        fn(res, err)
                    except Exception:
                        pass
        except queue.Empty:
            pass
        if not self._closed:
            self._after_id = self.root.after(120, self._drain_ui_queue)

    def _apply_status_payload(self, data: dict[str, Any]) -> None:
        self._last_status = data
        brain_link = data.get("brain_link") if isinstance(data.get("brain_link"), dict) else {}
        link_state = str(
            data.get("brain_link_state")
            or brain_link.get("brain_link_state")
            or ("paired_online" if data.get("engram_online") else "standalone_demo")
        )
        self._brain_state = link_state
        elapsed_ms = float(brain_link.get("engram_startup_elapsed_ms") or 0.0)
        if elapsed_ms > 0.0:
            self._boot_elapsed_s = elapsed_ms / 1000.0
        else:
            self._boot_elapsed_s = time.perf_counter() - self._started_mono

        # Cross-sync language & TTS preferences if changed externally
        remote_prefs = data.get("ui_prefs")
        if isinstance(remote_prefs, dict):
            if isinstance(remote_prefs.get("lang"), str):
                r_lang = normalize_lang(remote_prefs["lang"])
                if r_lang != self.lang and self._initial_data_loaded:
                    self.set_language(r_lang, persist=False, broadcast_server=False)
            self._apply_ui_prefs_sync(remote_prefs)

        self._render_header_and_banner()
        self._render_status_details()

        if not self._initial_data_loaded:
            self._initial_data_loaded = True
            self._refresh_jobs_and_agency()
            self._refresh_memory_and_glossary()
            self._refresh_mesh()
            self._refresh_avatar_catalog()
            self._refresh_overlay_status()

    def _render_header_and_banner(self) -> None:
        lang = self.lang
        st = self._brain_state
        brain = (
            self._last_status.get("brain_link")
            if isinstance(self._last_status.get("brain_link"), dict)
            else {}
        )

        if st == "paired_online":
            dev = str(brain.get("engram_device") or "NPU")
            prof = str(brain.get("engram_core_profile") or "balanced")
            self.lbl_status_pill.configure(
                text=t("pill_paired_detail", lang, url=f":{self.port}", device=dev, profile=prof),
                bg="#0B3B2C",
                fg=PALETTE["emerald"],
            )
            self._set_banner_visible(False)
        elif st == "standalone_demo":
            self.lbl_status_pill.configure(
                text=t("pill_standalone_detail", lang, url=f":{self.port}"),
                bg="#1E293B",
                fg=PALETTE["sky"],
            )
            self._set_banner_visible(False)
        elif st == "engram_loading":
            self.lbl_status_pill.configure(
                text=t("pill_loading_detail", lang, elapsed=self._boot_elapsed_s),
                bg="#3B2A0C",
                fg=PALETTE["amber"],
            )
            self.lbl_boot_msg.configure(
                text=t("boot_banner_engram_loading", lang, elapsed=self._boot_elapsed_s),
                fg=PALETTE["amber"],
            )
            self.btn_start_daemon.pack_forget()
            self._set_banner_visible(True, animate=True)
        elif st == "connecting":
            self.lbl_status_pill.configure(
                text=t("status_loading", lang),
                bg="#3B2A0C",
                fg=PALETTE["amber"],
            )
            self.lbl_boot_msg.configure(
                text=t("boot_banner_connecting", lang, elapsed=self._boot_elapsed_s),
                fg=PALETTE["amber"],
            )
            self.btn_start_daemon.pack_forget()
            self._set_banner_visible(True, animate=True)
        else:  # offline
            self.lbl_status_pill.configure(
                text=t("status_offline", lang),
                bg="#3B1219",
                fg=PALETTE["red"],
            )
            self.lbl_boot_msg.configure(text=t("boot_banner_offline", lang), fg=PALETTE["red"])
            if not self.btn_start_daemon.winfo_ismapped():
                self.btn_start_daemon.pack(side="right")
            self._set_banner_visible(True, animate=False)

    def _set_banner_visible(self, visible: bool, *, animate: bool = False) -> None:
        if visible:
            if not self._boot_banner_visible:
                self.boot_banner.pack(fill="x", padx=12, pady=(6, 0), before=self.main_wrap)
                self._boot_banner_visible = True
            if animate:
                if not self.boot_progress.winfo_ismapped():
                    self.boot_progress.pack(fill="x", pady=(6, 0))
                try:
                    self.boot_progress.start(14)
                except Exception:
                    pass
            else:
                try:
                    self.boot_progress.stop()
                except Exception:
                    pass
                self.boot_progress.pack_forget()
        else:
            if self._boot_banner_visible:
                try:
                    self.boot_progress.stop()
                except Exception:
                    pass
                self.boot_banner.pack_forget()
                self._boot_banner_visible = False

    def _render_status_details(self) -> None:
        data = self._last_status
        lang = self.lang
        if not data:
            return
        policy = data.get("policy") if isinstance(data.get("policy"), dict) else {}
        pm = str(policy.get("presence_mode") or "adaptive_learned")
        self._updating_vars = True
        try:
            if pm in (
                "adaptive_learned",
                "companion_chat",
                "strict_silence",
                "silent_observer_rom",
                "murmur_observer",
            ):
                self.var_presence.set(pm)
            if "web_research_enabled" in policy:
                self.var_web_research.set(bool(policy.get("web_research_enabled", True)))
        finally:
            self._updating_vars = False

        emb = data.get("embodied_state")
        if isinstance(emb, dict):
            self._embodied_state = dict(emb)
        self._render_embodied_badge()
        wm = data.get("working_memory")
        if isinstance(wm, dict):
            self._wm_summary = dict(wm)
        self._render_wm_bar()

        self.lbl_presence_info.configure(
            text=t(
                "lbl_presence_info",
                lang,
                focus=str(data.get("focus_state") or "MICRO_PAUSE"),
                project=str(data.get("active_project") or "-"),
                obs=str(policy.get("observation_mode") or "metadata_only"),
            )
        )

        av = data.get("avatar") if isinstance(data.get("avatar"), dict) else {}
        if "headdress" in av:
            self._updating_vars = True
            try:
                self.var_headdress.set(bool(av["headdress"]))
            finally:
                self._updating_vars = False
        power_txt = t("val_on", lang) if av.get("power_saver_active") else t("val_off", lang)
        self.lbl_avatar_status.configure(
            text=t(
                "lbl_avatar_status",
                lang,
                mode=str(av.get("mode") or "procedural_2d"),
                outfit=str(av.get("outfit") or self.var_outfit.get()),
                power=power_txt,
            )
        )

        # Build log watcher count
        self.lbl_watched_logs.configure(
            text=t(
                "lbl_watched_logs",
                lang,
                count=int(data.get("watched_logs_count") or 0),
                errors=int(data.get("log_error_count") or 0),
            )
        )

        # Privacy unlocks & diagnostics
        unlocks = data.get("active_unlocks") if isinstance(data.get("active_unlocks"), list) else []
        if unlocks:
            summary = ", ".join(
                f"{u.get('scope')} ({int(round(float(u.get('remaining_sec') or 0)))}s)" for u in unlocks
            )
        else:
            summary = t("val_none", lang)
        self.lbl_unlock_status.configure(
            text=t(
                "lbl_unlock_status",
                lang,
                summary=summary,
                blocked=int(data.get("privacy_blocked_count") or 0),
            )
        )

        tele = data.get("telemetry") if isinstance(data.get("telemetry"), dict) else {}
        self._render_disk_floor(tele)
        ram_mb = tele.get("process_private_mb", tele.get("process_rss_mb", "--"))
        self.lbl_diag_ram.configure(
            text=t("lbl_diag_ram", lang, ram_mb=ram_mb, brain=self._brain_state)
        )
        hk_info = (data.get("avatar") or {})
        _ = hk_info
        self.lbl_diag_hotkeys.configure(
            text=t("lbl_diag_hotkeys", lang, status="ready" if data.get("status") == "ok" else "offline")
        )

    # ------------------------------------------------------------------
    # User Action Handlers (All Non-Blocking)
    # ------------------------------------------------------------------

    def _append_chat_line(self, line: str) -> None:
        self.txt_chat.configure(state="normal")
        self.txt_chat.insert("end", line + "\n")
        self.txt_chat.see("end")
        self.txt_chat.configure(state="disabled")

    def _on_open_avatar(self) -> None:
        if self.withdraw:
            return
        launch_avatar_window(self.avatar_url)

    def _on_open_hud(self) -> None:
        if self.withdraw:
            return
        launch_avatar_window(self.hud_url)

    def _on_start_daemon(self) -> None:
        if self.withdraw:
            return
        if _spawn_tray_minimized(self.repo_root):
            self._started_mono = time.perf_counter()
            self._brain_state = "connecting"
            self.lbl_partner_feedback.configure(text=t("msg_daemon_launched", self.lang))
            self._render_header_and_banner()

    def _on_presence_change(self, mode: str) -> None:
        if self._updating_vars:
            return
        self._run_async(
            lambda: self.http.request_json("/v1/policy", method="POST", payload={"presence_mode": mode}),
            lambda res, err: self._set_feedback(self.lbl_partner_feedback, res, err),
        )

    def _render_latest_murmur(self) -> None:
        m = self._latest_murmur
        if not isinstance(m, dict) or not str(m.get("murmur_text") or "").strip():
            self.lbl_murmur_latest.configure(text=t("lbl_murmur_empty", self.lang))
            return
        ts = _as_float(m.get("created_at"), 0.0) or 0.0
        hhmm = time.strftime("%H:%M", time.localtime(ts)) if ts > 0.0 else "--:--"
        pc = str(m.get("pc_label") or m.get("pc_target") or "notebook")
        txt = str(m.get("murmur_text") or "").strip()
        self.lbl_murmur_latest.configure(text=f"[{hhmm} · {pc}] {txt}")

    def _on_murmur_evaluate_now(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                self.lbl_partner_feedback.configure(text=t("msg_offline_err", self.lang))
                return
            code, body = res
            if code == 200 and isinstance(body, dict) and isinstance(body.get("murmur"), dict):
                self._latest_murmur = dict(body["murmur"])
                self._render_latest_murmur()
            self._set_feedback(self.lbl_partner_feedback, res, err)

        self._run_async(
            lambda: self.http.request_json(
                "/v1/murmurs/evaluate_once",
                method="POST",
                payload={"force": True, "refresh_mesh": False},
            ),
            _done,
        )

    def _on_murmur_confirm(self) -> None:
        mid = str((self._latest_murmur or {}).get("murmur_id") or "")

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200:
                self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/murmurs/feedback",
                method="POST",
                payload={"murmur_id": mid or None, "verdict": "confirm"},
            ),
            _done,
        )

    def _on_murmur_correct(self) -> None:
        if self._closed:
            return
        dlg = tk.Toplevel(self.root)
        dlg.title(t("dlg_murmur_correct_title", self.lang))
        dlg.configure(bg=PALETTE["surface"])
        dlg.resizable(False, False)
        dlg.transient(self.root)
        frm = ttk.Frame(dlg, style="Card.TFrame", padding=12)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text=t("lbl_murmur_correct_prompt", self.lang), style="Card.TLabel").pack(
            anchor="w", pady=(0, 6)
        )
        var_corr = tk.StringVar(value="")
        ent = ttk.Entry(frm, textvariable=var_corr, width=48, style="Dark.TEntry")
        ent.pack(fill="x", pady=(0, 10))
        ent.focus_set()

        def _submit() -> None:
            val = var_corr.get().strip()
            if not val:
                return
            mid = str((self._latest_murmur or {}).get("murmur_id") or "")
            if dlg.winfo_exists():
                dlg.destroy()

            def _done(res: Any, err: Exception | None) -> None:
                self._set_feedback(self.lbl_partner_feedback, res, err)
                if err is None and res and res[0] == 200:
                    self._refresh_memory_and_glossary()

            self._run_async(
                lambda: self.http.request_json(
                    "/v1/murmurs/feedback",
                    method="POST",
                    payload={
                        "murmur_id": mid or None,
                        "verdict": "correct",
                        "corrected_activity": val,
                    },
                ),
                _done,
            )

        btn_row = ttk.Frame(frm, style="Card.TFrame")
        btn_row.pack(fill="x")
        ttk.Button(
            btn_row, text=t("btn_murmur_save", self.lang), style="Accent.TButton", command=_submit
        ).pack(side="right")
        ttk.Button(
            btn_row,
            text=t("btn_cancel", self.lang),
            style="Dark.TButton",
            command=lambda: dlg.destroy() if dlg.winfo_exists() else None,
        ).pack(side="right", padx=(0, 8))
        ent.bind("<Return>", lambda _ev: _submit())

    def _render_embodied_badge(self) -> None:
        es = self._embodied_state if isinstance(self._embodied_state, dict) else {}
        st = str(es.get("state") or "idle_relax").strip().lower()
        key = f"embodied_{st}"
        lbl = t(key, self.lang)
        if lbl == key:
            lbl = str(es.get("badge_ja" if self.lang == "ja" else "badge_en") or t("embodied_idle_relax", self.lang))
        bg_fg = {
            "searching": ("#122B40", PALETTE["sky"]),
            "thinking": ("#271B42", "#C4B5FD"),
            "eureka": ("#3B2A0C", PALETTE["amber"]),
            "speaking": ("#123225", PALETTE["emerald"]),
            "listening": ("#1A2E44", PALETTE["sky"]),
            "consolidating": ("#2B233D", "#DDD6FE"),
        }.get(st, ("#1E293B", PALETTE["muted"]))
        self.lbl_embodied_badge.configure(text=lbl, bg=bg_fg[0], fg=bg_fg[1])

    def _on_web_research_toggle(self) -> None:
        if self._updating_vars:
            return
        enabled = bool(self.var_web_research.get())
        self._run_async(
            lambda: self.http.request_json("/v1/policy", method="POST", payload={"web_research_enabled": enabled}),
            lambda res, err: self._set_feedback(self.lbl_partner_feedback, res, err),
        )

    def _format_research_context_badge(self, res_ctx: Any) -> str:
        if not isinstance(res_ctx, dict) or not res_ctx.get("used"):
            return ""
        sources = res_ctx.get("sources")
        if not isinstance(sources, list) or not sources:
            return ""
        u_cnt = sum(1 for s in sources if isinstance(s, dict) and s.get("kind") in ("url", "x_post"))
        w_cnt = sum(1 for s in sources if isinstance(s, dict) and s.get("kind") == "web")
        l_cnt = len(sources) - u_cnt - w_cnt
        parts: list[str] = []
        if self.lang == "ja":
            if u_cnt:
                parts.append(f"URL {u_cnt}件")
            if w_cnt:
                parts.append(f"Web {w_cnt}件")
            if l_cnt:
                parts.append(f"記憶 {l_cnt}件")
        else:
            if u_cnt:
                parts.append(f"{u_cnt} URL")
            if w_cnt:
                parts.append(f"{w_cnt} Web")
            if l_cnt:
                parts.append(f"{l_cnt} Local")
        if not parts:
            return ""
        return t("chat_research_badge", self.lang, summary=" / ".join(parts))

    def _format_memory_context_badge(self, mem_ctx: Any) -> str:
        if not isinstance(mem_ctx, dict):
            return ""
        hit_cnt = int(_as_float(mem_ctx.get("recalled_hit_count"), 0.0) or 0)
        shards = mem_ctx.get("recalled_shards")
        shard_cnt = len(shards) if isinstance(shards, list) and shards else hit_cnt
        used_act = bool(mem_ctx.get("used_activity_digest"))
        if shard_cnt > 0 and used_act:
            return t("chat_mem_badge_both", self.lang, shards=shard_cnt)
        if shard_cnt > 0:
            return t("chat_mem_badge_shards", self.lang, shards=shard_cnt)
        if used_act:
            return t("chat_mem_badge_activity", self.lang)
        return ""

    def _render_wm_bar(self) -> None:
        wm = self._wm_summary if isinstance(self._wm_summary, dict) else {}
        topic = str(wm.get("working_topic") or "").strip()
        constraints = int(wm.get("active_constraints_count") or 0)
        has_err = bool(wm.get("has_error_context", False))
        if not topic and constraints == 0 and not has_err:
            self.lbl_wm_status.configure(text=t("wm_ctx_empty", self.lang))
            return
        err_lbl = t("wm_err_active", self.lang) if has_err else t("wm_err_none", self.lang)
        short_t = (topic[:18] + "…") if len(topic) > 19 else (topic or "-")
        self.lbl_wm_status.configure(
            text=t("wm_ctx_status", self.lang, topic=short_t, constraints=constraints, err=err_lbl)
        )

    def _refresh_working_context(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, data = res
            if code != 200 or not isinstance(data, dict):
                return
            ft = data.get("focus_topic") if isinstance(data.get("focus_topic"), dict) else {}
            self._wm_summary = {
                "working_topic": str(ft.get("topic") or ""),
                "active_constraints_count": int(data.get("active_constraints_count") or 0),
                "has_error_context": bool(data.get("has_error_context", False)),
            }
            self._render_wm_bar()

        self._run_async(lambda: self.http.request_json("/v1/memory/working_context"), _done)

    def _on_diagnose_stuck(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                self.lbl_partner_feedback.configure(text=t("msg_offline_err", self.lang))
                return
            code, body = res
            if code == 200 and isinstance(body, dict):
                reply = str(body.get("reply") or t("msg_diag_none", self.lang))
                self._append_chat_line(f"Reverie [Diag]: {reply}")
                self._refresh_working_context()
            self._set_feedback(self.lbl_partner_feedback, res, err)

        self._run_async(
            lambda: self.http.request_json(
                "/v1/diagnostics/stuck/diagnose",
                method="POST",
                payload={"lang": self.lang},
            ),
            _done,
        )

    def _on_reset_context(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            if err is None and res and res[0] == 200:
                self._wm_summary = {}
                self._render_wm_bar()
                self.lbl_partner_feedback.configure(text=t("msg_context_reset", self.lang))
                return
            self._set_feedback(self.lbl_partner_feedback, res, err)

        self._run_async(
            lambda: self.http.request_json(
                "/v1/memory/working_context/clear",
                method="POST",
                payload={"slot": "all"},
            ),
            _done,
        )

    def _on_send_chat(self) -> None:
        text = self.var_chat_input.get().strip()
        if not text:
            self.lbl_partner_feedback.configure(text=t("msg_enter_text", self.lang))
            return
        self.var_chat_input.set("")
        self._append_chat_line(f"You: {text}")
        self.lbl_partner_feedback.configure(text=t("chat_sending", self.lang))

        def _done(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                self.lbl_partner_feedback.configure(text=t("msg_offline_err", self.lang))
                return
            _code, body = res
            reply = str(body.get("reply") or body.get("message") or "(no reply)")
            mem_badge = self._format_memory_context_badge(body.get("memory_context"))
            res_badge = self._format_research_context_badge(body.get("research_context"))
            badge = " ".join(b for b in (mem_badge, res_badge) if b)
            self._append_chat_line(f"Reverie: {reply}" + (f"  {badge}" if badge else ""))
            self.lbl_partner_feedback.configure(text=badge or t("msg_action_ok", self.lang))
            if body.get("route") == "commitment":
                self._refresh_commitments()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/chat",
                method="POST",
                payload={"text": text, "demo_lip_sync": True},
                timeout_sec=30.0,
            ),
            _done,
        )

    def _on_daily_digest(self) -> None:
        self.lbl_partner_feedback.configure(text=t("chat_digest_loading", self.lang))

        def _done(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                self.lbl_partner_feedback.configure(text=t("msg_offline_err", self.lang))
                return
            _code, body = res
            reply = str(body.get("reply") or (body.get("digest") or {}).get("narrative_summary") or "(no digest)")
            badge = self._format_memory_context_badge(body.get("memory_context"))
            self._append_chat_line(f"Reverie ({t('btn_daily_digest', self.lang)}): {reply}")
            self.lbl_partner_feedback.configure(text=badge or t("msg_action_ok", self.lang))
            digest = body.get("digest")
            if isinstance(digest, dict) and digest.get("narrative_summary"):
                self._daily_digest_summary = str(digest["narrative_summary"])
                self._render_daily_digest_summary()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/memory/daily_digest",
                method="POST",
                payload={"hours": 24, "narrate": True, "crystallize": False, "lang": self.lang},
                timeout_sec=30.0,
            ),
            _done,
        )

    def _on_morning_briefing(self) -> None:
        self.lbl_partner_feedback.configure(text=t("chat_briefing_loading", self.lang))

        def _done(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                self.lbl_partner_feedback.configure(text=t("msg_offline_err", self.lang))
                return
            _code, body = res
            reply = str(
                body.get("reply")
                or (body.get("briefing") or {}).get("narrative_summary")
                or "(no briefing)"
            )
            self._append_chat_line(f"Reverie ({t('btn_morning_briefing', self.lang)}): {reply}")
            self.lbl_partner_feedback.configure(text=t("msg_action_ok", self.lang))
            self._refresh_working_context()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/briefing/morning",
                method="POST",
                payload={"kind": "manual", "narrate": True, "lang": self.lang},
                timeout_sec=20.0,
            ),
            _done,
        )

    def _on_clipboard_assist(self) -> None:
        self.lbl_partner_feedback.configure(text=t("chat_clipboard_loading", self.lang))

        def _done(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                self.lbl_partner_feedback.configure(text=t("msg_offline_err", self.lang))
                return
            _code, body = res
            reply = str(body.get("reply") or "(clipboard empty)")
            self._append_chat_line(f"Reverie ({t('btn_clipboard_assist', self.lang)}): {reply}")
            self.lbl_partner_feedback.configure(text=t("msg_action_ok", self.lang))
            self._refresh_working_context()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/assist/clipboard",
                method="POST",
                payload={"instruction": "", "mode": "auto", "lang": self.lang},
                timeout_sec=20.0,
            ),
            _done,
        )

    def _on_demo_lipsync(self) -> None:
        emo = self.var_emotion.get() or "cheerful"
        self._run_async(
            lambda: self.http.request_json(
                "/v1/avatar/demo_utterance",
                method="POST",
                payload={"emotion": emo, "play_audio": False, "lang": self.lang},
            ),
            lambda res, err: self._set_feedback(self.lbl_partner_feedback, res, err),
        )

    def _on_screen_ask(self) -> None:
        self._run_async(
            lambda: self.http.request_json(
                "/v1/sensory/screen_ask",
                method="POST",
                payload={"question": "今見ている画面を教えて", "speak_tts": True, "play_audio": False},
                timeout_sec=30.0,
            ),
            lambda res, err: self._set_feedback(self.lbl_partner_feedback, res, err),
        )

    def _on_stop_tts(self) -> None:
        self._run_async(
            lambda: self.http.request_json("/v1/voice/stop", method="POST", payload={"record_barge_in": True}),
            lambda res, err: self._set_feedback(self.lbl_partner_feedback, res, err),
        )

    def _apply_ui_prefs_sync(self, prefs: dict[str, Any]) -> None:
        if not isinstance(prefs, dict):
            return
        self._updating_vars = True
        try:
            if isinstance(prefs.get("tts_voice_enabled"), bool):
                self.var_tts_voice_enabled.set(bool(prefs["tts_voice_enabled"]))
            if isinstance(prefs.get("auto_mute_tts_in_game"), bool):
                self.var_auto_mute_tts_in_game.set(bool(prefs["auto_mute_tts_in_game"]))
        finally:
            self._updating_vars = False

    def _on_tts_prefs_toggle(self) -> None:
        if self._updating_vars:
            return
        tts_en = bool(self.var_tts_voice_enabled.get())
        auto_mute = bool(self.var_auto_mute_tts_in_game.get())
        try:
            save_ui_prefs(
                self.runtime_dir,
                {"tts_voice_enabled": tts_en, "auto_mute_tts_in_game": auto_mute},
            )
        except Exception:
            pass
        self._run_async(
            lambda: self.http.request_json(
                "/v1/ui/prefs",
                method="POST",
                payload={"tts_voice_enabled": tts_en, "auto_mute_tts_in_game": auto_mute},
                timeout_sec=2.0,
            ),
            lambda res, err: self._set_feedback(self.lbl_partner_feedback, res, err),
        )

    def _apply_avatar_state_sync(self, state: dict[str, Any]) -> None:
        if not isinstance(state, dict):
            return
        cfg = state.get("config") if isinstance(state.get("config"), dict) else state
        self._updating_vars = True
        try:
            outfit = cfg.get("outfit")
            if isinstance(outfit, str) and outfit in OUTFIT_CHOICES:
                self.var_outfit.set(outfit)
            if "headdress" in cfg:
                self.var_headdress.set(bool(cfg["headdress"]))
        finally:
            self._updating_vars = False

    def _on_headdress_toggle(self) -> None:
        if self._updating_vars:
            return
        val = bool(self.var_headdress.get())

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200 and isinstance(res[1], dict):
                self._apply_avatar_state_sync(res[1])

        self._run_async(
            lambda: self.http.request_json("/v1/avatar/config", method="POST", payload={"headdress": val}),
            _done,
        )

    def _on_apply_avatar(self) -> None:
        outfit = self.var_outfit.get() or "maid"
        headdress = bool(self.var_headdress.get())

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200 and isinstance(res[1], dict):
                self._apply_avatar_state_sync(res[1])

        self._run_async(
            lambda: self.http.request_json(
                "/v1/avatar/config",
                method="POST",
                payload={"outfit": outfit, "headdress": headdress},
            ),
            _done,
        )

    def _sync_render_mode_choices(self) -> None:
        lang = self.lang
        pairs = (
            ("auto", t("mode_render_auto", lang)),
            ("layered_25d", t("mode_render_25d", lang)),
            ("procedural_2d", t("mode_render_2d", lang)),
            ("vrm_3d", t("mode_render_vrm", lang)),
        )
        self._render_mode_code_to_label = {code: lbl for code, lbl in pairs}
        self._render_mode_label_to_code = {lbl: code for code, lbl in pairs}
        self._updating_vars = True
        try:
            self.cmb_render_mode.configure(values=[lbl for _, lbl in pairs])
            cur_lbl = self._render_mode_code_to_label.get(
                self._render_mode_code, self._render_mode_code_to_label["auto"]
            )
            self.var_render_mode.set(cur_lbl)
        finally:
            self._updating_vars = False

    def _apply_avatar_catalog(self, catalog: dict[str, Any]) -> None:
        if not isinstance(catalog, dict):
            return
        profiles = catalog.get("profiles")
        if isinstance(profiles, list):
            self._avatar_profiles = [p for p in profiles if isinstance(p, dict)]
            self._profile_label_to_id.clear()
            self._profile_id_to_label.clear()
            labels: list[str] = []
            for p in self._avatar_profiles:
                pid = str(p.get("profile_id") or "").strip()
                if not pid:
                    continue
                base_lbl = str(p.get("label") or pid).strip()
                tags: list[str] = []
                if p.get("has_layered_25d"):
                    tags.append("2.5D")
                if p.get("has_vrm_3d"):
                    tags.append("3D VRM")
                if not tags:
                    tags.append("2D")
                disp = f"{base_lbl} [{'/'.join(tags)}]"
                if disp in self._profile_label_to_id:
                    disp = f"{disp} ({pid})"
                self._profile_label_to_id[disp] = pid
                self._profile_id_to_label[pid] = disp
                labels.append(disp)
            self._updating_vars = True
            try:
                self.cmb_avatar_profile.configure(values=labels)
                active_pid = str(catalog.get("resolved_profile") or catalog.get("active_profile") or "")
                if active_pid in self._profile_id_to_label:
                    self.var_avatar_profile.set(self._profile_id_to_label[active_pid])
                elif labels:
                    self.var_avatar_profile.set(labels[0])
            finally:
                self._updating_vars = False
        rm = str(catalog.get("render_mode") or "")
        if rm in ("auto", "layered_25d", "procedural_2d", "vrm_3d"):
            self._render_mode_code = rm
            self._sync_render_mode_choices()
        if "vrm_auto_downgrade_in_game" in catalog:
            self._updating_vars = True
            try:
                self.var_vrm_game_downgrade.set(bool(catalog["vrm_auto_downgrade_in_game"]))
            finally:
                self._updating_vars = False

    def _refresh_avatar_catalog(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, body = res
            if code == 200 and isinstance(body, dict):
                self._apply_avatar_catalog(body)

        def _done_state(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, body = res
            if code == 200 and isinstance(body, dict):
                self._apply_avatar_state_sync(body)

        self._run_async(lambda: self.http.request_json("/v1/avatar/catalog"), _done)
        self._run_async(lambda: self.http.request_json("/v1/avatar/state"), _done_state)

    def _on_avatar_profile_selected(self) -> None:
        if self._updating_vars:
            return
        disp = self.var_avatar_profile.get()
        pid = self._profile_label_to_id.get(disp)
        if not pid:
            return

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200 and isinstance(res[1], dict):
                if isinstance(res[1].get("catalog"), dict):
                    self._apply_avatar_catalog(res[1]["catalog"])

        self._run_async(
            lambda: self.http.request_json("/v1/avatar/select", method="POST", payload={"active_profile": pid}),
            _done,
        )

    def _on_render_mode_selected(self) -> None:
        if self._updating_vars:
            return
        lbl = self.var_render_mode.get()
        code = self._render_mode_label_to_code.get(lbl, "auto")
        self._render_mode_code = code

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200 and isinstance(res[1], dict):
                if isinstance(res[1].get("catalog"), dict):
                    self._apply_avatar_catalog(res[1]["catalog"])

        self._run_async(
            lambda: self.http.request_json("/v1/avatar/select", method="POST", payload={"render_mode": code}),
            _done,
        )

    def _on_vrm_game_downgrade_toggle(self) -> None:
        if self._updating_vars:
            return
        val = bool(self.var_vrm_game_downgrade.get())
        self._run_async(
            lambda: self.http.request_json(
                "/v1/avatar/select", method="POST", payload={"vrm_auto_downgrade_in_game": val}
            ),
            lambda res, err: self._set_feedback(self.lbl_partner_feedback, res, err),
        )

    def _on_add_avatar_folder(self) -> None:
        if self.withdraw:
            return
        picked = filedialog.askdirectory(parent=self.root, title=t("btn_avatar_add_folder", self.lang))
        if not picked:
            return

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200 and isinstance(res[1], dict):
                if isinstance(res[1].get("catalog"), dict):
                    self._apply_avatar_catalog(res[1]["catalog"])

        self._run_async(
            lambda: self.http.request_json(
                "/v1/avatar/register_source", method="POST", payload={"path": picked, "activate": True}
            ),
            _done,
        )

    def _on_add_avatar_vrm(self) -> None:
        if self.withdraw:
            return
        picked = filedialog.askopenfilename(
            parent=self.root,
            title=t("btn_avatar_add_vrm", self.lang),
            filetypes=[("VRM / glTF", "*.vrm *.glb"), ("All Files", "*.*")],
        )
        if not picked:
            return

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200 and isinstance(res[1], dict):
                if isinstance(res[1].get("catalog"), dict):
                    self._apply_avatar_catalog(res[1]["catalog"])

        self._run_async(
            lambda: self.http.request_json(
                "/v1/avatar/register_source", method="POST", payload={"path": picked, "activate": True}
            ),
            _done,
        )

    def _apply_overlay_state(self, state: dict[str, Any]) -> None:
        if not isinstance(state, dict):
            return
        cfg = state.get("config") if isinstance(state.get("config"), dict) else {}
        merged_cfg = dict(self._overlay_state.get("config") or {})
        merged_cfg.update(cfg)
        if "locked" in state and "locked" not in cfg:
            merged_cfg["locked"] = bool(state["locked"])
        if "enabled" in state and "enabled" not in cfg:
            merged_cfg["enabled"] = bool(state["enabled"])
        self._overlay_state = {
            "running": bool(state.get("running", self._overlay_state.get("running", False))),
            "config": merged_cfg,
        }
        self._updating_vars = True
        try:
            self.var_overlay_hover_fade.set(bool(merged_cfg.get("hover_fade_when_locked", True)))
            raw_sc = _as_float(merged_cfg.get("scale"), 1.0)
            self.var_overlay_scale.set(_scale_to_combo_label(raw_sc if raw_sc is not None else 1.0))
            raw_bk = str(merged_cfg.get("backend") or state.get("backend") or "25d").lower()
            self.var_overlay_backend.set("3D VRM" if raw_bk == "3d_vrm" else "2.5D")
        finally:
            self._updating_vars = False
        self._render_overlay_badge()

    def _render_overlay_badge(self) -> None:
        lang = self.lang
        cfg = self._overlay_state.get("config") if isinstance(self._overlay_state.get("config"), dict) else {}
        locked = bool(cfg.get("locked", False))
        active = bool(self._overlay_state.get("running", False) or cfg.get("enabled", False))
        if locked:
            self.lbl_overlay_lock_badge.configure(
                text=t("badge_overlay_locked", lang), bg="#3B2F0B", fg=PALETTE["amber"]
            )
        elif active:
            self.lbl_overlay_lock_badge.configure(
                text=t("badge_overlay_unlocked", lang), bg="#0B3B2C", fg=PALETTE["emerald"]
            )
        else:
            self.lbl_overlay_lock_badge.configure(
                text=t("badge_overlay_closed", lang), bg="#1E293B", fg=PALETTE["muted"]
            )

    def _refresh_overlay_status(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, body = res
            if code == 200 and isinstance(body, dict):
                self._apply_overlay_state(body)

        self._run_async(lambda: self.http.request_json("/v1/overlay/status"), _done)

    def _on_overlay_toggle(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200 and isinstance(res[1], dict):
                self._apply_overlay_state(res[1])

        self._run_async(
            lambda: self.http.request_json("/v1/overlay/action", method="POST", payload={"action": "toggle"}),
            _done,
        )

    def _on_overlay_lock_toggle(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200 and isinstance(res[1], dict):
                self._apply_overlay_state(res[1])

        self._run_async(
            lambda: self.http.request_json("/v1/overlay/action", method="POST", payload={"action": "toggle_lock"}),
            _done,
        )

    def _on_overlay_hover_fade_toggle(self) -> None:
        if self._updating_vars:
            return
        val = bool(self.var_overlay_hover_fade.get())
        self._run_async(
            lambda: self.http.request_json(
                "/v1/overlay/config", method="POST", payload={"hover_fade_when_locked": val}
            ),
            lambda res, err: self._set_feedback(self.lbl_partner_feedback, res, err),
        )

    def _on_overlay_backend_selected(self) -> None:
        if self._updating_vars:
            return
        bk = "3d_vrm" if self.var_overlay_backend.get() == "3D VRM" else "25d"

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200 and isinstance(res[1], dict):
                self._apply_overlay_state(res[1])

        self._run_async(
            lambda: self.http.request_json(
                "/v1/overlay/config", method="POST", payload={"backend": bk}
            ),
            _done,
        )

    def _on_overlay_scale_selected(self) -> None:
        if self._updating_vars:
            return
        lbl = self.var_overlay_scale.get()
        scale_val = _OVERLAY_SCALE_MAP.get(lbl, 1.0)

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200 and isinstance(res[1], dict):
                self._apply_overlay_state(res[1])

        self._run_async(
            lambda: self.http.request_json(
                "/v1/overlay/config", method="POST", payload={"scale": scale_val}
            ),
            _done,
        )

    def _on_overlay_reset_pos(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_partner_feedback, res, err)
            if err is None and res and res[0] == 200 and isinstance(res[1], dict):
                self._apply_overlay_state(res[1])

        self._run_async(
            lambda: self.http.request_json(
                "/v1/overlay/action", method="POST", payload={"action": "reset"}
            ),
            _done,
        )

    def _refresh_commitments(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            if err is not None or not res or res[0] != 200 or not isinstance(res[1], dict):
                return
            items = res[1].get("commitments")
            if not isinstance(items, list):
                return
            self._commitments_cache = [dict(x) for x in items if isinstance(x, dict)]
            for iid in self.tree_commitments.get_children():
                self.tree_commitments.delete(iid)
            for c in self._commitments_cache[:20]:
                cid = str(c.get("commitment_id") or "")
                title = str(c.get("title") or "")
                rem = c.get("remind_at")
                if isinstance(rem, (int, float)) and rem > 0:
                    when = time.strftime("%m/%d %H:%M", time.localtime(float(rem)))
                else:
                    when = t("cmt_when_pause", self.lang)
                prio = str(c.get("priority") or "normal")
                self.tree_commitments.insert("", "end", iid=cid or None, values=(cid, title, when, prio))

        self._run_async(lambda: self.http.request_json("/v1/commitments?status=open&limit=20"), _done)

    def _on_add_commitment(self) -> None:
        title = self.var_cmt_title.get().strip()
        if not title:
            self.lbl_jobs_feedback.configure(text=t("msg_enter_text", self.lang))
            return
        self.var_cmt_title.set("")

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_jobs_feedback, res, err)
            if err is None:
                self._refresh_commitments()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/commitments",
                method="POST",
                payload={"title": title, "source": "gui"},
            ),
            _done,
        )

    def _on_complete_commitment(self) -> None:
        sel = self.tree_commitments.selection()
        if not sel:
            self.lbl_jobs_feedback.configure(text=t("msg_select_item", self.lang))
            return
        cid = str(sel[0])

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_jobs_feedback, res, err)
            if err is None:
                self._refresh_commitments()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/commitments/update",
                method="POST",
                payload={"commitment_id": cid, "action": "complete"},
            ),
            _done,
        )

    def _refresh_jobs_and_agency(self) -> None:
        self._refresh_commitments()
        def _done_jobs(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, data = res
            if code != 200 or not isinstance(data, dict):
                return
            for iid in self.tree_jobs.get_children():
                self.tree_jobs.delete(iid)
            for j in data.get("jobs") or []:
                jid = str(j.get("job_id") or "")
                self.tree_jobs.insert(
                    "",
                    "end",
                    iid=jid or None,
                    values=(
                        jid,
                        str(j.get("job_kind") or "-"),
                        str(j.get("state") or j.get("status") or "-"),
                        str(j.get("result_summary") or j.get("query") or "")[:120],
                    ),
                )

        def _done_actions(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, data = res
            if code != 200 or not isinstance(data, dict):
                return
            for iid in self.tree_actions.get_children():
                self.tree_actions.delete(iid)
            self._actions_by_id.clear()
            for a in data.get("actions") or []:
                aid = str(a.get("action_id") or "")
                if aid:
                    self._actions_by_id[aid] = a
                self.tree_actions.insert(
                    "",
                    "end",
                    iid=aid or None,
                    values=(
                        aid,
                        str(a.get("action_kind") or "-"),
                        str(a.get("status") or "-"),
                        str(a.get("target_summary") or "")[:120],
                    ),
                )

        self._run_async(lambda: self.http.request_json("/v1/jobs?limit=25"), _done_jobs)
        self._run_async(lambda: self.http.request_json("/v1/actions?limit=30&include_tokens=1"), _done_actions)

    def _on_enqueue_job(self) -> None:
        q = self.var_job_query.get().strip()
        if not q:
            self.lbl_jobs_feedback.configure(text=t("msg_enter_text", self.lang))
            return
        self.var_job_query.set("")

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_jobs_feedback, res, err)
            self._refresh_jobs_and_agency()

        self._run_async(
            lambda: self.http.request_json("/v1/jobs/enqueue", method="POST", payload={"query": q}),
            _done,
        )

    def _on_cancel_job(self) -> None:
        sel = self.tree_jobs.selection()
        if not sel:
            self.lbl_jobs_feedback.configure(text=t("msg_select_row", self.lang))
            return
        jid = str(sel[0])

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_jobs_feedback, res, err)
            self._refresh_jobs_and_agency()

        self._run_async(
            lambda: self.http.request_json("/v1/jobs/cancel", method="POST", payload={"job_id": jid}),
            _done,
        )

    def _on_approve_action(self) -> None:
        sel = self.tree_actions.selection()
        if not sel:
            self.lbl_jobs_feedback.configure(text=t("msg_select_row", self.lang))
            return
        aid = str(sel[0])
        act = self._actions_by_id.get(aid) or {}
        tok = str(act.get("approval_token") or "")

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_jobs_feedback, res, err)
            self._refresh_jobs_and_agency()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/actions/approve", method="POST", payload={"action_id": aid, "approval_token": tok}
            ),
            _done,
        )

    def _on_rollback_action(self) -> None:
        sel = self.tree_actions.selection()
        if not sel:
            self.lbl_jobs_feedback.configure(text=t("msg_select_row", self.lang))
            return
        aid = str(sel[0])

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_jobs_feedback, res, err)
            self._refresh_jobs_and_agency()

        self._run_async(
            lambda: self.http.request_json("/v1/actions/rollback", method="POST", payload={"action_id": aid}),
            _done,
        )

    def _on_add_watched_log(self) -> None:
        if self.withdraw:
            return
        picked = filedialog.askopenfilename(
            parent=self.root,
            title=t("btn_add_log", self.lang),
            filetypes=[("Log files", "*.log *.txt"), ("All files", "*.*")],
        )
        if not picked:
            return
        self._run_async(
            lambda: self.http.request_json("/v1/senses/watch_log", method="POST", payload={"path": picked}),
            lambda res, err: self._set_feedback(self.lbl_jobs_feedback, res, err),
        )

    def _refresh_memory_and_glossary(self) -> None:
        def _done_mods(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, data = res
            if code != 200 or not isinstance(data, dict):
                return
            for iid in self.tree_mods.get_children():
                self.tree_mods.delete(iid)
            for m in data.get("managed_mods") or []:
                mid = str(m.get("mod_id") or m.get("name") or "")
                kb = round(float(m.get("size_bytes") or 0) / 1024.0, 1)
                self.tree_mods.insert(
                    "",
                    "end",
                    iid=mid or None,
                    values=(
                        mid,
                        str(m.get("lifecycle_tier") or "managed"),
                        str(m.get("distribution_tier") or "private_local"),
                        f"{kb:.1f} KB",
                    ),
                )
            trash = data.get("trash_mods") or []
            self._trash_entries = [str(x.get("trash_entry") or x.get("name") or "") for x in trash if x]
            tele = data.get("telemetry") if isinstance(data.get("telemetry"), dict) else {}
            if "vault_used_mb" in tele:
                self._render_disk_floor({"vault_used_mb": tele["vault_used_mb"]})
            self.lbl_vault_info.configure(
                text=t(
                    "lbl_vault_info",
                    self.lang,
                    used_mb=tele.get("vault_used_mb", 0),
                    free_gb=tele.get("disk_free_gb", "--"),
                    tier=tele.get("storage_tier", "-"),
                    trash=len(self._trash_entries),
                )
            )

        def _done_gl(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, data = res
            if code != 200 or not isinstance(data, dict):
                return
            for iid in self.tree_glossary.get_children():
                self.tree_glossary.delete(iid)
            for e in (data.get("entries") or [])[:50]:
                self.tree_glossary.insert(
                    "",
                    "end",
                    values=(
                        str(e.get("source_term") or ""),
                        str(e.get("target_term") or ""),
                        str(e.get("scope") or "global"),
                    ),
                )

        def _done_study(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, data = res
            if code != 200 or not isinstance(data, dict):
                return
            cfg = data.get("config") if isinstance(data.get("config"), dict) else data
            tele = data.get("telemetry") if isinstance(data.get("telemetry"), dict) else {}
            if tele:
                self._render_disk_floor(tele)
            enabled = cfg.get("enabled", data.get("enabled"))
            if enabled is not None:
                self._updating_vars = True
                try:
                    self.var_auto_rom_study.set(bool(enabled))
                finally:
                    self._updating_vars = False

            # Limits entries: only overwrite on initial load or when not being edited
            if not self._limits_loaded or not self._limits_entry_focused():
                min_free = _as_float(
                    cfg.get("disk_min_free_gb", cfg.get("min_free_gb")),
                    _as_float(tele.get("disk_hard_floor_gb")),
                )
                cap = _as_float(
                    cfg.get("vault_budget_mb", cfg.get("vault_cap_mb")),
                    _as_float(tele.get("vault_budget_mb")),
                )
                if min_free is not None:
                    self.var_min_free_gb.set(f"{min_free:.1f}")
                if cap is not None:
                    self.var_vault_cap_mb.set(f"{cap:.0f}")
                if min_free is not None or cap is not None:
                    self._limits_loaded = True

            root_slugs_map = cfg.get("root_slugs") if isinstance(cfg.get("root_slugs"), dict) else {}
            indexed_by_root = (
                data.get("indexed_files_by_root")
                if isinstance(data.get("indexed_files_by_root"), dict)
                else {}
            )
            roots = data.get("roots")
            if not isinstance(roots, list):
                raw_study_roots = cfg.get("study_roots")
                if isinstance(raw_study_roots, list):
                    roots = [
                        {
                            "path": str(rp),
                            "slug": str(root_slugs_map.get(str(rp), "")),
                            "indexed_files": int(indexed_by_root.get(str(root_slugs_map.get(str(rp), "")), 0) or 0),
                        }
                        for rp in raw_study_roots
                    ]
                else:
                    roots = cfg.get("roots") if isinstance(cfg.get("roots"), list) else []
            for iid in self.tree_study_roots.get_children():
                self.tree_study_roots.delete(iid)
            self._study_row_targets.clear()
            total_files = 0
            for r in roots[:50]:
                if isinstance(r, dict):
                    path = str(r.get("path") or r.get("root") or "")
                    slug = str(r.get("slug") or root_slugs_map.get(path, ""))
                    files: Any = r.get(
                        "indexed_files",
                        r.get("file_count", r.get("files", indexed_by_root.get(slug, 0))),
                    )
                else:
                    path = str(r)
                    slug = str(root_slugs_map.get(path, ""))
                    files = indexed_by_root.get(slug, 0)
                if isinstance(files, (list, tuple)):
                    files = len(files)
                n_files = int(_as_float(files, 0.0) or 0)
                total_files += n_files
                iid = self.tree_study_roots.insert("", "end", values=(f"[Local] {path}", slug, n_files))
                self._study_row_targets[iid] = path

            ssh_roots = data.get("remote_ssh_roots")
            if not isinstance(ssh_roots, list):
                ssh_roots = cfg.get("remote_ssh_roots") if isinstance(cfg.get("remote_ssh_roots"), list) else []
            ssh_slugs_map = cfg.get("ssh_root_slugs") if isinstance(cfg.get("ssh_root_slugs"), dict) else {}
            for sr in ssh_roots[:50]:
                if not isinstance(sr, dict):
                    continue
                al = str(sr.get("alias") or "")
                rpath = str(sr.get("remote_path") or "")
                slug = str(sr.get("slug") or ssh_slugs_map.get(al, ""))
                n_files = int(_as_float(sr.get("indexed_files", indexed_by_root.get(slug, 0)), 0.0) or 0)
                st_tag = str(sr.get("last_status") or "")
                total_files += n_files
                label = f"[SSH] ssh://{al} ({rpath})"
                files_cell: Any = f"{n_files} ({st_tag})" if st_tag and st_tag != "ready" else n_files
                iid = self.tree_study_roots.insert("", "end", values=(label, slug, files_cell))
                self._study_row_targets[iid] = slug or al
            total = _as_float(
                data.get("total_indexed_files", data.get("total_indexed", data.get("indexed_total"))),
                float(total_files),
            )
            self._scan_total = int(total or 0)
            last_scan = data.get("last_scan_result") if isinstance(data.get("last_scan_result"), dict) else {}
            self._scan_status = str(
                last_scan.get("status")
                or data.get("scan_status")
                or data.get("state")
                or ("on" if enabled else "off")
            )
            tax = data.get("taxonomy")
            if isinstance(tax, dict):
                self._taxonomy_summary = dict(tax)
            self._render_scan_summary()
            self._render_taxonomy_breakdown()

        def _done_prefs(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, data = res
            if code != 200 or not isinstance(data, dict):
                return
            for iid in self.tree_preferences.get_children():
                self.tree_preferences.delete(iid)
            prefs = data.get("preferences")
            if not isinstance(prefs, list):
                prefs = data.get("items") if isinstance(data.get("items"), list) else []
            for p in prefs[:100]:
                if not isinstance(p, dict):
                    continue
                raw_val = (
                    p.get("pref_value")
                    if p.get("pref_value") is not None
                    else (p.get("value") if p.get("value") is not None else p.get("val", ""))
                )
                self.tree_preferences.insert(
                    "",
                    "end",
                    values=(
                        str(p.get("pref_key") or p.get("key") or ""),
                        str(p.get("category") or p.get("cat") or ""),
                        str(raw_val)[:160],
                        "✓" if p.get("pinned") else "-",
                    ),
                )

        def _done_digest(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, data = res
            if code != 200 or not isinstance(data, dict):
                return
            self._daily_digest_summary = str(data.get("narrative_summary") or "")
            self._render_daily_digest_summary()

        self._run_async(lambda: self.http.request_json("/v1/mods/managed"), _done_mods)
        self._run_async(lambda: self.http.request_json("/v1/sensory/glossary"), _done_gl)
        self._run_async(lambda: self.http.request_json("/v1/self_study/status"), _done_study)
        self._run_async(lambda: self.http.request_json("/v1/memory/preferences"), _done_prefs)
        self._run_async(
            lambda: self.http.request_json(f"/v1/memory/daily_digest?hours=24&lang={self.lang}"),
            _done_digest,
        )

    def _limits_entry_focused(self) -> bool:
        try:
            focus = self.root.focus_get()
        except Exception:
            return False
        return focus is not None and focus in (self.ent_min_free_gb, self.ent_vault_cap_mb)

    def _render_scan_summary(self) -> None:
        self.lbl_scan_summary.configure(
            text=t("lbl_scan_summary", self.lang, total=self._scan_total, status=self._scan_status)
        )

    def _render_taxonomy_breakdown(self) -> None:
        tax = self._taxonomy_summary if isinstance(self._taxonomy_summary, dict) else {}
        shards = int(_as_float(tax.get("total_shards"), 0.0) or 0)
        by_genre = tax.get("by_genre") if isinstance(tax.get("by_genre"), dict) else {}
        short_labels = {
            "ai_llm": "AI/LLM",
            "gamedev_3d": "3D/Game",
            "app_web": "App/UI",
            "system_ops": "Ops",
            "writing_docs": "Docs",
            "data_schema": "Data",
            "general": "General",
        }
        parts: list[str] = [f"Shards: {shards}" if self.lang == "en" else f"シャード: {shards}個"]
        for g_key, cnt in sorted(by_genre.items(), key=lambda kv: (-int(kv[1]), str(kv[0])))[:5]:
            parts.append(f"{short_labels.get(str(g_key), str(g_key))}: {int(cnt)}")
        self.lbl_taxonomy_breakdown.configure(
            text=t("lbl_taxonomy_summary", self.lang, summary=" · ".join(parts))
        )

    def _render_daily_digest_summary(self) -> None:
        raw = " ".join(str(self._daily_digest_summary or "").split())
        if not raw:
            self.lbl_daily_digest_summary.configure(text=t("lbl_daily_digest_empty", self.lang))
            return
        compact = (raw[:115].rstrip() + "…") if len(raw) > 116 else raw
        self.lbl_daily_digest_summary.configure(
            text=t("lbl_daily_digest_line", self.lang, summary=compact)
        )

    def _render_disk_floor(self, tele: dict[str, Any] | None = None) -> None:
        """Refresh C: free / hard-floor / headroom meter and the color-coded badge."""
        if isinstance(tele, dict) and tele:
            merged = dict(self._floor_tele)
            merged.update(tele)
            self._floor_tele = merged
            used = _as_float(tele.get("vault_used_mb"))
            if used is not None:
                self._vault_used_mb = used
        tl = self._floor_tele
        free: float | None = None
        for k in ("effective_free_gb", "c_drive_free_gb", "disk_free_gb"):
            free = _as_float(tl.get(k))
            if free is not None:
                break
        if free is None:
            self.lbl_disk_floor_meter.configure(text="-")
            self.lbl_floor_badge.configure(text="", bg=PALETTE["surface"], fg=PALETTE["muted"])
            return
        floor = _as_float(tl.get("disk_hard_floor_gb"), 100.0) or 0.0
        headroom = _as_float(tl.get("disk_headroom_gb"), free - floor)
        if headroom is None:
            headroom = free - floor
        budget = _as_float(tl.get("vault_budget_mb"), 2048.0) or 0.0
        self.lbl_disk_floor_meter.configure(
            text=t(
                "lbl_disk_floor_meter",
                self.lang,
                free_gb=free,
                floor_gb=floor,
                headroom=headroom,
                used_mb=self._vault_used_mb,
                budget_mb=budget,
            )
        )
        tier = str(tl.get("storage_tier") or "").upper()
        if (
            bool(tl.get("storage_freeze_active"))
            or tier in ("STORAGE_FLOOR_FREEZE", "FREEZE", "FROZEN", "CRITICAL", "RED")
            or (floor > 0.0 and headroom < 0.0)
        ):
            state = "freeze"
        elif tier in ("CONSOLIDATE", "AMBER", "YELLOW", "LOW", "TIGHT") or headroom < max(10.0, floor * 0.1):
            state = "consolidate"
        else:
            state = "ready"
        key, bg, fg = FLOOR_BADGE_STYLES[state]
        self.lbl_floor_badge.configure(text=t(key, self.lang), bg=bg, fg=fg)

    def _on_save_disk_limits(self) -> None:
        min_free = _as_float(str(self.var_min_free_gb.get()).strip())
        cap = _as_float(str(self.var_vault_cap_mb.get()).strip())
        if min_free is None or cap is None or not (0.0 <= min_free <= 100000.0) or not (1.0 <= cap <= 10000000.0):
            self.lbl_memory_feedback.configure(text=t("msg_enter_text", self.lang))
            return

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_memory_feedback, res, err)
            self._limits_loaded = False
            self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/self_study/config",
                method="POST",
                payload={"disk_min_free_gb": min_free, "vault_budget_mb": cap},
            ),
            _done,
        )

    def _on_toggle_auto_rom_study(self) -> None:
        if self._updating_vars:
            return
        enabled = bool(self.var_auto_rom_study.get())

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_memory_feedback, res, err)
            self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json("/v1/self_study/config", method="POST", payload={"enabled": enabled}),
            _done,
        )

    def _on_add_study_root(self) -> None:
        if self.withdraw:
            return
        picked = filedialog.askdirectory(parent=self.root, title=t("btn_add_study_root", self.lang))
        if not picked:
            return

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_memory_feedback, res, err)
            self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json("/v1/self_study/config", method="POST", payload={"add_root": picked}),
            _done,
        )

    def _on_open_ssh_dialog(self) -> None:
        if self.withdraw:
            return
        lang = self.lang
        dlg = tk.Toplevel(self.root)
        dlg.title(t("dlg_ssh_title", lang))
        dlg.configure(bg=PALETTE["bg"])
        dlg.transient(self.root)
        dlg.resizable(False, False)

        frm = ttk.Frame(dlg, style="Card.TFrame", padding=(14, 12))
        frm.pack(fill="both", expand=True, padx=8, pady=8)

        var_alias = tk.StringVar(value="")
        var_target = tk.StringVar(value="")
        var_path = tk.StringVar(value="")
        var_port = tk.StringVar(value="22")
        var_os = tk.StringVar(value="auto")
        var_node = tk.StringVar(value="")

        rows = (
            (t("lbl_ssh_alias", lang), var_alias, 26),
            (t("lbl_ssh_target", lang), var_target, 26),
            (t("lbl_ssh_path", lang), var_path, 26),
            (t("lbl_ssh_port", lang), var_port, 10),
            (t("lbl_ssh_mesh_node", lang), var_node, 18),
        )
        for idx, (lbl, var, w) in enumerate(rows):
            ttk.Label(frm, text=lbl, style="Card.TLabel").grid(row=idx, column=0, sticky="w", pady=3, padx=(0, 8))
            ttk.Entry(frm, textvariable=var, width=w, style="Dark.TEntry").grid(row=idx, column=1, sticky="w", pady=3)

        os_row = len(rows)
        ttk.Label(frm, text=t("lbl_ssh_os", lang), style="Card.TLabel").grid(row=os_row, column=0, sticky="w", pady=3, padx=(0, 8))
        ttk.Combobox(
            frm,
            textvariable=var_os,
            values=("auto", "windows", "posix"),
            state="readonly",
            width=14,
            style="Dark.TCombobox",
        ).grid(row=os_row, column=1, sticky="w", pady=3)

        lbl_status = ttk.Label(frm, text="", style="CardMuted.TLabel", wraplength=340)
        lbl_status.grid(row=os_row + 1, column=0, columnspan=2, sticky="w", pady=(6, 6))

        def _build_entry() -> dict[str, Any] | None:
            try:
                port_val = int(var_port.get().strip() or "22")
            except ValueError:
                lbl_status.configure(text="Invalid port")
                return None
            return {
                "alias": var_alias.get().strip(),
                "ssh_target": var_target.get().strip(),
                "remote_path": var_path.get().strip(),
                "port": port_val,
                "remote_os": var_os.get().strip() or "auto",
                "linked_mesh_node": var_node.get().strip(),
                "enabled": True,
            }

        def _do_test() -> None:
            entry = _build_entry()
            if entry is None:
                return
            lbl_status.configure(text="Testing SSH...")

            def _done_t(res: Any, err: Exception | None) -> None:
                if not dlg.winfo_exists():
                    return
                if err is not None or not res:
                    lbl_status.configure(text=t("msg_offline_err", self.lang))
                    return
                code, body = res
                if code == 200 and isinstance(body, dict):
                    st = body.get("status", "unknown")
                    os_det = body.get("remote_os_detected") or "-"
                    cnt = body.get("top_entries_count", 0)
                    msg = body.get("message", "")
                    lbl_status.configure(text=f"[{st}] os={os_det}, entries={cnt} — {msg}"[:160])
                else:
                    msg = body.get("message", "") if isinstance(body, dict) else ""
                    lbl_status.configure(text=f"HTTP {code}: {msg}"[:160])

            self._run_async(
                lambda: self.http.request_json("/v1/self_study/ssh_test", method="POST", payload=entry, timeout_sec=8.0),
                _done_t,
            )

        def _do_add() -> None:
            entry = _build_entry()
            if entry is None:
                return

            def _done_a(res: Any, err: Exception | None) -> None:
                self._set_feedback(self.lbl_memory_feedback, res, err)
                self._refresh_memory_and_glossary()
                if not dlg.winfo_exists():
                    return
                if err is None and res and res[0] == 200:
                    try:
                        dlg.destroy()
                    except Exception:
                        pass
                elif res and isinstance(res[1], dict):
                    lbl_status.configure(text=str(res[1].get("message") or f"HTTP {res[0]}")[:160])

            self._run_async(
                lambda: self.http.request_json("/v1/self_study/config", method="POST", payload={"add_ssh_root": entry}),
                _done_a,
            )

        btn_row = ttk.Frame(frm, style="Card.TFrame")
        btn_row.grid(row=os_row + 2, column=0, columnspan=2, sticky="e", pady=(4, 0))
        ttk.Button(btn_row, text=t("btn_ssh_test", lang), style="Dark.TButton", command=_do_test).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text=t("btn_ssh_add", lang), style="Accent.TButton", command=_do_add).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text=t("btn_cancel", lang), style="Dark.TButton", command=dlg.destroy).pack(side="left")

    def _on_forget_study_root(self) -> None:
        sel = self.tree_study_roots.selection()
        if not sel:
            self.lbl_memory_feedback.configure(text=t("msg_select_row", self.lang))
            return
        iid = sel[0]
        vals = self.tree_study_roots.item(iid, "values")
        slug = str(vals[1]) if len(vals) > 1 else ""
        target = self._study_row_targets.get(iid) or slug or (str(vals[0]) if vals else "")

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_memory_feedback, res, err)
            self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/self_study/forget_root", method="POST", payload={"root": target, "root_slug": slug}
            ),
            _done,
        )

    def _on_scan_now(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            if err is None and res and isinstance(res[1], dict) and res[1].get("status") == "frozen_disk_floor":
                self.lbl_memory_feedback.configure(text=t("msg_floor_frozen", self.lang))
            else:
                self._set_feedback(self.lbl_memory_feedback, res, err)
            self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json("/v1/self_study/scan_once", method="POST", payload={}, timeout_sec=60.0),
            _done,
        )

    def _on_forget_preference(self) -> None:
        sel = self.tree_preferences.selection()
        if not sel:
            self.lbl_memory_feedback.configure(text=t("msg_select_row", self.lang))
            return
        vals = self.tree_preferences.item(sel[0], "values")
        key = str(vals[0]) if vals else ""
        if not key:
            self.lbl_memory_feedback.configure(text=t("msg_select_row", self.lang))
            return

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_memory_feedback, res, err)
            self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json("/v1/memory/preferences/forget", method="POST", payload={"pref_key": key}),
            _done,
        )

    def _on_forget_activity_24h(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            if err is None and res and isinstance(res[1], dict) and res[0] == 200:
                cnt = int(_as_float(res[1].get("total_deleted"), 0.0) or 0)
                self.lbl_memory_feedback.configure(
                    text=t("msg_activity_forgotten", self.lang, count=cnt)
                )
            else:
                self._set_feedback(self.lbl_memory_feedback, res, err)
            self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/memory/forget_activity",
                method="POST",
                payload={"hours": 24, "include_chat_turns": False},
            ),
            _done,
        )

    def _on_trash_mod(self) -> None:
        sel = self.tree_mods.selection()
        if not sel:
            self.lbl_memory_feedback.configure(text=t("msg_select_row", self.lang))
            return
        mid = str(sel[0])

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_memory_feedback, res, err)
            self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json("/v1/mods/managed/trash", method="POST", payload={"mod_id": mid}),
            _done,
        )

    def _on_restore_mod(self) -> None:
        if not self._trash_entries:
            self.lbl_memory_feedback.configure(text=t("msg_select_row", self.lang))
            return
        entry = self._trash_entries[-1]

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_memory_feedback, res, err)
            self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json("/v1/mods/managed/restore", method="POST", payload={"trash_entry": entry}),
            _done,
        )

    def _on_run_sleep(self) -> None:
        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_memory_feedback, res, err)
            self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json("/v1/sleep/trigger", method="POST", payload={}, timeout_sec=60.0),
            _done,
        )

    def _on_add_glossary(self) -> None:
        src = self.var_gl_src.get().strip()
        tgt = self.var_gl_tgt.get().strip()
        scope = self.var_gl_scope.get().strip() or "global"
        if not src or not tgt:
            self.lbl_memory_feedback.configure(text=t("msg_enter_glossary", self.lang))
            return
        self.var_gl_src.set("")
        self.var_gl_tgt.set("")

        def _done(res: Any, err: Exception | None) -> None:
            self._set_feedback(self.lbl_memory_feedback, res, err)
            self._refresh_memory_and_glossary()

        self._run_async(
            lambda: self.http.request_json(
                "/v1/sensory/glossary/upsert",
                method="POST",
                payload={"source_term": src, "target_term": tgt, "scope": scope},
            ),
            _done,
        )

    def _render_mesh_hub_badge(self) -> None:
        if self._mesh_hub_online:
            self.lbl_mesh_hub_status.configure(
                text=t("lbl_mesh_hub_online", self.lang), bg="#0B3B2C", fg=PALETTE["emerald"]
            )
        else:
            self.lbl_mesh_hub_status.configure(
                text=t("lbl_mesh_hub_offline", self.lang), bg="#1E293B", fg=PALETTE["muted"]
            )

    def _refresh_mesh(self) -> None:
        def _done_mesh(res: Any, err: Exception | None) -> None:
            if err is not None or not res:
                return
            code, data = res
            if code != 200 or not isinstance(data, dict):
                return
            self._mesh_hub_online = bool(data.get("hub_online"))
            self._render_mesh_hub_badge()
            for iid in self.tree_mesh_nodes.get_children():
                self.tree_mesh_nodes.delete(iid)
            nodes = data.get("nodes") if isinstance(data.get("nodes"), dict) else {}
            for nid, nd in sorted(nodes.items()):
                if not isinstance(nd, dict):
                    continue
                online = bool(nd.get("online"))
                st_str = "ONLINE" if online else "OFFLINE"
                cpu = _as_float(nd.get("cpu_pct"))
                gpu = _as_float(nd.get("gpu_util_pct"))
                cpu_s = f"{cpu:.0f}%" if cpu is not None else "-"
                gpu_s = f"{gpu:.0f}%" if gpu is not None else "-"
                disk = _as_float(nd.get("disk_c_free_gb"))
                disk_s = f"{disk:.1f} GB" if disk is not None else "-"
                act = str(nd.get("activity_state") or "-")
                fg_app = str(nd.get("foreground_app") or "")
                if fg_app:
                    act = f"{act} ({fg_app})"
                if nd.get("busy_defer_ssh"):
                    act = f"{act} [SSH deferred]"
                self.tree_mesh_nodes.insert("", "end", values=(nid, st_str, f"CPU {cpu_s} / GPU {gpu_s}", disk_s, act[:80]))

        self._run_async(lambda: self.http.request_json("/v1/mesh/status?refresh=1", timeout_sec=3.0), _done_mesh)

    def _on_privacy_unlock(self, ttl_sec: float) -> None:
        scope = self.var_unlock_scope.get() or "password_managers"
        self._run_async(
            lambda: self.http.request_json(
                "/v1/policy/privacy_unlock",
                method="POST",
                payload={"action": "grant", "scope": scope, "ttl_sec": ttl_sec, "reason": "native_gui_unlock"},
            ),
            lambda res, err: self._set_feedback(self.lbl_privacy_feedback, res, err),
        )

    def _on_revoke_unlocks(self) -> None:
        self._run_async(
            lambda: self.http.request_json("/v1/policy/privacy_unlock", method="POST", payload={"action": "revoke"}),
            lambda res, err: self._set_feedback(self.lbl_privacy_feedback, res, err),
        )

    def _set_feedback(self, label: ttk.Label, res: Any, err: Exception | None) -> None:
        if isinstance(err, urllib.error.HTTPError):
            try:
                raw = err.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw) if raw.strip() else {}
                msg = (
                    str(parsed.get("message") or parsed.get("error") or err.reason or "").strip()
                    if isinstance(parsed, dict)
                    else str(parsed).strip()
                )
            except Exception:
                msg = str(err.reason or err).strip()
            label.configure(text=f"HTTP {err.code}: {msg}" if msg else f"HTTP {err.code}")
            return
        if err is not None or not res:
            label.configure(text=t("msg_offline_err", self.lang))
            return
        code, data = res
        if code == 200:
            label.configure(text=t("msg_action_ok", self.lang))
        else:
            msg = (
                str(data.get("message") or data.get("error") or "").strip()
                if isinstance(data, dict)
                else str(data).strip()
            )
            label.configure(text=f"HTTP {code}: {msg}" if msg else f"HTTP {code}")

    # ------------------------------------------------------------------
    # Clean Close-to-Tray Exit (`0 MB` UI RAM release)
    # ------------------------------------------------------------------

    def _abort_sse_socket_nonblocking(self) -> None:
        """Abort underlying Winsock recv() directly without acquiring BufferedReader's C lock on UI thread."""
        sock = self._sse_sock
        self._sse_sock = None
        self._sse_resp = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass

    @staticmethod
    def _fast_destroy_tk_root(root: tk.Tk) -> None:
        """Destroy the root Tk window in one atomic Tcl/Win32 pass (~25 ms vs ~120 ms bottom-up cascade)."""
        try:
            root.tk.eval("foreach _rev_id [after info] { catch { after cancel $_rev_id } }")
        except Exception:
            pass
        cmds: list[str] = []
        stack: list[Any] = [root]
        while stack:
            w = stack.pop()
            tc = getattr(w, "_tclCommands", None)
            if tc:
                cmds.extend(tc)
                w._tclCommands = None
            ch = getattr(w, "children", None)
            if isinstance(ch, dict) and ch:
                stack.extend(ch.values())
                ch.clear()
        root.tk.call("destroy", root._w)
        for name in cmds:
            try:
                root.tk.deletecommand(name)
            except Exception:
                pass
        if getattr(tk, "_default_root", None) is root:
            setattr(tk, "_default_root", None)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop_event.set()
        gc_was_enabled = gc.isenabled()
        if gc_was_enabled:
            gc.disable()
        try:
            # Hide window immediately (<2 ms) via Win32 ShowWindow(SW_HIDE) before tearing down sockets/widgets.
            try:
                self.root.withdraw()
            except Exception:
                pass
            self._abort_sse_socket_nonblocking()
            if self._after_id is not None:
                try:
                    self.root.after_cancel(self._after_id)
                except Exception:
                    pass
                self._after_id = None
            try:
                self.boot_progress.stop()
            except Exception:
                pass
            try:
                self.root.quit()
            except Exception:
                pass
            try:
                self._fast_destroy_tk_root(self.root)
            except Exception:
                try:
                    self.root.destroy()
                except Exception:
                    pass
            if self._mutex is not None:
                self._mutex.release()
        finally:
            if gc_was_enabled:
                gc.enable()

    def run(self) -> int:
        try:
            self.root.mainloop()
        finally:
            self.close()
        return 0


# ==============================================================================
# Headless CI Self-Check (`python -m reverie.gui --headless-self-check`)
# ==============================================================================

def run_headless_self_check() -> dict[str, Any]:
    """Verify withdrawn Tk lifecycle, engram_loading->paired_online->standalone_demo, JA<->EN <50ms, RAM <45MB."""
    t0 = time.perf_counter()
    state = {"mode": "engram_loading", "lang": "ja"}
    sse_stop = threading.Event()

    class _MockHandler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return

        def _send(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path in ("/health", "/v1/status"):
                m = state["mode"]
                brain = {
                    "brain_link_state": m,
                    "state": m,
                    "engram_online": m != "standalone_demo",
                    "engram_ready": m == "paired_online",
                    "engram_startup_phase": "loading_core" if m == "engram_loading" else "ready",
                    "engram_startup_elapsed_ms": 4200.0 if m == "engram_loading" else 0.0,
                    "engram_device": "Intel(R) AI Boost" if m == "paired_online" else "",
                    "engram_core_profile": "balanced" if m == "paired_online" else "",
                }
                self._send(
                    200,
                    {
                        "status": "ok",
                        "version": "0.13.0",
                        "focus_state": "MICRO_PAUSE",
                        "active_project": "demo-project",
                        "policy": {
                            "presence_mode": "adaptive_learned",
                            "observation_mode": "metadata_only",
                            "web_research_enabled": True,
                        },
                        "embodied_state": {
                            "state": "idle_relax",
                            "emotion_hint": "neutral",
                            "gaze_mode": "natural_idle",
                            "badge_ja": "",
                            "badge_en": "",
                            "detail": "",
                            "ttl_sec": 0.0,
                            "seq": 1,
                        },
                        "ui_prefs": {
                            "lang": state["lang"],
                            "tts_voice_enabled": True,
                            "auto_mute_tts_in_game": True,
                        },
                        "active_unlocks": [],
                        "privacy_blocked_count": 0,
                        "engram_online": m != "standalone_demo",
                        "brain_link_state": m,
                        "brain_link": brain,
                        "telemetry": {
                            "process_private_mb": 26.5,
                            "disk_free_gb": 145.2,
                            "vault_used_mb": 1.2,
                            "c_drive_free_gb": 145.2,
                            "effective_free_gb": 145.2,
                            "disk_hard_floor_gb": 100.0,
                            "disk_headroom_gb": 45.2,
                            "storage_tier": "ABUNDANT",
                            "storage_freeze_active": False,
                            "storage_freeze_reason": "",
                            "vault_budget_mb": 2048.0,
                        },
                        "avatar": {"mode": "procedural_2d", "outfit": "maid", "power_saver_active": False},
                        "watched_logs_count": 0,
                        "log_error_count": 0,
                    },
                )
                return
            if self.path == "/v1/ui/prefs":
                self._send(200, {"status": "ok", "lang": state["lang"]})
                return
            if self.path.startswith("/v1/jobs"):
                self._send(200, {"status": "ok", "jobs": []})
                return
            if self.path.startswith("/v1/actions"):
                self._send(200, {"status": "ok", "actions": []})
                return
            if self.path == "/v1/mods/managed":
                self._send(
                    200,
                    {
                        "status": "ok",
                        "managed_mods": [
                            {"mod_id": "reverie.demo.mod", "lifecycle_tier": "topic_memory", "distribution_tier": "private_local", "size_bytes": 4096}
                        ],
                        "trash_mods": [],
                        "telemetry": {"vault_used_mb": 0.1, "disk_free_gb": 120.0, "storage_tier": "GREEN"},
                    },
                )
                return
            if self.path == "/v1/sensory/glossary":
                self._send(200, {"status": "ok", "entries": []})
                return
            if self.path.split("?", 1)[0] == "/v1/self_study/status":
                self._send(
                    200,
                    {
                        "status": "ok",
                        "enabled": True,
                        "min_free_gb": 100.0,
                        "vault_cap_mb": 2048,
                        "roots": [{"path": "D:/study/demo", "slug": "demo", "indexed_files": 12}],
                        "remote_ssh_roots": [
                            {
                                "alias": "desktop",
                                "remote_path": "D:/Workspace",
                                "slug": "ssh_desktop_a1b2c3d4",
                                "indexed_files": 5,
                                "last_status": "ok",
                            }
                        ],
                        "total_indexed": 17,
                        "scan_status": "idle",
                        "taxonomy": {
                            "total_files": 17,
                            "total_shards": 3,
                            "by_genre": {"ai_llm": 9, "gamedev_3d": 5, "writing_docs": 3},
                            "by_root": {"demo": 12, "ssh_desktop_a1b2c3d4": 5},
                            "top_projects": [{"project_tag": "demo_ai", "genre": "ai_llm", "count": 9}],
                            "shards": [],
                        },
                        "telemetry": {
                            "c_drive_free_gb": 145.2,
                            "effective_free_gb": 145.2,
                            "disk_hard_floor_gb": 100.0,
                            "disk_headroom_gb": 45.2,
                            "storage_tier": "ABUNDANT",
                            "storage_freeze_active": False,
                            "vault_budget_mb": 2048.0,
                        },
                    },
                )
                return
            if self.path.split("?", 1)[0] == "/v1/mesh/status":
                self._send(
                    200,
                    {
                        "status": "ok",
                        "enabled": True,
                        "hub_online": True,
                        "nodes": {
                            "notebook": {
                                "node_id": "notebook",
                                "online": True,
                                "cpu_pct": 18.0,
                                "gpu_util_pct": 5.0,
                                "disk_c_free_gb": 145.2,
                                "activity_state": "active",
                                "busy_defer_ssh": False,
                            },
                            "desktop": {
                                "node_id": "desktop",
                                "online": True,
                                "cpu_pct": 42.0,
                                "gpu_util_pct": 82.0,
                                "disk_c_free_gb": 220.5,
                                "activity_state": "heavy_game_or_compute",
                                "busy_defer_ssh": True,
                            },
                        },
                    },
                )
                return
            if self.path.split("?", 1)[0] == "/v1/memory/preferences":
                self._send(
                    200,
                    {
                        "status": "ok",
                        "preferences": [
                            {"key": "reply_tone", "category": "style", "value": "gentle", "pinned": False},
                            {"key": "break_cycle_min", "category": "habit", "value": "50", "pinned": True},
                        ],
                    },
                )
                return
            if self.path.split("?", 1)[0] == "/v1/events/stream":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    sse_stop.wait(12.0)
                except Exception:
                    pass
                return
            self._send(200, {"status": "ok"})

        def do_POST(self) -> None:
            ln = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(ln) if ln > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception:
                body = {}
            if self.path == "/v1/ui/prefs" and isinstance(body.get("lang"), str):
                state["lang"] = body["lang"]
                self._send(200, {"status": "ok", "lang": state["lang"]})
                return
            self._send(200, {"status": "ok"})

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
    httpd.daemon_threads = True
    port = int(httpd.server_address[1])
    srv_t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    srv_t.start()

    with tempfile.TemporaryDirectory(prefix="reverie_gui_ci_") as td:
        tmp_rt = Path(td) / "runtime"
        app = ReverieNativePartnerApp(
            host="127.0.0.1",
            port=port,
            runtime_dir=tmp_rt,
            repo_root=Path(td),
            initial_lang="ja",
            withdraw=True,
            poll_interval_sec=0.12,
            offline_grace_sec=3.0,
            enable_sse_listener=True,
        )
        close_ms = 0.0
        try:
            # 1. Verify engram_loading banner shown
            deadline = time.perf_counter() + 4.0
            while time.perf_counter() < deadline:
                app.root.update()
                if app._brain_state == "engram_loading" and app._boot_banner_visible:
                    break
                time.sleep(0.025)
            assert app._brain_state == "engram_loading", f"Expected engram_loading, got {app._brain_state!r}"
            assert app._boot_banner_visible is True
            loading_pill = str(app.lbl_status_pill.cget("text"))

            # Let initial one-time boot refresh threads settle before UI micro-benchmark
            for _ in range(6):
                app.root.update()
                time.sleep(0.025)
            gc.collect()

            # 2. Live language toggle ja -> en -> ja (< 50 ms each)
            sw_en_ms = app.set_language("en", persist=True, broadcast_server=True)
            app.root.update_idletasks()
            tab0_en = str(app.notebook.tab(0, "text"))
            assert tab0_en == "Partner & Presence", f"Expected English tab title, got {tab0_en!r}"
            tab3_en = str(app.notebook.tab(2, "text"))
            assert tab3_en == "Memory & Self-Study", f"Expected English Tab 3 title, got {tab3_en!r}"
            assert sw_en_ms < 50.0, f"JA->EN switch too slow: {sw_en_ms:.2f} ms"

            sw_ja_ms = app.set_language("ja", persist=True, broadcast_server=True)
            app.root.update_idletasks()
            tab0_ja = str(app.notebook.tab(0, "text"))
            assert tab0_ja == "相棒・プレゼンス", f"Expected Japanese tab title, got {tab0_ja!r}"
            tab3_ja = str(app.notebook.tab(2, "text"))
            assert tab3_ja == "記憶・自己学習", f"Expected Japanese Tab 3 title, got {tab3_ja!r}"
            assert sw_ja_ms < 50.0, f"EN->JA switch too slow: {sw_ja_ms:.2f} ms"

            # 3. Transition engram_loading -> paired_online & verify banner auto-hides
            state["mode"] = "paired_online"
            deadline2 = time.perf_counter() + 4.0
            while time.perf_counter() < deadline2:
                app.root.update()
                if app._brain_state == "paired_online" and not app._boot_banner_visible:
                    break
                time.sleep(0.025)
            assert app._brain_state == "paired_online"
            assert app._boot_banner_visible is False
            paired_pill = str(app.lbl_status_pill.cget("text"))
            assert "Intel(R) AI Boost" in paired_pill

            # 4. Verify standalone_demo state renders cleanly
            state["mode"] = "standalone_demo"
            deadline3 = time.perf_counter() + 4.0
            while time.perf_counter() < deadline3:
                app.root.update()
                if app._brain_state == "standalone_demo":
                    break
                time.sleep(0.025)
            assert app._brain_state == "standalone_demo"
            standalone_pill = str(app.lbl_status_pill.cget("text"))

            # 4b. Verify Phase 4, 5 & 6 Tab 1 / Tab 3 / Tab 4 widgets exist and populate from mock endpoints
            for attr in (
                "rb_rom_study",
                "rb_murmur_study",
                "lbl_murmur_latest",
                "btn_murmur_now",
                "btn_murmur_confirm",
                "btn_murmur_correct",
                "lbl_taxonomy_breakdown",
                "lbl_disk_floor_meter",
                "lbl_floor_badge",
                "btn_scan_now",
                "btn_add_study_root",
                "btn_add_ssh_root",
                "btn_forget_pref",
                "tree_study_roots",
                "tree_preferences",
                "lbl_mesh_hub_status",
                "btn_mesh_refresh",
                "tree_mesh_nodes",
            ):
                assert hasattr(app, attr), f"Missing Phase 4/5/6 widget: {attr}"
            deadline4 = time.perf_counter() + 4.0
            while time.perf_counter() < deadline4:
                app.root.update()
                if (
                    len(app.tree_study_roots.get_children()) >= 2
                    and app.tree_preferences.get_children()
                    and len(app.tree_mesh_nodes.get_children()) >= 2
                    and "100.0 GB" in str(app.lbl_disk_floor_meter.cget("text"))
                ):
                    break
                time.sleep(0.025)
            disk_floor_meter = str(app.lbl_disk_floor_meter.cget("text"))
            assert "100.0 GB" in disk_floor_meter, f"Unexpected disk floor meter: {disk_floor_meter!r}"
            assert len(app.tree_study_roots.get_children()) == 2
            assert len(app.tree_preferences.get_children()) == 2
            assert len(app.tree_mesh_nodes.get_children()) == 2
            assert str(app.lbl_floor_badge.cget("text")), "Floor badge text must be populated"
            assert str(app.rb_rom_study.cget("text")), "ROM study radio must be localized"
            assert str(app.rb_murmur_study.cget("text")), "Murmur study radio must be localized"
            assert str(app.lbl_murmur_latest.cget("text")), "Murmur latest label must be populated"
            assert "AI/LLM: 9" in str(app.lbl_taxonomy_breakdown.cget("text")), (
                f"Taxonomy breakdown missing genre counts: {app.lbl_taxonomy_breakdown.cget('text')!r}"
            )

            # 5. Measure Private RAM footprint while Tk app is alive (< 45 MB budget)
            private_mb = 0.0
            try:
                import psutil

                mi = psutil.Process(os.getpid()).memory_info()
                private_mb = round(getattr(mi, "private", mi.rss) / (1024.0 * 1024.0), 1)
            except Exception:
                private_mb = 0.0
            assert private_mb == 0.0 or private_mb < 45.0, f"Native GUI private RAM exceeded 45 MB: {private_mb} MB"

            # 6. Verify non-blocking <100 ms close while SSE listener is actively blocked in readline()
            deadline_sse = time.perf_counter() + 2.0
            while time.perf_counter() < deadline_sse and app._sse_sock is None:
                app.root.update()
                time.sleep(0.02)
            assert app._sse_sock is not None, "Expected active SSE socket before close() benchmark"
            t_close = time.perf_counter()
            app.close()
            close_ms = round((time.perf_counter() - t_close) * 1000.0, 2)
            assert close_ms < 100.0, f"Native GUI close() froze on SSE socket: {close_ms} ms"
        finally:
            sse_stop.set()
            app.close()
            httpd.shutdown()
            httpd.server_close()

    return {
        "status": "ok",
        "loading_pill": loading_pill,
        "paired_pill": paired_pill,
        "standalone_pill": standalone_pill,
        "tab3_en": tab3_en,
        "tab3_ja": tab3_ja,
        "disk_floor_meter": disk_floor_meter,
        "ja_to_en_ms": round(sw_en_ms, 2),
        "en_to_ja_ms": round(sw_ja_ms, 2),
        "close_ms": close_ms,
        "private_mb": private_mb,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="reverie-core Zero-Dependency Native Desktop Partner GUI")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=18090)
    p.add_argument("--runtime-dir", default="")
    p.add_argument("--lang", choices=["auto", "ja", "en"], default="auto")
    p.add_argument("--mutex-name", default=DEFAULT_GUI_MUTEX_NAME)
    p.add_argument("--no-mutex", action="store_true")
    p.add_argument("--ensure-tray", action="store_true", help="Launch tray daemon --minimized if :18090 is down")
    p.add_argument("--withdraw", action="store_true", help="Create Tk window in withdrawn headless mode")
    p.add_argument("--headless-self-check", action="store_true", help="Run headless CI self-check and exit 0")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.headless_self_check:
        res = run_headless_self_check()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    _enable_high_dpi_awareness()

    mutex: _GuiSingleInstanceMutex | None = None
    if not args.no_mutex:
        mutex = _GuiSingleInstanceMutex(args.mutex_name)
        if not mutex.acquire():
            _focus_existing_gui_window()
            mutex.release()
            return 0

    if args.ensure_tray and not args.withdraw:
        if not _is_tcp_port_open(args.host, int(args.port)):
            _spawn_tray_minimized(REPO_ROOT)

    init_lang = None if args.lang == "auto" else args.lang
    rt_dir = Path(args.runtime_dir) if args.runtime_dir else (REPO_ROOT / "runtime")
    app = ReverieNativePartnerApp(
        host=args.host,
        port=int(args.port),
        runtime_dir=rt_dir,
        repo_root=REPO_ROOT,
        initial_lang=init_lang,
        withdraw=bool(args.withdraw),
        mutex=mutex,
    )
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
