"""Zero-dependency D3D11 + DirectComposition 3D VRM Desktop Overlay (`reverie.overlay_3d`)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from reverie.overlay_3d.d3d11_dcomp import (
    D3D11DCompContext,
    D3D11Error,
    encode_bgra_to_png,
)
from reverie.overlay_3d.hlsl_mtoon import MToonPipeline
from reverie.overlay_3d.pose_and_sse import DaemonSseBridge, PoseAndSseController, ZeroGcBustPhysics
from reverie.overlay_3d.vrm_loader import (
    VrmGpuScene,
    build_procedural_fallback_glb,
    load_procedural_fallback_scene,
    load_vrm_from_bytes,
    load_vrm_from_file,
)
from reverie.overlay_3d.window_host import (
    WS_EX_NOREDIRECTIONBITMAP,
    Vrm3DRenderer,
    Win32Vrm3DOverlay,
    get_gui_handle_counts,
    run_offscreen_self_check,
)

__all__ = [
    "D3D11DCompContext",
    "D3D11Error",
    "DaemonSseBridge",
    "MToonPipeline",
    "PoseAndSseController",
    "Vrm3DRenderer",
    "VrmGpuScene",
    "WS_EX_NOREDIRECTIONBITMAP",
    "Win32Vrm3DOverlay",
    "ZeroGcBustPhysics",
    "build_procedural_fallback_glb",
    "encode_bgra_to_png",
    "get_gui_handle_counts",
    "load_procedural_fallback_scene",
    "load_vrm_from_bytes",
    "load_vrm_from_file",
    "run_offscreen_self_check",
    "spawn_mascot_overlay_3d",
]


def _resolve_pythonw(repo_root: Path | None = None) -> Path:
    if repo_root is not None:
        cand = Path(repo_root) / ".venv" / "Scripts" / "pythonw.exe"
        if cand.is_file():
            return cand
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.name.lower() == "python.exe":
        sib = exe.with_name("pythonw.exe")
        if sib.is_file():
            return sib
    return exe


def spawn_mascot_overlay_3d(
    *,
    host: str = "127.0.0.1",
    port: int = 18090,
    runtime_dir: Path | str | None = None,
    repo_root: Path | str | None = None,
    locked: bool | None = None,
    vrm_file: Path | str | None = None,
    fps: int = 30,
) -> subprocess.Popen[bytes] | None:
    """Spawn the isolated D3D11 + DirectComposition 3D VRM overlay (`pythonw.exe -m reverie.overlay_3d`)."""
    root = Path(repo_root).resolve() if repo_root is not None else Path(__file__).resolve().parents[3]
    pyw = _resolve_pythonw(root)
    cmd = [
        str(pyw),
        "-m",
        "reverie.overlay_3d",
        "--host",
        str(host or "127.0.0.1"),
        "--port",
        str(int(port)),
        "--fps",
        str(max(15, min(60, int(fps)))),
    ]
    if runtime_dir is not None:
        cmd.extend(["--runtime-dir", str(Path(runtime_dir).resolve())])
    if locked is True:
        cmd.append("--locked")
    elif locked is False:
        cmd.append("--unlocked")
    if vrm_file is not None:
        cmd.extend(["--vrm-file", str(Path(vrm_file).resolve())])

    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    try:
        return subprocess.Popen(
            cmd,
            cwd=str(root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
        )
    except Exception:
        return None
