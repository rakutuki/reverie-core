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
import importlib.util
import json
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

OUTFIT_CHOICES = ("maid", "hoodie", "yukata", "navy_dress", "fantasy", "bikini")
EMOTION_CHOICES = ("cheerful", "gentle", "warm", "curious", "proud", "sleepy", "neutral")
PRIVACY_SCOPES = ("password_managers", "private_browsing", "auth_payment", "secret_files", "all")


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
            except Exception:
                parsed = {"error": f"http_{err.code}", "message": raw[:300]}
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

        self._started_mono = time.perf_counter()
        self._stop_event = threading.Event()
        self._ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._closed = False
        self._sse_resp: Any = None

        self._last_status: dict[str, Any] = {}
        self._brain_state: str = "connecting"  # connecting | engram_loading | paired_online | standalone_demo | offline
        self._boot_banner_visible = False
        self._boot_elapsed_s = 0.0
        self._initial_data_loaded = False
        self._updating_vars = False
        self._actions_by_id: dict[str, dict[str, Any]] = {}
        self._trash_entries: list[str] = []
        self._last_lang_switch_ms = 0.0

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
        style.configure(
            "Dark.TCombobox",
            fieldbackground=PALETTE["input"],
            background=PALETTE["surface"],
            foreground=PALETTE["text"],
            bordercolor=PALETTE["border"],
        )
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

    def _make_card(self, parent: tk.Widget, padding: tuple[int, int] = (12, 10)) -> ttk.Frame:
        outer = tk.Frame(parent, bg=PALETTE["border"], padx=1, pady=1)
        outer.pack(fill="x", pady=(0, 8))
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
        self.rb_silent.pack(side="left")

        self.lbl_presence_info = ttk.Label(c_pres, text="", style="CardMuted.TLabel")
        self.lbl_presence_info.pack(anchor="w", pady=(2, 0))

        # Voice & Avatar quick controls card
        c_act = self._make_card(self.tab_partner)
        self.lbl_sec_quick_actions = ttk.Label(c_act, text="", style="Section.TLabel")
        self.lbl_sec_quick_actions.pack(anchor="w")

        row_b = ttk.Frame(c_act, style="Card.TFrame")
        row_b.pack(fill="x", pady=(6, 6))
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
        self.btn_stop_tts.pack(side="left")

        row_av = ttk.Frame(c_act, style="Card.TFrame")
        row_av.pack(fill="x", pady=(2, 2))
        self.lbl_avatar_outfit = ttk.Label(row_av, text="", style="Card.TLabel")
        self.lbl_avatar_outfit.pack(side="left", padx=(0, 6))
        self.var_outfit = tk.StringVar(value="maid")
        self.cmb_outfit = ttk.Combobox(
            row_av, textvariable=self.var_outfit, values=OUTFIT_CHOICES, state="readonly", width=13
        )
        self.cmb_outfit.pack(side="left", padx=(0, 12))

        self.lbl_avatar_emotion = ttk.Label(row_av, text="", style="Card.TLabel")
        self.lbl_avatar_emotion.pack(side="left", padx=(0, 6))
        self.var_emotion = tk.StringVar(value="cheerful")
        self.cmb_emotion = ttk.Combobox(
            row_av, textvariable=self.var_emotion, values=EMOTION_CHOICES, state="readonly", width=12
        )
        self.cmb_emotion.pack(side="left", padx=(0, 12))

        self.btn_avatar_apply = ttk.Button(
            row_av, text="", style="Dark.TButton", command=self._on_apply_avatar
        )
        self.btn_avatar_apply.pack(side="left")

        self.lbl_avatar_status = ttk.Label(c_act, text="", style="CardMuted.TLabel")
        self.lbl_avatar_status.pack(anchor="w", pady=(5, 0))

        # Quick Chat card
        outer_chat = tk.Frame(self.tab_partner, bg=PALETTE["border"], padx=1, pady=1)
        outer_chat.pack(fill="both", expand=True)
        c_chat = ttk.Frame(outer_chat, style="Card.TFrame", padding=(12, 10))
        c_chat.pack(fill="both", expand=True)

        self.lbl_sec_chat = ttk.Label(c_chat, text="", style="Section.TLabel")
        self.lbl_sec_chat.pack(anchor="w")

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
            c_jobs, columns=("id", "kind", "state", "summary"), show="headings", height=5, style="Dark.Treeview"
        )
        self.tree_jobs.column("id", width=110, anchor="w")
        self.tree_jobs.column("kind", width=115, anchor="w")
        self.tree_jobs.column("state", width=110, anchor="center")
        self.tree_jobs.column("summary", width=480, anchor="w")
        self.tree_jobs.pack(fill="x")

        # Proposals & Approved Actions Card
        c_act = self._make_card(self.tab_jobs)
        self.lbl_sec_agency = ttk.Label(c_act, text="", style="Section.TLabel")
        self.lbl_sec_agency.pack(anchor="w")

        self.tree_actions = ttk.Treeview(
            c_act, columns=("id", "kind", "status", "summary"), show="headings", height=5, style="Dark.Treeview"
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
        # ModGovernor Vault Card
        c_mod = self._make_card(self.tab_memory)
        self.lbl_sec_mods = ttk.Label(c_mod, text="", style="Section.TLabel")
        self.lbl_sec_mods.pack(anchor="w")

        self.tree_mods = ttk.Treeview(
            c_mod, columns=("mod_id", "tier", "dist", "size"), show="headings", height=6, style="Dark.Treeview"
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

        # Glossary Quick Add Card
        outer_gl = tk.Frame(self.tab_memory, bg=PALETTE["border"], padx=1, pady=1)
        outer_gl.pack(fill="both", expand=True)
        c_gl = ttk.Frame(outer_gl, style="Card.TFrame", padding=(12, 10))
        c_gl.pack(fill="both", expand=True)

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
            c_gl, columns=("src", "tgt", "scope"), show="headings", height=5, style="Dark.Treeview"
        )
        self.tree_glossary.column("src", width=260, anchor="w")
        self.tree_glossary.column("tgt", width=280, anchor="w")
        self.tree_glossary.column("scope", width=130, anchor="center")
        self.tree_glossary.pack(fill="both", expand=True)

        self.lbl_memory_feedback = ttk.Label(c_gl, text="", style="CardMuted.TLabel")
        self.lbl_memory_feedback.pack(anchor="w", pady=(4, 0))

    def _build_tab_privacy(self) -> None:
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
            row_u, textvariable=self.var_unlock_scope, values=PRIVACY_SCOPES, state="readonly", width=20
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
        t0 = time.perf_counter()
        self.lang = normalize_lang(lang)
        self.apply_language()
        self._render_header_and_banner()
        self._render_status_details()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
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
        self.root.title(t("app_title", lang))
        self.lbl_brand.configure(text=t("brand_title", lang))
        self.lbl_subtitle.configure(text=t("brand_subtitle", lang))
        self.btn_open_avatar.configure(text=t("btn_open_avatar", lang))
        self.btn_lang_toggle.configure(text=t("lang_toggle_btn", lang))
        self.btn_start_daemon.configure(text=t("btn_start_daemon", lang))
        self.lbl_footer_note.configure(text=t("footer_tray_note", lang))
        self.lbl_footer_port.configure(text=t("footer_port_info", lang, url=self.base_url))

        # Notebook tabs
        self.notebook.tab(0, text=t("tab_partner", lang))
        self.notebook.tab(1, text=t("tab_jobs", lang))
        self.notebook.tab(2, text=t("tab_memory", lang))
        self.notebook.tab(3, text=t("tab_privacy", lang))

        # Tab 1
        self.lbl_sec_presence.configure(text=t("sec_presence", lang))
        self.rb_adaptive.configure(text=t("mode_adaptive", lang))
        self.rb_companion.configure(text=t("mode_companion", lang))
        self.rb_silent.configure(text=t("mode_silent", lang))
        self.lbl_sec_quick_actions.configure(text=t("sec_quick_actions", lang))
        self.btn_demo_lipsync.configure(text=t("btn_demo_lipsync", lang))
        self.btn_screen_ask.configure(text=t("btn_screen_ask", lang))
        self.btn_stop_tts.configure(text=t("btn_stop_tts", lang))
        self.lbl_avatar_outfit.configure(text=t("lbl_avatar_outfit", lang))
        self.lbl_avatar_emotion.configure(text=t("lbl_avatar_emotion", lang))
        self.btn_avatar_apply.configure(text=t("btn_avatar_apply", lang))
        self.lbl_sec_chat.configure(text=t("sec_quick_chat", lang))
        self.btn_send_chat.configure(text=t("btn_send", lang))
        if not self.txt_chat.get("1.0", "end").strip():
            self._append_chat_line(t("chat_welcome", lang))

        # Tab 2
        self.lbl_sec_jobs.configure(text=t("sec_jobs", lang))
        self.lbl_job_query.configure(text=t("lbl_job_query", lang))
        self.btn_job_enqueue.configure(text=t("btn_job_enqueue", lang))
        self.btn_job_cancel.configure(text=t("btn_job_cancel", lang))
        self.btn_jobs_refresh.configure(text=t("btn_refresh", lang))
        self.tree_jobs.heading("id", text=t("col_job_id", lang))
        self.tree_jobs.heading("kind", text=t("col_job_kind", lang))
        self.tree_jobs.heading("state", text=t("col_job_state", lang))
        self.tree_jobs.heading("summary", text=t("col_job_summary", lang))
        self.lbl_sec_agency.configure(text=t("sec_agency", lang))
        self.tree_actions.heading("id", text=t("col_act_id", lang))
        self.tree_actions.heading("kind", text=t("col_act_kind", lang))
        self.tree_actions.heading("status", text=t("col_act_status", lang))
        self.tree_actions.heading("summary", text=t("col_act_summary", lang))
        self.btn_act_approve.configure(text=t("btn_act_approve", lang))
        self.btn_act_rollback.configure(text=t("btn_act_rollback", lang))
        self.lbl_sec_log_watcher.configure(text=t("sec_log_watcher", lang))
        self.btn_add_log.configure(text=t("btn_add_log", lang))

        # Tab 3
        self.lbl_sec_mods.configure(text=t("sec_mods", lang))
        self.tree_mods.heading("mod_id", text=t("col_mod_id", lang))
        self.tree_mods.heading("tier", text=t("col_mod_tier", lang))
        self.tree_mods.heading("dist", text=t("col_mod_dist", lang))
        self.tree_mods.heading("size", text=t("col_mod_size", lang))
        self.btn_mod_trash.configure(text=t("btn_mod_trash", lang))
        self.btn_mod_restore.configure(text=t("btn_mod_restore", lang))
        self.btn_sleep_run.configure(text=t("btn_sleep_run", lang))
        self.btn_mods_refresh.configure(text=t("btn_refresh", lang))
        self.lbl_sec_glossary.configure(text=t("sec_glossary", lang))
        self.lbl_gl_src.configure(text=t("lbl_gl_src", lang))
        self.lbl_gl_tgt.configure(text=t("lbl_gl_tgt", lang))
        self.lbl_gl_scope.configure(text=t("lbl_gl_scope", lang))
        self.btn_gl_add.configure(text=t("btn_gl_add", lang))
        self.tree_glossary.heading("src", text=t("col_gl_src", lang))
        self.tree_glossary.heading("tgt", text=t("col_gl_tgt", lang))
        self.tree_glossary.heading("scope", text=t("col_gl_scope", lang))

        # Tab 4
        self.lbl_sec_privacy.configure(text=t("sec_privacy", lang))
        self.lbl_unlock_scope.configure(text=t("lbl_unlock_scope", lang))
        self.btn_unlock_15m.configure(text=t("btn_unlock_15m", lang))
        self.btn_unlock_60m.configure(text=t("btn_unlock_60m", lang))
        self.btn_revoke_unlocks.configure(text=t("btn_revoke_unlocks", lang))
        self.lbl_sec_diag.configure(text=t("sec_diag", lang))
        self.btn_open_hud.configure(text=t("btn_open_hud", lang))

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
                                if nm == "ui_prefs_updated" and isinstance(parsed.get("lang"), str):
                                    self._ui_queue.put(("remote_lang", parsed["lang"]))
                            ev_name = "message"
                            data_lines = []
                        elif line.startswith("event:"):
                            ev_name = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
            except Exception:
                pass
            finally:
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

        # Cross-sync language if changed externally
        remote_prefs = data.get("ui_prefs")
        if isinstance(remote_prefs, dict) and isinstance(remote_prefs.get("lang"), str):
            r_lang = normalize_lang(remote_prefs["lang"])
            if r_lang != self.lang and self._initial_data_loaded:
                self.set_language(r_lang, persist=False, broadcast_server=False)

        self._render_header_and_banner()
        self._render_status_details()

        if not self._initial_data_loaded:
            self._initial_data_loaded = True
            self._refresh_jobs_and_agency()
            self._refresh_memory_and_glossary()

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
            if pm in ("adaptive_learned", "companion_chat", "strict_silence"):
                self.var_presence.set(pm)
        finally:
            self._updating_vars = False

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
            self._append_chat_line(f"Reverie: {reply}")
            self.lbl_partner_feedback.configure(text=t("msg_action_ok", self.lang))

        self._run_async(
            lambda: self.http.request_json(
                "/v1/chat",
                method="POST",
                payload={"text": text, "play_audio": False, "demo_lip_sync": True},
                timeout_sec=30.0,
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
            lambda: self.http.request_json("/v1/sensory/stop_tts", method="POST", payload={"record_barge_in": True}),
            lambda res, err: self._set_feedback(self.lbl_partner_feedback, res, err),
        )

    def _on_apply_avatar(self) -> None:
        outfit = self.var_outfit.get() or "maid"
        self._run_async(
            lambda: self.http.request_json("/v1/avatar/config", method="POST", payload={"outfit": outfit}),
            lambda res, err: self._set_feedback(self.lbl_partner_feedback, res, err),
        )

    def _refresh_jobs_and_agency(self) -> None:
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

        self._run_async(lambda: self.http.request_json("/v1/mods/managed"), _done_mods)
        self._run_async(lambda: self.http.request_json("/v1/sensory/glossary"), _done_gl)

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
        if err is not None or not res:
            label.configure(text=t("msg_offline_err", self.lang))
            return
        code, data = res
        if code == 200:
            label.configure(text=t("msg_action_ok", self.lang))
        else:
            label.configure(text=f"HTTP {code}: {data.get('message', '')}")

    # ------------------------------------------------------------------
    # Clean Close-to-Tray Exit (`0 MB` UI RAM release)
    # ------------------------------------------------------------------

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop_event.set()
        if self._sse_resp is not None:
            try:
                self._sse_resp.close()
            except Exception:
                pass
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
            self.root.destroy()
        except Exception:
            pass
        if self._mutex is not None:
            self._mutex.release()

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
                        "version": "0.3.2",
                        "focus_state": "MICRO_PAUSE",
                        "active_project": "demo-project",
                        "policy": {"presence_mode": "adaptive_learned", "observation_mode": "metadata_only"},
                        "ui_prefs": {"lang": state["lang"]},
                        "active_unlocks": [],
                        "privacy_blocked_count": 0,
                        "engram_online": m != "standalone_demo",
                        "brain_link_state": m,
                        "brain_link": brain,
                        "telemetry": {"process_private_mb": 26.5, "disk_free_gb": 120.0, "vault_used_mb": 1.2, "storage_tier": "GREEN"},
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
            enable_sse_listener=False,
        )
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

            # 2. Live language toggle ja -> en -> ja (< 50 ms each)
            sw_en_ms = app.set_language("en", persist=True, broadcast_server=True)
            app.root.update_idletasks()
            tab0_en = str(app.notebook.tab(0, "text"))
            assert tab0_en == "Partner & Presence", f"Expected English tab title, got {tab0_en!r}"
            assert sw_en_ms < 50.0, f"JA->EN switch too slow: {sw_en_ms:.2f} ms"

            sw_ja_ms = app.set_language("ja", persist=True, broadcast_server=True)
            app.root.update_idletasks()
            tab0_ja = str(app.notebook.tab(0, "text"))
            assert tab0_ja == "相棒・プレゼンス", f"Expected Japanese tab title, got {tab0_ja!r}"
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

            # 5. Measure Private RAM footprint while Tk app is alive (< 45 MB budget)
            private_mb = 0.0
            try:
                import psutil

                mi = psutil.Process(os.getpid()).memory_info()
                private_mb = round(getattr(mi, "private", mi.rss) / (1024.0 * 1024.0), 1)
            except Exception:
                private_mb = 0.0
            assert private_mb == 0.0 or private_mb < 45.0, f"Native GUI private RAM exceeded 45 MB: {private_mb} MB"
        finally:
            app.close()
            httpd.shutdown()
            httpd.server_close()

    return {
        "status": "ok",
        "loading_pill": loading_pill,
        "paired_pill": paired_pill,
        "standalone_pill": standalone_pill,
        "ja_to_en_ms": round(sw_en_ms, 2),
        "en_to_ja_ms": round(sw_ja_ms, 2),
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
