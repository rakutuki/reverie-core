"""Offline deterministic tests for AdaptivePresenceEngine, strict_silence vs companion_chat, affinity learning, and stuck-pause advice."""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

from reverie.agency.focus_fsm import DEEP_FLOW, IMMERSIVE_LOCK, MICRO_PAUSE
from reverie.config import ReverieConfig
from reverie.senses.win32_probe import WindowSnapshot
from reverie.server.daemon import ReverieDaemon


class _DemoAssistPlugin:
    allowed_apps = ("code.exe",)

    def __init__(self) -> None:
        self.calls = 0

    def on_input_rhythm(self, snapshot: WindowSnapshot, metrics: dict) -> dict | None:
        self.calls += 1
        return {"hint": "rhythm_observed", "exe": snapshot.foreground_exe}


def test_strict_silence_vs_companion_chat_dynamic_switch() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = ReverieConfig.from_runtime_dir(Path(tmp) / "runtime", port=0)
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            game_snap = WindowSnapshot(
                hwnd=777,
                pid=888,
                foreground_exe="Godot_v4.exe",
                foreground_title="Muvluv-Beyond_the_Dust — 3D Combat",
                idle_sec=0.5,
                is_fullscreen_or_busy=True,
                captured_at=time.time(),
            )
            state = daemon.fsm.evaluate(game_snap, privacy_blocked=False)
            assert state == IMMERSIVE_LOCK

            # 1. strict_silence -> 0 proactive fires in IMMERSIVE_LOCK and DEEP_FLOW
            daemon.policy.update({"presence_mode": "strict_silence"})
            cand_game = daemon.presence.build_casual_checkin("Godot_v4.exe", IMMERSIVE_LOCK, "Muvluv-Beyond_the_Dust")
            ok_silent, meta_silent = daemon.presence.can_emit_proactive(cand_game, bypass_cooldown=True)
            assert ok_silent is False
            assert "strict_silence" in meta_silent["reason"]

            cand_flow = daemon.presence.build_stuck_advice("Code.exe", DEEP_FLOW, "reverie-core")
            ok_flow, _ = daemon.presence.can_emit_proactive(cand_flow, bypass_cooldown=True)
            assert ok_flow is False

            # 2. Switch dynamically to companion_chat -> game chat & casual check-in allowed!
            daemon.policy.update({"presence_mode": "companion_chat"})
            assert daemon.presence.can_accept_user_chat(IMMERSIVE_LOCK, privacy_blocked=False) is True
            ok_chat, _ = daemon.presence.can_emit_proactive(cand_game, bypass_cooldown=True)
            assert ok_chat is True
            assert "今何やってるの" in cand_game.speech_text


def test_adaptive_learned_affinity_and_barge_in_suppression() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = ReverieConfig.from_runtime_dir(Path(tmp) / "runtime", port=0)
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            daemon.policy.update({"presence_mode": "adaptive_learned"})

            # Initial affinity for a new 3D game in IMMERSIVE_LOCK is neutral (0.50) -> check-in withheld
            cand = daemon.presence.build_casual_checkin("StarGame.exe", IMMERSIVE_LOCK, "star_game")
            ok0, meta0 = daemon.presence.can_emit_proactive(cand, bypass_cooldown=True)
            assert ok0 is False, f"Neutral affinity should hold back in IMMERSIVE_LOCK: {meta0}"

            # User repeatedly engages in conversation during StarGame.exe -> affinity rises >= 0.60
            for _ in range(4):
                daemon.presence.record_engagement(
                    app_exe="StarGame.exe",
                    focus_state=IMMERSIVE_LOCK,
                    category="casual_checkin",
                    engaged=True,
                    outcome="accept",
                )
            aff_high = daemon.db.get_presence_affinity("StarGame.exe", IMMERSIVE_LOCK)
            assert aff_high["affinity_score"] >= 0.65, f"Expected high affinity, got {aff_high}"

            ok1, meta1 = daemon.presence.can_emit_proactive(cand, bypass_cooldown=True)
            assert ok1 is True, f"High affinity should allow companion check-in: {meta1}"

            # On a serious focus app, repeated Dismiss + Barge-In drives affinity down -> auto-silenced!
            for _ in range(4):
                daemon.presence.record_engagement(
                    app_exe="SeriousIDE.exe",
                    focus_state=MICRO_PAUSE,
                    category="casual_checkin",
                    engaged=False,
                    outcome="barge_in",
                )
            aff_low = daemon.db.get_presence_affinity("SeriousIDE.exe", MICRO_PAUSE)
            assert aff_low["affinity_score"] <= 0.25, f"Expected low affinity after dismissals, got {aff_low}"

            cand_serious = daemon.presence.build_casual_checkin("SeriousIDE.exe", MICRO_PAUSE)
            ok2, _ = daemon.presence.can_emit_proactive(cand_serious, bypass_cooldown=True)
            assert ok2 is False


def test_stuck_pause_advice_and_input_assist_plugin_hook() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = ReverieConfig.from_runtime_dir(Path(tmp) / "runtime", port=0)
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            daemon.policy.update({"presence_mode": "adaptive_learned"})
            plugin = _DemoAssistPlugin()
            daemon.probe.habit_tracker.register_plugin(plugin)

            # In metadata_only mode, plugin MUST NOT be invoked
            s_meta = WindowSnapshot(
                hwnd=1, pid=2, foreground_exe="Code.exe", foreground_title="app.py - reverie-core - Visual Studio Code",
                idle_sec=0.3, is_fullscreen_or_busy=False, captured_at=time.time(),
            )
            daemon.probe.habit_tracker.update(s_meta, "metadata_only")
            assert plugin.calls == 0

            # Switch to input_habit_and_assist: simulate rapid typing burst then sudden stop (Stuck Pause)
            daemon.policy.update({"observation_mode": "input_habit_and_assist"})
            base_t = time.time()
            for idx in range(4):
                s_active = WindowSnapshot(
                    hwnd=1, pid=2, foreground_exe="Code.exe", foreground_title="app.py - reverie-core - Visual Studio Code",
                    idle_sec=0.2, is_fullscreen_or_busy=False, captured_at=base_t + idx * 1.0,
                )
                daemon.probe.habit_tracker.update(s_active, "input_habit_and_assist")
            assert plugin.calls >= 1

            # Sudden pause (idle_sec jumps to 6.5s on same window) -> stuck_pause_detected!
            s_pause = WindowSnapshot(
                hwnd=1, pid=2, foreground_exe="Code.exe", foreground_title="app.py - reverie-core - Visual Studio Code",
                idle_sec=6.5, is_fullscreen_or_busy=False, captured_at=base_t + 7.0,
            )
            vel, stuck, _ = daemon.probe.habit_tracker.update(s_pause, "input_habit_and_assist")
            assert stuck is True, f"Expected stuck_pause_detected=True (vel={vel})"

            cand_stuck = daemon.presence.build_stuck_advice(
                app_exe="Code.exe",
                focus_state=MICRO_PAUSE,
                active_project="reverie-core",
                context_hint="TypeError in daemon.py",
            )
            ok_stuck, meta_stuck = daemon.presence.maybe_emit_proposal(cand_stuck, bypass_cooldown=True)
            assert ok_stuck is True, f"Stuck pause advice should be allowed in adaptive_learned: {meta_stuck}"
            assert len(daemon.presence.list_pending()) == 1


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    test_strict_silence_vs_companion_chat_dynamic_switch()
    test_adaptive_learned_affinity_and_barge_in_suppression()
    test_stuck_pause_advice_and_input_assist_plugin_hook()
    print("[PASS] test_adaptive_presence_and_habits.py (3/3)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
