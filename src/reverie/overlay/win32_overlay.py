"""Win32 Per-Pixel Alpha Click-Through Desktop Mascot Overlay for Reverie Core.

Zero extra pip packages (stdlib + psutil only; uses user32/gdi32/gdiplus/kernel32 via ctypes).
Supports:
- 64-bit safe Win32 & GDI+ ctypes bindings (explicit argtypes/restype everywhere)
- Per-pixel alpha compositing via UpdateLayeredWindow (32-bit top-down BGRA DIB)
- 2.5D layered mascot rendering (spring-damper hair physics, gaze, blink, 50 Hz 5-vowel lip-sync)
- Procedural 2D GDI+ fallback renderer (zero external assets required)
- Phase 6 ambient murmur speech bubble with clickable [OK] confirmation when unlocked
- OS-level click-through lock (WS_EX_TRANSPARENT | WS_EX_NOACTIVATE) & hover ghost-fade
- Non-blocking SSE event listener with fast shutdown (< 100 ms)
- Strict resource hygiene (delta GDI == 0, delta USER == 0)
"""

from __future__ import annotations

import atexit
import copy
import ctypes
import json
import math
import os
import random
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from ctypes import wintypes
from pathlib import Path
from typing import Any

import psutil

from reverie.avatar.avatar_service import (
    DEFAULT_AVATAR_RIG,
    VALID_OUTFITS,
    resolve_active_profile_assets_dir,
    resolve_avatar_assets_dir,
)
from reverie.avatar.lipsync_synth import synthesize_text_lipsync_50hz
from reverie.gui import launch_avatar_window
from reverie.senses.privacy_filter import scrub_sensitive_text
from reverie.ui_i18n import load_ui_prefs

__all__ = [
    "DEFAULT_OVERLAY_CONFIG",
    "GWL_EXSTYLE",
    "OverlayConfig",
    "WS_EX_LAYERED",
    "WS_EX_NOACTIVATE",
    "WS_EX_TOOLWINDOW",
    "WS_EX_TOPMOST",
    "WS_EX_TRANSPARENT",
    "Win32MascotOverlay",
    "clamp_overlay_position_to_monitors",
    "load_overlay_config",
    "run_headless_self_check",
    "save_overlay_config",
]

_IS_WINDOWS = sys.platform == "win32"
_IS_64BIT = ctypes.sizeof(ctypes.c_void_p) == 8

# ---------------------------------------------------------------------------
# Win32 / GDI+ Constants
# ---------------------------------------------------------------------------
GWL_EXSTYLE = -20

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000

WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

HWND_TOPMOST = ctypes.c_void_p(-1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01

BI_RGB = 0
DIB_RGB_COLORS = 0

GR_GDIOBJECTS = 0
GR_USEROBJECTS = 1

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_CONTEXTMENU = 0x007B
WM_TIMER = 0x0113
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_MOUSEWHEEL = 0x020A
WM_CAPTURECHANGED = 0x0215
WM_APP_SYNC = 0x8001

MF_STRING = 0x0000
MF_GRAYED = 0x0001
MF_CHECKED = 0x0008
MF_POPUP = 0x0010
MF_SEPARATOR = 0x0800
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

SPI_GETWORKAREA = 0x0030
SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
MONITOR_DEFAULTTONEAREST = 2

MUTEX_NAME = r"Local\ReverieMascotOverlayMutex"
ERROR_ALREADY_EXISTS = 183

# GDI+ enums
_SMOOTHING_MODE_ANTIALIAS = 4
_INTERPOLATION_MODE_BILINEAR = 3
_INTERPOLATION_MODE_HQ_BILINEAR = 6
_INTERPOLATION_MODE_BICUBIC = 7
_COMPOSITING_MODE_SOURCE_OVER = 0
_COMPOSITING_MODE_SOURCE_COPY = 1
_PIXEL_FORMAT_32BPP_PARGB = 0x000E200B
_IMAGE_LOCK_MODE_READ = 1
_PRESCALE_MAX_W = 416
_PRESCALE_MAX_H = 624
_PIXEL_OFFSET_MODE_HIGH_QUALITY = 2
_TEXT_RENDERING_ANTIALIAS = 4
_UNIT_PIXEL = 2
_FONT_STYLE_REGULAR = 0
_FONT_STYLE_BOLD = 1
_MATRIX_ORDER_PREPEND = 0
_FILL_MODE_ALTERNATE = 0
_COMBINE_MODE_REPLACE = 0
_STRING_ALIGN_NEAR = 0
_STRING_ALIGN_CENTER = 1

# Timers
_TIMER_FRAME = 1
_TIMER_HOVER = 2

# Base logical canvas size
_BASE_CANVAS_W = 300
_BASE_CANVAS_H = 440

# Scale & Opacity bounds
_SCALE_MIN = 0.5
_SCALE_MAX = 1.6
_OPACITY_MIN = 0.2
_OPACITY_MAX = 1.0
_HOVER_FADE_ALPHA = 72

_OVERLAY_CONFIG_FILENAME = "overlay.local.json"
VALID_OVERLAY_BACKENDS = ("25d", "3d_vrm")


# ---------------------------------------------------------------------------
# 64-bit Safe ctypes Types & Structures
# ---------------------------------------------------------------------------
LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LONG_PTR = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t
UINT_PTR = ctypes.c_size_t

if _IS_WINDOWS:
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)
else:  # pragma: no cover - non-Windows signature stub
    WNDPROC = ctypes.CFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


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


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", wintypes.UINT),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", wintypes.BOOL),
        ("SuppressExternalCodecs", wintypes.BOOL),
    ]


class RectF(ctypes.Structure):
    _fields_ = [
        ("X", ctypes.c_float),
        ("Y", ctypes.c_float),
        ("Width", ctypes.c_float),
        ("Height", ctypes.c_float),
    ]


class GpRect(ctypes.Structure):
    _fields_ = [
        ("X", ctypes.c_int),
        ("Y", ctypes.c_int),
        ("Width", ctypes.c_int),
        ("Height", ctypes.c_int),
    ]


class BitmapData(ctypes.Structure):
    _fields_ = [
        ("Width", wintypes.UINT),
        ("Height", wintypes.UINT),
        ("Stride", ctypes.c_int),
        ("PixelFormat", ctypes.c_int),
        ("Scan0", ctypes.c_void_p),
        ("Reserved", ctypes.c_size_t),
    ]


# ---------------------------------------------------------------------------
# OverlayConfig & Atomic Persistence
# ---------------------------------------------------------------------------
def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return default
    f = float(val)
    if not math.isfinite(f):
        return default
    return max(lo, min(hi, f))


def _coerce_opt_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)) and math.isfinite(float(val)):
        return int(round(float(val)))
    return None


@dataclass
class OverlayConfig:
    """Persistent configuration for the Win32 desktop mascot overlay."""

    enabled: bool = False
    locked: bool = False
    x: int | None = None
    y: int | None = None
    scale: float = 1.0
    opacity: float = 0.96
    hover_fade_when_locked: bool = True
    backend: str = "25d"

    def __post_init__(self) -> None:
        self.enabled = bool(self.enabled)
        self.locked = bool(self.locked)
        self.x = _coerce_opt_int(self.x)
        self.y = _coerce_opt_int(self.y)
        self.scale = round(_clamp_float(self.scale, _SCALE_MIN, _SCALE_MAX, 1.0), 3)
        self.opacity = round(_clamp_float(self.opacity, _OPACITY_MIN, _OPACITY_MAX, 0.96), 3)
        self.hover_fade_when_locked = bool(self.hover_fade_when_locked)
        raw_b = str(self.backend or "25d").strip().lower()
        self.backend = raw_b if raw_b in VALID_OVERLAY_BACKENDS else "25d"

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "locked": bool(self.locked),
            "x": self.x,
            "y": self.y,
            "scale": float(self.scale),
            "opacity": float(self.opacity),
            "hover_fade_when_locked": bool(self.hover_fade_when_locked),
            "backend": str(self.backend),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> OverlayConfig:
        if not isinstance(data, Mapping):
            return cls()
        raw_b = str(data.get("backend") or "25d").strip().lower()
        backend = raw_b if raw_b in VALID_OVERLAY_BACKENDS else "25d"
        return cls(
            enabled=bool(data.get("enabled", False)),
            locked=bool(data.get("locked", False)),
            x=_coerce_opt_int(data.get("x")),
            y=_coerce_opt_int(data.get("y")),
            scale=_clamp_float(data.get("scale", 1.0), _SCALE_MIN, _SCALE_MAX, 1.0),
            opacity=_clamp_float(data.get("opacity", 0.96), _OPACITY_MIN, _OPACITY_MAX, 0.96),
            hover_fade_when_locked=bool(data.get("hover_fade_when_locked", True)),
            backend=backend,
        )


DEFAULT_OVERLAY_CONFIG: dict[str, Any] = OverlayConfig().to_dict()


def clamp_overlay_position_to_monitors(
    x: int,
    y: int,
    w: int,
    h: int,
    *,
    work_rects: Sequence[tuple[int, int, int, int]] | None = None,
    virtual_rect: tuple[int, int, int, int] | None = None,
) -> tuple[int, int]:
    """Clamp `(x, y)` so at least `min(64, w) x min(96, h)` stays inside a valid monitor work area.

    Preserves negative coordinates on secondary monitors placed left/above the primary display.
    """
    ix, iy = int(x), int(y)
    iw, ih = max(1, int(w)), max(1, int(h))
    min_vis_w = min(64, iw)
    min_vis_h = min(96, ih)

    rects: list[tuple[int, int, int, int]] = []
    if work_rects:
        for r in work_rects:
            if len(r) == 4 and r[2] > r[0] and r[3] > r[1]:
                rects.append((int(r[0]), int(r[1]), int(r[2]), int(r[3])))
    if not rects and virtual_rect is not None and len(virtual_rect) == 4:
        vl, vt, vr, vb = (int(v) for v in virtual_rect)
        if vr > vl and vb > vt:
            rects.append((vl, vt, vr, vb))
    if not rects:
        return (ix, iy)

    # Check if already sufficiently visible on ANY monitor work area
    for wl, wt, wr, wb in rects:
        ov_w = min(ix + iw, wr) - max(ix, wl)
        ov_h = min(iy + ih, wb) - max(iy, wt)
        if ov_w >= min_vis_w and ov_h >= min_vis_h and iy >= (wt - ih + min_vis_h):
            return (ix, iy)

    # Pick the nearest monitor work area by center distance
    cx = ix + iw * 0.5
    cy = iy + ih * 0.5

    def _dist2(r: tuple[int, int, int, int]) -> float:
        rl, rt, rr, rb = r
        px = max(rl, min(cx, rr))
        py = max(rt, min(cy, rb))
        return (cx - px) ** 2 + (cy - py) ** 2

    wl, wt, wr, wb = min(rects, key=_dist2)
    max_x = max(wl, wr - iw)
    max_y = max(wt, wb - ih)
    clamped_x = max(wl, min(ix, max_x)) if (ix + iw - wl < min_vis_w or wr - ix < min_vis_w) else ix
    clamped_y = max(wt, min(iy, max_y)) if (iy + ih - wt < min_vis_h or wb - iy < min_vis_h) else iy
    return (int(clamped_x), int(clamped_y))


def _resolve_runtime_dir(runtime_dir: Path | str | None = None) -> Path:
    if runtime_dir is not None and str(runtime_dir).strip():
        return Path(runtime_dir).expanduser().resolve()
    env = os.environ.get("REVERIE_RUNTIME_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (Path(__file__).resolve().parents[3] / "runtime").resolve()


def _overlay_config_path(runtime_dir: Path | str | None = None) -> Path:
    return _resolve_runtime_dir(runtime_dir) / _OVERLAY_CONFIG_FILENAME


def load_overlay_config(runtime_dir: Path | str | None = None) -> OverlayConfig:
    """Load `overlay.local.json` safely, falling back to default values."""
    path = _overlay_config_path(runtime_dir)
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, Mapping):
                return OverlayConfig.from_dict(raw)
        except Exception:
            pass
    return OverlayConfig()


def save_overlay_config(
    config_or_runtime: OverlayConfig | Mapping[str, Any] | Path | str | None,
    runtime_or_config: Path | str | OverlayConfig | Mapping[str, Any] | None = None,
) -> OverlayConfig:
    """Atomically save `overlay.local.json` (`tmp` + `os.replace`).

    Accepts either `(config, runtime_dir)` or `(runtime_dir, config)` for caller ergonomics.
    """
    if isinstance(config_or_runtime, (OverlayConfig, Mapping)):
        raw_cfg: Any = config_or_runtime
        raw_rt: Any = runtime_or_config
    else:
        raw_rt = config_or_runtime
        raw_cfg = runtime_or_config

    if isinstance(raw_cfg, OverlayConfig):
        cfg = OverlayConfig.from_dict(raw_cfg.to_dict())
    elif isinstance(raw_cfg, Mapping):
        cfg = OverlayConfig.from_dict(raw_cfg)
    else:
        raise ValueError("config must be an OverlayConfig or mapping")

    path = _overlay_config_path(raw_rt)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    payload = json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2) + "\n"
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
    return cfg


# ---------------------------------------------------------------------------
# Win32 + GDI+ DLL Bindings (Every Function Explicitly Typed)
# ---------------------------------------------------------------------------
class _Win32GdipApi:
    """64-bit safe Win32 & GDI+ ctypes binding table."""

    def __init__(self) -> None:
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.gdiplus = ctypes.WinDLL("gdiplus", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._bind_user32()
        self._bind_gdi32()
        self._bind_kernel32()
        self._bind_gdiplus()

    def _bind_user32(self) -> None:
        u = self.user32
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
        u.PeekMessageW.argtypes = [
            ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT,
        ]
        u.PeekMessageW.restype = wintypes.BOOL
        u.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        u.TranslateMessage.restype = wintypes.BOOL
        u.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        u.DispatchMessageW.restype = LRESULT
        u.PostQuitMessage.argtypes = [ctypes.c_int]
        u.PostQuitMessage.restype = None
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
        u.PostMessageW.restype = wintypes.BOOL
        u.SetTimer.argtypes = [wintypes.HWND, UINT_PTR, wintypes.UINT, ctypes.c_void_p]
        u.SetTimer.restype = UINT_PTR
        u.KillTimer.argtypes = [wintypes.HWND, UINT_PTR]
        u.KillTimer.restype = wintypes.BOOL

        if _IS_64BIT:
            u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            u.GetWindowLongPtrW.restype = LONG_PTR
            u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]
            u.SetWindowLongPtrW.restype = LONG_PTR
            self.get_window_long_ptr = u.GetWindowLongPtrW
            self.set_window_long_ptr = u.SetWindowLongPtrW
        else:  # pragma: no cover - 32-bit fallback
            u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            u.GetWindowLongW.restype = LONG_PTR
            u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]
            u.SetWindowLongW.restype = LONG_PTR
            self.get_window_long_ptr = u.GetWindowLongW
            self.set_window_long_ptr = u.SetWindowLongW

        u.SetWindowPos.argtypes = [
            wintypes.HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        u.SetWindowPos.restype = wintypes.BOOL
        u.UpdateLayeredWindow.argtypes = [
            wintypes.HWND, wintypes.HDC, ctypes.POINTER(POINT), ctypes.POINTER(SIZE),
            wintypes.HDC, ctypes.POINTER(POINT), wintypes.COLORREF,
            ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
        ]
        u.UpdateLayeredWindow.restype = wintypes.BOOL
        u.GetDC.argtypes = [wintypes.HWND]
        u.GetDC.restype = wintypes.HDC
        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.ReleaseDC.restype = ctypes.c_int
        u.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        u.GetCursorPos.restype = wintypes.BOOL
        u.SetCapture.argtypes = [wintypes.HWND]
        u.SetCapture.restype = wintypes.HWND
        u.ReleaseCapture.argtypes = []
        u.ReleaseCapture.restype = wintypes.BOOL
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.CreatePopupMenu.argtypes = []
        u.CreatePopupMenu.restype = wintypes.HMENU
        u.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, UINT_PTR, wintypes.LPCWSTR]
        u.AppendMenuW.restype = wintypes.BOOL
        u.DestroyMenu.argtypes = [wintypes.HMENU]
        u.DestroyMenu.restype = wintypes.BOOL
        u.TrackPopupMenu.argtypes = [
            wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
        ]
        u.TrackPopupMenu.restype = wintypes.BOOL
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        u.SystemParametersInfoW.argtypes = [
            wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT,
        ]
        u.SystemParametersInfoW.restype = wintypes.BOOL
        u.MonitorFromRect.argtypes = [ctypes.POINTER(RECT), wintypes.DWORD]
        u.MonitorFromRect.restype = wintypes.HANDLE
        u.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
        u.GetMonitorInfoW.restype = wintypes.BOOL
        u.GetGuiResources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        u.GetGuiResources.restype = wintypes.DWORD

    def _bind_gdi32(self) -> None:
        g = self.gdi32
        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateCompatibleDC.restype = wintypes.HDC
        g.DeleteDC.argtypes = [wintypes.HDC]
        g.DeleteDC.restype = wintypes.BOOL
        g.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        g.CreateDIBSection.restype = wintypes.HBITMAP
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.DeleteObject.restype = wintypes.BOOL

    def _bind_kernel32(self) -> None:
        k = self.kernel32
        k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k.GetModuleHandleW.restype = wintypes.HMODULE
        k.GetCurrentProcess.argtypes = []
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k.CreateMutexW.restype = wintypes.HANDLE
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL

    def _bind_gdiplus(self) -> None:
        gp = self.gdiplus
        c_void_p = ctypes.c_void_p
        c_int = ctypes.c_int
        c_float = ctypes.c_float
        ptr = ctypes.POINTER

        gp.GdiplusStartup.argtypes = [ptr(ULONG_PTR), ptr(GdiplusStartupInput), c_void_p]
        gp.GdiplusStartup.restype = c_int
        gp.GdiplusShutdown.argtypes = [ULONG_PTR]
        gp.GdiplusShutdown.restype = None

        gp.GdipCreateFromHDC.argtypes = [wintypes.HDC, ptr(c_void_p)]
        gp.GdipCreateFromHDC.restype = c_int
        gp.GdipDeleteGraphics.argtypes = [c_void_p]
        gp.GdipDeleteGraphics.restype = c_int
        gp.GdipSetSmoothingMode.argtypes = [c_void_p, c_int]
        gp.GdipSetSmoothingMode.restype = c_int
        gp.GdipSetInterpolationMode.argtypes = [c_void_p, c_int]
        gp.GdipSetInterpolationMode.restype = c_int
        gp.GdipSetPixelOffsetMode.argtypes = [c_void_p, c_int]
        gp.GdipSetPixelOffsetMode.restype = c_int
        gp.GdipSetTextRenderingHint.argtypes = [c_void_p, c_int]
        gp.GdipSetTextRenderingHint.restype = c_int
        gp.GdipSaveGraphics.argtypes = [c_void_p, ptr(wintypes.DWORD)]
        gp.GdipSaveGraphics.restype = c_int
        gp.GdipRestoreGraphics.argtypes = [c_void_p, wintypes.DWORD]
        gp.GdipRestoreGraphics.restype = c_int
        gp.GdipTranslateWorldTransform.argtypes = [c_void_p, c_float, c_float, c_int]
        gp.GdipTranslateWorldTransform.restype = c_int
        gp.GdipRotateWorldTransform.argtypes = [c_void_p, c_float, c_int]
        gp.GdipRotateWorldTransform.restype = c_int
        gp.GdipScaleWorldTransform.argtypes = [c_void_p, c_float, c_float, c_int]
        gp.GdipScaleWorldTransform.restype = c_int
        gp.GdipResetWorldTransform.argtypes = [c_void_p]
        gp.GdipResetWorldTransform.restype = c_int
        gp.GdipSetClipRect.argtypes = [c_void_p, c_float, c_float, c_float, c_float, c_int]
        gp.GdipSetClipRect.restype = c_int
        gp.GdipResetClip.argtypes = [c_void_p]
        gp.GdipResetClip.restype = c_int

        gp.GdipCreateSolidFill.argtypes = [wintypes.DWORD, ptr(c_void_p)]
        gp.GdipCreateSolidFill.restype = c_int
        gp.GdipDeleteBrush.argtypes = [c_void_p]
        gp.GdipDeleteBrush.restype = c_int
        gp.GdipCreatePen1.argtypes = [wintypes.DWORD, c_float, c_int, ptr(c_void_p)]
        gp.GdipCreatePen1.restype = c_int
        gp.GdipDeletePen.argtypes = [c_void_p]
        gp.GdipDeletePen.restype = c_int

        gp.GdipCreatePath.argtypes = [c_int, ptr(c_void_p)]
        gp.GdipCreatePath.restype = c_int
        gp.GdipDeletePath.argtypes = [c_void_p]
        gp.GdipDeletePath.restype = c_int
        gp.GdipAddPathArc.argtypes = [c_void_p, c_float, c_float, c_float, c_float, c_float, c_float]
        gp.GdipAddPathArc.restype = c_int
        gp.GdipAddPathLine.argtypes = [c_void_p, c_float, c_float, c_float, c_float]
        gp.GdipAddPathLine.restype = c_int
        gp.GdipAddPathBezier.argtypes = [
            c_void_p, c_float, c_float, c_float, c_float, c_float, c_float, c_float, c_float,
        ]
        gp.GdipAddPathBezier.restype = c_int
        gp.GdipClosePathFigure.argtypes = [c_void_p]
        gp.GdipClosePathFigure.restype = c_int
        gp.GdipFillPath.argtypes = [c_void_p, c_void_p, c_void_p]
        gp.GdipFillPath.restype = c_int
        gp.GdipDrawPath.argtypes = [c_void_p, c_void_p, c_void_p]
        gp.GdipDrawPath.restype = c_int

        gp.GdipFillEllipse.argtypes = [c_void_p, c_void_p, c_float, c_float, c_float, c_float]
        gp.GdipFillEllipse.restype = c_int
        gp.GdipDrawEllipse.argtypes = [c_void_p, c_void_p, c_float, c_float, c_float, c_float]
        gp.GdipDrawEllipse.restype = c_int
        gp.GdipFillRectangle.argtypes = [c_void_p, c_void_p, c_float, c_float, c_float, c_float]
        gp.GdipFillRectangle.restype = c_int
        gp.GdipDrawLine.argtypes = [c_void_p, c_void_p, c_float, c_float, c_float, c_float]
        gp.GdipDrawLine.restype = c_int
        gp.GdipDrawArc.argtypes = [
            c_void_p, c_void_p, c_float, c_float, c_float, c_float, c_float, c_float,
        ]
        gp.GdipDrawArc.restype = c_int

        gp.GdipCreateBitmapFromFile.argtypes = [wintypes.LPCWSTR, ptr(c_void_p)]
        gp.GdipCreateBitmapFromFile.restype = c_int
        gp.GdipCreateBitmapFromScan0.argtypes = [c_int, c_int, c_int, c_int, c_void_p, ptr(c_void_p)]
        gp.GdipCreateBitmapFromScan0.restype = c_int
        gp.GdipGetImageGraphicsContext.argtypes = [c_void_p, ptr(c_void_p)]
        gp.GdipGetImageGraphicsContext.restype = c_int
        gp.GdipSetCompositingMode.argtypes = [c_void_p, c_int]
        gp.GdipSetCompositingMode.restype = c_int
        gp.GdipBitmapLockBits.argtypes = [c_void_p, ptr(GpRect), wintypes.UINT, c_int, ptr(BitmapData)]
        gp.GdipBitmapUnlockBits.argtypes = [c_void_p, ptr(BitmapData)]
        gp.GdipBitmapLockBits.restype = c_int
        gp.GdipBitmapUnlockBits.restype = c_int
        gp.GdipCloneBitmapAreaI.argtypes = [c_int, c_int, c_int, c_int, c_int, c_void_p, ptr(c_void_p)]
        gp.GdipCloneBitmapAreaI.restype = c_int
        gp.GdipDisposeImage.argtypes = [c_void_p]
        gp.GdipDisposeImage.restype = c_int
        gp.GdipGetImageWidth.argtypes = [c_void_p, ptr(wintypes.UINT)]
        gp.GdipGetImageWidth.restype = c_int
        gp.GdipGetImageHeight.argtypes = [c_void_p, ptr(wintypes.UINT)]
        gp.GdipGetImageHeight.restype = c_int
        gp.GdipDrawImageRect.argtypes = [c_void_p, c_void_p, c_float, c_float, c_float, c_float]
        gp.GdipDrawImageRect.restype = c_int

        gp.GdipCreateFontFamilyFromName.argtypes = [wintypes.LPCWSTR, c_void_p, ptr(c_void_p)]
        gp.GdipCreateFontFamilyFromName.restype = c_int
        gp.GdipGetGenericFontFamilySansSerif.argtypes = [ptr(c_void_p)]
        gp.GdipGetGenericFontFamilySansSerif.restype = c_int
        gp.GdipDeleteFontFamily.argtypes = [c_void_p]
        gp.GdipDeleteFontFamily.restype = c_int
        gp.GdipCreateFont.argtypes = [c_void_p, c_float, c_int, c_int, ptr(c_void_p)]
        gp.GdipCreateFont.restype = c_int
        gp.GdipDeleteFont.argtypes = [c_void_p]
        gp.GdipDeleteFont.restype = c_int
        gp.GdipCreateStringFormat.argtypes = [c_int, wintypes.WORD, ptr(c_void_p)]
        gp.GdipCreateStringFormat.restype = c_int
        gp.GdipDeleteStringFormat.argtypes = [c_void_p]
        gp.GdipDeleteStringFormat.restype = c_int
        gp.GdipSetStringFormatAlign.argtypes = [c_void_p, c_int]
        gp.GdipSetStringFormatAlign.restype = c_int
        gp.GdipSetStringFormatLineAlign.argtypes = [c_void_p, c_int]
        gp.GdipSetStringFormatLineAlign.restype = c_int
        gp.GdipDrawString.argtypes = [
            c_void_p, wintypes.LPCWSTR, c_int, c_void_p, ptr(RectF), c_void_p, c_void_p,
        ]
        gp.GdipDrawString.restype = c_int


_api_lock = threading.Lock()
_api_singleton: _Win32GdipApi | None = None
_gdip_token: ULONG_PTR | None = None


def _get_api() -> _Win32GdipApi:
    global _api_singleton
    if not _IS_WINDOWS:
        raise OSError("Win32MascotOverlay is only supported on Windows")
    with _api_lock:
        if _api_singleton is None:
            _api_singleton = _Win32GdipApi()
        return _api_singleton


def _ensure_gdiplus() -> _Win32GdipApi:
    """Initialize GDI+ once per process and register atexit shutdown."""
    global _gdip_token
    api = _get_api()
    with _api_lock:
        if _gdip_token is None:
            token = ULONG_PTR(0)
            si = GdiplusStartupInput()
            si.GdiplusVersion = 1
            si.DebugEventCallback = None
            si.SuppressBackgroundThread = False
            si.SuppressExternalCodecs = False
            status = api.gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(si), None)
            if status != 0:
                raise RuntimeError(f"GdiplusStartup failed with status {status}")
            _gdip_token = token
            atexit.register(_shutdown_gdiplus)
    return api


def _shutdown_gdiplus() -> None:
    global _gdip_token
    with _api_lock:
        if _gdip_token is not None and _api_singleton is not None:
            try:
                _api_singleton.gdiplus.GdiplusShutdown(_gdip_token)
            except Exception:
                pass
            _gdip_token = None


def _get_gui_handles() -> tuple[int, int]:
    if not _IS_WINDOWS:
        return (0, 0)
    api = _get_api()
    proc = api.kernel32.GetCurrentProcess()
    gdi = int(api.user32.GetGuiResources(proc, GR_GDIOBJECTS))
    user = int(api.user32.GetGuiResources(proc, GR_USEROBJECTS))
    return (gdi, user)


def _argb(a: int, r: int, g: int, b: int) -> int:
    return ((a & 0xFF) << 24) | ((r & 0xFF) << 16) | ((g & 0xFF) << 8) | (b & 0xFF)


def _signed_loword(val: int) -> int:
    v = val & 0xFFFF
    return v - 0x10000 if v >= 0x8000 else v


def _signed_hiword(val: int) -> int:
    v = (val >> 16) & 0xFFFF
    return v - 0x10000 if v >= 0x8000 else v


# ---------------------------------------------------------------------------
# Color Palettes (Procedural 2D) & Vowel Mapping
# ---------------------------------------------------------------------------
_PALETTES: dict[str, dict[str, int]] = {
    "maid": {
        "main": _argb(255, 35, 41, 56),
        "acc": _argb(255, 248, 250, 255),
        "trim": _argb(255, 200, 80, 111),
        "iris": _argb(255, 68, 152, 214),
        "iris_dark": _argb(255, 27, 79, 134),
    },
    "hoodie": {
        "main": _argb(255, 116, 128, 150),
        "acc": _argb(255, 238, 242, 250),
        "trim": _argb(255, 240, 136, 62),
        "iris": _argb(255, 96, 184, 138),
        "iris_dark": _argb(255, 42, 122, 88),
    },
    "yukata": {
        "main": _argb(255, 58, 77, 152),
        "acc": _argb(255, 246, 211, 224),
        "trim": _argb(255, 231, 161, 184),
        "iris": _argb(255, 176, 122, 217),
        "iris_dark": _argb(255, 91, 58, 143),
    },
    "navy_dress": {
        "main": _argb(255, 28, 43, 85),
        "acc": _argb(255, 250, 252, 255),
        "trim": _argb(255, 198, 60, 77),
        "iris": _argb(255, 79, 163, 217),
        "iris_dark": _argb(255, 27, 79, 134),
    },
    "fantasy": {
        "main": _argb(255, 91, 58, 143),
        "acc": _argb(255, 232, 196, 92),
        "trim": _argb(255, 127, 214, 232),
        "iris": _argb(255, 232, 176, 79),
        "iris_dark": _argb(255, 154, 91, 28),
    },
    "bikini": {
        "main": _argb(255, 42, 166, 184),
        "acc": _argb(255, 255, 255, 255),
        "trim": _argb(255, 245, 215, 110),
        "iris": _argb(255, 79, 209, 197),
        "iris_dark": _argb(255, 29, 125, 120),
    },
}

_SKIN_LIGHT = _argb(255, 255, 226, 210)
_SKIN_SHADE = _argb(255, 242, 194, 174)
_HAIR_MAIN = _argb(255, 98, 108, 182)
_HAIR_DEEP = _argb(255, 62, 70, 132)
_HAIR_HIGHLIGHT = _argb(180, 164, 178, 242)
_INK_COLOR = _argb(255, 43, 34, 54)
_SCLERA_COLOR = _argb(255, 252, 253, 255)
_MOUTH_INNER = _argb(255, 196, 86, 106)
_BLUSH_COLOR = _argb(110, 255, 126, 148)


def _map_vowel(raw: Any) -> str:
    s = str(raw if raw is not None else "").strip().lower()
    if s in ("a", "aa"):
        return "a"
    if s in ("i", "ii"):
        return "i"
    if s in ("u", "uu"):
        return "u"
    if s in ("e", "ee"):
        return "e"
    if s in ("o", "oo"):
        return "o"
    if s in ("", "n", "sil", "silent"):
        return "n"
    c = s[0]
    return c if c in "aiueo" else "n"


def _norm_layer_stem(filename: str) -> str:
    stem = Path(filename).stem.lower()
    i = 0
    while i < len(stem) and stem[i].isdigit():
        i += 1
    if i > 0 and i < len(stem) and stem[i].isalpha() and i + 1 < len(stem) and stem[i + 1] == "_":
        return stem[i + 2 :]
    if i > 0 and i < len(stem) and stem[i] == "_":
        return stem[i + 1 :]
    return stem


# ---------------------------------------------------------------------------
# Win32MascotOverlay
# ---------------------------------------------------------------------------
class Win32MascotOverlay:
    """Win32 per-pixel alpha transparent desktop mascot overlay window."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 18090,
        runtime_dir: Path | str | None = None,
        offscreen_test_mode: bool = False,
        enable_sse: bool = True,
        initial_config: dict[str, Any] | OverlayConfig | None = None,
        assets_dir: Path | str | None = None,
    ) -> None:
        self.host = str(host or "127.0.0.1")
        self.port = int(port)
        self.runtime_dir = _resolve_runtime_dir(runtime_dir)
        self.offscreen_test_mode = bool(offscreen_test_mode)
        self.enable_sse = bool(enable_sse)

        if isinstance(initial_config, OverlayConfig):
            self.config = OverlayConfig.from_dict(initial_config.to_dict())
        elif isinstance(initial_config, Mapping):
            self.config = OverlayConfig.from_dict(initial_config)
        else:
            self.config = load_overlay_config(self.runtime_dir)

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._closed = False
        self._window_thread_id: int | None = None

        # Win32 handles
        self._api: _Win32GdipApi | None = None
        self._mutex_handle: int | None = None
        self._hinstance: int | None = None
        self._class_name: str = f"ReverieMascotOverlay_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        self._class_registered = False
        self._wndproc_ref: Any = None
        self._hwnd: int | None = None

        # Reusable DIB & memory DC
        self._mem_dc: int | None = None
        self._hbm: int | None = None
        self._old_hbm: int | None = None
        self._bits_ptr: ctypes.c_void_p | None = None
        self._dib_w: int = 0
        self._dib_h: int = 0

        # Window geometry & alpha state
        self._win_w: int = max(120, int(round(_BASE_CANVAS_W * self.config.scale)))
        self._win_h: int = max(176, int(round(_BASE_CANVAS_H * self.config.scale)))
        self._win_x: int = self.config.x if self.config.x is not None else 0
        self._win_y: int = self.config.y if self.config.y is not None else 0
        self._position_initialized: bool = self.config.x is not None and self.config.y is not None
        self.current_alpha: int = max(51, min(255, int(round(self.config.opacity * 255))))
        self._synthetic_cursor_pos: tuple[int, int] | None = None

        # Drag / interaction state
        self._dragging = False
        self._drag_start_cursor = (0, 0)
        self._drag_start_win = (0, 0)
        self._pressing_murmur_ok = False
        self._murmur_ok_rect: tuple[float, float, float, float] | None = None

        # Avatar & render state
        self._render_mode_pref: str = "auto"
        self._active_render_mode: str = "procedural_2d"
        self._outfit: str = "maid"
        self._headdress: bool = True
        self._choker: bool = True
        self._power_saver_active: bool = False
        try:
            _init_prefs = load_ui_prefs(self.runtime_dir)
        except Exception:
            _init_prefs = {}
        self._lang: str = str(_init_prefs.get("lang") or "ja")
        self._tts_voice_enabled: bool = bool(_init_prefs.get("tts_voice_enabled", True))
        self._profiles_cache: list[dict[str, Any]] = []
        self._active_profile_id: str = ""
        self._last_catalog_refresh_mono: float = 0.0

        # 2.5D Layer assets (GDI+ Bitmap handles — MUST all be disposed via GdipDisposeImage)
        self._explicit_assets_dir: bool = bool(assets_dir is not None and str(assets_dir).strip())
        self._assets_dir: Path | None = (
            Path(assets_dir).expanduser().resolve()
            if self._explicit_assets_dir
            else resolve_active_profile_assets_dir(self.runtime_dir)
        )
        self._rig: dict[str, Any] = copy.deepcopy(DEFAULT_AVATAR_RIG)
        self._layer_images: dict[str, ctypes.c_void_p] = {}
        self._layer_boxes: dict[str, tuple[float, float, float, float]] = {}
        self._layer_paths: dict[str, Path] = {}
        self._layer_base_w: int = 1664
        self._layer_base_h: int = 2496
        self._layered_available: bool = False

        # Animation & 2nd-order spring-damper physics state
        self._t: float = 0.0
        self._last_frame_mono: float = time.monotonic()
        self._head_rot: float = 0.0
        self._head_vel: float = 0.0
        self._head_acc: float = 0.0
        self._hair_state: dict[str, list[float]] = {
            "side_l": [0.0, 0.0],  # [angle_deg, angular_vel]
            "side_r": [0.0, 0.0],
            "back": [0.0, 0.0],
        }
        self._blink_timer: float = 2.4
        self._blink_phase: float = -1.0
        self._eye_open: float = 1.0
        self._gaze_x: float = 0.0
        self._gaze_y: float = 0.0
        self._gaze_target_x: float = 0.0
        self._gaze_target_y: float = 0.0
        self._gaze_until: float = 0.0
        self._saccade_timer: float = 1.8
        self._emotion: str = "neutral"
        self._emotion_until: float = 0.0

        # 50 Hz lip-sync state
        self._lip_queue: list[dict[str, Any]] = []
        self._lip_cur: dict[str, Any] | None = None
        self._lip_cur_t0: float = 0.0
        self._mouth_open: float = 0.0
        self._mouth_vowel: str = "n"
        self._synthetic_mouth: tuple[float, str] | None = None
        self._last_chunk_from_reply_fallback: bool = False

        # Phase 6 ambient murmur bubble
        self._murmur_text: str = ""
        self._murmur_id: str = ""
        self._murmur_pc_label: str = ""
        self._murmur_expires_at: float = 0.0
        self._murmur_show_confirm: bool = True

        # Phase 10 embodied_state (action-intent state bus)
        self._embodied_state: str = "idle_relax"
        self._embodied_gaze_mode: str = "natural_idle"
        self._embodied_badge_ja: str = ""
        self._embodied_badge_en: str = ""
        self._embodied_until: float = 0.0
        self._embodied_eureka_t0: float = 0.0
        self._embodied_bounce_y: float = 0.0

        # Pending UI-thread actions posted from SSE thread
        self._pending_sync: dict[str, Any] = {}

        # SSE networking state
        self._sse_sock: socket.socket | None = None
        self._sse_thread: threading.Thread | None = None
        self._frame_count: int = 0
        self._last_timer_ms: int = 0

    # ------------------------------------------------------------------
    # Single-Instance Named Mutex
    # ------------------------------------------------------------------
    def acquire_single_instance_mutex(self) -> bool:
        """Acquire `Local\\ReverieMascotOverlayMutex`. Bypassed in `offscreen_test_mode`."""
        if self.offscreen_test_mode or not _IS_WINDOWS:
            return True
        api = _ensure_gdiplus()
        self._api = api
        ctypes.set_last_error(0)
        handle = api.kernel32.CreateMutexW(None, False, MUTEX_NAME)
        err = ctypes.get_last_error()
        if not handle:
            return False
        if err == ERROR_ALREADY_EXISTS:
            api.kernel32.CloseHandle(handle)
            return False
        self._mutex_handle = int(handle)
        return True

    def _release_mutex(self) -> None:
        handle = self._mutex_handle
        self._mutex_handle = None
        if handle and _IS_WINDOWS:
            api = self._api
            if api is None:
                try:
                    api = _ensure_gdiplus()
                except Exception:
                    api = None
            if api is not None:
                try:
                    api.kernel32.CloseHandle(wintypes.HANDLE(handle))
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Window Creation & GDI/GDI+ Lifecycle
    # ------------------------------------------------------------------
    def _clamp_position_to_monitors(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        *,
        api: _Win32GdipApi | None = None,
        work_rects: Sequence[tuple[int, int, int, int]] | None = None,
    ) -> tuple[int, int]:
        """Clamp window coordinates to the nearest valid monitor work area (supports negative sub-monitors)."""
        if work_rects is not None:
            return clamp_overlay_position_to_monitors(x, y, w, h, work_rects=work_rects)
        eff_api = api or self._api
        if eff_api is None or not _IS_WINDOWS:
            return (int(x), int(y))

        found_rects: list[tuple[int, int, int, int]] = []
        try:
            rc = RECT(int(x), int(y), int(x) + max(1, int(w)), int(y) + max(1, int(h)))
            hmon = eff_api.user32.MonitorFromRect(ctypes.byref(rc), MONITOR_DEFAULTTONEAREST)
            if hmon:
                mi = MONITORINFO()
                mi.cbSize = ctypes.sizeof(MONITORINFO)
                if eff_api.user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    rw = mi.rcWork
                    if rw.right > rw.left and rw.bottom > rw.top:
                        found_rects.append((int(rw.left), int(rw.top), int(rw.right), int(rw.bottom)))
        except Exception:
            pass

        virt_rect: tuple[int, int, int, int] | None = None
        try:
            vx = int(eff_api.user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
            vy = int(eff_api.user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
            vw = int(eff_api.user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
            vh = int(eff_api.user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
            if vw > 0 and vh > 0:
                virt_rect = (vx, vy, vx + vw, vy + vh)
        except Exception:
            pass

        if not found_rects:
            rect = RECT()
            if eff_api.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
                if rect.right > rect.left and rect.bottom > rect.top:
                    found_rects.append((int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)))

        return clamp_overlay_position_to_monitors(
            x, y, w, h, work_rects=found_rects or None, virtual_rect=virt_rect
        )

    def _compute_default_position(self, api: _Win32GdipApi) -> tuple[int, int]:
        if self.offscreen_test_mode:
            return (-2400, -2400)
        rect = RECT()
        ok = api.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
        if ok and rect.right > rect.left and rect.bottom > rect.top:
            wx = max(rect.left, rect.right - self._win_w - 24)
            wy = max(rect.top, rect.bottom - self._win_h - 16)
            return (int(wx), int(wy))
        sw = int(api.user32.GetSystemMetrics(SM_CXSCREEN) or 1920)
        sh = int(api.user32.GetSystemMetrics(SM_CYSCREEN) or 1080)
        return (max(0, sw - self._win_w - 24), max(0, sh - self._win_h - 60))

    def init_window(self) -> int:
        """Create the Win32 layered window and reusable DIB on the calling thread."""
        if not _IS_WINDOWS:
            raise OSError("Win32MascotOverlay requires Windows")
        if self._hwnd:
            return self._hwnd

        api = _ensure_gdiplus()
        self._api = api
        self._window_thread_id = threading.get_ident()
        self._hinstance = int(api.kernel32.GetModuleHandleW(None) or 0)

        if not self._position_initialized:
            self._win_x, self._win_y = self._compute_default_position(api)
            self._position_initialized = True
        elif not self.offscreen_test_mode:
            self._win_x, self._win_y = self._clamp_position_to_monitors(
                self._win_x, self._win_y, self._win_w, self._win_h, api=api
            )
            self.config.x = int(self._win_x)
            self.config.y = int(self._win_y)
        else:
            # In offscreen_test_mode, keep explicit saved coordinates (clamped) when configured
            self._win_x, self._win_y = self._clamp_position_to_monitors(
                self._win_x, self._win_y, self._win_w, self._win_h, api=api
            )
            self.config.x = int(self._win_x)
            self.config.y = int(self._win_y)

        self._wndproc_ref = WNDPROC(self._wnd_proc)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = self._wndproc_ref
        wc.cbClsExtra = 0
        wc.cbWndExtra = 0
        wc.hInstance = wintypes.HINSTANCE(self._hinstance)
        wc.hIcon = None
        wc.hCursor = None
        wc.hbrBackground = None
        wc.lpszMenuName = None
        wc.lpszClassName = self._class_name
        wc.hIconSm = None

        atom = api.user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            err = ctypes.get_last_error()
            raise OSError(f"RegisterClassExW failed (err={err})")
        self._class_registered = True

        dw_style = WS_POPUP if self.offscreen_test_mode else (WS_POPUP | WS_VISIBLE)
        dw_ex_style = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
        if self.config.locked:
            dw_ex_style |= WS_EX_TRANSPARENT | WS_EX_NOACTIVATE

        hwnd = api.user32.CreateWindowExW(
            dw_ex_style,
            self._class_name,
            "Reverie Mascot Overlay",
            dw_style,
            int(self._win_x),
            int(self._win_y),
            int(self._win_w),
            int(self._win_h),
            None,
            None,
            wintypes.HINSTANCE(self._hinstance),
            None,
        )
        if not hwnd:
            err = ctypes.get_last_error()
            api.user32.UnregisterClassW(self._class_name, wintypes.HINSTANCE(self._hinstance))
            self._class_registered = False
            raise OSError(f"CreateWindowExW failed (err={err})")

        self._hwnd = int(hwnd)
        try:
            self._ensure_dib(self._win_w, self._win_h)
            if self._assets_dir is not None:
                self.load_assets_dir(self._assets_dir)
        except Exception:
            self._destroy_window_on_owner_thread()
            raise
        self._update_active_render_mode()
        self.update_hover_fade_now(instant=True)
        return self._hwnd

    def _ensure_dib(self, width: int, height: int) -> None:
        """Allocate or resize the single reusable 32-bit top-down BGRA DIB section."""
        api = self._api or _ensure_gdiplus()
        width = max(64, int(width))
        height = max(64, int(height))
        if self._mem_dc and self._hbm and self._dib_w == width and self._dib_h == height:
            return

        if not self._mem_dc:
            screen_dc = api.user32.GetDC(None)
            try:
                mem_dc = api.gdi32.CreateCompatibleDC(screen_dc)
            finally:
                if screen_dc:
                    api.user32.ReleaseDC(None, screen_dc)
            if not mem_dc:
                raise OSError("CreateCompatibleDC failed")
            self._mem_dc = int(mem_dc)

        # Restore & release previous bitmap cleanly before creating a new one
        if self._hbm:
            if self._old_hbm:
                api.gdi32.SelectObject(wintypes.HDC(self._mem_dc), wintypes.HGDIOBJ(self._old_hbm))
                self._old_hbm = None
            api.gdi32.DeleteObject(wintypes.HGDIOBJ(self._hbm))
            self._hbm = None
            self._bits_ptr = None

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down 32-bit BGRA
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bmi.bmiHeader.biSizeImage = width * height * 4

        bits = ctypes.c_void_p(0)
        hbm = api.gdi32.CreateDIBSection(
            wintypes.HDC(self._mem_dc),
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
            ctypes.byref(bits),
            None,
            0,
        )
        if not hbm or not bits.value:
            if hbm:
                api.gdi32.DeleteObject(wintypes.HGDIOBJ(hbm))
            raise OSError("CreateDIBSection failed")

        old_hbm = api.gdi32.SelectObject(wintypes.HDC(self._mem_dc), wintypes.HGDIOBJ(hbm))
        self._hbm = int(hbm)
        self._old_hbm = int(old_hbm) if old_hbm else None
        self._bits_ptr = bits
        self._dib_w = width
        self._dib_h = height
        self._win_w = width
        self._win_h = height

    def _dispose_layer_images(self) -> None:
        self._layer_boxes.clear()
        self._layer_paths.clear()
        if not self._layer_images:
            self._layered_available = False
            return
        api = self._api
        if api is not None:
            for handle in list(self._layer_images.values()):
                if handle:
                    try:
                        api.gdiplus.GdipDisposeImage(handle)
                    except Exception:
                        pass
        self._layer_images.clear()
        self._layered_available = False

    def _cleanup_gdi_resources(self) -> None:
        """Release all cached GDI+ images, DIB section, and memory DC."""
        self._dispose_layer_images()
        api = self._api
        if api is None:
            return
        if self._mem_dc:
            if self._old_hbm:
                try:
                    api.gdi32.SelectObject(
                        wintypes.HDC(self._mem_dc), wintypes.HGDIOBJ(self._old_hbm)
                    )
                except Exception:
                    pass
                self._old_hbm = None
            if self._hbm:
                try:
                    api.gdi32.DeleteObject(wintypes.HGDIOBJ(self._hbm))
                except Exception:
                    pass
                self._hbm = None
            try:
                api.gdi32.DeleteDC(wintypes.HDC(self._mem_dc))
            except Exception:
                pass
            self._mem_dc = None
        elif self._hbm:
            try:
                api.gdi32.DeleteObject(wintypes.HGDIOBJ(self._hbm))
            except Exception:
                pass
            self._hbm = None
        self._bits_ptr = None
        self._dib_w = 0
        self._dib_h = 0

    def _destroy_window_on_owner_thread(self) -> None:
        api = self._api
        if api is not None and self._hwnd:
            hwnd = self._hwnd
            try:
                api.user32.KillTimer(wintypes.HWND(hwnd), _TIMER_FRAME)
                api.user32.KillTimer(wintypes.HWND(hwnd), _TIMER_HOVER)
            except Exception:
                pass
            try:
                api.user32.DestroyWindow(wintypes.HWND(hwnd))
            except Exception:
                pass
            self._hwnd = None

        self._cleanup_gdi_resources()

        if api is not None and self._class_registered:
            try:
                api.user32.UnregisterClassW(
                    self._class_name, wintypes.HINSTANCE(self._hinstance or 0)
                )
            except Exception:
                pass
            self._class_registered = False

    # ------------------------------------------------------------------
    # 2.5D Layer Assets Loading
    # ------------------------------------------------------------------
    def _has_layer(self, key: str) -> bool:
        return key in self._layer_images or key in self._layer_paths

    def _prescale_and_crop_layer(
        self, target: Path, dst_w: int, dst_h: int
    ) -> tuple[ctypes.c_void_p | None, tuple[float, float, float, float]]:
        """Decode PNG, downscale once into 32bppPARGB, crop non-zero alpha bbox, and close source file."""
        api = self._api or _ensure_gdiplus()
        self._api = api
        gp = api.gdiplus

        raw = ctypes.c_void_p(0)
        if gp.GdipCreateBitmapFromFile(str(target), ctypes.byref(raw)) != 0 or not raw.value:
            return None, (0.0, 0.0, 0.0, 0.0)

        tmp_bmp = ctypes.c_void_p(0)
        try:
            if (
                gp.GdipCreateBitmapFromScan0(
                    dst_w, dst_h, 0, _PIXEL_FORMAT_32BPP_PARGB, None, ctypes.byref(tmp_bmp)
                )
                != 0
                or not tmp_bmp.value
            ):
                return None, (0.0, 0.0, 0.0, 0.0)
            g = ctypes.c_void_p(0)
            if gp.GdipGetImageGraphicsContext(tmp_bmp, ctypes.byref(g)) == 0 and g.value:
                try:
                    gp.GdipSetCompositingMode(g, _COMPOSITING_MODE_SOURCE_COPY)
                    gp.GdipSetInterpolationMode(g, _INTERPOLATION_MODE_HQ_BILINEAR)
                    gp.GdipDrawImageRect(g, raw, 0.0, 0.0, float(dst_w), float(dst_h))
                finally:
                    gp.GdipDeleteGraphics(g)
        finally:
            gp.GdipDisposeImage(raw)

        x0, y0, cw_b, ch_b = 0, 0, dst_w, dst_h
        bd = BitmapData()
        rc = GpRect(0, 0, dst_w, dst_h)
        if (
            gp.GdipBitmapLockBits(
                tmp_bmp, ctypes.byref(rc), _IMAGE_LOCK_MODE_READ, _PIXEL_FORMAT_32BPP_PARGB, ctypes.byref(bd)
            )
            == 0
            and bd.Scan0
        ):
            try:
                stride = abs(int(bd.Stride))
                buf_bytes = ctypes.string_at(bd.Scan0, stride * dst_h)
                min_y, max_y, min_x, max_x = dst_h, -1, dst_w, -1
                empty_row = b"\x00" * dst_w
                row_bytes_w = dst_w * 4
                for y in range(dst_h):
                    base = y * stride
                    alpha_row = buf_bytes[base + 3 : base + row_bytes_w : 4]
                    if alpha_row != empty_row:
                        if y < min_y:
                            min_y = y
                        max_y = y
                        lx = dst_w - len(alpha_row.lstrip(b"\x00"))
                        rx = len(alpha_row.rstrip(b"\x00")) - 1
                        if lx < min_x:
                            min_x = lx
                        if rx > max_x:
                            max_x = rx
                if max_y >= min_y and max_x >= min_x:
                    x0 = max(0, min_x - 1)
                    y0 = max(0, min_y - 1)
                    x1 = min(dst_w - 1, max_x + 1)
                    y1 = min(dst_h - 1, max_y + 1)
                    cw_b = x1 - x0 + 1
                    ch_b = y1 - y0 + 1
                else:
                    x0, y0, cw_b, ch_b = 0, 0, 1, 1
            finally:
                gp.GdipBitmapUnlockBits(tmp_bmp, ctypes.byref(bd))

        crop_bmp = ctypes.c_void_p(0)
        try:
            st_c = gp.GdipCloneBitmapAreaI(
                x0, y0, cw_b, ch_b, _PIXEL_FORMAT_32BPP_PARGB, tmp_bmp, ctypes.byref(crop_bmp)
            )
            if st_c == 0 and crop_bmp.value:
                return crop_bmp, (float(x0), float(y0), float(cw_b), float(ch_b))
            return None, (0.0, 0.0, 0.0, 0.0)
        finally:
            gp.GdipDisposeImage(tmp_bmp)

    def _get_layer_entry(
        self, key: str
    ) -> tuple[ctypes.c_void_p, tuple[float, float, float, float]] | None:
        img = self._layer_images.get(key)
        if img is not None and img.value:
            box = self._layer_boxes.get(
                key, (0.0, 0.0, float(self._layer_base_w), float(self._layer_base_h))
            )
            return img, box
        path = self._layer_paths.get(key)
        if path is None:
            return None
        bmp, box = self._prescale_and_crop_layer(
            path, max(1, self._layer_base_w), max(1, self._layer_base_h)
        )
        if bmp is not None and bmp.value:
            self._layer_images[key] = bmp
            self._layer_boxes[key] = box
            return bmp, box
        self._layer_paths.pop(key, None)
        return None

    def load_assets_dir(self, assets_dir: Path | str | None) -> bool:
        """Load 2.5D PNG layers from `assets_dir` into pre-scaled 32bppPARGB GDI+ bitmaps."""
        self._dispose_layer_images()
        self._rig = copy.deepcopy(DEFAULT_AVATAR_RIG)
        if assets_dir is None or not str(assets_dir).strip():
            self._assets_dir = None
            self._update_active_render_mode()
            return False

        root = Path(assets_dir).expanduser().resolve()
        if not root.is_dir():
            self._assets_dir = None
            self._update_active_render_mode()
            return False

        self._assets_dir = root
        rig_path = root / "avatar_rig.json"
        if rig_path.is_file():
            try:
                override = json.loads(rig_path.read_text(encoding="utf-8"))
                if isinstance(override, dict):
                    def _merge_rig(dst: dict[str, Any], src: dict[str, Any], depth: int = 0) -> None:
                        if depth > 8:
                            return
                        for k, v in src.items():
                            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                                _merge_rig(dst[k], v, depth + 1)
                            else:
                                dst[k] = copy.deepcopy(v)
                    _merge_rig(self._rig, override)
            except Exception:
                pass

        api = self._api or _ensure_gdiplus()
        self._api = api
        layers_map = self._rig.get("layers") if isinstance(self._rig.get("layers"), dict) else {}

        # Index direct child PNGs (non-recursive, symlink-safe)
        dir_pngs: dict[str, Path] = {}
        stem_pngs: dict[str, Path] = {}
        try:
            for entry in root.iterdir():
                if entry.name.startswith(".") or entry.suffix.lower() != ".png":
                    continue
                if entry.is_symlink() or not entry.is_file():
                    continue
                dir_pngs[entry.name] = entry
                stem_pngs[_norm_layer_stem(entry.name)] = entry
        except OSError:
            pass

        for key, fname in layers_map.items():
            if not isinstance(fname, str):
                continue
            target = dir_pngs.get(fname) or stem_pngs.get(_norm_layer_stem(fname))
            if target is not None:
                self._layer_paths[str(key)] = target

        face_target = self._layer_paths.get("head_face")
        if face_target is not None:
            probe = ctypes.c_void_p(0)
            orig_w, orig_h = 0, 0
            if api.gdiplus.GdipCreateBitmapFromFile(str(face_target), ctypes.byref(probe)) == 0 and probe.value:
                try:
                    w_u = wintypes.UINT(0)
                    h_u = wintypes.UINT(0)
                    api.gdiplus.GdipGetImageWidth(probe, ctypes.byref(w_u))
                    api.gdiplus.GdipGetImageHeight(probe, ctypes.byref(h_u))
                    orig_w, orig_h = int(w_u.value), int(h_u.value)
                finally:
                    api.gdiplus.GdipDisposeImage(probe)
            if orig_w > 0 and orig_h > 0:
                p_scale = min(1.0, _PRESCALE_MAX_W / float(orig_w), _PRESCALE_MAX_H / float(orig_h))
                self._layer_base_w = max(1, int(round(orig_w * p_scale)))
                self._layer_base_h = max(1, int(round(orig_h * p_scale)))
                face_entry = self._get_layer_entry("head_face")
                self._layered_available = face_entry is not None
            else:
                self._layered_available = False
        else:
            self._layered_available = False

        if self._layered_available:
            outfits_cfg = self._rig.get("outfits") if isinstance(self._rig.get("outfits"), dict) else {}
            spec = outfits_cfg.get(self._outfit) if isinstance(outfits_cfg.get(self._outfit), dict) else {}
            active_body = str(spec.get("body_key") or ("body_bikini" if self._outfit == "bikini" else "body_minimal"))
            active_overlay = spec.get("overlay_key")
            eager_keys = {
                "back_hair",
                active_body,
                "head_face",
                "sclera",
                "iris",
                "lashes_open",
                "lashes_closed",
                "eyebrows",
                "mouth_smile",
                "mouth_open",
                "mouth_i",
                "mouth_u",
                "mouth_e",
                "mouth_o",
                "bangs",
                "side_hair_l",
                "side_hair_r",
                "headdress",
                "choker",
            }
            if isinstance(active_overlay, str) and active_overlay:
                eager_keys.add(active_overlay)
            for ek in eager_keys:
                if ek in self._layer_paths:
                    self._get_layer_entry(ek)

        self._update_active_render_mode()
        return self._layered_available

    def set_render_mode(self, mode: str) -> str:
        """Set render mode (`auto`, `layered_25d`, `procedural_2d`)."""
        norm = str(mode or "auto").strip().lower()
        if norm not in ("auto", "layered_25d", "procedural_2d"):
            norm = "auto"
        with self._lock:
            self._render_mode_pref = norm
            self._update_active_render_mode()
            return self._active_render_mode

    def _update_active_render_mode(self) -> None:
        if self._render_mode_pref == "procedural_2d":
            self._active_render_mode = "procedural_2d"
        elif self._render_mode_pref == "layered_25d":
            self._active_render_mode = "layered_25d" if self._layered_available else "procedural_2d"
        else:
            self._active_render_mode = "layered_25d" if self._layered_available else "procedural_2d"

    # ------------------------------------------------------------------
    # Click-Through Lock & Hover Ghost-Fade
    # ------------------------------------------------------------------
    def get_window_ex_style(self) -> int:
        """Return current Win32 `GWL_EXSTYLE` bits (0 if window not created)."""
        if not self._hwnd or self._api is None:
            return 0
        return int(self._api.get_window_long_ptr(wintypes.HWND(self._hwnd), GWL_EXSTYLE))

    def set_locked(
        self,
        locked: bool,
        *,
        persist: bool = False,
        notify_server: bool = False,
    ) -> bool:
        """Toggle OS-level click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`)."""
        flag = bool(locked)
        with self._lock:
            self.config.locked = flag
            if flag:
                self._dragging = False
                self._pressing_murmur_ok = False
                self._murmur_ok_rect = None

        if self._hwnd and self._api is not None:
            hwnd_w = wintypes.HWND(self._hwnd)
            cur = int(self._api.get_window_long_ptr(hwnd_w, GWL_EXSTYLE))
            base = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
            if flag:
                new_ex = cur | base | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
            else:
                new_ex = (cur & ~WS_EX_TRANSPARENT) | base
            self._api.set_window_long_ptr(hwnd_w, GWL_EXSTYLE, LONG_PTR(new_ex))
            self._api.user32.SetWindowPos(
                hwnd_w,
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )

        self.update_hover_fade_now(instant=True)
        if persist:
            self._persist_config_local()
        if notify_server:
            self._post_overlay_config_async()
        if self._hwnd and self._api is not None and self._window_thread_id == threading.get_ident():
            self.render_frame(dt=0.016)
        return flag

    def set_synthetic_cursor_pos(self, pos: tuple[int, int] | None) -> None:
        """Override cursor screen coordinates for deterministic hover-fade tests."""
        with self._lock:
            self._synthetic_cursor_pos = (int(pos[0]), int(pos[1])) if pos is not None else None

    def _get_cursor_screen_pos(self) -> tuple[int, int] | None:
        with self._lock:
            if self._synthetic_cursor_pos is not None:
                return self._synthetic_cursor_pos
        if self._api is None:
            return None
        pt = POINT()
        if self._api.user32.GetCursorPos(ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
        return None

    def update_hover_fade_now(self, instant: bool = False) -> int:
        """Update `self.current_alpha` based on lock state and cursor hover proximity."""
        base_alpha = max(51, min(255, int(round(self.config.opacity * 255))))
        target = base_alpha
        if self.config.locked and self.config.hover_fade_when_locked:
            pos = self._get_cursor_screen_pos()
            if pos is not None:
                cx, cy = pos
                if (
                    self._win_x <= cx < (self._win_x + self._win_w)
                    and self._win_y <= cy < (self._win_y + self._win_h)
                ):
                    target = min(base_alpha, _HOVER_FADE_ALPHA)

        if instant:
            self.current_alpha = int(target)
        else:
            diff = target - self.current_alpha
            if abs(diff) <= 4:
                self.current_alpha = int(target)
            else:
                step = int(diff * 0.45)
                if step == 0:
                    step = 1 if diff > 0 else -1
                self.current_alpha = max(0, min(255, self.current_alpha + step))
        return self.current_alpha

    # ------------------------------------------------------------------
    # Murmur Bubble & Lip-Sync State
    # ------------------------------------------------------------------
    def show_murmur(
        self,
        text: str,
        murmur_id: str = "",
        pc_label: str = "",
        ttl_sec: float = 12.0,
        show_confirm: bool = True,
    ) -> None:
        """Display a Phase 6 ambient murmur speech bubble above the mascot."""
        msg = str(text or "").strip()
        if not msg:
            return
        with self._lock:
            self._murmur_text = msg
            self._murmur_id = str(murmur_id or "")
            self._murmur_pc_label = str(pc_label or "").strip()
            self._murmur_expires_at = time.monotonic() + max(1.0, float(ttl_sec))
            self._murmur_show_confirm = bool(show_confirm)

    def hide_murmur(self) -> None:
        with self._lock:
            self._murmur_text = ""
            self._murmur_id = ""
            self._murmur_pc_label = ""
            self._murmur_expires_at = 0.0
            self._murmur_ok_rect = None

    def set_synthetic_lipsync(self, amplitude: float | None, vowel: str = "a") -> None:
        """Drive synthetic lip-sync amplitude (0..1) and vowel for tests/previews."""
        with self._lock:
            if amplitude is None:
                self._synthetic_mouth = None
            else:
                self._synthetic_mouth = (max(0.0, min(1.0, float(amplitude))), _map_vowel(vowel))

    def push_speech_chunk(self, payload: Mapping[str, Any], *, from_reply_fallback: bool = False) -> None:
        """Enqueue a `tts_speech_chunk` payload for 50 Hz lip-sync animation."""
        meta = payload.get("audio_meta")
        if not isinstance(meta, Mapping):
            raw_txt = str(
                payload.get("tts_commit_delta")
                or payload.get("committed_text")
                or payload.get("speech_text")
                or payload.get("text")
                or ""
            ).strip()
            if not raw_txt:
                return
            meta = synthesize_text_lipsync_50hz(raw_txt)
        raw_env = meta.get("rms_envelope_50hz")
        env: list[float] = []
        if isinstance(raw_env, list):
            for x in raw_env:
                try:
                    fv = float(x)
                    if math.isfinite(fv):
                        env.append(max(0.0, fv))
                except (TypeError, ValueError):
                    pass
        dur_ms = len(env) * 20.0
        if dur_ms <= 0.0:
            try:
                dur_ms = max(0.0, float(meta.get("duration_ms") or 0.0))
            except (TypeError, ValueError):
                dur_ms = 0.0
        peaks: list[tuple[float, str]] = []
        raw_peaks = meta.get("viseme_peaks")
        if isinstance(raw_peaks, list):
            n = max(1, len(raw_peaks))
            for idx, item in enumerate(raw_peaks):
                t_ms = 0.0
                v = "n"
                if isinstance(item, str):
                    v = _map_vowel(item)
                    t_ms = idx * (dur_ms / n)
                elif isinstance(item, (list, tuple)) and len(item) >= 2:
                    try:
                        t_ms = float(item[0])
                    except (TypeError, ValueError):
                        t_ms = idx * 20.0
                    v = _map_vowel(item[1])
                elif isinstance(item, Mapping):
                    v = _map_vowel(
                        item.get("viseme") or item.get("v") or item.get("label") or item.get("vowel")
                    )
                    if "t_ms" in item:
                        t_ms = float(item["t_ms"])
                    elif "time_ms" in item:
                        t_ms = float(item["time_ms"])
                    elif "frame" in item:
                        t_ms = float(item["frame"]) * 20.0
                    elif "t" in item:
                        sv = float(item["t"])
                        t_ms = sv * 1000.0 if sv < 30.0 else sv
                if math.isfinite(t_ms):
                    peaks.append((t_ms, v))
            peaks.sort(key=lambda pair: pair[0])
        if dur_ms <= 0.0 and peaks:
            dur_ms = peaks[-1][0] + 120.0
        if dur_ms <= 0.0:
            return
        peak_val = max(env) if env else 0.35
        with self._lock:
            # Replace an immediate synthetic reply fallback if an authoritative TTS chunk arrives
            if not from_reply_fallback and self._last_chunk_from_reply_fallback:
                self._lip_queue.clear()
                self._lip_cur = None
            self._last_chunk_from_reply_fallback = bool(from_reply_fallback)
            self._lip_queue.append(
                {"env": env, "peaks": peaks, "dur_ms": dur_ms, "peak": max(0.08, peak_val)}
            )
            if len(self._lip_queue) > 64:
                self._lip_queue = self._lip_queue[-64:]

    def clear_lipsync(self) -> None:
        with self._lock:
            self._lip_queue.clear()
            self._lip_cur = None
            self._mouth_open = 0.0
            self._mouth_vowel = "n"
            self._synthetic_mouth = None
            self._last_chunk_from_reply_fallback = False

    def _is_speaking(self) -> bool:
        with self._lock:
            return (
                self._lip_cur is not None
                or bool(self._lip_queue)
                or (self._synthetic_mouth is not None and self._synthetic_mouth[0] > 0.04)
            )

    # ------------------------------------------------------------------
    # Animation & 2nd-Order Spring-Damper Physics Step
    # ------------------------------------------------------------------
    def _step_animation(self, dt: float) -> None:
        dt = max(0.001, min(0.1, float(dt)))
        now = time.monotonic()
        self._t += dt

        # Expire emotion
        if self._emotion_until > 0.0 and now > self._emotion_until:
            self._emotion = "neutral"
            self._emotion_until = 0.0

        # Expire embodied_state
        if self._embodied_state != "idle_relax" and self._embodied_until > 0.0 and now > self._embodied_until:
            self._embodied_state = "idle_relax"
            self._embodied_gaze_mode = "natural_idle"
            self._embodied_badge_ja = ""
            self._embodied_badge_en = ""
            self._embodied_until = 0.0

        # Blink
        self._blink_timer -= dt
        if self._blink_phase < 0.0 and self._blink_timer <= 0.0:
            self._blink_phase = 0.0
            self._blink_timer = 2.4 + random.random() * 3.4
        if self._blink_phase >= 0.0:
            self._blink_phase += dt / 0.17
            if self._blink_phase >= 1.0:
                self._blink_phase = -1.0
                self._eye_open = 1.0
            else:
                self._eye_open = max(0.05, 1.0 - math.sin(self._blink_phase * math.pi))
        else:
            self._eye_open = 1.0

        # Gaze (driven by embodied_state gaze_mode when active, otherwise natural saccades)
        extra_head_roll = 0.0
        self._embodied_bounce_y = 0.0
        gm = self._embodied_gaze_mode
        if gm == "scan_horizontal":
            self._gaze_target_x = math.sin(self._t * 2.8) * 0.65
            self._gaze_target_y = -0.05
        elif gm == "think_up_diagonal":
            self._gaze_target_x = 0.42
            self._gaze_target_y = -0.42
            extra_head_roll = 3.2
        elif gm == "perk_center":
            self._gaze_target_x = 0.0
            self._gaze_target_y = -0.06
            el = max(0.0, now - self._embodied_eureka_t0)
            if el < 0.45:
                self._embodied_bounce_y = -4.0 * math.sin((el / 0.45) * math.pi)
        elif gm == "wander_side":
            self._gaze_target_x = math.sin(self._t * 0.7) * 0.45
            self._gaze_target_y = 0.06
        elif gm == "down_calm":
            self._gaze_target_x = 0.0
            self._gaze_target_y = 0.35
        elif now >= self._gaze_until:
            self._saccade_timer -= dt
            if self._saccade_timer <= 0.0:
                self._gaze_target_x = (random.random() - 0.5) * 0.45
                self._gaze_target_y = (random.random() - 0.5) * 0.25
                self._saccade_timer = 1.4 + random.random() * 2.6
        ga = 1.0 - math.exp(-6.0 * dt)
        self._gaze_x += (self._gaze_target_x - self._gaze_x) * ga
        self._gaze_y += (self._gaze_target_y - self._gaze_y) * ga

        # Head sway & acceleration for hair inertia
        target_rot = math.sin(self._t * 0.65) * 1.4 + self._gaze_x * 2.0 + extra_head_roll
        prev_rot = self._head_rot
        prev_vel = self._head_vel
        ha = 1.0 - math.exp(-7.0 * dt)
        self._head_rot += (target_rot - self._head_rot) * ha
        self._head_vel = (self._head_rot - prev_rot) / dt
        raw_acc = max(-800.0, min(800.0, (self._head_vel - prev_vel) / dt))
        self._head_acc += (raw_acc - self._head_acc) * 0.35

        # 2nd-order spring-damper hair angles (side_l, side_r, back)
        phys_cfg = self._rig.get("physics") if isinstance(self._rig.get("physics"), dict) else {}
        substeps = max(1, min(4, int(math.ceil(dt * 60.0))))
        h_dt = dt / substeps
        keys = ("back",) if self._power_saver_active else ("side_l", "side_r", "back")
        for _ in range(substeps):
            for key in keys:
                p = phys_cfg.get(key) if isinstance(phys_cfg.get(key), dict) else {}
                k = float(p.get("k", 36.0))
                c = float(p.get("c", 5.0))
                inertia = float(p.get("inertia", 0.016))
                clamp_deg = math.degrees(float(p.get("clamp_rad", 0.2)))
                wind_amp = 0.0 if self._power_saver_active else math.degrees(float(p.get("wind_amp", 0.04)))
                wind_freq = float(p.get("wind_freq", 1.3))
                phase = float(p.get("phase", 0.0))
                wind = math.sin(self._t * wind_freq + phase) * wind_amp
                st = self._hair_state[key]
                target = -self._head_rot * (0.45 if key == "back" else 0.75) + wind
                accel = k * (target - st[0]) - c * st[1] - inertia * self._head_acc
                st[1] += accel * h_dt
                st[0] = max(-clamp_deg, min(clamp_deg, st[0] + st[1] * h_dt))
        if self._power_saver_active:
            self._hair_state["side_l"][0] = self._hair_state["back"][0]
            self._hair_state["side_r"][0] = self._hair_state["back"][0]

        # 50 Hz lip-sync sampling
        target_open = 0.0
        target_vowel = "n"
        with self._lock:
            if self._synthetic_mouth is not None:
                target_open, target_vowel = self._synthetic_mouth
            else:
                for _ in range(8):
                    if self._lip_cur is None:
                        if not self._lip_queue:
                            break
                        self._lip_cur = self._lip_queue.pop(0)
                        self._lip_cur_t0 = now
                    el_ms = (now - self._lip_cur_t0) * 1000.0
                    if el_ms >= self._lip_cur["dur_ms"]:
                        self._lip_cur = None
                        continue
                    env = self._lip_cur["env"]
                    peaks = self._lip_cur["peaks"]
                    if env:
                        idx = min(len(env) - 1, max(0, int(el_ms // 20.0)))
                        target_open = min(1.0, (env[idx] / max(0.1, self._lip_cur["peak"])) ** 0.85)
                    for pt_ms, pv in peaks:
                        if pt_ms <= el_ms:
                            target_vowel = pv
                        else:
                            break
                    if not env:
                        target_open = 0.0 if target_vowel == "n" else 0.6
                    elif not peaks:
                        target_vowel = "a" if target_open > 0.18 else "n"
                    elif target_vowel != "n":
                        target_open = max(target_open, 0.28)
                    break

        ma = 1.0 - math.exp(-(38.0 if target_open > self._mouth_open else 24.0) * dt)
        self._mouth_open += (target_open - self._mouth_open) * ma
        if target_open > 0.06 or self._mouth_open > 0.08:
            if target_vowel != "n":
                self._mouth_vowel = target_vowel
            elif self._mouth_vowel == "n":
                self._mouth_vowel = "a"
        else:
            self._mouth_vowel = "n"

    # ------------------------------------------------------------------
    # GDI+ Drawing Primitives (Strict Zero-Leak Helpers)
    # ------------------------------------------------------------------
    def _fill_ellipse(
        self, gp: Any, gfx: ctypes.c_void_p, argb: int, x: float, y: float, w: float, h: float
    ) -> None:
        brush = ctypes.c_void_p(0)
        if gp.GdipCreateSolidFill(argb, ctypes.byref(brush)) != 0 or not brush.value:
            return
        try:
            gp.GdipFillEllipse(gfx, brush, x, y, w, h)
        finally:
            gp.GdipDeleteBrush(brush)

    def _draw_ellipse(
        self,
        gp: Any,
        gfx: ctypes.c_void_p,
        argb: int,
        width: float,
        x: float,
        y: float,
        w: float,
        h: float,
    ) -> None:
        pen = ctypes.c_void_p(0)
        if gp.GdipCreatePen1(argb, width, _UNIT_PIXEL, ctypes.byref(pen)) != 0 or not pen.value:
            return
        try:
            gp.GdipDrawEllipse(gfx, pen, x, y, w, h)
        finally:
            gp.GdipDeletePen(pen)

    def _draw_line(
        self,
        gp: Any,
        gfx: ctypes.c_void_p,
        argb: int,
        width: float,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
    ) -> None:
        pen = ctypes.c_void_p(0)
        if gp.GdipCreatePen1(argb, width, _UNIT_PIXEL, ctypes.byref(pen)) != 0 or not pen.value:
            return
        try:
            gp.GdipDrawLine(gfx, pen, x1, y1, x2, y2)
        finally:
            gp.GdipDeletePen(pen)

    def _draw_arc(
        self,
        gp: Any,
        gfx: ctypes.c_void_p,
        argb: int,
        width: float,
        x: float,
        y: float,
        w: float,
        h: float,
        start_deg: float,
        sweep_deg: float,
    ) -> None:
        pen = ctypes.c_void_p(0)
        if gp.GdipCreatePen1(argb, width, _UNIT_PIXEL, ctypes.byref(pen)) != 0 or not pen.value:
            return
        try:
            gp.GdipDrawArc(gfx, pen, x, y, w, h, start_deg, sweep_deg)
        finally:
            gp.GdipDeletePen(pen)

    def _fill_round_rect(
        self,
        gp: Any,
        gfx: ctypes.c_void_p,
        x: float,
        y: float,
        w: float,
        h: float,
        r: float,
        fill_argb: int | None,
        stroke_argb: int | None = None,
        stroke_w: float = 1.5,
    ) -> None:
        path = ctypes.c_void_p(0)
        if gp.GdipCreatePath(_FILL_MODE_ALTERNATE, ctypes.byref(path)) != 0 or not path.value:
            return
        try:
            rad = max(1.0, min(r, w * 0.5, h * 0.5))
            d = rad * 2.0
            gp.GdipAddPathArc(path, x, y, d, d, 180.0, 90.0)
            gp.GdipAddPathArc(path, x + w - d, y, d, d, 270.0, 90.0)
            gp.GdipAddPathArc(path, x + w - d, y + h - d, d, d, 0.0, 90.0)
            gp.GdipAddPathArc(path, x, y + h - d, d, d, 90.0, 90.0)
            gp.GdipClosePathFigure(path)

            if fill_argb is not None:
                brush = ctypes.c_void_p(0)
                if gp.GdipCreateSolidFill(fill_argb, ctypes.byref(brush)) == 0 and brush.value:
                    try:
                        gp.GdipFillPath(gfx, brush, path)
                    finally:
                        gp.GdipDeleteBrush(brush)
            if stroke_argb is not None:
                pen = ctypes.c_void_p(0)
                if (
                    gp.GdipCreatePen1(stroke_argb, stroke_w, _UNIT_PIXEL, ctypes.byref(pen)) == 0
                    and pen.value
                ):
                    try:
                        gp.GdipDrawPath(gfx, pen, path)
                    finally:
                        gp.GdipDeletePen(pen)
        finally:
            gp.GdipDeletePath(path)

    def _draw_text(
        self,
        gp: Any,
        gfx: ctypes.c_void_p,
        text: str,
        x: float,
        y: float,
        w: float,
        h: float,
        size_px: float,
        argb: int,
        *,
        bold: bool = False,
        center: bool = False,
    ) -> None:
        if not text:
            return
        fam = ctypes.c_void_p(0)
        font = ctypes.c_void_p(0)
        sfmt = ctypes.c_void_p(0)
        brush = ctypes.c_void_p(0)
        try:
            st = gp.GdipCreateFontFamilyFromName("Yu Gothic UI", None, ctypes.byref(fam))
            if st != 0 or not fam.value:
                st = gp.GdipCreateFontFamilyFromName("Segoe UI", None, ctypes.byref(fam))
            if st != 0 or not fam.value:
                gp.GdipGetGenericFontFamilySansSerif(ctypes.byref(fam))
            if not fam.value:
                return

            style = _FONT_STYLE_BOLD if bold else _FONT_STYLE_REGULAR
            if gp.GdipCreateFont(fam, max(7.0, size_px), style, _UNIT_PIXEL, ctypes.byref(font)) != 0:
                return
            if gp.GdipCreateStringFormat(0, 0, ctypes.byref(sfmt)) != 0:
                return
            align = _STRING_ALIGN_CENTER if center else _STRING_ALIGN_NEAR
            gp.GdipSetStringFormatAlign(sfmt, align)
            gp.GdipSetStringFormatLineAlign(sfmt, _STRING_ALIGN_CENTER if center else _STRING_ALIGN_NEAR)
            if gp.GdipCreateSolidFill(argb, ctypes.byref(brush)) != 0:
                return
            rect = RectF(float(x), float(y), max(1.0, float(w)), max(1.0, float(h)))
            gp.GdipDrawString(gfx, text, -1, font, ctypes.byref(rect), sfmt, brush)
        finally:
            if brush.value:
                gp.GdipDeleteBrush(brush)
            if sfmt.value:
                gp.GdipDeleteStringFormat(sfmt)
            if font.value:
                gp.GdipDeleteFont(font)
            if fam.value:
                gp.GdipDeleteFontFamily(fam)

    # ------------------------------------------------------------------
    # 2.5D Layered Renderer
    # ------------------------------------------------------------------
    def _rig_pivot(self, name: str, default: tuple[float, float]) -> tuple[float, float]:
        pivots = self._rig.get("pivots") if isinstance(self._rig.get("pivots"), dict) else {}
        val = pivots.get(name)
        if isinstance(val, (list, tuple)) and len(val) >= 2:
            try:
                return (float(val[0]), float(val[1]))
            except (TypeError, ValueError):
                pass
        return default

    def _draw_layered_25d(self, gp: Any, gfx: ctypes.c_void_p, cw: int, ch: int) -> None:
        bw = float(max(1, self._layer_base_w))
        bh = float(max(1, self._layer_base_h))
        rig_w = float(self._rig.get("canvas_width") or 1664.0)
        rig_h = float(self._rig.get("canvas_height") or 2496.0)
        kx = bw / max(1.0, rig_w)
        ky = bh / max(1.0, rig_h)
        k = kx

        top_pad = ch * 0.14
        avail_h = max(16.0, ch - top_pad)
        scale = min(cw / bw, avail_h / bh)
        draw_w = bw * scale
        draw_h = bh * scale
        ox = (cw - draw_w) * 0.5
        oy = ch - draw_h

        def pv(name: str, default: tuple[float, float]) -> tuple[float, float]:
            px, py = self._rig_pivot(name, default)
            return (px * kx, py * ky)

        def draw_img(key: str, dx: float = 0.0, dy: float = 0.0) -> None:
            entry = self._get_layer_entry(key)
            if entry is not None:
                img, (bx, by, cw_b, ch_b) = entry
                gp.GdipDrawImageRect(gfx, img, bx + dx, by + dy, cw_b, ch_b)

        def draw_rot(key: str, pivot: tuple[float, float], deg: float) -> None:
            entry = self._get_layer_entry(key)
            if entry is None:
                return
            img, (bx, by, cw_b, ch_b) = entry
            st_id = wintypes.DWORD(0)
            gp.GdipSaveGraphics(gfx, ctypes.byref(st_id))
            try:
                gp.GdipTranslateWorldTransform(gfx, pivot[0], pivot[1], _MATRIX_ORDER_PREPEND)
                gp.GdipRotateWorldTransform(gfx, deg, _MATRIX_ORDER_PREPEND)
                gp.GdipTranslateWorldTransform(gfx, -pivot[0], -pivot[1], _MATRIX_ORDER_PREPEND)
                gp.GdipDrawImageRect(gfx, img, bx, by, cw_b, ch_b)
            finally:
                gp.GdipRestoreGraphics(gfx, st_id)

        breath = math.sin(self._t * 1.6)
        foot_pv = pv("foot", (832.0, 2346.0))
        neck_pv = pv("neck", (832.0, 539.0))
        back_pv = pv("back_hair", (832.0, 460.0))
        sl_pv = pv("side_hair_l", (706.0, 405.0))
        sr_pv = pv("side_hair_r", (938.0, 405.0))
        mouth_pv = pv("mouth", (831.0, 486.0))

        root_state = wintypes.DWORD(0)
        gp.GdipSaveGraphics(gfx, ctypes.byref(root_state))
        try:
            gp.GdipTranslateWorldTransform(gfx, ox, oy + self._embodied_bounce_y, _MATRIX_ORDER_PREPEND)
            gp.GdipScaleWorldTransform(gfx, scale, scale, _MATRIX_ORDER_PREPEND)

            # Breathing around foot pivot
            gp.GdipTranslateWorldTransform(gfx, foot_pv[0], foot_pv[1], _MATRIX_ORDER_PREPEND)
            gp.GdipScaleWorldTransform(
                gfx, 1.0 - 0.0012 * breath, 1.0 + 0.005 * breath, _MATRIX_ORDER_PREPEND
            )
            gp.GdipTranslateWorldTransform(gfx, -foot_pv[0], -foot_pv[1], _MATRIX_ORDER_PREPEND)

            # Back hair (head sway + spring-damper rotation)
            bh_state = wintypes.DWORD(0)
            gp.GdipSaveGraphics(gfx, ctypes.byref(bh_state))
            try:
                gp.GdipTranslateWorldTransform(gfx, neck_pv[0], neck_pv[1], _MATRIX_ORDER_PREPEND)
                gp.GdipRotateWorldTransform(gfx, self._head_rot, _MATRIX_ORDER_PREPEND)
                gp.GdipTranslateWorldTransform(gfx, -neck_pv[0], -neck_pv[1], _MATRIX_ORDER_PREPEND)
                draw_rot("back_hair", back_pv, self._hair_state["back"][0])
            finally:
                gp.GdipRestoreGraphics(gfx, bh_state)

            # Body & outfit
            outfits_cfg = self._rig.get("outfits") if isinstance(self._rig.get("outfits"), dict) else {}
            spec = outfits_cfg.get(self._outfit) if isinstance(outfits_cfg.get(self._outfit), dict) else {}
            body_key = str(spec.get("body_key") or ("body_bikini" if self._outfit == "bikini" else "body_minimal"))
            if not self._has_layer(body_key):
                body_key = "body_minimal" if self._has_layer("body_minimal") else "body_camisole"
            draw_img(body_key)
            overlay_key = spec.get("overlay_key")
            if isinstance(overlay_key, str):
                draw_img(overlay_key)
            if self._choker:
                draw_img("choker")

            # Head group
            hd_state = wintypes.DWORD(0)
            gp.GdipSaveGraphics(gfx, ctypes.byref(hd_state))
            try:
                gp.GdipTranslateWorldTransform(
                    gfx, self._gaze_x * 6.0 * k, (self._gaze_y * 4.0 + breath * 1.2) * k, _MATRIX_ORDER_PREPEND
                )
                gp.GdipTranslateWorldTransform(gfx, neck_pv[0], neck_pv[1], _MATRIX_ORDER_PREPEND)
                gp.GdipRotateWorldTransform(gfx, self._head_rot, _MATRIX_ORDER_PREPEND)
                gp.GdipTranslateWorldTransform(gfx, -neck_pv[0], -neck_pv[1], _MATRIX_ORDER_PREPEND)

                draw_img("head_face")

                # Eyes: sclera + gaze-offset iris + blink lashes + eyebrows
                if self._eye_open > 0.25:
                    draw_img("sclera")
                    draw_img("iris", self._gaze_x * 12.0 * k, self._gaze_y * 8.0 * k)
                    draw_img("lashes_open")
                else:
                    draw_img("lashes_closed")
                draw_img("eyebrows")

                # 50 Hz 5-vowel mouth
                vowel_keys = {
                    "a": "mouth_open",
                    "i": "mouth_i",
                    "u": "mouth_u",
                    "e": "mouth_e",
                    "o": "mouth_o",
                }
                m_key = "mouth_smile"
                if self._mouth_open > 0.06:
                    cand = vowel_keys.get(self._mouth_vowel, "mouth_open")
                    m_key = cand if self._has_layer(cand) else "mouth_open"
                if not self._has_layer(m_key):
                    m_key = "mouth_smile"
                if self._has_layer(m_key):
                    m_state = wintypes.DWORD(0)
                    gp.GdipSaveGraphics(gfx, ctypes.byref(m_state))
                    try:
                        if m_key != "mouth_smile":
                            sy = 0.62 + self._mouth_open * 0.45
                            sx = 0.96 + self._mouth_open * 0.05
                            gp.GdipTranslateWorldTransform(
                                gfx, mouth_pv[0], mouth_pv[1], _MATRIX_ORDER_PREPEND
                            )
                            gp.GdipScaleWorldTransform(gfx, sx, sy, _MATRIX_ORDER_PREPEND)
                            gp.GdipTranslateWorldTransform(
                                gfx, -mouth_pv[0], -mouth_pv[1], _MATRIX_ORDER_PREPEND
                            )
                        draw_img(m_key)
                    finally:
                        gp.GdipRestoreGraphics(gfx, m_state)

                # Bangs + spring-damper side hair + headdress
                draw_img("bangs")
                draw_rot("side_hair_l", sl_pv, self._hair_state["side_l"][0])
                draw_rot("side_hair_r", sr_pv, self._hair_state["side_r"][0])
                if self._headdress:
                    draw_img("headdress")
            finally:
                gp.GdipRestoreGraphics(gfx, hd_state)
        finally:
            gp.GdipRestoreGraphics(gfx, root_state)

    # ------------------------------------------------------------------
    # Procedural 2D GDI+ Renderer (Zero External Assets)
    # ------------------------------------------------------------------
    def _draw_procedural_2d(self, gp: Any, gfx: ctypes.c_void_p, cw: int, ch: int) -> None:
        pal = _PALETTES.get(self._outfit, _PALETTES["maid"])
        s = min(cw / float(_BASE_CANVAS_W), ch / float(_BASE_CANVAS_H))
        ox = (cw - _BASE_CANVAS_W * s) * 0.5
        oy = ch - _BASE_CANVAS_H * s

        breath = math.sin(self._t * 1.6)
        bob = breath * 2.4

        root_state = wintypes.DWORD(0)
        gp.GdipSaveGraphics(gfx, ctypes.byref(root_state))
        try:
            gp.GdipTranslateWorldTransform(gfx, ox, oy + self._embodied_bounce_y, _MATRIX_ORDER_PREPEND)
            gp.GdipScaleWorldTransform(gfx, s, s, _MATRIX_ORDER_PREPEND)

            # Soft ambient floor shadow
            self._fill_ellipse(gp, gfx, _argb(56, 15, 22, 38), 76.0, 408.0, 148.0, 22.0)

            # Back hair (with spring-damper sway)
            bh_state = wintypes.DWORD(0)
            gp.GdipSaveGraphics(gfx, ctypes.byref(bh_state))
            try:
                gp.GdipTranslateWorldTransform(gfx, 150.0, 175.0 + bob, _MATRIX_ORDER_PREPEND)
                gp.GdipRotateWorldTransform(gfx, self._hair_state["back"][0] * 0.65, _MATRIX_ORDER_PREPEND)
                gp.GdipTranslateWorldTransform(gfx, -150.0, -(175.0 + bob), _MATRIX_ORDER_PREPEND)
                self._fill_round_rect(gp, gfx, 78.0, 130.0 + bob, 144.0, 210.0, 64.0, _HAIR_DEEP)
                self._fill_ellipse(gp, gfx, _HAIR_MAIN, 82.0, 120.0 + bob, 136.0, 146.0)
            finally:
                gp.GdipRestoreGraphics(gfx, bh_state)

            # Torso / Outfit silhouette
            self._fill_round_rect(
                gp, gfx, 96.0, 276.0 + bob * 0.6, 108.0, 140.0, 40.0, pal["main"], _INK_COLOR, 2.0
            )
            # Apron / inner accent panel
            self._fill_round_rect(
                gp, gfx, 124.0, 286.0 + bob * 0.6, 52.0, 122.0, 18.0, pal["acc"]
            )
            # Collar / ribbon trim
            self._fill_ellipse(gp, gfx, pal["trim"], 136.0, 282.0 + bob * 0.6, 28.0, 16.0)
            # Neck
            self._fill_round_rect(gp, gfx, 136.0, 248.0 + bob * 0.8, 28.0, 36.0, 10.0, _SKIN_SHADE)
            if self._choker:
                self._fill_round_rect(gp, gfx, 134.0, 266.0 + bob * 0.8, 32.0, 7.0, 3.0, pal["main"])

            # Head group (sway + tilt)
            hd_state = wintypes.DWORD(0)
            gp.GdipSaveGraphics(gfx, ctypes.byref(hd_state))
            try:
                gp.GdipTranslateWorldTransform(gfx, 150.0, 250.0 + bob, _MATRIX_ORDER_PREPEND)
                gp.GdipRotateWorldTransform(gfx, self._head_rot, _MATRIX_ORDER_PREPEND)
                gp.GdipTranslateWorldTransform(gfx, -150.0, -(250.0 + bob), _MATRIX_ORDER_PREPEND)

                # Face oval
                self._fill_ellipse(gp, gfx, _SKIN_LIGHT, 94.0, 136.0 + bob, 112.0, 122.0)
                self._draw_ellipse(gp, gfx, _argb(140, 104, 78, 86), 1.6, 94.0, 136.0 + bob, 112.0, 122.0)

                # Cheek blush
                self._fill_ellipse(gp, gfx, _BLUSH_COLOR, 104.0, 206.0 + bob, 22.0, 11.0)
                self._fill_ellipse(gp, gfx, _BLUSH_COLOR, 174.0, 206.0 + bob, 22.0, 11.0)

                # Eyes (left & right)
                gdx = self._gaze_x * 4.0
                gdy = self._gaze_y * 2.5
                for ex in (122.0, 178.0):
                    ey = 192.0 + bob
                    if self._eye_open > 0.25:
                        eh = 22.0 * self._eye_open
                        self._fill_ellipse(gp, gfx, _SCLERA_COLOR, ex - 13.0, ey - eh * 0.5, 26.0, eh)
                        self._fill_ellipse(
                            gp, gfx, pal["iris"], ex - 8.5 + gdx, ey - eh * 0.42 + gdy, 17.0, eh * 0.84
                        )
                        self._fill_ellipse(
                            gp, gfx, pal["iris_dark"], ex - 4.5 + gdx, ey - eh * 0.22 + gdy, 9.0, eh * 0.46
                        )
                        self._fill_ellipse(
                            gp, gfx, _argb(245, 255, 255, 255), ex - 5.5 + gdx, ey - eh * 0.34 + gdy, 5.0, 5.0
                        )
                        self._draw_arc(gp, gfx, _INK_COLOR, 2.4, ex - 14.0, ey - eh * 0.55, 28.0, eh * 0.9, 195.0, 150.0)
                    else:
                        self._draw_arc(gp, gfx, _INK_COLOR, 2.4, ex - 13.0, ey - 4.0, 26.0, 12.0, 15.0, 150.0)
                    # Eyebrow
                    self._draw_arc(gp, gfx, _HAIR_DEEP, 2.0, ex - 12.0, ey - 22.0, 24.0, 10.0, 200.0, 140.0)

                # Animated 5-vowel mouth
                mx, my = 150.0, 228.0 + bob
                if self._mouth_open <= 0.06 or self._mouth_vowel == "n":
                    self._draw_arc(gp, gfx, _INK_COLOR, 2.0, mx - 9.0, my - 5.0, 18.0, 10.0, 20.0, 140.0)
                else:
                    v = self._mouth_vowel
                    mw = {"a": 16.0, "i": 20.0, "u": 10.0, "e": 18.0, "o": 13.0}.get(v, 15.0)
                    mh = {"a": 15.0, "i": 7.0, "u": 10.0, "e": 10.0, "o": 15.0}.get(v, 12.0)
                    mh = max(4.0, mh * (0.45 + 0.65 * self._mouth_open))
                    self._fill_ellipse(gp, gfx, _MOUTH_INNER, mx - mw * 0.5, my - mh * 0.45, mw, mh)
                    self._draw_ellipse(gp, gfx, _INK_COLOR, 1.5, mx - mw * 0.5, my - mh * 0.45, mw, mh)

                # Front bangs
                self._fill_round_rect(gp, gfx, 90.0, 126.0 + bob, 120.0, 44.0, 22.0, _HAIR_MAIN)
                self._fill_ellipse(gp, gfx, _HAIR_HIGHLIGHT, 118.0, 134.0 + bob, 64.0, 12.0)

                # Side hair locks (spring-damper physics)
                for side_key, sx, sign in (("side_l", 84.0, -1.0), ("side_r", 190.0, 1.0)):
                    sh_state = wintypes.DWORD(0)
                    gp.GdipSaveGraphics(gfx, ctypes.byref(sh_state))
                    try:
                        px = sx + (13.0 if sign < 0 else 13.0)
                        py = 166.0 + bob
                        gp.GdipTranslateWorldTransform(gfx, px, py, _MATRIX_ORDER_PREPEND)
                        gp.GdipRotateWorldTransform(
                            gfx, self._hair_state[side_key][0] * 0.85, _MATRIX_ORDER_PREPEND
                        )
                        gp.GdipTranslateWorldTransform(gfx, -px, -py, _MATRIX_ORDER_PREPEND)
                        self._fill_round_rect(gp, gfx, sx, 160.0 + bob, 26.0, 118.0, 13.0, _HAIR_MAIN)
                    finally:
                        gp.GdipRestoreGraphics(gfx, sh_state)

                # Optional headdress
                if self._headdress:
                    self._fill_round_rect(
                        gp, gfx, 108.0, 116.0 + bob, 84.0, 16.0, 8.0, pal["acc"], pal["trim"], 1.4
                    )

                # Small emotion / status badge when unlocked or emotive
                if self._emotion != "neutral" or not self.config.locked:
                    badge_txt = self._emotion.upper() if self._emotion != "neutral" else "DRAG"
                    badge_bg = _argb(196, 30, 42, 68) if self.config.locked else _argb(204, 34, 92, 148)
                    self._fill_round_rect(
                        gp, gfx, 198.0, 126.0 + bob, 56.0, 18.0, 9.0, badge_bg, _argb(180, 140, 210, 255), 1.0
                    )
                    self._draw_text(
                        gp, gfx, badge_txt[:8], 198.0, 126.0 + bob, 56.0, 18.0, 9.5,
                        _argb(255, 240, 248, 255), bold=True, center=True,
                    )
            finally:
                gp.GdipRestoreGraphics(gfx, hd_state)
        finally:
            gp.GdipRestoreGraphics(gfx, root_state)

    # ------------------------------------------------------------------
    # Phase 6 Murmur Speech Bubble Renderer
    # ------------------------------------------------------------------
    def _draw_murmur_bubble(self, gp: Any, gfx: ctypes.c_void_p, cw: int, ch: int) -> None:
        now = time.monotonic()
        with self._lock:
            if not self._murmur_text or now >= self._murmur_expires_at:
                self._murmur_ok_rect = None
                return
            lbl = f"[{self._murmur_pc_label}] " if self._murmur_pc_label else ""
            text = (lbl + self._murmur_text)[:180]
            show_ok = (not self.config.locked) and self._murmur_show_confirm

        pad = max(6.0, cw * 0.03)
        bx = pad
        by = 6.0
        bw = max(80.0, cw - pad * 2.0)
        bh = min(96.0, max(54.0, ch * 0.20))

        self._fill_round_rect(
            gp,
            gfx,
            bx,
            by,
            bw,
            bh,
            14.0,
            _argb(226, 20, 26, 40),
            _argb(210, 108, 186, 255),
            1.6,
        )

        text_w = bw - 20.0 - (46.0 if show_ok else 0.0)
        font_px = max(10.5, min(14.0, 12.0 * self.config.scale))
        self._draw_text(
            gp,
            gfx,
            text,
            bx + 10.0,
            by + 7.0,
            max(40.0, text_w),
            bh - 14.0,
            font_px,
            _argb(255, 240, 246, 255),
            bold=False,
            center=False,
        )

        if show_ok:
            ok_w = 40.0
            ok_h = 22.0
            ok_x = bx + bw - ok_w - 8.0
            ok_y = by + bh - ok_h - 8.0
            self._fill_round_rect(
                gp,
                gfx,
                ok_x,
                ok_y,
                ok_w,
                ok_h,
                7.0,
                _argb(235, 44, 126, 214),
                _argb(220, 170, 224, 255),
                1.0,
            )
            self._draw_text(
                gp,
                gfx,
                "OK",
                ok_x,
                ok_y,
                ok_w,
                ok_h,
                10.5,
                _argb(255, 255, 255, 255),
                bold=True,
                center=True,
            )
            with self._lock:
                self._murmur_ok_rect = (ok_x, ok_y, ok_x + ok_w, ok_y + ok_h)
        else:
            with self._lock:
                self._murmur_ok_rect = None

    def _draw_embodied_badge(self, gp: Any, gfx: ctypes.c_void_p, cw: int, ch: int) -> None:
        """Render a lightweight translucent rounded status pill near the mascot shoulder when active."""
        if self._embodied_state in ("idle_relax", "idle_wander"):
            return
        label = (self._embodied_badge_ja if self._lang == "ja" else self._embodied_badge_en).strip()
        if not label:
            return
        pill_h = 24.0
        est_w = max(72.0, min(float(cw) - 24.0, 22.0 + len(label) * (12.5 if self._lang == "ja" else 7.6)))
        px = max(8.0, (float(cw) - est_w) * 0.5)
        py = max(8.0, float(ch) * 0.04)
        # Accent border by state
        if self._embodied_state == "eureka":
            border = _argb(235, 255, 211, 122)
            bg = _argb(208, 44, 34, 16)
        elif self._embodied_state == "searching":
            border = _argb(230, 114, 196, 255)
            bg = _argb(204, 18, 34, 52)
        elif self._embodied_state == "thinking":
            border = _argb(230, 188, 152, 255)
            bg = _argb(204, 32, 22, 52)
        elif self._embodied_state == "speaking":
            border = _argb(230, 139, 230, 168)
            bg = _argb(204, 18, 40, 28)
        else:
            border = _argb(215, 164, 180, 210)
            bg = _argb(198, 22, 26, 38)
        self._fill_round_rect(gp, gfx, px, py, est_w, pill_h, 12.0, bg, border, 1.4)
        self._draw_text(
            gp,
            gfx,
            label,
            px + 6.0,
            py + 2.0,
            est_w - 12.0,
            pill_h - 4.0,
            10.5,
            _argb(248, 245, 248, 255),
            bold=True,
            center=True,
        )

    def apply_embodied_state(self, payload: Mapping[str, Any]) -> None:
        """Apply an embodied_state payload (from SSE or offscreen test) thread-safely."""
        st = str(payload.get("state") or "idle_relax").strip().lower()
        gm = str(payload.get("gaze_mode") or "natural_idle").strip().lower()
        b_ja = str(payload.get("badge_ja") or "").strip()
        b_en = str(payload.get("badge_en") or "").strip()
        emo = str(payload.get("emotion_hint") or "").strip().lower()
        try:
            ttl = float(payload.get("ttl_sec") or 0.0)
        except (TypeError, ValueError):
            ttl = 0.0
        now = time.monotonic()
        self._embodied_state = st
        self._embodied_gaze_mode = gm
        self._embodied_badge_ja = b_ja
        self._embodied_badge_en = b_en
        self._embodied_until = (now + ttl) if (st != "idle_relax" and ttl > 0.0) else 0.0
        if st == "eureka":
            self._embodied_eureka_t0 = now
        if emo:
            self._emotion = emo
            self._emotion_until = now + (ttl if ttl > 0.0 else 6.0)
        with self._lock:
            self._pending_sync["_redraw"] = True
        self._post_sync_wakeup()

    # ------------------------------------------------------------------
    # Frame Compositor (UpdateLayeredWindow)
    # ------------------------------------------------------------------
    def _present_layered_window(self) -> bool:
        """Push the current DIB buffer/alpha/position to DWM without re-running GDI+ drawing."""
        if not self._hwnd or not self._mem_dc or self._api is None:
            return False
        w, h = self._dib_w, self._dib_h
        if w <= 0 or h <= 0:
            return False
        api = self._api
        blend = BLENDFUNCTION(
            AC_SRC_OVER,
            0,
            0 if self.offscreen_test_mode else max(0, min(255, int(self.current_alpha))),
            AC_SRC_ALPHA,
        )
        dst_pt = POINT(int(self._win_x), int(self._win_y))
        src_pt = POINT(0, 0)
        sz = SIZE(int(w), int(h))

        screen_dc = api.user32.GetDC(None)
        try:
            return bool(
                api.user32.UpdateLayeredWindow(
                    wintypes.HWND(self._hwnd),
                    screen_dc,
                    ctypes.byref(dst_pt),
                    ctypes.byref(sz),
                    wintypes.HDC(self._mem_dc),
                    ctypes.byref(src_pt),
                    0,
                    ctypes.byref(blend),
                    ULW_ALPHA,
                )
            )
        finally:
            if screen_dc:
                api.user32.ReleaseDC(None, screen_dc)

    def render_frame(self, dt: float | None = None) -> bool:
        """Render one per-pixel alpha frame onto 32bppPARGB Scan0 DIB and push via `UpdateLayeredWindow`."""
        if not self._hwnd or not self._mem_dc or not self._bits_ptr or self._api is None:
            return False

        now = time.monotonic()
        if dt is None:
            dt = max(0.001, min(0.1, now - self._last_frame_mono))
        self._last_frame_mono = now
        self._step_animation(dt)

        w, h = self._dib_w, self._dib_h
        if w <= 0 or h <= 0:
            return False

        # Zero-clear 32-bit BGRA pixel buffer before every frame
        ctypes.memset(self._bits_ptr, 0, w * h * 4)

        api = self._api
        gp = api.gdiplus
        target_bmp = ctypes.c_void_p(0)
        st_b = gp.GdipCreateBitmapFromScan0(
            w, h, w * 4, _PIXEL_FORMAT_32BPP_PARGB, self._bits_ptr, ctypes.byref(target_bmp)
        )
        if st_b != 0 or not target_bmp.value:
            return False

        gfx = ctypes.c_void_p(0)
        try:
            st = gp.GdipGetImageGraphicsContext(target_bmp, ctypes.byref(gfx))
            if st != 0 or not gfx.value:
                return False
            try:
                gp.GdipSetSmoothingMode(gfx, _SMOOTHING_MODE_ANTIALIAS)
                gp.GdipSetInterpolationMode(gfx, _INTERPOLATION_MODE_BILINEAR)
                gp.GdipSetPixelOffsetMode(gfx, _PIXEL_OFFSET_MODE_HIGH_QUALITY)
                gp.GdipSetTextRenderingHint(gfx, _TEXT_RENDERING_ANTIALIAS)

                if self._active_render_mode == "layered_25d" and self._layered_available:
                    self._draw_layered_25d(gp, gfx, w, h)
                else:
                    self._draw_procedural_2d(gp, gfx, w, h)

                self._draw_embodied_badge(gp, gfx, w, h)
                self._draw_murmur_bubble(gp, gfx, w, h)
            finally:
                gp.GdipDeleteGraphics(gfx)
        finally:
            gp.GdipDisposeImage(target_bmp)

        ok = self._present_layered_window()
        self._frame_count += 1
        return ok

    def _target_frame_interval_ms(self) -> int:
        if self._is_speaking():
            return 25  # ~40 fps during lip-sync
        if self._power_saver_active:
            return 110  # ~9 fps in game
        return 66  # ~15 fps gentle idle (drag uses zero-redraw SetWindowPos)

    def _reschedule_frame_timer(self) -> None:
        if not self._hwnd or self._api is None or self.offscreen_test_mode:
            return
        want_ms = self._target_frame_interval_ms()
        if want_ms != self._last_timer_ms:
            self._api.user32.SetTimer(wintypes.HWND(self._hwnd), _TIMER_FRAME, want_ms, None)
            self._last_timer_ms = want_ms

    # ------------------------------------------------------------------
    # Unlocked Mouse Interactions & Native Context Menu
    # ------------------------------------------------------------------
    def _apply_scale(
        self,
        new_scale: float,
        *,
        persist: bool = True,
        notify_server: bool = True,
        anchor_bottom_center: bool = True,
    ) -> None:
        clamped = round(_clamp_float(new_scale, _SCALE_MIN, _SCALE_MAX, 1.0), 3)
        if abs(clamped - self.config.scale) < 0.001:
            return
        old_w, old_h = int(self._win_w), int(self._win_h)
        old_x, old_y = int(self._win_x), int(self._win_y)
        nw = max(120, int(round(_BASE_CANVAS_W * clamped)))
        nh = max(176, int(round(_BASE_CANVAS_H * clamped)))

        if anchor_bottom_center:
            foot_x = old_x + old_w * 0.5
            foot_y = old_y + old_h
            new_x = int(round(foot_x - nw * 0.5))
            new_y = int(round(foot_y - nh))
            if self._api is not None and not self.offscreen_test_mode:
                new_x, new_y = self._clamp_position_to_monitors(new_x, new_y, nw, nh)
            self._win_x = int(new_x)
            self._win_y = int(new_y)
            self.config.x = int(new_x)
            self.config.y = int(new_y)

        self.config.scale = clamped
        if self._hwnd and self._api is not None:
            self._ensure_dib(nw, nh)
            self._api.user32.SetWindowPos(
                wintypes.HWND(self._hwnd),
                HWND_TOPMOST,
                int(self._win_x),
                int(self._win_y),
                int(nw),
                int(nh),
                SWP_NOACTIVATE,
            )
        else:
            self._win_w = nw
            self._win_h = nh

        if persist:
            self._persist_config_local()
        if notify_server:
            self._post_overlay_config_async()
        if self._hwnd and self._api is not None:
            self.render_frame(dt=0.016)

    def reset_position_and_scale(self, *, persist: bool = True, notify_server: bool = True) -> None:
        """Reset mascot to default bottom-right work-area position and 1.0x scale."""
        nw, nh = _BASE_CANVAS_W, _BASE_CANVAS_H
        self.config.scale = 1.0
        self._win_w = nw
        self._win_h = nh
        if self._api is not None:
            dx, dy = self._compute_default_position(self._api)
        else:
            dx, dy = (0, 0)
        self._win_x = int(dx)
        self._win_y = int(dy)
        self.config.x = int(dx)
        self.config.y = int(dy)
        if self._hwnd and self._api is not None:
            self._ensure_dib(nw, nh)
            self._api.user32.SetWindowPos(
                wintypes.HWND(self._hwnd),
                HWND_TOPMOST,
                int(self._win_x),
                int(self._win_y),
                int(nw),
                int(nh),
                SWP_NOACTIVATE,
            )
            self.render_frame(dt=0.016)
        if persist:
            self._persist_config_local()
        if notify_server:
            self._post_overlay_config_async()

    def _show_context_menu(self) -> None:
        if not self._hwnd or self._api is None or self.offscreen_test_mode:
            return
        api = self._api
        u = api.user32
        ja = self._lang == "ja"

        hmenu = u.CreatePopupMenu()
        if not hmenu:
            return
        unattached: list[int] = []
        cmd_actions: dict[int, tuple[str, Any]] = {}
        next_id = 2001

        def add_item(menu: int, label: str, action: str, arg: Any = None, checked: bool = False) -> None:
            nonlocal next_id
            cid = next_id
            next_id += 1
            flags = MF_STRING | (MF_CHECKED if checked else 0)
            u.AppendMenuW(menu, flags, cid, label)
            cmd_actions[cid] = (action, arg)

        try:
            lock_lbl = (
                "マウス貫通ロック (Alt+Shift+L)" if ja else "Lock Click-Through (Alt+Shift+L)"
            )
            add_item(hmenu, lock_lbl, "toggle_lock", None, checked=self.config.locked)
            fade_lbl = (
                "ロック中マウス接近で半透明化" if ja else "Hover Ghost-Fade When Locked"
            )
            add_item(
                hmenu, fade_lbl, "toggle_hover_fade", None, checked=self.config.hover_fade_when_locked
            )
            u.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)

            # Profile submenu
            sub_prof = u.CreatePopupMenu()
            if sub_prof:
                unattached.append(int(sub_prof))
                profiles = list(self._profiles_cache)
                if profiles:
                    for prof in profiles[:16]:
                        pid = str(prof.get("profile_id") or prof.get("id") or "")
                        pname = str(prof.get("label") or prof.get("display_name") or prof.get("name") or pid or "Profile")
                        add_item(
                            sub_prof,
                            pname,
                            "set_profile",
                            pid,
                            checked=(pid != "" and pid == self._active_profile_id),
                        )
                else:
                    u.AppendMenuW(
                        sub_prof, MF_STRING | MF_GRAYED, 0, "Default" if not ja else "既定プロファイル"
                    )
                if u.AppendMenuW(
                    hmenu, MF_POPUP, int(sub_prof), "プロファイル" if ja else "Profile"
                ):
                    unattached.remove(int(sub_prof))

            # Mode submenu
            sub_mode = u.CreatePopupMenu()
            if sub_mode:
                unattached.append(int(sub_mode))
                add_item(
                    sub_mode, "2.5D Layered", "set_mode", "layered_25d",
                    checked=(self._render_mode_pref == "layered_25d"),
                )
                add_item(
                    sub_mode, "Procedural 2D", "set_mode", "procedural_2d",
                    checked=(self._render_mode_pref == "procedural_2d"),
                )
                add_item(
                    sub_mode, "Auto", "set_mode", "auto",
                    checked=(self._render_mode_pref == "auto"),
                )
                u.AppendMenuW(sub_mode, MF_SEPARATOR, 0, None)
                add_item(
                    sub_mode,
                    "3D VRM / ステージ窓を開く" if ja else "Open 3D VRM / Stage Window",
                    "open_vrm_window",
                    None,
                )
                if u.AppendMenuW(
                    hmenu, MF_POPUP, int(sub_mode), "表示モード" if ja else "Render Mode"
                ):
                    unattached.remove(int(sub_mode))

            # Outfit submenu
            sub_outfit = u.CreatePopupMenu()
            if sub_outfit:
                unattached.append(int(sub_outfit))
                for of_name in VALID_OUTFITS:
                    add_item(
                        sub_outfit, of_name, "set_outfit", of_name, checked=(self._outfit == of_name)
                    )
                if u.AppendMenuW(hmenu, MF_POPUP, int(sub_outfit), "衣装" if ja else "Outfit"):
                    unattached.remove(int(sub_outfit))

            add_item(
                hmenu,
                "カチューシャ" if ja else "Headdress",
                "toggle_headdress",
                None,
                checked=bool(self._headdress),
            )

            # Scale submenu
            sub_scale = u.CreatePopupMenu()
            if sub_scale:
                unattached.append(int(sub_scale))
                scale_choices = (
                    (0.5, "50%"),
                    (0.75, "75%"),
                    (1.0, "100% (標準)" if ja else "100% (Default)"),
                    (1.25, "125%"),
                    (1.5, "150%"),
                )
                for s_val, s_lbl in scale_choices:
                    add_item(
                        sub_scale,
                        s_lbl,
                        "set_scale",
                        s_val,
                        checked=(abs(self.config.scale - s_val) < 0.03),
                    )
                if u.AppendMenuW(
                    hmenu, MF_POPUP, int(sub_scale), "サイズ (Scale)" if ja else "Scale"
                ):
                    unattached.remove(int(sub_scale))

            add_item(
                hmenu,
                "位置・サイズを初期値に戻す" if ja else "Reset Position & Size",
                "reset_position",
                None,
            )
            add_item(
                hmenu,
                "音声読み上げ (TTS)" if ja else "Voice Speech (TTS)",
                "toggle_tts_voice",
                None,
                checked=bool(self._tts_voice_enabled),
            )

            u.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            add_item(hmenu, "マスコットを隠す" if ja else "Hide Overlay", "hide", None)

            pt = POINT()
            u.GetCursorPos(ctypes.byref(pt))
            u.SetForegroundWindow(wintypes.HWND(self._hwnd))
            chosen = int(
                u.TrackPopupMenu(
                    hmenu,
                    TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                    int(pt.x),
                    int(pt.y),
                    0,
                    wintypes.HWND(self._hwnd),
                    None,
                )
            )
            u.PostMessageW(wintypes.HWND(self._hwnd), WM_NULL, 0, 0)
        finally:
            for orphan in unattached:
                try:
                    u.DestroyMenu(wintypes.HMENU(orphan))
                except Exception:
                    pass
            try:
                u.DestroyMenu(hmenu)
            except Exception:
                pass

        if chosen and chosen in cmd_actions:
            self._dispatch_menu_action(*cmd_actions[chosen])

    def _dispatch_menu_action(self, action: str, arg: Any) -> None:
        if action == "toggle_lock":
            self.set_locked(not self.config.locked, persist=True, notify_server=True)
        elif action == "toggle_hover_fade":
            self.config.hover_fade_when_locked = not self.config.hover_fade_when_locked
            self.update_hover_fade_now(instant=True)
            self._persist_config_local()
            self._post_overlay_config_async()
            self.render_frame(dt=0.016)
        elif action == "set_mode" and isinstance(arg, str):
            self.set_render_mode(arg)
            self._post_json_async("/v1/avatar/config", {"render_mode": arg})
            self.render_frame(dt=0.016)
        elif action == "set_outfit" and isinstance(arg, str):
            with self._lock:
                self._outfit = arg
                hd = bool(self._headdress)
            self._post_json_async("/v1/avatar/config", {"outfit": arg, "headdress": hd})
            self.render_frame(dt=0.016)
        elif action == "toggle_headdress":
            with self._lock:
                self._headdress = not self._headdress
                hd = bool(self._headdress)
            self._post_json_async("/v1/avatar/config", {"headdress": hd})
            self.render_frame(dt=0.016)
        elif action == "set_scale" and isinstance(arg, (int, float)):
            self._apply_scale(float(arg), persist=True, notify_server=True)
        elif action == "reset_position":
            self.reset_position_and_scale(persist=True, notify_server=True)
        elif action == "toggle_tts_voice":
            with self._lock:
                self._tts_voice_enabled = not self._tts_voice_enabled
                en = bool(self._tts_voice_enabled)
            self._post_json_async("/v1/ui/prefs", {"tts_voice_enabled": en})
        elif action == "set_profile" and isinstance(arg, str) and arg:
            self._active_profile_id = arg
            self._post_json_async("/v1/avatar/select", {"active_profile": arg})
        elif action == "open_vrm_window":
            url = f"http://{self.host}:{self.port}/avatar"
            threading.Thread(target=launch_avatar_window, args=(url,), daemon=True).start()
        elif action == "hide":
            self.config.enabled = False
            self._persist_config_local()
            self._post_overlay_config_async()
            self.close()

    def _confirm_active_murmur(self) -> None:
        with self._lock:
            mid = self._murmur_id
        self.hide_murmur()
        body: dict[str, Any] = {"verdict": "confirm"}
        if mid:
            body["murmur_id"] = mid
        self._post_json_async("/v1/murmurs/feedback", body)
        self.render_frame(dt=0.016)

    def _apply_pending_sync(self) -> None:
        with self._lock:
            patch = dict(self._pending_sync)
            self._pending_sync.clear()
        if not patch:
            return
        if patch.get("_shutdown"):
            self._destroy_window_on_owner_thread()
            if self._api is not None:
                self._api.user32.PostQuitMessage(0)
            return
        if patch.get("_reset_position"):
            self.reset_position_and_scale(persist=True, notify_server=False)
            if "locked" in patch:
                self.set_locked(bool(patch["locked"]), persist=False, notify_server=False)
            return
        if "scale" in patch:
            self._apply_scale(patch["scale"], persist=False, notify_server=False)
        moved = False
        if "x" in patch and patch["x"] is not None:
            self._win_x = int(patch["x"])
            moved = True
        if "y" in patch and patch["y"] is not None:
            self._win_y = int(patch["y"])
            moved = True
        if moved:
            if self._api is not None:
                self._win_x, self._win_y = self._clamp_position_to_monitors(
                    self._win_x, self._win_y, self._win_w, self._win_h
                )
            self.config.x = int(self._win_x)
            self.config.y = int(self._win_y)
            if self._hwnd and self._api is not None:
                self._api.user32.SetWindowPos(
                    wintypes.HWND(self._hwnd),
                    HWND_TOPMOST,
                    int(self._win_x),
                    int(self._win_y),
                    0,
                    0,
                    SWP_NOSIZE | SWP_NOACTIVATE,
                )
        if "opacity" in patch:
            self.config.opacity = _clamp_float(patch["opacity"], _OPACITY_MIN, _OPACITY_MAX, 0.96)
        if "hover_fade_when_locked" in patch:
            self.config.hover_fade_when_locked = bool(patch["hover_fade_when_locked"])
        if "assets_dir" in patch:
            self.load_assets_dir(patch["assets_dir"])
        if "locked" in patch:
            self.set_locked(bool(patch["locked"]), persist=False, notify_server=False)
        else:
            self.update_hover_fade_now(instant=True)
            self.render_frame(dt=0.016)

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        api = self._api
        if api is None:
            return 0

        if msg == WM_TIMER:
            if wparam == _TIMER_FRAME:
                if not self._dragging:
                    self.render_frame()
                    self._reschedule_frame_timer()
                return 0
            if wparam == _TIMER_HOVER:
                prev = self.current_alpha
                cur = self.update_hover_fade_now(instant=False)
                if cur != prev:
                    self._present_layered_window()
                return 0

        if msg == WM_APP_SYNC:
            self._apply_pending_sync()
            return 0

        if msg == WM_LBUTTONDOWN and not self.config.locked:
            lx = float(_signed_loword(lparam))
            ly = float(_signed_hiword(lparam))
            with self._lock:
                ok_rect = self._murmur_ok_rect
            if ok_rect is not None and ok_rect[0] <= lx <= ok_rect[2] and ok_rect[1] <= ly <= ok_rect[3]:
                self._pressing_murmur_ok = True
                return 0
            pos = self._get_cursor_screen_pos()
            if pos is not None:
                self._dragging = True
                self._drag_start_cursor = pos
                self._drag_start_win = (self._win_x, self._win_y)
                api.user32.SetCapture(wintypes.HWND(hwnd))
            return 0

        if msg == WM_MOUSEMOVE and self._dragging and not self.config.locked:
            pos = self._get_cursor_screen_pos()
            if pos is not None:
                nx = self._drag_start_win[0] + (pos[0] - self._drag_start_cursor[0])
                ny = self._drag_start_win[1] + (pos[1] - self._drag_start_cursor[1])
                if nx != self._win_x or ny != self._win_y:
                    self._win_x = nx
                    self._win_y = ny
                    api.user32.SetWindowPos(
                        wintypes.HWND(hwnd),
                        HWND_TOPMOST,
                        int(nx),
                        int(ny),
                        0,
                        0,
                        SWP_NOSIZE | SWP_NOACTIVATE,
                    )
            return 0

        if msg == WM_LBUTTONUP:
            if self._pressing_murmur_ok:
                self._pressing_murmur_ok = False
                lx = float(_signed_loword(lparam))
                ly = float(_signed_hiword(lparam))
                with self._lock:
                    ok_rect = self._murmur_ok_rect
                if (
                    ok_rect is not None
                    and ok_rect[0] <= lx <= ok_rect[2]
                    and ok_rect[1] <= ly <= ok_rect[3]
                ):
                    self._confirm_active_murmur()
                return 0
            if self._dragging:
                self._dragging = False
                api.user32.ReleaseCapture()
                self.config.x = int(self._win_x)
                self.config.y = int(self._win_y)
                self._persist_config_local()
                self._post_overlay_config_async()
                self._reschedule_frame_timer()
            return 0

        if msg == WM_CAPTURECHANGED:
            if self._dragging:
                self._dragging = False
                if (self._win_x, self._win_y) != self._drag_start_win:
                    self.config.x = int(self._win_x)
                    self.config.y = int(self._win_y)
                    self._persist_config_local()
                    self._post_overlay_config_async()
            return 0

        if msg == WM_MOUSEWHEEL and not self.config.locked:
            delta = _signed_hiword(wparam)
            step = 0.08 if delta > 0 else -0.08
            self._apply_scale(self.config.scale + step, persist=True, notify_server=True)
            return 0

        if msg in (WM_RBUTTONUP, WM_CONTEXTMENU) and not self.config.locked:
            self._show_context_menu()
            return 0

        if msg == WM_CLOSE:
            self._destroy_window_on_owner_thread()
            api.user32.PostQuitMessage(0)
            return 0

        if msg == WM_DESTROY:
            api.user32.PostQuitMessage(0)
            return 0

        return int(api.user32.DefWindowProcW(wintypes.HWND(hwnd), msg, wparam, lparam))

    # ------------------------------------------------------------------
    # HTTP Sync & Non-Blocking SSE Client
    # ------------------------------------------------------------------
    def _persist_config_local(self) -> None:
        if self.offscreen_test_mode:
            return
        try:
            save_overlay_config(self.config, self.runtime_dir)
        except Exception:
            pass

    def _post_json_async(self, path: str, body: dict[str, Any]) -> None:
        if self.offscreen_test_mode:
            return

        def _worker() -> None:
            url = f"http://{self.host}:{self.port}{path}"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                url, data=data, headers={"Content-Type": "application/json"}, method="POST"
            )
            try:
                with urllib.request.urlopen(req, timeout=2.0):
                    pass
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _post_overlay_config_async(self) -> None:
        self._post_json_async("/v1/overlay/config", self.config.to_dict())

    def _fetch_initial_state(self) -> None:
        if self.offscreen_test_mode:
            return
        updated = False
        for path, handler in (
            ("/v1/avatar/state", self._apply_avatar_state_payload),
            ("/v1/avatar/catalog", self._apply_profiles_payload),
            ("/v1/ui/prefs", self._apply_ui_prefs_payload),
        ):
            try:
                url = f"http://{self.host}:{self.port}{path}"
                with urllib.request.urlopen(url, timeout=1.5) as resp:
                    raw = json.loads(resp.read().decode("utf-8", errors="replace"))
                    if isinstance(raw, dict):
                        handler(raw)
                        updated = True
            except Exception:
                pass
        if updated:
            self.sync_active_profile_assets()
            with self._lock:
                self._pending_sync["_redraw"] = True
            self._post_sync_wakeup()

    def _refresh_catalog_async(self) -> None:
        if self.offscreen_test_mode:
            return
        now = time.monotonic()
        with self._lock:
            if now - self._last_catalog_refresh_mono < 0.35:
                return
            self._last_catalog_refresh_mono = now

        def _worker() -> None:
            try:
                url = f"http://{self.host}:{self.port}/v1/avatar/catalog"
                with urllib.request.urlopen(url, timeout=1.5) as resp:
                    raw = json.loads(resp.read().decode("utf-8", errors="replace"))
                    if isinstance(raw, dict):
                        self._apply_profiles_payload(raw)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def sync_active_profile_assets(self) -> bool:
        """Re-resolve active profile's local 2.5D directory from runtime_dir and hot-swap safely."""
        if self._explicit_assets_dir:
            return False
        target_dir = resolve_active_profile_assets_dir(self.runtime_dir)
        target_norm = target_dir.resolve() if target_dir is not None else None
        cur_norm = self._assets_dir.resolve() if self._assets_dir is not None else None
        target_str = str(target_norm) if target_norm is not None else ""

        on_owner = self._window_thread_id in (None, 0, threading.get_ident())
        if on_owner:
            if target_norm == cur_norm:
                return False
            self.load_assets_dir(target_str)
            if self._hwnd and self._api is not None:
                self.render_frame(dt=0.016)
            return True

        need_wakeup = False
        with self._lock:
            pending_dir = self._pending_sync.get("assets_dir")
            if pending_dir is not None:
                if pending_dir != target_str:
                    self._pending_sync["assets_dir"] = target_str
                    need_wakeup = True
            elif target_norm != cur_norm:
                self._pending_sync["assets_dir"] = target_str
                need_wakeup = True
        if need_wakeup:
            self._post_sync_wakeup()
        return need_wakeup

    def _apply_avatar_state_payload(self, data: Mapping[str, Any]) -> None:
        cfg = data.get("config") if isinstance(data.get("config"), Mapping) else data
        rm_val: str | None = None
        with self._lock:
            if isinstance(cfg, Mapping):
                rm = cfg.get("render_mode") or cfg.get("mode")
                if isinstance(rm, str):
                    rm_val = rm
                if isinstance(cfg.get("outfit"), str):
                    self._outfit = str(cfg["outfit"])
                if "headdress" in cfg:
                    self._headdress = bool(cfg["headdress"])
                if "choker" in cfg:
                    self._choker = bool(cfg["choker"])
            active = (
                data.get("resolved_profile")
                or data.get("active_profile")
                or (cfg.get("active_profile") if isinstance(cfg, Mapping) else None)
            )
            if isinstance(active, str) and active.strip():
                self._active_profile_id = active.strip()
            if "power_saver_active" in data:
                self._power_saver_active = bool(data["power_saver_active"])
        if rm_val is not None:
            self.set_render_mode(rm_val)

    def _apply_profiles_payload(self, data: Mapping[str, Any]) -> None:
        profs = data.get("profiles")
        if isinstance(profs, list):
            self._profiles_cache = [p for p in profs if isinstance(p, dict)]
        active = (
            data.get("resolved_profile")
            or data.get("active_profile")
            or data.get("active_profile_id")
            or data.get("active_id")
        )
        if isinstance(active, str):
            self._active_profile_id = active

    def _apply_ui_prefs_payload(self, data: Mapping[str, Any]) -> None:
        lang = str(data.get("lang") or "").strip().lower()
        if lang in ("ja", "en"):
            self._lang = lang
        if isinstance(data.get("tts_voice_enabled"), bool):
            self._tts_voice_enabled = bool(data["tts_voice_enabled"])

    @staticmethod
    def _reply_bubble_ttl(text: str) -> float:
        return max(6.0, min(12.0, 4.5 + len(text) * 0.08))

    def _handle_sse_event(self, event_name: str, data: dict[str, Any]) -> None:
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else data
        ev = str(event_name or data.get("event_type") or data.get("type") or "").strip()

        if ev == "overlay_shutdown":
            with self._lock:
                self._pending_sync["_shutdown"] = True
            self._post_sync_wakeup()
            return

        if ev in ("tts_speech_chunk", "tts_speech") or "audio_meta" in payload:
            self.push_speech_chunk(payload, from_reply_fallback=False)
            raw_txt = str(
                payload.get("committed_text")
                or payload.get("speech_text")
                or payload.get("text")
                or ""
            ).strip()
            if raw_txt:
                safe_msg = scrub_sensitive_text(raw_txt)
                self.show_murmur(
                    safe_msg,
                    ttl_sec=self._reply_bubble_ttl(safe_msg),
                    show_confirm=False,
                )
            emo = payload.get("emotion_hint") or payload.get("emotion")
            if isinstance(emo, str) and emo.strip():
                self._emotion = emo.strip().lower()
                self._emotion_until = time.monotonic() + 20.0
            with self._lock:
                self._pending_sync["_redraw"] = True
            self._post_sync_wakeup()
            return

        if ev in ("tts_stop", "barge_in", "stop_tts"):
            self.clear_lipsync()
            with self._lock:
                self._pending_sync["_redraw"] = True
            self._post_sync_wakeup()
            return

        if ev in ("partner_reply", "ambient_proposal"):
            prop_obj = payload.get("proposal") if isinstance(payload.get("proposal"), dict) else {}
            raw_txt = str(
                payload.get("speech_text")
                or payload.get("reply")
                or payload.get("text")
                or prop_obj.get("speech_text")
                or prop_obj.get("title")
                or ""
            ).strip()
            if raw_txt:
                safe_msg = scrub_sensitive_text(raw_txt)
                self.show_murmur(
                    safe_msg,
                    ttl_sec=self._reply_bubble_ttl(safe_msg),
                    show_confirm=False,
                )
                if "audio_meta" in payload:
                    self.push_speech_chunk(payload, from_reply_fallback=False)
                elif not self._is_speaking():
                    self.push_speech_chunk(
                        {"speech_text": safe_msg, "audio_meta": synthesize_text_lipsync_50hz(safe_msg)},
                        from_reply_fallback=True,
                    )
            emo = payload.get("emotion") or payload.get("emotion_hint") or prop_obj.get("emotion")
            if isinstance(emo, str) and emo.strip():
                self._emotion = emo.strip().lower()
                self._emotion_until = time.monotonic() + 20.0
            with self._lock:
                self._pending_sync["_redraw"] = True
            self._post_sync_wakeup()
            return

        if ev == "embodied_state":
            self.apply_embodied_state(payload)
            return

        if ev == "ambient_murmur":
            msg = str(payload.get("murmur_text") or payload.get("text") or "").strip()
            if msg:
                self.show_murmur(
                    msg,
                    murmur_id=str(payload.get("murmur_id") or ""),
                    pc_label=str(payload.get("pc_label") or ""),
                    show_confirm=(payload.get("kind") != "study_progress"),
                )
            return

        if ev == "overlay_state_updated":
            cfg = payload.get("config") if isinstance(payload.get("config"), dict) else payload
            if isinstance(cfg, dict):
                if cfg.get("enabled") is False:
                    with self._lock:
                        self._pending_sync["_shutdown"] = True
                    self._post_sync_wakeup()
                    return
                with self._lock:
                    if payload.get("reset_position") is True:
                        self._pending_sync["_reset_position"] = True
                    for k in ("locked", "x", "y", "scale", "opacity", "hover_fade_when_locked"):
                        if k in cfg:
                            self._pending_sync[k] = cfg[k]
                self._post_sync_wakeup()
            return

        if ev in ("avatar_config_updated", "avatar_state_change"):
            self._apply_avatar_state_payload(payload)
            if isinstance(payload.get("assets_dir"), str) and payload["assets_dir"].strip():
                with self._lock:
                    self._pending_sync["assets_dir"] = payload["assets_dir"].strip()
                self._post_sync_wakeup()
            else:
                self.sync_active_profile_assets()
                self._refresh_catalog_async()
                with self._lock:
                    self._pending_sync["_redraw"] = True
                self._post_sync_wakeup()
            return

        if ev == "ui_prefs_updated":
            self._apply_ui_prefs_payload(payload)

    def _post_sync_wakeup(self) -> None:
        if self._hwnd and self._api is not None:
            try:
                self._api.user32.PostMessageW(wintypes.HWND(self._hwnd), WM_APP_SYNC, 0, 0)
            except Exception:
                pass

    def _sse_listen_loop(self) -> None:
        """Raw-socket SSE client with immediate shutdown via `socket.shutdown(SHUT_RDWR)`."""
        while not self._stop_event.is_set():
            sock: socket.socket | None = None
            try:
                sock = socket.create_connection((self.host, self.port), timeout=3.0)
                sock.settimeout(2.0)
                with self._lock:
                    if self._stop_event.is_set():
                        sock.close()
                        return
                    self._sse_sock = sock

                req = (
                    f"GET /v1/events/stream?replay=0 HTTP/1.1\r\n"
                    f"Host: {self.host}:{self.port}\r\n"
                    f"Accept: text/event-stream\r\n"
                    f"Cache-Control: no-cache\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("ascii")
                sock.sendall(req)

                buf = b""
                headers_done = False
                cur_event = ""
                data_lines: list[str] = []

                while not self._stop_event.is_set():
                    try:
                        chunk = sock.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    buf += chunk

                    if not headers_done:
                        sep = buf.find(b"\r\n\r\n")
                        if sep < 0:
                            if len(buf) > 16384:
                                break
                            continue
                        buf = buf[sep + 4 :]
                        headers_done = True
                        # Re-sync latest avatar/headdress/profile state after (re)connect
                        threading.Thread(target=self._fetch_initial_state, daemon=True).start()

                    while b"\n" in buf:
                        raw_line, buf = buf.split(b"\n", 1)
                        line = raw_line.rstrip(b"\r").decode("utf-8", errors="replace")
                        if line == "":
                            if data_lines:
                                raw_data = "\n".join(data_lines).strip()
                                ev_name = cur_event
                                cur_event = ""
                                data_lines = []
                                try:
                                    parsed = json.loads(raw_data)
                                    if isinstance(parsed, dict):
                                        self._handle_sse_event(ev_name, parsed)
                                except Exception:
                                    pass
                            else:
                                cur_event = ""
                        elif line.startswith(":"):
                            continue
                        elif line.startswith("event:"):
                            cur_event = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
            except OSError:
                pass
            finally:
                with self._lock:
                    if self._sse_sock is sock:
                        self._sse_sock = None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            if self._stop_event.is_set():
                break
            self._stop_event.wait(1.5)

    # ------------------------------------------------------------------
    # Message Loop & Fast Teardown
    # ------------------------------------------------------------------
    def run(self) -> int:
        """Run the overlay message loop until closed. Returns 0 on clean exit."""
        if not self.acquire_single_instance_mutex():
            return 0
        try:
            self.init_window()
            if not self.offscreen_test_mode:
                threading.Thread(target=self._fetch_initial_state, daemon=True).start()
            if self.enable_sse and not self.offscreen_test_mode:
                self._sse_thread = threading.Thread(
                    target=self._sse_listen_loop, name="reverie-overlay-sse", daemon=True
                )
                self._sse_thread.start()

            api = self._api
            assert api is not None and self._hwnd is not None
            self.render_frame(dt=0.016)
            self._reschedule_frame_timer()
            api.user32.SetTimer(wintypes.HWND(self._hwnd), _TIMER_HOVER, 100, None)

            msg = MSG()
            while not self._stop_event.is_set():
                ret = int(api.user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if ret <= 0:
                    break
                api.user32.TranslateMessage(ctypes.byref(msg))
                api.user32.DispatchMessageW(ctypes.byref(msg))
            return 0
        finally:
            self.close()
            if self._window_thread_id in (0, threading.get_ident()):
                self._destroy_window_on_owner_thread()
            self._release_mutex()

    def close(self) -> None:
        """Close SSE socket, destroy window, and release every GDI/USER/mutex handle (< 100 ms)."""
        with self._lock:
            already_closed = self._closed
            self._closed = True
            self._stop_event.set()
            sock = self._sse_sock
            self._sse_sock = None
            hwnd = self._hwnd
            owner_tid = self._window_thread_id
            api = self._api

        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

        on_owner = owner_tid == 0 or owner_tid == threading.get_ident()
        if hwnd and api is not None:
            if on_owner:
                self._destroy_window_on_owner_thread()
            elif not already_closed:
                try:
                    api.user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
                except Exception:
                    pass
        elif on_owner:
            self._cleanup_gdi_resources()

        sse_t = self._sse_thread
        if sse_t is not None and sse_t.is_alive() and sse_t is not threading.current_thread():
            sse_t.join(timeout=0.08)
        self._sse_thread = None

        if on_owner:
            self._release_mutex()


# ---------------------------------------------------------------------------
# Minimal Stdlib RGBA PNG Generator & Headless Self-Check
# ---------------------------------------------------------------------------
def _make_png_bytes(width: int, height: int, rgba: tuple[int, int, int, int]) -> bytes:
    """Create a valid minimal 32-bit RGBA PNG image using Python stdlib only."""
    r, g, b, a = rgba
    row = b"\x00" + bytes((r, g, b, a)) * width
    raw = row * height

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, level=1))
        + chunk(b"IEND", b"")
    )


def _populate_synthetic_layers(target_dir: Path) -> None:
    specs: dict[str, tuple[int, int, int, int]] = {
        "01_back_hair.png": (70, 78, 145, 220),
        "02a_body_minimal_neck.png": (44, 52, 72, 235),
        "02b_head_face.png": (255, 224, 208, 255),
        "03a_sclera.png": (250, 252, 255, 240),
        "03b_iris.png": (72, 156, 220, 245),
        "04_eyelashes_open.png": (36, 30, 48, 240),
        "04_eyelashes_closed.png": (36, 30, 48, 240),
        "05_eyebrows.png": (64, 68, 128, 230),
        "06_mouth_smile.png": (196, 86, 108, 230),
        "06_mouth_open.png": (205, 82, 104, 235),
        "06_mouth_i.png": (200, 88, 110, 235),
        "06_mouth_u.png": (192, 82, 104, 235),
        "06_mouth_e.png": (202, 86, 106, 235),
        "06_mouth_o.png": (198, 78, 100, 235),
        "07b_side_hair_L.png": (92, 102, 178, 235),
        "07b_side_hair_R.png": (92, 102, 178, 235),
        "08_headdress.png": (245, 248, 255, 230),
        "09_choker.png": (38, 42, 60, 235),
    }
    for name, rgba in specs.items():
        (target_dir / name).write_bytes(_make_png_bytes(48, 72, rgba))


def run_headless_self_check() -> dict[str, Any]:
    """Run an offscreen self-check verifying alpha rendering, click-through lock, hover fade, RAM, and 0 leaks."""
    if not _IS_WINDOWS:
        raise RuntimeError("run_headless_self_check requires Windows")

    with tempfile.TemporaryDirectory(prefix="reverie_overlay_check_") as tmp_str:
        tmp_dir = Path(tmp_str)
        _populate_synthetic_layers(tmp_dir)

        # 1. Warm-up cycle so Windows & GDI+ one-time process caches settle
        warm = Win32MascotOverlay(
            offscreen_test_mode=True,
            enable_sse=False,
            runtime_dir=tmp_dir,
            assets_dir=tmp_dir,
        )
        try:
            warm.init_window()
            warm.show_murmur("Warm-up check bubble", murmur_id="warm-1", pc_label="MAIN")
            warm.set_render_mode("procedural_2d")
            warm.render_frame(dt=0.016)
            warm.set_render_mode("layered_25d")
            warm.render_frame(dt=0.016)
            warm.set_locked(True)
            warm.set_locked(False)
        finally:
            warm.close()

        # 2. Record baseline GDI / USER handles
        gdi0, user0 = _get_gui_handles()

        # 3. Create overlay with synthetic 2.5D PNG assets
        ov = Win32MascotOverlay(
            offscreen_test_mode=True,
            enable_sse=False,
            runtime_dir=tmp_dir,
            assets_dir=tmp_dir,
        )
        frames_rendered = 0
        try:
            ov.init_window()
            if not ov._layered_available:
                raise AssertionError("Synthetic layered_25d assets failed to load")

            ov.show_murmur(
                "Build finished cleanly! Ready for next task.",
                murmur_id="self-check-1",
                pc_label="LOCAL",
                ttl_sec=30.0,
            )

            # 4. Render 20 frames procedural_2d + 20 frames layered_25d with lip-sync
            vowels = ("a", "i", "u", "e", "o")
            ov.set_render_mode("procedural_2d")
            for idx in range(20):
                ov.set_synthetic_lipsync(0.2 + 0.7 * ((idx % 5) / 4.0), vowels[idx % 5])
                if not ov.render_frame(dt=0.02):
                    raise AssertionError(f"procedural_2d frame {idx} failed")
                frames_rendered += 1

            ov.set_render_mode("layered_25d")
            for idx in range(20):
                ov.set_synthetic_lipsync(0.25 + 0.7 * ((idx % 5) / 4.0), vowels[idx % 5])
                if not ov.render_frame(dt=0.02):
                    raise AssertionError(f"layered_25d frame {idx} failed")
                frames_rendered += 1

            # 5. Click-through lock & hover ghost-fade checks
            ov.set_locked(False)
            ex_unlocked_1 = ov.get_window_ex_style()
            if (ex_unlocked_1 & WS_EX_TRANSPARENT) != 0:
                raise AssertionError(f"Expected WS_EX_TRANSPARENT clear, got 0x{ex_unlocked_1:x}")

            ov.set_locked(True)
            ex_locked = ov.get_window_ex_style()
            if (ex_locked & WS_EX_TRANSPARENT) == 0 or (ex_locked & WS_EX_NOACTIVATE) == 0:
                raise AssertionError(
                    f"Expected WS_EX_TRANSPARENT|WS_EX_NOACTIVATE set, got 0x{ex_locked:x}"
                )

            ov.set_synthetic_cursor_pos((ov._win_x + 40, ov._win_y + 40))
            hover_fade_alpha = ov.update_hover_fade_now(instant=True)
            if hover_fade_alpha > 80:
                raise AssertionError(f"Expected hover_fade_alpha <= 80, got {hover_fade_alpha}")

            ov.set_synthetic_cursor_pos((ov._win_x - 200, ov._win_y - 200))
            restored_alpha = ov.update_hover_fade_now(instant=True)
            if restored_alpha < 200:
                raise AssertionError(f"Expected restored_alpha >= 200, got {restored_alpha}")

            ov.set_locked(False)
            ex_unlocked_2 = ov.get_window_ex_style()
            if (ex_unlocked_2 & WS_EX_TRANSPARENT) != 0:
                raise AssertionError(f"Expected WS_EX_TRANSPARENT cleared after unlock, got 0x{ex_unlocked_2:x}")

            # 6. Measure Private RAM while open
            mem_info = psutil.Process(os.getpid()).memory_info()
            private_bytes = getattr(mem_info, "private", mem_info.rss)
            private_mb = float(private_bytes) / (1024.0 * 1024.0)
            if private_mb >= 35.0:
                raise AssertionError(f"Private RAM {private_mb:.2f} MB exceeds 35.0 MB budget")

            # 7. Measure close() latency
            t0 = time.perf_counter()
            ov.close()
            close_ms = (time.perf_counter() - t0) * 1000.0
            if close_ms >= 100.0:
                raise AssertionError(f"close() took {close_ms:.2f} ms (>= 100 ms budget)")
        finally:
            ov.close()

        # 8. Verify zero GDI / USER handle leaks
        gdi1, user1 = _get_gui_handles()
        delta_gdi = int(gdi1 - gdi0)
        delta_user = int(user1 - user0)
        if delta_gdi > 0 or delta_user > 0:
            raise AssertionError(f"Handle leak detected: delta_gdi={delta_gdi}, delta_user={delta_user}")

        return {
            "status": "ok",
            "frames_rendered": frames_rendered,
            "private_mb": round(private_mb, 2),
            "close_ms": round(close_ms, 2),
            "delta_gdi": delta_gdi,
            "delta_user": delta_user,
            "locked_ex_style_ok": True,
            "hover_fade_alpha": int(hover_fade_alpha),
            "restored_alpha": int(restored_alpha),
        }
