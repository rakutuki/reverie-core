"""Offline deterministic E2E tests for :18090 daemon security, live policy API, pre-warming, sleep consolidation, offline degradation, and HUD constraints."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from reverie.config import ReverieConfig
from reverie.senses.win32_probe import WindowSnapshot
from reverie.server.daemon import ReverieDaemon

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mock_engram_v05 import MockEngramV05Server


def _req(url: str, method: str = "GET", payload: dict | None = None, headers: dict | None = None) -> tuple[int, bytes]:
    hdrs = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_loopback_403_port8080_guard_and_hud_zero_cdn() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        # 1. Port 8080 MUST be forbidden for local bind
        try:
            cfg8080 = ReverieConfig.from_runtime_dir(Path(tmp) / "rt8080", port=8080)
            ReverieDaemon(cfg8080, enable_background_loop=False, enable_sse_relay=False)
            raise AssertionError("Binding port 8080 should raise ValueError")
        except ValueError:
            pass

        cfg = ReverieConfig.from_runtime_dir(Path(tmp) / "runtime", port=0, engram_url="http://127.0.0.1:19999")
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            # 2. Non-loopback X-Forwarded-For -> HTTP 403 on GET and POST
            code_g, body_g = _req(f"{daemon.base_url}/v1/status", headers={"X-Forwarded-For": "203.0.113.42"})
            assert code_g == 403
            assert json.loads(body_g.decode("utf-8"))["error"] == "forbidden_non_loopback"

            code_p, _ = _req(
                f"{daemon.base_url}/v1/policy",
                method="POST",
                payload={"presence_mode": "companion_chat"},
                headers={"X-Forwarded-For": "198.51.100.7"},
            )
            assert code_p == 403

            # 3. HUD HTML constraints: < 62 KB, zero http(s):// literals, zero CDN
            code_h, html_bytes = _req(f"{daemon.base_url}/hud")
            assert code_h == 200
            assert len(html_bytes) < 62 * 1024
            html_text = html_bytes.decode("utf-8")
            assert not re.search(r"https?://", html_text, flags=re.IGNORECASE), "ui_hud.html must have zero http(s):// literals"
            assert "Presence Mode" in html_text
            assert "rms_envelope_50hz" in html_text

            # 4. Graceful offline degradation when :18080 is unreachable
            code_st, st_bytes = _req(f"{daemon.base_url}/v1/status")
            assert code_st == 200
            st = json.loads(st_bytes.decode("utf-8"))
            assert st["status"] == "ok"
            assert st["engram_online"] is False

            code_c, chat_bytes = _req(
                f"{daemon.base_url}/v1/chat",
                method="POST",
                payload={"text": "今どうしてる？", "play_audio": False},
            )
            assert code_c == 200
            chat_obj = json.loads(chat_bytes.decode("utf-8"))
            assert chat_obj["status"] == "ok"
            assert chat_obj["reply"]

            # 5. Offline glossary degradation preserves local cache & reports offline_degraded
            g_off = daemon.glossary.upsert_term("OfflineTerm", "オフライン用語", scope="global")
            assert g_off["status"] == "offline_degraded"
            g_list = daemon.glossary.list_terms(scope="global")
            assert g_list["status"] == "offline_degraded"
            assert any(e["source_term"] == "OfflineTerm" for e in g_list["entries"])


def test_live_policy_prewarm_and_sleep_consolidation_e2e() -> None:
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        ws_root = Path(tmp) / "workspace"
        (ws_root / "reverie-core").mkdir(parents=True)
        cfg = ReverieConfig.from_runtime_dir(
            Path(tmp) / "runtime",
            port=0,
            engram_url=mock_engram.base_url,
            workspace_roots=[ws_root],
        )
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            # 1. Live policy switch via REST (including explicit persist=False flag)
            code_np, _ = _req(
                f"{daemon.base_url}/v1/policy",
                method="POST",
                payload={"presence_mode": "strict_silence", "persist": False},
            )
            assert code_np == 200

            code, raw = _req(
                f"{daemon.base_url}/v1/policy",
                method="POST",
                payload={"presence_mode": "companion_chat", "observation_mode": "ambient_screen_learn", "precheck_mode": "cached_fast"},
            )
            assert code == 200
            pol = json.loads(raw.decode("utf-8"))["policy"]
            assert pol["presence_mode"] == "companion_chat"
            assert pol["observation_mode"] == "ambient_screen_learn"

            # 2. Record episodes containing a secret that MUST be scrubbed before .aimod sleep compile
            daemon.db.record_or_extend_episode(
                app_exe="Code.exe",
                window_title="daemon.py - reverie-core - Visual Studio Code",
                active_project="reverie-core",
                focus_state="MICRO_PAUSE",
                delta_sec=120.0,
                summary="Implemented SSE bus; leaked token api_key=sk-SECRET999999999 and 192.168.50.10",  # synthetic-test-ip
            )
            daemon.glossary.upsert_term("Quantum Anchor", "量子アンカー", scope="project:reverie_core")

            # 3. Trigger Sleep Consolidation via HTTP
            code_sl, raw_sl = _req(f"{daemon.base_url}/v1/sleep/trigger", method="POST", payload={})
            assert code_sl == 200
            sl = json.loads(raw_sl.decode("utf-8"))
            assert sl["status"] == "ok"
            assert mock_engram.compile_call_count >= 1

            # Verify created topic & glossary .aimod in managed_mods/ and ZERO secret leakage
            managed = daemon.governor.list_managed_mods()
            mod_ids = [m["mod_id"] for m in managed]
            assert any("reverie.topic.reverie_core" in mid for mid in mod_ids), f"Missing topic mod: {mod_ids}"
            assert any("reverie.glossary.project_reverie_core" in mid for mid in mod_ids), f"Missing glossary mod: {mod_ids}"

            for aimod_file in cfg.managed_mods_dir.rglob("*"):
                if aimod_file.is_file():
                    txt = aimod_file.read_text(encoding="utf-8", errors="replace")
                    assert "sk-SECRET999999999" not in txt, f"Secret leaked into {aimod_file}!"
                    assert "192.168.50.10" not in txt, f"Private LAN IP leaked into {aimod_file}!"  # synthetic-test-ip

            # 4. Context Pre-Warming mounts the compiled project .aimod on workspace switch!
            daemon.probe.set_synthetic_snapshot(
                WindowSnapshot(
                    hwnd=20, pid=30, foreground_exe="Code.exe",
                    foreground_title="cli.py - reverie-core - Visual Studio Code",
                    idle_sec=3.0, is_fullscreen_or_busy=False, captured_at=time.time(),
                )
            )
            tick = daemon.run_sense_tick()
            assert tick["active_project"] == "reverie-core"
            assert "reverie.topic.reverie_core" in mock_engram.mounted_mods


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    test_loopback_403_port8080_guard_and_hud_zero_cdn()
    test_live_policy_prewarm_and_sleep_consolidation_e2e()
    print("[PASS] test_daemon_and_sleep_e2e.py (2/2)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
