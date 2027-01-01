"""Suite #22: Phase 13 (v0.13.0) Horizon 2 / Step 3D-1 D3D11 + DirectComposition 3D VRM Overlay.

3 deterministic, offline, zero-personal-asset, popup-free checks (WARP offscreen & hidden HWND):
  1. D3D11 + HLSL vs_5_0/ps_5_0 Offscreen Premultiplied-Alpha Pixel Verification:
     - Synthesizes an in-memory VRM 1.0 GLB with skinning, aa/happy morph targets, MToon
       OPAQUE/MASK/BLEND materials, VRMC_node_constraint (roll/rotation), and Bust_L/Bust_R
       physics bones.
     - Renders to offscreen BGRA8 + STAGING readback: 4 corner pixels == (0,0,0,0), center
       pixels valid Premultiplied Alpha (R<=A, G<=A, B<=A, A>0), aa lip-sync morph and
       embodied_state='searching' yaw rotation measurably change rendered pixels, and built-in
       procedural 3D fallback renders cleanly + encodes valid PNG bytes.
  2. DirectComposition Hidden HWND, Click-Through Lock, Zero Handle Leaks & RAM Budget:
     - Verifies WS_EX_NOREDIRECTIONBITMAP | WS_EX_TRANSPARENT flags via GetWindowLongPtrW,
       unlock toggling, 3 consecutive create -> render -> close cycles with close() < 100 ms,
       delta_gdi == 0, delta_user == 0, Private RAM < 75 MB, plus CLI `--offscreen-test`.
  3. Daemon 2.5D <-> 3D Switching, IMMERSIVE_LOCK Game Auto-Fallback, ASCII+CRLF Bat & OSS Hygiene:
     - Default OverlayConfig.backend == '25d', /v1/overlay/config & /v1/chat switching,
       mock running process termination on hot-switch, IMMERSIVE_LOCK 3D -> 2.5D auto-fallback
       & restore, OPEN-REVERIE-OVERLAY-3D.bat pure ASCII+CRLF, UI byte budgets, GUI/HUD widgets,
       version 0.13.0 sync, and Suite #12 OSS release readiness checks.
"""

from __future__ import annotations

import array
import gc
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
import urllib.request
from pathlib import Path
from typing import Any

import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
TESTS_DIR = REPO_ROOT / "tests"
for _p in (str(SRC_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import reverie  # noqa: E402
from reverie.agency.focus_fsm import IMMERSIVE_LOCK, MICRO_PAUSE  # noqa: E402
from reverie.config import ReverieConfig  # noqa: E402
from reverie.gui.native_gui import ReverieNativePartnerApp  # noqa: E402
from reverie.overlay.win32_overlay import (  # noqa: E402
    WS_EX_TRANSPARENT,
    OverlayConfig,
    load_overlay_config,
)
from reverie.overlay_3d import (  # noqa: E402
    WS_EX_NOREDIRECTIONBITMAP,
    Vrm3DRenderer,
    Win32Vrm3DOverlay,
    encode_bgra_to_png,
    get_gui_handle_counts,
)
from reverie.overlay_3d.vrm_loader import CHUNK_BIN, CHUNK_JSON, GLB_MAGIC  # noqa: E402
from reverie.server.daemon import ReverieDaemon  # noqa: E402
from reverie.ui_i18n import STRINGS  # noqa: E402

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_FORBIDDEN_CN_CHARS = tuple("\u8f7d\u6362\u8bbe\u8bca\u8fd0\u5173\u8bed\u6001")


def _rmtree_force(path: Path) -> None:
    def _onerror(func: Any, target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except Exception:
            pass

    if path.exists():
        shutil.rmtree(path, onerror=_onerror)


def _pick_closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(base_url: str, path: str, method: str = "GET", payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    with _NO_PROXY.open(req, timeout=10.0) as resp:
        return int(resp.status), json.loads(resp.read().decode("utf-8"))


class _SseWaiter:
    def __init__(self, url: str) -> None:
        self.url = url
        self.ready = threading.Event()
        self.stop_event = threading.Event()
        self.events: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self._resp: Any = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        assert self.ready.wait(timeout=5.0), "SSE stream did not connect"

    def _run(self) -> None:
        req = urllib.request.Request(self.url, headers={"Accept": "text/event-stream"})
        try:
            with _NO_PROXY.open(req, timeout=15.0) as resp:
                self._resp = resp
                self.ready.set()
                ev_name = "message"
                lines: list[str] = []
                while not self.stop_event.is_set():
                    raw = resp.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if line == "":
                        if lines:
                            try:
                                parsed = json.loads("\n".join(lines))
                            except json.JSONDecodeError:
                                parsed = {}
                            self.events.put((ev_name, parsed))
                        ev_name = "message"
                        lines = []
                    elif line.startswith("event:"):
                        ev_name = line[6:].strip()
                    elif line.startswith("data:"):
                        lines.append(line[5:].lstrip())
        except Exception:
            self.ready.set()

    def wait_for(self, event_type: str, timeout: float = 5.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                nm, data = self.events.get(timeout=max(0.05, deadline - time.monotonic()))
            except queue.Empty:
                break
            if nm == event_type or data.get("type") == event_type:
                return data
        raise AssertionError(f"Timed out waiting for SSE {event_type!r}")

    def close(self) -> None:
        self.stop_event.set()
        if self._resp is not None:
            try:
                self._resp.close()
            except Exception:
                pass
        self._thread.join(timeout=1.5)


def _build_synthetic_full_vrm1_glb() -> bytes:
    """Build an in-memory VRM 1.0 GLB with skinning, aa/happy morphs, OPAQUE/MASK/BLEND MToon,
    VRMC_node_constraint (roll + rotation), and Bust_L/Bust_R physics nodes."""
    # Prim 0 (OPAQUE): main body + head quads (2 quads = 8 verts, 4 tris)
    pos0 = [
        # Torso front (joint 1 = chest)
        -0.28, 0.55, 0.08,  0.28, 0.55, 0.08,  0.28, 1.15, 0.08,  -0.28, 1.15, 0.08,
        # Head front (joint 2 = head)
        -0.22, 1.18, 0.10,  0.22, 1.18, 0.10,  0.22, 1.62, 0.10,  -0.22, 1.62, 0.10,
    ]
    norm0 = [0.0, 0.0, 1.0] * 8
    uv0 = [0.0, 1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0] * 2
    jnt0 = [1, 0, 0, 0] * 4 + [2, 0, 0, 0] * 4
    wgt0 = [1.0, 0.0, 0.0, 0.0] * 8
    idx0 = [0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7]

    # Morph 0 (aa): big vertical mouth/chin shift on head verts 4..7 so pixel diff is unmistakable
    morph_aa = [0.0] * 12 + [0.0, -0.14, 0.04, 0.0, -0.14, 0.04, 0.0, 0.06, 0.04, 0.0, 0.06, 0.04]
    # Morph 1 (happy): slight horizontal cheek widen
    morph_happy = [0.0] * 12 + [-0.05, 0.02, 0.0, 0.05, 0.02, 0.0, 0.05, 0.02, 0.0, -0.05, 0.02, 0.0]

    # Prim 1 (MASK): decorative ribbon quad (joint 1)
    pos1 = [-0.14, 0.95, 0.12, 0.14, 0.95, 0.12, 0.14, 1.08, 0.12, -0.14, 1.08, 0.12]
    norm1 = [0.0, 0.0, 1.0] * 4
    uv1 = [0.0, 1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0]
    jnt1 = [1, 0, 0, 0] * 4
    wgt1 = [1.0, 0.0, 0.0, 0.0] * 4
    idx1 = [0, 1, 2, 0, 2, 3]

    # Prim 2 (BLEND): translucent veil/glass accent (alpha=0.5, joint 2)
    pos2 = [-0.16, 1.32, 0.14, 0.16, 1.32, 0.14, 0.16, 1.46, 0.14, -0.16, 1.46, 0.14]
    norm2 = [0.0, 0.0, 1.0] * 4
    uv2 = [0.0, 1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0]
    jnt2 = [2, 0, 0, 0] * 4
    wgt2 = [1.0, 0.0, 0.0, 0.0] * 4
    idx2 = [0, 1, 2, 0, 2, 3]

    # 8 joints: hips(0), chest(1), head(2), armL(3), twistL(4), bustL(5), bustR(6), aimHelper(7)
    j_origins = [
        (0.0, 0.70, 0.0),
        (0.0, 0.95, 0.0),
        (0.0, 1.35, 0.0),
        (-0.26, 1.12, 0.0),
        (-0.34, 1.12, 0.0),
        (-0.08, 1.04, 0.06),
        (0.08, 1.04, 0.06),
        (0.26, 1.12, 0.0),
    ]
    ibms = array.array("f")
    for jx, jy, jz in j_origins:
        ibms.extend([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -jx, -jy, -jz, 1])

    blobs = [
        array.array("f", pos0).tobytes(),        # 0
        array.array("f", norm0).tobytes(),       # 1
        array.array("f", uv0).tobytes(),         # 2
        array.array("H", jnt0).tobytes(),        # 3
        array.array("f", wgt0).tobytes(),        # 4
        array.array("I", idx0).tobytes(),        # 5
        array.array("f", morph_aa).tobytes(),    # 6
        array.array("f", morph_happy).tobytes(), # 7
        array.array("f", pos1).tobytes(),        # 8
        array.array("f", norm1).tobytes(),       # 9
        array.array("f", uv1).tobytes(),         # 10
        array.array("H", jnt1).tobytes(),        # 11
        array.array("f", wgt1).tobytes(),        # 12
        array.array("I", idx1).tobytes(),        # 13
        array.array("f", pos2).tobytes(),        # 14
        array.array("f", norm2).tobytes(),       # 15
        array.array("f", uv2).tobytes(),         # 16
        array.array("H", jnt2).tobytes(),        # 17
        array.array("f", wgt2).tobytes(),        # 18
        array.array("I", idx2).tobytes(),        # 19
        ibms.tobytes(),                          # 20
    ]
    bvs = []
    parts = []
    off = 0
    for b in blobs:
        pad = (-len(b)) % 4
        bvs.append({"buffer": 0, "byteOffset": off, "byteLength": len(b)})
        parts.append(b + b"\x00" * pad)
        off += len(b) + pad
    bin_bytes = b"".join(parts)

    accessors = [
        {"bufferView": 0, "componentType": 5126, "count": 8, "type": "VEC3", "min": [-0.28, 0.55, 0.08], "max": [0.28, 1.62, 0.10]},
        {"bufferView": 1, "componentType": 5126, "count": 8, "type": "VEC3"},
        {"bufferView": 2, "componentType": 5126, "count": 8, "type": "VEC2"},
        {"bufferView": 3, "componentType": 5123, "count": 8, "type": "VEC4"},
        {"bufferView": 4, "componentType": 5126, "count": 8, "type": "VEC4"},
        {"bufferView": 5, "componentType": 5125, "count": 12, "type": "SCALAR"},
        {"bufferView": 6, "componentType": 5126, "count": 8, "type": "VEC3"},
        {"bufferView": 7, "componentType": 5126, "count": 8, "type": "VEC3"},
        {"bufferView": 8, "componentType": 5126, "count": 4, "type": "VEC3", "min": [-0.14, 0.95, 0.12], "max": [0.14, 1.08, 0.12]},
        {"bufferView": 9, "componentType": 5126, "count": 4, "type": "VEC3"},
        {"bufferView": 10, "componentType": 5126, "count": 4, "type": "VEC2"},
        {"bufferView": 11, "componentType": 5123, "count": 4, "type": "VEC4"},
        {"bufferView": 12, "componentType": 5126, "count": 4, "type": "VEC4"},
        {"bufferView": 13, "componentType": 5125, "count": 6, "type": "SCALAR"},
        {"bufferView": 14, "componentType": 5126, "count": 4, "type": "VEC3", "min": [-0.16, 1.32, 0.14], "max": [0.16, 1.46, 0.14]},
        {"bufferView": 15, "componentType": 5126, "count": 4, "type": "VEC3"},
        {"bufferView": 16, "componentType": 5126, "count": 4, "type": "VEC2"},
        {"bufferView": 17, "componentType": 5123, "count": 4, "type": "VEC4"},
        {"bufferView": 18, "componentType": 5126, "count": 4, "type": "VEC4"},
        {"bufferView": 19, "componentType": 5125, "count": 6, "type": "SCALAR"},
        {"bufferView": 20, "componentType": 5126, "count": 8, "type": "MAT4"},
    ]

    gltf = {
        "asset": {"version": "2.0", "generator": "reverie-suite22-synth"},
        "scene": 0,
        "scenes": [{"nodes": [0, 10]}],
        "nodes": [
            {"name": "Hips", "translation": [0.0, 0.70, 0.0], "children": [1]},
            {"name": "Chest", "translation": [0.0, 0.25, 0.0], "children": [2, 3, 5, 6, 7]},
            {"name": "Head", "translation": [0.0, 0.40, 0.0]},
            {"name": "LeftUpperArm", "translation": [-0.26, 0.17, 0.0], "children": [4]},
            {
                "name": "LeftTwist",
                "translation": [-0.08, 0.0, 0.0],
                "extensions": {
                    "VRMC_node_constraint": {
                        "specVersion": "1.0",
                        "constraint": {"roll": {"source": 3, "rollAxis": "X", "weight": 0.5}},
                    }
                },
            },
            {"name": "Bust_L", "translation": [-0.08, 0.09, 0.06], "children": [8]},
            {"name": "Bust_R", "translation": [0.08, 0.09, 0.06], "children": [9]},
            {
                "name": "RightShoulderFollow",
                "translation": [0.26, 0.17, 0.0],
                "extensions": {
                    "VRMC_node_constraint": {
                        "specVersion": "1.0",
                        "constraint": {"rotation": {"source": 2, "weight": 0.3}},
                    }
                },
            },
            {"name": "Bust_L_end", "translation": [0.0, 0.0, 0.05]},
            {"name": "Bust_R_end", "translation": [0.0, 0.0, 0.05]},
            {"name": "AvatarMesh", "mesh": 0, "skin": 0},
        ],
        "skins": [{"joints": [0, 1, 2, 3, 4, 5, 6, 7], "inverseBindMatrices": 20}],
        "materials": [
            {
                "name": "MToonOpaque",
                "pbrMetallicRoughness": {"baseColorFactor": [0.92, 0.84, 0.80, 1.0]},
                "alphaMode": "OPAQUE",
                "extensions": {
                    "VRMC_materials_mtoon": {
                        "shadeColorFactor": [0.72, 0.62, 0.68],
                        "shadingToonyFactor": 0.8,
                        "shadingShiftFactor": -0.05,
                        "parametricRimColorFactor": [0.25, 0.35, 0.65],
                    }
                },
            },
            {
                "name": "MToonMask",
                "pbrMetallicRoughness": {"baseColorFactor": [0.25, 0.55, 0.92, 0.95]},
                "alphaMode": "MASK",
                "alphaCutoff": 0.5,
                "doubleSided": True,
            },
            {
                "name": "MToonBlend",
                "pbrMetallicRoughness": {"baseColorFactor": [0.65, 0.85, 1.0, 0.5]},
                "alphaMode": "BLEND",
                "doubleSided": True,
            },
        ],
        "meshes": [
            {
                "name": "SynthBody",
                "primitives": [
                    {
                        "attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2, "JOINTS_0": 3, "WEIGHTS_0": 4},
                        "indices": 5,
                        "material": 0,
                        "targets": [{"POSITION": 6}, {"POSITION": 7}],
                    },
                    {
                        "attributes": {"POSITION": 8, "NORMAL": 9, "TEXCOORD_0": 10, "JOINTS_0": 11, "WEIGHTS_0": 12},
                        "indices": 13,
                        "material": 1,
                    },
                    {
                        "attributes": {"POSITION": 14, "NORMAL": 15, "TEXCOORD_0": 16, "JOINTS_0": 17, "WEIGHTS_0": 18},
                        "indices": 19,
                        "material": 2,
                    },
                ],
            }
        ],
        "buffers": [{"byteLength": len(bin_bytes)}],
        "bufferViews": bvs,
        "accessors": accessors,
        "extensionsUsed": ["VRMC_vrm", "VRMC_materials_mtoon", "VRMC_node_constraint"],
        "extensions": {
            "VRMC_vrm": {
                "specVersion": "1.0",
                "humanoid": {
                    "humanBones": {
                        "hips": {"node": 0},
                        "chest": {"node": 1},
                        "head": {"node": 2},
                        "leftUpperArm": {"node": 3},
                    }
                },
                "expressions": {
                    "preset": {
                        "aa": {"morphTargetBinds": [{"node": 10, "index": 0, "weight": 1.0}]},
                        "happy": {"morphTargetBinds": [{"node": 10, "index": 1, "weight": 1.0}]},
                    }
                },
            }
        },
    }
    j_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    j_chunk = j_bytes + b" " * ((-len(j_bytes)) % 4)
    tot = 12 + 8 + len(j_chunk) + 8 + len(bin_bytes)
    return (
        struct.pack("<3I", GLB_MAGIC, 2, tot)
        + struct.pack("<2I", len(j_chunk), CHUNK_JSON)
        + j_chunk
        + struct.pack("<2I", len(bin_bytes), CHUNK_BIN)
        + bin_bytes
    )


def _pixel_diff_count(a: bytes, b: bytes) -> int:
    diff = 0
    for i in range(0, len(a), 4):
        if (
            abs(a[i] - b[i]) > 2
            or abs(a[i + 1] - b[i + 1]) > 2
            or abs(a[i + 2] - b[i + 2]) > 2
            or abs(a[i + 3] - b[i + 3]) > 2
        ):
            diff += 1
    return diff


def check_1_d3d11_hlsl_offscreen_transparent_pixels() -> None:
    """Check 1: D3D11 + HLSL vs_5_0/ps_5_0 offscreen Premultiplied Alpha, morph & embodied yaw."""
    w, h = 240, 320
    synth_glb = _build_synthetic_full_vrm1_glb()
    r = Vrm3DRenderer(w, h, offscreen_test_mode=True, prefer_warp=True, vrm_bytes=synth_glb)
    try:
        assert r.scene is not None
        assert len(r.scene.constraints) == 2
        assert r.controller.bust.active is True

        # Neutral render
        r.controller.set_emotion("neutral")
        r.controller.set_embodied_state("idle_relax")
        r.controller.set_lip_sync("n", 0.0)
        bgra_base = r.render_frame_to_bgra(0.016, global_opacity=0.96)
        assert len(bgra_base) == w * h * 4

        # 4 corners must be pure transparent (0, 0, 0, 0)
        corners = [
            0,
            (w - 1) * 4,
            ((h - 1) * w) * 4,
            ((h - 1) * w + (w - 1)) * 4,
        ]
        for off in corners:
            assert tuple(bgra_base[off : off + 4]) == (0, 0, 0, 0), f"Non-transparent corner: {list(bgra_base[off:off+4])}"

        # Center region must contain valid Premultiplied Alpha pixels (B<=A, G<=A, R<=A, A>0)
        valid_premul_px = 0
        for y in range(h // 6, h - h // 6):
            row_off = y * w * 4
            for x in range(w // 6, w - w // 6):
                o = row_off + x * 4
                b, g, red, a = bgra_base[o], bgra_base[o + 1], bgra_base[o + 2], bgra_base[o + 3]
                if a > 0:
                    assert b <= a + 1 and g <= a + 1 and red <= a + 1, f"Non-premultiplied pixel {(b, g, red, a)}"
                    valid_premul_px += 1
        assert valid_premul_px > 1000, f"Too few rendered character pixels: {valid_premul_px}"

        # Lip-sync `aa` morph must visibly change pixels
        r.controller.set_lip_sync("aa", 0.95)
        bgra_aa = r.render_frame_to_bgra(0.016, global_opacity=0.96)
        diff_aa = _pixel_diff_count(bgra_base, bgra_aa)
        assert diff_aa > 50, f"aa morph did not visibly affect pixels (diff={diff_aa})"

        # Embodied `searching` yaw rotation must visibly change pixels
        r.controller.set_lip_sync("n", 0.0)
        r.controller.set_embodied_state("searching")
        r.controller._t = 0.65
        bgra_yaw = r.render_frame_to_bgra(0.05, global_opacity=0.96)
        diff_yaw = _pixel_diff_count(bgra_base, bgra_yaw)
        assert diff_yaw > 50, f"embodied_state='searching' yaw did not affect pixels (diff={diff_yaw})"

        # Pure-Python zlib PNG encoder produces valid PNG header
        png_data = encode_bgra_to_png(w, h, bgra_base, unpremultiply=True)
        assert png_data.startswith(b"\x89PNG\r\n\x1a\n") and len(png_data) > 200
    finally:
        r.close()

    # Built-in procedural 3D fallback model (zero external assets)
    rp = Vrm3DRenderer(w, h, offscreen_test_mode=True, prefer_warp=True, vrm_path=None)
    try:
        assert rp.scene is not None and rp.scene.is_procedural_fallback is True
        bgra_p = rp.render_frame_to_bgra(0.016, global_opacity=1.0)
        assert tuple(bgra_p[0:4]) == (0, 0, 0, 0)
        nz = sum(1 for i in range(3, len(bgra_p), 4) if bgra_p[i] > 0)
        assert nz > 2000, f"Procedural fallback drew too few pixels: {nz}"
    finally:
        rp.close()

    print(f"[PASS] Check 1: D3D11 HLSL offscreen Premultiplied Alpha (px={valid_premul_px}, aa_diff={diff_aa}, yaw_diff={diff_yaw})")


def check_2_dcomp_hidden_hwnd_lock_zero_leaks_and_ram() -> None:
    """Check 2: DirectComposition hidden HWND, WS_EX_NOREDIRECTIONBITMAP|WS_EX_TRANSPARENT, 0 leaks, < 75 MB."""
    # One-time DLL warmup before leak delta baseline
    w0 = Win32Vrm3DOverlay(
        initial_config=OverlayConfig(enabled=True, locked=True, backend="3d_vrm"),
        enable_sse=False,
        acquire_mutex=False,
        hidden_test_mode=True,
        prefer_warp=True,
    )
    assert w0.initialize()
    w0.close()
    gc.collect()

    gdi0, usr0 = get_gui_handle_counts()
    max_close_ms = 0.0
    for _ in range(3):
        ov = Win32Vrm3DOverlay(
            initial_config=OverlayConfig(enabled=True, locked=True, backend="3d_vrm"),
            enable_sse=False,
            acquire_mutex=False,
            hidden_test_mode=True,
            prefer_warp=True,
        )
        assert ov.initialize()
        ex_locked = ov.get_exstyle()
        assert (ex_locked & WS_EX_NOREDIRECTIONBITMAP) != 0, f"Missing WS_EX_NOREDIRECTIONBITMAP: 0x{ex_locked:X}"
        assert (ex_locked & WS_EX_TRANSPARENT) != 0, f"Missing WS_EX_TRANSPARENT when locked: 0x{ex_locked:X}"

        ov.set_locked(False, persist=False)
        ex_unlocked = ov.get_exstyle()
        assert (ex_unlocked & WS_EX_TRANSPARENT) == 0, f"WS_EX_TRANSPARENT still set after unlock: 0x{ex_unlocked:X}"

        assert ov.renderer is not None
        ov.renderer.render_frame(0.016, global_opacity=0.96, present=True)
        close_ms = ov.close()
        max_close_ms = max(max_close_ms, close_ms)
        assert close_ms < 100.0, f"Overlay 3D close exceeded 100 ms: {close_ms:.2f} ms"

    gc.collect()
    gdi1, usr1 = get_gui_handle_counts()
    assert (gdi1 - gdi0) == 0, f"GDI handle leak detected: delta={gdi1 - gdi0}"
    assert (usr1 - usr0) == 0, f"USER handle leak detected: delta={usr1 - usr0}"

    # Verify fresh CLI `--offscreen-test` RAM < 75 MB & 0 leaks
    out = subprocess.check_output(
        [sys.executable, "-m", "reverie.overlay_3d", "--offscreen-test"],
        cwd=str(REPO_ROOT),
        text=True,
        encoding="utf-8",
        timeout=30.0,
    ).strip()
    summary = json.loads(out.splitlines()[-1])
    assert summary["status"] == "ok", f"CLI offscreen-test failed: {summary}"
    assert summary["corner_bgra"] == [0, 0, 0, 0]
    assert summary["non_zero_alpha_pixels"] > 1000
    assert summary["delta_gdi"] == 0 and summary["delta_user"] == 0
    assert summary["close_ms"] < 100.0
    assert summary["ram_mb"] < 75.0, f"RAM budget exceeded: {summary['ram_mb']} MB"

    priv_mb = psutil.Process(os.getpid()).memory_info().private / (1024.0 * 1024.0)
    assert priv_mb < 75.0, f"In-process Private RAM exceeded 75 MB: {priv_mb:.2f} MB"
    print(f"[PASS] Check 2: DComp hidden HWND 3-cycle (max_close={max_close_ms:.2f}ms, dGDI=0, dUSER=0, priv={priv_mb:.1f}MB, cli_ram={summary['ram_mb']:.1f}MB)")


class _FakeProc:
    def __init__(self, pid: int = 99999) -> None:
        self.pid = pid
        self.terminated = False

    def poll(self) -> int | None:
        return 0 if self.terminated else None

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        self.terminated = True
        return 0


def check_3_daemon_switching_game_fallback_bat_and_hygiene() -> None:
    """Check 3: Daemon 2.5D<->3D toggle, IMMERSIVE_LOCK fallback, ASCII bat, UI limits & OSS readiness."""
    # Default backend must remain "25d"
    assert OverlayConfig().backend == "25d"
    assert reverie.__version__ == "0.13.0"

    tmp = Path(tempfile.mkdtemp(prefix="reverie_s22_c3_"))
    sse: _SseWaiter | None = None
    try:
        cfg = ReverieConfig(
            host="127.0.0.1",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_port()}",
            runtime_dir=tmp / "runtime",
        )
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            sse = _SseWaiter(f"{daemon.base_url}/v1/events/stream?replay=0")
            sse.start()

            # Initial status defaults to 25d
            c0, st0 = _http_json(daemon.base_url, "/v1/overlay/status")
            assert c0 == 200 and st0["backend"] == "25d" and st0["active_backend"] == "25d"
            assert st0["config"]["backend"] == "25d"

            # Attach mock running process and switch 25d -> 3d_vrm via /v1/overlay/config
            fake_proc = _FakeProc(pid=42424)
            daemon._overlay_proc = fake_proc
            c1, st1 = _http_json(
                daemon.base_url,
                "/v1/overlay/config",
                method="POST",
                payload={"backend": "3d_vrm", "spawn_process": False},
            )
            assert c1 == 200 and st1["backend"] == "3d_vrm" and st1["active_backend"] == "3d_vrm"
            assert fake_proc.terminated is True, "Old overlay process was not terminated on backend switch"
            ev1 = sse.wait_for("overlay_state_updated", timeout=5.0)
            assert ev1.get("backend") == "3d_vrm"
            assert load_overlay_config(tmp / "runtime").backend == "3d_vrm"

            # IMMERSIVE_LOCK auto-fallback 3D -> 2.5D and restore on MICRO_PAUSE
            fake_3d = _FakeProc(pid=43434)
            daemon._overlay_proc = fake_3d
            st_game = daemon.sync_overlay_game_power_save(focus_state=IMMERSIVE_LOCK, spawn_process=False)
            assert st_game["game_downgraded"] is True
            assert st_game["backend"] == "3d_vrm"
            assert st_game["active_backend"] == "25d"
            assert fake_3d.terminated is True, "3D overlay was not stopped during IMMERSIVE_LOCK"
            ev_g = sse.wait_for("overlay_state_updated", timeout=5.0)
            assert ev_g.get("game_downgraded") is True and ev_g.get("active_backend") == "25d"

            st_rest = daemon.sync_overlay_game_power_save(focus_state=MICRO_PAUSE, spawn_process=False)
            assert st_rest["game_downgraded"] is False
            assert st_rest["active_backend"] == "3d_vrm"
            ev_r = sse.wait_for("overlay_state_updated", timeout=5.0)
            assert ev_r.get("game_downgraded") is False and ev_r.get("active_backend") == "3d_vrm"

            # Conversational /v1/chat 2.5D <-> 3D overlay backend switching
            for text, expected_bk in (
                ("2.5Dオーバーレイに戻して", "25d"),
                ("3Dオーバーレイに切り替えて", "3d_vrm"),
                ("2Dマスコットに戻して", "25d"),
                ("switch overlay to 3D", "3d_vrm"),
                ("switch overlay to 2.5D", "25d"),
            ):
                cc, rc = _http_json(
                    daemon.base_url,
                    "/v1/chat",
                    method="POST",
                    payload={"text": text, "spawn_overlay": False},
                )
                assert cc == 200 and rc["route"] == "avatar_overlay_manage"
                assert rc["overlay_status"]["backend"] == expected_bk, f"Chat {text!r} -> {rc['overlay_status']}"

            # Verify HUD /hud contains 2.5D / 3D VRM switcher within < 62 KB & 0 external URLs
            with _NO_PROXY.open(f"{daemon.base_url}/hud", timeout=5.0) as resp:
                hud_bytes = resp.read()
            assert len(hud_bytes) < 62 * 1024, f"ui_hud.html exceeds 62 KB: {len(hud_bytes)}"
            hud_text = hud_bytes.decode("utf-8")
            assert 'data-ovbk="25d"' in hud_text and 'data-ovbk="3d_vrm"' in hud_text
            assert not re.search(r"https?://", hud_text, re.IGNORECASE)
    finally:
        if sse is not None:
            sse.close()
        _rmtree_force(tmp)

    # Size invariants on vrm_webgl_lite.js (<= 36 KB) and ui_avatar.html (< 68 KB)
    assert (REPO_ROOT / "src/reverie/server/vrm_webgl_lite.js").stat().st_size <= 36864
    assert (REPO_ROOT / "src/reverie/server/ui_avatar.html").stat().st_size < 69632

    # OPEN-REVERIE-OVERLAY-3D.bat pure ASCII + CRLF
    bat3d = REPO_ROOT / "OPEN-REVERIE-OVERLAY-3D.bat"
    assert bat3d.is_file(), "OPEN-REVERIE-OVERLAY-3D.bat missing"
    raw_bat = bat3d.read_bytes()
    raw_bat.decode("ascii")
    assert b"\r\n" in raw_bat and b"\n" not in raw_bat.replace(b"\r\n", b"")

    # Bilingual i18n parity & Native GUI widget verification
    assert set(STRINGS["ja"]) == set(STRINGS["en"])
    tmp_gui = Path(tempfile.mkdtemp(prefix="reverie_s22_gui_"))
    app: ReverieNativePartnerApp | None = None
    try:
        app = ReverieNativePartnerApp(
            host="127.0.0.1",
            port=1,
            runtime_dir=tmp_gui / "runtime",
            withdraw=True,
            enable_sse_listener=False,
            initial_lang="ja",
        )
        assert hasattr(app, "cmb_overlay_backend") and hasattr(app, "var_overlay_backend")
    finally:
        if app is not None:
            app.close()
        _rmtree_force(tmp_gui)

    # Zero Simplified-CN leaks in new overlay_3d package
    for pyf in (REPO_ROOT / "src/reverie/overlay_3d").glob("*.py"):
        txt = pyf.read_text(encoding="utf-8")
        for ch in _FORBIDDEN_CN_CHARS:
            assert ch not in txt, f"Simplified-CN char {ch!r} leaked in {pyf.name}"

    print("[PASS] Check 3: Daemon 2.5D<->3D switch, IMMERSIVE_LOCK auto-fallback, ASCII bat, GUI/HUD & version 0.13.0")


def main() -> int:
    check_1_d3d11_hlsl_offscreen_transparent_pixels()
    check_2_dcomp_hidden_hwnd_lock_zero_leaks_and_ram()
    check_3_daemon_switching_game_fallback_bat_and_hygiene()
    print("[PASS] test_phase13_step3d1_d3d11_dcomp_vrm_overlay.py (3/3 checks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
