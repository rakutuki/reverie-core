"""64-bit safe ctypes bindings for D3D11, DXGI, DirectComposition, D3DCompiler & GDI+.

Zero external pip packages (stdlib + Windows 10/11 system DLLs only):
  - d3d11.dll
  - dxgi.dll
  - d3dcompiler_47.dll
  - dcomp.dll
  - gdiplus.dll + shlwapi.dll

Supports both:
  1. Desktop DirectComposition mode (`IDXGIFactory2::CreateSwapChainForComposition` with
     `DXGI_ALPHA_MODE_PREMULTIPLIED` bound to an `IDCompositionVisual` + `IDCompositionTarget`
     on a `WS_EX_NOREDIRECTIONBITMAP` popup HWND).
  2. Headless offscreen readback mode (`offscreen_test_mode=True`) rendering into an offscreen
     `BGRA8` `ID3D11Texture2D` + `D3D11_USAGE_STAGING` readback texture with pure-Python zlib
     PNG encoding for deterministic CI and live GPU evidence captures.
"""

from __future__ import annotations

import ctypes
import math
import struct
import sys
import uuid
import zlib
from ctypes import wintypes
from typing import Any

_IS_WINDOWS = sys.platform == "win32"

# ---------------------------------------------------------------------------
# Verified COM IIDs (docs/04_STEP_3D1_D3D11_DCOMP_VRM_OVERLAY_POC_SPEC.md §3.1)
# ---------------------------------------------------------------------------
IID_IUNKNOWN_STR = "00000000-0000-0000-C000-000000000046"
IID_IDXGI_DEVICE_STR = "54ec77fa-1377-44e6-8c32-88fd5f44c84c"
IID_IDXGI_FACTORY2_STR = "50c83a1c-e072-4c48-87b0-3630fa36a6d0"
IID_ID3D11_TEXTURE2D_STR = "6f15aaf2-d208-4e89-9ab4-489535d34f9c"
IID_IDCOMPOSITION_DEVICE_STR = "C37EA93A-E7AA-450D-B16F-9746CB0407F3"
IID_IDXGI_DEVICE3_STR = "6007896c-3244-4afd-bf18-a6d3beda5023"

# ---------------------------------------------------------------------------
# D3D11 / DXGI Constants
# ---------------------------------------------------------------------------
D3D_DRIVER_TYPE_HARDWARE = 1
D3D_DRIVER_TYPE_WARP = 5

D3D11_SDK_VERSION = 7
D3D11_CREATE_DEVICE_SINGLETHREADED = 0x1
D3D11_CREATE_DEVICE_BGRA_SUPPORT = 0x20

D3D_FEATURE_LEVEL_11_1 = 0xB100
D3D_FEATURE_LEVEL_11_0 = 0xB000
D3D_FEATURE_LEVEL_10_1 = 0xA100
D3D_FEATURE_LEVEL_10_0 = 0xA000

DXGI_FORMAT_UNKNOWN = 0
DXGI_FORMAT_R32G32B32A32_FLOAT = 2
DXGI_FORMAT_R32G32B32_FLOAT = 6
DXGI_FORMAT_R16G16B16A16_UINT = 12
DXGI_FORMAT_R32G32_FLOAT = 16
DXGI_FORMAT_R32_FLOAT = 41
DXGI_FORMAT_R32_UINT = 42
DXGI_FORMAT_D24_UNORM_S8_UINT = 45
DXGI_FORMAT_R16_UINT = 57
DXGI_FORMAT_B8G8R8A8_UNORM = 87

DXGI_USAGE_RENDER_TARGET_OUTPUT = 0x20
DXGI_SCALING_STRETCH = 0
DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL = 3
DXGI_ALPHA_MODE_PREMULTIPLIED = 1

D3D11_USAGE_DEFAULT = 0
D3D11_USAGE_IMMUTABLE = 1
D3D11_USAGE_DYNAMIC = 2
D3D11_USAGE_STAGING = 3

D3D11_BIND_VERTEX_BUFFER = 0x1
D3D11_BIND_INDEX_BUFFER = 0x2
D3D11_BIND_CONSTANT_BUFFER = 0x4
D3D11_BIND_SHADER_RESOURCE = 0x8
D3D11_BIND_RENDER_TARGET = 0x20
D3D11_BIND_DEPTH_STENCIL = 0x40

D3D11_CPU_ACCESS_WRITE = 0x10000
D3D11_CPU_ACCESS_READ = 0x20000

D3D11_MAP_READ = 1
D3D11_MAP_WRITE_DISCARD = 4

D3D11_SRV_DIMENSION_TEXTURE2D = 4
D3D11_DSV_DIMENSION_TEXTURE2D = 3

D3D11_INPUT_PER_VERTEX_DATA = 0
D3D11_INPUT_PER_INSTANCE_DATA = 1

D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST = 4

D3D11_CLEAR_DEPTH = 0x1
D3D11_CLEAR_STENCIL = 0x2

D3D11_BLEND_ZERO = 1
D3D11_BLEND_ONE = 2
D3D11_BLEND_SRC_ALPHA = 5
D3D11_BLEND_INV_SRC_ALPHA = 6
D3D11_BLEND_OP_ADD = 1
D3D11_COLOR_WRITE_ENABLE_ALL = 0x0F

D3D11_DEPTH_WRITE_MASK_ZERO = 0
D3D11_DEPTH_WRITE_MASK_ALL = 1
D3D11_COMPARISON_LESS_EQUAL = 4
D3D11_COMPARISON_ALWAYS = 8
D3D11_STENCIL_OP_KEEP = 1

D3D11_FILL_SOLID = 3
D3D11_CULL_NONE = 1
D3D11_CULL_FRONT = 2
D3D11_CULL_BACK = 3

D3D11_FILTER_MIN_MAG_MIP_POINT = 0x0
D3D11_FILTER_MIN_MAG_MIP_LINEAR = 0x15
D3D11_TEXTURE_ADDRESS_WRAP = 1
D3D11_TEXTURE_ADDRESS_CLAMP = 3

D3DCOMPILE_OPTIMIZATION_LEVEL3 = 1 << 15

# GDI+ Constants
_PIXEL_FORMAT_32BPP_ARGB = 0x0026200A
_PIXEL_FORMAT_32BPP_PARGB = 0x000E200B
_IMAGE_LOCK_MODE_READ = 1
_SMOOTHING_MODE_ANTIALIAS = 4
_TEXT_RENDERING_ANTIALIAS = 4
_COMPOSITING_MODE_SOURCE_OVER = 0
_COMPOSITING_MODE_SOURCE_COPY = 1
_UNIT_PIXEL = 2
_FONT_STYLE_REGULAR = 0
_FONT_STYLE_BOLD = 1
_STRING_ALIGN_NEAR = 0
_STRING_ALIGN_CENTER = 1
_FILL_MODE_ALTERNATE = 0


class D3D11Error(RuntimeError):
    """Raised when a D3D11 / DXGI / DirectComposition / HLSL call fails."""


# ---------------------------------------------------------------------------
# 64-bit Safe ctypes Structures
# ---------------------------------------------------------------------------
class GUID(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]

    @classmethod
    def from_str(cls, text: str) -> GUID:
        raw = uuid.UUID(text).bytes_le
        return cls((ctypes.c_ubyte * 16).from_buffer_copy(raw))


IID_IUNKNOWN = GUID.from_str(IID_IUNKNOWN_STR)
IID_IDXGI_DEVICE = GUID.from_str(IID_IDXGI_DEVICE_STR)
IID_IDXGI_FACTORY2 = GUID.from_str(IID_IDXGI_FACTORY2_STR)
IID_ID3D11_TEXTURE2D = GUID.from_str(IID_ID3D11_TEXTURE2D_STR)
IID_IDCOMPOSITION_DEVICE = GUID.from_str(IID_IDCOMPOSITION_DEVICE_STR)
IID_IDXGI_DEVICE3 = GUID.from_str(IID_IDXGI_DEVICE3_STR)


class DXGI_SAMPLE_DESC(ctypes.Structure):
    _fields_ = [
        ("Count", wintypes.UINT),
        ("Quality", wintypes.UINT),
    ]


class DXGI_SWAP_CHAIN_DESC1(ctypes.Structure):
    _fields_ = [
        ("Width", wintypes.UINT),
        ("Height", wintypes.UINT),
        ("Format", wintypes.UINT),
        ("Stereo", wintypes.BOOL),
        ("SampleDesc", DXGI_SAMPLE_DESC),
        ("BufferUsage", wintypes.UINT),
        ("BufferCount", wintypes.UINT),
        ("Scaling", wintypes.UINT),
        ("SwapEffect", wintypes.UINT),
        ("AlphaMode", wintypes.UINT),
        ("Flags", wintypes.UINT),
    ]


class D3D11_BUFFER_DESC(ctypes.Structure):
    _fields_ = [
        ("ByteWidth", wintypes.UINT),
        ("Usage", wintypes.UINT),
        ("BindFlags", wintypes.UINT),
        ("CPUAccessFlags", wintypes.UINT),
        ("MiscFlags", wintypes.UINT),
        ("StructureByteStride", wintypes.UINT),
    ]


class D3D11_SUBRESOURCE_DATA(ctypes.Structure):
    _fields_ = [
        ("pSysMem", ctypes.c_void_p),
        ("SysMemPitch", wintypes.UINT),
        ("SysMemSlicePitch", wintypes.UINT),
    ]


class D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", wintypes.UINT),
        ("Height", wintypes.UINT),
        ("MipLevels", wintypes.UINT),
        ("ArraySize", wintypes.UINT),
        ("Format", wintypes.UINT),
        ("SampleDesc", DXGI_SAMPLE_DESC),
        ("Usage", wintypes.UINT),
        ("BindFlags", wintypes.UINT),
        ("CPUAccessFlags", wintypes.UINT),
        ("MiscFlags", wintypes.UINT),
    ]


class D3D11_SHADER_RESOURCE_VIEW_DESC(ctypes.Structure):
    _fields_ = [
        ("Format", wintypes.UINT),
        ("ViewDimension", wintypes.UINT),
        ("MostDetailedMip", wintypes.UINT),
        ("MipLevels", wintypes.UINT),
        ("_pad0", wintypes.UINT),
        ("_pad1", wintypes.UINT),
    ]


class D3D11_DEPTH_STENCIL_VIEW_DESC(ctypes.Structure):
    _fields_ = [
        ("Format", wintypes.UINT),
        ("ViewDimension", wintypes.UINT),
        ("Flags", wintypes.UINT),
        ("MipSlice", wintypes.UINT),
        ("_pad0", wintypes.UINT),
        ("_pad1", wintypes.UINT),
    ]


class D3D11_INPUT_ELEMENT_DESC(ctypes.Structure):
    _fields_ = [
        ("SemanticName", ctypes.c_char_p),
        ("SemanticIndex", wintypes.UINT),
        ("Format", wintypes.UINT),
        ("InputSlot", wintypes.UINT),
        ("AlignedByteOffset", wintypes.UINT),
        ("InputSlotClass", wintypes.UINT),
        ("InstanceDataStepRate", wintypes.UINT),
    ]


class D3D11_VIEWPORT(ctypes.Structure):
    _fields_ = [
        ("TopLeftX", ctypes.c_float),
        ("TopLeftY", ctypes.c_float),
        ("Width", ctypes.c_float),
        ("Height", ctypes.c_float),
        ("MinDepth", ctypes.c_float),
        ("MaxDepth", ctypes.c_float),
    ]


class D3D11_RENDER_TARGET_BLEND_DESC(ctypes.Structure):
    _fields_ = [
        ("BlendEnable", wintypes.BOOL),
        ("SrcBlend", wintypes.UINT),
        ("DestBlend", wintypes.UINT),
        ("BlendOp", wintypes.UINT),
        ("SrcBlendAlpha", wintypes.UINT),
        ("DestBlendAlpha", wintypes.UINT),
        ("BlendOpAlpha", wintypes.UINT),
        ("RenderTargetWriteMask", ctypes.c_uint8),
    ]


class D3D11_BLEND_DESC(ctypes.Structure):
    _fields_ = [
        ("AlphaToCoverageEnable", wintypes.BOOL),
        ("IndependentBlendEnable", wintypes.BOOL),
        ("RenderTarget", D3D11_RENDER_TARGET_BLEND_DESC * 8),
    ]


class D3D11_DEPTH_STENCILOP_DESC(ctypes.Structure):
    _fields_ = [
        ("StencilFailOp", wintypes.UINT),
        ("StencilDepthFailOp", wintypes.UINT),
        ("StencilPassOp", wintypes.UINT),
        ("StencilFunc", wintypes.UINT),
    ]


class D3D11_DEPTH_STENCIL_DESC(ctypes.Structure):
    _fields_ = [
        ("DepthEnable", wintypes.BOOL),
        ("DepthWriteMask", wintypes.UINT),
        ("DepthFunc", wintypes.UINT),
        ("StencilEnable", wintypes.BOOL),
        ("StencilReadMask", ctypes.c_uint8),
        ("StencilWriteMask", ctypes.c_uint8),
        ("FrontFace", D3D11_DEPTH_STENCILOP_DESC),
        ("BackFace", D3D11_DEPTH_STENCILOP_DESC),
    ]


class D3D11_RASTERIZER_DESC(ctypes.Structure):
    _fields_ = [
        ("FillMode", wintypes.UINT),
        ("CullMode", wintypes.UINT),
        ("FrontCounterClockwise", wintypes.BOOL),
        ("DepthBias", ctypes.c_int),
        ("DepthBiasClamp", ctypes.c_float),
        ("SlopeScaledDepthBias", ctypes.c_float),
        ("DepthClipEnable", wintypes.BOOL),
        ("ScissorEnable", wintypes.BOOL),
        ("MultisampleEnable", wintypes.BOOL),
        ("AntialiasedLineEnable", wintypes.BOOL),
    ]


class D3D11_SAMPLER_DESC(ctypes.Structure):
    _fields_ = [
        ("Filter", wintypes.UINT),
        ("AddressU", wintypes.UINT),
        ("AddressV", wintypes.UINT),
        ("AddressW", wintypes.UINT),
        ("MipLODBias", ctypes.c_float),
        ("MaxAnisotropy", wintypes.UINT),
        ("ComparisonFunc", wintypes.UINT),
        ("BorderColor", ctypes.c_float * 4),
        ("MinLOD", ctypes.c_float),
        ("MaxLOD", ctypes.c_float),
    ]


class D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
    _fields_ = [
        ("pData", ctypes.c_void_p),
        ("RowPitch", wintypes.UINT),
        ("DepthPitch", wintypes.UINT),
    ]


class GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", wintypes.UINT),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", wintypes.BOOL),
        ("SuppressExternalCodecs", wintypes.BOOL),
    ]


class GpRect(ctypes.Structure):
    _fields_ = [
        ("X", ctypes.c_int),
        ("Y", ctypes.c_int),
        ("Width", ctypes.c_int),
        ("Height", ctypes.c_int),
    ]


class RectF(ctypes.Structure):
    _fields_ = [
        ("X", ctypes.c_float),
        ("Y", ctypes.c_float),
        ("Width", ctypes.c_float),
        ("Height", ctypes.c_float),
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
# Pre-bound COM WINFUNCTYPE Prototypes (64-bit safe)
# ---------------------------------------------------------------------------
if _IS_WINDOWS:
    _FT_QI = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
    _FT_RELEASE = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
    _FT_BLOB_PTR = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)
    _FT_BLOB_SIZE = ctypes.WINFUNCTYPE(ctypes.c_size_t, ctypes.c_void_p)

    # ID3D11Device
    _FT_CREATE_BUFFER = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(D3D11_BUFFER_DESC),
        ctypes.POINTER(D3D11_SUBRESOURCE_DATA), ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_CREATE_TEX2D = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(D3D11_TEXTURE2D_DESC),
        ctypes.POINTER(D3D11_SUBRESOURCE_DATA), ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_CREATE_SRV = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(D3D11_SHADER_RESOURCE_VIEW_DESC), ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_CREATE_RTV = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_CREATE_DSV = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(D3D11_DEPTH_STENCIL_VIEW_DESC), ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_CREATE_IL = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(D3D11_INPUT_ELEMENT_DESC),
        wintypes.UINT, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_CREATE_SHADER = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_CREATE_BLEND = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(D3D11_BLEND_DESC),
        ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_CREATE_DSS = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(D3D11_DEPTH_STENCIL_DESC),
        ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_CREATE_RS = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(D3D11_RASTERIZER_DESC),
        ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_CREATE_SAMPLER = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(D3D11_SAMPLER_DESC),
        ctypes.POINTER(ctypes.c_void_p),
    )

    # ID3D11DeviceContext
    _FT_SET_OBJ_ARRAY = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_SET_SHADER = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
    )
    _FT_DRAW_INDEXED = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, wintypes.UINT, wintypes.UINT, ctypes.c_int,
    )
    _FT_DRAW = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
    )
    _FT_MAP = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
        wintypes.UINT, wintypes.UINT, ctypes.POINTER(D3D11_MAPPED_SUBRESOURCE),
    )
    _FT_UNMAP = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT)
    _FT_IA_SET_IL = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
    _FT_IA_SET_VBS = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT),
    )
    _FT_IA_SET_IB = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
    )
    _FT_IA_SET_TOPO = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, wintypes.UINT)
    _FT_OM_SET_RT = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
    )
    _FT_OM_SET_BLEND = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), wintypes.UINT,
    )
    _FT_OM_SET_DSS = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT)
    _FT_RS_SET_STATE = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
    _FT_RS_SET_VP = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(D3D11_VIEWPORT),
    )
    _FT_COPY_RES = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
    _FT_UPDATE_SUBRES = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
        ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
    )
    _FT_CLEAR_RTV = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float),
    )
    _FT_CLEAR_DSV = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, ctypes.c_float, ctypes.c_uint8,
    )
    _FT_VOID_NOARG = ctypes.WINFUNCTYPE(None, ctypes.c_void_p)

    # DXGI
    _FT_CREATE_SC_COMP = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(DXGI_SWAP_CHAIN_DESC1), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_SC_PRESENT = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.UINT, wintypes.UINT)
    _FT_SC_GET_BUFFER = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_SC_RESIZE = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
        wintypes.UINT, wintypes.UINT, wintypes.UINT,
    )

    # DirectComposition
    _FT_DCOMP_COMMIT = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
    _FT_DCOMP_CREATE_TARGET = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, wintypes.HWND, wintypes.BOOL, ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_DCOMP_CREATE_VISUAL = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    )
    _FT_DCOMP_SET_ROOT = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)
    _FT_DCOMP_SET_CONTENT = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)


def _vfn(ptr: int, index: int, proto: Any) -> Any:
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    fn_addr = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[index]
    return proto(fn_addr)


def check_hr(hr: int, label: str) -> None:
    if int(hr) < 0:
        raise D3D11Error(f"{label} failed with HRESULT=0x{int(hr) & 0xFFFFFFFF:08X}")


def com_release(ptr: int | ctypes.c_void_p | None) -> None:
    if ptr is None:
        return
    addr = int(ptr.value or 0) if isinstance(ptr, ctypes.c_void_p) else int(ptr)
    if addr:
        try:
            _vfn(addr, 2, _FT_RELEASE)(ctypes.c_void_p(addr))
        except Exception:
            pass


def com_query_interface(ptr: int, iid: GUID, label: str = "QueryInterface") -> int:
    out = ctypes.c_void_p()
    hr = _vfn(ptr, 0, _FT_QI)(ctypes.c_void_p(ptr), ctypes.byref(iid), ctypes.byref(out))
    check_hr(hr, label)
    return int(out.value or 0)


# ---------------------------------------------------------------------------
# System DLL Bindings (lazy loaded once on Windows)
# ---------------------------------------------------------------------------
class _SysDlls:
    def __init__(self) -> None:
        if not _IS_WINDOWS:
            raise D3D11Error("D3D11 / DirectComposition overlay requires Windows 10/11")
        self.d3d11 = ctypes.WinDLL("d3d11.dll")
        self.dxgi = ctypes.WinDLL("dxgi.dll")
        self.d3dcompiler = ctypes.WinDLL("d3dcompiler_47.dll")
        self.dcomp = ctypes.WinDLL("dcomp.dll")
        self.gdiplus = ctypes.WinDLL("gdiplus.dll")
        self.shlwapi = ctypes.WinDLL("shlwapi.dll")

        # D3D11CreateDevice
        self.d3d11.D3D11CreateDevice.argtypes = [
            ctypes.c_void_p,                 # pAdapter
            wintypes.UINT,                   # DriverType
            wintypes.HMODULE,                # Software
            wintypes.UINT,                   # Flags
            ctypes.POINTER(wintypes.UINT),   # pFeatureLevels
            wintypes.UINT,                   # FeatureLevels
            wintypes.UINT,                   # SDKVersion
            ctypes.POINTER(ctypes.c_void_p), # ppDevice
            ctypes.POINTER(wintypes.UINT),   # pFeatureLevel
            ctypes.POINTER(ctypes.c_void_p), # ppImmediateContext
        ]
        self.d3d11.D3D11CreateDevice.restype = ctypes.c_long

        # CreateDXGIFactory2
        self.dxgi.CreateDXGIFactory2.argtypes = [
            wintypes.UINT,
            ctypes.POINTER(GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self.dxgi.CreateDXGIFactory2.restype = ctypes.c_long

        # DCompositionCreateDevice
        self.dcomp.DCompositionCreateDevice.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self.dcomp.DCompositionCreateDevice.restype = ctypes.c_long

        # D3DCompile
        self.d3dcompiler.D3DCompile.argtypes = [
            ctypes.c_void_p,                 # pSrcData
            ctypes.c_size_t,                 # SrcDataSize
            ctypes.c_char_p,                 # pSourceName
            ctypes.c_void_p,                 # pDefines
            ctypes.c_void_p,                 # pInclude
            ctypes.c_char_p,                 # pEntrypoint
            ctypes.c_char_p,                 # pTarget
            wintypes.UINT,                   # Flags1
            wintypes.UINT,                   # Flags2
            ctypes.POINTER(ctypes.c_void_p), # ppCode
            ctypes.POINTER(ctypes.c_void_p), # ppErrorMsgs
        ]
        self.d3dcompiler.D3DCompile.restype = ctypes.c_long

        # shlwapi SHCreateMemStream
        self.shlwapi.SHCreateMemStream.argtypes = [ctypes.c_void_p, wintypes.UINT]
        self.shlwapi.SHCreateMemStream.restype = ctypes.c_void_p

        # GDI+ bindings
        gp = self.gdiplus
        gp.GdiplusStartup.argtypes = [
            ctypes.POINTER(ctypes.c_size_t),
            ctypes.POINTER(GdiplusStartupInput),
            ctypes.c_void_p,
        ]
        gp.GdiplusStartup.restype = ctypes.c_int

        gp.GdiplusShutdown.argtypes = [ctypes.c_size_t]
        gp.GdiplusShutdown.restype = None

        gp.GdipCreateBitmapFromStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        gp.GdipCreateBitmapFromStream.restype = ctypes.c_int

        gp.GdipCreateBitmapFromScan0.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        gp.GdipCreateBitmapFromScan0.restype = ctypes.c_int

        gp.GdipGetImageWidth.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.UINT)]
        gp.GdipGetImageWidth.restype = ctypes.c_int

        gp.GdipGetImageHeight.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.UINT)]
        gp.GdipGetImageHeight.restype = ctypes.c_int

        gp.GdipBitmapLockBits.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(GpRect), wintypes.UINT,
            ctypes.c_int, ctypes.POINTER(BitmapData),
        ]
        gp.GdipBitmapLockBits.restype = ctypes.c_int

        gp.GdipBitmapUnlockBits.argtypes = [ctypes.c_void_p, ctypes.POINTER(BitmapData)]
        gp.GdipBitmapUnlockBits.restype = ctypes.c_int

        gp.GdipDisposeImage.argtypes = [ctypes.c_void_p]
        gp.GdipDisposeImage.restype = ctypes.c_int

        gp.GdipGetImageGraphicsContext.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        gp.GdipGetImageGraphicsContext.restype = ctypes.c_int

        gp.GdipDeleteGraphics.argtypes = [ctypes.c_void_p]
        gp.GdipDeleteGraphics.restype = ctypes.c_int

        gp.GdipGraphicsClear.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        gp.GdipGraphicsClear.restype = ctypes.c_int

        gp.GdipSetInterpolationMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gp.GdipSetInterpolationMode.restype = ctypes.c_int

        gp.GdipDrawImageRectI.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ]
        gp.GdipDrawImageRectI.restype = ctypes.c_int

        gp.GdipSetSmoothingMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gp.GdipSetSmoothingMode.restype = ctypes.c_int

        gp.GdipSetTextRenderingHint.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gp.GdipSetTextRenderingHint.restype = ctypes.c_int

        gp.GdipSetCompositingMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gp.GdipSetCompositingMode.restype = ctypes.c_int

        gp.GdipCreateSolidFill.argtypes = [wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
        gp.GdipCreateSolidFill.restype = ctypes.c_int

        gp.GdipDeleteBrush.argtypes = [ctypes.c_void_p]
        gp.GdipDeleteBrush.restype = ctypes.c_int

        gp.GdipCreatePen1.argtypes = [wintypes.DWORD, ctypes.c_float, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
        gp.GdipCreatePen1.restype = ctypes.c_int

        gp.GdipDeletePen.argtypes = [ctypes.c_void_p]
        gp.GdipDeletePen.restype = ctypes.c_int

        gp.GdipCreatePath.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
        gp.GdipCreatePath.restype = ctypes.c_int

        gp.GdipDeletePath.argtypes = [ctypes.c_void_p]
        gp.GdipDeletePath.restype = ctypes.c_int

        gp.GdipAddPathArc.argtypes = [
            ctypes.c_void_p, ctypes.c_float, ctypes.c_float,
            ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float,
        ]
        gp.GdipAddPathArc.restype = ctypes.c_int

        gp.GdipClosePathFigure.argtypes = [ctypes.c_void_p]
        gp.GdipClosePathFigure.restype = ctypes.c_int

        gp.GdipFillPath.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        gp.GdipFillPath.restype = ctypes.c_int

        gp.GdipDrawPath.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        gp.GdipDrawPath.restype = ctypes.c_int

        gp.GdipCreateFontFamilyFromName.argtypes = [
            wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        gp.GdipCreateFontFamilyFromName.restype = ctypes.c_int

        gp.GdipGetGenericFontFamilySansSerif.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        gp.GdipGetGenericFontFamilySansSerif.restype = ctypes.c_int

        gp.GdipDeleteFontFamily.argtypes = [ctypes.c_void_p]
        gp.GdipDeleteFontFamily.restype = ctypes.c_int

        gp.GdipCreateFont.argtypes = [
            ctypes.c_void_p, ctypes.c_float, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        gp.GdipCreateFont.restype = ctypes.c_int

        gp.GdipDeleteFont.argtypes = [ctypes.c_void_p]
        gp.GdipDeleteFont.restype = ctypes.c_int

        gp.GdipCreateStringFormat.argtypes = [ctypes.c_int, wintypes.WORD, ctypes.POINTER(ctypes.c_void_p)]
        gp.GdipCreateStringFormat.restype = ctypes.c_int

        gp.GdipDeleteStringFormat.argtypes = [ctypes.c_void_p]
        gp.GdipDeleteStringFormat.restype = ctypes.c_int

        gp.GdipSetStringFormatAlign.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gp.GdipSetStringFormatAlign.restype = ctypes.c_int

        gp.GdipSetStringFormatLineAlign.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gp.GdipSetStringFormatLineAlign.restype = ctypes.c_int

        gp.GdipDrawString.argtypes = [
            ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p,
            ctypes.POINTER(RectF), ctypes.c_void_p, ctypes.c_void_p,
        ]
        gp.GdipDrawString.restype = ctypes.c_int


_DLLS: _SysDlls | None = None


def get_dlls() -> _SysDlls:
    global _DLLS
    if _DLLS is None:
        _DLLS = _SysDlls()
    return _DLLS


# ---------------------------------------------------------------------------
# HLSL Compilation Helper (d3dcompiler_47.dll)
# ---------------------------------------------------------------------------
def compile_hlsl(source: str, entrypoint: str, target: str, source_name: str = "mtoon.hlsl") -> bytes:
    """Compile HLSL source to DXBC bytecode via `d3dcompiler_47.D3DCompile`."""
    dlls = get_dlls()
    src_bytes = source.encode("utf-8")
    src_buf = ctypes.create_string_buffer(src_bytes, len(src_bytes))
    code_blob = ctypes.c_void_p()
    err_blob = ctypes.c_void_p()
    try:
        hr = dlls.d3dcompiler.D3DCompile(
            ctypes.cast(src_buf, ctypes.c_void_p),
            len(src_bytes),
            source_name.encode("ascii", errors="replace"),
            None,
            None,
            entrypoint.encode("ascii"),
            target.encode("ascii"),
            D3DCOMPILE_OPTIMIZATION_LEVEL3,
            0,
            ctypes.byref(code_blob),
            ctypes.byref(err_blob),
        )
        if int(hr) < 0:
            err_msg = ""
            if err_blob.value:
                ep = int(err_blob.value)
                ptr = _vfn(ep, 3, _FT_BLOB_PTR)(ctypes.c_void_p(ep))
                sz = int(_vfn(ep, 4, _FT_BLOB_SIZE)(ctypes.c_void_p(ep)))
                if ptr and sz > 0:
                    err_msg = ctypes.string_at(ptr, sz).decode("utf-8", errors="replace").strip()
            raise D3D11Error(
                f"D3DCompile({entrypoint}, {target}) failed: HRESULT=0x{int(hr) & 0xFFFFFFFF:08X} {err_msg}"
            )
        cp = int(code_blob.value or 0)
        if not cp:
            raise D3D11Error(f"D3DCompile({entrypoint}, {target}) returned null bytecode blob")
        ptr = _vfn(cp, 3, _FT_BLOB_PTR)(ctypes.c_void_p(cp))
        sz = int(_vfn(cp, 4, _FT_BLOB_SIZE)(ctypes.c_void_p(cp)))
        return ctypes.string_at(ptr, sz)
    finally:
        com_release(code_blob)
        com_release(err_blob)


# ---------------------------------------------------------------------------
# GDI+ Image Decode & 2D HUD Bubble Rasterizer (Zero Handle Leak)
# ---------------------------------------------------------------------------
class GdiplusSession:
    """Scoped GDI+ token holder with deterministic shutdown."""

    def __init__(self) -> None:
        self._dlls = get_dlls()
        self._token = ctypes.c_size_t(0)
        inp = GdiplusStartupInput(1, None, 0, 0)
        st = self._dlls.gdiplus.GdiplusStartup(ctypes.byref(self._token), ctypes.byref(inp), None)
        if st != 0:
            raise D3D11Error(f"GdiplusStartup failed with status={st}")

    def close(self) -> None:
        if self._token.value:
            try:
                self._dlls.gdiplus.GdiplusShutdown(self._token)
            finally:
                self._token = ctypes.c_size_t(0)

    def decode_image_to_bgra(
        self,
        data: bytes | memoryview,
        *,
        max_dim: int = 512,
    ) -> tuple[int, int, bytes] | None:
        """Decode PNG/JPEG bytes directly to BGRA8 (`DXGI_FORMAT_B8G8R8A8_UNORM`) via GDI+.

        Uses `GdipBitmapLockBits` + C-level uint32 strided downsampling (avoiding GDI+
        Graphics/HQBicubic persistent heap arenas) to keep UMA/VRAM Private RAM `< 75 MB`.
        """
        raw = bytes(data) if not isinstance(data, bytes) else data
        if not raw:
            return None
        dlls = self._dlls
        gp = dlls.gdiplus
        stream = dlls.shlwapi.SHCreateMemStream(ctypes.cast(ctypes.c_char_p(raw), ctypes.c_void_p), len(raw))
        if not stream:
            return None
        bmp = ctypes.c_void_p()
        locked = False
        bdata = BitmapData()
        try:
            st = gp.GdipCreateBitmapFromStream(ctypes.c_void_p(stream), ctypes.byref(bmp))
            if st != 0 or not bmp.value:
                return None
            w = wintypes.UINT(0)
            h = wintypes.UINT(0)
            if gp.GdipGetImageWidth(bmp, ctypes.byref(w)) != 0:
                return None
            if gp.GdipGetImageHeight(bmp, ctypes.byref(h)) != 0:
                return None
            iw, ih = int(w.value), int(h.value)
            if iw <= 0 or ih <= 0:
                return None

            rect = GpRect(0, 0, iw, ih)
            st = gp.GdipBitmapLockBits(
                bmp, ctypes.byref(rect), _IMAGE_LOCK_MODE_READ, _PIXEL_FORMAT_32BPP_ARGB, ctypes.byref(bdata)
            )
            if st != 0 or not bdata.Scan0:
                return None
            locked = True
            stride = int(bdata.Stride)
            base_addr = int(bdata.Scan0)
            abs_stride = abs(stride)

            # Fast integer stride downsampling if larger than max_dim (zero GDI+ Graphics bloat)
            step = 1
            if max_dim > 0 and max(iw, ih) > max_dim:
                step = max(2, (max(iw, ih) + max_dim - 1) // max_dim)
            if step == 1:
                row_bytes = iw * 4
                if stride == row_bytes:
                    pixels = ctypes.string_at(base_addr, row_bytes * ih)
                else:
                    out = bytearray(row_bytes * ih)
                    for row in range(ih):
                        src_addr = base_addr + (row * stride if stride > 0 else (ih - 1 - row) * abs_stride)
                        out[row * row_bytes : (row + 1) * row_bytes] = ctypes.string_at(src_addr, row_bytes)
                    pixels = bytes(out)
                return iw, ih, pixels

            tw = (iw + step - 1) // step
            th = (ih + step - 1) // step
            out_rows: list[bytes] = []
            src_row_bytes = iw * 4
            for oy in range(th):
                sy = min(ih - 1, oy * step)
                src_addr = base_addr + (sy * stride if stride > 0 else (ih - 1 - sy) * abs_stride)
                row_raw = ctypes.string_at(src_addr, src_row_bytes)
                mv32 = memoryview(row_raw).cast("I")
                out_rows.append(mv32[::step].tobytes())
            return tw, th, b"".join(out_rows)
        finally:
            if locked and bmp.value:
                try:
                    gp.GdipBitmapUnlockBits(bmp, ctypes.byref(bdata))
                except Exception:
                    pass
            if bmp.value:
                try:
                    gp.GdipDisposeImage(bmp)
                except Exception:
                    pass
            com_release(stream)

    def render_hud_overlay_bgra(
        self,
        width: int,
        height: int,
        *,
        speech_text: str = "",
        status_pill: str = "",
    ) -> bytes:
        """Rasterize speech bubble & embodied_state pill to Premultiplied BGRA8 bytes (0 leaks)."""
        iw = max(32, int(width))
        ih = max(32, int(height))
        stride = iw * 4
        backing = (ctypes.c_ubyte * (stride * ih))()
        dlls = self._dlls
        gp = dlls.gdiplus
        bmp = ctypes.c_void_p()
        gfx = ctypes.c_void_p()
        objs_brush: list[ctypes.c_void_p] = []
        objs_pen: list[ctypes.c_void_p] = []
        objs_path: list[ctypes.c_void_p] = []
        objs_font: list[ctypes.c_void_p] = []
        objs_fam: list[ctypes.c_void_p] = []
        objs_fmt: list[ctypes.c_void_p] = []

        def _round_rect(x: float, y: float, w: float, h: float, r: float) -> ctypes.c_void_p:
            p = ctypes.c_void_p()
            gp.GdipCreatePath(_FILL_MODE_ALTERNATE, ctypes.byref(p))
            objs_path.append(p)
            d = max(2.0, min(r * 2.0, w, h))
            gp.GdipAddPathArc(p, x, y, d, d, 180.0, 90.0)
            gp.GdipAddPathArc(p, x + w - d, y, d, d, 270.0, 90.0)
            gp.GdipAddPathArc(p, x + w - d, y + h - d, d, d, 0.0, 90.0)
            gp.GdipAddPathArc(p, x, y + h - d, d, d, 90.0, 90.0)
            gp.GdipClosePathFigure(p)
            return p

        try:
            st = gp.GdipCreateBitmapFromScan0(
                iw, ih, stride, _PIXEL_FORMAT_32BPP_PARGB, ctypes.cast(backing, ctypes.c_void_p), ctypes.byref(bmp)
            )
            if st != 0 or not bmp.value:
                return bytes(stride * ih)
            if gp.GdipGetImageGraphicsContext(bmp, ctypes.byref(gfx)) != 0 or not gfx.value:
                return bytes(stride * ih)
            gp.GdipSetCompositingMode(gfx, _COMPOSITING_MODE_SOURCE_COPY)
            gp.GdipGraphicsClear(gfx, 0x00000000)
            gp.GdipSetCompositingMode(gfx, _COMPOSITING_MODE_SOURCE_OVER)
            gp.GdipSetSmoothingMode(gfx, _SMOOTHING_MODE_ANTIALIAS)
            gp.GdipSetTextRenderingHint(gfx, _TEXT_RENDERING_ANTIALIAS)

            fam = ctypes.c_void_p()
            if gp.GdipCreateFontFamilyFromName("Yu Gothic UI", None, ctypes.byref(fam)) != 0 or not fam.value:
                gp.GdipGetGenericFontFamilySansSerif(ctypes.byref(fam))
            if fam.value:
                objs_fam.append(fam)

            if speech_text and fam.value:
                txt = speech_text.strip()[:96]
                bx = 10.0
                by = 8.0
                bw = float(iw - 20)
                bh = min(78.0, max(44.0, 26.0 + 17.0 * math.ceil(len(txt) / max(10, int(bw / 13.0)))))
                path = _round_rect(bx, by, bw, bh, 12.0)
                br_bg = ctypes.c_void_p()
                gp.GdipCreateSolidFill(0xDC11192A, ctypes.byref(br_bg))
                objs_brush.append(br_bg)
                pen_bd = ctypes.c_void_p()
                gp.GdipCreatePen1(0xC86BA8FF, 1.5, _UNIT_PIXEL, ctypes.byref(pen_bd))
                objs_pen.append(pen_bd)
                gp.GdipFillPath(gfx, br_bg, path)
                gp.GdipDrawPath(gfx, pen_bd, path)

                fnt = ctypes.c_void_p()
                gp.GdipCreateFont(fam, 13.0, _FONT_STYLE_REGULAR, _UNIT_PIXEL, ctypes.byref(fnt))
                objs_font.append(fnt)
                fmt = ctypes.c_void_p()
                gp.GdipCreateStringFormat(0, 0, ctypes.byref(fmt))
                objs_fmt.append(fmt)
                gp.GdipSetStringFormatAlign(fmt, _STRING_ALIGN_NEAR)
                gp.GdipSetStringFormatLineAlign(fmt, _STRING_ALIGN_CENTER)
                br_tx = ctypes.c_void_p()
                gp.GdipCreateSolidFill(0xFFF3F7FF, ctypes.byref(br_tx))
                objs_brush.append(br_tx)
                rc = RectF(bx + 10.0, by + 4.0, bw - 20.0, bh - 8.0)
                gp.GdipDrawString(gfx, txt, -1, fnt, ctypes.byref(rc), fmt, br_tx)

            if status_pill and fam.value:
                ptxt = status_pill.strip()[:36]
                pw = min(float(iw - 24), max(92.0, 22.0 + len(ptxt) * 11.5))
                ph = 26.0
                px = float(iw) - pw - 12.0
                py = float(ih) - ph - 14.0
                path = _round_rect(px, py, pw, ph, 13.0)
                br_bg = ctypes.c_void_p()
                gp.GdipCreateSolidFill(0xDC16243D, ctypes.byref(br_bg))
                objs_brush.append(br_bg)
                pen_bd = ctypes.c_void_p()
                gp.GdipCreatePen1(0xDC7DD3FC, 1.3, _UNIT_PIXEL, ctypes.byref(pen_bd))
                objs_pen.append(pen_bd)
                gp.GdipFillPath(gfx, br_bg, path)
                gp.GdipDrawPath(gfx, pen_bd, path)

                fnt = ctypes.c_void_p()
                gp.GdipCreateFont(fam, 12.0, _FONT_STYLE_BOLD, _UNIT_PIXEL, ctypes.byref(fnt))
                objs_font.append(fnt)
                fmt = ctypes.c_void_p()
                gp.GdipCreateStringFormat(0, 0, ctypes.byref(fmt))
                objs_fmt.append(fmt)
                gp.GdipSetStringFormatAlign(fmt, _STRING_ALIGN_CENTER)
                gp.GdipSetStringFormatLineAlign(fmt, _STRING_ALIGN_CENTER)
                br_tx = ctypes.c_void_p()
                gp.GdipCreateSolidFill(0xFFE0F2FE, ctypes.byref(br_tx))
                objs_brush.append(br_tx)
                rc = RectF(px + 6.0, py + 1.0, pw - 12.0, ph - 2.0)
                gp.GdipDrawString(gfx, ptxt, -1, fnt, ctypes.byref(rc), fmt, br_tx)

            return bytes(backing)
        finally:
            for o in objs_fmt:
                if o.value:
                    gp.GdipDeleteStringFormat(o)
            for o in objs_font:
                if o.value:
                    gp.GdipDeleteFont(o)
            for o in objs_fam:
                if o.value:
                    gp.GdipDeleteFontFamily(o)
            for o in objs_path:
                if o.value:
                    gp.GdipDeletePath(o)
            for o in objs_pen:
                if o.value:
                    gp.GdipDeletePen(o)
            for o in objs_brush:
                if o.value:
                    gp.GdipDeleteBrush(o)
            if gfx.value:
                gp.GdipDeleteGraphics(gfx)
            if bmp.value:
                gp.GdipDisposeImage(bmp)


# ---------------------------------------------------------------------------
# Pure-Python PNG Encoder (for Offscreen Verification & Evidence Captures)
# ---------------------------------------------------------------------------
def encode_bgra_to_png(width: int, height: int, bgra: bytes, *, unpremultiply: bool = True) -> bytes:
    """Encode BGRA8 pixels to standard RGBA PNG bytes using stdlib zlib only."""
    iw, ih = int(width), int(height)
    expected = iw * ih * 4
    if len(bgra) < expected:
        raise ValueError(f"BGRA buffer too small: {len(bgra)} < {expected}")

    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    raw_rows = bytearray((iw * 4 + 1) * ih)
    dst = 0
    src = 0
    for _y in range(ih):
        raw_rows[dst] = 0  # Filter None
        dst += 1
        if unpremultiply:
            for _x in range(iw):
                b = bgra[src]
                g = bgra[src + 1]
                r = bgra[src + 2]
                a = bgra[src + 3]
                src += 4
                if a == 0:
                    raw_rows[dst] = 0
                    raw_rows[dst + 1] = 0
                    raw_rows[dst + 2] = 0
                    raw_rows[dst + 3] = 0
                elif a == 255:
                    raw_rows[dst] = r
                    raw_rows[dst + 1] = g
                    raw_rows[dst + 2] = b
                    raw_rows[dst + 3] = 255
                else:
                    inv = 255.0 / a
                    raw_rows[dst] = min(255, int(r * inv + 0.5))
                    raw_rows[dst + 1] = min(255, int(g * inv + 0.5))
                    raw_rows[dst + 2] = min(255, int(b * inv + 0.5))
                    raw_rows[dst + 3] = a
                dst += 4
        else:
            for _x in range(iw):
                raw_rows[dst] = bgra[src + 2]
                raw_rows[dst + 1] = bgra[src + 1]
                raw_rows[dst + 2] = bgra[src]
                raw_rows[dst + 3] = bgra[src + 3]
                src += 4
                dst += 4

    ihdr = struct.pack(">IIBBBBB", iw, ih, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


# ---------------------------------------------------------------------------
# D3D11 + DirectComposition Context
# ---------------------------------------------------------------------------
class D3D11DCompContext:
    """Manages D3D11 device, immediate context, DirectComposition or offscreen RT, and COM lifecycle."""

    def __init__(
        self,
        width: int,
        height: int,
        *,
        hwnd: int | None = None,
        offscreen_test_mode: bool = False,
        prefer_warp: bool = False,
    ) -> None:
        self._dlls = get_dlls()
        self.width = max(16, int(width))
        self.height = max(16, int(height))
        self.hwnd = int(hwnd) if hwnd else 0
        self.offscreen_test_mode = bool(offscreen_test_mode)
        self.driver_type_used: str = ""
        self._closed = False

        self.device: int = 0
        self.context: int = 0
        self.dxgi_device: int = 0
        self.dxgi_factory: int = 0
        self.swapchain: int = 0
        self.dcomp_device: int = 0
        self.dcomp_target: int = 0
        self.dcomp_visual: int = 0

        self.rt_tex: int = 0
        self.staging_tex: int = 0
        self.rtv: int = 0
        self.ds_tex: int = 0
        self.dsv: int = 0

        self._gdiplus: GdiplusSession | None = None

        try:
            self._create_device(prefer_warp=prefer_warp)
            if self.offscreen_test_mode:
                self._create_offscreen_targets(self.width, self.height)
            else:
                if not self.hwnd:
                    raise D3D11Error("Non-offscreen DirectComposition mode requires a valid HWND")
                self._create_dcomp_swapchain(self.hwnd, self.width, self.height)
            self._bind_viewport()
        except Exception:
            self.close()
            raise

    @property
    def gdiplus(self) -> GdiplusSession:
        if self._closed:
            raise D3D11Error("D3D11DCompContext is closed")
        if self._gdiplus is None:
            self._gdiplus = GdiplusSession()
        return self._gdiplus

    def release_gdiplus(self) -> None:
        """Release temporary GDI+ codec buffers after one-time texture loading."""
        if self._gdiplus is not None:
            try:
                self._gdiplus.close()
            finally:
                self._gdiplus = None

    def trim_gpu_memory(self) -> None:
        """Hint DXGI driver (IDXGIDevice3::Trim) to release one-time upload/compiler heaps."""
        if not self.device:
            return
        try:
            d3 = com_query_interface(self.device, IID_IDXGI_DEVICE3, "QueryInterface(IDXGIDevice3)")
            try:
                _vfn(d3, 18, _FT_VOID_NOARG)(ctypes.c_void_p(d3))
            finally:
                com_release(d3)
        except Exception:
            pass

    def _create_device(self, *, prefer_warp: bool = False) -> None:
        fls = (wintypes.UINT * 4)(
            D3D_FEATURE_LEVEL_11_1,
            D3D_FEATURE_LEVEL_11_0,
            D3D_FEATURE_LEVEL_10_1,
            D3D_FEATURE_LEVEL_10_0,
        )
        order = (
            [(D3D_DRIVER_TYPE_WARP, "WARP"), (D3D_DRIVER_TYPE_HARDWARE, "HARDWARE")]
            if prefer_warp
            else [(D3D_DRIVER_TYPE_HARDWARE, "HARDWARE"), (D3D_DRIVER_TYPE_WARP, "WARP")]
        )
        last_hr = 0
        for drv, name in order:
            dev = ctypes.c_void_p()
            ctx = ctypes.c_void_p()
            out_fl = wintypes.UINT(0)
            hr = self._dlls.d3d11.D3D11CreateDevice(
                None,
                drv,
                None,
                D3D11_CREATE_DEVICE_BGRA_SUPPORT | D3D11_CREATE_DEVICE_SINGLETHREADED,
                fls,
                4,
                D3D11_SDK_VERSION,
                ctypes.byref(dev),
                ctypes.byref(out_fl),
                ctypes.byref(ctx),
            )
            if int(hr) >= 0 and dev.value and ctx.value:
                self.device = int(dev.value)
                self.context = int(ctx.value)
                self.driver_type_used = name
                return
            last_hr = int(hr)
        check_hr(last_hr, "D3D11CreateDevice")

    def _create_depth_buffer(self, w: int, h: int) -> None:
        desc = D3D11_TEXTURE2D_DESC(
            Width=w,
            Height=h,
            MipLevels=1,
            ArraySize=1,
            Format=DXGI_FORMAT_D24_UNORM_S8_UINT,
            SampleDesc=DXGI_SAMPLE_DESC(1, 0),
            Usage=D3D11_USAGE_DEFAULT,
            BindFlags=D3D11_BIND_DEPTH_STENCIL,
            CPUAccessFlags=0,
            MiscFlags=0,
        )
        tex = ctypes.c_void_p()
        hr = _vfn(self.device, 5, _FT_CREATE_TEX2D)(
            ctypes.c_void_p(self.device), ctypes.byref(desc), None, ctypes.byref(tex)
        )
        check_hr(hr, "CreateTexture2D(Depth)")
        self.ds_tex = int(tex.value or 0)

        dsv_desc = D3D11_DEPTH_STENCIL_VIEW_DESC(
            Format=DXGI_FORMAT_D24_UNORM_S8_UINT,
            ViewDimension=D3D11_DSV_DIMENSION_TEXTURE2D,
            Flags=0,
            MipSlice=0,
        )
        dsv = ctypes.c_void_p()
        hr = _vfn(self.device, 10, _FT_CREATE_DSV)(
            ctypes.c_void_p(self.device),
            ctypes.c_void_p(self.ds_tex),
            ctypes.byref(dsv_desc),
            ctypes.byref(dsv),
        )
        check_hr(hr, "CreateDepthStencilView")
        self.dsv = int(dsv.value or 0)

    def _create_offscreen_targets(self, w: int, h: int) -> None:
        rt_desc = D3D11_TEXTURE2D_DESC(
            Width=w,
            Height=h,
            MipLevels=1,
            ArraySize=1,
            Format=DXGI_FORMAT_B8G8R8A8_UNORM,
            SampleDesc=DXGI_SAMPLE_DESC(1, 0),
            Usage=D3D11_USAGE_DEFAULT,
            BindFlags=D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE,
            CPUAccessFlags=0,
            MiscFlags=0,
        )
        tex = ctypes.c_void_p()
        hr = _vfn(self.device, 5, _FT_CREATE_TEX2D)(
            ctypes.c_void_p(self.device), ctypes.byref(rt_desc), None, ctypes.byref(tex)
        )
        check_hr(hr, "CreateTexture2D(OffscreenRT)")
        self.rt_tex = int(tex.value or 0)

        rtv = ctypes.c_void_p()
        hr = _vfn(self.device, 9, _FT_CREATE_RTV)(
            ctypes.c_void_p(self.device), ctypes.c_void_p(self.rt_tex), None, ctypes.byref(rtv)
        )
        check_hr(hr, "CreateRenderTargetView(Offscreen)")
        self.rtv = int(rtv.value or 0)

        stg_desc = D3D11_TEXTURE2D_DESC(
            Width=w,
            Height=h,
            MipLevels=1,
            ArraySize=1,
            Format=DXGI_FORMAT_B8G8R8A8_UNORM,
            SampleDesc=DXGI_SAMPLE_DESC(1, 0),
            Usage=D3D11_USAGE_STAGING,
            BindFlags=0,
            CPUAccessFlags=D3D11_CPU_ACCESS_READ,
            MiscFlags=0,
        )
        stg = ctypes.c_void_p()
        hr = _vfn(self.device, 5, _FT_CREATE_TEX2D)(
            ctypes.c_void_p(self.device), ctypes.byref(stg_desc), None, ctypes.byref(stg)
        )
        check_hr(hr, "CreateTexture2D(Staging)")
        self.staging_tex = int(stg.value or 0)
        self._create_depth_buffer(w, h)

    def _create_dcomp_swapchain(self, hwnd: int, w: int, h: int) -> None:
        self.dxgi_device = com_query_interface(self.device, IID_IDXGI_DEVICE, "QueryInterface(IDXGIDevice)")

        fac = ctypes.c_void_p()
        hr = self._dlls.dxgi.CreateDXGIFactory2(0, ctypes.byref(IID_IDXGI_FACTORY2), ctypes.byref(fac))
        check_hr(hr, "CreateDXGIFactory2")
        self.dxgi_factory = int(fac.value or 0)

        sc_desc = DXGI_SWAP_CHAIN_DESC1(
            Width=w,
            Height=h,
            Format=DXGI_FORMAT_B8G8R8A8_UNORM,
            Stereo=0,
            SampleDesc=DXGI_SAMPLE_DESC(1, 0),
            BufferUsage=DXGI_USAGE_RENDER_TARGET_OUTPUT,
            BufferCount=2,
            Scaling=DXGI_SCALING_STRETCH,
            SwapEffect=DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL,
            AlphaMode=DXGI_ALPHA_MODE_PREMULTIPLIED,
            Flags=0,
        )
        sc = ctypes.c_void_p()
        hr = _vfn(self.dxgi_factory, 24, _FT_CREATE_SC_COMP)(
            ctypes.c_void_p(self.dxgi_factory),
            ctypes.c_void_p(self.dxgi_device),
            ctypes.byref(sc_desc),
            None,
            ctypes.byref(sc),
        )
        check_hr(hr, "IDXGIFactory2::CreateSwapChainForComposition")
        self.swapchain = int(sc.value or 0)

        dc = ctypes.c_void_p()
        hr = self._dlls.dcomp.DCompositionCreateDevice(
            ctypes.c_void_p(self.dxgi_device),
            ctypes.byref(IID_IDCOMPOSITION_DEVICE),
            ctypes.byref(dc),
        )
        check_hr(hr, "DCompositionCreateDevice")
        self.dcomp_device = int(dc.value or 0)

        tgt = ctypes.c_void_p()
        hr = _vfn(self.dcomp_device, 6, _FT_DCOMP_CREATE_TARGET)(
            ctypes.c_void_p(self.dcomp_device),
            wintypes.HWND(hwnd),
            1,
            ctypes.byref(tgt),
        )
        check_hr(hr, "IDCompositionDevice::CreateTargetForHwnd")
        self.dcomp_target = int(tgt.value or 0)

        vis = ctypes.c_void_p()
        hr = _vfn(self.dcomp_device, 7, _FT_DCOMP_CREATE_VISUAL)(
            ctypes.c_void_p(self.dcomp_device),
            ctypes.byref(vis),
        )
        check_hr(hr, "IDCompositionDevice::CreateVisual")
        self.dcomp_visual = int(vis.value or 0)

        hr = _vfn(self.dcomp_visual, 15, _FT_DCOMP_SET_CONTENT)(
            ctypes.c_void_p(self.dcomp_visual), ctypes.c_void_p(self.swapchain)
        )
        check_hr(hr, "IDCompositionVisual::SetContent")

        hr = _vfn(self.dcomp_target, 3, _FT_DCOMP_SET_ROOT)(
            ctypes.c_void_p(self.dcomp_target), ctypes.c_void_p(self.dcomp_visual)
        )
        check_hr(hr, "IDCompositionTarget::SetRoot")

        hr = _vfn(self.dcomp_device, 3, _FT_DCOMP_COMMIT)(ctypes.c_void_p(self.dcomp_device))
        check_hr(hr, "IDCompositionDevice::Commit")

        self._create_swapchain_rtv_and_depth(w, h)

    def _create_swapchain_rtv_and_depth(self, w: int, h: int) -> None:
        bb = ctypes.c_void_p()
        hr = _vfn(self.swapchain, 9, _FT_SC_GET_BUFFER)(
            ctypes.c_void_p(self.swapchain),
            0,
            ctypes.byref(IID_ID3D11_TEXTURE2D),
            ctypes.byref(bb),
        )
        check_hr(hr, "IDXGISwapChain1::GetBuffer(0)")
        bb_ptr = int(bb.value or 0)
        try:
            rtv = ctypes.c_void_p()
            hr = _vfn(self.device, 9, _FT_CREATE_RTV)(
                ctypes.c_void_p(self.device), ctypes.c_void_p(bb_ptr), None, ctypes.byref(rtv)
            )
            check_hr(hr, "CreateRenderTargetView(SwapChain)")
            self.rtv = int(rtv.value or 0)
        finally:
            com_release(bb_ptr)
        self._create_depth_buffer(w, h)

    def _release_target_views(self) -> None:
        if self.context:
            null_arr = (ctypes.c_void_p * 1)(None)
            _vfn(self.context, 33, _FT_OM_SET_RT)(ctypes.c_void_p(self.context), 1, null_arr, None)
        com_release(self.dsv)
        self.dsv = 0
        com_release(self.ds_tex)
        self.ds_tex = 0
        com_release(self.rtv)
        self.rtv = 0
        com_release(self.staging_tex)
        self.staging_tex = 0
        com_release(self.rt_tex)
        self.rt_tex = 0

    def resize(self, width: int, height: int) -> None:
        """Cleanly resize render targets (RTV/DSV recreation + SwapChain ResizeBuffers)."""
        nw = max(16, int(width))
        nh = max(16, int(height))
        if nw == self.width and nh == self.height:
            return
        self.width = nw
        self.height = nh
        self._release_target_views()
        if self.offscreen_test_mode:
            self._create_offscreen_targets(nw, nh)
        else:
            hr = _vfn(self.swapchain, 13, _FT_SC_RESIZE)(
                ctypes.c_void_p(self.swapchain),
                2,
                nw,
                nh,
                DXGI_FORMAT_B8G8R8A8_UNORM,
                0,
            )
            check_hr(hr, "IDXGISwapChain1::ResizeBuffers")
            self._create_swapchain_rtv_and_depth(nw, nh)
        self._bind_viewport()

    def _bind_viewport(self) -> None:
        vp = D3D11_VIEWPORT(0.0, 0.0, float(self.width), float(self.height), 0.0, 1.0)
        _vfn(self.context, 44, _FT_RS_SET_VP)(ctypes.c_void_p(self.context), 1, ctypes.byref(vp))

    def begin_frame(self, clear_rgba: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)) -> None:
        rtv_arr = (ctypes.c_void_p * 1)(ctypes.c_void_p(self.rtv))
        _vfn(self.context, 33, _FT_OM_SET_RT)(
            ctypes.c_void_p(self.context), 1, rtv_arr, ctypes.c_void_p(self.dsv)
        )
        self._bind_viewport()
        col = (ctypes.c_float * 4)(*clear_rgba)
        _vfn(self.context, 50, _FT_CLEAR_RTV)(ctypes.c_void_p(self.context), ctypes.c_void_p(self.rtv), col)
        _vfn(self.context, 53, _FT_CLEAR_DSV)(
            ctypes.c_void_p(self.context),
            ctypes.c_void_p(self.dsv),
            D3D11_CLEAR_DEPTH | D3D11_CLEAR_STENCIL,
            1.0,
            0,
        )

    def present(self, sync_interval: int = 0) -> None:
        if self.offscreen_test_mode:
            _vfn(self.context, 111, _FT_VOID_NOARG)(ctypes.c_void_p(self.context))
            return
        hr = _vfn(self.swapchain, 8, _FT_SC_PRESENT)(ctypes.c_void_p(self.swapchain), int(sync_interval), 0)
        if int(hr) < 0:
            # 0x887A0005 DXGI_ERROR_DEVICE_REMOVED etc.
            check_hr(hr, "IDXGISwapChain1::Present")

    def readback_bgra(self) -> bytes:
        """Copy offscreen render target to staging texture and return tightly packed BGRA8 bytes."""
        if not self.offscreen_test_mode or not self.rt_tex or not self.staging_tex:
            raise D3D11Error("readback_bgra() is only available in offscreen_test_mode=True")
        _vfn(self.context, 47, _FT_COPY_RES)(
            ctypes.c_void_p(self.context),
            ctypes.c_void_p(self.staging_tex),
            ctypes.c_void_p(self.rt_tex),
        )
        mapped = D3D11_MAPPED_SUBRESOURCE()
        hr = _vfn(self.context, 14, _FT_MAP)(
            ctypes.c_void_p(self.context),
            ctypes.c_void_p(self.staging_tex),
            0,
            D3D11_MAP_READ,
            0,
            ctypes.byref(mapped),
        )
        check_hr(hr, "ID3D11DeviceContext::Map(Staging)")
        try:
            row_bytes = self.width * 4
            pitch = int(mapped.RowPitch)
            if pitch == row_bytes:
                return ctypes.string_at(mapped.pData, row_bytes * self.height)
            out = bytearray(row_bytes * self.height)
            base = int(mapped.pData)
            for row in range(self.height):
                out[row * row_bytes : (row + 1) * row_bytes] = ctypes.string_at(base + row * pitch, row_bytes)
            return bytes(out)
        finally:
            _vfn(self.context, 15, _FT_UNMAP)(
                ctypes.c_void_p(self.context), ctypes.c_void_p(self.staging_tex), 0
            )

    # -----------------------------------------------------------------------
    # Resource Creation & Immediate Context Wrappers
    # -----------------------------------------------------------------------
    @staticmethod
    def _pin_raw_ptr(data: Any) -> tuple[ctypes.c_void_p, Any]:
        """Return `(c_void_p, keepalive_obj)` with zero redundant copies for bytes/bytearray/array."""
        if isinstance(data, ctypes.Array):
            return ctypes.cast(data, ctypes.c_void_p), data
        if isinstance(data, bytes):
            return ctypes.cast(ctypes.c_char_p(data), ctypes.c_void_p), data
        if isinstance(data, bytearray):
            view = (ctypes.c_ubyte * len(data)).from_buffer(data)
            return ctypes.cast(view, ctypes.c_void_p), (data, view)
        if hasattr(data, "buffer_info"):
            addr, _cnt = data.buffer_info()
            return ctypes.c_void_p(addr), data
        mv = memoryview(data)
        raw = bytes(mv)
        return ctypes.cast(ctypes.c_char_p(raw), ctypes.c_void_p), raw

    def create_buffer(
        self,
        byte_width: int,
        bind_flags: int,
        *,
        usage: int = D3D11_USAGE_IMMUTABLE,
        cpu_access: int = 0,
        init_data: Any = None,
    ) -> int:
        desc = D3D11_BUFFER_DESC(
            ByteWidth=int(byte_width),
            Usage=int(usage),
            BindFlags=int(bind_flags),
            CPUAccessFlags=int(cpu_access),
            MiscFlags=0,
            StructureByteStride=0,
        )
        p_init = None
        keep_buf = None
        if init_data is not None:
            ptr, keep_buf = self._pin_raw_ptr(init_data)
            sd = D3D11_SUBRESOURCE_DATA(pSysMem=ptr, SysMemPitch=0, SysMemSlicePitch=0)
            p_init = ctypes.byref(sd)
        out = ctypes.c_void_p()
        hr = _vfn(self.device, 3, _FT_CREATE_BUFFER)(
            ctypes.c_void_p(self.device), ctypes.byref(desc), p_init, ctypes.byref(out)
        )
        _ = keep_buf
        check_hr(hr, f"CreateBuffer(bytes={byte_width}, bind={bind_flags})")
        return int(out.value or 0)

    def create_texture2d_srv(
        self,
        width: int,
        height: int,
        dxgi_format: int,
        row_pitch: int,
        init_data: Any,
        *,
        usage: int = D3D11_USAGE_IMMUTABLE,
        cpu_access: int = 0,
    ) -> tuple[int, int]:
        desc = D3D11_TEXTURE2D_DESC(
            Width=int(width),
            Height=int(height),
            MipLevels=1,
            ArraySize=1,
            Format=int(dxgi_format),
            SampleDesc=DXGI_SAMPLE_DESC(1, 0),
            Usage=int(usage),
            BindFlags=D3D11_BIND_SHADER_RESOURCE,
            CPUAccessFlags=int(cpu_access),
            MiscFlags=0,
        )
        p_init = None
        keep_buf = None
        if init_data is not None:
            ptr, keep_buf = self._pin_raw_ptr(init_data)
            sd = D3D11_SUBRESOURCE_DATA(pSysMem=ptr, SysMemPitch=int(row_pitch), SysMemSlicePitch=0)
            p_init = ctypes.byref(sd)
        tex = ctypes.c_void_p()
        hr = _vfn(self.device, 5, _FT_CREATE_TEX2D)(
            ctypes.c_void_p(self.device), ctypes.byref(desc), p_init, ctypes.byref(tex)
        )
        _ = keep_buf
        check_hr(hr, f"CreateTexture2D({width}x{height}, fmt={dxgi_format})")
        tex_ptr = int(tex.value or 0)
        try:
            srv_desc = D3D11_SHADER_RESOURCE_VIEW_DESC(
                Format=int(dxgi_format),
                ViewDimension=D3D11_SRV_DIMENSION_TEXTURE2D,
                MostDetailedMip=0,
                MipLevels=1,
            )
            srv = ctypes.c_void_p()
            hr = _vfn(self.device, 7, _FT_CREATE_SRV)(
                ctypes.c_void_p(self.device),
                ctypes.c_void_p(tex_ptr),
                ctypes.byref(srv_desc),
                ctypes.byref(srv),
            )
            check_hr(hr, "CreateShaderResourceView")
            return tex_ptr, int(srv.value or 0)
        except Exception:
            com_release(tex_ptr)
            raise

    def create_vertex_shader(self, bytecode: bytes) -> int:
        buf = ctypes.create_string_buffer(bytecode, len(bytecode))
        out = ctypes.c_void_p()
        hr = _vfn(self.device, 12, _FT_CREATE_SHADER)(
            ctypes.c_void_p(self.device), ctypes.cast(buf, ctypes.c_void_p), len(bytecode), None, ctypes.byref(out)
        )
        check_hr(hr, "CreateVertexShader")
        return int(out.value or 0)

    def create_pixel_shader(self, bytecode: bytes) -> int:
        buf = ctypes.create_string_buffer(bytecode, len(bytecode))
        out = ctypes.c_void_p()
        hr = _vfn(self.device, 15, _FT_CREATE_SHADER)(
            ctypes.c_void_p(self.device), ctypes.cast(buf, ctypes.c_void_p), len(bytecode), None, ctypes.byref(out)
        )
        check_hr(hr, "CreatePixelShader")
        return int(out.value or 0)

    def create_input_layout(self, elements: list[D3D11_INPUT_ELEMENT_DESC], vs_bytecode: bytes) -> int:
        arr = (D3D11_INPUT_ELEMENT_DESC * len(elements))(*elements)
        buf = ctypes.create_string_buffer(vs_bytecode, len(vs_bytecode))
        out = ctypes.c_void_p()
        hr = _vfn(self.device, 11, _FT_CREATE_IL)(
            ctypes.c_void_p(self.device),
            arr,
            len(elements),
            ctypes.cast(buf, ctypes.c_void_p),
            len(vs_bytecode),
            ctypes.byref(out),
        )
        check_hr(hr, "CreateInputLayout")
        return int(out.value or 0)

    def create_blend_state(self, *, premultiplied_alpha: bool = True) -> int:
        desc = D3D11_BLEND_DESC()
        desc.AlphaToCoverageEnable = 0
        desc.IndependentBlendEnable = 0
        rt0 = desc.RenderTarget[0]
        if premultiplied_alpha:
            rt0.BlendEnable = 1
            rt0.SrcBlend = D3D11_BLEND_ONE
            rt0.DestBlend = D3D11_BLEND_INV_SRC_ALPHA
            rt0.BlendOp = D3D11_BLEND_OP_ADD
            rt0.SrcBlendAlpha = D3D11_BLEND_ONE
            rt0.DestBlendAlpha = D3D11_BLEND_INV_SRC_ALPHA
            rt0.BlendOpAlpha = D3D11_BLEND_OP_ADD
        else:
            rt0.BlendEnable = 0
            rt0.SrcBlend = D3D11_BLEND_ONE
            rt0.DestBlend = D3D11_BLEND_ZERO
            rt0.BlendOp = D3D11_BLEND_OP_ADD
            rt0.SrcBlendAlpha = D3D11_BLEND_ONE
            rt0.DestBlendAlpha = D3D11_BLEND_ZERO
            rt0.BlendOpAlpha = D3D11_BLEND_OP_ADD
        rt0.RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_ALL
        out = ctypes.c_void_p()
        hr = _vfn(self.device, 20, _FT_CREATE_BLEND)(
            ctypes.c_void_p(self.device), ctypes.byref(desc), ctypes.byref(out)
        )
        check_hr(hr, "CreateBlendState")
        return int(out.value or 0)

    def create_depth_stencil_state(self, *, depth_enable: bool = True, depth_write: bool = True) -> int:
        op = D3D11_DEPTH_STENCILOP_DESC(
            StencilFailOp=D3D11_STENCIL_OP_KEEP,
            StencilDepthFailOp=D3D11_STENCIL_OP_KEEP,
            StencilPassOp=D3D11_STENCIL_OP_KEEP,
            StencilFunc=D3D11_COMPARISON_ALWAYS,
        )
        desc = D3D11_DEPTH_STENCIL_DESC(
            DepthEnable=1 if depth_enable else 0,
            DepthWriteMask=D3D11_DEPTH_WRITE_MASK_ALL if depth_write else D3D11_DEPTH_WRITE_MASK_ZERO,
            DepthFunc=D3D11_COMPARISON_LESS_EQUAL,
            StencilEnable=0,
            StencilReadMask=0xFF,
            StencilWriteMask=0xFF,
            FrontFace=op,
            BackFace=op,
        )
        out = ctypes.c_void_p()
        hr = _vfn(self.device, 21, _FT_CREATE_DSS)(
            ctypes.c_void_p(self.device), ctypes.byref(desc), ctypes.byref(out)
        )
        check_hr(hr, "CreateDepthStencilState")
        return int(out.value or 0)

    def create_rasterizer_state(self, *, double_sided: bool = False) -> int:
        desc = D3D11_RASTERIZER_DESC(
            FillMode=D3D11_FILL_SOLID,
            CullMode=D3D11_CULL_NONE if double_sided else D3D11_CULL_BACK,
            FrontCounterClockwise=1,  # glTF / VRM uses CCW front-facing triangles
            DepthBias=0,
            DepthBiasClamp=0.0,
            SlopeScaledDepthBias=0.0,
            DepthClipEnable=1,
            ScissorEnable=0,
            MultisampleEnable=0,
            AntialiasedLineEnable=0,
        )
        out = ctypes.c_void_p()
        hr = _vfn(self.device, 22, _FT_CREATE_RS)(
            ctypes.c_void_p(self.device), ctypes.byref(desc), ctypes.byref(out)
        )
        check_hr(hr, "CreateRasterizerState")
        return int(out.value or 0)

    def create_sampler_state(self, *, linear: bool = True, clamp_uv: bool = False) -> int:
        addr = D3D11_TEXTURE_ADDRESS_CLAMP if clamp_uv else D3D11_TEXTURE_ADDRESS_WRAP
        desc = D3D11_SAMPLER_DESC(
            Filter=D3D11_FILTER_MIN_MAG_MIP_LINEAR if linear else D3D11_FILTER_MIN_MAG_MIP_POINT,
            AddressU=addr,
            AddressV=addr,
            AddressW=addr,
            MipLODBias=0.0,
            MaxAnisotropy=1,
            ComparisonFunc=D3D11_COMPARISON_ALWAYS,
            BorderColor=(ctypes.c_float * 4)(0.0, 0.0, 0.0, 0.0),
            MinLOD=0.0,
            MaxLOD=3.402823466e38,
        )
        out = ctypes.c_void_p()
        hr = _vfn(self.device, 23, _FT_CREATE_SAMPLER)(
            ctypes.c_void_p(self.device), ctypes.byref(desc), ctypes.byref(out)
        )
        check_hr(hr, "CreateSamplerState")
        return int(out.value or 0)

    def update_dynamic_buffer(self, buf_ptr: int, raw: bytes | bytearray | ctypes.Array) -> None:
        mapped = D3D11_MAPPED_SUBRESOURCE()
        hr = _vfn(self.context, 14, _FT_MAP)(
            ctypes.c_void_p(self.context),
            ctypes.c_void_p(buf_ptr),
            0,
            D3D11_MAP_WRITE_DISCARD,
            0,
            ctypes.byref(mapped),
        )
        check_hr(hr, "Map(DynamicBuffer)")
        try:
            if isinstance(raw, ctypes.Array):
                ctypes.memmove(mapped.pData, ctypes.byref(raw), ctypes.sizeof(raw))
            else:
                ctypes.memmove(mapped.pData, raw, len(raw))
        finally:
            _vfn(self.context, 15, _FT_UNMAP)(ctypes.c_void_p(self.context), ctypes.c_void_p(buf_ptr), 0)

    def update_subresource(self, res_ptr: int, data: Any, row_pitch: int = 0) -> None:
        p_src, keep = self._pin_raw_ptr(data)
        _vfn(self.context, 48, _FT_UPDATE_SUBRES)(
            ctypes.c_void_p(self.context),
            ctypes.c_void_p(res_ptr),
            0,
            None,
            p_src,
            int(row_pitch),
            0,
        )
        _ = keep

    def vs_set_cbuffers(self, slot: int, ptrs: list[int]) -> None:
        arr = (ctypes.c_void_p * len(ptrs))(*(ctypes.c_void_p(p) for p in ptrs))
        _vfn(self.context, 7, _FT_SET_OBJ_ARRAY)(ctypes.c_void_p(self.context), slot, len(ptrs), arr)

    def ps_set_cbuffers(self, slot: int, ptrs: list[int]) -> None:
        arr = (ctypes.c_void_p * len(ptrs))(*(ctypes.c_void_p(p) for p in ptrs))
        _vfn(self.context, 16, _FT_SET_OBJ_ARRAY)(ctypes.c_void_p(self.context), slot, len(ptrs), arr)

    def vs_set_srvs(self, slot: int, ptrs: list[int]) -> None:
        arr = (ctypes.c_void_p * len(ptrs))(*(ctypes.c_void_p(p) for p in ptrs))
        _vfn(self.context, 25, _FT_SET_OBJ_ARRAY)(ctypes.c_void_p(self.context), slot, len(ptrs), arr)

    def ps_set_srvs(self, slot: int, ptrs: list[int]) -> None:
        arr = (ctypes.c_void_p * len(ptrs))(*(ctypes.c_void_p(p) for p in ptrs))
        _vfn(self.context, 8, _FT_SET_OBJ_ARRAY)(ctypes.c_void_p(self.context), slot, len(ptrs), arr)

    def ps_set_samplers(self, slot: int, ptrs: list[int]) -> None:
        arr = (ctypes.c_void_p * len(ptrs))(*(ctypes.c_void_p(p) for p in ptrs))
        _vfn(self.context, 10, _FT_SET_OBJ_ARRAY)(ctypes.c_void_p(self.context), slot, len(ptrs), arr)

    def vs_set_shader(self, vs_ptr: int) -> None:
        _vfn(self.context, 11, _FT_SET_SHADER)(ctypes.c_void_p(self.context), ctypes.c_void_p(vs_ptr), None, 0)

    def ps_set_shader(self, ps_ptr: int) -> None:
        _vfn(self.context, 9, _FT_SET_SHADER)(ctypes.c_void_p(self.context), ctypes.c_void_p(ps_ptr), None, 0)

    def ia_set_input_layout(self, il_ptr: int) -> None:
        _vfn(self.context, 17, _FT_IA_SET_IL)(ctypes.c_void_p(self.context), ctypes.c_void_p(il_ptr))

    def ia_set_vertex_buffers(self, slot: int, ptrs: list[int], strides: list[int]) -> None:
        n = len(ptrs)
        b_arr = (ctypes.c_void_p * n)(*(ctypes.c_void_p(p) for p in ptrs))
        s_arr = (wintypes.UINT * n)(*strides)
        o_arr = (wintypes.UINT * n)(*([0] * n))
        _vfn(self.context, 18, _FT_IA_SET_VBS)(ctypes.c_void_p(self.context), slot, n, b_arr, s_arr, o_arr)

    def ia_set_index_buffer(self, ib_ptr: int, dxgi_format: int = DXGI_FORMAT_R32_UINT) -> None:
        _vfn(self.context, 19, _FT_IA_SET_IB)(
            ctypes.c_void_p(self.context), ctypes.c_void_p(ib_ptr), int(dxgi_format), 0
        )

    def ia_set_topology(self, topo: int = D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST) -> None:
        _vfn(self.context, 24, _FT_IA_SET_TOPO)(ctypes.c_void_p(self.context), int(topo))

    def om_set_blend_state(self, bs_ptr: int) -> None:
        bf = (ctypes.c_float * 4)(0.0, 0.0, 0.0, 0.0)
        _vfn(self.context, 35, _FT_OM_SET_BLEND)(ctypes.c_void_p(self.context), ctypes.c_void_p(bs_ptr), bf, 0xFFFFFFFF)

    def om_set_depth_stencil_state(self, dss_ptr: int) -> None:
        _vfn(self.context, 36, _FT_OM_SET_DSS)(ctypes.c_void_p(self.context), ctypes.c_void_p(dss_ptr), 0)

    def rs_set_state(self, rs_ptr: int) -> None:
        _vfn(self.context, 43, _FT_RS_SET_STATE)(ctypes.c_void_p(self.context), ctypes.c_void_p(rs_ptr))

    def draw_indexed(self, index_count: int, start_index: int = 0, base_vertex: int = 0) -> None:
        _vfn(self.context, 12, _FT_DRAW_INDEXED)(
            ctypes.c_void_p(self.context), int(index_count), int(start_index), int(base_vertex)
        )

    def draw(self, vertex_count: int, start_vertex: int = 0) -> None:
        _vfn(self.context, 13, _FT_DRAW)(ctypes.c_void_p(self.context), int(vertex_count), int(start_vertex))

    def close(self) -> None:
        """Release all COM interfaces strictly in reverse creation order."""
        if self._closed:
            return
        self._closed = True
        try:
            if self.context:
                try:
                    _vfn(self.context, 110, _FT_VOID_NOARG)(ctypes.c_void_p(self.context))  # ClearState
                    _vfn(self.context, 111, _FT_VOID_NOARG)(ctypes.c_void_p(self.context))  # Flush
                except Exception:
                    pass
            self._release_target_views()
            for attr in (
                "dcomp_visual",
                "dcomp_target",
                "dcomp_device",
                "swapchain",
                "dxgi_factory",
                "dxgi_device",
                "context",
                "device",
            ):
                ptr = getattr(self, attr, 0)
                if ptr:
                    com_release(ptr)
                    setattr(self, attr, 0)
        finally:
            if self._gdiplus is not None:
                try:
                    self._gdiplus.close()
                finally:
                    self._gdiplus = None
