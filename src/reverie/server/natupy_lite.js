/* Reverie Zero-CDN Zero-GC NatuPy-JS Real-Time Breast Physics Engine
 *
 * Algorithm & coefficient schema derived from NatuPy (mino-minomushi/NatuPy).
 * NatuPy is licensed under the MIT License:
 *   Copyright (c) 2026 るー (@ru__ru__ru__ru)
 * See THIRD_PARTY_NOTICES.md for the full MIT License text.
 */
(function (G) {
  "use strict";

  const VERSION = "0.13.0";
  const GRAVITY = 9.80665;
  const VOLUMES_ML = Object.freeze([100.0, 200.0, 300.0, 400.0, 534.21, 635.07, 743.54, 859.93, 984.55]);
  const CONDITIONS = Object.freeze(["none", "bra", "sports", "bikini"]);
  const POINTS = Object.freeze([
    "T1", "T2",
    "U1", "U2", "U3", "U4", "U5",
    "M1", "M2", "M3", "M4", "M5",
    "N1", "N2", "N3", "N4", "N5",
    "B2", "B3",
  ]);
  const N3_INDEX = 14;
  const AT_REST = new Float64Array([0.0, -GRAVITY, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]);
  const DOF = 5;
  const MAX_STEP = 0.002;
  const REFERENCE_ML = 743.54;
  const HIST_LAGS = new Float64Array([0.018, 0.075, 0.24]);
  const HIST_CASCADE = 0.030;
  const R400_ENERGY_LAG = 0.13;
  const DEG2RAD = Math.PI / 180.0;

  function clamp(v, a, b) {
    return v < a ? a : (v > b ? b : v);
  }

  function saturate(x) {
    return x / Math.sqrt(1.0 + x * x);
  }

  function hinge(x, w) {
    return 0.5 * (x + Math.sqrt(x * x + w * w));
  }

  function lagVec(out, y, u0, u1, dt, tau, len) {
    const q = dt / tau;
    const e = Math.exp(-q);
    const m = q > 1e-12 ? (-Math.expm1(-q) / q) : (1.0 - 0.5 * q);
    const me = m - e;
    const om = 1.0 - m;
    for (let i = 0; i < len; i++) {
      out[i] = e * y[i] + me * u0[i] + om * u1[i];
    }
  }

  function lagScalar(y, u0, u1, dt, tau) {
    const q = dt / tau;
    const e = Math.exp(-q);
    const m = q > 1e-12 ? (-Math.expm1(-q) / q) : (1.0 - 0.5 * q);
    return e * y + (m - e) * u0 + (1.0 - m) * u1;
  }

  function solve5(m, y, x) {
    for (let k = 0; k < 5; k++) {
      const k5 = k * 5;
      const piv = m[k5 + k];
      for (let j = k + 1; j < 5; j++) {
        const j5 = j * 5;
        const q = m[j5 + k] / piv;
        for (let i = k; i < 5; i++) {
          m[j5 + i] -= q * m[k5 + i];
        }
        y[j] -= q * y[k];
      }
    }
    for (let k = 4; k >= 0; k--) {
      const k5 = k * 5;
      let sum = y[k];
      for (let j = k + 1; j < 5; j++) {
        sum -= m[k5 + j] * x[j];
      }
      x[k] = sum / m[k5 + k];
    }
  }

  function copyFlat2D(rows, cols) {
    const out = new Float64Array(rows.length * cols);
    for (let r = 0; r < rows.length; r++) {
      const row = rows[r];
      const base = r * cols;
      for (let c = 0; c < cols; c++) out[base + c] = row[c];
    }
    return out;
  }

  function v3RotInvQ(out, vx, vy, vz, q) {
    // Rotate v by conj(q) = (-qx, -qy, -qz, qw)
    const qx = -q[0], qy = -q[1], qz = -q[2], qw = q[3];
    const tx = 2.0 * (qy * vz - qz * vy);
    const ty = 2.0 * (qz * vx - qx * vz);
    const tz = 2.0 * (qx * vy - qy * vx);
    out[0] = vx + qw * tx + (qy * tz - qz * ty);
    out[1] = vy + qw * ty + (qz * tx - qx * tz);
    out[2] = vz + qw * tz + (qx * ty - qy * tx);
  }

  function v3RotQ(out, vx, vy, vz, q) {
    const qx = q[0], qy = q[1], qz = q[2], qw = q[3];
    const tx = 2.0 * (qy * vz - qz * vy);
    const ty = 2.0 * (qz * vx - qx * vz);
    const tz = 2.0 * (qx * vy - qy * vx);
    out[0] = vx + qw * tx + (qy * tz - qz * ty);
    out[1] = vy + qw * ty + (qz * tx - qx * tz);
    out[2] = vz + qw * tz + (qx * ty - qy * tx);
  }

  function qFromToUnit(out, ax, ay, az, bx, by, bz) {
    const d = clamp(ax * bx + ay * by + az * bz, -1.0, 1.0);
    if (d > 0.9999999) {
      out[0] = 0; out[1] = 0; out[2] = 0; out[3] = 1;
      return out;
    }
    if (d < -0.9999999) {
      let px = 0, py = -az, pz = ay;
      let pl = Math.hypot(px, py, pz);
      if (pl < 1e-4) { px = -az; py = 0; pz = ax; pl = Math.hypot(px, py, pz) || 1; }
      out[0] = px / pl; out[1] = py / pl; out[2] = pz / pl; out[3] = 0;
      return out;
    }
    const cx = ay * bz - az * by;
    const cy = az * bx - ax * bz;
    const cz = ax * by - ay * bx;
    const cw = 1.0 + d;
    const l = Math.hypot(cx, cy, cz, cw) || 1.0;
    out[0] = cx / l; out[1] = cy / l; out[2] = cz / l; out[3] = cw / l;
    return out;
  }

  function qMulF32(out, a, b) {
    const ax = a[0], ay = a[1], az = a[2], aw = a[3];
    const bx = b[0], by = b[1], bz = b[2], bw = b[3];
    out[0] = aw * bx + ax * bw + ay * bz - az * by;
    out[1] = aw * by - ax * bz + ay * bw + az * bx;
    out[2] = aw * bz + ax * by - ay * bx + az * bw;
    out[3] = aw * bw - ax * bx - ay * by - az * bz;
  }

  /* ======================================================================
   * SwayModel — Faithful Zero-GC JS port of natupy.model.SwayModel
   * ====================================================================== */
  class SwayModel {
    constructor(coeffJson, opts) {
      if (!opts || opts.adult !== true) {
        throw new Error("NotAdultError: This model is for adult bodies only. Pass { adult: true } to confirm.");
      }
      if (!coeffJson || typeof coeffJson !== "object" || !coeffJson.dynamics || !coeffJson.readout || !coeffJson.history) {
        throw new TypeError("SwayModel: invalid coefficient JSON");
      }
      const side = opts.side === undefined ? "L" : opts.side;
      if (side !== "L" && side !== "R") {
        throw new RangeError("side must be 'L' or 'R'");
      }
      const softness = opts.softness === undefined ? 1.0 : Number(opts.softness);
      const damping = opts.damping === undefined ? 1.0 : Number(opts.damping);
      this.tipOnly = opts.tipOnly === undefined ? true : !!opts.tipOnly;
      this.side = side;
      this._sign = side === "L" ? 1.0 : -1.0;
      this.volumeMl = Number(coeffJson.volume_ml);
      this.condition = String(coeffJson.condition || "");
      this._isRef = Math.abs(this.volumeMl - REFERENCE_ML) < 1e-6;
      this._featLen = this._isRef ? 21 : 31;

      // Dynamics coefficients (flattened Float64Array)
      const dyn = coeffJson.dynamics;
      this._center = Float64Array.from(dyn.center);
      this._forceMat = copyFlat2D(dyn.force, 3);       // 5 x 3
      this._spinMat = copyFlat2D(dyn.spin, 3);         // 5 x 3
      this._spinSqMat = copyFlat2D(dyn.spin_squared, 6); // 5 x 6
      this._armVec = Float64Array.from(dyn.arm);       // 5
      this._corner = Number(dyn.corner);
      this._stopRadius = Number(dyn.stop.radius);
      this._stopStiff = Number(dyn.stop.stiffness);
      this._stiffBase = copyFlat2D(dyn.stiffness, DOF);
      this._dampBase = copyFlat2D(dyn.damping, DOF);
      this._stiff = new Float64Array(DOF * DOF);
      this._damp = new Float64Array(DOF * DOF);

      const straps = dyn.straps;
      this._nStraps = straps.length;
      this._strapDirBase = new Float64Array(this._nStraps * DOF);
      this._strapDir = new Float64Array(this._nStraps * DOF);
      this._strapSlack = new Float64Array(this._nStraps);
      this._strapDampBase = new Float64Array(this._nStraps);
      this._strapDamp = new Float64Array(this._nStraps);
      this._strapPreload = new Float64Array(this._nStraps);
      for (let s = 0; s < this._nStraps; s++) {
        const st = straps[s];
        const base = s * DOF;
        for (let k = 0; k < DOF; k++) this._strapDirBase[base + k] = st.direction[k];
        this._strapSlack[s] = Number(st.slack);
        this._strapDampBase[s] = Number(st.damping);
        this._strapPreload[s] = hinge(-this._strapSlack[s], this._corner);
      }

      // Readout coefficients
      const ro = coeffJson.readout;
      this._bendLimit = Number(ro.bend_limit);
      this._ptLimits = new Float64Array(19);
      this._ptWeights = new Float64Array(57 * this._featLen);
      this.rest = {};
      for (let i = 0; i < 19; i++) {
        const k = POINTS[i];
        const pt = ro.points[k];
        this._ptLimits[i] = Number(pt.limit);
        this.rest[k] = [this._sign * pt.rest[0], pt.rest[1], pt.rest[2]];
        const wRows = pt.weights;
        for (let ax = 0; ax < 3; ax++) {
          const dstOff = (i * 3 + ax) * this._featLen;
          const src = wRows[ax];
          for (let c = 0; c < this._featLen; c++) this._ptWeights[dstOff + c] = src[c];
        }
      }

      // Optional readout400 (400 mL bra)
      const r4 = coeffJson.readout400 || null;
      this._hasR400 = !!r4;
      if (r4) {
        this._r4Tau = Float64Array.from(r4.memory.tau);
        this._r4LevelSq = Number(r4.memory.level) * Number(r4.memory.level);
        this._r4ArmWeight = Number(r4.memory.arm_weight);
        this._r4MemW = copyFlat2D(r4.memory_weights, 26);   // 57 x 26
        this._r4StateW = copyFlat2D(r4.state_weights, 28);  // 57 x 28
        this._r4Vert = Float64Array.from(r4.vertical);      // 19
        this._r4VertLevelSq = Number(r4.vertical_level) * Number(r4.vertical_level);
        this._r4Soften = Number(r4.vertical_soften);
      }

      // History correction coefficients (57 x 196)
      this._histCapMm = Number(coeffJson.history.cap_mm);
      this._histW = copyFlat2D(coeffJson.history.weights, 196);

      // Pre-allocated scratch / state buffers (Zero-GC during step)
      this._z = new Float64Array(DOF);
      this._v = new Float64Array(DOF);
      this._g = new Float64Array(DOF);
      this._m = new Float64Array(DOF * DOF);
      this._rhs = new Float64Array(DOF);
      this._dPrev = new Float64Array(9);
      this._dCur = new Float64Array(9);
      this._dSub = new Float64Array(9);
      this._pPrev = 0.0;
      this._hasLast = false;

      this._force = new Float64Array(3);
      this._fRest0 = new Float64Array(3);
      this._fRest1 = new Float64Array(3);
      this._r = new Float64Array(3);
      this._rv = new Float64Array(3);
      this._u = new Float64Array(3);
      this._ww = new Float64Array(6);

      this._bent = new Float64Array(DOF);
      this._roFeat = new Float64Array(this._featLen);
      this._baseOut = new Float64Array(57);
      this._r4Out = new Float64Array(57);

      // History buffers
      this._hHasLast = false;
      this._hFeat = new Float64Array(49);
      this._hLast = new Float64Array(49);
      this._hS0 = new Float64Array(49);
      this._hS1 = new Float64Array(49);
      this._hS2 = new Float64Array(49);
      this._hT0 = new Float64Array(49);
      this._hT1 = new Float64Array(49);
      this._hT2 = new Float64Array(49);
      this._hTmp0 = new Float64Array(49);
      this._hTmp1 = new Float64Array(49);
      this._hTmp2 = new Float64Array(49);
      this._hist196 = new Float64Array(196);

      // Readout400 scratch buffers
      if (this._hasR400) {
        this._r4HasLast = false;
        this._r4Energy = 0.0;
        this._r4LastEnergy = 0.0;
        this._r4X = new Float64Array(7);
        this._r4LastX = new Float64Array(7);
        this._r4L0 = new Float64Array(7);
        this._r4L1 = new Float64Array(7);
        this._r4L2 = new Float64Array(7);
        this._r4FMem = new Float64Array(26);
        this._r4FState = new Float64Array(28);
      }

      // Reusable outputs
      this._tipOut = new Float64Array(3);
      this._allOut = new Float64Array(57);
      this._allDict = {};
      for (let i = 0; i < 19; i++) {
        this._allDict[POINTS[i]] = new Float64Array(3);
      }

      this.softness = 1.0;
      this.damping = 1.0;
      this.tune({ softness, damping });
      this.reset();
    }

    tune(params) {
      if (!params || typeof params !== "object") return;
      const s = params.softness === undefined || params.softness === null ? this.softness : Number(params.softness);
      const c = params.damping === undefined || params.damping === null ? this.damping : Number(params.damping);
      if (!Number.isFinite(s) || s < 1.0 || s > 2.0) {
        throw new RangeError("softness must be within 1 to 2: " + s);
      }
      if (!Number.isFinite(c) || c < 0.25 || c > 1.0) {
        throw new RangeError("damping must be within 0.25 to 1: " + c);
      }
      this.softness = s;
      this.damping = c;
      const invS = 1.0 / s;
      const invSqrtS = 1.0 / Math.sqrt(s);
      for (let i = 0; i < DOF * DOF; i++) {
        this._stiff[i] = this._stiffBase[i] * invS;
        this._damp[i] = this._dampBase[i] * c;
      }
      for (let i = 0; i < this._nStraps * DOF; i++) {
        this._strapDir[i] = this._strapDirBase[i] * invSqrtS;
      }
      for (let i = 0; i < this._nStraps; i++) {
        this._strapDamp[i] = this._strapDampBase[i] * c;
      }
    }

    reset() {
      this._z.fill(0);
      this._v.fill(0);
      this._force.fill(0);
      this._dPrev.fill(0);
      this._pPrev = 0.0;
      this._hasLast = false;
      this._hHasLast = false;
      if (this._hasR400) {
        this._r4HasLast = false;
        this._r4Energy = 0.0;
        this._r4LastEnergy = 0.0;
      }
    }

    _forceAtRest(out, d) {
      const rx = this._center[0], ry = this._center[1], rz = this._center[2];
      const wx = d[3], wy = d[4], wz = d[5];
      const ax = d[6], ay = d[7], az = d[8];
      const ex = ay * rz - az * ry;
      const ey = az * rx - ax * rz;
      const ez = ax * ry - ay * rx;
      const wrx = wy * rz - wz * ry;
      const wry = wz * rx - wx * rz;
      const wrz = wx * ry - wy * rx;
      const cx = wy * wrz - wz * wry;
      const cy = wz * wrx - wx * wrz;
      const cz = wx * wry - wy * wrx;
      out[0] = d[0] - ex - cx;
      out[1] = d[1] - ey - cy + GRAVITY;
      out[2] = d[2] - ez - cz;
    }

    _substep(h, d, arm) {
      const z = this._z, v = this._v, g = this._g, m = this._m, rhs = this._rhs;
      const fm = this._forceMat, sm = this._spinMat, ssq = this._spinSqMat;
      const center = this._center, u = this._u, ww = this._ww;

      let r0 = center[0], r1 = center[1], r2 = center[2];
      let rv0 = 0.0, rv1 = 0.0, rv2 = 0.0;
      for (let k = 0; k < DOF; k++) {
        const k3 = k * 3;
        const zk = z[k], vk = v[k];
        const f0 = fm[k3], f1 = fm[k3 + 1], f2 = fm[k3 + 2];
        r0 += f0 * zk; r1 += f1 * zk; r2 += f2 * zk;
        rv0 += f0 * vk; rv1 += f1 * vk; rv2 += f2 * vk;
      }

      const wx = d[3], wy = d[4], wz = d[5];
      const ax = d[6], ay = d[7], az = d[8];
      const ex = ay * r2 - az * r1;
      const ey = az * r0 - ax * r2;
      const ez = ax * r1 - ay * r0;
      const wrx = wy * r2 - wz * r1;
      const wry = wz * r0 - wx * r2;
      const wrz = wx * r1 - wy * r0;
      const cfx = wy * wrz - wz * wry;
      const cfy = wz * wrx - wx * wrz;
      const cfz = wx * wry - wy * wrx;
      const crx = wy * rv2 - wz * rv1;
      const cry = wz * rv0 - wx * rv2;
      const crz = wx * rv1 - wy * rv0;

      u[0] = d[0] - ex - cfx - 2.0 * crx;
      u[1] = d[1] - ey - cfy - 2.0 * cry + GRAVITY;
      u[2] = d[2] - ez - cfz - 2.0 * crz;

      ww[0] = wx * wx; ww[1] = wy * wy; ww[2] = wz * wz;
      ww[3] = wx * wy; ww[4] = wy * wz; ww[5] = wx * wz;

      const stiff = this._stiff, damp = this._damp, armVec = this._armVec;
      for (let k = 0; k < DOF; k++) {
        const k3 = k * 3, k5 = k * 5, k6 = k * 6;
        let acc = armVec[k] * arm
          + ssq[k6] * ww[0] + ssq[k6 + 1] * ww[1] + ssq[k6 + 2] * ww[2]
          + ssq[k6 + 3] * ww[3] + ssq[k6 + 4] * ww[4] + ssq[k6 + 5] * ww[5]
          + fm[k3] * u[0] + fm[k3 + 1] * u[1] + fm[k3 + 2] * u[2]
          + sm[k3] * ax + sm[k3 + 1] * ay + sm[k3 + 2] * az;
        for (let j = 0; j < DOF; j++) {
          acc -= stiff[k5 + j] * z[j];
          m[k5 + j] = (k === j ? 1.0 : 0.0) + h * damp[k5 + j];
        }
        g[k] = acc;
      }

      const sDir = this._strapDir, sSlack = this._strapSlack, sDamp = this._strapDamp, sPre = this._strapPreload;
      const wCorner = this._corner, w2 = wCorner * wCorner;
      for (let s = 0; s < this._nStraps; s++) {
        const base = s * DOF;
        const d0 = sDir[base], d1 = sDir[base + 1], d2 = sDir[base + 2], d3 = sDir[base + 3], d4 = sDir[base + 4];
        const stretch = d0 * z[0] + d1 * z[1] + d2 * z[2] + d3 * z[3] + d4 * z[4] - sSlack[s];
        const sq = Math.sqrt(stretch * stretch + w2);
        const tension = 0.5 * (stretch + sq) - sPre[s];
        const hd = h * sDamp[s] * 0.5 * (1.0 + stretch / sq);
        for (let k = 0; k < DOF; k++) {
          const dk = sDir[base + k];
          g[k] -= dk * tension;
          const hdk = hd * dk;
          const k5 = k * 5;
          m[k5] += hdk * d0;
          m[k5 + 1] += hdk * d1;
          m[k5 + 2] += hdk * d2;
          m[k5 + 3] += hdk * d3;
          m[k5 + 4] += hdk * d4;
        }
      }

      const size = Math.sqrt(z[0] * z[0] + z[1] * z[1] + z[2] * z[2] + z[3] * z[3] + z[4] * z[4]);
      if (size > this._stopRadius) {
        const fac = this._stopStiff * (size - this._stopRadius) / size;
        for (let k = 0; k < DOF; k++) g[k] -= fac * z[k];
      }

      for (let k = 0; k < DOF; k++) rhs[k] = v[k] + h * g[k];
      solve5(m, rhs, v);
      for (let k = 0; k < DOF; k++) z[k] += h * v[k];
    }

    _stepDynamics(dt, d0, d1, p0, p1) {
      const n = Math.max(1, Math.ceil(dt / MAX_STEP - 1e-9));
      const h = dt / n;
      const ds = this._dSub;
      for (let i = 0; i < n; i++) {
        const q = (i + 0.5) / n;
        for (let c = 0; c < 9; c++) ds[c] = d0[c] + (d1[c] - d0[c]) * q;
        this._substep(h, ds, p0 + (p1 - p0) * q);
      }
    }

    _evalReadout(p, startPt, endPt) {
      const z = this._z, bent = this._bent, f = this._roFeat, invLim = 1.0 / this._bendLimit;
      for (let i = 0; i < DOF; i++) {
        f[i] = z[i];
        const t = z[i] * invLim;
        bent[i] = z[i] / Math.sqrt(1.0 + t * t);
      }
      f[5] = p;
      let idx = 6;
      for (let i = 0; i < DOF; i++) {
        const bi = bent[i];
        for (let j = i; j < DOF; j++) f[idx++] = bi * bent[j];
      }
      if (!this._isRef) {
        f[21] = p * Math.abs(p);
        f[22] = p * p;
        const v = this._v;
        for (let i = 0; i < DOF; i++) {
          const t = v[i] / 0.9;
          f[23 + i] = v[i] / Math.sqrt(1.0 + t * t);
        }
        const fc = this._force;
        for (let i = 0; i < 3; i++) {
          const t = fc[i] / 23.0;
          f[28 + i] = fc[i] / Math.sqrt(1.0 + t * t);
        }
      }

      const flen = this._featLen;
      const W = this._ptWeights;
      const out = this._baseOut;
      for (let pt = startPt; pt < endPt; pt++) {
        const row0 = pt * 3;
        let d0 = 0.0, d1 = 0.0, d2 = 0.0;
        const o0 = row0 * flen, o1 = (row0 + 1) * flen, o2 = (row0 + 2) * flen;
        for (let c = 0; c < flen; c++) {
          const fc = f[c];
          d0 += fc * W[o0 + c];
          d1 += fc * W[o1 + c];
          d2 += fc * W[o2 + c];
        }
        const size = Math.sqrt(d0 * d0 + d1 * d1 + d2 * d2);
        const cap = this._ptLimits[pt];
        if (size > cap) {
          const scale = (cap + 0.5 * cap * (1.0 - Math.exp(-(size - cap) / (0.5 * cap)))) / size;
          d0 *= scale; d1 *= scale; d2 *= scale;
        }
        out[row0] = d0;
        out[row0 + 1] = d1;
        out[row0 + 2] = d2;
      }
    }

    _stepReadout400(dt, d, p, startPt, endPt) {
      const x = this._r4X;
      x[0] = p;
      x[1] = d[0];
      x[2] = d[1] + GRAVITY;
      x[3] = d[2];
      x[4] = d[6] * 0.1;
      x[5] = d[7] * 0.1;
      x[6] = d[8] * 0.1;
      let energy = this._r4ArmWeight * p * p;
      for (let i = 1; i < 7; i++) energy += x[i] * x[i];

      if (!this._r4HasLast) {
        this._r4Energy = energy;
        this._r4L0.set(x);
        this._r4L1.set(x);
        this._r4L2.set(x);
        this._r4HasLast = true;
      } else {
        this._r4Energy = lagScalar(this._r4Energy, this._r4LastEnergy, energy, dt, R400_ENERGY_LAG);
        lagVec(this._r4L0, this._r4L0, this._r4LastX, x, dt, this._r4Tau[0], 7);
        lagVec(this._r4L1, this._r4L1, this._r4LastX, x, dt, this._r4Tau[1], 7);
        lagVec(this._r4L2, this._r4L2, this._r4LastX, x, dt, this._r4Tau[2], 7);
      }
      this._r4LastX.set(x);
      this._r4LastEnergy = energy;

      const q = this._r4Energy;
      const qPos = q > 0.0 ? q : 0.0;
      const a = this._r4L0, b = this._r4L1, c = this._r4L2;

      const gate = 1.0 / (1.0 + qPos / this._r4LevelSq);
      const fMem = this._r4FMem;
      const arm0 = a[0], arm1 = b[0], arm2 = c[0], arm3 = p - a[0];
      fMem[0] = arm0; fMem[1] = arm1; fMem[2] = arm2; fMem[3] = arm3;
      fMem[4] = arm0 * Math.abs(arm0); fMem[5] = arm1 * Math.abs(arm1); fMem[6] = arm2 * Math.abs(arm2);
      fMem[7] = arm0 * arm0; fMem[8] = arm1 * arm1; fMem[9] = arm2 * arm2;
      fMem[10] = gate * arm0; fMem[11] = gate * arm1; fMem[12] = gate * arm2; fMem[13] = gate * arm3;
      const g01 = gate * 0.1;
      for (let i = 0; i < 6; i++) {
        fMem[14 + i] = g01 * a[1 + i];
        fMem[20 + i] = g01 * b[1 + i];
      }

      const vl = qPos / this._r4VertLevelSq;
      const weight = 1.0 / (1.0 + vl * vl);
      const fSt = this._r4FState;
      const z = this._z, v = this._v;
      for (let i = 0; i < DOF; i++) fSt[i] = saturate(z[i] / 0.009);
      for (let i = 0; i < DOF; i++) fSt[5 + i] = saturate(v[i] / 0.28);
      fSt[10] = p; fSt[11] = arm0; fSt[12] = arm1; fSt[13] = arm2;
      fSt[14] = Math.abs(p) * p; fSt[15] = p * p;
      for (let i = 0; i < 6; i++) {
        fSt[16 + i] = 0.1 * a[1 + i];
        fSt[22 + i] = 0.1 * b[1 + i];
      }

      const q16 = q / 16.0;
      const ratio = 1.0 - this._r4Soften / (1.0 + q16 * q16);
      const xyz = this._baseOut, out = this._r4Out;
      const mW = this._r4MemW, sW = this._r4StateW, vert = this._r4Vert;

      for (let pt = startPt; pt < endPt; pt++) {
        const rBase = pt * 3;
        for (let ax = 0; ax < 3; ax++) {
          const row = rBase + ax;
          let dotM = 0.0;
          const mOff = row * 26;
          for (let k = 0; k < 26; k++) dotM += fMem[k] * mW[mOff + k];
          let val = xyz[row] + 0.001 * dotM;
          if (ax === 1) {
            val += weight * ((1.0 + vert[pt]) * xyz[row] - val);
          }
          let dotS = 0.0;
          const sOff = row * 28;
          for (let k = 0; k < 28; k++) dotS += sW[sOff + k] * fSt[k];
          val += 0.001 * dotS;
          out[row] = ax === 1 ? val * ratio : val;
        }
      }
    }

    _stepHistory(dt, d, p) {
      const f = this._hFeat;
      const a = saturate(d[0] / 5.0);
      const b = saturate((d[1] + GRAVITY) / 5.0);
      const c = saturate(d[2] / 5.0);
      const u = saturate(d[3] / 2.5);
      const v = saturate(d[4] / 2.5);
      const w = saturate(d[5] / 2.5);
      const x = saturate(d[6] / 25.0);
      const y = saturate(d[7] / 25.0);
      const z = saturate(d[8] / 25.0);
      f[0] = a; f[1] = b; f[2] = c; f[3] = p; f[4] = p * Math.abs(p); f[5] = p * p;
      f[6] = b * Math.abs(b); f[7] = a * a; f[8] = c * c; f[9] = b * p;
      f[10] = u; f[11] = v; f[12] = w; f[13] = x; f[14] = y; f[15] = z;
      f[16] = v * v; f[17] = v * w; f[18] = u * v; f[19] = u * u; f[20] = w * w;
      f[21] = y * y; f[22] = y * v; f[23] = v * p; f[24] = y * p; f[25] = u * p; f[26] = w * p;
      f[27] = v * a; f[28] = v * b; f[29] = v * c; f[30] = y * a; f[31] = y * b; f[32] = y * c;
      f[33] = Math.abs(v) * v; f[34] = Math.abs(y) * y; f[35] = y * z; f[36] = v * z; f[37] = y * w; f[38] = x * v;
      f[39] = v * v * v; f[40] = v * v * y; f[41] = y * y * v;
      f[42] = b * b; f[43] = b * c; f[44] = a * c; f[45] = a * b;
      f[46] = p * a; f[47] = p * c; f[48] = p * y * y;

      if (!this._hHasLast) {
        this._hS0.set(f); this._hS1.set(f); this._hS2.set(f);
        this._hT0.set(f); this._hT1.set(f); this._hT2.set(f);
        this._hHasLast = true;
      } else {
        lagVec(this._hS0, this._hS0, this._hLast, f, dt, HIST_LAGS[0], 49);
        lagVec(this._hS1, this._hS1, this._hLast, f, dt, HIST_LAGS[1], 49);
        lagVec(this._hS2, this._hS2, this._hLast, f, dt, HIST_LAGS[2], 49);
        lagVec(this._hTmp0, this._hT0, this._hLast, f, dt, HIST_CASCADE, 49);
        lagVec(this._hTmp1, this._hT1, this._hT0, this._hTmp0, dt, HIST_CASCADE, 49);
        lagVec(this._hTmp2, this._hT2, this._hT1, this._hTmp1, dt, HIST_CASCADE, 49);
        this._hT0.set(this._hTmp0);
        this._hT1.set(this._hTmp1);
        this._hT2.set(this._hTmp2);
      }
      this._hLast.set(f);
      const h196 = this._hist196;
      h196.set(this._hS0, 0);
      h196.set(this._hS1, 49);
      h196.set(this._hS2, 98);
      h196.set(this._hT2, 147);
    }

    step(dt, drive9, arm, outTip3) {
      const dtN = Number(dt);
      const pRaw = arm === undefined ? 0.0 : Number(arm);
      if (!(dtN > 0.0) || !Number.isFinite(dtN) || !drive9 || drive9.length !== 9 || !Number.isFinite(pRaw)) {
        throw new RangeError("step() needs dt > 0 and nine finite drive values");
      }
      if (Math.abs(pRaw) > 1.00001) {
        throw new RangeError("arm must be within -1 to 1: " + arm);
      }
      const d = this._dCur;
      for (let i = 0; i < 9; i++) {
        const val = Number(drive9[i]);
        if (!Number.isFinite(val)) throw new RangeError("step() needs finite drive values");
        d[i] = val;
      }
      let p = pRaw;
      if (this._sign < 0.0) {
        d[0] = -d[0]; d[4] = -d[4]; d[5] = -d[5]; d[7] = -d[7]; d[8] = -d[8];
        p = -p;
      }
      if (this._hasLast) {
        this._stepDynamics(dtN, this._dPrev, d, this._pPrev, p);
        if (!this._isRef) {
          this._forceAtRest(this._fRest0, this._dPrev);
          this._forceAtRest(this._fRest1, d);
          lagVec(this._force, this._force, this._fRest0, this._fRest1, dtN, 0.015, 3);
        }
      }
      this._dPrev.set(d);
      this._pPrev = p;
      this._hasLast = true;

      const startPt = this.tipOnly ? N3_INDEX : 0;
      const endPt = this.tipOnly ? (N3_INDEX + 1) : 19;
      this._evalReadout(p, startPt, endPt);
      let srcOut = this._baseOut;
      if (this._hasR400) {
        this._stepReadout400(dtN, d, p, startPt, endPt);
        srcOut = this._r4Out;
      }
      this._stepHistory(dtN, d, p);

      const h196 = this._hist196;
      const hW = this._histW;
      const cap = this._histCapMm;
      const sign = this._sign;

      if (this.tipOnly) {
        const dst = outTip3 || this._tipOut;
        const rBase = N3_INDEX * 3;
        for (let ax = 0; ax < 3; ax++) {
          const row = rBase + ax;
          const off = row * 196;
          let acc = 0.0;
          for (let c = 0; c < 196; c++) acc += hW[off + c] * h196[c];
          const corr = 0.001 * clamp(acc, -cap, cap);
          const v = srcOut[row] + corr;
          dst[ax] = ax === 0 ? sign * v : v;
        }
        return dst;
      }

      const flatDst = outTip3 && outTip3.length >= 57 ? outTip3 : this._allOut;
      for (let pt = 0; pt < 19; pt++) {
        const rBase = pt * 3;
        const ptArr = this._allDict[POINTS[pt]];
        for (let ax = 0; ax < 3; ax++) {
          const row = rBase + ax;
          const off = row * 196;
          let acc = 0.0;
          for (let c = 0; c < 196; c++) acc += hW[off + c] * h196[c];
          const corr = 0.001 * clamp(acc, -cap, cap);
          const v = srcOut[row] + corr;
          const sv = ax === 0 ? sign * v : v;
          flatDst[row] = sv;
          ptArr[ax] = sv;
        }
      }
      return outTip3 && outTip3.length >= 57 ? flatDst : this._allDict;
    }
  }

  /* ======================================================================
   * ThoraxDriveTracker — Causal online 1st/2nd differentiator (Zero-GC)
   * ====================================================================== */
  class ThoraxDriveTracker {
    constructor(opts) {
      const o = opts || {};
      this.heightScale = Number.isFinite(Number(o.heightScale)) && Number(o.heightScale) > 0.1
        ? Number(o.heightScale) : (1.5764 / 1.70);
      this.cutoffHz = Number.isFinite(Number(o.cutoffHz)) && Number(o.cutoffHz) > 0.5
        ? Number(o.cutoffHz) : 14.0;
      const off = o.restOriginOffset;
      this._off = new Float64Array([
        off && Number.isFinite(Number(off[0])) ? Number(off[0]) : 0.0,
        off && Number.isFinite(Number(off[1])) ? Number(off[1]) : 0.0,
        off && Number.isFinite(Number(off[2])) ? Number(off[2]) : 0.0,
      ]);
      this._init = false;
      this._pOrg = new Float64Array(3);
      this._prevP = new Float64Array(3);
      this._prevQ = new Float64Array([0, 0, 0, 1]);
      this._vFilt = new Float64Array(3);
      this._aFilt = new Float64Array(3);
      this._wFilt = new Float64Array(3);
      this._alFilt = new Float64Array(3);
      this._tmp3 = new Float64Array(3);
      this._fWorld = new Float64Array(3);
      this._res = { needsReset: false };
    }

    reset() {
      this._init = false;
      this._vFilt.fill(0);
      this._aFilt.fill(0);
      this._wFilt.fill(0);
      this._alFilt.fill(0);
    }

    update(dt, worldPos3, worldQuat4, impulseAcc3, outDrive9) {
      const dst = outDrive9;
      const qx = worldQuat4[0], qy = worldQuat4[1], qz = worldQuat4[2], qw = worldQuat4[3];
      const ql = Math.hypot(qx, qy, qz, qw);
      const valid = dt > 0.0 && dt <= 0.08 && Number.isFinite(dt) && ql > 1e-6
        && Number.isFinite(worldPos3[0]) && Number.isFinite(worldPos3[1]) && Number.isFinite(worldPos3[2]);

      if (!valid) {
        this.reset();
        dst.set(AT_REST);
        this._res.needsReset = true;
        return this._res;
      }

      const nqx = qx / ql, nqy = qy / ql, nqz = qz / ql, nqw = qw / ql;
      const qTmp = this._prevQ; // temporary read below
      // Compute pOrg = worldPos + R(q) * restOriginOffset
      const ox = this._off[0], oy = this._off[1], oz = this._off[2];
      let px = worldPos3[0], py = worldPos3[1], pz = worldPos3[2];
      if (ox !== 0.0 || oy !== 0.0 || oz !== 0.0) {
        const tx = 2.0 * (nqy * oz - nqz * oy);
        const ty = 2.0 * (nqz * ox - nqx * oz);
        const tz = 2.0 * (nqx * oy - nqy * ox);
        px += ox + nqw * tx + (nqy * tz - nqz * ty);
        py += oy + nqw * ty + (nqz * tx - nqx * tz);
        pz += oz + nqw * tz + (nqx * ty - nqy * tx);
      }

      if (!this._init) {
        this._prevP[0] = px; this._prevP[1] = py; this._prevP[2] = pz;
        this._prevQ[0] = nqx; this._prevQ[1] = nqy; this._prevQ[2] = nqz; this._prevQ[3] = nqw;
        this._vFilt.fill(0); this._aFilt.fill(0); this._wFilt.fill(0); this._alFilt.fill(0);
        this._init = true;
        dst.set(AT_REST);
        this._res.needsReset = true;
        return this._res;
      }

      const dpx = px - this._prevP[0], dpy = py - this._prevP[1], dpz = pz - this._prevP[2];
      const dist = Math.hypot(dpx, dpy, dpz);

      // dq = q * conj(prevQ)
      const pqx = qTmp[0], pqy = qTmp[1], pqz = qTmp[2], pqw = qTmp[3];
      let dqx = nqw * (-pqx) + nqx * pqw + nqy * (-pqz) - nqz * (-pqy);
      let dqy = nqw * (-pqy) - nqx * (-pqz) + nqy * pqw + nqz * (-pqx);
      let dqz = nqw * (-pqz) + nqx * (-pqy) - nqy * (-pqx) + nqz * pqw;
      let dqw = nqw * pqw - nqx * (-pqx) - nqy * (-pqy) - nqz * (-pqz);
      if (dqw < 0.0) { dqx = -dqx; dqy = -dqy; dqz = -dqz; dqw = -dqw; }
      const sinHalf = Math.hypot(dqx, dqy, dqz);
      const ang = 2.0 * Math.atan2(sinHalf, dqw);

      if (dist > 0.25 || ang > (45.0 * DEG2RAD)) {
        this._prevP[0] = px; this._prevP[1] = py; this._prevP[2] = pz;
        this._prevQ[0] = nqx; this._prevQ[1] = nqy; this._prevQ[2] = nqz; this._prevQ[3] = nqw;
        this._vFilt.fill(0); this._aFilt.fill(0); this._wFilt.fill(0); this._alFilt.fill(0);
        dst.set(AT_REST);
        this._res.needsReset = true;
        return this._res;
      }

      const alpha = 1.0 - Math.exp(-2.0 * Math.PI * this.cutoffHz * dt);
      const invDt = 1.0 / dt;

      // Linear velocity & acceleration (filtered)
      const vxR = dpx * invDt, vyR = dpy * invDt, vzR = dpz * invDt;
      const pv0 = this._vFilt[0], pv1 = this._vFilt[1], pv2 = this._vFilt[2];
      const nv0 = pv0 + (vxR - pv0) * alpha;
      const nv1 = pv1 + (vyR - pv1) * alpha;
      const nv2 = pv2 + (vzR - pv2) * alpha;
      this._vFilt[0] = nv0; this._vFilt[1] = nv1; this._vFilt[2] = nv2;
      this._aFilt[0] += ((nv0 - pv0) * invDt - this._aFilt[0]) * alpha;
      this._aFilt[1] += ((nv1 - pv1) * invDt - this._aFilt[1]) * alpha;
      this._aFilt[2] += ((nv2 - pv2) * invDt - this._aFilt[2]) * alpha;

      // Angular velocity & angular acceleration (filtered)
      let wxR = 0.0, wyR = 0.0, wzR = 0.0;
      if (sinHalf > 1e-8) {
        const s = (ang * invDt) / sinHalf;
        wxR = dqx * s; wyR = dqy * s; wzR = dqz * s;
      }
      const pw0 = this._wFilt[0], pw1 = this._wFilt[1], pw2 = this._wFilt[2];
      const nw0 = pw0 + (wxR - pw0) * alpha;
      const nw1 = pw1 + (wyR - pw1) * alpha;
      const nw2 = pw2 + (wzR - pw2) * alpha;
      this._wFilt[0] = nw0; this._wFilt[1] = nw1; this._wFilt[2] = nw2;
      this._alFilt[0] += ((nw0 - pw0) * invDt - this._alFilt[0]) * alpha;
      this._alFilt[1] += ((nw1 - pw1) * invDt - this._alFilt[1]) * alpha;
      this._alFilt[2] += ((nw2 - pw2) * invDt - this._alFilt[2]) * alpha;

      this._prevP[0] = px; this._prevP[1] = py; this._prevP[2] = pz;
      this._prevQ[0] = nqx; this._prevQ[1] = nqy; this._prevQ[2] = nqz; this._prevQ[3] = nqw;

      const invH = 1.0 / this.heightScale;
      const ix = impulseAcc3 ? impulseAcc3[0] : 0.0;
      const iy = impulseAcc3 ? impulseAcc3[1] : 0.0;
      const iz = impulseAcc3 ? impulseAcc3[2] : 0.0;

      // Transform world vectors into thorax local frame via conj(q)
      const t3 = this._tmp3;
      v3RotInvQ(t3, -this._aFilt[0] * invH - ix, -GRAVITY - this._aFilt[1] * invH - iy, -this._aFilt[2] * invH - iz, this._prevQ);
      dst[0] = t3[0]; dst[1] = t3[1]; dst[2] = t3[2];
      v3RotInvQ(t3, nw0, nw1, nw2, this._prevQ);
      dst[3] = t3[0]; dst[4] = t3[1]; dst[5] = t3[2];
      v3RotInvQ(t3, this._alFilt[0], this._alFilt[1], this._alFilt[2], this._prevQ);
      dst[6] = t3[0]; dst[7] = t3[1]; dst[8] = t3[2];

      this._res.needsReset = false;
      return this._res;
    }
  }

  /* ======================================================================
   * BustPhysicsDriver — High-level Zero-GC bridge for VrmStageRenderer
   * ====================================================================== */
  const MAX_IMPULSES = 8;

  class BustPhysicsDriver {
    constructor(coeffJson, cfg) {
      const c = cfg || {};
      this.enabled = c.enabled !== false;
      this.condition = String(c.condition || (coeffJson && coeffJson.condition) || "bra");
      this.heightScale = Number.isFinite(Number(c.heightScale)) && Number(c.heightScale) > 0.1
        ? Number(c.heightScale) : (1.5764 / 1.70);
      this.maxPitchRad = clamp(Number.isFinite(Number(c.maxPitchDeg)) ? Number(c.maxPitchDeg) : 15.0, 1.0, 30.0) * DEG2RAD;
      this.maxYawRad = clamp(Number.isFinite(Number(c.maxYawDeg)) ? Number(c.maxYawDeg) : 10.0, 1.0, 25.0) * DEG2RAD;
      this.maxDispM = 0.025;

      const soft = Number.isFinite(Number(c.softness)) ? clamp(Number(c.softness), 1.0, 2.0) : 1.0;
      const damp = Number.isFinite(Number(c.damping)) ? clamp(Number(c.damping), 0.25, 1.0) : 1.0;
      this.modelL = new SwayModel(coeffJson, { adult: true, side: "L", softness: soft, damping: damp, tipOnly: true });
      this.modelR = new SwayModel(coeffJson, { adult: true, side: "R", softness: soft, damping: damp, tipOnly: true });
      this.tracker = new ThoraxDriveTracker({ heightScale: this.heightScale, cutoffHz: 14.0 });

      // Pre-allocated impulse ring buffer (ax, ay, az, elapsed, duration)
      this._impData = new Float64Array(MAX_IMPULSES * 5);
      this._impAcc = new Float64Array(3);
      this._drive9 = new Float64Array(9);
      this._tipL = new Float64Array(3);
      this._tipR = new Float64Array(3);
      this._qTmp = new Float64Array(4);
      this._vTmp = new Float64Array(3);
      this._qDelta = new Float32Array(4);
      this._lastStepMs = 0.0;
      this._resets = 0;
    }

    tune(softness, damping) {
      this.modelL.tune({ softness, damping });
      this.modelR.tune({ softness, damping });
    }

    reset() {
      this.modelL.reset();
      this.modelR.reset();
      this.tracker.reset();
      this._impData.fill(0);
      this._tipL.fill(0);
      this._tipR.fill(0);
      this._resets++;
    }

    addImpulse(ax, ay, az, durationSec) {
      const dur = clamp(Number.isFinite(Number(durationSec)) ? Number(durationSec) : 0.14, 0.02, 1.5);
      if (!Number.isFinite(ax) || !Number.isFinite(ay) || !Number.isFinite(az)) return;
      let slot = -1;
      let oldestRatio = -1.0;
      for (let i = 0; i < MAX_IMPULSES; i++) {
        const b = i * 5;
        if (this._impData[b + 4] <= 0.0) { slot = i; break; }
        const r = this._impData[b + 3] / this._impData[b + 4];
        if (r > oldestRatio) { oldestRatio = r; slot = i; }
      }
      if (slot < 0) slot = 0;
      const b = slot * 5;
      this._impData[b] = clamp(ax, -30.0, 30.0);
      this._impData[b + 1] = clamp(ay, -30.0, 30.0);
      this._impData[b + 2] = clamp(az, -30.0, 30.0);
      this._impData[b + 3] = 0.0;
      this._impData[b + 4] = dur;
    }

    _sampleImpulses(dt) {
      let ax = 0.0, ay = 0.0, az = 0.0;
      const arr = this._impData;
      for (let i = 0; i < MAX_IMPULSES; i++) {
        const b = i * 5;
        const dur = arr[b + 4];
        if (dur <= 0.0) continue;
        const el = arr[b + 3] + dt;
        if (el >= dur) {
          arr[b + 4] = 0.0;
          continue;
        }
        arr[b + 3] = el;
        const env = Math.sin(Math.PI * (el / dur));
        ax += arr[b] * env;
        ay += arr[b + 1] * env;
        az += arr[b + 2] * env;
      }
      this._impAcc[0] = ax;
      this._impAcc[1] = ay;
      this._impAcc[2] = az;
    }

    _applySide(tip, bustNode, r0, r0Len) {
      const hs = this.heightScale;
      let dx = tip[0] * hs, dy = tip[1] * hs, dz = tip[2] * hs;
      const dl = Math.hypot(dx, dy, dz);
      if (dl > this.maxDispM) {
        const sc = this.maxDispM / dl;
        dx *= sc; dy *= sc; dz *= sc;
      }
      // Rotate displacement into bust local frame if rR != identity
      const rR = bustNode.rR;
      if (Math.abs(rR[3] - 1.0) > 1e-5) {
        v3RotInvQ(this._vTmp, dx, dy, dz, rR);
        dx = this._vTmp[0]; dy = this._vTmp[1]; dz = this._vTmp[2];
      }

      const u0x = r0[0] / r0Len, u0y = r0[1] / r0Len, u0z = r0[2] / r0Len;
      let r1x = r0[0] + dx, r1y = r0[1] + dy, r1z = r0[2] + dz;
      const r1Len = Math.hypot(r1x, r1y, r1z);
      if (r1Len < 1e-6) {
        bustNode.cR.set(rR);
        return;
      }
      const u1x = r1x / r1Len, u1y = r1y / r1Len, u1z = r1z / r1Len;

      // Build orthonormal basis around rest tip direction u0: eRight = norm((0,1,0) x u0), eUp = u0 x eRight
      let rx = u0z, ry = 0.0, rz = -u0x;
      const rl = Math.hypot(rx, ry, rz);
      if (rl > 1e-5) { rx /= rl; rz /= rl; }
      else { rx = 1.0; ry = 0.0; rz = 0.0; }
      const ux = u0y * rz - u0z * ry;
      const uy = u0z * rx - u0x * rz;
      const uz = u0x * ry - u0y * rx;

      const fwd = Math.max(0.1, u1x * u0x + u1y * u0y + u1z * u0z);
      const yaw = clamp(Math.atan2(u1x * rx + u1y * ry + u1z * rz, fwd), -this.maxYawRad, this.maxYawRad);
      const pitch = clamp(Math.atan2(u1x * ux + u1y * uy + u1z * uz, fwd), -this.maxPitchRad, this.maxPitchRad);

      const cp = Math.cos(pitch), sp = Math.sin(pitch);
      const cy = Math.cos(yaw), sy = Math.sin(yaw);
      const cR = cp * sy, cU = sp, cF = cp * cy;
      let cx = cR * rx + cU * ux + cF * u0x;
      let cyy = cR * ry + cU * uy + cF * u0y;
      let cz = cR * rz + cU * uz + cF * u0z;
      const cl = Math.hypot(cx, cyy, cz) || 1.0;
      cx /= cl; cyy /= cl; cz /= cl;

      qFromToUnit(this._qDelta, u0x, u0y, u0z, cx, cyy, cz);
      qMulF32(bustNode.cR, rR, this._qDelta);
    }

    step(dt, pos3, quat4, rootYaw, bustL, bustR, r0L, r0LenL, r0R, r0LenR) {
      if (!this.enabled) return false;
      const t0 = typeof performance !== "undefined" && performance.now ? performance.now() : 0.0;
      let px = pos3[0], py = pos3[1], pz = pos3[2];
      const q = this._qTmp;
      if (rootYaw !== 0.0) {
        // Undo VRM 0.9 rootYaw around Y axis so tracker sees character-facing +Z frame
        const c = Math.cos(-rootYaw * 0.5), s = Math.sin(-rootYaw * 0.5);
        const cr = Math.cos(-rootYaw), sr = Math.sin(-rootYaw);
        const npx = cr * px + sr * pz;
        const npz = -sr * px + cr * pz;
        px = npx; pz = npz;
        // q = qY(-rootYaw) * quat4
        const bx = quat4[0], by = quat4[1], bz = quat4[2], bw = quat4[3];
        q[0] = c * bx + s * bz;
        q[1] = c * by + s * bw;
        q[2] = c * bz - s * bx;
        q[3] = c * bw - s * by;
      } else {
        q[0] = quat4[0]; q[1] = quat4[1]; q[2] = quat4[2]; q[3] = quat4[3];
      }
      this._vTmp[0] = px; this._vTmp[1] = py; this._vTmp[2] = pz;

      this._sampleImpulses(dt);
      const st = this.tracker.update(dt, this._vTmp, q, this._impAcc, this._drive9);
      if (st.needsReset) {
        this.modelL.reset();
        this.modelR.reset();
        this._resets++;
      }
      const stepDt = clamp(dt, 0.001, 0.05);
      this.modelL.step(stepDt, this._drive9, 0.0, this._tipL);
      this.modelR.step(stepDt, this._drive9, 0.0, this._tipR);

      if (!Number.isFinite(this._tipL[0]) || !Number.isFinite(this._tipL[1]) || !Number.isFinite(this._tipL[2])
        || !Number.isFinite(this._tipR[0]) || !Number.isFinite(this._tipR[1]) || !Number.isFinite(this._tipR[2])) {
        this.reset();
        bustL.cR.set(bustL.rR);
        bustR.cR.set(bustR.rR);
        return false;
      }

      this._applySide(this._tipL, bustL, r0L, r0LenL);
      this._applySide(this._tipR, bustR, r0R, r0LenR);

      if (t0 > 0.0) this._lastStepMs = performance.now() - t0;
      return true;
    }

    getDebugState(active) {
      return {
        active: !!active,
        enabled: !!this.enabled,
        condition: this.condition,
        lastTipL: [this._tipL[0], this._tipL[1], this._tipL[2]],
        lastTipR: [this._tipR[0], this._tipR[1], this._tipR[2]],
        lastStepMs: this._lastStepMs,
        resets: this._resets,
      };
    }

    static emptyDebugState(enabled, cond) {
      return {
        active: false,
        enabled: !!enabled,
        condition: String(cond || ""),
        lastTipL: [0, 0, 0],
        lastTipR: [0, 0, 0],
        lastStepMs: 0,
        resets: 0,
      };
    }

    static async loadCoeff(url, cache) {
      if (typeof url !== "string" || !url.startsWith("/") || url.startsWith("//") || url.includes("\\")) {
        throw new Error("NatuPy coeff URL must be a same-origin relative path");
      }
      if (cache && cache.has(url)) return cache.get(url);
      const res = await fetch(url, { cache: "no-store" });
      if (!res.ok) return null;
      const j = await res.json();
      if (cache) cache.set(url, j);
      return j;
    }
  }

  G.ReverieNatuPyLite = {
    VERSION,
    GRAVITY,
    VOLUMES_ML,
    CONDITIONS,
    POINTS,
    N3_INDEX,
    AT_REST,
    SwayModel,
    ThoraxDriveTracker,
    BustPhysicsDriver,
  };
})(typeof window !== "undefined" ? window : globalThis);
