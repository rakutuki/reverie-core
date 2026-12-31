"""Offline deterministic tests for avatar stage, asset path jail, config switching, game power saver, UI constraints, and distribution tier."""

from __future__ import annotations

import getpass
import http.client
import json
import os
import re
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
_TESTS_DIR = _REPO_ROOT / "tests"
for _p in (str(_SRC_DIR), str(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _mock_engram_v05 import MockEngramV05Server  # noqa: E402
import reverie  # noqa: E402
from reverie.config import ReverieConfig  # noqa: E402
from reverie.senses.win32_probe import WindowSnapshot  # noqa: E402
from reverie.server.daemon import ReverieDaemon  # noqa: E402

_LAYER_FILENAMES: tuple[str, ...] = (
    "02b_head_face.png",
    "02a_body_minimal_neck.png",
    "outfit_01_maid.png",
    "outfit_02_hoodie.png",
    "08_headdress.png",
    "09_choker.png",
    "03a_sclera.png",
    "03b_iris.png",
    "06_mouth_smile.png",
    "06_mouth_open.png",
)


def _make_minimal_png_bytes() -> bytes:
    """Create a valid minimal 1x1 RGBA PNG using only Python stdlib."""

    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x80\x40\xff")
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _http_raw_get(base_url: str, raw_path: str, timeout: float = 5.0) -> tuple[int, dict[str, str], bytes]:
    """Issue a raw GET without client-side URL normalization (preserves '..' and '%2e%2e')."""
    parts = urllib.parse.urlsplit(base_url)
    conn = http.client.HTTPConnection(parts.hostname or "127.0.0.1", int(parts.port or 80), timeout=timeout)
    try:
        conn.request("GET", raw_path)
        resp = conn.getresponse()
        body = resp.read()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return int(resp.status), headers, body
    finally:
        conn.close()


def _http_post_json(
    url: str, payload: dict[str, Any], timeout: float = 5.0
) -> tuple[int, bytes]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def _detect_os_username() -> str:
    for key in ("USERNAME", "USER"):
        val = (os.environ.get(key) or "").strip()
        if val:
            return val
    try:
        return (getpass.getuser() or "").strip()
    except Exception:
        return ""


def test_layered_25d_mount_and_path_jail() -> None:
    png_bytes = _make_minimal_png_bytes()
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock:
        tmp_rt = Path(tmp) / "runtime"
        tmp_assets = Path(tmp) / "assets"
        tmp_assets.mkdir(parents=True, exist_ok=True)
        for fname in _LAYER_FILENAMES:
            (tmp_assets / fname).write_bytes(png_bytes)

        cfg = ReverieConfig.from_runtime_dir(
            tmp_rt,
            port=0,
            engram_url=mock.base_url,
            avatar_assets_dir=tmp_assets,
        )
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            code, _, raw = _http_raw_get(daemon.base_url, "/v1/avatar/state")
            assert code == 200, f"Expected HTTP 200, got {code}"
            raw_text = raw.decode("utf-8")
            state = json.loads(raw_text)

            assert state["mode"] == "layered_25d", f"Unexpected mode: {state.get('mode')!r}"
            assert state["layered_25d_available"] is True
            assert "02b_head_face.png" in state["available_layers"], (
                f"Expected '02b_head_face.png' in available_layers, got {state.get('available_layers')!r}"
            )
            assert "maid" in state["available_outfits"]
            assert "hoodie" in state["available_outfits"]

            os_user = _detect_os_username()
            if len(os_user) >= 3:
                assert os_user.lower() not in raw_text.lower(), "Raw OS username leaked in /v1/avatar/state"

            # Valid asset delivery
            asset_code, asset_hdrs, asset_body = _http_raw_get(
                daemon.base_url, "/v1/avatar/assets/02b_head_face.png"
            )
            assert asset_code == 200, f"Expected HTTP 200 for valid asset, got {asset_code}"
            assert asset_hdrs.get("content-type", "").split(";", 1)[0].strip().lower() == "image/png"
            assert asset_body == png_bytes

            # Path traversal and forbidden filenames -> HTTP 403
            forbidden_paths = (
                "../pyproject.toml",
                "%2e%2e%2fpyproject.toml",
                ".env",
                "payload.exe",
                "C:secret.png",
                "sub/02b_head_face.png",
            )
            for bad in forbidden_paths:
                bad_code, _, _ = _http_raw_get(daemon.base_url, f"/v1/avatar/assets/{bad}")
                assert bad_code == 403, f"Expected HTTP 403 for {bad!r}, got {bad_code}"

            # Missing valid filename -> HTTP 404
            miss_code, _, _ = _http_raw_get(daemon.base_url, "/v1/avatar/assets/99_nonexistent.png")
            assert miss_code == 404, f"Expected HTTP 404 for missing asset, got {miss_code}"


def test_procedural_2d_fallback_when_assets_missing() -> None:
    prev_env = os.environ.pop("REVERIE_AVATAR_ASSETS_DIR", None)
    try:
        with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock:
            tmp_rt = Path(tmp) / "runtime"
            cfg = ReverieConfig.from_runtime_dir(
                tmp_rt,
                port=0,
                engram_url=mock.base_url,
                avatar_assets_dir=None,
            )
            with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
                code, _, raw = _http_raw_get(daemon.base_url, "/v1/avatar/state")
                assert code == 200
                state = json.loads(raw.decode("utf-8"))
                assert state["status"] == "ok"
                assert state["mode"] == "procedural_2d"
                assert state["layered_25d_available"] is False

                miss_code, _, _ = _http_raw_get(
                    daemon.base_url, "/v1/avatar/assets/02b_head_face.png"
                )
                assert miss_code == 404, f"Expected HTTP 404 when assets missing, got {miss_code}"

                trav_code, _, _ = _http_raw_get(
                    daemon.base_url, "/v1/avatar/assets/../secret.txt"
                )
                assert trav_code == 403, f"Expected HTTP 403 for traversal when assets missing, got {trav_code}"
    finally:
        if prev_env is not None:
            os.environ["REVERIE_AVATAR_ASSETS_DIR"] = prev_env


def test_outfit_and_config_live_switching() -> None:
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock:
        tmp_rt = Path(tmp) / "runtime"
        cfg = ReverieConfig.from_runtime_dir(tmp_rt, port=0, engram_url=mock.base_url)
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            # 1. Switch outfit -> hoodie updates headdress default to False
            code1, raw1 = _http_post_json(
                f"{daemon.base_url}/v1/avatar/config", {"outfit": "hoodie"}
            )
            assert code1 == 200
            st1 = json.loads(raw1.decode("utf-8"))
            assert st1["config"]["outfit"] == "hoodie"
            assert st1["config"]["headdress"] is False

            # 2. Switch outfit, chroma background, and render mode
            code2, raw2 = _http_post_json(
                f"{daemon.base_url}/v1/avatar/config",
                {
                    "outfit": "bikini",
                    "obs_chroma_bg": "green",
                    "render_mode": "procedural_2d",
                },
            )
            assert code2 == 200
            st2 = json.loads(raw2.decode("utf-8"))
            assert st2["mode"] == "procedural_2d"
            assert st2["config"]["outfit"] == "bikini"
            assert st2["config"]["obs_chroma_bg"] == "green"

            # 3. Invalid outfit or obs_chroma_bg -> HTTP 400
            bad_outfit_code, _ = _http_post_json(
                f"{daemon.base_url}/v1/avatar/config", {"outfit": "invalid_outfit"}
            )
            assert bad_outfit_code == 400, f"Expected HTTP 400 for invalid outfit, got {bad_outfit_code}"

            bad_bg_code, _ = _http_post_json(
                f"{daemon.base_url}/v1/avatar/config", {"obs_chroma_bg": "magenta"}
            )
            assert bad_bg_code == 400, f"Expected HTTP 400 for invalid obs_chroma_bg, got {bad_bg_code}"


def test_auto_avatar_game_power_saver() -> None:
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock:
        tmp_rt = Path(tmp) / "runtime"
        cfg = ReverieConfig.from_runtime_dir(tmp_rt, port=0, engram_url=mock.base_url)
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            # Initial state: power saver off, 60 fps
            code0, _, raw0 = _http_raw_get(daemon.base_url, "/v1/avatar/state")
            assert code0 == 200
            st0 = json.loads(raw0.decode("utf-8"))
            assert st0["power_saver_active"] is False
            assert st0["power_state"]["target_fps"] == 60

            # Trigger A: focus_state == IMMERSIVE_LOCK
            daemon.probe.set_synthetic_snapshot(
                WindowSnapshot(
                    hwnd=1,
                    pid=100,
                    foreground_exe="Game.exe",
                    foreground_title="3D Game",
                    idle_sec=0.1,
                    is_fullscreen_or_busy=True,
                    captured_at=time.time(),
                )
            )
            daemon.run_sense_tick()
            code_a, _, raw_a = _http_raw_get(daemon.base_url, "/v1/avatar/state")
            assert code_a == 200
            st_a = json.loads(raw_a.decode("utf-8"))
            assert st_a["power_saver_active"] is True
            assert st_a["power_state"]["target_fps"] == 12
            assert st_a["power_state"]["physics_simplified"] is True

            # Restore normal window
            daemon.probe.set_synthetic_snapshot(
                WindowSnapshot(
                    hwnd=2,
                    pid=200,
                    foreground_exe="Notepad.exe",
                    foreground_title="notes.txt",
                    idle_sec=10.0,
                    is_fullscreen_or_busy=False,
                    captured_at=time.time(),
                )
            )
            daemon.run_sense_tick()
            code_norm, _, raw_norm = _http_raw_get(daemon.base_url, "/v1/avatar/state")
            assert code_norm == 200
            st_norm = json.loads(raw_norm.decode("utf-8"))
            assert st_norm["power_saver_active"] is False

            # Trigger B: :18080 auto_game.detected_games
            mock.auto_game_detected = ["Godot.exe"]
            code_b, _, raw_b = _http_raw_get(daemon.base_url, "/v1/avatar/state")
            assert code_b == 200
            st_b = json.loads(raw_b.decode("utf-8"))
            assert st_b["power_saver_active"] is True
            assert st_b["power_state"]["detected_games"] == ["Godot.exe"]

            mock.auto_game_detected = []
            code_clear, _, raw_clear = _http_raw_get(daemon.base_url, "/v1/avatar/state")
            assert code_clear == 200
            st_clear = json.loads(raw_clear.decode("utf-8"))
            assert st_clear["power_saver_active"] is False

            recent = daemon.event_bus.recent(20)
            avatar_events = [e for e in recent if e.get("type") == "avatar_state_change"]
            assert avatar_events, "Expected avatar_state_change event in daemon.event_bus.recent(20)"
            transitions = [bool(e.get("power_saver_active")) for e in avatar_events]
            assert transitions == [True, False, True, False], f"Unexpected transitions: {transitions}"


def test_ui_html_constraints_and_distribution_tier() -> None:
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock:
        tmp_rt = Path(tmp) / "runtime"
        cfg = ReverieConfig.from_runtime_dir(tmp_rt, port=0, engram_url=mock.base_url)
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            # 1. GET /avatar constraints
            av_code, av_hdrs, av_bytes = _http_raw_get(daemon.base_url, "/avatar")
            assert av_code == 200
            assert "text/html" in av_hdrs.get("content-type", "").lower()
            assert len(av_bytes) < 68 * 1024, f"ui_avatar.html too large: {len(av_bytes)} bytes"
            av_text = av_bytes.decode("utf-8")
            assert not re.search(r"https?://", av_text, flags=re.IGNORECASE), (
                "ui_avatar.html must not contain http:// or https://"
            )
            for token in (
                "tts_speech_chunk",
                "viseme_peaks",
                "06_mouth_",
                "source-atop",
                "gaze_target_xy",
                "power_saver_active",
            ):
                assert token in av_text, f"Missing required token in ui_avatar.html: {token!r}"

            # 2. GET /hud constraints
            hud_code, hud_hdrs, hud_bytes = _http_raw_get(daemon.base_url, "/hud")
            assert hud_code == 200
            assert "text/html" in hud_hdrs.get("content-type", "").lower()
            assert len(hud_bytes) < 62 * 1024, f"ui_hud.html too large: {len(hud_bytes)} bytes"
            hud_text = hud_bytes.decode("utf-8")
            assert not re.search(r"https?://", hud_text, flags=re.IGNORECASE), (
                "ui_hud.html must not contain http:// or https://"
            )
            assert "/avatar" in hud_text, "ui_hud.html must link to /avatar"
            assert f"v{reverie.__version__}" in hud_text, f"ui_hud.html must display v{reverie.__version__}"

            # 2b. Phase 9.1 (v0.9.1) VRM WebGL2 runtime & expanded emotion/context guards
            vrm_code, vrm_hdrs, vrm_bytes = _http_raw_get(daemon.base_url, "/v1/avatar/vrm_runtime.js")
            assert vrm_code == 200
            assert "javascript" in vrm_hdrs.get("content-type", "").lower()
            assert len(vrm_bytes) <= 36 * 1024, f"vrm_webgl_lite.js too large: {len(vrm_bytes)} bytes"
            vrm_text = vrm_bytes.decode("utf-8")
            assert not re.search(r"https?://", vrm_text, flags=re.IGNORECASE), (
                "vrm_webgl_lite.js must not contain http:// or https://"
            )
            assert f'VERSION="{reverie.__version__}"' in vrm_text
            assert "let ax=dz/ln,az=-dx/ln" in vrm_text, "WP1: A-pose arm lowering cross-product fix missing"
            assert "opts&&opts.loseContext" in vrm_text, "WP2: dispose() must not loseContext by default"
            assert "isContextLost" in vrm_text and "isContextLost" in av_text, "WP2: lost-context guard missing"
            assert (
                "this._evalConstraints();this._updateWorlds();this._evalConstraints();this._updateWorlds();"
                in vrm_text
            ), "WP3: 2-pass cascaded constraint convergence missing"
            for tok in ("overrideBlink", "overrideMouth", "overrideLookAt", "exprMeta"):
                assert tok in vrm_text, f"WP4: missing VRM 1.0 override token {tok!r}"
            for emo_key in (
                "happy",
                "relaxed",
                "surprised",
                "sad",
                "angry",
                "shy",
                "serious",
                "focused",
                "jitome",
                "teasing",
                "sparkle",
                "excited",
                "smug",
                "teary",
            ):
                assert f"{emo_key}:" in vrm_text, f"WP4: missing EMO_MAP key {emo_key!r} in vrm_webgl_lite.js"
                assert f"{emo_key}:" in av_text, f"WP4: missing EMO key {emo_key!r} in ui_avatar.html"

            # 3. ModGovernor distribution_tier default & validation
            mod_dir = cfg.managed_mods_dir / "reverie.test.meta_tier.aimod"
            meta = daemon.governor.write_reverie_meta(
                mod_dir=mod_dir,
                mod_id="reverie.test.meta_tier",
                lifecycle_tier="topic_memory",
                source_episode_ids=[1],
            )
            assert meta["distribution_tier"] == "private_local"
            disk_meta = json.loads((mod_dir / "reverie_meta.json").read_text(encoding="utf-8"))
            assert disk_meta["distribution_tier"] == "private_local"

            try:
                daemon.governor.write_reverie_meta(
                    mod_dir=mod_dir,
                    mod_id="reverie.test.meta_tier",
                    lifecycle_tier="topic_memory",
                    distribution_tier="public_unsafe",
                )
                raise AssertionError("Expected ValueError for invalid distribution_tier")
            except ValueError:
                pass


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    tests = (
        test_layered_25d_mount_and_path_jail,
        test_procedural_2d_fallback_when_assets_missing,
        test_outfit_and_config_live_switching,
        test_auto_avatar_game_power_saver,
        test_ui_html_constraints_and_distribution_tier,
    )
    for fn in tests:
        fn()
    print(f"[PASS] test_avatar_stage_and_power_saver.py ({len(tests)}/{len(tests)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
