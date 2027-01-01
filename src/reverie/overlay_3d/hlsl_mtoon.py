"""HLSL Shader Model 5.0 (vs_5_0 / ps_5_0) Premultiplied-Alpha MToon & 2D HUD Quad shaders.

Features:
  - GPU vertex morph target blending via `SV_VertexID` + `Texture2D<float4>` (`R32G32B32A32_FLOAT`),
    up to 16 active morphs per draw call (0 Python vertex loops per frame).
  - GPU 4-bone skinning via `Texture2D<float4>` (`4 x N_joints`, up to 1024 joints).
  - MToon toon shading, hemisphere ambient, Fresnel rim light, `MASK` alpha clip, and
    Premultiplied Alpha output (`float4(rgb * outA, outA)`) for zero-fringe DirectComposition.
  - Lightweight 2D Premultiplied-Alpha textured quad shader for speech bubble & embodied_state pill.
  - Right-handed D3D11 `[0, 1]` depth perspective projection & look-at math helpers.
"""

from __future__ import annotations

import math
import struct
from typing import Sequence

from reverie.overlay_3d.d3d11_dcomp import (
    D3D11_BIND_CONSTANT_BUFFER,
    D3D11_CPU_ACCESS_WRITE,
    D3D11_INPUT_ELEMENT_DESC,
    D3D11_INPUT_PER_VERTEX_DATA,
    D3D11_USAGE_DYNAMIC,
    DXGI_FORMAT_R16G16B16A16_UINT,
    DXGI_FORMAT_R32G32_FLOAT,
    DXGI_FORMAT_R32G32B32_FLOAT,
    DXGI_FORMAT_R32G32B32A32_FLOAT,
    D3D11DCompContext,
    com_release,
    compile_hlsl,
)

MORPH_TEX_WIDTH = 2048
MAX_ACTIVE_MORPHS = 16
MAX_MORPH_SLOTS = 32

# ---------------------------------------------------------------------------
# MToon HLSL Shader Source (vs_5_0 / ps_5_0)
# ---------------------------------------------------------------------------
MTOON_VS_HLSL = """
cbuffer FrameCB : register(b0)
{
    row_major float4x4 u_vp;
    row_major float4x4 u_model;
    float4 u_lightDir;
    float4 u_camPos;
    uint4 u_skinMorph;      // x=skinned, y=jointCount, z=activeMorphCount, w=morphRowsPerSlot
    float4 u_morphSlots[16]; // x=slotIndex, y=weight, z=0, w=0
};

Texture2D<float4> g_jointTex : register(t0);
Texture2D<float4> g_morphTex : register(t1);

struct VSIn
{
    float3 pos : POSITION;
    float3 norm : NORMAL;
    float2 uv : TEXCOORD0;
    uint4 joints : BLENDINDICES;
    float4 weights : BLENDWEIGHT;
    uint vid : SV_VertexID;
};

struct VSOut
{
    float4 svPos : SV_POSITION;
    float3 worldPos : TEXCOORD0;
    float3 worldNorm : TEXCOORD1;
    float2 uv : TEXCOORD2;
};

float4x4 FetchJoint(uint idx, uint maxJ)
{
    uint j = min(idx, maxJ);
    float4 c0 = g_jointTex.Load(int3(0, (int)j, 0));
    float4 c1 = g_jointTex.Load(int3(1, (int)j, 0));
    float4 c2 = g_jointTex.Load(int3(2, (int)j, 0));
    float4 c3 = g_jointTex.Load(int3(3, (int)j, 0));
    return float4x4(c0, c1, c2, c3);
}

VSOut main(VSIn inp)
{
    float3 p = inp.pos;
    uint mCnt = min(u_skinMorph.z, 16u);
    uint rowsPerSlot = max(1u, u_skinMorph.w);
    if (mCnt > 0u)
    {
        uint vCol = inp.vid & 2047u;
        uint vRow = inp.vid >> 11u;
        [loop]
        for (uint k = 0u; k < mCnt; ++k)
        {
            uint slot = (uint)(u_morphSlots[k].x + 0.5);
            float w = u_morphSlots[k].y;
            float3 d = g_morphTex.Load(int3((int)vCol, (int)(slot * rowsPerSlot + vRow), 0)).xyz;
            p += d * w;
        }
    }

    float4x4 M = u_model;
    if (u_skinMorph.x != 0u && u_skinMorph.y > 0u)
    {
        float4 w = inp.weights;
        float s = w.x + w.y + w.z + w.w;
        if (s > 1e-5)
        {
            w /= s;
            uint maxJ = u_skinMorph.y - 1u;
            M = FetchJoint(inp.joints.x, maxJ) * w.x
              + FetchJoint(inp.joints.y, maxJ) * w.y
              + FetchJoint(inp.joints.z, maxJ) * w.z
              + FetchJoint(inp.joints.w, maxJ) * w.w;
        }
    }

    float4 wp = mul(float4(p, 1.0), M);
    float3 wn = mul(inp.norm, (float3x3)M);
    float nLen = length(wn);
    wn = (nLen > 1e-6) ? (wn / nLen) : float3(0.0, 1.0, 0.0);

    VSOut o;
    o.worldPos = wp.xyz;
    o.worldNorm = wn;
    o.uv = inp.uv;
    o.svPos = mul(wp, u_vp);
    return o;
}
"""

MTOON_PS_HLSL = """
cbuffer FrameCB : register(b0)
{
    row_major float4x4 u_vp;
    row_major float4x4 u_model;
    float4 u_lightDir;
    float4 u_camPos;
    uint4 u_skinMorph;
    float4 u_morphSlots[16];
};

cbuffer MatCB : register(b1)
{
    float4 u_baseColor;
    float4 u_shadeColor;   // xyz = shadeColor, w = shadingToony
    float4 u_rimColor;     // xyz = rimColor, w = shadingShift
    float4 u_alphaParams;  // x = alphaMode (0=OPAQUE,1=MASK,2=BLEND), y = alphaCutoff, z = globalOpacity, w = 0
};

Texture2D g_baseTex : register(t0);
SamplerState g_baseSamp : register(s0);

struct PSIn
{
    float4 svPos : SV_POSITION;
    float3 worldPos : TEXCOORD0;
    float3 worldNorm : TEXCOORD1;
    float2 uv : TEXCOORD2;
    bool isFrontFace : SV_IsFrontFace;
};

float4 main(PSIn inp) : SV_TARGET
{
    float4 c = g_baseTex.Sample(g_baseSamp, inp.uv) * u_baseColor;
    int alphaMode = (int)(u_alphaParams.x + 0.5);
    if (alphaMode == 1)
    {
        clip(c.a - u_alphaParams.y);
    }

    float3 N = normalize(inp.isFrontFace ? inp.worldNorm : -inp.worldNorm);
    float3 L = normalize(u_lightDir.xyz);
    float3 V = normalize(u_camPos.xyz - inp.worldPos);

    float toony = saturate(u_shadeColor.w);
    float shift = u_rimColor.w;
    float f = lerp(0.45, 0.06, toony);
    float lit = smoothstep(shift - f, shift + f, dot(N, L));

    float3 hemi = lerp(float3(0.86, 0.88, 0.96), float3(1.03, 1.01, 0.98), N.y * 0.5 + 0.5);
    float3 rgb = lerp(c.rgb * u_shadeColor.xyz, c.rgb, lit) * hemi;
    float rim = pow(saturate(1.0 - max(dot(N, V), 0.0)), 3.6) * (0.28 + 0.45 * lit);
    rgb += u_rimColor.xyz * rim;

    float globalOp = saturate(u_alphaParams.z);
    float outA = (alphaMode == 2) ? saturate(c.a * globalOp) : globalOp;
    return float4(rgb * outA, outA);
}
"""

# ---------------------------------------------------------------------------
# 2D Full-Screen Premultiplied-Alpha HUD Overlay Quad Shader (Speech + Pill)
# ---------------------------------------------------------------------------
HUD_QUAD_VS_HLSL = """
struct VSOut
{
    float4 pos : SV_POSITION;
    float2 uv : TEXCOORD0;
};

VSOut main(uint vid : SV_VertexID)
{
    float2 p;
    float2 u;
    if (vid == 0u)      { p = float2(-1.0,  1.0); u = float2(0.0, 0.0); }
    else if (vid == 1u) { p = float2( 3.0,  1.0); u = float2(2.0, 0.0); }
    else                { p = float2(-1.0, -3.0); u = float2(0.0, 2.0); }
    VSOut o;
    o.pos = float4(p, 0.0, 1.0);
    o.uv = u;
    return o;
}
"""

HUD_QUAD_PS_HLSL = """
cbuffer HudCB : register(b0)
{
    float4 u_hudOpacity; // x = globalOpacity
};

Texture2D g_hudTex : register(t0);
SamplerState g_hudSamp : register(s0);

struct PSIn
{
    float4 pos : SV_POSITION;
    float2 uv : TEXCOORD0;
};

float4 main(PSIn inp) : SV_TARGET
{
    float4 c = g_hudTex.Sample(g_hudSamp, inp.uv);
    float op = saturate(u_hudOpacity.x);
    return c * op;
}
"""


# ---------------------------------------------------------------------------
# D3D11 Right-Handed Matrix Math Helpers (Column-Major 16-float lists)
# ---------------------------------------------------------------------------
def m4_perspective_d3d_rh(fov_y_rad: float, aspect: float, z_near: float, z_far: float) -> list[float]:
    """Right-handed perspective projection mapping camera `-Z` to D3D11 NDC `[0, 1]`."""
    k = 1.0 / math.tan(fov_y_rad * 0.5)
    asp = max(1e-4, float(aspect))
    nf = 1.0 / (z_near - z_far)
    return [
        k / asp, 0.0, 0.0, 0.0,
        0.0, k, 0.0, 0.0,
        0.0, 0.0, z_far * nf, -1.0,
        0.0, 0.0, z_far * z_near * nf, 0.0,
    ]


def m4_look_at_rh(eye: Sequence[float], target: Sequence[float], up: Sequence[float] = (0.0, 1.0, 0.0)) -> list[float]:
    """Right-handed LookAt matrix in column-major order matching `vrm_webgl_lite.js`."""
    zx = eye[0] - target[0]
    zy = eye[1] - target[1]
    zz = eye[2] - target[2]
    zl = math.sqrt(zx * zx + zy * zy + zz * zz) or 1.0
    zx /= zl
    zy /= zl
    zz /= zl

    xx = up[1] * zz - up[2] * zy
    xy = up[2] * zx - up[0] * zz
    xz = up[0] * zy - up[1] * zx
    xl = math.sqrt(xx * xx + xy * xy + xz * xz) or 1.0
    xx /= xl
    xy /= xl
    xz /= xl

    yx = zy * xz - zz * xy
    yy = zz * xx - zx * xz
    yz = zx * xy - zy * xx

    return [
        xx, yx, zx, 0.0,
        xy, yy, zy, 0.0,
        xz, yz, zz, 0.0,
        -(xx * eye[0] + xy * eye[1] + xz * eye[2]),
        -(yx * eye[0] + yy * eye[1] + yz * eye[2]),
        -(zx * eye[0] + zy * eye[1] + zz * eye[2]),
        1.0,
    ]


def m4_mul_cm(a: Sequence[float], b: Sequence[float], out: list[float] | None = None) -> list[float]:
    """Column-major 4x4 matrix multiplication `out = a * b`."""
    o = out if out is not None else [0.0] * 16
    a00, a01, a02, a03 = a[0], a[1], a[2], a[3]
    a10, a11, a12, a13 = a[4], a[5], a[6], a[7]
    a20, a21, a22, a23 = a[8], a[9], a[10], a[11]
    a30, a31, a32, a33 = a[12], a[13], a[14], a[15]
    for i in range(4):
        k = i * 4
        b0, b1, b2, b3 = b[k], b[k + 1], b[k + 2], b[k + 3]
        o[k] = a00 * b0 + a10 * b1 + a20 * b2 + a30 * b3
        o[k + 1] = a01 * b0 + a11 * b1 + a21 * b2 + a31 * b3
        o[k + 2] = a02 * b0 + a12 * b1 + a22 * b2 + a32 * b3
        o[k + 3] = a03 * b0 + a13 * b1 + a23 * b2 + a33 * b3
    return o


# ---------------------------------------------------------------------------
# Constant Buffer Packers (16-byte aligned)
# ---------------------------------------------------------------------------
_FRAME_CB_STRUCT = struct.Struct("<16f16f4f4f4I64f")
_MAT_CB_STRUCT = struct.Struct("<16f")
_HUD_CB_STRUCT = struct.Struct("<4f")

FRAME_CB_BYTES = _FRAME_CB_STRUCT.size  # 432 bytes (multiple of 16)
MAT_CB_BYTES = _MAT_CB_STRUCT.size      # 64 bytes
HUD_CB_BYTES = _HUD_CB_STRUCT.size      # 16 bytes


def pack_frame_cb(
    vp: Sequence[float],
    model: Sequence[float],
    light_dir: Sequence[float],
    cam_pos: Sequence[float],
    *,
    skinned: bool,
    joint_count: int,
    active_morphs: Sequence[tuple[int, float]],
    morph_rows_per_slot: int,
) -> bytes:
    slots_flat = [0.0] * 64
    cnt = min(len(active_morphs), MAX_ACTIVE_MORPHS)
    for i in range(cnt):
        s_idx, weight = active_morphs[i]
        slots_flat[i * 4] = float(s_idx)
        slots_flat[i * 4 + 1] = float(weight)
    return _FRAME_CB_STRUCT.pack(
        *vp[:16],
        *model[:16],
        float(light_dir[0]), float(light_dir[1]), float(light_dir[2]), 0.0,
        float(cam_pos[0]), float(cam_pos[1]), float(cam_pos[2]), 0.0,
        1 if skinned else 0,
        max(0, int(joint_count)),
        cnt,
        max(1, int(morph_rows_per_slot)),
        *slots_flat,
    )


def pack_mat_cb(
    base_color: Sequence[float],
    shade_color: Sequence[float],
    rim_color: Sequence[float],
    *,
    shading_toony: float,
    shading_shift: float,
    alpha_mode: int,
    alpha_cutoff: float,
    global_opacity: float,
) -> bytes:
    return _MAT_CB_STRUCT.pack(
        float(base_color[0]), float(base_color[1]), float(base_color[2]), float(base_color[3]),
        float(shade_color[0]), float(shade_color[1]), float(shade_color[2]), float(shading_toony),
        float(rim_color[0]), float(rim_color[1]), float(rim_color[2]), float(shading_shift),
        float(alpha_mode), float(alpha_cutoff), float(global_opacity), 0.0,
    )


def pack_hud_cb(opacity: float) -> bytes:
    return _HUD_CB_STRUCT.pack(float(opacity), 0.0, 0.0, 0.0)


# ---------------------------------------------------------------------------
# Compiled Pipeline State Bundle
# ---------------------------------------------------------------------------
class MToonPipeline:
    """Owns compiled MToon + HUD shaders, input layout, states, and dynamic constant buffers."""

    def __init__(self, ctx: D3D11DCompContext) -> None:
        self.ctx = ctx
        self._closed = False
        self.vs: int = 0
        self.ps: int = 0
        self.input_layout: int = 0
        self.hud_vs: int = 0
        self.hud_ps: int = 0

        self.frame_cb: int = 0
        self.mat_cb: int = 0
        self.hud_cb: int = 0

        self.blend_premul: int = 0
        self.blend_opaque: int = 0
        self.dss_write: int = 0
        self.dss_readonly: int = 0
        self.dss_disabled: int = 0
        self.rs_cull_back: int = 0
        self.rs_cull_none: int = 0
        self.samp_linear_wrap: int = 0
        self.samp_linear_clamp: int = 0

        try:
            vs_bc = compile_hlsl(MTOON_VS_HLSL, "main", "vs_5_0", "mtoon_vs.hlsl")
            ps_bc = compile_hlsl(MTOON_PS_HLSL, "main", "ps_5_0", "mtoon_ps.hlsl")
            hud_vs_bc = compile_hlsl(HUD_QUAD_VS_HLSL, "main", "vs_5_0", "hud_vs.hlsl")
            hud_ps_bc = compile_hlsl(HUD_QUAD_PS_HLSL, "main", "ps_5_0", "hud_ps.hlsl")

            self.vs = ctx.create_vertex_shader(vs_bc)
            self.ps = ctx.create_pixel_shader(ps_bc)
            self.hud_vs = ctx.create_vertex_shader(hud_vs_bc)
            self.hud_ps = ctx.create_pixel_shader(hud_ps_bc)

            elements = [
                D3D11_INPUT_ELEMENT_DESC(b"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0, D3D11_INPUT_PER_VERTEX_DATA, 0),
                D3D11_INPUT_ELEMENT_DESC(b"NORMAL", 0, DXGI_FORMAT_R32G32B32_FLOAT, 1, 0, D3D11_INPUT_PER_VERTEX_DATA, 0),
                D3D11_INPUT_ELEMENT_DESC(b"TEXCOORD", 0, DXGI_FORMAT_R32G32_FLOAT, 2, 0, D3D11_INPUT_PER_VERTEX_DATA, 0),
                D3D11_INPUT_ELEMENT_DESC(b"BLENDINDICES", 0, DXGI_FORMAT_R16G16B16A16_UINT, 3, 0, D3D11_INPUT_PER_VERTEX_DATA, 0),
                D3D11_INPUT_ELEMENT_DESC(b"BLENDWEIGHT", 0, DXGI_FORMAT_R32G32B32A32_FLOAT, 4, 0, D3D11_INPUT_PER_VERTEX_DATA, 0),
            ]
            self.input_layout = ctx.create_input_layout(elements, vs_bc)

            self.frame_cb = ctx.create_buffer(
                FRAME_CB_BYTES, D3D11_BIND_CONSTANT_BUFFER,
                usage=D3D11_USAGE_DYNAMIC, cpu_access=D3D11_CPU_ACCESS_WRITE,
            )
            self.mat_cb = ctx.create_buffer(
                MAT_CB_BYTES, D3D11_BIND_CONSTANT_BUFFER,
                usage=D3D11_USAGE_DYNAMIC, cpu_access=D3D11_CPU_ACCESS_WRITE,
            )
            self.hud_cb = ctx.create_buffer(
                HUD_CB_BYTES, D3D11_BIND_CONSTANT_BUFFER,
                usage=D3D11_USAGE_DYNAMIC, cpu_access=D3D11_CPU_ACCESS_WRITE,
            )

            self.blend_premul = ctx.create_blend_state(premultiplied_alpha=True)
            self.blend_opaque = ctx.create_blend_state(premultiplied_alpha=False)
            self.dss_write = ctx.create_depth_stencil_state(depth_enable=True, depth_write=True)
            self.dss_readonly = ctx.create_depth_stencil_state(depth_enable=True, depth_write=False)
            self.dss_disabled = ctx.create_depth_stencil_state(depth_enable=False, depth_write=False)
            self.rs_cull_back = ctx.create_rasterizer_state(double_sided=False)
            self.rs_cull_none = ctx.create_rasterizer_state(double_sided=True)
            self.samp_linear_wrap = ctx.create_sampler_state(linear=True, clamp_uv=False)
            self.samp_linear_clamp = ctx.create_sampler_state(linear=True, clamp_uv=True)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for attr in (
            "samp_linear_clamp",
            "samp_linear_wrap",
            "rs_cull_none",
            "rs_cull_back",
            "dss_disabled",
            "dss_readonly",
            "dss_write",
            "blend_opaque",
            "blend_premul",
            "hud_cb",
            "mat_cb",
            "frame_cb",
            "input_layout",
            "hud_ps",
            "hud_vs",
            "ps",
            "vs",
        ):
            ptr = getattr(self, attr, 0)
            if ptr:
                com_release(ptr)
                setattr(self, attr, 0)
