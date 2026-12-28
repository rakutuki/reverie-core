"""Offline deterministic tests for PrivacyFilter, delegated temporary unlock, scrubbing, and precheck latency."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from reverie.config import ReverieConfig
from reverie.senses.privacy_filter import scrub_sensitive_text
from reverie.senses.win32_probe import WindowSnapshot
from reverie.server.daemon import ReverieDaemon

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mock_engram_v05 import MockEngramV05Server


def _post_json(url: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_default_shield_zero_ocr_and_zero_db() -> None:
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        cfg = ReverieConfig.from_runtime_dir(
            Path(tmp) / "runtime",
            port=0,
            engram_url=mock_engram.base_url,
        )
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            sensitive_cases = [
                ("1Password.exe", "1Password — Vault"),
                ("msedge.exe", "Bank Portal - [InPrivate] - Microsoft Edge"),
                ("Code.exe", ".env - secret-repo - Visual Studio Code"),
            ]
            for exe, title in sensitive_cases:
                snap = WindowSnapshot(
                    hwnd=100,
                    pid=200,
                    foreground_exe=exe,
                    foreground_title=title,
                    idle_sec=1.0,
                    is_fullscreen_or_busy=False,
                    captured_at=time.time(),
                )
                daemon.probe.set_synthetic_snapshot(snap)
                tick = daemon.run_sense_tick()
                assert tick["privacy_blocked"] is True, f"Expected shield for {exe} / {title}"
                assert tick["episode_recorded"] is False

                ask = daemon.screen_bridge.ask_screen(
                    question="今の画面を翻訳して", play_audio=False
                )
                assert ask["status"] == "blocked", f"Expected blocked screen_ask for {exe}"
                assert ask["reason"] == "privacy_shield_active"
                assert ask["ocr_called"] is False

            assert mock_engram.ocr_call_count == 0, "OCR MUST NEVER be called on shielded windows"
            assert daemon.db.count_episodes() == 0, "DB MUST record 0 episodes for shielded windows"

            # Chat & stop_tts during shielded window MUST NOT leak shielded exe into presence_affinity
            daemon.probe.set_synthetic_snapshot(
                WindowSnapshot(
                    hwnd=100,
                    pid=200,
                    foreground_exe="1Password.exe",
                    foreground_title="1Password — Vault",
                    idle_sec=1.0,
                    is_fullscreen_or_busy=False,
                    captured_at=time.time(),
                )
            )
            _post_json(f"{daemon.base_url}/v1/chat", {"text": "こんにちは", "play_audio": False})
            _post_json(f"{daemon.base_url}/v1/sensory/stop_tts", {"record_barge_in": True})
            affinities = daemon.db.list_presence_affinities()
            assert not any("1password" in a["app_exe"] for a in affinities), (
                f"Shielded exe leaked into presence_affinity: {affinities}"
            )


def test_verbal_delegated_unlock_ttl_and_revoke_and_scrub() -> None:
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        cfg = ReverieConfig.from_runtime_dir(
            Path(tmp) / "runtime",
            port=0,
            engram_url=mock_engram.base_url,
        )
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            snap = WindowSnapshot(
                hwnd=101,
                pid=201,
                foreground_exe="1Password.exe",
                foreground_title="1Password Login Vault",
                idle_sec=2.0,
                is_fullscreen_or_busy=False,
                captured_at=time.time(),
            )
            daemon.probe.set_synthetic_snapshot(snap)

            # 1. Blocked before unlock
            r0 = daemon.screen_bridge.ask_screen(question="今の画面を見て", play_audio=False)
            assert r0["status"] == "blocked"
            assert mock_engram.ocr_call_count == 0

            # 1b. Non-finite TTL (NaN / Inf) MUST be rejected to prevent immortal unlocks
            for bad_ttl in (float("nan"), float("inf"), -1.0, 0.0):
                try:
                    daemon.privacy.grant_temporary_unlock(scope="password_managers", ttl_sec=bad_ttl)
                    raise AssertionError(f"Non-finite or non-positive TTL should fail: {bad_ttl}")
                except ValueError:
                    pass

            # 2. Grant short TTL temporary unlock (0.35s)
            daemon.privacy.grant_temporary_unlock(
                scope="password_managers", ttl_sec=0.35, reason="verbal_login_help"
            )
            r1 = daemon.screen_bridge.ask_screen(question="今の画面を見て", play_audio=False)
            assert r1["status"] == "ok", f"Expected unlocked screen_ask ok, got {r1}"
            assert r1["ocr_called"] is True
            assert r1["unlocked_by_delegation"] is True
            assert mock_engram.ocr_call_count == 1

            # 3. Wait for TTL expiry -> auto re-locked!
            time.sleep(0.45)
            r2 = daemon.screen_bridge.ask_screen(question="今の画面を見て", play_audio=False)
            assert r2["status"] == "blocked"
            assert mock_engram.ocr_call_count == 1

            # 4. Verbal chat grant -> unlocked -> verbal chat revoke -> blocked
            chat_grant = _post_json(
                f"{daemon.base_url}/v1/chat",
                {"text": "パスワードマネージャーの画面を見てログインを手伝って", "play_audio": False},
            )
            assert chat_grant["route"] == "privacy_unlock"
            assert len(chat_grant["active_unlocks"]) >= 1

            r3 = _post_json(
                f"{daemon.base_url}/v1/sensory/screen_ask",
                {"question": "今の画面を見て", "play_audio": False},
            )
            assert r3["status"] == "ok"
            assert mock_engram.ocr_call_count == 2

            chat_revoke = _post_json(
                f"{daemon.base_url}/v1/chat",
                {"text": "ロックに戻して", "play_audio": False},
            )
            assert chat_revoke["route"] == "privacy_unlock"
            assert len(chat_revoke["active_unlocks"]) == 0

            r4 = _post_json(
                f"{daemon.base_url}/v1/sensory/screen_ask",
                {"question": "今の画面を見て", "play_audio": False},
            )
            assert r4["status"] == "blocked"
            assert mock_engram.ocr_call_count == 2

    # 5. Long-term scrubber safety valve works unconditionally
    raw_secret = (
        "api_key=sk-1234567890abcdef1234567890 "
        "password=SuperSecret99! "
        "host=192.168.10.55:8080 "  # synthetic-test-ip
        "local=127.0.0.1:18080 "
        r"path=C:\Users\AliceDev\projects\secret "
        "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0\n-----END PRIVATE KEY-----"
    )
    scrubbed = scrub_sensitive_text(raw_secret)
    assert "sk-1234567890" not in scrubbed
    assert "SuperSecret99!" not in scrubbed
    assert "192.168.10.55" not in scrubbed  # synthetic-test-ip
    assert "AliceDev" not in scrubbed
    assert "MIIEvQIBADANBgkqhkiG9w0" not in scrubbed
    assert "<REDACTED_SECRET>" in scrubbed
    assert "<LAN_UPSTREAM_HOST>" in scrubbed
    assert "<USER_HOME>" in scrubbed
    assert "127.0.0.1" in scrubbed  # Loopback preserved


def test_precheck_cached_fast_latency_and_off_mode() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = ReverieConfig.from_runtime_dir(Path(tmp) / "runtime", port=0)
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            snap = WindowSnapshot(
                hwnd=500,
                pid=900,
                foreground_exe="1Password.exe",
                foreground_title="1Password Vault",
                idle_sec=1.0,
                is_fullscreen_or_busy=False,
                captured_at=time.time(),
            )
            daemon.probe.set_synthetic_snapshot(snap)
            daemon.policy.update({"precheck_mode": "cached_fast"})

            # Warm up 10 calls, then time 500 calls
            for _ in range(10):
                daemon.privacy.check_probe(daemon.probe)

            n = 500
            t0 = time.perf_counter()
            for _ in range(n):
                dec = daemon.privacy.check_probe(daemon.probe)
                assert dec.blocked is True
            avg_ms = ((time.perf_counter() - t0) * 1000.0) / n
            assert avg_ms < 0.1, f"cached_fast precheck too slow: {avg_ms:.4f} ms"

            # Switch to "off" mode -> bypasses immediately
            daemon.policy.update({"precheck_mode": "off"})
            dec_off = daemon.privacy.check_probe(daemon.probe)
            assert dec_off.blocked is False
            assert dec_off.precheck_mode == "off"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    test_default_shield_zero_ocr_and_zero_db()
    test_verbal_delegated_unlock_ttl_and_revoke_and_scrub()
    test_precheck_cached_fast_latency_and_off_mode()
    print("[PASS] test_privacy_and_policy.py (3/3)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
