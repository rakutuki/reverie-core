"""Zero-GC Pose, 2-Pass VRMC_node_constraint, NatuPy Bust Physics & :18090 SSE Sync.

Mirrors `vrm_webgl_lite.js` (v0.9.1–v0.12.0) and `natupy_lite.js` (fa992f6) in pure Python
using pre-allocated scratch buffers so per-frame CPU pose evaluation stays `< 0.4 ms`
with zero per-frame vertex loops.
"""

from __future__ import annotations

import json
import math
import struct
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from reverie.avatar.lipsync_synth import synthesize_text_lipsync_50hz
from reverie.overlay_3d.hlsl_mtoon import MAX_ACTIVE_MORPHS, m4_mul_cm
from reverie.overlay_3d.vrm_loader import NodeData, VrmGpuScene

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_VMAP: dict[str, str] = {
    "a": "aa", "aa": "aa",
    "i": "ih", "ih": "ih",
    "u": "ou", "ou": "ou",
    "e": "ee", "ee": "ee",
    "o": "oh", "oh": "oh",
}
_VOWELS = ("aa", "ih", "ou", "ee", "oh")
_BLINKS = ("blink", "blinkLeft", "blinkRight")

# Full 22-emotion mapping matching vrm_webgl_lite.js
_E_SR = ("serious", {"serious": 0.85}, {"angry": 0.25})
_E_JT = ("jitome", {"jitome": 0.85}, {"relaxed": 0.5})
_E_SP = ("sparkle", {"sparkle": 0.8, "happy": 0.55}, {"happy": 0.9})
EMO_MAP: dict[str, Any] = {
    "neutral": {},
    "warm": ("shy", {"happy": 0.35, "shy": 0.55}, {"happy": 0.45, "relaxed": 0.25}),
    "gentle": {"relaxed": 0.55, "happy": 0.2},
    "cheerful": ("sparkle", {"happy": 0.75, "sparkle": 0.65}, {"happy": 0.85}),
    "happy": {"happy": 0.85},
    "relaxed": {"relaxed": 0.7},
    "proud": ("smug", {"smug": 0.75, "happy": 0.25}, {"happy": 0.35, "relaxed": 0.3}),
    "curious": {"surprised": 0.45},
    "surprised": {"surprised": 0.8},
    "sleepy": {"relaxed": 0.4, "blink": 0.45},
    "worried": ("teary", {"sad": 0.45, "teary": 0.55}, {"sad": 0.55}),
    "sad": {"sad": 0.75},
    "angry": {"angry": 0.75},
    "shy": ("shy", {"shy": 0.85, "happy": 0.2}, {"happy": 0.35, "relaxed": 0.3}),
    "serious": _E_SR,
    "focused": _E_SR,
    "jitome": _E_JT,
    "teasing": _E_JT,
    "sparkle": _E_SP,
    "excited": _E_SP,
    "smug": ("smug", {"smug": 0.8, "happy": 0.2}, {"happy": 0.35, "relaxed": 0.3}),
    "teary": ("teary", {"teary": 0.8, "sad": 0.35}, {"sad": 0.7}),
}

_AXES: dict[str, tuple[float, float, float]] = {
    "X": (1.0, 0.0, 0.0),
    "Y": (0.0, 1.0, 0.0),
    "Z": (0.0, 0.0, 1.0),
    "PositiveX": (1.0, 0.0, 0.0),
    "NegativeX": (-1.0, 0.0, 0.0),
    "PositiveY": (0.0, 1.0, 0.0),
    "NegativeY": (0.0, -1.0, 0.0),
    "PositiveZ": (0.0, 0.0, 1.0),
    "NegativeZ": (0.0, 0.0, -1.0),
}

EMBODIED_PILL_LABELS: dict[str, tuple[str, str]] = {
    "searching": ("調査中...", "Searching..."),
    "thinking": ("思考中...", "Thinking..."),
    "eureka": ("発見！", "Eureka!"),
    "listening": ("傾聴中...", "Listening..."),
    "consolidating": ("記憶整理中...", "Consolidating..."),
    "idle_wander": ("見守り中", "Observing"),
    "speaking": ("", ""),
    "idle_relax": ("", ""),
}

# Condition stiffness/damping presets calibrated to NatuPy physics profiles
_BUST_COND_PARAMS: dict[str, tuple[float, float, float]] = {
    # (omega_rad_s, damping_ratio, max_angle_rad)
    "none": (15.5, 0.28, 0.20),
    "bikini": (17.5, 0.34, 0.16),
    "bra": (20.0, 0.42, 0.12),
    "sports": (26.0, 0.62, 0.06),
}


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _q_mul(out: list[float], a: list[float], b: list[float]) -> None:
    ax, ay, az, aw = a[0], a[1], a[2], a[3]
    bx, by, bz, bw = b[0], b[1], b[2], b[3]
    out[0] = aw * bx + ax * bw + ay * bz - az * by
    out[1] = aw * by - ax * bz + ay * bw + az * bx
    out[2] = aw * bz + ax * by - ay * bx + az * bw
    out[3] = aw * bw - ax * bx - ay * by - az * bz


def _q_norm(out: list[float], q: list[float]) -> None:
    l = math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]) or 1.0
    out[0] = q[0] / l
    out[1] = q[1] / l
    out[2] = q[2] / l
    out[3] = q[3] / l


def _q_conj(out: list[float], q: list[float]) -> None:
    out[0] = -q[0]
    out[1] = -q[1]
    out[2] = -q[2]
    out[3] = q[3]


def _q_slerp(out: list[float], a: list[float], b: list[float], t: float) -> None:
    bx, by, bz, bw = b[0], b[1], b[2], b[3]
    d = a[0] * bx + a[1] * by + a[2] * bz + a[3] * bw
    if d < 0.0:
        d = -d
        bx, by, bz, bw = -bx, -by, -bz, -bw
    if d > 0.9995:
        out[0] = a[0] + t * (bx - a[0])
        out[1] = a[1] + t * (by - a[1])
        out[2] = a[2] + t * (bz - a[2])
        out[3] = a[3] + t * (bw - a[3])
        _q_norm(out, out)
        return
    th = math.acos(_clamp(d, -1.0, 1.0))
    s = math.sin(th)
    s0 = math.sin((1.0 - t) * th) / s
    s1 = math.sin(t * th) / s
    out[0] = s0 * a[0] + s1 * bx
    out[1] = s0 * a[1] + s1 * by
    out[2] = s0 * a[2] + s1 * bz
    out[3] = s0 * a[3] + s1 * bw


def _q_euler(out: list[float], rx: float, ry: float, rz: float) -> None:
    cx, sx = math.cos(rx * 0.5), math.sin(rx * 0.5)
    cy, sy = math.cos(ry * 0.5), math.sin(ry * 0.5)
    cz, sz = math.cos(rz * 0.5), math.sin(rz * 0.5)
    out[0] = sx * cy * cz + cx * sy * sz
    out[1] = cx * sy * cz - sx * cy * sz
    out[2] = cx * cy * sz + sx * sy * cz
    out[3] = cx * cy * cz - sx * sy * sz


def _q_axis(out: list[float], ax: float, ay: float, az: float, rad: float) -> None:
    l = math.sqrt(ax * ax + ay * ay + az * az)
    if l < 1e-6:
        out[0] = out[1] = out[2] = 0.0
        out[3] = 1.0
        return
    s = math.sin(rad * 0.5) / l
    out[0] = ax * s
    out[1] = ay * s
    out[2] = az * s
    out[3] = math.cos(rad * 0.5)


def _q_from_to(out: list[float], ax: float, ay: float, az: float, bx: float, by: float, bz: float) -> None:
    d = _clamp(ax * bx + ay * by + az * bz, -1.0, 1.0)
    if d > 0.99999:
        out[0] = out[1] = out[2] = 0.0
        out[3] = 1.0
        return
    if d < -0.99999:
        px, py, pz = 0.0, -az, ay
        if math.sqrt(px * px + py * py + pz * pz) < 1e-4:
            px, py, pz = -az, 0.0, ax
        _q_axis(out, px, py, pz, math.pi)
        return
    out[0] = ay * bz - az * by
    out[1] = az * bx - ax * bz
    out[2] = ax * by - ay * bx
    out[3] = 1.0 + d
    _q_norm(out, out)


def _v3_rot(out: list[float], vx: float, vy: float, vz: float, q: list[float]) -> None:
    qx, qy, qz, qw = q[0], q[1], q[2], q[3]
    tx = 2.0 * (qy * vz - qz * vy)
    ty = 2.0 * (qz * vx - qx * vz)
    tz = 2.0 * (qx * vy - qy * vx)
    out[0] = vx + qw * tx + (qy * tz - qz * ty)
    out[1] = vy + qw * ty + (qz * tx - qx * tz)
    out[2] = vz + qw * tz + (qx * ty - qy * tx)


def _m4_trs(out: list[float], t: list[float], q: list[float], s: list[float]) -> None:
    x, y, z, w = q[0], q[1], q[2], q[3]
    x2, y2, z2 = x + x, y + y, z + z
    xx, xy, xz = x * x2, x * y2, x * z2
    yy, yz, zz = y * y2, y * z2, z * z2
    wx, wy, wz = w * x2, w * y2, w * z2
    sx, sy, sz = s[0], s[1], s[2]
    out[0] = (1.0 - yy - zz) * sx
    out[1] = (xy + wz) * sx
    out[2] = (xz - wy) * sx
    out[3] = 0.0
    out[4] = (xy - wz) * sy
    out[5] = (1.0 - xx - zz) * sy
    out[6] = (yz + wx) * sy
    out[7] = 0.0
    out[8] = (xz + wy) * sz
    out[9] = (yz - wx) * sz
    out[10] = (1.0 - xx - yy) * sz
    out[11] = 0.0
    out[12] = t[0]
    out[13] = t[1]
    out[14] = t[2]
    out[15] = 1.0


# ---------------------------------------------------------------------------
# Zero-GC NatuPy-Compatible Bust Secondary Spring-Damper Physics
# ---------------------------------------------------------------------------
class ZeroGcBustPhysics:
    """Secondary spring-damper breast physics driven by thorax motion & NatuPy config."""

    def __init__(self) -> None:
        self.enabled: bool = True
        self.volume_ml: float = 400.0
        self.condition: str = "bra"
        self.softness: float = 1.0
        self.damping: float = 1.0

        self.node_l: NodeData | None = None
        self.node_r: NodeData | None = None
        self.end_l: NodeData | None = None
        self.end_r: NodeData | None = None
        self.thorax_idx: int = -1

        # Spring state (x=lateral, y=vertical, z=forward) for L and R
        self._pos_l = [0.0, 0.0, 0.0]
        self._vel_l = [0.0, 0.0, 0.0]
        self._pos_r = [0.0, 0.0, 0.0]
        self._vel_r = [0.0, 0.0, 0.0]

        self._prev_th_pos = [0.0, 0.0, 0.0]
        self._prev_th_vel = [0.0, 0.0, 0.0]
        self._has_prev = False
        self._imp = [0.0, 0.0, 0.0]
        self._q_tmp = [0.0, 0.0, 0.0, 1.0]

    def bind_scene(self, scene: VrmGpuScene) -> bool:
        self.node_l = self.node_r = self.end_l = self.end_r = None
        self.thorax_idx = scene.humanoid.get("upperChest", scene.humanoid.get("chest", -1))
        for nd in scene.nodes:
            nm = nd.name.lower()
            if nm in ("bust_l", "j_sec_l_bust1", "breast_l", "chest_l"):
                self.node_l = nd
            elif nm in ("bust_r", "j_sec_r_bust1", "breast_r", "chest_r"):
                self.node_r = nd
            elif nm in ("bust_l_end", "j_sec_l_bust2"):
                self.end_l = nd
            elif nm in ("bust_r_end", "j_sec_r_bust2"):
                self.end_r = nd
        self.reset()
        return self.active

    @property
    def active(self) -> bool:
        return bool(self.enabled and (self.node_l is not None or self.node_r is not None))

    def configure(self, cfg: dict[str, Any] | None, *, outfit: str = "") -> None:
        if not isinstance(cfg, dict):
            return
        if "enabled" in cfg:
            self.enabled = bool(cfg["enabled"])
        if "volume" in cfg and isinstance(cfg["volume"], (int, float)):
            self.volume_ml = _clamp(float(cfg["volume"]), 100.0, 985.0)
        if "softness" in cfg and isinstance(cfg["softness"], (int, float)):
            self.softness = _clamp(float(cfg["softness"]), 0.3, 2.5)
        if "damping" in cfg and isinstance(cfg["damping"], (int, float)):
            self.damping = _clamp(float(cfg["damping"]), 0.3, 2.5)
        cond = str(cfg.get("condition") or "auto").lower()
        if cond == "auto":
            ol = str(outfit or "").lower()
            if "swim" in ol or "bikini" in ol:
                cond = "bikini"
            elif "sport" in ol or "gym" in ol:
                cond = "sports"
            elif "base" in ol or "none" in ol:
                cond = "none"
            else:
                cond = "bra"
        if cond in _BUST_COND_PARAMS:
            self.condition = cond

    def add_impulse(self, ax: float, ay: float, az: float) -> None:
        self._imp[0] += float(ax)
        self._imp[1] += float(ay)
        self._imp[2] += float(az)

    def reset(self) -> None:
        for i in range(3):
            self._pos_l[i] = self._vel_l[i] = 0.0
            self._pos_r[i] = self._vel_r[i] = 0.0
            self._prev_th_pos[i] = self._prev_th_vel[i] = self._imp[i] = 0.0
        self._has_prev = False

    def step(self, dt: float, scene: VrmGpuScene, update_node_fn: Callable[[NodeData], None]) -> None:
        if not self.active or self.thorax_idx < 0 or self.thorax_idx >= len(scene.nodes):
            return
        th = scene.nodes[self.thorax_idx]
        tx, ty, tz = th.w[12], th.w[13], th.w[14]
        sdt = _clamp(dt, 0.001, 0.05)

        if not self._has_prev:
            self._prev_th_pos[0], self._prev_th_pos[1], self._prev_th_pos[2] = tx, ty, tz
            self._prev_th_vel[0] = self._prev_th_vel[1] = self._prev_th_vel[2] = 0.0
            self._has_prev = True
            return

        vx = (tx - self._prev_th_pos[0]) / sdt
        vy = (ty - self._prev_th_pos[1]) / sdt
        vz = (tz - self._prev_th_pos[2]) / sdt
        ax = _clamp((vx - self._prev_th_vel[0]) / sdt, -25.0, 25.0) + self._imp[0]
        ay = _clamp((vy - self._prev_th_vel[1]) / sdt, -25.0, 25.0) + self._imp[1]
        az = _clamp((vz - self._prev_th_vel[2]) / sdt, -25.0, 25.0) + self._imp[2]
        self._imp[0] = self._imp[1] = self._imp[2] = 0.0
        self._prev_th_pos[0], self._prev_th_pos[1], self._prev_th_pos[2] = tx, ty, tz
        self._prev_th_vel[0], self._prev_th_vel[1], self._prev_th_vel[2] = vx, vy, vz

        base_omega, base_zeta, max_ang = _BUST_COND_PARAMS.get(self.condition, _BUST_COND_PARAMS["bra"])
        vol_scale = math.sqrt(self.volume_ml / 400.0)
        omega = base_omega / max(0.35, math.sqrt(self.softness) * (0.75 + 0.25 * vol_scale))
        k_stiff = omega * omega
        c_damp = 2.0 * base_zeta * self.damping * omega
        gain = 0.018 * vol_scale * self.softness

        # 2 substeps for rock-solid explicit stability at 15-30 fps
        sub_dt = sdt * 0.5
        for _ in range(2):
            for side_sign, pos, vel in ((1.0, self._pos_l, self._vel_l), (-1.0, self._pos_r, self._vel_r)):
                fx = -ax * gain * (1.0 + 0.08 * side_sign) - k_stiff * pos[0] - c_damp * vel[0]
                fy = -ay * gain * 1.25 - k_stiff * pos[1] - c_damp * vel[1]
                fz = -az * gain * 0.65 - k_stiff * pos[2] - c_damp * vel[2]
                vel[0] += fx * sub_dt
                vel[1] += fy * sub_dt
                vel[2] += fz * sub_dt
                pos[0] = _clamp(pos[0] + vel[0] * sub_dt, -max_ang, max_ang)
                pos[1] = _clamp(pos[1] + vel[1] * sub_dt, -max_ang, max_ang)
                pos[2] = _clamp(pos[2] + vel[2] * sub_dt, -max_ang, max_ang)

        q = self._q_tmp
        if self.node_l is not None:
            _q_euler(q, self._pos_l[1], self._pos_l[0], -self._pos_l[0] * 0.45)
            _q_mul(self.node_l.cR, self.node_l.cR, q)
            update_node_fn(self.node_l)
            if self.end_l is not None:
                update_node_fn(self.end_l)
        if self.node_r is not None:
            _q_euler(q, self._pos_r[1], self._pos_r[0], -self._pos_r[0] * 0.45)
            _q_mul(self.node_r.cR, self.node_r.cR, q)
            update_node_fn(self.node_r)
            if self.end_r is not None:
                update_node_fn(self.end_r)


# ---------------------------------------------------------------------------
# Pose & Expression & SSE Controller
# ---------------------------------------------------------------------------
class PoseAndSseController:
    """Drives VRM skeleton, 2-pass constraints, expressions, 50Hz lip-sync, bust physics & SSE."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 18090,
        lang: str = "ja",
        on_overlay_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.host = str(host or "127.0.0.1")
        self.port = int(port)
        self.lang = "en" if str(lang or "ja").lower().startswith("en") else "ja"
        self._on_overlay_event = on_overlay_event

        self._lock = threading.RLock()
        self._scene: VrmGpuScene | None = None
        self._arm_pose: list[tuple[int, list[float]]] = []
        self.bust = ZeroGcBustPhysics()

        # Animation state
        self._t: float = 0.0
        self._emotion: str = "gentle"
        self._embodied_state: str = "idle_relax"
        self._embodied_detail: str = ""
        self._embodied_since: float = time.monotonic()

        self._gaze_x: float = 0.0
        self._gaze_y: float = 0.0
        self._cur_gx: float = 0.0
        self._cur_gy: float = 0.0
        self._look_mul: float = 1.0

        self._blink_l: float = 0.0
        self._blink_r: float = 0.0
        self._auto_blink_next: float = 2.6
        self._auto_blink_phase: float = -1.0

        self._lip_vowel: str = "n"
        self._lip_open: float = 0.0
        self._lip_frames: list[tuple[str, float]] = []
        self._lip_start_mono: float = 0.0
        self._lip_hz: float = 50.0

        self._speech_text: str = ""
        self._speech_expire_mono: float = 0.0
        self._expr_cur: dict[str, float] = {}

        # Pre-allocated scratch buffers (Zero-GC per frame)
        self._q1 = [0.0, 0.0, 0.0, 1.0]
        self._q2 = [0.0, 0.0, 0.0, 1.0]
        self._q3 = [0.0, 0.0, 0.0, 1.0]
        self._v1 = [0.0, 0.0, 0.0]
        self._v2 = [0.0, 0.0, 0.0]
        self._m1 = [0.0] * 16

        # SSE background listener
        self._stop_event = threading.Event()
        self._sse_thread: threading.Thread | None = None
        self._sse_resp: Any = None
        self._vrm_reload_requested = False

    def bind_scene(self, scene: VrmGpuScene) -> None:
        with self._lock:
            self._scene = scene
            self._arm_pose.clear()
            self._expr_cur.clear()
            self._update_worlds(scene)
            self._calc_arms(scene)
            self.bust.bind_scene(scene)
            self._update_xforms(scene, apply_pose=True, dt=0.016)

    def _calc_arms(self, scene: VrmGpuScene) -> None:
        """Compute natural A-pose upper arm lowering quaternions (exact _calcArms math)."""
        for u_key, l_key in (("leftUpperArm", "leftLowerArm"), ("rightUpperArm", "rightLowerArm")):
            ui = scene.humanoid.get(u_key)
            li = scene.humanoid.get(l_key)
            if ui is None or li is None:
                continue
            if not (0 <= ui < len(scene.nodes) and 0 <= li < len(scene.nodes)):
                continue
            u_nd, l_nd = scene.nodes[ui], scene.nodes[li]
            dx = l_nd.w[12] - u_nd.w[12]
            dy = l_nd.w[13] - u_nd.w[13]
            dz = l_nd.w[14] - u_nd.w[14]
            ln = math.sqrt(dx * dx + dy * dy + dz * dz)
            if ln < 1e-4 or (dy / ln) < -0.5:
                continue
            ax = dz / ln
            az = -dx / ln
            al = math.sqrt(ax * ax + az * az)
            if al < 1e-4:
                continue
            p_r = scene.nodes[u_nd.parent].wR if u_nd.parent >= 0 else [0.0, 0.0, 0.0, 1.0]
            q_inv = [0.0, 0.0, 0.0, 1.0]
            _q_conj(q_inv, p_r)
            la = [0.0, 0.0, 0.0]
            _v3_rot(la, ax / al, 0.0, az / al, q_inv)
            q_arm = [0.0, 0.0, 0.0, 1.0]
            _q_axis(q_arm, la[0], la[1], la[2], 0.92)
            self._arm_pose.append((ui, q_arm))

    # -----------------------------------------------------------------------
    # Public State Setters (Thread-Safe)
    # -----------------------------------------------------------------------
    def set_emotion(self, name: str) -> None:
        with self._lock:
            self._emotion = str(name or "neutral").strip().lower() or "neutral"

    def set_embodied_state(self, state: str, detail: str = "") -> None:
        st = str(state or "idle_relax").strip().lower() or "idle_relax"
        with self._lock:
            if st != self._embodied_state:
                self._embodied_state = st
                self._embodied_since = time.monotonic()
                if st == "eureka":
                    self.bust.add_impulse(0.0, 6.5, 0.0)
            self._embodied_detail = str(detail or "")

    def set_gaze(self, gx: float, gy: float) -> None:
        with self._lock:
            self._gaze_x = _clamp(float(gx), -1.0, 1.0)
            self._gaze_y = _clamp(float(gy), -1.0, 1.0)

    def set_lip_sync(self, vowel: str, openness: float) -> None:
        with self._lock:
            self._lip_vowel = str(vowel or "n").strip().lower() or "n"
            self._lip_open = _clamp(float(openness), 0.0, 1.0)
            self._lip_frames.clear()

    def set_blink(self, left: float, right: float | None = None) -> None:
        with self._lock:
            self._blink_l = _clamp(float(left), 0.0, 1.0)
            self._blink_r = self._blink_l if right is None else _clamp(float(right), 0.0, 1.0)

    def set_speech_bubble(self, text: str, duration_sec: float = 6.5) -> None:
        with self._lock:
            self._speech_text = str(text or "").strip()
            self._speech_expire_mono = time.monotonic() + max(1.0, float(duration_sec)) if self._speech_text else 0.0

    def queue_lipsync_from_audio_meta(self, audio_meta: dict[str, Any] | None, fallback_text: str = "") -> None:
        rms: list[float] = []
        peaks: list[dict[str, Any]] = []
        if isinstance(audio_meta, dict):
            if isinstance(audio_meta.get("rms_envelope_50hz"), list):
                rms = [float(v) for v in audio_meta["rms_envelope_50hz"] if isinstance(v, (int, float))]
            if isinstance(audio_meta.get("viseme_peaks"), list):
                peaks = [p for p in audio_meta["viseme_peaks"] if isinstance(p, dict)]
        if not rms and fallback_text:
            synth = synthesize_text_lipsync_50hz(fallback_text)
            rms = [float(v) for v in synth.get("rms_envelope_50hz", [])]
            peaks = [p for p in synth.get("viseme_peaks", []) if isinstance(p, dict)]
        if not rms:
            return

        # Expand 50 Hz frames [(vowel, openness), ...]
        frames: list[tuple[str, float]] = []
        p_idx = 0
        cur_v = "aa"
        for i, amp in enumerate(rms):
            t_ms = i * 20.0
            while p_idx < len(peaks) and float(peaks[p_idx].get("t_ms", 0.0)) <= t_ms:
                raw_v = str(peaks[p_idx].get("viseme") or "aa").lower()
                cur_v = _VMAP.get(raw_v, "aa" if raw_v != "sil" else "n")
                p_idx += 1
            openness = _clamp(amp * 1.45, 0.0, 1.0)
            frames.append((cur_v if openness > 0.04 else "n", openness))

        with self._lock:
            self._lip_frames = frames
            self._lip_start_mono = time.monotonic()

    def stop_speech(self) -> None:
        with self._lock:
            self._lip_frames.clear()
            self._lip_vowel = "n"
            self._lip_open = 0.0

    def is_actively_animating(self) -> bool:
        """Returns True when 30 fps should be used (speaking, active embodied_state, etc.)."""
        with self._lock:
            if self._lip_frames or self._lip_open > 0.02:
                return True
            if self._embodied_state in ("searching", "thinking", "eureka", "listening", "speaking"):
                return True
            return False

    def get_hud_texts(self) -> tuple[str, str]:
        """Return `(speech_bubble_text, status_pill_text)` for 2D HUD quad."""
        now = time.monotonic()
        with self._lock:
            speech = self._speech_text if (self._speech_text and now < self._speech_expire_mono) else ""
            pair = EMBODIED_PILL_LABELS.get(self._embodied_state, ("", ""))
            pill = pair[1] if self.lang == "en" else pair[0]
            return speech, pill

    def consume_vrm_reload_flag(self) -> bool:
        with self._lock:
            flag = self._vrm_reload_requested
            self._vrm_reload_requested = False
            return flag

    # -----------------------------------------------------------------------
    # Per-Frame Zero-GC Update (< 0.4 ms)
    # -----------------------------------------------------------------------
    def step(self, dt: float) -> list[list[tuple[int, float]]]:
        """Advance pose, constraints, bust physics, expressions & skin buffers.

        Returns per-primitive list of active morph `(gpu_slot, weight)` tuples.
        """
        with self._lock:
            scene = self._scene
            if scene is None:
                return []
            sdt = _clamp(float(dt), 0.001, 0.1)
            self._t += sdt

            # 1) Advance 50 Hz lip-sync timeline if active
            if self._lip_frames:
                elapsed = max(0.0, time.monotonic() - self._lip_start_mono)
                fi = int(elapsed * self._lip_hz)
                if fi < len(self._lip_frames):
                    self._lip_vowel, self._lip_open = self._lip_frames[fi]
                else:
                    self._lip_frames.clear()
                    self._lip_vowel = "n"
                    self._lip_open = 0.0

            # 2) Auto-blink (when not manually blinking)
            bl_l, bl_r = self._blink_l, self._blink_r
            if self._auto_blink_phase >= 0.0:
                self._auto_blink_phase += sdt
                dur = 0.16
                if self._auto_blink_phase >= dur:
                    self._auto_blink_phase = -1.0
                    self._auto_blink_next = self._t + 2.8 + (math.sin(self._t * 1.7) * 0.9 + 0.9)
                else:
                    p = self._auto_blink_phase / dur
                    ab = math.sin(p * math.pi)
                    bl_l = max(bl_l, ab)
                    bl_r = max(bl_r, ab)
            elif self._t >= self._auto_blink_next:
                self._auto_blink_phase = 0.0

            # 3) Embodied state overrides for emotion & gaze
            eff_emo = self._emotion
            tgt_gx = self._gaze_x
            tgt_gy = self._gaze_y
            st = self._embodied_state
            if st == "searching":
                eff_emo = "serious"
                tgt_gx = math.sin(self._t * 2.4) * 0.65
                tgt_gy = -0.08
            elif st == "thinking":
                eff_emo = "curious"
                tgt_gx = 0.45
                tgt_gy = 0.42
            elif st == "eureka":
                eff_emo = "sparkle"
                tgt_gx = 0.0
                tgt_gy = 0.12
            elif st == "listening":
                tgt_gx = 0.0
                tgt_gy = 0.05
            elif st == "consolidating":
                eff_emo = "sleepy"
                tgt_gx = 0.0
                tgt_gy = -0.18
            elif st == "idle_wander":
                tgt_gx = math.sin(self._t * 0.52) * 0.55
                tgt_gy = math.sin(self._t * 0.31) * 0.10

            ga = 1.0 - math.exp(-8.0 * sdt)
            self._cur_gx += (tgt_gx - self._cur_gx) * ga
            self._cur_gy += (tgt_gy - self._cur_gy) * ga

            # 4) Update expressions & collect active GPU morph slots
            active_per_prim = self._update_exprs(scene, sdt, eff_emo, bl_l, bl_r)

            # 5) Apply skeleton pose, 2-pass constraints, bust physics & skin matrices
            self._update_xforms(scene, apply_pose=True, dt=sdt)
            self._update_skin_buffers(scene)
            return active_per_prim

    def _update_exprs(
        self,
        scene: VrmGpuScene,
        dt: float,
        eff_emo: str,
        bl_l: float,
        bl_r: float,
    ) -> list[list[tuple[int, float]]]:
        raw = EMO_MAP.get(eff_emo, EMO_MAP["neutral"])
        exprs = scene.exprs
        if isinstance(raw, tuple):
            emo_dict = raw[1] if raw[0] in exprs else raw[2]
        else:
            emo_dict = raw
        tgt: dict[str, float] = dict(emo_dict)
        alpha = 1.0 - math.exp(-18.0 * dt)

        b_mul = 1.0
        m_mul = 1.0
        l_mul = 1.0
        keys = set(self._expr_cur.keys()) | set(tgt.keys())
        for k in keys:
            if k in _VOWELS or k in _BLINKS:
                continue
            cur = self._expr_cur.get(k, 0.0)
            nv = cur + (tgt.get(k, 0.0) - cur) * alpha
            w = 0.0 if nv < 0.001 else nv
            self._expr_cur[k] = w
            if w > 0.0:
                om = scene.expr_meta.get(k)
                if om is not None:
                    if om[0] == 2:
                        b_mul = 0.0
                    elif om[0] == 1:
                        b_mul *= 1.0 - w
                    if om[1] == 2:
                        m_mul = 0.0
                    elif om[1] == 1:
                        m_mul *= 1.0 - w
                    if om[2] == 2:
                        l_mul = 0.0
                    elif om[2] == 1:
                        l_mul *= 1.0 - w
        self._look_mul = l_mul

        if abs(bl_l - bl_r) < 0.05 and "blink" in exprs:
            tgt["blink"] = max(tgt.get("blink", 0.0), (bl_l + bl_r) * 0.5)
        else:
            if "blinkLeft" in exprs:
                tgt["blinkLeft"] = max(tgt.get("blinkLeft", 0.0), bl_l)
            if "blinkRight" in exprs:
                tgt["blinkRight"] = max(tgt.get("blinkRight", 0.0), bl_r)
            if "blinkLeft" not in exprs and "blinkRight" not in exprs and "blink" in exprs:
                tgt["blink"] = max(tgt.get("blink", 0.0), (bl_l + bl_r) * 0.5)

        vk = _VMAP.get(self._lip_vowel)
        if vk and self._lip_open > 0.01:
            tgt[vk] = _clamp(self._lip_open, 0.0, 1.0)

        for k in _BLINKS:
            tv = tgt.get(k, 0.0) * b_mul
            self._expr_cur[k] = 0.0 if tv < 0.001 else tv
        for k in _VOWELS:
            tv = tgt.get(k, 0.0) * m_mul
            self._expr_cur[k] = 0.0 if tv < 0.001 else tv

        for pr in scene.primitives:
            if pr.morph_weights:
                for i in range(len(pr.morph_weights)):
                    pr.morph_weights[i] = 0.0

        for ek, ew in self._expr_cur.items():
            if ew <= 0.001:
                continue
            binds = exprs.get(ek)
            if not binds:
                continue
            for b in binds:
                for pr in scene.primitives:
                    if pr.target_count and 0 <= b.target_idx < pr.target_count:
                        if (b.node_idx >= 0 and pr.node_idx == b.node_idx) or (b.mesh_idx >= 0 and pr.mesh_idx == b.mesh_idx):
                            pr.morph_weights[b.target_idx] = _clamp(
                                pr.morph_weights[b.target_idx] + ew * b.weight, 0.0, 1.0
                            )

        out_active: list[list[tuple[int, float]]] = []
        for pr in scene.primitives:
            slots: list[tuple[int, float]] = []
            if pr.morph_slot_map and pr.morph_weights:
                for t_idx, gpu_slot in pr.morph_slot_map.items():
                    w = pr.morph_weights[t_idx]
                    if w > 0.001:
                        slots.append((gpu_slot, w))
                        if len(slots) >= MAX_ACTIVE_MORPHS:
                            break
            out_active.append(slots)
        return out_active

    def _apply_pose(self, scene: VrmGpuScene) -> None:
        nodes = scene.nodes
        h = scene.humanoid
        q = self._q1

        for nd in nodes:
            nd.cT[0], nd.cT[1], nd.cT[2] = nd.rT[0], nd.rT[1], nd.rT[2]
            nd.cR[0], nd.cR[1], nd.cR[2], nd.cR[3] = nd.rR[0], nd.rR[1], nd.rR[2], nd.rR[3]
            nd.cS[0], nd.cS[1], nd.cS[2] = nd.rS[0], nd.rS[1], nd.rS[2]

        # Embodied 3D root/torso stereo yaw & bounce
        st = self._embodied_state
        extra_root_yaw = 0.0
        extra_bounce_y = 0.0
        extra_head_roll = 0.0
        extra_head_pitch = 0.0
        extra_head_yaw = 0.0
        breath_freq = 1.6

        if st == "searching":
            extra_root_yaw = math.sin(self._t * 2.4) * 0.16
            extra_head_yaw = math.sin(self._t * 2.4) * 0.30
        elif st == "thinking":
            extra_head_roll = 0.16
            extra_head_pitch = -0.08
        elif st == "eureka":
            extra_bounce_y = abs(math.sin(self._t * 7.0)) * 0.032
        elif st == "listening":
            extra_head_pitch = math.sin(self._t * 3.8) * 0.055
        elif st == "consolidating":
            breath_freq = 0.9
            extra_head_pitch = 0.08
        elif st == "idle_wander":
            extra_root_yaw = math.sin(self._t * 0.45) * 0.34
            extra_head_yaw = math.sin(self._t * 0.45) * 0.16

        total_root_yaw = scene.root_yaw + extra_root_yaw
        if abs(total_root_yaw) > 1e-6:
            _q_axis(q, 0.0, 1.0, 0.0, total_root_yaw)
            for ri in scene.roots:
                if 0 <= ri < len(nodes):
                    _q_mul(nodes[ri].cR, q, nodes[ri].rR)

        if extra_bounce_y > 1e-5:
            hp_i = h.get("hips")
            if hp_i is not None and 0 <= hp_i < len(nodes):
                nodes[hp_i].cT[1] += extra_bounce_y

        for ui, q_arm in self._arm_pose:
            if 0 <= ui < len(nodes):
                _q_mul(nodes[ui].cR, q_arm, nodes[ui].cR)

        br = math.sin(self._t * breath_freq)
        sw = math.sin(self._t * 0.55) * 0.025
        gx, gy = self._cur_gx, self._cur_gy
        ys = -1.0 if scene.vrm_version == 0.9 else 1.0

        sp_i = h.get("chest", h.get("spine"))
        if sp_i is not None and 0 <= sp_i < len(nodes):
            _q_euler(q, br * 0.018, extra_root_yaw * 0.25 * ys, sw * 0.4)
            _q_mul(nodes[sp_i].cR, nodes[sp_i].cR, q)

        nk_i = h.get("neck")
        if nk_i is not None and 0 <= nk_i < len(nodes):
            _q_euler(q, gy * 0.06 + extra_head_pitch * 0.35, (gx * 0.09 + extra_head_yaw * 0.35) * ys, sw * 0.6 + extra_head_roll * 0.35)
            _q_mul(nodes[nk_i].cR, nodes[nk_i].cR, q)

        hd_i = h.get("head")
        if hd_i is not None and 0 <= hd_i < len(nodes):
            _q_euler(q, gy * 0.12 + br * 0.01 + extra_head_pitch, (gx * 0.18 + extra_head_yaw) * ys, sw + extra_head_roll)
            _q_mul(nodes[hd_i].cR, nodes[hd_i].cR, q)

        lm = self._look_mul
        if lm > 0.001:
            for ek in ("leftEye", "rightEye"):
                ei = h.get(ek)
                if ei is not None and 0 <= ei < len(nodes):
                    _q_euler(q, gy * 0.14 * lm, gx * 0.18 * ys * lm, 0.0)
                    _q_mul(nodes[ei].cR, nodes[ei].cR, q)

    def _eval_constraints(self, scene: VrmGpuScene) -> None:
        if not scene.constraints:
            return
        nodes = scene.nodes
        q_d, q_i, q_o = self._q1, self._q2, self._q3
        v_d, v_a = self._v1, self._v2
        for c in scene.constraints:
            if not (0 <= c.target_idx < len(nodes) and 0 <= c.source_idx < len(nodes)):
                continue
            d = nodes[c.target_idx]
            s = nodes[c.source_idx]
            w = _clamp(c.weight, 0.0, 1.0)
            if c.kind == "rot":
                _q_conj(q_i, s.rR)
                _q_mul(q_d, q_i, s.cR)
                _q_mul(q_o, d.rR, q_d)
                _q_slerp(d.cR, d.rR, q_o, w)
            elif c.kind == "roll":
                _q_conj(q_i, s.rR)
                _q_mul(q_d, q_i, s.cR)
                ax = _AXES.get(c.axis, _AXES["Z"])
                pr = q_d[0] * ax[0] + q_d[1] * ax[1] + q_d[2] * ax[2]
                q_o[0], q_o[1], q_o[2], q_o[3] = ax[0] * pr, ax[1] * pr, ax[2] * pr, q_d[3]
                _q_norm(q_o, q_o)
                _q_mul(q_o, d.rR, q_o)
                _q_slerp(d.cR, d.rR, q_o, w)
            elif c.kind == "aim":
                dx = s.w[12] - d.w[12]
                dy = s.w[13] - d.w[13]
                dz = s.w[14] - d.w[14]
                ln = math.sqrt(dx * dx + dy * dy + dz * dz)
                if ln > 1e-5:
                    p_wr = nodes[d.parent].wR if d.parent >= 0 else [0.0, 0.0, 0.0, 1.0]
                    _q_conj(q_i, p_wr)
                    _v3_rot(v_d, dx / ln, dy / ln, dz / ln, q_i)
                    ax = _AXES.get(c.axis, _AXES["PositiveZ"])
                    _v3_rot(v_a, ax[0], ax[1], ax[2], d.rR)
                    _q_from_to(q_d, v_a[0], v_a[1], v_a[2], v_d[0], v_d[1], v_d[2])
                    _q_mul(q_o, q_d, d.rR)
                    _q_slerp(d.cR, d.rR, q_o, w)

    def _upd_node(self, scene: VrmGpuScene, nd: NodeData) -> None:
        _m4_trs(nd.loc, nd.cT, nd.cR, nd.cS)
        if nd.parent >= 0:
            p = scene.nodes[nd.parent]
            m4_mul_cm(p.w, nd.loc, nd.w)
            _q_mul(nd.wR, p.wR, nd.cR)
        else:
            nd.w[:] = nd.loc
            nd.wR[:] = nd.cR

    def _update_worlds(self, scene: VrmGpuScene) -> None:
        nodes = scene.nodes
        for i in scene.order:
            self._upd_node(scene, nodes[i])

    def _update_xforms(self, scene: VrmGpuScene, *, apply_pose: bool, dt: float) -> None:
        if apply_pose:
            self._apply_pose(scene)
        self._update_worlds(scene)
        if apply_pose and scene.constraints:
            # 2-pass chained VRMC_node_constraint-1.0 convergence (< 0.1 deg residual)
            self._eval_constraints(scene)
            self._update_worlds(scene)
            self._eval_constraints(scene)
            self._update_worlds(scene)
        if apply_pose and self.bust.active:
            self.bust.step(dt, scene, lambda nd: self._upd_node(scene, nd))

    def _update_skin_buffers(self, scene: VrmGpuScene) -> None:
        nodes = scene.nodes
        m1 = self._m1
        pack_into = _PACK_M4
        for sk in scene.skins:
            buf = sk.gpu_buf
            for ji, ni in enumerate(sk.joints):
                if 0 <= ni < len(nodes):
                    m4_mul_cm(nodes[ni].w, sk.ibms[ji], m1)
                    pack_into(buf, ji * 64, *m1)


_PACK_M4 = struct.Struct("<16f").pack_into


# ---------------------------------------------------------------------------
# Non-blocking :18090 SSE Listener Mixin Helpers
# ---------------------------------------------------------------------------
class DaemonSseBridge:
    """Connects to :18090/v1/events/stream and syncs state into PoseAndSseController."""

    def __init__(
        self,
        controller: PoseAndSseController,
        *,
        host: str = "127.0.0.1",
        port: int = 18090,
        on_overlay_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.controller = controller
        self.base_url = f"http://{host}:{int(port)}"
        self._on_overlay_event = on_overlay_event
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._resp: Any = None
        self._lock = threading.Lock()

    def fetch_initial_avatar_state(self) -> dict[str, Any] | None:
        try:
            req = urllib.request.Request(f"{self.base_url}/v1/avatar/state", method="GET")
            with _NO_PROXY.open(req, timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            cfg = data.get("config") if isinstance(data, dict) else None
            if isinstance(cfg, dict):
                self.controller.bust.configure(cfg.get("bust_physics"), outfit=str(cfg.get("outfit") or ""))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def fetch_active_vrm_bytes(self) -> bytes | None:
        try:
            req = urllib.request.Request(f"{self.base_url}/v1/avatar/vrm_model", method="GET")
            with _NO_PROXY.open(req, timeout=5.0) as resp:
                if int(resp.status) == 200:
                    return resp.read()
        except Exception:
            pass
        return None

    def post_overlay_config(self, patch: dict[str, Any]) -> None:
        try:
            body = json.dumps(patch, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                f"{self.base_url}/v1/overlay/config",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _NO_PROXY.open(req, timeout=1.5):
                pass
        except Exception:
            pass

    def post_overlay_action(self, action: str) -> None:
        try:
            body = json.dumps({"action": action}, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                f"{self.base_url}/v1/overlay/action",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _NO_PROXY.open(req, timeout=1.5):
                pass
        except Exception:
            pass

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="reverie-overlay3d-sse", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            resp = self._resp
            self._resp = None
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.06)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                req = urllib.request.Request(
                    f"{self.base_url}/v1/events/stream?replay=0",
                    headers={"Accept": "text/event-stream"},
                    method="GET",
                )
                with _NO_PROXY.open(req, timeout=10.0) as resp:
                    with self._lock:
                        self._resp = resp
                    ev_name = "message"
                    data_lines: list[str] = []
                    while not self._stop_event.is_set():
                        raw = resp.readline()
                        if not raw:
                            break
                        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                        if line == "":
                            if data_lines:
                                try:
                                    parsed = json.loads("\n".join(data_lines))
                                except json.JSONDecodeError:
                                    parsed = {}
                                if isinstance(parsed, dict):
                                    self._dispatch(ev_name, parsed)
                            ev_name = "message"
                            data_lines = []
                        elif line.startswith("event:"):
                            ev_name = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
            except Exception:
                if self._stop_event.wait(0.8):
                    break
            finally:
                with self._lock:
                    self._resp = None

    def _dispatch(self, ev_name: str, parsed: dict[str, Any]) -> None:
        payload = parsed.get("payload") if isinstance(parsed.get("payload"), dict) else parsed
        ev_type = str(parsed.get("event_type") or parsed.get("type") or ev_name or "").strip()

        if ev_type == "tts_speech_chunk":
            emo = payload.get("emotion_hint") or payload.get("emotion")
            if emo:
                self.controller.set_emotion(str(emo))
            gaze = payload.get("gaze_target_xy")
            if isinstance(gaze, list) and len(gaze) >= 2:
                self.controller.set_gaze(float(gaze[0]), float(gaze[1]))
            txt = str(payload.get("committed_text") or payload.get("text") or "").strip()
            if txt:
                self.controller.set_speech_bubble(txt, duration_sec=7.0)
            self.controller.queue_lipsync_from_audio_meta(payload.get("audio_meta"), fallback_text=txt)
        elif ev_type == "tts_stop":
            self.controller.stop_speech()
        elif ev_type == "partner_reply":
            emo = payload.get("emotion")
            if emo:
                self.controller.set_emotion(str(emo))
            txt = str(payload.get("reply") or payload.get("text") or "").strip()
            if txt:
                self.controller.set_speech_bubble(txt, duration_sec=7.5)
                if not self.controller.is_actively_animating():
                    self.controller.queue_lipsync_from_audio_meta(None, fallback_text=txt)
        elif ev_type == "proactive_murmur":
            txt = str(payload.get("text") or payload.get("message") or "").strip()
            if txt:
                self.controller.set_speech_bubble(txt, duration_sec=7.0)
            emo = payload.get("emotion")
            if emo:
                self.controller.set_emotion(str(emo))
        elif ev_type == "embodied_state_updated":
            st = str(payload.get("state") or payload.get("embodied_state") or "idle_relax")
            detail = str(payload.get("detail") or "")
            self.controller.set_embodied_state(st, detail)
        elif ev_type in ("avatar_config_updated", "avatar_state_change"):
            cfg = payload.get("config") if isinstance(payload.get("config"), dict) else payload
            if isinstance(cfg, dict) and isinstance(cfg.get("bust_physics"), dict):
                self.controller.bust.configure(cfg.get("bust_physics"), outfit=str(cfg.get("outfit") or ""))
            if payload.get("active_profile") or payload.get("vrm_updated"):
                with self.controller._lock:
                    self.controller._vrm_reload_requested = True
            if self._on_overlay_event is not None:
                self._on_overlay_event(ev_type, payload)
        elif ev_type in ("overlay_state_updated", "overlay_shutdown"):
            if self._on_overlay_event is not None:
                self._on_overlay_event(ev_type, payload)
