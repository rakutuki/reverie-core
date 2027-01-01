"""Phase P2 verification suite: NatuPy-JS engine, daemon coeff endpoints, and guards.

All tests are deterministic, offline, silent (port=0, play_audio=False), and zero-PII.
When Node.js is available, executes JS-side numerical, mirror, reset, clamping, and
(if local runtime/natupy_coeffs or REVERIE_NATUPY_GOLDEN_DIR is present) full golden tests.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
for _p in (str(REPO_ROOT), str(SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from reverie.config import ReverieConfig
from reverie.server.daemon import ReverieDaemon
from tests._mock_engram_v05 import MockEngramV05Server

NATUPY_JS_PATH = REPO_ROOT / "src" / "reverie" / "server" / "natupy_lite.js"
VRM_JS_PATH = REPO_ROOT / "src" / "reverie" / "server" / "vrm_webgl_lite.js"
AVATAR_HTML_PATH = REPO_ROOT / "src" / "reverie" / "server" / "ui_avatar.html"
NOTICES_PATH = REPO_ROOT / "THIRD_PARTY_NOTICES.md"


def _find_node_exe() -> str | None:
    exe = shutil.which("node")
    if exe:
        return exe
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        cand = Path(local_app) / "hermes" / "node" / "node.exe"
        if cand.is_file():
            return str(cand)
    return None


def _http_get(base_url: str, path: str) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(f"{base_url}{path}", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def _make_synthetic_coeff(volume_ml: float = 400.0, condition: str = "bra") -> dict[str, Any]:
    """Build a minimal valid NatuPy-schema coefficient JSON for deterministic unit tests."""
    pts = (
        "T1", "T2", "U1", "U2", "U3", "U4", "U5",
        "M1", "M2", "M3", "M4", "M5",
        "N1", "N2", "N3", "N4", "N5", "B2", "B3",
    )
    is_ref = abs(volume_ml - 743.54) < 1e-6
    flen = 21 if is_ref else 31
    points_map: dict[str, Any] = {}
    for idx, k in enumerate(pts):
        w = [[0.0] * flen for _ in range(3)]
        w[0][0] = 0.45
        w[1][1] = 0.55
        w[2][2] = 0.35
        points_map[k] = {
            "rest": [0.06, -0.01 * (idx // 5), 0.10],
            "limit": 0.04,
            "weights": w,
        }
    straps = [
        {"direction": [1.0 if j == (s % 5) else 0.0 for j in range(5)], "slack": 0.01, "damping": 2.0}
        for s in range(12)
    ]
    return {
        "volume_ml": volume_ml,
        "condition": condition,
        "dynamics": {
            "center": [0.05, 0.0, 0.08],
            "force": [
                [0.4, 0.0, 0.0],
                [0.0, 0.4, 0.0],
                [0.0, 0.0, 0.4],
                [0.1, 0.1, 0.0],
                [0.0, 0.1, 0.1],
            ],
            "spin": [[0.02, 0.0, 0.0]] * 5,
            "spin_squared": [[0.001] * 6] * 5,
            "arm": [0.1, -0.05, 0.05, 0.02, -0.02],
            "stiffness": [[180.0 if i == j else 0.0 for j in range(5)] for i in range(5)],
            "damping": [[10.0 if i == j else 0.0 for j in range(5)] for i in range(5)],
            "straps": straps,
            "corner": 0.003,
            "stop": {"radius": 0.08, "stiffness": 5000.0},
        },
        "readout": {
            "bend_limit": 0.05,
            "points": points_map,
        },
        "history": {
            "cap_mm": 5.0,
            "weights": [[0.0] * 196 for _ in range(57)],
        },
    }


def test_static_assets_notices_and_size_guards() -> None:
    assert NATUPY_JS_PATH.is_file(), "natupy_lite.js missing"
    assert NOTICES_PATH.is_file(), "THIRD_PARTY_NOTICES.md missing"

    np_bytes = NATUPY_JS_PATH.read_bytes()
    np_txt = np_bytes.decode("utf-8")
    assert not re.search(r"https?://", np_txt, re.IGNORECASE), "natupy_lite.js must not contain external URLs"
    for tok in ("MIT License", "ReverieNatuPyLite", "SwayModel", "ThoraxDriveTracker", "BustPhysicsDriver"):
        assert tok in np_txt, f"Missing token {tok!r} in natupy_lite.js"

    vrm_bytes = VRM_JS_PATH.read_bytes()
    assert len(vrm_bytes) <= 36 * 1024, f"vrm_webgl_lite.js exceeds 36 KB: {len(vrm_bytes)} B"
    vrm_txt = vrm_bytes.decode("utf-8")
    for tok in ("configureBustPhysics", "addBodyImpulse", "getBustDebugState", "_coeffCache", "_evalBustPhysics"):
        assert tok in vrm_txt, f"Missing token {tok!r} in vrm_webgl_lite.js"

    av_bytes = AVATAR_HTML_PATH.read_bytes()
    assert len(av_bytes) < 68 * 1024, f"ui_avatar.html exceeds 68 KB: {len(av_bytes)} B"
    av_txt = av_bytes.decode("utf-8")
    for tok in ("ensureNatuPyRuntime", "/v1/avatar/natupy_lite.js", "configureBustPhysics", "addBodyImpulse"):
        assert tok in av_txt, f"Missing token {tok!r} in ui_avatar.html"

    notices_txt = NOTICES_PATH.read_text(encoding="utf-8")
    assert "NatuPy" in notices_txt and "MIT License" in notices_txt and "2026" in notices_txt


def test_daemon_natupy_endpoints_and_path_traversal_rejection() -> None:
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock:
        tmp_rt = Path(tmp) / "runtime"
        coeff_dir = tmp_rt / "natupy_coeffs"
        coeff_dir.mkdir(parents=True, exist_ok=True)
        sample = _make_synthetic_coeff(400.0, "bra")
        (coeff_dir / "400_bra.json").write_text(json.dumps(sample), encoding="utf-8")

        # Also test avatar.local.json bust_physics passthrough & sanitization
        local_cfg = {
            "active_profile": "auto",
            "bust_physics": {
                "enabled": True,
                "volume": 400,
                "condition": "bikini",
                "softness": 1.25,
                "damping": 0.85,
                "max_pitch_deg": 14.0,
                "max_yaw_deg": 9.0,
                "evil_path": "C:/Windows/System32",
                "softness_oob": 99.0,
            },
        }
        (tmp_rt / "avatar.local.json").write_text(json.dumps(local_cfg), encoding="utf-8")

        cfg = ReverieConfig.from_runtime_dir(tmp_rt, port=0, engram_url=mock.base_url)
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            # 1. GET /v1/avatar/natupy_lite.js
            code, hdrs, body = _http_get(daemon.base_url, "/v1/avatar/natupy_lite.js")
            assert code == 200
            assert "javascript" in hdrs.get("content-type", "").lower()
            assert body == NATUPY_JS_PATH.read_bytes()

            # 2. Valid coeff fetch -> 200
            code, hdrs, body = _http_get(daemon.base_url, "/v1/avatar/natupy_coeff?volume=400&condition=bra")
            assert code == 200
            assert "application/json" in hdrs.get("content-type", "").lower()
            parsed = json.loads(body.decode("utf-8"))
            assert parsed["volume_ml"] == 400.0 and parsed["condition"] == "bra"

            # 3. Missing but whitelisted coeff -> 404
            code, _, _ = _http_get(daemon.base_url, "/v1/avatar/natupy_coeff?volume=400&condition=bikini")
            assert code == 404

            # 4. Path traversal & whitelist rejection -> 400
            bad_queries = [
                "/v1/avatar/natupy_coeff",
                "/v1/avatar/natupy_coeff?volume=400",
                "/v1/avatar/natupy_coeff?condition=bra",
                "/v1/avatar/natupy_coeff?volume=500&condition=bra",
                "/v1/avatar/natupy_coeff?volume=400&condition=corset",
                "/v1/avatar/natupy_coeff?volume=..%2F..%2Favatar.local&condition=bra",
                "/v1/avatar/natupy_coeff?volume=400&condition=bra%2F..%2F..%2Fpolicy",
                "/v1/avatar/natupy_coeff?volume=400\\..\\x&condition=bra",
                "/v1/avatar/natupy_coeff?volume=400&volume=200&condition=bra",
                "/v1/avatar/natupy_coeff?volume=400.0&condition=bra",
            ]
            for q in bad_queries:
                c_bad, _, _ = _http_get(daemon.base_url, q)
                assert c_bad == 400, f"Expected 400 for {q!r}, got {c_bad}"

            # 5. avatar.local.json bust_physics passthrough in /v1/avatar/state
            code, _, body = _http_get(daemon.base_url, "/v1/avatar/state")
            assert code == 200
            st = json.loads(body.decode("utf-8"))
            bp = st.get("config", {}).get("bust_physics")
            assert isinstance(bp, dict), f"Missing bust_physics in state config: {st.get('config')}"
            assert bp["enabled"] is True
            assert bp["volume"] == "400"
            assert bp["condition"] == "bikini"
            assert bp["softness"] == 1.25
            assert bp["damping"] == 0.85
            assert bp["maxPitchDeg"] == 14.0
            assert bp["maxYawDeg"] == 9.0
            assert "evil_path" not in bp and "softness_oob" not in bp


def test_natupy_lite_js_unit_and_golden_via_node() -> None:
    node = _find_node_exe()
    assert node is not None, "Node.js executable not found for natupy_lite.js verification"

    synth_json = json.dumps(_make_synthetic_coeff(400.0, "bra"))
    runtime_coeffs = REPO_ROOT / "runtime" / "natupy_coeffs"
    golden_dir = os.environ.get("REVERIE_NATUPY_GOLDEN_DIR", "").strip()

    js_script = r"""
const assert = require("assert");
const fs = require("fs");
const path = require("path");

require(process.env.NATUPY_JS);
require(process.env.VRM_JS);
const N = globalThis.ReverieNatuPyLite;
const V = globalThis.ReverieVrmLite;
assert(N && N.SwayModel && N.ThoraxDriveTracker && N.BustPhysicsDriver);
assert(V && V._coeffCache instanceof Map);

const coeff = JSON.parse(process.env.SYNTH_COEFF);

// 1. Adult guard & input validation
assert.throws(() => new N.SwayModel(coeff, {}), /NotAdultError/);
assert.throws(() => new N.SwayModel(coeff, { adult: false }), /NotAdultError/);
assert.throws(() => new N.SwayModel(coeff, { adult: 1 }), /NotAdultError/);
assert.throws(() => new N.SwayModel(coeff, { adult: true, side: "left" }));
assert.throws(() => new N.SwayModel(coeff, { adult: true, softness: 0.9 }));
assert.throws(() => new N.SwayModel(coeff, { adult: true, softness: 2.1 }));
assert.throws(() => new N.SwayModel(coeff, { adult: true, damping: 0.2 }));
assert.throws(() => new N.SwayModel(coeff, { adult: true, damping: 1.1 }));

const mL = new N.SwayModel(coeff, { adult: true, side: "L", tipOnly: false });
const mR = new N.SwayModel(coeff, { adult: true, side: "R", tipOnly: false });
const mTip = new N.SwayModel(coeff, { adult: true, side: "L", tipOnly: true });

assert.throws(() => mL.step(0, N.AT_REST));
assert.throws(() => mL.step(0.016, [0, 0, 0]));
assert.throws(() => mL.step(0.016, [NaN, 0, 0, 0, 0, 0, 0, 0, 0]));
assert.throws(() => mL.step(0.016, N.AT_REST, 1.5));

// 2. Standing still stays at 0
for (let i = 0; i < 30; i++) {
  const out = mL.step(1 / 60, N.AT_REST);
  for (const pt of N.POINTS) {
    for (let ax = 0; ax < 3; ax++) assert(Math.abs(out[pt][ax]) < 1e-12);
  }
}

// 3. Mirror symmetry (L vs R) and tipOnly exact parity (<= 1e-12 mm)
mL.reset(); mR.reset(); mTip.reset();
const tipBuf = new Float64Array(3);
function synthetic(t) {
  const s = (hz, ph = 0) => Math.sin(2 * Math.PI * hz * t + ph);
  const ramp = Math.pow(Math.min(1, t / 0.3), 2);
  const d = [
    3 * s(1.4), 9 * s(2.8, 0.4), 4 * s(2.8, 1.1),
    0.8 * s(2.8), 2.2 * s(1.4, 0.7), 0.7 * s(1.4, 2.0),
    14 * s(2.8, 1.6), 19 * s(1.4, 2.2), 6 * s(1.4, 3.5),
  ].map(x => ramp * x);
  d[1] -= 9.80665;
  return [d, ramp * 0.9 * s(1.4, 0.2)];
}
const DT = 1 / 120;
let maxTipDiffMm = 0;
for (let i = 0; i < 80; i++) {
  const [d, arm] = synthetic(i * DT);
  const dMir = [-d[0], d[1], d[2], d[3], -d[4], -d[5], d[6], -d[7], -d[8]];
  const oL = mL.step(DT, d, arm);
  const oR = mR.step(DT, dMir, -arm);
  mTip.step(DT, d, arm, tipBuf);
  for (let ax = 0; ax < 3; ax++) {
    const diffMm = Math.abs(oL.N3[ax] - tipBuf[ax]) * 1000;
    if (diffMm > maxTipDiffMm) maxTipDiffMm = diffMm;
  }
  for (const pt of N.POINTS) {
    assert(Math.abs(oR[pt][0] + oL[pt][0]) < 1e-12);
    assert(Math.abs(oR[pt][1] - oL[pt][1]) < 1e-12);
    assert(Math.abs(oR[pt][2] - oL[pt][2]) < 1e-12);
  }
}
assert(maxTipDiffMm <= 1e-12, "tipOnly diff exceeded 1e-12 mm: " + maxTipDiffMm);

// 4. Reset reproducibility
const mA = new N.SwayModel(coeff, { adult: true, side: "L", tipOnly: true });
const first = [];
for (let i = 0; i < 30; i++) {
  const [d, arm] = synthetic(i * DT);
  first.push(Array.from(mA.step(DT, d, arm)));
}
mA.reset();
for (let i = 0; i < 30; i++) {
  const [d, arm] = synthetic(i * DT);
  const again = Array.from(mA.step(DT, d, arm));
  for (let ax = 0; ax < 3; ax++) assert(Math.abs(again[ax] - first[i][ax]) < 1e-15);
}

// 5. ThoraxDriveTracker safety guards (dt > 0.08, jump > 0.25m, rot > 45deg)
const tr = new N.ThoraxDriveTracker({ heightScale: 1.5764 / 1.70, cutoffHz: 14.0 });
const d9 = new Float64Array(9);
const p0 = new Float64Array([0, 1.15, 0]);
const q0 = new Float64Array([0, 0, 0, 1]);
assert.strictEqual(tr.update(1 / 60, p0, q0, null, d9).needsReset, true);
assert.strictEqual(tr.update(1 / 60, p0, q0, null, d9).needsReset, false);
assert(Math.abs(d9[1] + 9.80665) < 1e-9);
// Large dt (tab wake)
assert.strictEqual(tr.update(0.25, p0, q0, null, d9).needsReset, true);
assert.strictEqual(tr.update(1 / 60, p0, q0, null, d9).needsReset, true);
assert.strictEqual(tr.update(1 / 60, p0, q0, null, d9).needsReset, false);
// Position jump > 0.25m
assert.strictEqual(tr.update(1 / 60, new Float64Array([0.5, 1.15, 0]), q0, null, d9).needsReset, true);
// Rotation jump > 45 deg (60 deg around Y)
const q60 = new Float64Array([0, Math.sin(Math.PI / 6), 0, Math.cos(Math.PI / 6)]);
assert.strictEqual(tr.update(1 / 60, new Float64Array([0.5, 1.15, 0]), q60, null, d9).needsReset, true);

// 6. BustPhysicsDriver impulse response & +-15deg / +-10deg angle clamp
const drv = new N.BustPhysicsDriver(coeff, { enabled: true, condition: "bra", maxPitchDeg: 15, maxYawDeg: 10 });
const bL = { rR: new Float32Array([0, 0, 0, 1]), cR: new Float32Array([0, 0, 0, 1]) };
const bR = { rR: new Float32Array([0, 0, 0, 1]), cR: new Float32Array([0, 0, 0, 1]) };
const r0L = new Float32Array([0.005, -0.008, 0.064]);
const r0R = new Float32Array([-0.005, -0.008, 0.064]);
const lL = Math.hypot(r0L[0], r0L[1], r0L[2]);
const lR = Math.hypot(r0R[0], r0R[1], r0R[2]);
drv.step(1 / 60, p0, q0, 0, bL, bR, r0L, lL, r0R, lR);
drv.addImpulse(0, -18.0, 8.0, 0.14);
let peakDisp = 0;
let maxAngleDeg = 0;
for (let f = 0; f < 120; f++) {
  drv.step(1 / 60, p0, q0, 0, bL, bR, r0L, lL, r0R, lR);
  const dbg = drv.getDebugState(true);
  const mag = Math.hypot(dbg.lastTipL[0], dbg.lastTipL[1], dbg.lastTipL[2]);
  if (mag > peakDisp) peakDisp = mag;
  const angDeg = 2 * Math.acos(Math.min(1, Math.abs(bL.cR[3]))) * 180 / Math.PI;
  if (angDeg > maxAngleDeg) maxAngleDeg = angDeg;
}
const finalDbg = drv.getDebugState(true);
const endDisp = Math.hypot(finalDbg.lastTipL[0], finalDbg.lastTipL[1], finalDbg.lastTipL[2]);
assert(peakDisp > 1e-4, "Impulse must produce measurable displacement: " + peakDisp);
assert(endDisp < peakDisp * 0.25, "Displacement must decay smoothly: end=" + endDisp + " peak=" + peakDisp);
assert(maxAngleDeg <= 18.2, "Angle must remain inside pitch/yaw clamp envelope: " + maxAngleDeg);

// 7. Runtime 400mL coeff files (if present): verify tipOnly parity including readout400 (400_bra)
const rtDir = process.env.RUNTIME_COEFFS;
let rtCount = 0;
if (rtDir && fs.existsSync(rtDir)) {
  for (const cond of ["none", "bra", "sports", "bikini"]) {
    const fp = path.join(rtDir, `400_${cond}.json`);
    if (!fs.existsSync(fp)) continue;
    const cj = JSON.parse(fs.readFileSync(fp, "ascii"));
    const mf = new N.SwayModel(cj, { adult: true, side: "L", tipOnly: false });
    const mt = new N.SwayModel(cj, { adult: true, side: "L", tipOnly: true });
    for (let i = 0; i < 160; i++) {
      const [d, arm] = synthetic(i * DT);
      const of = mf.step(DT, d, arm);
      mt.step(DT, d, arm, tipBuf);
      for (let ax = 0; ax < 3; ax++) {
        assert(Math.abs(of.N3[ax] - tipBuf[ax]) * 1000 <= 1e-12, `tipOnly mismatch on 400_${cond}`);
      }
    }
    rtCount++;
  }
}

// 8. Optional full 36-case upstream golden.json verification (when REVERIE_NATUPY_GOLDEN_DIR is provided)
let goldenCount = 0;
let goldenMaxErrMm = 0;
const gDir = process.env.GOLDEN_DIR;
if (gDir && fs.existsSync(path.join(gDir, "tests", "golden.json"))) {
  const GOLDEN = JSON.parse(fs.readFileSync(path.join(gDir, "tests", "golden.json"), "utf8"));
  for (const vol of N.VOLUMES_ML) {
    for (const cond of N.CONDITIONS) {
      const key = `${vol}_${cond}`;
      const cj = JSON.parse(fs.readFileSync(path.join(gDir, "src", "natupy", "data", `${key}.json`), "ascii"));
      const m = new N.SwayModel(cj, { adult: true, side: "L", tipOnly: false });
      const rows = [];
      for (let i = 0; i < 160; i++) {
        const [d, arm] = synthetic(i * DT);
        const o = m.step(DT, d, arm);
        if (i % 20 === 19) {
          const row = [];
          for (const pt of N.POINTS) row.push(o[pt][0] * 1000, o[pt][1] * 1000, o[pt][2] * 1000);
          rows.push(row);
        }
      }
      const exp = GOLDEN[key];
      assert.strictEqual(rows.length, exp.length);
      for (let r = 0; r < rows.length; r++) {
        for (let c = 0; c < rows[r].length; c++) {
          const e = Math.abs(rows[r][c] - exp[r][c]);
          if (e > goldenMaxErrMm) goldenMaxErrMm = e;
        }
      }
      goldenCount++;
    }
  }
  assert(goldenMaxErrMm <= 1e-6, "Golden max error exceeded 1e-6 mm: " + goldenMaxErrMm);
}

console.log(JSON.stringify({ ok: true, maxTipDiffMm, peakDisp, endDisp, maxAngleDeg, rtCount, goldenCount, goldenMaxErrMm }));
"""
    env = os.environ.copy()
    env["NATUPY_JS"] = str(NATUPY_JS_PATH)
    env["VRM_JS"] = str(VRM_JS_PATH)
    env["SYNTH_COEFF"] = synth_json
    env["RUNTIME_COEFFS"] = str(runtime_coeffs) if runtime_coeffs.is_dir() else ""
    env["GOLDEN_DIR"] = golden_dir

    proc = subprocess.run(
        [node, "-e", js_script],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, f"Node verification failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    summary = json.loads(proc.stdout.strip().splitlines()[-1])
    assert summary["ok"] is True
    assert summary["maxTipDiffMm"] <= 1e-12
    if golden_dir:
        assert summary["goldenCount"] == 36
        assert summary["goldenMaxErrMm"] <= 1e-6
    print(f"[PASS] Node.js natupy_lite verification: {summary}")


def main() -> int:
    test_static_assets_notices_and_size_guards()
    test_daemon_natupy_endpoints_and_path_traversal_rejection()
    test_natupy_lite_js_unit_and_golden_via_node()
    print("=== test_natupy_lite.py: ALL CHECKS PASS ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
