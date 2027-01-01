"""Lightweight GUI launcher helpers for reverie-core (zero tkinter import!).

Importing this package inside the resident daemon or Win32 tray process keeps
Tk completely unloaded (`0` Tk objects, `0 MB` UI RAM while closed to tray).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

__all__ = [
    "launch_avatar_window",
    "spawn_mascot_overlay",
    "spawn_mascot_overlay_3d",
    "spawn_native_gui",
]


def launch_avatar_window(avatar_url: str) -> str:
    """Open the 2.5D `/avatar` Stage in a frameless Edge `--app` window (default browser fallback)."""
    url = str(avatar_url or "").strip()
    if not url:
        return "noop"
    if sys.platform == "win32":
        for cand in (
            shutil.which("msedge"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ):
            if cand and Path(cand).is_file():
                flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                )
                try:
                    subprocess.Popen(
                        [str(cand), f"--app={url}"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        stdin=subprocess.DEVNULL,
                        creationflags=flags,
                    )
                    return f"edge_app:{cand}"
                except Exception:
                    break
    webbrowser.open(url, new=2)
    return "default_browser"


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


def spawn_native_gui(
    *,
    host: str = "127.0.0.1",
    port: int = 18090,
    runtime_dir: Path | str | None = None,
    repo_root: Path | str | None = None,
    ensure_tray: bool = False,
) -> bool:
    """Spawn the isolated on-demand Native Partner GUI process (`pythonw.exe -m reverie.gui`)."""
    root = Path(repo_root).resolve() if repo_root is not None else Path(__file__).resolve().parents[3]
    pyw = _resolve_pythonw(root)
    cmd = [
        str(pyw),
        "-m",
        "reverie.gui",
        "--host",
        str(host or "127.0.0.1"),
        "--port",
        str(int(port)),
    ]
    if runtime_dir is not None:
        cmd.extend(["--runtime-dir", str(Path(runtime_dir).resolve())])
    if ensure_tray:
        cmd.append("--ensure-tray")

    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    try:
        subprocess.Popen(
            cmd,
            cwd=str(root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
        )
        return True
    except Exception:
        return False


def spawn_mascot_overlay(
    *,
    host: str = "127.0.0.1",
    port: int = 18090,
    runtime_dir: Path | str | None = None,
    repo_root: Path | str | None = None,
    locked: bool | None = None,
) -> subprocess.Popen[bytes] | None:
    """Spawn the isolated Win32 per-pixel alpha desktop mascot overlay (`pythonw.exe -m reverie.overlay`)."""
    root = Path(repo_root).resolve() if repo_root is not None else Path(__file__).resolve().parents[3]
    pyw = _resolve_pythonw(root)
    cmd = [
        str(pyw),
        "-m",
        "reverie.overlay",
        "--host",
        str(host or "127.0.0.1"),
        "--port",
        str(int(port)),
    ]
    if runtime_dir is not None:
        cmd.extend(["--runtime-dir", str(Path(runtime_dir).resolve())])
    if locked is True:
        cmd.append("--locked")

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
