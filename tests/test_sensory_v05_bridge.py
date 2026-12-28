"""Offline deterministic tests for v0.5.0 sensory bridge: screen_ask, ambient_screen_learn, GlossaryCurator, 3-chunk voice duplex, Barge-In, and 50 Hz SSE relay."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

from reverie.config import ReverieConfig
from reverie.senses.win32_probe import WindowSnapshot
from reverie.sensory.screen_query_bridge import parse_screen_query_intent
from reverie.server.daemon import ReverieDaemon

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mock_engram_v05 import MockEngramV05Server


def test_spatial_screen_query_and_two_slot_budget() -> None:
    intent = parse_screen_query_intent("今の画面の右下のアリスがなんて言っているか翻訳して音声で教えて")
    assert intent["is_screen_query"] is True
    assert intent["region_hint"] == "bottom-right"
    assert intent["speaker_hint"] == "アリス"
    assert intent["speak_tts"] is True
    assert intent["style_mode"] == "persona_explain"

    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        cfg = ReverieConfig.from_runtime_dir(Path(tmp) / "runtime", port=0, engram_url=mock_engram.base_url)
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            daemon.probe.set_synthetic_snapshot(
                WindowSnapshot(
                    hwnd=10, pid=20, foreground_exe="GameDemo.exe", foreground_title="Star Odyssey",
                    idle_sec=1.0, is_fullscreen_or_busy=False, captured_at=time.time(),
                )
            )
            # Register glossary term first
            daemon.glossary.upsert_term("Starlight Beacon", "星明りの灯台", scope="global")

            res = daemon.screen_bridge.ask_screen(
                question="今の画面の右下のアリスがなんて言っているか翻訳して音声で教えて",
                play_audio=False,
            )
            assert res["status"] == "ok"
            assert res["ocr_called"] is True
            assert mock_engram.tune_call_count >= 1, "2-slot LoRA budget should be normalized to <= 1.00"
            assert mock_engram.combined_lora_alpha <= 1.0
            assert "星明りの灯台" in res["speech_text"]
            assert mock_engram.tts_call_count == 1
            assert res["audio_meta"] is not None
            assert len(res["audio_meta"]["rms_envelope_50hz"]) >= 4


def test_ambient_screen_learn_and_glossary_curator_protection() -> None:
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        cfg = ReverieConfig.from_runtime_dir(Path(tmp) / "runtime", port=0, engram_url=mock_engram.base_url)
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            daemon.probe.set_synthetic_snapshot(
                WindowSnapshot(
                    hwnd=11, pid=21, foreground_exe="GameDemo.exe", foreground_title="Star Odyssey",
                    idle_sec=2.0, is_fullscreen_or_busy=False, captured_at=time.time(),
                )
            )
            # 1. User manually registers a glossary entry (NO authored_by:reverie-core)
            mock_engram.glossary["global::both::starlight beacon"] = {
                "entry_id": "global::both::starlight beacon",
                "source_term": "Starlight Beacon",
                "target_term": "星光の道標",
                "direction": "both",
                "scope": "global",
                "priority": 100,
                "notes": "user_manual",
                "updated_at": time.time(),
            }

            # 2. GlossaryCurator MUST NOT overwrite manual user entry without force_user_override
            res_skip = daemon.glossary.upsert_term("Starlight Beacon", "別の訳語", scope="global", force_user_override=False)
            assert res_skip.get("protected") is True
            assert mock_engram.glossary["global::both::starlight beacon"]["target_term"] == "星光の道標"

            # 3. Auto-register a new reverie-authored term and export .aimod
            res_ok = daemon.glossary.upsert_term("Aether Core", "エーテル核", scope="game:star_odyssey")
            assert res_ok.get("status") == "ok"
            exp = daemon.glossary.export_scope_to_aimod("game:star_odyssey")
            out_path = Path(exp["out_path"])
            assert out_path.is_dir()
            assert "reverie.glossary.game_star_odyssey" in out_path.name
            meta = json.loads((out_path / "reverie_meta.json").read_text(encoding="utf-8"))
            assert meta["authored_by"] == "reverie-core"

            # 4. ambient_screen_learn tick: skipped in metadata_only, active in ambient_screen_learn
            t_skip = daemon.screen_bridge.run_ambient_screen_digest_tick(force=True)
            assert t_skip["status"] == "skipped"
            assert t_skip["ocr_called"] is False

            daemon.policy.update({"observation_mode": "ambient_screen_learn"})
            t_run = daemon.screen_bridge.run_ambient_screen_digest_tick(force=True)
            assert t_run["status"] == "ok"
            assert t_run["ocr_called"] is True
            assert daemon.db.count_episodes() >= 1
            eps = daemon.db.get_unconsolidated_episodes()
            assert any(e["app_exe"] == "GameDemo.exe" for e in eps), (
                f"Expected real foreground_exe in screen digest episode, got: {eps}"
            )
            # Same window within interval is skipped; changed window triggers immediately
            t_same = daemon.screen_bridge.run_ambient_screen_digest_tick(force=False)
            assert t_same["status"] == "skipped"
            daemon.probe.set_synthetic_snapshot(
                WindowSnapshot(
                    hwnd=12, pid=22, foreground_exe="Code.exe", foreground_title="main.py - reverie-core",
                    idle_sec=2.0, is_fullscreen_or_busy=False, captured_at=time.time(),
                )
            )
            t_changed = daemon.screen_bridge.run_ambient_screen_digest_tick(force=False)
            assert t_changed["status"] == "ok"
            assert t_changed["ocr_called"] is True


def test_voice_duplex_three_chunks_barge_in_and_50hz_sse_relay() -> None:
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        cfg = ReverieConfig.from_runtime_dir(Path(tmp) / "runtime", port=0, engram_url=mock_engram.base_url)
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=True) as daemon:
            # Wait briefly for relay thread to subscribe to mock :18080/v1/hud/events
            deadline = time.monotonic() + 2.0
            while len(mock_engram._hud_subs) == 0 and time.monotonic() < deadline:
                time.sleep(0.05)
            assert len(mock_engram._hud_subs) >= 1, "SSE relay failed to subscribe to :18080/v1/hud/events"

            # Open an SSE client on :18090/v1/events/stream to verify lossless 50Hz lip-sync + gaze relay!
            received_events: list[dict] = []
            sse_ready = threading.Event()

            def _read_sse() -> None:
                conn = http.client.HTTPConnection("127.0.0.1", daemon.bound_port, timeout=4.0)
                conn.request("GET", "/v1/events/stream?max_events=2&timeout_sec=3.5")
                resp = conn.getresponse()
                sse_ready.set()
                data_buf: list[str] = []
                while True:
                    line = resp.readline()
                    if not line:
                        break
                    text_line = line.decode("utf-8", errors="replace").rstrip("\r\n")
                    if text_line.startswith("data:"):
                        data_buf.append(text_line[5:].strip())
                    elif text_line == "" and data_buf:
                        received_events.append(json.loads("\n".join(data_buf)))
                        data_buf.clear()
                conn.close()

            sse_thread = threading.Thread(target=_read_sse, daemon=True)
            sse_thread.start()
            assert sse_ready.wait(timeout=2.0)
            time.sleep(0.1)

            # 1. Push a rich 50 Hz lip-sync + gaze HUD event directly on :18080 -> must relay lossless to :18090!
            mock_engram.publish_hud_event(
                "tts_speech",
                {
                    "source_bbox": [1100, 760, 500, 120],
                    "gaze_target_xy": [1350, 820],
                    "region_tag": "bottom-right",
                    "speaker_label": "Alice",
                    "committed_text": "星明りの灯台が光ってるよ！",
                    "provisional_text": "",
                    "tts_commit_delta": "星明りの灯台が光ってるよ！",
                    "persona_id": "official.studio.persona_warm_partner",
                    "emotion_hint": "warm",
                    "audio_meta": {
                        "duration_ms": 220.0,
                        "voice_lang": "ja-JP",
                        "rms_envelope_50hz": [0.1, 0.55, 0.91, 0.62, 0.25],
                        "viseme_peaks": [{"t_ms": 40, "level": 0.91, "viseme": "aa"}],
                    },
                },
            )

            # 2. 3-chunk voice_step Duplex with zero duplicate tts_commit_delta
            deltas: list[str] = []
            chunks = [
                ("Hello team,", False),
                ("the Starlight Beacon is online", False),
                ("and ready for launch.", True),
            ]
            for idx, (chunk_text, is_end) in enumerate(chunks):
                step = daemon.voice_relay.voice_step(
                    session_id="sess_3chunk",
                    override_stt_text=chunk_text,
                    is_utterance_end=is_end,
                    reset=(idx == 0),
                    speak_tts=True,
                    play_audio=False,
                )
                assert step["status"] == "ok"
                if step.get("tts_commit_delta"):
                    deltas.append(step["tts_commit_delta"])
            assert len(deltas) >= 1
            assert len(deltas) == len(set(deltas)), f"Duplicate tts_commit_delta detected: {deltas}"

            # 3. Barge-In stop_tts updates presence affinity negatively
            barge = daemon.voice_relay.stop_tts(app_exe="FocusApp.exe", focus_state="MICRO_PAUSE", record_barge_in=True)
            assert barge["status"] == "ok"
            aff = daemon.db.get_presence_affinity("FocusApp.exe", "MICRO_PAUSE")
            assert aff["ignored_or_dismissed_count"] >= 1

            sse_thread.join(timeout=4.0)
            assert len(received_events) >= 1, "Expected relayed HUD events on :18090/v1/events/stream"
            relayed = next((e for e in received_events if e.get("speaker_label") == "Alice"), received_events[0])
            assert relayed["gaze_target_xy"] == [1350, 820]
            assert relayed["source_bbox"] == [1100, 760, 500, 120]
            assert relayed["audio_meta"]["rms_envelope_50hz"] == [0.1, 0.55, 0.91, 0.62, 0.25]
            assert relayed["audio_meta"]["viseme_peaks"][0]["viseme"] == "aa"

            # 4. Verify clean < 1.0s close of SSE relay
            t_close = time.monotonic()
            daemon.voice_relay.close()
            assert (time.monotonic() - t_close) < 1.0, "SSE relay close took >= 1.0s"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    test_spatial_screen_query_and_two_slot_budget()
    test_ambient_screen_learn_and_glossary_curator_protection()
    test_voice_duplex_three_chunks_barge_in_and_50hz_sse_relay()
    print("[PASS] test_sensory_v05_bridge.py (3/3)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
