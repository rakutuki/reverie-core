"""Zero-Vertex-Loop VRM 0.x / 1.0 GLB Loader & Procedural 3D Fallback Avatar Builder.

Key efficiency invariants:
  - Pure Python stdlib (`struct`, `memoryview`, `array`, `json`, `math`, `gc`) + GDI+ decode.
  - Uploads vertex buffers (`POSITION`, `NORMAL`, `TEXCOORD_0`, `JOINTS_0`, `WEIGHTS_0`) and
    `R32_UINT` index buffers as `D3D11_USAGE_IMMUTABLE` (zero per-frame Python vertex loops!).
  - Packs up to 32 prioritized morph target `POSITION` deltas into an immutable
    `DXGI_FORMAT_R32G32B32A32_FLOAT` 2D texture (width 2048 tiled x slot rows) for 100% GPU
    morph blending in `vs_5_0`.
  - Decodes embedded GLB PNG/JPEG textures directly to `DXGI_FORMAT_B8G8R8A8_UNORM` via GDI+
    with zero Python pixel conversion loops.
  - Drops raw GLB bytes and temporary arrays immediately after GPU upload + `gc.collect()`
    so resident Private RAM stays well below 75 MB even for 60k–100k triangle VRM 1.0 avatars.
  - Includes a built-in procedural 3D humanoid avatar generator (with `aa/ih/ou/ee/oh`, `blink`,
    `happy` morphs and skinning bones) so zero-asset OSS clones and offline CI always work.
"""

from __future__ import annotations

import array
import gc
import json
import math
import mmap
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reverie.overlay_3d.d3d11_dcomp import (
    D3D11_BIND_INDEX_BUFFER,
    D3D11_BIND_VERTEX_BUFFER,
    D3D11_USAGE_DEFAULT,
    D3D11_USAGE_IMMUTABLE,
    DXGI_FORMAT_B8G8R8A8_UNORM,
    DXGI_FORMAT_R32G32B32A32_FLOAT,
    D3D11DCompContext,
    com_release,
)
from reverie.overlay_3d.hlsl_mtoon import MAX_MORPH_SLOTS, MORPH_TEX_WIDTH

GLB_MAGIC = 0x46546C67
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942

MAX_ACC_ELEMS = 16_777_216
MAX_ACC_BYTES = 67_108_864
MAX_NODES = 65_536
MAX_SKIN_JOINTS = 1024

_COMP_INFO: dict[int, tuple[str, int, float, bool]] = {
    5120: ("b", 1, 127.0, True),
    5121: ("B", 1, 255.0, False),
    5122: ("h", 2, 32767.0, True),
    5123: ("H", 2, 65535.0, False),
    5125: ("I", 4, 4294967295.0, False),
    5126: ("f", 4, 1.0, False),
}
_TYPE_COUNTS: dict[str, int] = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT2": 4,
    "MAT3": 9,
    "MAT4": 16,
}

_VRM0_EXPR_MAP: dict[str, str] = {
    "a": "aa", "aa": "aa",
    "i": "ih", "ih": "ih",
    "u": "ou", "ou": "ou",
    "e": "ee", "ee": "ee",
    "o": "oh", "oh": "oh",
    "blink": "blink",
    "blink_l": "blinkLeft", "blinkleft": "blinkLeft",
    "blink_r": "blinkRight", "blinkright": "blinkRight",
    "joy": "happy", "happy": "happy",
    "fun": "relaxed", "relaxed": "relaxed",
    "sorrow": "sad", "sad": "sad",
    "angry": "angry",
    "surprised": "surprised",
    "neutral": "neutral",
}

_PRIORITY_EXPRS = (
    "aa", "ih", "ou", "ee", "oh",
    "blink", "blinkLeft", "blinkRight",
    "happy", "relaxed", "sad", "angry", "surprised",
    "shy", "serious", "jitome", "sparkle", "smug", "teary",
)


# ---------------------------------------------------------------------------
# Data Containers
# ---------------------------------------------------------------------------
@dataclass
class GpuMaterial:
    base_color: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    shade_color: tuple[float, float, float] = (0.78, 0.74, 0.84)
    rim_color: tuple[float, float, float] = (0.22, 0.28, 0.42)
    shading_toony: float = 0.72
    shading_shift: float = -0.05
    double_sided: bool = False
    alpha_mode: int = 0  # 0=OPAQUE, 1=MASK, 2=BLEND
    alpha_cutoff: float = 0.5
    tex_srv: int = 0


@dataclass
class GpuPrimitive:
    node_idx: int
    mesh_idx: int
    skin_idx: int
    mat_idx: int
    vert_count: int
    index_count: int
    pos_vb: int
    norm_vb: int
    uv_vb: int
    joints_vb: int
    weights_vb: int
    ib: int  # 0 if non-indexed
    morph_tex: int = 0
    morph_srv: int = 0
    morph_rows_per_slot: int = 1
    morph_slot_map: dict[int, int] = field(default_factory=dict)  # gltf target idx -> gpu slot
    morph_weights: list[float] = field(default_factory=list)
    target_count: int = 0


@dataclass
class NodeData:
    idx: int
    name: str
    parent: int
    children: list[int]
    mesh: int
    skin: int
    rT: list[float]
    rR: list[float]
    rS: list[float]
    cT: list[float]
    cR: list[float]
    cS: list[float]
    loc: list[float]
    w: list[float]
    wR: list[float]


@dataclass
class SkinData:
    joints: list[int]
    ibms: list[list[float]]  # per-joint 16-float list
    tex: int
    srv: int
    gpu_buf: bytearray  # pre-allocated float32 buffer len = max(1, len(joints)) * 64 bytes


@dataclass
class ExprBind:
    node_idx: int  # -1 if mesh-indexed (VRM 0.x)
    mesh_idx: int  # -1 if node-indexed (VRM 1.0)
    target_idx: int
    weight: float


@dataclass
class ConstraintData:
    target_idx: int
    kind: str  # "rot" | "roll" | "aim"
    source_idx: int
    axis: str
    weight: float


class VrmGpuScene:
    """Holds GPU resources and lightweight CPU skeleton metadata for a loaded VRM/procedural model."""

    def __init__(self) -> None:
        self.vrm_version: float = 0.0
        self.root_yaw: float = 0.0
        self.is_procedural_fallback: bool = False
        self.total_tris: int = 0
        self.total_verts: int = 0

        self.nodes: list[NodeData] = []
        self.roots: list[int] = []
        self.order: list[int] = []
        self.humanoid: dict[str, int] = {}
        self.constraints: list[ConstraintData] = []
        self.exprs: dict[str, list[ExprBind]] = {}
        self.expr_meta: dict[str, tuple[int, int, int]] = {}  # (overrideBlink, overrideMouth, overrideLookAt)

        self.skins: list[SkinData] = []
        self.materials: list[GpuMaterial] = []
        self.primitives: list[GpuPrimitive] = []

        # Camera auto-frame defaults (updated from bounding box)
        self.bbox_min: list[float] = [-0.4, 0.0, -0.4]
        self.bbox_max: list[float] = [0.4, 1.6, 0.4]
        self.cam_target: list[float] = [0.0, 0.85, 0.0]
        self.cam_eye: list[float] = [0.0, 0.90, 2.45]

        # Owned COM pointers released on close()
        self.white_tex: int = 0
        self.white_srv: int = 0
        self.dummy_joint_tex: int = 0
        self.dummy_joint_srv: int = 0
        self.dummy_morph_tex: int = 0
        self.dummy_morph_srv: int = 0
        self.dummy_joints_vb: int = 0
        self.dummy_weights_vb: int = 0
        self._owned_texs: list[int] = []
        self._owned_srvs: list[int] = []
        self._owned_bufs: list[int] = []
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for ptr in reversed(self._owned_srvs):
            com_release(ptr)
        for ptr in reversed(self._owned_texs):
            com_release(ptr)
        for ptr in reversed(self._owned_bufs):
            com_release(ptr)
        self._owned_srvs.clear()
        self._owned_texs.clear()
        self._owned_bufs.clear()
        self.primitives.clear()
        self.skins.clear()
        self.materials.clear()
        self.nodes.clear()


# ---------------------------------------------------------------------------
# GLB Parser & Accessor Reader (Zero-Copy memoryview where possible)
# ---------------------------------------------------------------------------
def parse_glb(data: bytes | bytearray | memoryview) -> tuple[dict[str, Any], memoryview]:
    mv = memoryview(data)
    bl = mv.nbytes
    if bl < 20:
        raise ValueError(f"parse_glb: too short ({bl} bytes)")
    magic, ver, total_len = struct.unpack_from("<3I", mv, 0)
    if magic != GLB_MAGIC:
        raise ValueError(f"parse_glb: invalid magic 0x{magic:08X}")
    if ver != 2:
        raise ValueError(f"parse_glb: unsupported GLB version {ver}")
    if total_len < 20 or total_len > bl:
        raise ValueError(f"parse_glb: totalLength out of bounds ({total_len} > {bl})")

    off = 12
    if off + 8 > total_len:
        raise ValueError("parse_glb: missing JSON chunk header")
    j_len, j_type = struct.unpack_from("<2I", mv, off)
    off += 8
    if j_type != CHUNK_JSON or off + j_len > total_len:
        raise ValueError("parse_glb: invalid JSON chunk")
    gltf = json.loads(bytes(mv[off : off + j_len]).decode("utf-8").rstrip("\x00 "))
    if not isinstance(gltf, dict):
        raise ValueError("parse_glb: JSON root must be object")
    off += j_len

    bin_mv = memoryview(b"")
    found_bin = False
    while off < total_len:
        if off + 8 > total_len:
            raise ValueError("parse_glb: truncated chunk header")
        c_len, c_type = struct.unpack_from("<2I", mv, off)
        off += 8
        if off + c_len > total_len:
            raise ValueError("parse_glb: chunk out of bounds")
        if c_type == CHUNK_BIN and not found_bin:
            bin_mv = mv[off : off + c_len]
            found_bin = True
        off += c_len
    return gltf, bin_mv


def _check_bv(gltf: dict[str, Any], bin_len: int, bv_idx: int) -> tuple[dict[str, Any], int, int]:
    bvs = gltf.get("bufferViews")
    if not isinstance(bvs, list) or not (0 <= bv_idx < len(bvs)):
        raise ValueError(f"bufferView {bv_idx} out of bounds")
    bv = bvs[bv_idx]
    bo = int(bv.get("byteOffset", 0))
    bl = int(bv.get("byteLength", 0))
    if bo < 0 or bl < 0 or bo + bl > bin_len:
        raise ValueError(f"bufferView {bv_idx} range out of bounds")
    return bv, bo, bl


def _read_accessor_raw(gltf: dict[str, Any], bin_mv: memoryview, acc_idx: int) -> tuple[array.array, dict[str, Any]]:
    accs = gltf.get("accessors")
    if not isinstance(accs, list) or not (0 <= acc_idx < len(accs)):
        raise ValueError(f"accessor {acc_idx} out of bounds")
    acc = accs[acc_idx]
    ct = int(acc["componentType"])
    tp = str(acc["type"])
    cnt = int(acc["count"])
    if ct not in _COMP_INFO or tp not in _TYPE_COUNTS or cnt < 0:
        raise ValueError(f"invalid accessor metadata at {acc_idx}")
    fmt_c, comp_sz, _norm_div, _signed = _COMP_INFO[ct]
    cc = _TYPE_COUNTS[tp]
    elem_bytes = cc * comp_sz
    total = cnt * cc
    if total > MAX_ACC_ELEMS or total * comp_sz > MAX_ACC_BYTES:
        raise ValueError(f"accessor {acc_idx} exceeds safety cap")

    out = array.array(fmt_c)
    bv_idx = acc.get("bufferView")
    if bv_idx is not None:
        bv, bo, bl = _check_bv(gltf, bin_mv.nbytes, int(bv_idx))
        ao = int(acc.get("byteOffset", 0))
        stride = int(bv.get("byteStride") or elem_bytes)
        if ao < 0 or stride < elem_bytes:
            raise ValueError(f"accessor {acc_idx} invalid offset/stride")
        req = ao if cnt == 0 else ao + (cnt - 1) * stride + elem_bytes
        if req > bl or bo + req > bin_mv.nbytes:
            raise ValueError(f"accessor {acc_idx} out of bounds")
        base = bo + ao
        if stride == elem_bytes:
            out.frombytes(bin_mv[base : base + cnt * elem_bytes])
        else:
            st = struct.Struct(f"<{cc}{fmt_c}")
            for i in range(cnt):
                out.extend(st.unpack_from(bin_mv, base + i * stride))
    else:
        out.extend([0] * total)

    sp = acc.get("sparse")
    if isinstance(sp, dict):
        sp_cnt = int(sp.get("count", 0))
        if sp_cnt < 0 or sp_cnt > cnt:
            raise ValueError(f"sparse count OOB at accessor {acc_idx}")
        idx_info = sp["indices"]
        val_info = sp["values"]
        ict = int(idx_info["componentType"])
        if ict not in (5121, 5123, 5125):
            raise ValueError(f"invalid sparse index componentType {ict}")
        ic_fmt, ic_sz, _, _ = _COMP_INFO[ict]
        _, ibo, ibl = _check_bv(gltf, bin_mv.nbytes, int(idx_info["bufferView"]))
        iao = int(idx_info.get("byteOffset", 0))
        if iao + sp_cnt * ic_sz > ibl:
            raise ValueError("sparse indices OOB")
        si = array.array(ic_fmt)
        si.frombytes(bin_mv[ibo + iao : ibo + iao + sp_cnt * ic_sz])

        _, vbo, vbl = _check_bv(gltf, bin_mv.nbytes, int(val_info["bufferView"]))
        vao = int(val_info.get("byteOffset", 0))
        if vao + sp_cnt * elem_bytes > vbl:
            raise ValueError("sparse values OOB")
        sv = array.array(fmt_c)
        sv.frombytes(bin_mv[vbo + vao : vbo + vao + sp_cnt * elem_bytes])

        for i in range(sp_cnt):
            t_idx = si[i]
            if not (0 <= t_idx < cnt):
                raise ValueError("sparse target index OOB")
            dst_o = t_idx * cc
            src_o = i * cc
            for c in range(cc):
                out[dst_o + c] = sv[src_o + c]

    return out, acc


def _read_f32_array(gltf: dict[str, Any], bin_mv: memoryview, acc_idx: int) -> array.array:
    raw, acc = _read_accessor_raw(gltf, bin_mv, acc_idx)
    if raw.typecode == "f":
        return raw
    ct = int(acc["componentType"])
    _, _, norm_div, signed = _COMP_INFO[ct]
    if acc.get("normalized"):
        inv = 1.0 / norm_div
        if signed:
            return array.array("f", (max(-1.0, v * inv) for v in raw))
        return array.array("f", (v * inv for v in raw))
    return array.array("f", raw)


def _read_u32_array(gltf: dict[str, Any], bin_mv: memoryview, acc_idx: int) -> array.array:
    raw, _ = _read_accessor_raw(gltf, bin_mv, acc_idx)
    if raw.typecode == "I":
        return raw
    return array.array("I", raw)


def _read_u16_array(gltf: dict[str, Any], bin_mv: memoryview, acc_idx: int) -> array.array:
    raw, _ = _read_accessor_raw(gltf, bin_mv, acc_idx)
    if raw.typecode == "H":
        return raw
    return array.array("H", (max(0, min(65535, int(v))) for v in raw))


def _compute_normals(pos: array.array, idx: array.array | None) -> array.array:
    n = array.array("f", [0.0] * len(pos))
    cnt = len(idx) if idx is not None else len(pos) // 3
    for i in range(0, cnt - 2, 3):
        a = (idx[i] if idx is not None else i) * 3
        b = (idx[i + 1] if idx is not None else i + 1) * 3
        c = (idx[i + 2] if idx is not None else i + 2) * 3
        if a + 2 >= len(pos) or b + 2 >= len(pos) or c + 2 >= len(pos):
            continue
        ax, ay, az = pos[b] - pos[a], pos[b + 1] - pos[a + 1], pos[b + 2] - pos[a + 2]
        bx, by, bz = pos[c] - pos[a], pos[c + 1] - pos[a + 1], pos[c + 2] - pos[a + 2]
        nx = ay * bz - az * by
        ny = az * bx - ax * bz
        nz = ax * by - ay * bx
        n[a] += nx; n[a + 1] += ny; n[a + 2] += nz
        n[b] += nx; n[b + 1] += ny; n[b + 2] += nz
        n[c] += nx; n[c + 1] += ny; n[c + 2] += nz
    for i in range(0, len(n), 3):
        l = math.sqrt(n[i] * n[i] + n[i + 1] * n[i + 1] + n[i + 2] * n[i + 2]) or 1.0
        n[i] /= l; n[i + 1] /= l; n[i + 2] /= l
    return n


def _quat_norm(q: list[float]) -> list[float]:
    l = math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]) or 1.0
    return [q[0] / l, q[1] / l, q[2] / l, q[3] / l]


def _m4_to_quat(m: list[float]) -> list[float]:
    sx = math.sqrt(m[0] * m[0] + m[1] * m[1] + m[2] * m[2]) or 1.0
    sy = math.sqrt(m[4] * m[4] + m[5] * m[5] + m[6] * m[6]) or 1.0
    sz = math.sqrt(m[8] * m[8] + m[9] * m[9] + m[10] * m[10]) or 1.0
    m00, m01, m02 = m[0] / sx, m[1] / sx, m[2] / sx
    m10, m11, m12 = m[4] / sy, m[5] / sy, m[6] / sy
    m20, m21, m22 = m[8] / sz, m[9] / sz, m[10] / sz
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = 0.5 / math.sqrt(tr + 1.0)
        q = [(m12 - m21) * s, (m20 - m02) * s, (m01 - m10) * s, 0.25 / s]
    elif m00 > m11 and m00 > m22:
        s = 2.0 * math.sqrt(1.0 + m00 - m11 - m22)
        q = [0.25 * s, (m10 + m01) / s, (m20 + m02) / s, (m12 - m21) / s]
    elif m11 > m22:
        s = 2.0 * math.sqrt(1.0 + m11 - m00 - m22)
        q = [(m10 + m01) / s, 0.25 * s, (m21 + m12) / s, (m20 - m02) / s]
    else:
        s = 2.0 * math.sqrt(1.0 + m22 - m00 - m11)
        q = [(m20 + m02) / s, (m21 + m12) / s, 0.25 * s, (m01 - m10) / s]
    return _quat_norm(q)


def _create_shared_dummies(ctx: D3D11DCompContext, scene: VrmGpuScene, max_unskinned_verts: int) -> None:
    wt, ws = ctx.create_texture2d_srv(
        1, 1, DXGI_FORMAT_B8G8R8A8_UNORM, 4, bytes([255, 255, 255, 255]), usage=D3D11_USAGE_IMMUTABLE
    )
    scene.white_tex, scene.white_srv = wt, ws
    scene._owned_texs.append(wt)
    scene._owned_srvs.append(ws)

    id_mat = array.array("f", [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1])
    jt, js = ctx.create_texture2d_srv(
        4, 1, DXGI_FORMAT_R32G32B32A32_FLOAT, 4 * 16, id_mat.tobytes(), usage=D3D11_USAGE_IMMUTABLE
    )
    scene.dummy_joint_tex, scene.dummy_joint_srv = jt, js
    scene._owned_texs.append(jt)
    scene._owned_srvs.append(js)

    zero_px = bytes(16)
    mt, ms = ctx.create_texture2d_srv(
        1, 1, DXGI_FORMAT_R32G32B32A32_FLOAT, 16, zero_px, usage=D3D11_USAGE_IMMUTABLE
    )
    scene.dummy_morph_tex, scene.dummy_morph_srv = mt, ms
    scene._owned_texs.append(mt)
    scene._owned_srvs.append(ms)

    cnt = max(4, int(max_unskinned_verts))
    dj = ctx.create_buffer(cnt * 8, D3D11_BIND_VERTEX_BUFFER, usage=D3D11_USAGE_IMMUTABLE, init_data=bytes(cnt * 8))
    dw_arr = array.array("f", [1.0, 0.0, 0.0, 0.0] * cnt)
    dw = ctx.create_buffer(cnt * 16, D3D11_BIND_VERTEX_BUFFER, usage=D3D11_USAGE_IMMUTABLE, init_data=dw_arr.tobytes())
    scene.dummy_joints_vb = dj
    scene.dummy_weights_vb = dw
    scene._owned_bufs.extend([dj, dw])


def _prioritize_morph_targets(
    gltf: dict[str, Any],
    exprs: dict[str, list[ExprBind]],
    node_idx: int,
    mesh_idx: int,
    num_targets: int,
) -> dict[int, int]:
    """Select up to MAX_MORPH_SLOTS (32) targets prioritizing visemes, blink, and emotions."""
    if num_targets <= 0:
        return {}
    ordered: list[int] = []
    seen: set[int] = set()

    def _add_expr(ek: str) -> None:
        for b in exprs.get(ek, ()):
            if (b.node_idx >= 0 and b.node_idx == node_idx) or (b.mesh_idx >= 0 and b.mesh_idx == mesh_idx):
                if 0 <= b.target_idx < num_targets and b.target_idx not in seen:
                    seen.add(b.target_idx)
                    ordered.append(b.target_idx)

    for ek in _PRIORITY_EXPRS:
        _add_expr(ek)
    for ek in exprs:
        if ek not in _PRIORITY_EXPRS:
            _add_expr(ek)
    for ti in range(num_targets):
        if len(ordered) >= MAX_MORPH_SLOTS:
            break
        if ti not in seen:
            seen.add(ti)
            ordered.append(ti)

    ordered = ordered[:MAX_MORPH_SLOTS]
    return {t_idx: slot for slot, t_idx in enumerate(ordered)}


def _build_morph_delta_texture(
    ctx: D3D11DCompContext,
    scene: VrmGpuScene,
    gltf: dict[str, Any],
    bin_mv: memoryview,
    targets: list[dict[str, Any]],
    slot_map: dict[int, int],
    vert_count: int,
) -> tuple[int, int, int]:
    """Pack up to 32 morph target POSITION deltas into an immutable R32G32B32A32_FLOAT 2D texture."""
    n_slots = len(slot_map)
    if n_slots == 0 or vert_count <= 0:
        return 0, 0, 1
    tex_w = min(MORPH_TEX_WIDTH, max(1, vert_count))
    rows_per_slot = (vert_count + MORPH_TEX_WIDTH - 1) // MORPH_TEX_WIDTH
    tex_h = rows_per_slot * n_slots
    total_floats = tex_w * tex_h * 4
    buf = array.array("f", [0.0] * total_floats)

    for t_idx, slot in slot_map.items():
        t_obj = targets[t_idx]
        pos_acc = t_obj.get("POSITION")
        if not isinstance(pos_acc, int):
            continue
        delta = _read_f32_array(gltf, bin_mv, pos_acc)
        n_v = min(vert_count, len(delta) // 3)
        base_f = slot * rows_per_slot * tex_w * 4
        for v in range(n_v):
            si = v * 3
            dx = delta[si]
            dy = delta[si + 1]
            dz = delta[si + 2]
            if dx != 0.0 or dy != 0.0 or dz != 0.0:
                di = base_f + v * 4
                buf[di] = dx
                buf[di + 1] = dy
                buf[di + 2] = dz

    tex, srv = ctx.create_texture2d_srv(
        tex_w,
        tex_h,
        DXGI_FORMAT_R32G32B32A32_FLOAT,
        tex_w * 16,
        buf,
        usage=D3D11_USAGE_IMMUTABLE,
    )
    scene._owned_texs.append(tex)
    scene._owned_srvs.append(srv)
    return tex, srv, rows_per_slot


def _compute_auto_frame(scene: VrmGpuScene, aspect: float = 0.72) -> None:
    """Compute camera target & eye to fit full body cleanly with head-to-toe headroom."""
    # Update simple rest world positions along scene hierarchy
    id_m = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    from reverie.overlay_3d.hlsl_mtoon import m4_mul_cm

    def _trs(t: list[float], q: list[float], s: list[float]) -> list[float]:
        x, y, z, w = q
        x2, y2, z2 = x + x, y + y, z + z
        xx, xy, xz = x * x2, x * y2, x * z2
        yy, yz, zz = y * y2, y * z2, z * z2
        wx, wy, wz = w * x2, w * y2, w * z2
        sx, sy, sz = s
        return [
            (1.0 - yy - zz) * sx, (xy + wz) * sx, (xz - wy) * sx, 0.0,
            (xy - wz) * sy, (1.0 - xx - zz) * sy, (yz + wx) * sy, 0.0,
            (xz + wy) * sz, (yz - wx) * sz, (1.0 - xx - yy) * sz, 0.0,
            t[0], t[1], t[2], 1.0,
        ]

    for i in scene.order:
        nd = scene.nodes[i]
        nd.loc = _trs(nd.rT, nd.rR, nd.rS)
        if nd.parent >= 0:
            nd.w = m4_mul_cm(scene.nodes[nd.parent].w, nd.loc)
        else:
            nd.w = list(nd.loc)

    y0, y1 = scene.bbox_min[1], scene.bbox_max[1]
    x0, x1 = scene.bbox_min[0], scene.bbox_max[0]
    z0, z1 = scene.bbox_min[2], scene.bbox_max[2]
    height = max(0.35, y1 - y0)
    cx = (x0 + x1) * 0.5
    cy = y0 + height * 0.52
    cz = (z0 + z1) * 0.5

    # Full-body A-pose framing (avoid T-pose arm span pushing camera too far back)
    fov_y = math.radians(30.0)
    half_h = height * 0.56
    dist_h = half_h / math.tan(fov_y * 0.5)
    apose_w = min(max(0.30, x1 - x0), height * 0.55)
    dist_w = (apose_w * 0.58) / (math.tan(fov_y * 0.5) * max(0.45, aspect))
    dist = max(0.95, dist_h, dist_w)

    scene.cam_target = [cx, cy + height * 0.02, cz]
    scene.cam_eye = [cx, cy + height * 0.05, cz + dist]
    _ = id_m


def load_vrm_from_bytes(
    ctx: D3D11DCompContext,
    glb_bytes: bytes | bytearray | memoryview,
    *,
    aspect: float = 0.72,
) -> VrmGpuScene:
    """Load VRM 0.x / 1.0 GLB bytes into GPU immutable resources, then drop raw CPU bytes."""
    scene = VrmGpuScene()
    try:
        gltf, bin_mv = parse_glb(glb_bytes)
        ext = gltf.get("extensions") or {}
        if "VRMC_vrm" in ext:
            scene.vrm_version = 1.0
            scene.root_yaw = 0.0
        elif "VRM" in ext:
            scene.vrm_version = 0.9
            scene.root_yaw = math.pi
        else:
            scene.vrm_version = 0.0
            scene.root_yaw = 0.0

        # 1) Nodes & Constraints
        raw_nodes = gltf.get("nodes") or []
        if len(raw_nodes) > MAX_NODES:
            raise ValueError(f"VRM node count exceeds limit ({len(raw_nodes)})")
        for i, n in enumerate(raw_nodes):
            rT = [float(v) for v in (n.get("translation") or (0.0, 0.0, 0.0))[:3]]
            rR = _quat_norm([float(v) for v in (n.get("rotation") or (0.0, 0.0, 0.0, 1.0))[:4]])
            rS = [float(v) for v in (n.get("scale") or (1.0, 1.0, 1.0))[:3]]
            mat = n.get("matrix")
            if isinstance(mat, list) and len(mat) == 16:
                m = [float(v) for v in mat]
                rT = [m[12], m[13], m[14]]
                rR = _m4_to_quat(m)
                rS = [
                    math.sqrt(m[0] * m[0] + m[1] * m[1] + m[2] * m[2]) or 1.0,
                    math.sqrt(m[4] * m[4] + m[5] * m[5] + m[6] * m[6]) or 1.0,
                    math.sqrt(m[8] * m[8] + m[9] * m[9] + m[10] * m[10]) or 1.0,
                ]
            nd = NodeData(
                idx=i,
                name=str(n.get("name") or ""),
                parent=-1,
                children=[int(c) for c in (n.get("children") or []) if isinstance(c, int)],
                mesh=int(n["mesh"]) if isinstance(n.get("mesh"), int) else -1,
                skin=int(n["skin"]) if isinstance(n.get("skin"), int) else -1,
                rT=list(rT), rR=list(rR), rS=list(rS),
                cT=list(rT), cR=list(rR), cS=list(rS),
                loc=[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
                w=[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
                wR=[0.0, 0.0, 0.0, 1.0],
            )
            scene.nodes.append(nd)
            nc = ((n.get("extensions") or {}).get("VRMC_node_constraint") or {}).get("constraint")
            if isinstance(nc, dict):
                if isinstance(nc.get("rotation"), dict):
                    rc = nc["rotation"]
                    scene.constraints.append(ConstraintData(i, "rot", int(rc["source"]), "Z", float(rc.get("weight", 1.0))))
                elif isinstance(nc.get("roll"), dict):
                    rc = nc["roll"]
                    scene.constraints.append(ConstraintData(i, "roll", int(rc["source"]), str(rc.get("rollAxis") or "Z"), float(rc.get("weight", 1.0))))
                elif isinstance(nc.get("aim"), dict):
                    rc = nc["aim"]
                    scene.constraints.append(ConstraintData(i, "aim", int(rc["source"]), str(rc.get("aimAxis") or "PositiveZ"), float(rc.get("weight", 1.0))))

        has_parent = [False] * len(scene.nodes)
        for nd in scene.nodes:
            for c in nd.children:
                if 0 <= c < len(scene.nodes):
                    has_parent[c] = True
        scenes_arr = gltf.get("scenes") or []
        sc_idx = int(gltf.get("scene", 0)) if isinstance(gltf.get("scene"), int) else 0
        if 0 <= sc_idx < len(scenes_arr) and isinstance(scenes_arr[sc_idx].get("nodes"), list):
            scene.roots = [int(r) for r in scenes_arr[sc_idx]["nodes"] if 0 <= int(r) < len(scene.nodes)]
        else:
            scene.roots = [nd.idx for nd in scene.nodes if not has_parent[nd.idx]]

        visited = [False] * len(scene.nodes)
        for r in scene.roots:
            if visited[r]:
                continue
            stk = [(r, -1)]
            while stk:
                ni, pi = stk.pop()
                if not (0 <= ni < len(scene.nodes)) or visited[ni]:
                    continue
                visited[ni] = True
                scene.nodes[ni].parent = pi
                scene.order.append(ni)
                for c in reversed(scene.nodes[ni].children):
                    if 0 <= c < len(scene.nodes) and not visited[c]:
                        stk.append((c, ni))

        # 2) Humanoid bones
        if isinstance(ext.get("VRMC_vrm"), dict):
            hb = (ext["VRMC_vrm"].get("humanoid") or {}).get("humanBones") or {}
            if isinstance(hb, dict):
                for bk, bv in hb.items():
                    if isinstance(bv, dict) and isinstance(bv.get("node"), int):
                        scene.humanoid[str(bk)] = int(bv["node"])
        elif isinstance(ext.get("VRM"), dict):
            hb = (ext["VRM"].get("humanoid") or {}).get("humanBones") or []
            if isinstance(hb, list):
                for b in hb:
                    if isinstance(b, dict) and b.get("bone") and isinstance(b.get("node"), int):
                        scene.humanoid[str(b["bone"])] = int(b["node"])

        # 3) Expressions + Overrides
        def _ov_code(v: Any) -> int:
            return 2 if v == "block" else (1 if v == "blend" else 0)

        if isinstance(ext.get("VRMC_vrm"), dict):
            ex_obj = ext["VRMC_vrm"].get("expressions") or {}
            merged_ex: dict[str, Any] = {}
            merged_ex.update(ex_obj.get("custom") or {})
            merged_ex.update(ex_obj.get("preset") or {})
            for ek, g in merged_ex.items():
                if not isinstance(g, dict):
                    continue
                ob, om, ol = _ov_code(g.get("overrideBlink")), _ov_code(g.get("overrideMouth")), _ov_code(g.get("overrideLookAt"))
                if ob or om or ol:
                    scene.expr_meta[str(ek)] = (ob, om, ol)
                for b in g.get("morphTargetBinds") or []:
                    if isinstance(b, dict) and isinstance(b.get("node"), int) and isinstance(b.get("index"), int):
                        scene.exprs.setdefault(str(ek), []).append(
                            ExprBind(int(b["node"]), -1, int(b["index"]), float(b.get("weight", 1.0)))
                        )
        if isinstance(ext.get("VRM"), dict):
            bsg = (ext["VRM"].get("blendShapeMaster") or {}).get("blendShapeGroups") or []
            for g in bsg:
                if not isinstance(g, dict):
                    continue
                pn = str(g.get("presetName") or "")
                rk = (pn if pn and pn != "unknown" else str(g.get("name") or "")).lower()
                ek = _VRM0_EXPR_MAP.get(rk, rk)
                if not ek:
                    continue
                for b in g.get("binds") or []:
                    if isinstance(b, dict) and isinstance(b.get("mesh"), int) and isinstance(b.get("index"), int):
                        rw = float(b.get("weight", 1.0))
                        w = rw * 0.01 if rw > 1.0 else rw
                        scene.exprs.setdefault(ek, []).append(ExprBind(-1, int(b["mesh"]), int(b["index"]), w))

        # Determine max vertex count for unskinned meshes to allocate one small shared dummy
        raw_meshes = gltf.get("meshes") or []
        max_unskinned_vc = 4
        for nd in scene.nodes:
            if nd.mesh < 0 or nd.mesh >= len(raw_meshes):
                continue
            if nd.skin < 0:
                for p in raw_meshes[nd.mesh].get("primitives") or []:
                    pa = (p.get("attributes") or {}).get("POSITION")
                    if isinstance(pa, int):
                        max_unskinned_vc = max(max_unskinned_vc, int(gltf["accessors"][pa]["count"]))

        _create_shared_dummies(ctx, scene, max_unskinned_vc)

        # 4) Embedded Images & Textures (GDI+ BGRA8 direct upload)
        img_srvs: list[int] = []
        for im in gltf.get("images") or []:
            srv_ptr = 0
            bv_idx = im.get("bufferView") if isinstance(im, dict) else None
            if isinstance(bv_idx, int):
                try:
                    _, bo, bl = _check_bv(gltf, bin_mv.nbytes, bv_idx)
                    decoded = ctx.gdiplus.decode_image_to_bgra(bin_mv[bo : bo + bl])
                    if decoded is not None:
                        iw, ih, pixels = decoded
                        tex, srv = ctx.create_texture2d_srv(
                            iw, ih, DXGI_FORMAT_B8G8R8A8_UNORM, iw * 4, pixels, usage=D3D11_USAGE_IMMUTABLE
                        )
                        scene._owned_texs.append(tex)
                        scene._owned_srvs.append(srv)
                        srv_ptr = srv
                except Exception:
                    srv_ptr = 0
            img_srvs.append(srv_ptr)

        tex_srvs: list[int] = []
        for t in gltf.get("textures") or []:
            src = t.get("source") if isinstance(t, dict) else None
            if isinstance(src, int) and 0 <= src < len(img_srvs) and img_srvs[src]:
                tex_srvs.append(img_srvs[src])
            else:
                tex_srvs.append(scene.white_srv)

        # 5) Materials (VRM 1.0 VRMC_materials_mtoon & VRM 0.x materialProperties)
        v0_props = ((ext.get("VRM") or {}).get("materialProperties") or []) if isinstance(ext.get("VRM"), dict) else []
        for mi, m in enumerate(gltf.get("materials") or []):
            pbr = (m.get("pbrMetallicRoughness") or {}) if isinstance(m, dict) else {}
            bc = pbr.get("baseColorFactor") or [1.0, 1.0, 1.0, 1.0]
            base_col = (float(bc[0]), float(bc[1]), float(bc[2]), float(bc[3] if len(bc) > 3 else 1.0))
            bct = pbr.get("baseColorTexture")
            ti = int(bct["index"]) if isinstance(bct, dict) and isinstance(bct.get("index"), int) else -1
            sc = [0.78, 0.74, 0.84]
            rc = [0.22, 0.28, 0.42]
            tn = 0.72
            sh = -0.05
            ds = bool(m.get("doubleSided", False)) if isinstance(m, dict) else False
            am_str = str(m.get("alphaMode") or "OPAQUE") if isinstance(m, dict) else "OPAQUE"
            ac = float(m.get("alphaCutoff", 0.5)) if isinstance(m, dict) else 0.5

            mt = ((m.get("extensions") or {}).get("VRMC_materials_mtoon") or {}) if isinstance(m, dict) else {}
            if isinstance(mt, dict):
                if isinstance(mt.get("shadeColorFactor"), list) and len(mt["shadeColorFactor"]) >= 3:
                    sc = [float(v) for v in mt["shadeColorFactor"][:3]]
                if isinstance(mt.get("shadingToonyFactor"), (int, float)):
                    tn = float(mt["shadingToonyFactor"])
                if isinstance(mt.get("shadingShiftFactor"), (int, float)):
                    sh = float(mt["shadingShiftFactor"])
                if isinstance(mt.get("parametricRimColorFactor"), list) and len(mt["parametricRimColorFactor"]) >= 3:
                    rc = [float(v) for v in mt["parametricRimColorFactor"][:3]]

            if mi < len(v0_props) and isinstance(v0_props[mi], dict):
                v0 = v0_props[mi]
                vp = v0.get("vectorProperties") or {}
                tp = v0.get("textureProperties") or {}
                fp = v0.get("floatProperties") or {}
                if isinstance(vp.get("_ShadeColor"), list) and len(vp["_ShadeColor"]) >= 3:
                    sc = [float(v) for v in vp["_ShadeColor"][:3]]
                if isinstance(vp.get("_RimColor"), list) and len(vp["_RimColor"]) >= 3:
                    rc = [float(v) for v in vp["_RimColor"][:3]]
                if ti < 0 and isinstance(tp.get("_MainTex"), int):
                    ti = int(tp["_MainTex"])
                if fp.get("_CullMode") == 0:
                    ds = True
                bm = fp.get("_BlendMode")
                if bm == 1:
                    am_str = "MASK"
                elif bm in (2, 3):
                    am_str = "BLEND"

            am = 2 if am_str == "BLEND" else (1 if am_str == "MASK" else 0)
            srv = tex_srvs[ti] if (0 <= ti < len(tex_srvs)) else scene.white_srv
            scene.materials.append(
                GpuMaterial(
                    base_color=base_col,
                    shade_color=(sc[0], sc[1], sc[2]),
                    rim_color=(rc[0], rc[1], rc[2]),
                    shading_toony=tn,
                    shading_shift=sh,
                    double_sided=ds,
                    alpha_mode=am,
                    alpha_cutoff=ac,
                    tex_srv=srv,
                )
            )
        default_mat_idx = len(scene.materials)
        scene.materials.append(GpuMaterial(tex_srv=scene.white_srv))

        # 6) Skins (Texture2D<float4> 4 x N_joints, D3D11_USAGE_DEFAULT updated via UpdateSubresource)
        for s in gltf.get("skins") or []:
            joints = [int(j) for j in (s.get("joints") or [])]
            if len(joints) > MAX_SKIN_JOINTS:
                raise ValueError(f"Skin joint count exceeds {MAX_SKIN_JOINTS}")
            ibms: list[list[float]] = []
            ibm_acc = s.get("inverseBindMatrices")
            if isinstance(ibm_acc, int):
                flat = _read_f32_array(gltf, bin_mv, ibm_acc)
                for ji in range(len(joints)):
                    o = ji * 16
                    ibms.append(list(flat[o : o + 16]))
            else:
                for _ in range(len(joints)):
                    ibms.append([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1])
            h = max(1, len(joints))
            gpu_buf = bytearray(h * 64)
            id_pack = struct.pack("<16f", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
            for ji in range(h):
                gpu_buf[ji * 64 : (ji + 1) * 64] = id_pack
            jtex, jsrv = ctx.create_texture2d_srv(
                4, h, DXGI_FORMAT_R32G32B32A32_FLOAT, 4 * 16, gpu_buf, usage=D3D11_USAGE_DEFAULT
            )
            scene._owned_texs.append(jtex)
            scene._owned_srvs.append(jsrv)
            scene.skins.append(SkinData(joints=joints, ibms=ibms, tex=jtex, srv=jsrv, gpu_buf=gpu_buf))

        # 7) Meshes & GPU Morph Delta Textures
        bx0 = by0 = bz0 = 1e9
        bx1 = by1 = bz1 = -1e9
        for nd in scene.nodes:
            if nd.mesh < 0 or nd.mesh >= len(raw_meshes):
                continue
            for p in raw_meshes[nd.mesh].get("primitives") or []:
                if p.get("mode", 4) != 4:
                    continue
                at = p.get("attributes") or {}
                pos_acc = at.get("POSITION")
                if not isinstance(pos_acc, int):
                    continue
                pos = _read_f32_array(gltf, bin_mv, pos_acc)
                vc = len(pos) // 3
                if vc <= 0:
                    continue

                # Accumulate bounding box from accessor min/max or strided sample
                pa_obj = gltf["accessors"][pos_acc]
                if isinstance(pa_obj.get("min"), list) and isinstance(pa_obj.get("max"), list):
                    mn, mx = pa_obj["min"], pa_obj["max"]
                    bx0 = min(bx0, float(mn[0])); by0 = min(by0, float(mn[1])); bz0 = min(bz0, float(mn[2]))
                    bx1 = max(bx1, float(mx[0])); by1 = max(by1, float(mx[1])); bz1 = max(bz1, float(mx[2]))
                else:
                    step = max(3, (len(pos) // 600) * 3)
                    for k in range(0, len(pos), step):
                        bx0 = min(bx0, pos[k]); by0 = min(by0, pos[k + 1]); bz0 = min(bz0, pos[k + 2])
                        bx1 = max(bx1, pos[k]); by1 = max(by1, pos[k + 1]); bz1 = max(bz1, pos[k + 2])

                idx_arr: array.array | None = None
                ib_ptr = 0
                if isinstance(p.get("indices"), int):
                    idx_arr = _read_u32_array(gltf, bin_mv, int(p["indices"]))
                    ib_ptr = ctx.create_buffer(
                        len(idx_arr) * 4, D3D11_BIND_INDEX_BUFFER, usage=D3D11_USAGE_IMMUTABLE, init_data=idx_arr
                    )
                    scene._owned_bufs.append(ib_ptr)

                if isinstance(at.get("NORMAL"), int):
                    norm = _read_f32_array(gltf, bin_mv, int(at["NORMAL"]))
                else:
                    norm = _compute_normals(pos, idx_arr)

                if isinstance(at.get("TEXCOORD_0"), int):
                    uv = _read_f32_array(gltf, bin_mv, int(at["TEXCOORD_0"]))
                else:
                    uv = array.array("f", [0.0] * (vc * 2))

                pos_vb = ctx.create_buffer(vc * 12, D3D11_BIND_VERTEX_BUFFER, usage=D3D11_USAGE_IMMUTABLE, init_data=pos)
                norm_vb = ctx.create_buffer(vc * 12, D3D11_BIND_VERTEX_BUFFER, usage=D3D11_USAGE_IMMUTABLE, init_data=norm)
                uv_vb = ctx.create_buffer(vc * 8, D3D11_BIND_VERTEX_BUFFER, usage=D3D11_USAGE_IMMUTABLE, init_data=uv)
                scene._owned_bufs.extend([pos_vb, norm_vb, uv_vb])

                skin_idx = -1
                joints_vb = scene.dummy_joints_vb
                weights_vb = scene.dummy_weights_vb
                if nd.skin >= 0 and isinstance(at.get("JOINTS_0"), int) and isinstance(at.get("WEIGHTS_0"), int):
                    j_u16 = _read_u16_array(gltf, bin_mv, int(at["JOINTS_0"]))
                    w_f32 = _read_f32_array(gltf, bin_mv, int(at["WEIGHTS_0"]))
                    joints_vb = ctx.create_buffer(vc * 8, D3D11_BIND_VERTEX_BUFFER, usage=D3D11_USAGE_IMMUTABLE, init_data=j_u16)
                    weights_vb = ctx.create_buffer(vc * 16, D3D11_BIND_VERTEX_BUFFER, usage=D3D11_USAGE_IMMUTABLE, init_data=w_f32)
                    scene._owned_bufs.extend([joints_vb, weights_vb])
                    skin_idx = nd.skin

                raw_targets = p.get("targets") or []
                slot_map = _prioritize_morph_targets(gltf, scene.exprs, nd.idx, nd.mesh, len(raw_targets))
                m_tex, m_srv, m_rows = _build_morph_delta_texture(ctx, scene, gltf, bin_mv, raw_targets, slot_map, vc)

                mat_idx = int(p["material"]) if isinstance(p.get("material"), int) and 0 <= int(p["material"]) < default_mat_idx else default_mat_idx
                i_cnt = len(idx_arr) if idx_arr is not None else vc
                scene.total_tris += i_cnt // 3
                scene.total_verts += vc
                scene.primitives.append(
                    GpuPrimitive(
                        node_idx=nd.idx,
                        mesh_idx=nd.mesh,
                        skin_idx=skin_idx,
                        mat_idx=mat_idx,
                        vert_count=vc,
                        index_count=i_cnt,
                        pos_vb=pos_vb,
                        norm_vb=norm_vb,
                        uv_vb=uv_vb,
                        joints_vb=joints_vb,
                        weights_vb=weights_vb,
                        ib=ib_ptr,
                        morph_tex=m_tex,
                        morph_srv=m_srv,
                        morph_rows_per_slot=m_rows,
                        morph_slot_map=slot_map,
                        morph_weights=[0.0] * len(raw_targets),
                        target_count=len(raw_targets),
                    )
                )

        # Render OPAQUE/MASK first, BLEND last for clean Premultiplied Alpha compositing
        scene.primitives.sort(key=lambda pr: 1 if scene.materials[pr.mat_idx].alpha_mode == 2 else 0)
        if bx0 < bx1:
            scene.bbox_min = [bx0, by0, bz0]
            scene.bbox_max = [bx1, by1, bz1]
        _compute_auto_frame(scene, aspect=aspect)

        # Explicitly release parsing references, GDI+ codec cache & DXGI upload heaps for < 75 MB budget
        del bin_mv, gltf, raw_meshes, raw_nodes, img_srvs, tex_srvs
        ctx.release_gdiplus()
        ctx.trim_gpu_memory()
        gc.collect()
        return scene
    except Exception:
        scene.close()
        raise


def load_vrm_from_file(ctx: D3D11DCompContext, path: str | Path, *, aspect: float = 0.72) -> VrmGpuScene:
    with open(Path(path), "rb") as fh:
        mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            return load_vrm_from_bytes(ctx, mm, aspect=aspect)
        finally:
            mm.close()
            gc.collect()


# ---------------------------------------------------------------------------
# Built-in Procedural 3D Fallback Humanoid Avatar (Zero External Assets)
# ---------------------------------------------------------------------------
def _append_box(
    pos: list[float],
    norm: list[float],
    uv: list[float],
    joints: list[int],
    weights: list[float],
    idx: list[int],
    cx: float,
    cy: float,
    cz: float,
    hx: float,
    hy: float,
    hz: float,
    joint_id: int,
) -> None:
    faces = [
        ((0, 0, 1), [(-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz)]),
        ((0, 0, -1), [(hx, -hy, -hz), (-hx, -hy, -hz), (-hx, hy, -hz), (hx, hy, -hz)]),
        ((1, 0, 0), [(hx, -hy, hz), (hx, -hy, -hz), (hx, hy, -hz), (hx, hy, hz)]),
        ((-1, 0, 0), [(-hx, -hy, -hz), (-hx, -hy, hz), (-hx, hy, hz), (-hx, hy, -hz)]),
        ((0, 1, 0), [(-hx, hy, hz), (hx, hy, hz), (hx, hy, -hz), (-hx, hy, -hz)]),
        ((0, -1, 0), [(-hx, -hy, -hz), (hx, -hy, -hz), (hx, -hy, hz), (-hx, -hy, hz)]),
    ]
    uvs = [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]
    for (nx, ny, nz), corners in faces:
        base = len(pos) // 3
        for (vx, vy, vz), (u, v) in zip(corners, uvs):
            pos.extend([cx + vx, cy + vy, cz + vz])
            norm.extend([nx, ny, nz])
            uv.extend([u, v])
            joints.extend([joint_id, 0, 0, 0])
            weights.extend([1.0, 0.0, 0.0, 0.0])
        idx.extend([base, base + 1, base + 2, base, base + 2, base + 3])


def build_procedural_fallback_glb() -> bytes:
    """Build an in-memory valid VRM 1.0 GLB humanoid (head, torso, arms, eyes, mouth morphs)."""
    pos: list[float] = []
    norm: list[float] = []
    uv: list[float] = []
    joints: list[int] = []
    weights: list[float] = []
    idx: list[int] = []

    # Joint 0: hips (0, 0.85, 0)
    # Joint 1: chest (0, 1.08, 0)
    # Joint 2: head (0, 1.38, 0)
    # Joint 3: leftUpperArm (-0.22, 1.24, 0)
    # Joint 4: rightUpperArm (0.22, 1.24, 0)
    _append_box(pos, norm, uv, joints, weights, idx, 0.0, 0.45, 0.0, 0.14, 0.40, 0.10, 0)   # legs/hips
    _append_box(pos, norm, uv, joints, weights, idx, 0.0, 1.06, 0.0, 0.17, 0.22, 0.11, 1)   # torso
    _append_box(pos, norm, uv, joints, weights, idx, -0.25, 1.02, 0.0, 0.06, 0.22, 0.06, 3) # L arm
    _append_box(pos, norm, uv, joints, weights, idx, 0.25, 1.02, 0.0, 0.06, 0.22, 0.06, 4)  # R arm
    _append_box(pos, norm, uv, joints, weights, idx, 0.0, 1.44, 0.0, 0.16, 0.17, 0.15, 2)   # head

    # Eyes (track vertex indices for blink morph)
    eye_start = len(pos) // 3
    _append_box(pos, norm, uv, joints, weights, idx, -0.06, 1.46, 0.155, 0.025, 0.025, 0.01, 2)
    _append_box(pos, norm, uv, joints, weights, idx, 0.06, 1.46, 0.155, 0.025, 0.025, 0.01, 2)
    eye_end = len(pos) // 3

    # Mouth (track vertex indices for aa/ih/ou/ee/oh/happy morphs)
    mouth_start = len(pos) // 3
    _append_box(pos, norm, uv, joints, weights, idx, 0.0, 1.37, 0.156, 0.038, 0.012, 0.01, 2)
    mouth_end = len(pos) // 3

    vc = len(pos) // 3

    def _make_morph(v_range: range, dx: float, dy: float, dz: float) -> bytes:
        arr = array.array("f", [0.0] * (vc * 3))
        for vi in v_range:
            arr[vi * 3] = dx
            arr[vi * 3 + 1] = dy
            arr[vi * 3 + 2] = dz
        return arr.tobytes()

    morph_blobs = [
        _make_morph(range(mouth_start, mouth_end), 0.0, -0.035, 0.015),  # 0: aa
        _make_morph(range(mouth_start, mouth_end), 0.018, -0.012, 0.01), # 1: ih
        _make_morph(range(mouth_start, mouth_end), -0.01, -0.025, 0.02), # 2: ou
        _make_morph(range(mouth_start, mouth_end), 0.022, -0.018, 0.01), # 3: ee
        _make_morph(range(mouth_start, mouth_end), 0.0, -0.028, 0.022),  # 4: oh
        _make_morph(range(eye_start, eye_end), 0.0, -0.022, -0.005),     # 5: blink
        _make_morph(range(mouth_start, mouth_end), 0.015, 0.018, 0.012), # 6: happy
    ]

    # Inverse bind matrices for 5 joints (translations negated)
    j_pos = [
        (0.0, 0.85, 0.0),
        (0.0, 1.08, 0.0),
        (0.0, 1.38, 0.0),
        (-0.22, 1.24, 0.0),
        (0.22, 1.24, 0.0),
    ]
    ibms = array.array("f")
    for jx, jy, jz in j_pos:
        ibms.extend([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -jx, -jy, -jz, 1])

    chunks: list[bytes] = [
        array.array("f", pos).tobytes(),
        array.array("f", norm).tobytes(),
        array.array("f", uv).tobytes(),
        array.array("H", joints).tobytes(),
        array.array("f", weights).tobytes(),
        array.array("I", idx).tobytes(),
        ibms.tobytes(),
        *morph_blobs,
    ]
    bvs: list[dict[str, Any]] = []
    bin_parts: list[bytes] = []
    off = 0
    for ch in chunks:
        pad = (-len(ch)) % 4
        bvs.append({"buffer": 0, "byteOffset": off, "byteLength": len(ch)})
        bin_parts.append(ch + (b"\x00" * pad))
        off += len(ch) + pad
    bin_bytes = b"".join(bin_parts)

    accessors: list[dict[str, Any]] = [
        {"bufferView": 0, "componentType": 5126, "count": vc, "type": "VEC3", "min": [-0.31, 0.05, -0.15], "max": [0.31, 1.61, 0.17]},
        {"bufferView": 1, "componentType": 5126, "count": vc, "type": "VEC3"},
        {"bufferView": 2, "componentType": 5126, "count": vc, "type": "VEC2"},
        {"bufferView": 3, "componentType": 5123, "count": vc, "type": "VEC4"},
        {"bufferView": 4, "componentType": 5126, "count": vc, "type": "VEC4"},
        {"bufferView": 5, "componentType": 5125, "count": len(idx), "type": "SCALAR"},
        {"bufferView": 6, "componentType": 5126, "count": 5, "type": "MAT4"},
    ]
    for mi in range(len(morph_blobs)):
        accessors.append({"bufferView": 7 + mi, "componentType": 5126, "count": vc, "type": "VEC3"})

    gltf = {
        "asset": {"version": "2.0", "generator": "reverie-procedural-3d-fallback"},
        "scene": 0,
        "scenes": [{"nodes": [0, 5]}],
        "nodes": [
            {"name": "Hips", "translation": [0.0, 0.85, 0.0], "children": [1]},
            {"name": "Chest", "translation": [0.0, 0.23, 0.0], "children": [2, 3, 4]},
            {"name": "Head", "translation": [0.0, 0.30, 0.0]},
            {"name": "LeftUpperArm", "translation": [-0.22, 0.16, 0.0]},
            {"name": "RightUpperArm", "translation": [0.22, 0.16, 0.0]},
            {"name": "BodyMesh", "mesh": 0, "skin": 0},
        ],
        "skins": [{"joints": [0, 1, 2, 3, 4], "inverseBindMatrices": 6}],
        "materials": [
            {
                "name": "ProceduralMToon",
                "pbrMetallicRoughness": {"baseColorFactor": [0.84, 0.88, 0.98, 1.0]},
                "alphaMode": "OPAQUE",
                "extensions": {
                    "VRMC_materials_mtoon": {
                        "shadeColorFactor": [0.58, 0.64, 0.82],
                        "shadingToonyFactor": 0.8,
                        "shadingShiftFactor": -0.05,
                        "parametricRimColorFactor": [0.35, 0.55, 0.95],
                    }
                },
            }
        ],
        "meshes": [
            {
                "name": "FallbackAvatar",
                "primitives": [
                    {
                        "attributes": {
                            "POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2,
                            "JOINTS_0": 3, "WEIGHTS_0": 4,
                        },
                        "indices": 5,
                        "material": 0,
                        "targets": [{"POSITION": 7 + mi} for mi in range(len(morph_blobs))],
                    }
                ],
            }
        ],
        "buffers": [{"byteLength": len(bin_bytes)}],
        "bufferViews": bvs,
        "accessors": accessors,
        "extensionsUsed": ["VRMC_vrm", "VRMC_materials_mtoon"],
        "extensions": {
            "VRMC_vrm": {
                "specVersion": "1.0",
                "humanoid": {
                    "humanBones": {
                        "hips": {"node": 0},
                        "chest": {"node": 1},
                        "head": {"node": 2},
                        "leftUpperArm": {"node": 3},
                        "rightUpperArm": {"node": 4},
                    }
                },
                "expressions": {
                    "preset": {
                        "aa": {"morphTargetBinds": [{"node": 5, "index": 0, "weight": 1.0}]},
                        "ih": {"morphTargetBinds": [{"node": 5, "index": 1, "weight": 1.0}]},
                        "ou": {"morphTargetBinds": [{"node": 5, "index": 2, "weight": 1.0}]},
                        "ee": {"morphTargetBinds": [{"node": 5, "index": 3, "weight": 1.0}]},
                        "oh": {"morphTargetBinds": [{"node": 5, "index": 4, "weight": 1.0}]},
                        "blink": {"morphTargetBinds": [{"node": 5, "index": 5, "weight": 1.0}]},
                        "happy": {"morphTargetBinds": [{"node": 5, "index": 6, "weight": 1.0}]},
                        "relaxed": {"morphTargetBinds": [{"node": 5, "index": 6, "weight": 0.6}]},
                    }
                },
            }
        },
    }

    j_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    j_pad = (-len(j_bytes)) % 4
    j_chunk = j_bytes + (b" " * j_pad)
    total_len = 12 + 8 + len(j_chunk) + 8 + len(bin_bytes)
    header = struct.pack("<3I", GLB_MAGIC, 2, total_len)
    return (
        header
        + struct.pack("<2I", len(j_chunk), CHUNK_JSON)
        + j_chunk
        + struct.pack("<2I", len(bin_bytes), CHUNK_BIN)
        + bin_bytes
    )


def load_procedural_fallback_scene(ctx: D3D11DCompContext, *, aspect: float = 0.72) -> VrmGpuScene:
    scene = load_vrm_from_bytes(ctx, build_procedural_fallback_glb(), aspect=aspect)
    scene.is_procedural_fallback = True
    return scene
