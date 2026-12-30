"""Win32 per-pixel alpha click-through desktop mascot overlay package."""

from __future__ import annotations

from reverie.overlay.win32_overlay import (
    DEFAULT_OVERLAY_CONFIG,
    GWL_EXSTYLE,
    OverlayConfig,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    Win32MascotOverlay,
    clamp_overlay_position_to_monitors,
    load_overlay_config,
    run_headless_self_check,
    save_overlay_config,
)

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
