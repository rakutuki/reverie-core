"""Win32 WS_EX_NOREDIRECTIONBITMAP + DirectComposition 3D VRM Desktop Overlay Host.

Features:
  - Per-pixel transparent, 100% click-through (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`) 3D VRM overlay.
  - Single-instance Mutex shared with 2.5D overlay (`Local\\ReverieMascotOverlayMutex`).
  - Hover ghost-fade (`opacity -> opacity * 0.28`) when locked and cursor approaches mascot.
  - Unlocked left-drag (`SetWindowPos`), foot-anchored mouse wheel zoom (`50%..150%` with
    clean SwapChain `ResizeBuffers`), bilingual right-click context menu (including 2.5D switch).
  - Multi-monitor negative-coordinate clamping and `runtime/overlay.local.json` persistence.
  - Adaptive frame pacing: `30 fps` during speech/transitions/drag, `15 fps` when idle.
  - Deterministic headless offscreen renderer (`Vrm3DRenderer`) for CI & live GPU PNG captures.
"""

from __future__ import annotations

import ctypes
import gc
import math
import os
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

import psutil

from reverie.overlay.win32_overlay import (
    GWL_EXSTYLE,
    HWND_TOPMOST,
    MF_CHECKED,
    MF_POPUP,
    MF_SEPARATOR,
    MF_STRING,
    MSG,
    MUTEX_NAME,
    POINT,
    RECT,
    SWP_FRAMECHANGED,
    SWP_NOACTIVATE,
    SWP_NOMOVE,
    SWP_NOSIZE,
    TPM_NONOTIFY,
    TPM_RETURNCMD,
    TPM_RIGHTBUTTON,
    WM_APP_SYNC,
    WM_CAPTURECHANGED,
    WM_CLOSE,
    WM_DESTROY,
    WM_LBUTTONDOWN,
    WM_LBUTTONUP,
    WM_MOUSEMOVE,
    WM_MOUSEWHEEL,
    WM_RBUTTONUP,
    WM_TIMER,
    WNDCLASSEXW,
    WNDPROC,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    WS_POPUP,
    WS_VISIBLE,
    OverlayConfig,
    clamp_overlay_position_to_monitors,
    load_overlay_config,
    save_overlay_config,
)
from reverie.overlay_3d.d3d11_dcomp import (
    D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST,
    D3D11_USAGE_DEFAULT,
    DXGI_FORMAT_B8G8R8A8_UNORM,
    DXGI_FORMAT_R32_UINT,
    D3D11DCompContext,
    com_release,
    encode_bgra_to_png,
)
from reverie.overlay_3d.hlsl_mtoon import (
    MToonPipeline,
    m4_look_at_rh,
    m4_mul_cm,
    m4_perspective_d3d_rh,
    pack_frame_cb,
    pack_hud_cb,
    pack_mat_cb,
)
from reverie.overlay_3d.pose_and_sse import DaemonSseBridge, PoseAndSseController
from reverie.overlay_3d.vrm_loader import (
    VrmGpuScene,
    load_procedural_fallback_scene,
    load_vrm_from_bytes,
    load_vrm_from_file,
)
from reverie.ui_i18n import load_ui_prefs

_IS_WINDOWS = sys.platform == "win32"

WS_EX_NOREDIRECTIONBITMAP = 0x00200000
ERROR_ALREADY_EXISTS = 183
SPI_GETWORKAREA = 0x0030
GR_GDIOBJECTS = 0
GR_USEROBJECTS = 1

_BASE_W = 360
_BASE_H = 520
_SCALE_3D_MIN = 0.5
_SCALE_3D_MAX = 1.5
_TIMER_FRAME = 1
_TIMER_HOVER = 2

_CMD_LOCK = 1001
_CMD_SWITCH_25D = 1002
_CMD_RESET_POS = 1003
_CMD_HIDE = 1004
_CMD_SCALE_BASE = 2000
_SCALE_STEPS = (0.5, 0.75, 1.0, 1.25, 1.5)


def get_gui_handle_counts() -> tuple[int, int]:
    if not _IS_WINDOWS:
        return 0, 0
    k32 = ctypes.WinDLL("kernel32.dll")
    u32 = ctypes.WinDLL("user32.dll")
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    u32.GetGuiResources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    u32.GetGuiResources.restype = wintypes.DWORD
    h = k32.GetCurrentProcess()
    return int(u32.GetGuiResources(h, GR_GDIOBJECTS)), int(u32.GetGuiResources(h, GR_USEROBJECTS))


# ---------------------------------------------------------------------------
# VRM 3D Renderer (Shared by Desktop DComp Host & Offscreen Headless Mode)
# ---------------------------------------------------------------------------
class Vrm3DRenderer:
    """Combines D3D11DCompContext + MToonPipeline + VrmGpuScene + PoseAndSseController."""

    def __init__(
        self,
        width: int,
        height: int,
        *,
        hwnd: int | None = None,
        offscreen_test_mode: bool = False,
        prefer_warp: bool = False,
        vrm_path: str | Path | None = None,
        vrm_bytes: bytes | None = None,
        controller: PoseAndSseController | None = None,
    ) -> None:
        self.width = max(16, int(width))
        self.height = max(16, int(height))
        self.ctx = D3D11DCompContext(
            self.width,
            self.height,
            hwnd=hwnd,
            offscreen_test_mode=offscreen_test_mode,
            prefer_warp=prefer_warp,
        )
        self.pipeline: MToonPipeline | None = None
        self.scene: VrmGpuScene | None = None
        self.controller = controller or PoseAndSseController()
        self._hud_tex: int = 0
        self._hud_srv: int = 0
        self._hud_key: tuple[str, str, int, int] = ("", "", 0, 0)
        self._vp = [0.0] * 16
        self._closed = False
        self.load_elapsed_ms: float = 0.0

        try:
            self.pipeline = MToonPipeline(self.ctx)
            self.load_model(vrm_path=vrm_path, vrm_bytes=vrm_bytes)
        except Exception:
            self.close()
            raise

    def load_model(self, *, vrm_path: str | Path | None = None, vrm_bytes: bytes | None = None) -> None:
        t0 = time.perf_counter()
        if self.scene is not None:
            self.scene.close()
            self.scene = None
        aspect = self.width / max(1.0, float(self.height))
        try:
            if vrm_bytes is not None:
                self.scene = load_vrm_from_bytes(self.ctx, vrm_bytes, aspect=aspect)
            elif vrm_path is not None and Path(vrm_path).is_file():
                self.scene = load_vrm_from_file(self.ctx, vrm_path, aspect=aspect)
            else:
                self.scene = load_procedural_fallback_scene(self.ctx, aspect=aspect)
        except Exception:
            self.scene = load_procedural_fallback_scene(self.ctx, aspect=aspect)
        self.controller.bind_scene(self.scene)
        self.load_elapsed_ms = (time.perf_counter() - t0) * 1000.0
        gc.collect()

    def resize(self, width: int, height: int) -> None:
        nw, nh = max(16, int(width)), max(16, int(height))
        if nw == self.width and nh == self.height:
            return
        self.width, self.height = nw, nh
        self.ctx.resize(nw, nh)
        self._release_hud_texture()
        self._hud_key = ("", "", 0, 0)

    def _release_hud_texture(self) -> None:
        if self._hud_srv:
            com_release(self._hud_srv)
            self._hud_srv = 0
        if self._hud_tex:
            com_release(self._hud_tex)
            self._hud_tex = 0

    def _ensure_hud_texture(self, speech: str, pill: str) -> bool:
        if not speech and not pill:
            return False
        key = (speech, pill, self.width, self.height)
        if key == self._hud_key and self._hud_srv:
            return True
        pixels = self.ctx.gdiplus.render_hud_overlay_bgra(
            self.width, self.height, speech_text=speech, status_pill=pill
        )
        if self._hud_tex and self._hud_key[2] == self.width and self._hud_key[3] == self.height:
            self.ctx.update_subresource(self._hud_tex, pixels, row_pitch=self.width * 4)
        else:
            self._release_hud_texture()
            self._hud_tex, self._hud_srv = self.ctx.create_texture2d_srv(
                self.width,
                self.height,
                DXGI_FORMAT_B8G8R8A8_UNORM,
                self.width * 4,
                pixels,
                usage=D3D11_USAGE_DEFAULT,
            )
        self._hud_key = key
        return True

    def render_frame(self, dt: float = 0.016, *, global_opacity: float = 1.0, present: bool = True) -> float:
        """Advance pose & render 1 frame. Returns CPU frame duration in milliseconds."""
        t0 = time.perf_counter()
        if self._closed or self.scene is None or self.pipeline is None:
            return 0.0

        scene = self.scene
        pipe = self.pipeline
        ctx = self.ctx

        active_morphs = self.controller.step(dt)

        # Upload updated skin joint matrices (single Zero-GC UpdateSubresource per skin)
        for sk in scene.skins:
            ctx.update_subresource(sk.tex, sk.gpu_buf, row_pitch=4 * 16)

        # Compute View-Projection (D3D11 right-handed [0, 1] depth)
        aspect = self.width / max(1.0, float(self.height))
        proj = m4_perspective_d3d_rh(math.radians(30.0), aspect, 0.05, 50.0)
        view = m4_look_at_rh(scene.cam_eye, scene.cam_target, (0.0, 1.0, 0.0))
        m4_mul_cm(proj, view, self._vp)

        # Clear to pure transparent (0, 0, 0, 0)
        ctx.begin_frame((0.0, 0.0, 0.0, 0.0))

        ctx.ia_set_topology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST)
        ctx.ia_set_input_layout(pipe.input_layout)
        ctx.vs_set_shader(pipe.vs)
        ctx.ps_set_shader(pipe.ps)
        ctx.vs_set_cbuffers(0, [pipe.frame_cb])
        ctx.ps_set_cbuffers(0, [pipe.frame_cb, pipe.mat_cb])
        ctx.ps_set_samplers(0, [pipe.samp_linear_wrap])

        light_dir = (0.35, 0.65, 0.68)
        cam_pos = scene.cam_eye
        op = max(0.0, min(1.0, float(global_opacity)))

        last_blend_mode = -1
        last_cull = -1
        for pi, pr in enumerate(scene.primitives):
            mat = scene.materials[pr.mat_idx]
            is_blend = 1 if mat.alpha_mode == 2 else 0
            if is_blend != last_blend_mode:
                if is_blend:
                    ctx.om_set_blend_state(pipe.blend_premul)
                    ctx.om_set_depth_stencil_state(pipe.dss_readonly)
                else:
                    ctx.om_set_blend_state(pipe.blend_opaque)
                    ctx.om_set_depth_stencil_state(pipe.dss_write)
                last_blend_mode = is_blend

            cull_key = 1 if mat.double_sided else 0
            if cull_key != last_cull:
                ctx.rs_set_state(pipe.rs_cull_none if mat.double_sided else pipe.rs_cull_back)
                last_cull = cull_key

            sk = scene.skins[pr.skin_idx] if (0 <= pr.skin_idx < len(scene.skins)) else None
            joint_srv = sk.srv if sk is not None else scene.dummy_joint_srv
            morph_srv = pr.morph_srv if pr.morph_srv else scene.dummy_morph_srv
            ctx.vs_set_srvs(0, [joint_srv, morph_srv])
            ctx.ps_set_srvs(0, [mat.tex_srv or scene.white_srv])

            fcb = pack_frame_cb(
                self._vp,
                scene.nodes[pr.node_idx].w,
                light_dir,
                cam_pos,
                skinned=(sk is not None),
                joint_count=(len(sk.joints) if sk is not None else 0),
                active_morphs=active_morphs[pi] if pi < len(active_morphs) else (),
                morph_rows_per_slot=pr.morph_rows_per_slot,
            )
            mcb = pack_mat_cb(
                mat.base_color,
                mat.shade_color,
                mat.rim_color,
                shading_toony=mat.shading_toony,
                shading_shift=mat.shading_shift,
                alpha_mode=mat.alpha_mode,
                alpha_cutoff=mat.alpha_cutoff,
                global_opacity=op,
            )
            ctx.update_dynamic_buffer(pipe.frame_cb, fcb)
            ctx.update_dynamic_buffer(pipe.mat_cb, mcb)

            ctx.ia_set_vertex_buffers(
                0,
                [pr.pos_vb, pr.norm_vb, pr.uv_vb, pr.joints_vb, pr.weights_vb],
                [12, 12, 8, 8, 16],
            )
            if pr.ib:
                ctx.ia_set_index_buffer(pr.ib, DXGI_FORMAT_R32_UINT)
                ctx.draw_indexed(pr.index_count, 0, 0)
            else:
                ctx.draw(pr.vert_count, 0)

        # Optional 2D Speech Bubble & Embodied State Pill pass
        speech, pill = self.controller.get_hud_texts()
        if self._ensure_hud_texture(speech, pill):
            ctx.om_set_blend_state(pipe.blend_premul)
            ctx.om_set_depth_stencil_state(pipe.dss_disabled)
            ctx.rs_set_state(pipe.rs_cull_none)
            ctx.ia_set_input_layout(0)
            ctx.vs_set_shader(pipe.hud_vs)
            ctx.ps_set_shader(pipe.hud_ps)
            ctx.update_dynamic_buffer(pipe.hud_cb, pack_hud_cb(op))
            ctx.ps_set_cbuffers(0, [pipe.hud_cb])
            ctx.ps_set_srvs(0, [self._hud_srv])
            ctx.ps_set_samplers(0, [pipe.samp_linear_clamp])
            ctx.draw(3, 0)

        if present:
            ctx.present(0)
        return (time.perf_counter() - t0) * 1000.0

    def render_frame_to_bgra(self, dt: float = 0.016, *, global_opacity: float = 1.0) -> bytes:
        self.render_frame(dt, global_opacity=global_opacity, present=True)
        return self.ctx.readback_bgra()

    def save_frame_png(self, out_path: str | Path, dt: float = 0.016, *, global_opacity: float = 1.0) -> Path:
        bgra = self.render_frame_to_bgra(dt, global_opacity=global_opacity)
        png_bytes = encode_bgra_to_png(self.width, self.height, bgra, unpremultiply=True)
        dst = Path(out_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(png_bytes)
        return dst

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._release_hud_texture()
        if self.scene is not None:
            self.scene.close()
            self.scene = None
        if self.pipeline is not None:
            self.pipeline.close()
            self.pipeline = None
        self.ctx.close()


# ---------------------------------------------------------------------------
# Win32 Popup + DirectComposition Desktop Host
# ---------------------------------------------------------------------------
class _Win32Api:
    """Explicit 64-bit safe Win32 user32/kernel32 bindings for overlay_3d window host."""

    def __init__(self) -> None:
        self.u32 = ctypes.WinDLL("user32.dll", use_last_error=True)
        self.k32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        u32, k32 = self.u32, self.k32

        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        u32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        u32.RegisterClassExW.restype = wintypes.ATOM
        u32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        u32.UnregisterClassW.restype = wintypes.BOOL
        u32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
        ]
        u32.CreateWindowExW.restype = wintypes.HWND
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.DestroyWindow.restype = wintypes.BOOL
        u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
        u32.DefWindowProcW.restype = ctypes.c_ssize_t
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.SetWindowPos.argtypes = [
            wintypes.HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        u32.SetWindowPos.restype = wintypes.BOOL
        u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        u32.GetCursorPos.restype = wintypes.BOOL
        u32.SetCapture.argtypes = [wintypes.HWND]
        u32.SetCapture.restype = wintypes.HWND
        u32.ReleaseCapture.argtypes = []
        u32.ReleaseCapture.restype = wintypes.BOOL
        u32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        u32.SetTimer.restype = ctypes.c_size_t
        u32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        u32.KillTimer.restype = wintypes.BOOL
        u32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u32.GetMessageW.restype = wintypes.BOOL
        u32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        u32.TranslateMessage.restype = wintypes.BOOL
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        u32.DispatchMessageW.restype = ctypes.c_ssize_t
        u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
        u32.PostMessageW.restype = wintypes.BOOL
        u32.PostQuitMessage.argtypes = [ctypes.c_int]
        u32.PostQuitMessage.restype = None
        u32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
        u32.SystemParametersInfoW.restype = wintypes.BOOL
        u32.CreatePopupMenu.argtypes = []
        u32.CreatePopupMenu.restype = wintypes.HMENU
        u32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        u32.AppendMenuW.restype = wintypes.BOOL
        u32.TrackPopupMenu.argtypes = [
            wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
        ]
        u32.TrackPopupMenu.restype = wintypes.BOOL
        u32.DestroyMenu.argtypes = [wintypes.HMENU]
        u32.DestroyMenu.restype = wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        u32.LoadCursorW.restype = wintypes.HANDLE


class Win32Vrm3DOverlay:
    """DirectComposition per-pixel transparent, click-through 3D VRM desktop mascot overlay."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 18090,
        runtime_dir: Path | str | None = None,
        initial_config: OverlayConfig | None = None,
        vrm_file: str | Path | None = None,
        target_fps: int = 30,
        enable_sse: bool = True,
        acquire_mutex: bool = True,
        hidden_test_mode: bool = False,
        prefer_warp: bool = False,
    ) -> None:
        self.host = str(host or "127.0.0.1")
        self.port = int(port)
        self.runtime_dir = Path(runtime_dir).resolve() if runtime_dir is not None else None
        self.config = initial_config or load_overlay_config(self.runtime_dir)
        self.config.scale = max(_SCALE_3D_MIN, min(_SCALE_3D_MAX, float(self.config.scale)))
        self.vrm_file = Path(vrm_file).resolve() if vrm_file else None
        self.target_fps = max(15, min(60, int(target_fps)))
        self.enable_sse = bool(enable_sse)
        self.acquire_mutex = bool(acquire_mutex)
        self.hidden_test_mode = bool(hidden_test_mode)
        self.prefer_warp = bool(prefer_warp)

        prefs = load_ui_prefs(self.runtime_dir)
        self.lang = "en" if str(prefs.get("lang") or "ja").lower().startswith("en") else "ja"

        self._api = _Win32Api()
        self._mutex_handle: int = 0
        self._class_name: str = f"ReverieVrm3DOverlay_{os.getpid()}_{id(self)}"
        self._hinst: int = int(self._api.k32.GetModuleHandleW(None) or 0)
        self._wndproc_ref: Any = None
        self.hwnd: int = 0
        self.renderer: Vrm3DRenderer | None = None
        self.controller = PoseAndSseController(host=self.host, port=self.port, lang=self.lang)
        self.sse = DaemonSseBridge(
            self.controller,
            host=self.host,
            port=self.port,
            on_overlay_event=self._on_sse_overlay_event,
        )

        self.width = max(120, int(round(_BASE_W * self.config.scale)))
        self.height = max(160, int(round(_BASE_H * self.config.scale)))
        self.x, self.y = self._resolve_initial_pos(self.width, self.height)

        self._cur_opacity: float = float(self.config.opacity)
        self._target_opacity: float = float(self.config.opacity)
        self._hover_faded: bool = False
        self._dragging: bool = False
        self._drag_start_cursor: tuple[int, int] = (0, 0)
        self._drag_start_win: tuple[int, int] = (0, 0)
        self._last_frame_mono: float = time.monotonic()
        self._cur_timer_ms: int = 0
        self._closed: bool = False
        self._pending_events: list[tuple[str, dict[str, Any]]] = []
        self._ev_lock = threading.Lock()

    def _resolve_initial_pos(self, w: int, h: int) -> tuple[int, int]:
        if self.config.x is not None and self.config.y is not None:
            return clamp_overlay_position_to_monitors(self.config.x, self.config.y, w, h)
        wa = RECT()
        if self._api.u32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(wa), 0):
            return int(wa.right - w - 24), int(wa.bottom - h - 12)
        return 1200, 380

    def _compute_exstyle(self, locked: bool) -> int:
        ex = WS_EX_NOREDIRECTIONBITMAP | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE
        if locked:
            ex |= WS_EX_TRANSPARENT
        return ex

    def initialize(self) -> bool:
        """Acquire mutex, create Win32 popup HWND, bind DirectComposition & load VRM."""
        if self.acquire_mutex:
            h_mtx = self._api.k32.CreateMutexW(None, False, MUTEX_NAME)
            err = ctypes.get_last_error()
            if not h_mtx:
                return False
            if err == ERROR_ALREADY_EXISTS:
                self._api.k32.CloseHandle(h_mtx)
                return False
            self._mutex_handle = int(h_mtx)

        self._wndproc_ref = WNDPROC(self._wndproc)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = self._hinst
        wc.hCursor = self._api.u32.LoadCursorW(None, ctypes.c_void_p(32512))  # IDC_ARROW
        wc.lpszClassName = self._class_name
        atom = self._api.u32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            self.close()
            raise RuntimeError("RegisterClassExW failed for Win32Vrm3DOverlay")

        ex_style = self._compute_exstyle(bool(self.config.locked))
        style = WS_POPUP if self.hidden_test_mode else (WS_POPUP | WS_VISIBLE)
        hwnd = self._api.u32.CreateWindowExW(
            ex_style,
            self._class_name,
            "Reverie 3D VRM Overlay",
            style,
            self.x,
            self.y,
            self.width,
            self.height,
            None,
            None,
            self._hinst,
            None,
        )
        if not hwnd:
            self.close()
            raise RuntimeError("CreateWindowExW failed for Win32Vrm3DOverlay")
        self.hwnd = int(hwnd)

        vrm_bytes: bytes | None = None
        if self.vrm_file is None and self.enable_sse:
            self.sse.fetch_initial_avatar_state()
            vrm_bytes = self.sse.fetch_active_vrm_bytes()

        self.renderer = Vrm3DRenderer(
            self.width,
            self.height,
            hwnd=self.hwnd,
            offscreen_test_mode=False,
            prefer_warp=self.prefer_warp,
            vrm_path=self.vrm_file,
            vrm_bytes=vrm_bytes,
            controller=self.controller,
        )
        del vrm_bytes
        gc.collect()

        # Render initial frame immediately before showing
        self.renderer.render_frame(0.016, global_opacity=self._cur_opacity, present=True)
        if not self.hidden_test_mode:
            self._api.u32.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE
            self._api.u32.SetWindowPos(
                self.hwnd, HWND_TOPMOST, self.x, self.y, self.width, self.height,
                SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
            self._set_frame_timer(int(round(1000.0 / self.target_fps)))
            self._api.u32.SetTimer(self.hwnd, _TIMER_HOVER, 100, None)
            if self.enable_sse:
                self.sse.start()
        return True

    def _set_frame_timer(self, ms: int) -> None:
        if ms != self._cur_timer_ms and self.hwnd:
            self._cur_timer_ms = ms
            self._api.u32.SetTimer(self.hwnd, _TIMER_FRAME, ms, None)

    def set_locked(self, locked: bool, *, persist: bool = True) -> None:
        self.config.locked = bool(locked)
        if self.hwnd:
            ex = self._compute_exstyle(self.config.locked)
            self._api.u32.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, ex)
            self._api.u32.SetWindowPos(
                self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
            )
        if not self.config.locked:
            self._hover_faded = False
            self._target_opacity = float(self.config.opacity)
        if persist:
            self._persist_config()

    def get_exstyle(self) -> int:
        if not self.hwnd:
            return 0
        return int(self._api.u32.GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE))

    def _persist_config(self) -> None:
        self.config.x = int(self.x)
        self.config.y = int(self.y)
        try:
            save_overlay_config(self.config.to_dict(), self.runtime_dir)
        except Exception:
            pass

    def apply_scale(self, new_scale: float, *, persist: bool = True) -> None:
        sc = round(max(_SCALE_3D_MIN, min(_SCALE_3D_MAX, float(new_scale))), 3)
        if abs(sc - self.config.scale) < 1e-4:
            return
        old_w, old_h = self.width, self.height
        new_w = max(120, int(round(_BASE_W * sc)))
        new_h = max(160, int(round(_BASE_H * sc)))
        # Foot-anchored (bottom-center) scaling
        nx = self.x + (old_w - new_w) // 2
        ny = self.y + (old_h - new_h)
        nx, ny = clamp_overlay_position_to_monitors(nx, ny, new_w, new_h)
        self.config.scale = sc
        self.x, self.y, self.width, self.height = nx, ny, new_w, new_h
        if self.hwnd:
            self._api.u32.SetWindowPos(
                self.hwnd, HWND_TOPMOST, self.x, self.y, self.width, self.height, SWP_NOACTIVATE
            )
        if self.renderer is not None:
            self.renderer.resize(self.width, self.height)
            self.renderer.render_frame(0.004, global_opacity=self._cur_opacity, present=True)
        if persist:
            self._persist_config()

    def reset_position(self) -> None:
        self.config.x = None
        self.config.y = None
        self.apply_scale(1.0, persist=False)
        self.x, self.y = self._resolve_initial_pos(self.width, self.height)
        if self.hwnd:
            self._api.u32.SetWindowPos(
                self.hwnd, HWND_TOPMOST, self.x, self.y, self.width, self.height, SWP_NOACTIVATE
            )
        self._persist_config()

    def _on_sse_overlay_event(self, ev_type: str, payload: dict[str, Any]) -> None:
        with self._ev_lock:
            self._pending_events.append((ev_type, dict(payload)))
        if self.hwnd:
            try:
                self._api.u32.PostMessageW(self.hwnd, WM_APP_SYNC, 0, 0)
            except Exception:
                pass

    def _drain_pending_events(self) -> None:
        with self._ev_lock:
            evs = list(self._pending_events)
            self._pending_events.clear()
        for ev_type, payload in evs:
            if ev_type == "overlay_shutdown":
                self._api.u32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
                return
            if ev_type == "overlay_state_updated":
                cfg = payload.get("config") if isinstance(payload.get("config"), dict) else {}
                if payload.get("reset_position"):
                    self.reset_position()
                if "locked" in cfg and bool(cfg["locked"]) != bool(self.config.locked):
                    self.set_locked(bool(cfg["locked"]), persist=False)
                if "hover_fade_when_locked" in cfg:
                    self.config.hover_fade_when_locked = bool(cfg["hover_fade_when_locked"])
                if "opacity" in cfg and isinstance(cfg["opacity"], (int, float)):
                    self.config.opacity = max(0.2, min(1.0, float(cfg["opacity"])))
                    if not self._hover_faded:
                        self._target_opacity = float(self.config.opacity)
                if "scale" in cfg and isinstance(cfg["scale"], (int, float)):
                    self.apply_scale(float(cfg["scale"]), persist=False)
                if cfg.get("enabled") is False or (cfg.get("backend") and str(cfg["backend"]) != "3d_vrm"):
                    self._api.u32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
                    return

        if self.controller.consume_vrm_reload_flag() and self.renderer is not None and self.vrm_file is None:
            new_bytes = self.sse.fetch_active_vrm_bytes()
            if new_bytes:
                self.renderer.load_model(vrm_bytes=new_bytes)

    def _update_hover_fade(self) -> None:
        if not self.config.locked or not self.config.hover_fade_when_locked:
            self._hover_faded = False
            self._target_opacity = float(self.config.opacity)
            return
        pt = POINT()
        if not self._api.u32.GetCursorPos(ctypes.byref(pt)):
            return
        # Character silhouette bounding region (centered horizontally, full body vertically)
        pad_x = int(self.width * 0.14)
        pad_y = int(self.height * 0.08)
        inside = (
            (self.x + pad_x) <= pt.x <= (self.x + self.width - pad_x)
            and (self.y + pad_y) <= pt.y <= (self.y + self.height - 6)
        )
        self._hover_faded = inside
        self._target_opacity = float(self.config.opacity) * (0.28 if inside else 1.0)

    def _show_context_menu(self) -> None:
        u32 = self._api.u32
        hmenu = u32.CreatePopupMenu()
        sub = u32.CreatePopupMenu()
        if not hmenu or not sub:
            if hmenu:
                u32.DestroyMenu(hmenu)
            if sub:
                u32.DestroyMenu(sub)
            return
        is_en = self.lang == "en"
        try:
            lbl_lock = "Click-Through Lock (Alt+Shift+L)" if is_en else "クリック貫通ロック (Alt+Shift+L)"
            lbl_25d = "Switch to 2.5D Mascot" if is_en else "2.5D マスコットへ切替"
            lbl_scale = "Scale" if is_en else "拡大縮小"
            lbl_reset = "Reset Position" if is_en else "初期位置へリセット"
            lbl_hide = "Hide" if is_en else "非表示"

            u32.AppendMenuW(hmenu, MF_STRING | (MF_CHECKED if self.config.locked else 0), _CMD_LOCK, lbl_lock)
            u32.AppendMenuW(hmenu, MF_STRING, _CMD_SWITCH_25D, lbl_25d)
            for idx, sc in enumerate(_SCALE_STEPS):
                chk = MF_CHECKED if abs(self.config.scale - sc) < 0.05 else 0
                u32.AppendMenuW(sub, MF_STRING | chk, _CMD_SCALE_BASE + idx, f"{int(round(sc * 100))}%")
            u32.AppendMenuW(hmenu, MF_POPUP, int(sub), lbl_scale)
            u32.AppendMenuW(hmenu, MF_STRING, _CMD_RESET_POS, lbl_reset)
            u32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            u32.AppendMenuW(hmenu, MF_STRING, _CMD_HIDE, lbl_hide)

            pt = POINT()
            u32.GetCursorPos(ctypes.byref(pt))
            u32.SetForegroundWindow(self.hwnd)
            cmd = int(u32.TrackPopupMenu(hmenu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY, pt.x, pt.y, 0, self.hwnd, None))
            if cmd == _CMD_LOCK:
                self.set_locked(not self.config.locked, persist=True)
                self.sse.post_overlay_config({"locked": self.config.locked})
            elif cmd == _CMD_SWITCH_25D:
                self.sse.post_overlay_config({"backend": "25d"})
                u32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            elif cmd == _CMD_RESET_POS:
                self.reset_position()
            elif cmd == _CMD_HIDE:
                self.sse.post_overlay_action("close")
                u32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            elif _CMD_SCALE_BASE <= cmd < _CMD_SCALE_BASE + len(_SCALE_STEPS):
                self.apply_scale(_SCALE_STEPS[cmd - _CMD_SCALE_BASE], persist=True)
        finally:
            u32.DestroyMenu(hmenu)

    def _on_tick_frame(self) -> None:
        if self.renderer is None:
            return
        now = time.monotonic()
        dt = max(0.001, min(0.1, now - self._last_frame_mono))
        self._last_frame_mono = now

        # Smooth hover opacity lerp
        diff = self._target_opacity - self._cur_opacity
        if abs(diff) > 0.005:
            self._cur_opacity += diff * min(1.0, dt * 10.0)
        else:
            self._cur_opacity = self._target_opacity

        self.renderer.render_frame(dt, global_opacity=self._cur_opacity, present=True)

        # Adaptive frame pacing: 30 fps active / 15 fps idle
        active = self._dragging or abs(diff) > 0.01 or self.controller.is_actively_animating()
        desired_ms = int(round(1000.0 / self.target_fps)) if active else 66
        self._set_frame_timer(desired_ms)

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_TIMER:
            if wparam == _TIMER_FRAME:
                self._on_tick_frame()
            elif wparam == _TIMER_HOVER:
                self._update_hover_fade()
            return 0
        if msg == WM_APP_SYNC:
            self._drain_pending_events()
            return 0
        if msg == WM_LBUTTONDOWN and not self.config.locked:
            pt = POINT()
            self._api.u32.GetCursorPos(ctypes.byref(pt))
            self._dragging = True
            self._drag_start_cursor = (int(pt.x), int(pt.y))
            self._drag_start_win = (int(self.x), int(self.y))
            self._api.u32.SetCapture(hwnd)
            return 0
        if msg == WM_MOUSEMOVE and self._dragging:
            pt = POINT()
            self._api.u32.GetCursorPos(ctypes.byref(pt))
            nx = self._drag_start_win[0] + (int(pt.x) - self._drag_start_cursor[0])
            ny = self._drag_start_win[1] + (int(pt.y) - self._drag_start_cursor[1])
            nx, ny = clamp_overlay_position_to_monitors(nx, ny, self.width, self.height)
            if nx != self.x or ny != self.y:
                self.x, self.y = nx, ny
                self._api.u32.SetWindowPos(hwnd, HWND_TOPMOST, self.x, self.y, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE)
            return 0
        if msg in (WM_LBUTTONUP, WM_CAPTURECHANGED) and self._dragging:
            self._dragging = False
            self._api.u32.ReleaseCapture()
            self._persist_config()
            return 0
        if msg == WM_MOUSEWHEEL and not self.config.locked:
            delta = ctypes.c_short((wparam >> 16) & 0xFFFF).value
            step = 0.08 if delta > 0 else -0.08
            self.apply_scale(self.config.scale + step, persist=True)
            return 0
        if msg == WM_RBUTTONUP and not self.config.locked:
            self._show_context_menu()
            return 0
        if msg == WM_CLOSE:
            self._api.u32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            self._api.u32.PostQuitMessage(0)
            return 0
        return int(self._api.u32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def run(self) -> int:
        if not self.initialize():
            return 0
        msg = MSG()
        try:
            while self._api.u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                self._api.u32.TranslateMessage(ctypes.byref(msg))
                self._api.u32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self.close()
        return 0

    def close(self) -> float:
        """Close timers, SSE, D3D11/DComp, HWND, class, and mutex. Returns close latency in ms."""
        t0 = time.perf_counter()
        if self._closed:
            return 0.0
        self._closed = True
        try:
            self.sse.stop()
        except Exception:
            pass
        if self.hwnd:
            try:
                self._api.u32.KillTimer(self.hwnd, _TIMER_FRAME)
                self._api.u32.KillTimer(self.hwnd, _TIMER_HOVER)
            except Exception:
                pass
        if self.renderer is not None:
            try:
                self.renderer.close()
            finally:
                self.renderer = None
        if self.hwnd:
            try:
                self._api.u32.DestroyWindow(self.hwnd)
            except Exception:
                pass
            self.hwnd = 0
        try:
            self._api.u32.UnregisterClassW(self._class_name, self._hinst)
        except Exception:
            pass
        if self._mutex_handle:
            try:
                self._api.k32.CloseHandle(self._mutex_handle)
            except Exception:
                pass
            self._mutex_handle = 0
        self._wndproc_ref = None
        return (time.perf_counter() - t0) * 1000.0


def run_offscreen_self_check(
    *,
    vrm_file: str | Path | None = None,
    prefer_warp: bool = True,
    width: int = 320,
    height: int = 440,
) -> dict[str, Any]:
    """Run deterministic offscreen render + hidden DirectComposition leak/RAM check."""
    proc = psutil.Process(os.getpid())
    gdi0, usr0 = get_gui_handle_counts()

    r = Vrm3DRenderer(
        width,
        height,
        offscreen_test_mode=True,
        prefer_warp=prefer_warp,
        vrm_path=vrm_file,
    )
    try:
        frame_ms = r.render_frame(0.016, global_opacity=1.0, present=True)
        bgra = r.ctx.readback_bgra()
        corner = tuple(bgra[0:4])
        non_zero_alpha = sum(1 for i in range(3, len(bgra), 4) if bgra[i] > 0)
        ram_mb = proc.memory_info().rss / (1024.0 * 1024.0)
        tris = r.scene.total_tris if r.scene else 0
        drv = r.ctx.driver_type_used
        load_ms = r.load_elapsed_ms
    finally:
        t0 = time.perf_counter()
        r.close()
        close_ms = (time.perf_counter() - t0) * 1000.0

    gc.collect()
    gdi1, usr1 = get_gui_handle_counts()
    return {
        "status": "ok",
        "driver": drv,
        "width": width,
        "height": height,
        "total_tris": tris,
        "load_ms": round(load_ms, 2),
        "frame_ms": round(frame_ms, 2),
        "close_ms": round(close_ms, 2),
        "corner_bgra": list(corner),
        "non_zero_alpha_pixels": non_zero_alpha,
        "ram_mb": round(ram_mb, 2),
        "delta_gdi": gdi1 - gdi0,
        "delta_user": usr1 - usr0,
    }
