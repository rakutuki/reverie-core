"""Suite #17: Phase 7 (v0.7.0) Win32 Click-Through Mascot Overlay & 2.5D/3D VRM Multi-Model Switcher.

6 deterministic, silent, popup-free checks (port=0, play_audio=False, withdraw=True,
offscreen_test_mode=True with SourceConstantAlpha=0):
  1. Multi-Profile Avatar Catalog, Strict Read-Only Path Jail & First-Class 2.5D Priority
     (including VRM -> 2.5D 12 fps auto-downgrade under IMMERSIVE_LOCK).
  2. Zero-CDN WebGL2 VRM Runtime (/v1/avatar/vrm_runtime.js) & /v1/avatar/vrm_model streaming
     plus ui_avatar.html < 68 KB and ui_hud.html < 62 KB size/0-CDN guards.
  3. Win32 Per-Pixel Alpha Mascot Overlay offscreen render (--headless-self-check & 40-frame
     in-process procedural + 2.5D PNG + murmur bubble test) with RAM < 35 MB, close < 100 ms,
     and delta_gdi == 0 & delta_user == 0.
  4. OS-Level Click-Through Lock (WS_EX_TRANSPARENT | WS_EX_NOACTIVATE via GetWindowLongPtrW)
     and Hover Ghost-Fade (alpha <= 80 on hover -> restored on exit).
  5. Daemon Overlay API, Alt+Shift+L Tray Dispatch & Conversational /v1/chat Switching
     with end-to-end SSE synchronization.
  6. Native GUI Switcher Widgets, Bilingual ui_i18n Parity, Pure-ASCII+CRLF
     OPEN-REVERIE-OVERLAY.bat, 0 Simplified-CN leaks, and Suite #12 Clean Public Export (4/4).
"""

from __future__ import annotations

import getpass
import importlib.util
import json
import os
import queue
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
TESTS_DIR = REPO_ROOT / "tests"
for _p in (str(SRC_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import reverie  # noqa: E402
from _mock_engram_v05 import MockEngramV05Server  # noqa: E402
from reverie.config import ReverieConfig  # noqa: E402
from reverie.gui.native_gui import ReverieNativePartnerApp  # noqa: E402
from reverie.overlay.win32_overlay import (  # noqa: E402
    WS_EX_NOACTIVATE,
    WS_EX_TRANSPARENT,
    OverlayConfig,
    Win32MascotOverlay,
    clamp_overlay_position_to_monitors,
    load_overlay_config,
    save_overlay_config,
)
from reverie.senses.win32_probe import WindowSnapshot  # noqa: E402
from reverie.server.daemon import ReverieDaemon  # noqa: E402
from reverie.tray.win32_tray import (  # noqa: E402
    DEFAULT_HOTKEYS,
    Win32TraySupervisor,
    get_current_process_gui_handles,
)
from reverie.ui_i18n import STRINGS  # noqa: E402

_FORBIDDEN_CN_CHARS = tuple("\u8f7d\u6362\u8bbe\u8bca\u8fd0\u5173\u8bed\u6001")
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _rmtree_force(path: Path) -> None:
    def _onerror(func: Any, target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except Exception:
            pass

    if path.exists():
        shutil.rmtree(path, onerror=_onerror)


def _make_minimal_png_bytes() -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0)
    raw_scan = b"\x00" + (b"\x40\x80\xff\xff" * 2) + b"\x00" + (b"\x20\x60\xd0\xff" * 2)
    idat = zlib.compress(raw_scan)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _make_minimal_vrm1_glb_bytes() -> bytes:
    """Create a valid minimal binary GLB with VRMC_vrm 1.0 expressions and triangle BIN data."""
    # 3 vertices (vec3 float32 = 36 bytes) + 3 morph deltas (36 bytes) = 72 bytes
    verts = struct.pack("<9f", 0.0, 0.5, 0.0, -0.5, -0.5, 0.0, 0.5, -0.5, 0.0)
    deltas = struct.pack("<9f", 0.0, 0.1, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    bin_body = verts + deltas
    while len(bin_body) % 4:
        bin_body += b"\x00"

    gltf_obj = {
        "asset": {"version": "2.0", "generator": "reverie-suite17"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "Head", "mesh": 0}],
        "meshes": [
            {
                "name": "FaceMesh",
                "primitives": [
                    {
                        "attributes": {"POSITION": 0},
                        "targets": [{"POSITION": 1}],
                    }
                ],
            }
        ],
        "buffers": [{"byteLength": len(bin_body)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": 36},
            {"buffer": 0, "byteOffset": 36, "byteLength": 36},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": 3,
                "type": "VEC3",
                "min": [-0.5, -0.5, 0.0],
                "max": [0.5, 0.5, 0.0],
            },
            {
                "bufferView": 1,
                "componentType": 5126,
                "count": 3,
                "type": "VEC3",
            },
        ],
        "extensionsUsed": ["VRMC_vrm"],
        "extensions": {
            "VRMC_vrm": {
                "specVersion": "1.0",
                "humanoid": {"humanBones": {"head": {"node": 0}}},
                "expressions": {
                    "preset": {
                        "aa": {"morphTargetBinds": [{"node": 0, "index": 0, "weight": 1.0}]},
                        "ih": {"morphTargetBinds": [{"node": 0, "index": 0, "weight": 0.6}]},
                        "ou": {"morphTargetBinds": [{"node": 0, "index": 0, "weight": 0.5}]},
                        "ee": {"morphTargetBinds": [{"node": 0, "index": 0, "weight": 0.7}]},
                        "oh": {"morphTargetBinds": [{"node": 0, "index": 0, "weight": 0.8}]},
                        "blink": {"morphTargetBinds": [{"node": 0, "index": 0, "weight": 1.0}]},
                    }
                },
            }
        },
    }
    json_bytes = json.dumps(gltf_obj, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_body)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    json_chunk = struct.pack("<II", len(json_bytes), 0x4E4F534A) + json_bytes
    bin_chunk = struct.pack("<II", len(bin_body), 0x004E4942) + bin_body
    return header + json_chunk + bin_chunk


def _http_req(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 8.0,
) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers: dict[str, str] = {}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with _NO_PROXY.open(req, timeout=timeout) as resp:
            return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), {k.lower(): v for k, v in exc.headers.items()}, exc.read()


class _SseCollector:
    def __init__(self, url: str) -> None:
        self.url = url
        self.ready = threading.Event()
        self.stop_event = threading.Event()
        self.events: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self._resp: Any = None
        self._sock: Any = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        assert self.ready.wait(timeout=5.0), "SSE stream did not connect within 5s"

    def _run(self) -> None:
        req = urllib.request.Request(self.url, headers={"Accept": "text/event-stream"})
        try:
            with _NO_PROXY.open(req, timeout=15.0) as resp:
                self._resp = resp
                raw_stream = getattr(getattr(resp, "fp", None), "raw", None)
                self._sock = getattr(raw_stream, "_sock", None)
                self.ready.set()
                ev_name = "message"
                data_lines: list[str] = []
                while not self.stop_event.is_set():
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
                                parsed = {"raw": body}
                            self.events.put((ev_name, parsed))
                        ev_name = "message"
                        data_lines = []
                    elif line.startswith("event:"):
                        ev_name = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
        except Exception:
            self.ready.set()

    def wait_for(self, event_type: str, timeout: float = 5.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rem = max(0.05, deadline - time.monotonic())
            try:
                name, data = self.events.get(timeout=rem)
            except queue.Empty:
                break
            if name == event_type or data.get("type") == event_type or data.get("event_type") == event_type:
                return data
        raise AssertionError(f"Timed out waiting for SSE event {event_type!r}")

    def close(self) -> None:
        self.stop_event.set()
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                self._sock.close()
            except Exception:
                pass
        if self._resp is not None:
            try:
                self._resp.close()
            except Exception:
                pass
        self._thread.join(timeout=2.0)


def _detect_os_user() -> str:
    for key in ("USERNAME", "USER"):
        v = (os.environ.get(key) or "").strip()
        if len(v) >= 3:
            return v
    try:
        v = (getpass.getuser() or "").strip()
        return v if len(v) >= 3 else ""
    except Exception:
        return ""


def check_1_multi_profile_catalog_path_jail_and_25d_priority() -> None:
    """Check 1: Multi-profile catalog, strict Read-Only Path Jail, 2.5D auto priority, VRM game downgrade."""
    tmp = Path(tempfile.mkdtemp(prefix="reverie_s17_c1_"))
    try:
        png = _make_minimal_png_bytes()
        vrm = _make_minimal_vrm1_glb_bytes()
        os_user = _detect_os_user()

        # Synthetic 2.5D profile (deliberately includes OS username in dir name to test PII stripping!)
        prof_25d_name = f"rig_{os_user}_alpha" if os_user else "rig_alpha"
        dir_25d = tmp / prof_25d_name
        dir_25d.mkdir(parents=True)
        for fname in (
            "02b_head_face.png",
            "02a_body_minimal_neck.png",
            "outfit_01_maid.png",
            "06_mouth_smile.png",
            "06_mouth_open.png",
        ):
            (dir_25d / fname).write_bytes(png)

        # Synthetic VRM-only direct file
        vrm_only = tmp / "companion_vrm_only.vrm"
        vrm_only.write_bytes(vrm)

        # Synthetic mixed (2.5D + VRM) profile
        dir_mixed = tmp / "hybrid_companion"
        dir_mixed.mkdir(parents=True)
        for fname in ("02b_head_face.png", "02a_body_minimal_neck.png", "outfit_01_maid.png"):
            (dir_mixed / fname).write_bytes(png)
        mixed_vrm = dir_mixed / "hybrid.vrm"
        mixed_vrm.write_bytes(vrm)

        # Corrupt non-glTF .vrm file
        bad_vrm = tmp / "corrupt.vrm"
        bad_vrm.write_bytes(b"NOT_GLTF_PAYLOAD_1234567890")

        # NTFS junction to test reparse-point blocking on Windows
        junction_dir = tmp / "junction_to_mixed"
        junction_created = False
        if sys.platform == "win32":
            proc = subprocess.run(
                ["cmd.exe", "/c", "mklink", "/J", str(junction_dir), str(dir_mixed)],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=10,
            )
            junction_created = proc.returncode == 0 and junction_dir.exists()

        with MockEngramV05Server() as mock:
            cfg = ReverieConfig.from_runtime_dir(tmp / "runtime", port=0, engram_url=mock.base_url)
            with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
                # Security rejections
                for bad_path in (
                    r"\\server\share\evil.vrm",
                    "//server/share/evil.vrm",
                    r"C:\Windows",
                    str(bad_vrm),
                ):
                    code, _, _ = _http_req(
                        daemon.base_url,
                        "/v1/avatar/register_source",
                        method="POST",
                        payload={"path": bad_path},
                    )
                    assert code == 403, f"Expected 403 for {bad_path!r}, got {code}"

                if junction_created:
                    code_j, _, _ = _http_req(
                        daemon.base_url,
                        "/v1/avatar/register_source",
                        method="POST",
                        payload={"path": str(junction_dir)},
                    )
                    assert code_j == 403, f"Expected 403 for NTFS junction, got {code_j}"

                # Register valid 2.5D folder, direct VRM file, and mixed folder
                c1, _, b1 = _http_req(
                    daemon.base_url,
                    "/v1/avatar/register_source",
                    method="POST",
                    payload={"path": str(dir_25d), "activate": True},
                )
                assert c1 == 200, f"Register 2.5D failed: {c1} {b1!r}"
                p25d = json.loads(b1.decode("utf-8"))["profile"]
                assert p25d["has_layered_25d"] is True and p25d["has_vrm_3d"] is False
                if os_user:
                    assert os_user.lower() not in p25d["profile_id"].lower()
                    assert os_user.lower() not in p25d["label"].lower()

                c2, _, b2 = _http_req(
                    daemon.base_url,
                    "/v1/avatar/register_source",
                    method="POST",
                    payload={"path": str(vrm_only), "label": "VRM Solo", "activate": False},
                )
                assert c2 == 200, f"Register VRM failed: {c2} {b2!r}"
                pvrm = json.loads(b2.decode("utf-8"))["profile"]
                assert pvrm["has_vrm_3d"] is True and pvrm["vrm_size_bytes"] == len(vrm)

                c3, _, b3 = _http_req(
                    daemon.base_url,
                    "/v1/avatar/register_source",
                    method="POST",
                    payload={"path": str(dir_mixed), "label": "Hybrid Rig", "activate": True},
                )
                assert c3 == 200, f"Register mixed failed: {c3} {b3!r}"
                pmixed = json.loads(b3.decode("utf-8"))["profile"]
                assert pmixed["has_layered_25d"] is True and pmixed["has_vrm_3d"] is True

                # GET /v1/avatar/catalog must expose 0 raw OS paths & 0 OS usernames
                cg, _, bg = _http_req(daemon.base_url, "/v1/avatar/catalog")
                assert cg == 200
                cat_raw = bg.decode("utf-8")
                cat = json.loads(cat_raw)
                assert str(tmp).lower() not in cat_raw.lower(), "Raw filesystem path leaked in /v1/avatar/catalog"
                assert ":\\" not in cat_raw, "Windows drive path leaked in /v1/avatar/catalog"
                if os_user:
                    assert os_user.lower() not in cat_raw.lower(), "OS username leaked in /v1/avatar/catalog"

                # "auto" prioritizes layered_25d first on hybrid profile!
                assert cat["render_mode"] == "auto"
                assert cat["effective_mode"] == "layered_25d", f"Expected layered_25d priority, got {cat}"

                # Explicit vrm_3d resolves to vrm_3d normally, then downgrades to layered_25d (12 fps) in game!
                cs, _, bs = _http_req(
                    daemon.base_url,
                    "/v1/avatar/select",
                    method="POST",
                    payload={"active_profile": pmixed["profile_id"], "render_mode": "vrm_3d"},
                )
                assert cs == 200
                st_vrm = json.loads(bs.decode("utf-8"))["state"]
                assert st_vrm["mode"] == "vrm_3d"

                daemon.probe.set_synthetic_snapshot(
                    WindowSnapshot(
                        hwnd=1,
                        pid=123,
                        foreground_exe="HeavyGame.exe",
                        foreground_title="3D Action Game",
                        idle_sec=0.1,
                        is_fullscreen_or_busy=True,
                        captured_at=time.time(),
                    )
                )
                daemon.run_sense_tick()
                c_game, _, b_game = _http_req(daemon.base_url, "/v1/avatar/state")
                assert c_game == 200
                st_game = json.loads(b_game.decode("utf-8"))
                assert st_game["mode"] == "layered_25d", f"Expected VRM game downgrade to layered_25d, got {st_game}"
                assert st_game["power_saver_active"] is True
                assert st_game["power_state"]["target_fps"] == 12
                assert st_game["power_state"].get("downgraded_from") == "vrm_3d"

                # Unregister profile must NOT touch source files on disk (0 bytes mutation)
                before_vrm = vrm_only.read_bytes()
                cu, _, bu = _http_req(
                    daemon.base_url,
                    "/v1/avatar/unregister_profile",
                    method="POST",
                    payload={"profile_id": pvrm["profile_id"]},
                )
                assert cu == 200, f"Unregister failed: {cu} {bu!r}"
                assert vrm_only.is_file() and vrm_only.read_bytes() == before_vrm

        print("[PASS] Check 1: Multi-profile catalog, strict Path Jail, 2.5D priority & VRM->2.5D game downgrade")
    finally:
        if sys.platform == "win32":
            j = tmp / "junction_to_mixed"
            if j.exists():
                subprocess.run(["cmd.exe", "/c", "rmdir", str(j)], capture_output=True, stdin=subprocess.DEVNULL)
        _rmtree_force(tmp)


def check_2_zero_cdn_vrm_runtime_and_model_streaming() -> None:
    """Check 2: /v1/avatar/vrm_runtime.js (<=36KB, 0 CDN), /v1/avatar/vrm_model exact bytes, HTML guards."""
    tmp = Path(tempfile.mkdtemp(prefix="reverie_s17_c2_"))
    try:
        vrm = _make_minimal_vrm1_glb_bytes()
        vrm_path = tmp / "sample_vrm1.vrm"
        vrm_path.write_bytes(vrm)

        with MockEngramV05Server() as mock:
            cfg = ReverieConfig.from_runtime_dir(tmp / "runtime", port=0, engram_url=mock.base_url)
            with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
                cr, _, br = _http_req(
                    daemon.base_url,
                    "/v1/avatar/register_source",
                    method="POST",
                    payload={"path": str(vrm_path), "label": "Sample VRM", "activate": True},
                )
                assert cr == 200, f"Register VRM failed: {cr} {br!r}"

                # /v1/avatar/vrm_runtime.js
                cj, hj, bj = _http_req(daemon.base_url, "/v1/avatar/vrm_runtime.js")
                assert cj == 200, f"Expected 200 for vrm_runtime.js, got {cj}"
                assert "javascript" in hj.get("content-type", "").lower()
                assert len(bj) <= 36 * 1024, f"vrm_webgl_lite.js exceeds 36 KB: {len(bj)} B"
                js_txt = bj.decode("utf-8")
                assert not re.search(r"https?://", js_txt, re.IGNORECASE), "vrm_webgl_lite.js has external URL"
                for tok in ("46546c67", "VRMC_vrm", "blendShapeMaster", "VrmStageRenderer", "parseGlb", "setViewOffset", "dispose"):
                    assert tok.lower() in js_txt.lower(), f"vrm_webgl_lite.js missing token {tok!r}"

                # /v1/avatar/vrm_model
                cm, hm, bm = _http_req(daemon.base_url, "/v1/avatar/vrm_model")
                assert cm == 200, f"Expected 200 for vrm_model, got {cm}"
                assert hm.get("content-type", "").split(";", 1)[0].strip().lower() == "model/gltf-binary"
                assert bm == vrm, "Streamed /v1/avatar/vrm_model bytes did not match source VRM"

                # /avatar & /hud size + 0 external URL guards
                ca, _, ba = _http_req(daemon.base_url, "/avatar")
                assert ca == 200 and len(ba) < 68 * 1024, f"ui_avatar.html size: {len(ba)} B"
                av_txt = ba.decode("utf-8")
                assert not re.search(r"https?://", av_txt, re.IGNORECASE), "ui_avatar.html has external URL"
                for tok in (
                    "selProfile",
                    "/v1/avatar/catalog",
                    "/v1/avatar/select",
                    "/v1/avatar/vrm_model",
                    "vrm_runtime.js",
                    "avatar_config_updated",
                    "btnResetView",
                    "pointerdown",
                    "reverie_avatar_view_v1",
                    "f.bangs",
                ):
                    assert tok in av_txt, f"ui_avatar.html missing {tok!r}"

                ch, _, bh = _http_req(daemon.base_url, "/hud")
                assert ch == 200 and len(bh) < 62 * 1024, f"ui_hud.html size: {len(bh)} B"
                hud_txt = bh.decode("utf-8")
                assert not re.search(r"https?://", hud_txt, re.IGNORECASE), "ui_hud.html has external URL"
                assert f"v{reverie.__version__}" in hud_txt

        print(
            f"[PASS] Check 2: Zero-CDN VRM runtime ({len(bj)/1024:.1f}KB), VRM streaming & HTML guards "
            f"(avatar={len(ba)/1024:.1f}KB, hud={len(bh)/1024:.1f}KB)"
        )
    finally:
        _rmtree_force(tmp)


def check_3_win32_overlay_offscreen_render_and_zero_handle_leak() -> None:
    """Check 3: python -m reverie.overlay --headless-self-check + 40-frame in-process zero-leak test."""
    proc = subprocess.run(
        [sys.executable, "-m", "reverie.overlay", "--headless-self-check"],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, f"Overlay self-check failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
    res = json.loads(proc.stdout)
    assert res["status"] == "ok"
    assert res["frames_rendered"] >= 40
    assert res["private_mb"] < 35.0, f"Overlay Private RAM too high: {res['private_mb']} MB"
    assert res["close_ms"] < 100.0, f"Overlay close too slow: {res['close_ms']} ms"
    assert res["delta_gdi"] <= 0, f"GDI handle leak in self-check: {res['delta_gdi']}"
    assert res["delta_user"] <= 0, f"USER handle leak in self-check: {res['delta_user']}"
    assert res["locked_ex_style_ok"] is True

    # Direct in-process 40-frame offscreen render across procedural_2d + layered_25d + murmur bubble
    tmp = Path(tempfile.mkdtemp(prefix="reverie_s17_c3_"))
    try:
        png = _make_minimal_png_bytes()
        for fname in ("02b_head_face.png", "02a_body_minimal_neck.png", "06_mouth_smile.png", "06_mouth_open.png"):
            (tmp / fname).write_bytes(png)

        # Warm-up cycle so one-time GDI+ init caches settle
        warm = Win32MascotOverlay(offscreen_test_mode=True, enable_sse=False, runtime_dir=tmp / "rt_w")
        warm.init_window()
        warm.render_frame()
        warm.close()
        time.sleep(0.03)

        gdi0, user0 = get_current_process_gui_handles()
        ov = Win32MascotOverlay(
            offscreen_test_mode=True,
            enable_sse=False,
            runtime_dir=tmp / "rt",
            assets_dir=tmp,
        )
        ov.init_window()
        ov.show_murmur("Indexed 12 new notes on desktop", murmur_id="m_test_1", pc_label="Desktop")
        for i in range(20):
            ov._render_mode = "procedural_2d"
            ov._mouth_open = 0.5 if (i % 2 == 0) else 0.1
            ov.render_frame()
        for i in range(20):
            ov._render_mode = "layered_25d"
            ov._mouth_open = 0.6 if (i % 2 == 0) else 0.0
            ov.render_frame()
        t0 = time.perf_counter()
        ov.close()
        close_ms = (time.perf_counter() - t0) * 1000.0
        time.sleep(0.03)
        gdi1, user1 = get_current_process_gui_handles()
        assert close_ms < 100.0, f"In-process overlay close slow: {close_ms:.1f}ms"
        assert gdi1 - gdi0 <= 0, f"In-process GDI leak: {gdi0} -> {gdi1}"
        assert user1 - user0 <= 0, f"In-process USER leak: {user0} -> {user1}"

        rt_p = tmp / "rt_profiles"
        da, db = tmp / "synth_25d_alpha", tmp / "synth_25d_beta"
        for d in (da, db):
            d.mkdir(parents=True, exist_ok=True)
            for fn in ("02b_head_face.png", "02a_body_minimal_neck.png", "06_mouth_smile.png"):
                (d / fn).write_bytes(png)
        from reverie.avatar.avatar_service import AvatarService
        svc = AvatarService(runtime_dir=rt_p)
        ia = svc.register_source(da, label="Synth Alpha", activate=True)["profile"]["profile_id"]
        ib = svc.register_source(db, label="Synth Beta", activate=False)["profile"]["profile_id"]
        gp0, up0 = get_current_process_gui_handles()
        ovp = Win32MascotOverlay(offscreen_test_mode=True, enable_sse=False, runtime_dir=rt_p, assets_dir=None)
        try:
            ovp.init_window()
            assert ovp._layered_available is True and ovp._assets_dir == da.resolve()
            sb = svc.select_avatar({"active_profile": ib})
            ovp._handle_sse_event("avatar_config_updated", {"resolved_profile": ib, "config": sb["state"]["config"]})
            assert ovp._layered_available is True and ovp._assets_dir == db.resolve() and ovp.render_frame()
            sp = svc.select_avatar({"active_profile": "builtin_procedural"})
            ovp._handle_sse_event("avatar_config_updated", {"resolved_profile": "builtin_procedural", "config": sp["state"]["config"]})
            assert ovp._layered_available is False and ovp._assets_dir is None and ovp._active_render_mode == "procedural_2d"
            sa = svc.select_avatar({"active_profile": ia})
            ovp._handle_sse_event("avatar_config_updated", {"resolved_profile": ia, "config": sa["state"]["config"]})
            assert ovp._layered_available is True and ovp._assets_dir == da.resolve()
        finally:
            ovp.close()
        time.sleep(0.03)
        gp1, up1 = get_current_process_gui_handles()
        assert gp1 - gp0 <= 0 and up1 - up0 <= 0

        print(
            f"[PASS] Check 3: Win32 overlay offscreen render "
            f"(RAM={res['private_mb']}MB, close={res['close_ms']}ms, dGDI={res['delta_gdi']}, dUSER={res['delta_user']})"
        )
    finally:
        _rmtree_force(tmp)


def check_4_clickthrough_lock_exstyle_and_hover_ghost_fade() -> None:
    """Check 4: OS-level WS_EX_TRANSPARENT | WS_EX_NOACTIVATE toggle & hover ghost-fade."""
    tmp = Path(tempfile.mkdtemp(prefix="reverie_s17_c4_"))
    ov = Win32MascotOverlay(offscreen_test_mode=True, enable_sse=False, runtime_dir=tmp / "rt")
    try:
        ov.init_window()
        ov.render_frame()

        # Unlocked initially
        ov.set_locked(False)
        ex0 = ov.get_window_ex_style()
        assert (ex0 & WS_EX_TRANSPARENT) == 0, f"Expected WS_EX_TRANSPARENT cleared, got {hex(ex0)}"

        # Locked -> WS_EX_TRANSPARENT & WS_EX_NOACTIVATE set
        ov.set_locked(True)
        ex1 = ov.get_window_ex_style()
        assert (ex1 & WS_EX_TRANSPARENT) != 0, f"Expected WS_EX_TRANSPARENT set, got {hex(ex1)}"
        assert (ex1 & WS_EX_NOACTIVATE) != 0, f"Expected WS_EX_NOACTIVATE set, got {hex(ex1)}"

        # Hover inside mascot rect -> ghost-fade alpha <= 80
        wx = ov._win_x + ov._win_w // 2
        wy = ov._win_y + ov._win_h // 2
        ov.set_synthetic_cursor_pos((wx, wy))
        ov.update_hover_fade_now(instant=True)
        assert ov.current_alpha <= 80, f"Expected hover ghost-fade <= 80, got {ov.current_alpha}"

        # Move cursor outside -> restored alpha >= 200
        ov.set_synthetic_cursor_pos((ov._win_x - 200, ov._win_y - 200))
        ov.update_hover_fade_now(instant=True)
        assert ov.current_alpha >= 200, f"Expected restored alpha >= 200, got {ov.current_alpha}"

        # Unlock -> WS_EX_TRANSPARENT cleared immediately
        ov.set_locked(False)
        ex2 = ov.get_window_ex_style()
        assert (ex2 & WS_EX_TRANSPARENT) == 0, f"Expected WS_EX_TRANSPARENT cleared on unlock, got {hex(ex2)}"
        print(
            f"[PASS] Check 4: WS_EX_TRANSPARENT | WS_EX_NOACTIVATE lock & hover ghost-fade verified"
        )
    finally:
        ov.close()
        _rmtree_force(tmp)


def check_5_daemon_overlay_api_tray_hotkey_and_chat_switching() -> None:
    """Check 5: Daemon overlay API, Alt+Shift+L tray hotkey, and /v1/chat avatar/overlay switching + SSE."""
    assert "toggle_overlay_lock" in DEFAULT_HOTKEYS
    assert DEFAULT_HOTKEYS["toggle_overlay_lock"]["label"] == "Alt+Shift+L"
    assert DEFAULT_HOTKEYS["toggle_overlay_lock"]["vk"] == ord("L")

    tmp = Path(tempfile.mkdtemp(prefix="reverie_s17_c5_"))
    sse: _SseCollector | None = None
    try:
        with MockEngramV05Server() as mock:
            cfg = ReverieConfig.from_runtime_dir(tmp / "runtime", port=0, engram_url=mock.base_url)
            with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
                sse = _SseCollector(f"{daemon.base_url}/v1/events/stream?replay=0")
                sse.start()

                # GET /v1/overlay/status (0 raw OS paths)
                cs, _, bs = _http_req(daemon.base_url, "/v1/overlay/status")
                assert cs == 200
                st_txt = bs.decode("utf-8")
                assert ":\\" not in st_txt and str(tmp).lower() not in st_txt.lower()
                st0 = json.loads(st_txt)
                assert st0["config"]["locked"] is False

                # POST /v1/overlay/action -> lock / unlock / toggle_lock + SSE
                c_lk, _, b_lk = _http_req(
                    daemon.base_url,
                    "/v1/overlay/action",
                    method="POST",
                    payload={"action": "lock", "spawn_process": False},
                )
                assert c_lk == 200 and json.loads(b_lk.decode("utf-8"))["config"]["locked"] is True
                ev_lk = sse.wait_for("overlay_state_updated", timeout=5.0)
                assert ev_lk.get("locked") is True

                # Persisted in runtime/overlay.local.json
                disk_ov = json.loads((tmp / "runtime" / "overlay.local.json").read_text(encoding="utf-8"))
                assert disk_ov["locked"] is True

                # Tray supervisor dry-run Alt+Shift+L toggle_overlay_lock
                tray = Win32TraySupervisor(daemon, headless_dry_run=True, enable_native_gui_menu=True)
                tray.start()
                try:
                    keys = [e["key"] for e in tray.build_menu_spec() if e.get("type") == "item"]
                    assert "toggle_overlay" in keys and "toggle_overlay_lock" in keys
                    hk_res = tray.dispatch_hotkey("toggle_overlay_lock")
                    assert hk_res["ok"] is True and hk_res["hotkey"] == "toggle_overlay_lock"
                    ev_unlk = sse.wait_for("overlay_state_updated", timeout=5.0)
                    assert ev_unlk.get("locked") is False
                finally:
                    tray.stop()

                # Conversational /v1/chat commands -> route == "avatar_overlay_manage"
                c_c1, _, b_c1 = _http_req(
                    daemon.base_url,
                    "/v1/chat",
                    method="POST",
                    payload={"text": "オーバーレイをロックして", "spawn_overlay": False},
                )
                assert c_c1 == 200
                r1 = json.loads(b_c1.decode("utf-8"))
                assert r1["route"] == "avatar_overlay_manage" and r1["overlay_status"]["config"]["locked"] is True
                sse.wait_for("overlay_state_updated", timeout=5.0)

                c_c2, _, b_c2 = _http_req(
                    daemon.base_url,
                    "/v1/chat",
                    method="POST",
                    payload={"text": "オーバーレイのロックを解除して", "spawn_overlay": False},
                )
                assert c_c2 == 200
                r2 = json.loads(b_c2.decode("utf-8"))
                assert r2["route"] == "avatar_overlay_manage" and r2["overlay_status"]["config"]["locked"] is False
                sse.wait_for("overlay_state_updated", timeout=5.0)

                c_c3, _, b_c3 = _http_req(
                    daemon.base_url,
                    "/v1/chat",
                    method="POST",
                    payload={"text": "3D VRMに切り替えて", "spawn_overlay": False},
                )
                assert c_c3 == 200
                r3 = json.loads(b_c3.decode("utf-8"))
                assert r3["route"] == "avatar_overlay_manage"
                assert r3["avatar_state"]["config"]["render_mode"] == "vrm_3d"
                ev_av1 = sse.wait_for("avatar_config_updated", timeout=5.0)
                assert ev_av1.get("render_mode") == "vrm_3d"

                c_c4, _, b_c4 = _http_req(
                    daemon.base_url,
                    "/v1/chat",
                    method="POST",
                    payload={"text": "2.5Dモードに戻して", "spawn_overlay": False},
                )
                assert c_c4 == 200
                r4 = json.loads(b_c4.decode("utf-8"))
                assert r4["route"] == "avatar_overlay_manage"
                assert r4["avatar_state"]["config"]["render_mode"] == "layered_25d"
                ev_av2 = sse.wait_for("avatar_config_updated", timeout=5.0)
                assert ev_av2.get("render_mode") == "layered_25d"

        print("[PASS] Check 5: Daemon overlay API, Alt+Shift+L tray hotkey & /v1/chat switching + SSE")
    finally:
        if sse is not None:
            sse.close()
        _rmtree_force(tmp)


def check_6_gui_widgets_i18n_bat_and_public_export() -> None:
    """Check 6: Native GUI Phase 7 widgets, ui_i18n parity, ASCII+CRLF bat, 0 CN leaks & Suite #12 export."""
    assert set(STRINGS["ja"]) == set(STRINGS["en"]), "ui_i18n JA/EN key mismatch"

    # Zero Simplified-CN leak chars across all Phase 7 files
    for rel in (
        "src/reverie/overlay/win32_overlay.py",
        "src/reverie/avatar/avatar_service.py",
        "src/reverie/server/vrm_webgl_lite.js",
        "src/reverie/server/ui_avatar.html",
        "src/reverie/gui/native_gui.py",
        "src/reverie/ui_i18n.py",
        "src/reverie/tray/win32_tray.py",
        "README.md",
        "README.ja.md",
    ):
        txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for ch in _FORBIDDEN_CN_CHARS:
            assert ch not in txt, f"Simplified-CN char {ch!r} leaked in {rel}"

    # Pure ASCII + CRLF OPEN-REVERIE-OVERLAY.bat
    bat = REPO_ROOT / "OPEN-REVERIE-OVERLAY.bat"
    assert bat.is_file(), "OPEN-REVERIE-OVERLAY.bat is missing"
    raw_bat = bat.read_bytes()
    raw_bat.decode("ascii")
    assert b"\r\n" in raw_bat and b"\n" not in raw_bat.replace(b"\r\n", b"")

    # Verify Native GUI builds all Phase 7 widgets cleanly in withdrawn mode
    tmp = Path(tempfile.mkdtemp(prefix="reverie_s17_c6_"))
    app: ReverieNativePartnerApp | None = None
    try:
        app = ReverieNativePartnerApp(
            host="127.0.0.1",
            port=1,
            runtime_dir=tmp / "runtime",
            withdraw=True,
            enable_sse_listener=False,
            initial_lang="ja",
        )
        for attr in (
            "cmb_avatar_profile",
            "cmb_render_mode",
            "btn_avatar_add_folder",
            "btn_avatar_add_vrm",
            "chk_vrm_game_downgrade",
            "btn_overlay_toggle",
            "btn_overlay_lock_toggle",
            "lbl_overlay_lock_badge",
            "chk_overlay_hover_fade",
        ):
            assert hasattr(app, attr), f"Native GUI missing Phase 7 widget: {attr}"

        app._apply_overlay_state({"running": True, "config": {"enabled": True, "locked": True}})
        assert "LOCKED" in str(app.lbl_overlay_lock_badge.cget("text"))
        app.set_language("en", persist=False, broadcast_server=False)
        assert "Click-Through" in str(app.lbl_overlay_lock_badge.cget("text"))
        app.set_language("ja", persist=False, broadcast_server=False)
        assert "マウス貫通中" in str(app.lbl_overlay_lock_badge.cget("text"))
    finally:
        if app is not None:
            app.close()
        _rmtree_force(tmp)

    # Verify Suite #12 passes 4/4 AND export_public_repo includes all Phase 7 files with 0 violations
    suite12 = subprocess.run(
        [sys.executable, str(TESTS_DIR / "test_oss_release_readiness.py")],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert suite12.returncode == 0, f"Suite #12 failed:\n{suite12.stdout}\n{suite12.stderr}"
    assert "4/4 CHECKS PASS" in suite12.stdout

    exp_path = REPO_ROOT / "scripts" / "export_public_repo.py"
    spec = importlib.util.spec_from_file_location("export_public_repo_s17", exp_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    exported = set(mod.collect_exportable_files(REPO_ROOT))
    for req_rel in (
        "src/reverie/overlay/__init__.py",
        "src/reverie/overlay/__main__.py",
        "src/reverie/overlay/win32_overlay.py",
        "src/reverie/server/vrm_webgl_lite.js",
        "OPEN-REVERIE-OVERLAY.bat",
        "tests/test_clickthrough_overlay_and_model_switcher.py",
    ):
        assert req_rel in exported, f"Phase 7 file missing from clean public export: {req_rel}"

    print("[PASS] Check 6: Native GUI widgets, i18n parity, ASCII+CRLF bat, 0 CN leaks & Suite #12 4/4 PASS")


def check_7_synthetic_26layer_headdress_pixel_and_sync_regression() -> None:
    """WP5 regression: synthetic 26-layer 2:3 headdress pixels, outfit persistence & 0 GDI/USER leak."""
    import ctypes
    from reverie.avatar.avatar_service import DEFAULT_AVATAR_RIG, VALID_OUTFITS, AvatarService
    from reverie.overlay.win32_overlay import Win32MascotOverlay, _get_gui_handles

    def _make_rect_png(w: int, h: int, rect: tuple[int, int, int, int], rgba: tuple[int, int, int, int]) -> bytes:
        x0, y0, x1, y1 = rect
        r, g, b, a = rgba
        pix_on = bytes((r, g, b, a))
        pix_off = b"\x00\x00\x00\x00"
        raw = bytearray()
        for y in range(h):
            raw.append(0)
            if y0 <= y < y1:
                raw.extend(pix_off * x0)
                raw.extend(pix_on * (x1 - x0))
                raw.extend(pix_off * (w - x1))
            else:
                raw.extend(pix_off * w)
        def _chunk(ctype: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)
        ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw), 1)) + _chunk(b"IEND", b"")

    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s17_wp5_"))
    try:
        # Synthetic 26 layers matching 1664:2496 (2:3) aspect ratio at 208x312
        W, H = 208, 312
        layers_dir = tmp_dir / "synth_26"
        layers_dir.mkdir(parents=True, exist_ok=True)
        layer_rects: dict[str, tuple[tuple[int, int, int, int], tuple[int, int, int, int]]] = {
            "headdress": ((72, 16, 136, 44), (255, 40, 140, 255)),  # Distinct magenta crown band at top
            "bangs": ((76, 36, 132, 68), (80, 90, 170, 255)),
            "head_face": ((82, 42, 126, 86), (255, 224, 206, 255)),
            "body_minimal": ((70, 86, 138, 290), (245, 210, 192, 255)),
            "body_bikini": ((70, 86, 138, 290), (60, 180, 200, 255)),
            "outfit_maid": ((66, 92, 142, 286), (35, 42, 60, 255)),
            "outfit_hoodie": ((66, 92, 142, 286), (110, 125, 150, 255)),
            "choker": ((94, 82, 114, 92), (40, 30, 50, 255)),
        }
        for key, fname in DEFAULT_AVATAR_RIG["layers"].items():
            rect, rgba = layer_rects.get(key, ((88, 52, 120, 72), (180, 190, 220, 200)))
            (layers_dir / fname).write_bytes(_make_rect_png(W, H, rect, rgba))

        # 1. Verify AvatarService persists update_config(headdress=True) across reloads
        svc = AvatarService(runtime_dir=tmp_dir, assets_dir=layers_dir)
        assert len(svc.get_state()["available_layers"]) == 26
        svc.update_config({"outfit": "hoodie", "headdress": True})
        svc2 = AvatarService(runtime_dir=tmp_dir, assets_dir=layers_dir)
        st2 = svc2.get_state()
        assert st2["config"]["outfit"] == "hoodie"
        assert st2["config"]["headdress"] is True

        # 2. Verify Win32MascotOverlay renders headdress pixels accurately with 0 GDI/USER leaks
        # Warm up GDI+ singleton before taking baseline handles
        warm = Win32MascotOverlay(offscreen_test_mode=True, enable_sse=False, assets_dir=layers_dir)
        warm.init_window()
        warm.render_frame(dt=0.016)
        warm.close()

        gdi_before, user_before = _get_gui_handles()
        ov = Win32MascotOverlay(offscreen_test_mode=True, enable_sse=False, assets_dir=layers_dir)
        ov.init_window()
        try:
            assert ov._layered_available is True
            assert len(ov._layer_paths) == 26

            # Verify crop box aligns with synthetic headdress rect (72..136, 16..44)
            hd_entry = ov._get_layer_entry("headdress")
            assert hd_entry is not None
            bx, by, bw, bh = hd_entry[1]
            assert 70.0 <= bx <= 73.0 and 14.0 <= by <= 17.0, f"Unexpected headdress box: {(bx, by, bw, bh)}"
            assert 62.0 <= bw <= 68.0 and 26.0 <= bh <= 32.0, f"Unexpected headdress size: {(bx, by, bw, bh)}"

            nbytes = ov._dib_w * ov._dib_h * 4

            def _capture(outfit: str, headdress: bool) -> bytes:
                ov._outfit = outfit
                ov._headdress = headdress
                ov._t = 0.0
                ov._head_rot = 0.0
                ov._gaze_x = 0.0
                ov._gaze_y = 0.0
                assert ov.render_frame(dt=0.001)
                return ctypes.string_at(ov._bits_ptr, nbytes)

            def _count_magenta_top(buf: bytes) -> int:
                # BGRA order in 32bppPARGB DIB: R > 200, B > 100, G < 90, A > 180
                cnt = 0
                for y in range(0, int(ov._dib_h * 0.45)):
                    row = y * ov._dib_w * 4
                    for x in range(ov._dib_w):
                        i = row + x * 4
                        b, g, r, a = buf[i], buf[i + 1], buf[i + 2], buf[i + 3]
                        if a > 180 and r > 200 and b > 100 and g < 90:
                            cnt += 1
                return cnt

            # Maid + headdress=True -> crown pixels visible; headdress=False -> 0 crown pixels
            px_on = _count_magenta_top(_capture("maid", True))
            px_off = _count_magenta_top(_capture("maid", False))
            assert px_on > 200, f"Expected headdress pixels visible on maid, got {px_on}"
            assert px_off == 0, f"Expected 0 headdress pixels when disabled, got {px_off}"

            # Outfit switch while headdress=True keeps headdress rendered across all outfits
            for of_name in VALID_OUTFITS:
                px_of = _count_magenta_top(_capture(of_name, True))
                assert px_of > 200, f"Headdress missing after switching to outfit={of_name}: {px_of}"
        finally:
            ov.close()

        gdi_after, user_after = _get_gui_handles()
        assert gdi_after - gdi_before == 0, f"GDI handle leak in WP5 test: {gdi_after - gdi_before}"
        assert user_after - user_before == 0, f"USER handle leak in WP5 test: {user_after - user_before}"

        print(
            f"[PASS] Check 7: Synthetic 26-layer headdress pixels (on={px_on}px, off={px_off}px), "
            f"all 6 outfits & dGDI=0/dUSER=0 verified"
        )
    finally:
        _rmtree_force(tmp_dir)


def check_8_phase8_overlay_persistence_multimonitor_and_lipsync_bubble() -> None:
    """Phase 8 (v0.8.0) regression: multi-monitor clamp, position/scale/lock persistence, bottom-center scale, 50Hz bubble & tts_stop."""
    if sys.platform != "win32":
        print("[SKIP] Check 8: Windows only")
        return

    from reverie.overlay.win32_overlay import _get_gui_handles

    # 1. Multi-monitor clamp: preserve negative secondary monitor coords & rescue off-screen coords
    dual_monitors = [(-1920, 0, 0, 1040), (0, 0, 1920, 1040)]
    cx_neg, cy_neg = clamp_overlay_position_to_monitors(-420, 520, 300, 440, work_rects=dual_monitors)
    assert (cx_neg, cy_neg) == (-420, 520), f"Negative secondary monitor coords should be preserved, got {(cx_neg, cy_neg)}"

    single_monitor = [(0, 0, 1920, 1040)]
    cx_res, cy_res = clamp_overlay_position_to_monitors(-1500, 520, 300, 440, work_rects=single_monitor)
    assert 0 <= cx_res <= 1920 - 300 and 0 <= cy_res <= 1040 - 440, f"Disconnected monitor coords not clamped: {(cx_res, cy_res)}"

    cx_far, cy_far = clamp_overlay_position_to_monitors(4000, 2200, 300, 440, work_rects=single_monitor)
    assert 0 <= cx_far <= 1920 - 300 and 0 <= cy_far <= 1040 - 440, f"Far off-screen coords not clamped: {(cx_far, cy_far)}"

    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s17_p8_"))
    try:
        # 2. Save coordinates, scale, opacity, locked -> verify 100% restoration on new instance
        saved_cfg = save_overlay_config(
            OverlayConfig(
                enabled=True,
                locked=True,
                x=220,
                y=180,
                scale=1.25,
                opacity=0.88,
                hover_fade_when_locked=True,
            ),
            tmp_dir,
        )
        assert load_overlay_config(tmp_dir).to_dict() == saved_cfg.to_dict()

        # Warm up GDI+ once before baseline handle snapshot
        warm = Win32MascotOverlay(offscreen_test_mode=True, enable_sse=False, runtime_dir=tmp_dir)
        warm.init_window()
        warm.render_frame(dt=0.016)
        warm.close()

        gdi0, user0 = _get_gui_handles()
        ov = Win32MascotOverlay(offscreen_test_mode=True, enable_sse=False, runtime_dir=tmp_dir)
        try:
            ov.init_window()
            assert ov._win_x == 220 and ov._win_y == 180, f"Expected restored (220, 180), got {(ov._win_x, ov._win_y)}"
            assert abs(ov.config.scale - 1.25) < 0.001
            assert abs(ov.config.opacity - 0.88) < 0.001
            assert ov.config.locked is True
            ex_st = ov.get_window_ex_style()
            assert (ex_st & WS_EX_TRANSPARENT) != 0 and (ex_st & WS_EX_NOACTIVATE) != 0

            # 3. Bottom-center anchored scaling keeps foot center stable
            foot_x_before = ov._win_x + ov._win_w * 0.5
            foot_y_before = ov._win_y + ov._win_h
            ov._apply_scale(0.75, persist=False, notify_server=False)
            foot_x_after = ov._win_x + ov._win_w * 0.5
            foot_y_after = ov._win_y + ov._win_h
            assert abs(foot_x_after - foot_x_before) <= 1.5, f"Foot X shifted: {foot_x_before} -> {foot_x_after}"
            assert abs(foot_y_after - foot_y_before) <= 1.5, f"Foot Y shifted: {foot_y_before} -> {foot_y_after}"
            assert abs(ov.config.scale - 0.75) < 0.001

            # 4. tts_speech_chunk drives 50Hz lip-sync + reply bubble (show_confirm=False)
            ov._handle_sse_event(
                "tts_speech_chunk",
                {
                    "utterance_id": "p8-test-1",
                    "chunk_index": 0,
                    "is_final_chunk": True,
                    "committed_text": "こんにちは、あいうえおテストだよ！",
                    "emotion_hint": "cheerful",
                    "audio_meta": {
                        "sample_rate_hz": 50,
                        "duration_ms": 400,
                        "rms_envelope_50hz": [0.75] * 20,
                        "viseme_peaks": [{"t_ms": 0, "viseme": "aa"}, {"t_ms": 120, "viseme": "oo"}],
                    },
                },
            )
            assert "こんにちは" in ov._murmur_text and ov._murmur_show_confirm is False
            for _ in range(4):
                assert ov.render_frame(dt=0.02)
            assert ov._mouth_open > 0.15, f"Expected active mouth opening during tts_speech_chunk, got {ov._mouth_open}"

            # 5. tts_stop immediately closes mouth & clears queue
            ov._handle_sse_event("tts_stop", {"reason": "user_stop"})
            assert ov._mouth_open == 0.0 and not ov._lip_queue and ov._lip_cur is None
            assert ov.render_frame(dt=0.016)

            # 6. partner_reply without audio_meta still displays bubble and drives fallback 50Hz lip-sync
            ov.hide_murmur()
            ov._handle_sse_event(
                "partner_reply",
                {
                    "speech_text": "了解、静かに見守ってるね！",
                    "emotion": "warm",
                },
            )
            assert "静かに見守ってるね" in ov._murmur_text and ov._murmur_show_confirm is False
            assert ov._is_speaking() is True
            for _ in range(5):
                assert ov.render_frame(dt=0.025)
            assert ov._mouth_open > 0.05, f"Expected fallback lip-sync on partner_reply, got {ov._mouth_open}"
        finally:
            ov.close()

        gdi1, user1 = _get_gui_handles()
        assert gdi1 - gdi0 == 0, f"GDI handle leak in Check 8: {gdi1 - gdi0}"
        assert user1 - user0 == 0, f"USER handle leak in Check 8: {user1 - user0}"
        print("[PASS] Check 8: Phase 8 multi-monitor clamp, persistence, bottom-center scale, 50Hz bubble, tts_stop & dGDI=0/dUSER=0")
    finally:
        _rmtree_force(tmp_dir)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    check_1_multi_profile_catalog_path_jail_and_25d_priority()
    check_2_zero_cdn_vrm_runtime_and_model_streaming()
    check_3_win32_overlay_offscreen_render_and_zero_handle_leak()
    check_4_clickthrough_lock_exstyle_and_hover_ghost_fade()
    check_5_daemon_overlay_api_tray_hotkey_and_chat_switching()
    check_6_gui_widgets_i18n_bat_and_public_export()
    check_7_synthetic_26layer_headdress_pixel_and_sync_regression()
    check_8_phase8_overlay_persistence_multimonitor_and_lipsync_bubble()
    print("=== Suite #17 (test_clickthrough_overlay_and_model_switcher.py): 8/8 CHECKS PASS ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
