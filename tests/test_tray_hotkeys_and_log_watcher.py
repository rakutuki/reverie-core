"""Offline deterministic tests for Win32 tray supervisor, offscreen GUI handle leaks, and BuildLogWatcher + Dual-Brain closed loop."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
_TESTS_DIR = _REPO_ROOT / "tests"
for _p in (str(_SRC_DIR), str(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _mock_engram_v05 import MockEngramV05Server  # noqa: E402
from reverie.config import ReverieConfig  # noqa: E402
from reverie.senses.win32_probe import WindowSnapshot  # noqa: E402
from reverie.server.daemon import ReverieDaemon  # noqa: E402
from reverie.tray.win32_tray import (  # noqa: E402
    MENU_COMMANDS,
    Win32TraySupervisor,
    get_current_process_gui_handles,
)


def _req(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    hdrs = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, json.loads(raw)


def _synthetic_snapshot(exe: str = "Code.exe", title: str = "main.py - demo-project") -> WindowSnapshot:
    return WindowSnapshot(
        hwnd=101,
        pid=202,
        foreground_exe=exe,
        foreground_title=title,
        idle_sec=2.0,
        is_fullscreen_or_busy=False,
        captured_at=time.time(),
    )


def _wait_until(predicate: Any, timeout_sec: float = 5.0, poll_sec: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(poll_sec)
    return bool(predicate())


def test_tray_headless_menu_commands_and_hotkey_conflict() -> None:
    """Verify headless dry-run tray menu spec, hotkey conflict skip, command dispatch, and clean stop."""
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        cfg = ReverieConfig.from_runtime_dir(
            Path(tmp) / "runtime",
            port=0,
            engram_url=mock_engram.base_url,
        )
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            daemon.probe.set_synthetic_snapshot(_synthetic_snapshot())
            opened_urls: list[str] = []
            exit_calls: list[bool] = []
            tray = Win32TraySupervisor(
                daemon,
                headless_dry_run=True,
                simulated_hotkey_conflicts={"screen_ask"},
                open_url_cb=opened_urls.append,
                on_exit_cb=lambda: exit_calls.append(True),
                play_audio_default=False,
            )
            daemon.attach_tray_supervisor(tray)
            start_status = tray.start()
            try:
                assert start_status["running"] is True
                assert start_status["mode"] == "headless_dry_run"

                # Verify menu specification contains all 10 defined menu items.
                menu_spec = tray.build_menu_spec()
                menu_items = [entry for entry in menu_spec if entry.get("type") == "item"]
                assert len(menu_items) == 10, f"Expected 10 menu items, got {len(menu_items)}"
                assert [e["key"] for e in menu_items] == [k for _, k, _ in MENU_COMMANDS]

                # Verify hotkey conflict handling without crash.
                st = tray.get_status()
                skipped_names = {entry["name"] for entry in st["skipped_hotkeys"]}
                assert "screen_ask" in skipped_names, f"Expected screen_ask skipped: {st['skipped_hotkeys']}"
                for hk in ("quick_chat", "barge_in", "open_avatar"):
                    assert hk in st["registered_hotkeys"], f"Expected {hk} registered: {st['registered_hotkeys']}"

                # open_hud & open_avatar
                res_hud = tray.dispatch_command("open_hud")
                assert res_hud["ok"] is True
                res_avatar = tray.dispatch_command("open_avatar")
                assert res_avatar["ok"] is True
                assert opened_urls == [f"{daemon.base_url}/hud", f"{daemon.base_url}/avatar"]

                # Presence mode commands + menu check state + policy_change events
                for cmd_key, expected_mode in (
                    ("presence_silent", "strict_silence"),
                    ("presence_companion", "companion_chat"),
                    ("presence_adaptive", "adaptive_learned"),
                ):
                    res_p = tray.dispatch_command(cmd_key)
                    assert res_p["ok"] is True, f"{cmd_key} failed: {res_p}"
                    assert res_p["presence_mode"] == expected_mode
                    assert daemon.policy.presence_mode == expected_mode
                    checked_keys = [
                        e["key"] for e in tray.build_menu_spec() if e.get("type") == "item" and e.get("checked")
                    ]
                    assert checked_keys == [cmd_key], f"Expected checked [{cmd_key}], got {checked_keys}"

                recent_events = daemon.event_bus.recent(limit=50)
                policy_modes_seen = [
                    ev.get("presence_mode")
                    for ev in recent_events
                    if ev.get("event_type") == "policy_change" and ev.get("source") == "tray"
                ]
                assert policy_modes_seen == ["strict_silence", "companion_chat", "adaptive_learned"], (
                    f"Unexpected policy_change events: {policy_modes_seen}"
                )

                # barge_in command
                res_barge = tray.dispatch_command("barge_in")
                assert res_barge["ok"] is True, f"barge_in failed: {res_barge}"
                assert daemon.voice_relay.is_speaking_active() is False

                # revoke_unlocks command
                daemon.privacy.grant_temporary_unlock("password_managers", ttl_sec=120.0, reason="unit_test")
                assert daemon.privacy.active_unlocks(), "Expected an active temporary unlock before revoke"
                res_revoke = tray.dispatch_command("revoke_unlocks")
                assert res_revoke["ok"] is True, f"revoke_unlocks failed: {res_revoke}"
                assert daemon.privacy.active_unlocks() == [], "Expected all temporary unlocks revoked"
                assert any(
                    ev.get("event_type") == "privacy_unlock_change"
                    and ev.get("action") == "revoke_all"
                    and ev.get("source") == "tray"
                    for ev in daemon.event_bus.recent(limit=50)
                ), "Expected privacy_unlock_change revoke_all event"

                # sleep_consolidate command
                daemon.db.record_or_extend_episode(
                    app_exe="Code.exe",
                    window_title="main.py - demo-project",
                    active_project="demo-project",
                    focus_state="MICRO_PAUSE",
                    delta_sec=60.0,
                    summary="Tray sleep consolidation smoke test",
                )
                res_sleep = tray.dispatch_command("sleep_consolidate")
                assert res_sleep["ok"] is True, f"sleep_consolidate failed: {res_sleep}"
                assert isinstance(res_sleep.get("result"), dict)
                assert res_sleep["result"].get("status") == "ok"

                # Hotkey dispatch: quick_chat, open_avatar, barge_in
                urls_before_hk = len(opened_urls)
                hk_chat = tray.dispatch_hotkey("quick_chat")
                assert hk_chat["ok"] is True and hk_chat["hotkey"] == "quick_chat"
                hk_avatar = tray.dispatch_hotkey("open_avatar")
                assert hk_avatar["ok"] is True and hk_avatar["hotkey"] == "open_avatar"
                hk_barge = tray.dispatch_hotkey("barge_in")
                assert hk_barge["ok"] is True and hk_barge["hotkey"] == "barge_in"
                assert opened_urls[urls_before_hk:] == [
                    f"{daemon.base_url}/hud",
                    f"{daemon.base_url}/avatar",
                ]
                assert any(
                    ev.get("event_type") == "tray_quick_chat" and ev.get("source") == "hotkey"
                    for ev in daemon.event_bus.recent(limit=50)
                ), "Expected tray_quick_chat hotkey event"

                # Daemon status exposes attached tray hotkey state
                daemon_st = daemon.get_avatar_state()
                assert daemon_st["hotkeys"]["enabled"] is True
                assert "quick_chat" in daemon_st["hotkeys"]["registered_hotkeys"]

                # exit command + idempotent stop
                res_exit = tray.dispatch_command("exit")
                assert res_exit["ok"] is True
                assert exit_calls == [True]
            finally:
                tray.stop()

            end_status = tray.get_status()
            assert end_status["running"] is False
            assert end_status["exit_requested"] is True
            assert end_status["thread_alive"] is False


def test_win32_offscreen_window_zero_handle_leak() -> None:
    """Verify offscreen Win32 tray window creates no visible icon and leaks zero GDI/USER handles."""
    if sys.platform != "win32":
        return

    with tempfile.TemporaryDirectory() as tmp:
        cfg = ReverieConfig.from_runtime_dir(
            Path(tmp) / "runtime",
            port=0,
            engram_url="http://127.0.0.1:19999",
        )
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            # Warm-up cycle to settle one-time DLL and thread initialization.
            warmup = Win32TraySupervisor(daemon, offscreen_window_only=True, play_audio_default=False)
            warm_st = warmup.start()
            try:
                assert warm_st["ok"] is True, f"Warm-up offscreen tray failed: {warm_st}"
                assert warm_st["icon_added"] is False
                assert warm_st["menu_probe_ok"] is True
                time.sleep(0.05)
            finally:
                warmup.stop()
            assert warmup.get_status()["thread_alive"] is False
            time.sleep(0.05)

            gdi0, user0 = get_current_process_gui_handles()

            for cycle in range(2):
                tray = Win32TraySupervisor(daemon, offscreen_window_only=True, play_audio_default=False)
                st = tray.start()
                try:
                    assert st["ok"] is True, f"Cycle {cycle} failed to start: {st}"
                    assert st["hwnd"] is not None
                    assert st["icon_created"] is True
                    assert st["icon_added"] is False, "offscreen_window_only must never add a visible tray icon"
                    assert st["menu_probe_ok"] is True
                    assert st["registered_hotkeys"] == []
                    time.sleep(0.05)
                finally:
                    tray.stop()
                after = tray.get_status()
                assert after["running"] is False
                assert after["thread_alive"] is False
                assert after["hwnd"] is None
                assert after["icon_created"] is False
                assert after["last_error"] is None

            time.sleep(0.05)
            gdi1, user1 = get_current_process_gui_handles()
            assert gdi1 - gdi0 <= 0, f"GDI handle leak detected: {gdi0} -> {gdi1}"
            assert user1 - user0 <= 0, f"USER handle leak detected: {user0} -> {user1}"

            lingering = [
                t.name for t in threading.enumerate() if t.name == "reverie-tray-win32" and t.is_alive()
            ]
            assert not lingering, f"Lingering tray thread(s) detected: {lingering}"


def test_build_log_watcher_path_jail_and_dual_brain_closed_loop() -> None:
    """Verify Path Jail rejections, secret scrubbing, error proposal, and Dual-Brain approve closed loop."""
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        tmp_rt = Path(tmp) / "runtime"
        tmp_ws = Path(tmp) / "workspace"
        tmp_ws.mkdir(parents=True, exist_ok=True)

        outside_log = Path(tmp) / "outside.log"
        outside_log.write_text("outside ok\n", encoding="utf-8")
        env_file = tmp_ws / ".env"
        env_file.write_text("DUMMY=value\n", encoding="utf-8")
        py_file = tmp_ws / "secret_script.py"
        py_file.write_text("print('nope')\n", encoding="utf-8")
        cred_file = tmp_ws / "credentials.txt"
        cred_file.write_text("placeholder\n", encoding="utf-8")

        cfg = ReverieConfig.from_runtime_dir(
            tmp_rt,
            port=0,
            engram_url=mock_engram.base_url,
            workspace_roots=[tmp_ws],
        )
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            daemon.probe.set_synthetic_snapshot(_synthetic_snapshot(title="build.log - workspace"))
            daemon.policy.update({"presence_mode": "companion_chat"})

            # 1. Path Jail security rejections -> HTTP 403
            for bad_path in (outside_log, env_file, py_file, cred_file):
                code, body = _req(
                    f"{daemon.base_url}/v1/senses/watch_log",
                    method="POST",
                    payload={"path": str(bad_path)},
                )
                assert code == 403, f"Expected 403 for {bad_path.name}, got {code}: {body}"

            # 2. Valid log registration and clean initial scan
            log_file = tmp_ws / "build.log"
            log_file.write_text("Compiling project...\nAll checks passed.\n", encoding="utf-8")

            code_reg, reg_body = _req(
                f"{daemon.base_url}/v1/senses/watch_log",
                method="POST",
                payload={"path": str(log_file)},
            )
            assert code_reg == 200, f"Expected 200 registering build.log, got {code_reg}: {reg_body}"
            assert reg_body["status"] == "ok"

            code_list, list_body = _req(f"{daemon.base_url}/v1/senses/watched_logs")
            assert code_list == 200
            assert any(item["log_name"] == "build.log" for item in list_body["watched_logs"]), (
                f"build.log missing from watched_logs: {list_body}"
            )

            tick_clean = daemon.run_sense_tick()
            assert tick_clean["log_errors"] == [], f"Expected 0 log_errors, got {tick_clean['log_errors']}"

            # 3. Append Traceback + C# CS0103 + fake secret and verify scrubbing + proposal
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write(
                    "Starting incremental build\n"
                    "Traceback (most recent call last):\n"
                    "  File \"app.py\", line 12, in <module>\n"
                    "src/Player.cs(42,10): error CS0103: The name 'foo' does not exist\n"
                    "api_key=sk-testsecret9876543210\n"
                )

            tick_err = daemon.run_sense_tick()
            errors = tick_err["log_errors"]
            assert len(errors) >= 1, f"Expected >= 1 log_errors, got {tick_err}"
            patterns = {err["pattern"] for err in errors}
            assert "python_traceback" in patterns, f"Expected python_traceback in {patterns}"
            assert "csharp_error" in patterns, f"Expected csharp_error in {patterns}"
            for err in errors:
                snippet = str(err.get("snippet") or "")
                assert "sk-testsecret" not in snippet, f"Secret leaked in snippet: {snippet!r}"
                assert "<REDACTED_SECRET>" in snippet, f"Expected redacted marker in snippet: {snippet!r}"

            actions = tick_err["log_error_actions"]
            assert len(actions) >= 1, f"Expected proposed log_error_actions, got {tick_err}"
            act = actions[0]
            assert act["action_kind"] == "enqueue_background_task"
            assert "sk-testsecret" not in json.dumps(act, ensure_ascii=False)
            assert tick_err["log_error_proposal"] is not None, "Expected log_error_proposal emitted"

            # 4. Approve proposed action and wait for background job completion
            code_app, app_body = _req(
                f"{daemon.base_url}/v1/actions/approve",
                method="POST",
                payload={
                    "action_id": act["action_id"],
                    "approval_token": act["approval_token"],
                },
            )
            assert code_app == 200, f"Expected 200 approving action, got {code_app}: {app_body}"
            assert app_body["status"] == "executed"
            job_id = str((app_body.get("rollback") or {}).get("job_id") or "")
            assert job_id, f"Expected job_id in rollback: {app_body}"

            def _job_ready() -> bool:
                for job in daemon.dual_brain.list_jobs(limit=20):
                    if job.get("job_id") == job_id:
                        return job.get("state") in ("waiting_callback", "completed")
                return False

            assert _wait_until(_job_ready, timeout_sec=5.0), (
                f"Background job {job_id} did not reach waiting_callback/completed in time: "
                f"{daemon.dual_brain.list_jobs(limit=20)}"
            )


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    tests = [
        test_tray_headless_menu_commands_and_hotkey_conflict,
        test_win32_offscreen_window_zero_handle_leak,
        test_build_log_watcher_path_jail_and_dual_brain_closed_loop,
    ]
    for fn in tests:
        fn()
    print(f"[PASS] test_tray_hotkeys_and_log_watcher.py ({len(tests)}/{len(tests)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
