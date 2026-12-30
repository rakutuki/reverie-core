"""CLI entry point for reverie-core (`reverie`)."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from reverie.config import DEFAULT_ENGRAM_URL, DEFAULT_HOST, DEFAULT_PORT, ReverieConfig
from reverie.gui import launch_avatar_window, spawn_native_gui
from reverie.server.daemon import ReverieDaemon
from reverie.tray.win32_tray import Win32TraySupervisor


def _http_json(
    base_url: str,
    path: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    url = base_url.rstrip("/") + path
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"error": f"http_{exc.code}", "message": raw}
        return {"status": "error", "http_status": exc.code, **body}
    except Exception as exc:
        return {"status": "error", "error": "connection_failed", "message": str(exc)}


def _cmd_serve(args: argparse.Namespace) -> int:
    runtime_dir = Path(args.runtime_dir) if args.runtime_dir else Path.cwd() / "runtime"
    cfg = ReverieConfig.from_runtime_dir(
        runtime_dir,
        host=args.host,
        port=args.port,
        engram_url=args.engram_url,
        avatar_assets_dir=args.avatar_assets_dir or None,
        enable_c_drive_floor_by_default=True,
    )
    daemon = ReverieDaemon(
        cfg,
        enable_background_loop=not args.no_background_loop,
        enable_sse_relay=not args.no_sse_relay,
    )
    host, bound_port = daemon.start()
    print(f"[reverie-core] Listening on http://{host}:{bound_port} (engram={cfg.engram_url})", flush=True)
    if args.open_hud:
        try:
            webbrowser.open(f"http://{host}:{bound_port}/hud")
        except Exception:
            pass
    if getattr(args, "open_avatar", False):
        try:
            launch_avatar_window(f"http://{host}:{bound_port}/avatar")
        except Exception:
            pass

    stop_requested = False

    def _sig_handler(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _sig_handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _sig_handler)

    try:
        while not stop_requested:
            time.sleep(0.25)
    except KeyboardInterrupt:
        pass
    finally:
        daemon.stop()
        print("[reverie-core] Stopped cleanly.", flush=True)
    return 0


def _cmd_tray(args: argparse.Namespace) -> int:
    runtime_dir = Path(args.runtime_dir) if args.runtime_dir else Path.cwd() / "runtime"
    cfg = ReverieConfig.from_runtime_dir(
        runtime_dir,
        host=args.host,
        port=args.port,
        engram_url=args.engram_url,
        avatar_assets_dir=args.avatar_assets_dir or None,
        enable_c_drive_floor_by_default=True,
    )
    daemon = ReverieDaemon(
        cfg,
        enable_background_loop=not args.no_background_loop,
        enable_sse_relay=not args.no_sse_relay,
    )
    host, bound_port = daemon.start()
    tray: Win32TraySupervisor | None = None
    stop_event = False

    def _request_exit() -> None:
        nonlocal stop_event
        stop_event = True

    try:
        tray = Win32TraySupervisor(
            daemon,
            enable_hotkeys=not args.no_hotkeys,
            headless_dry_run=bool(getattr(args, "headless_dry_run", False)),
            on_exit_cb=_request_exit,
            play_audio_default=bool(getattr(args, "play_audio", False)),
            enable_native_gui_menu=True,
        )
        daemon.attach_tray_supervisor(tray)
        start_status = tray.start()
        if start_status.get("ok") is False:
            print(
                f"[reverie-core] Tray initialization failed: {start_status.get('last_error')}",
                file=sys.stderr,
                flush=True,
            )
            return 1

        # Auto-restore desktop mascot overlay if it was enabled before last exit (non-dry-run only)
        if not bool(getattr(args, "headless_dry_run", False)):
            try:
                ov_cfg = (daemon.get_overlay_status().get("config") or {})
                if bool(ov_cfg.get("enabled", False)):
                    daemon.handle_overlay_action("open", spawn_process=True)
            except Exception:
                pass

        minimized = bool(getattr(args, "minimized", False))
        if not minimized:
            if getattr(args, "open_gui", False):
                try:
                    spawn_native_gui(host=host, port=bound_port, runtime_dir=cfg.runtime_dir)
                except Exception:
                    pass
            if args.open_hud:
                try:
                    webbrowser.open(f"http://{host}:{bound_port}/hud")
                except Exception:
                    pass
            if args.open_avatar:
                try:
                    launch_avatar_window(f"http://{host}:{bound_port}/avatar")
                except Exception:
                    pass

        def _sig_handler(_signum: int, _frame: Any) -> None:
            _request_exit()
            if tray is not None:
                tray.stop(timeout_sec=0.8)

        signal.signal(signal.SIGINT, _sig_handler)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _sig_handler)

        while not stop_event:
            if tray.wait(timeout=0.25):
                break
    except KeyboardInterrupt:
        pass
    finally:
        if tray is not None:
            tray.stop(timeout_sec=0.8)
        daemon.stop()
    return 0


def _cmd_gui(args: argparse.Namespace) -> int:
    from reverie.gui.native_gui import main as gui_main

    gui_argv: list[str] = [
        "--host",
        str(args.host),
        "--port",
        str(args.port),
        "--lang",
        str(args.lang),
    ]
    if args.runtime_dir:
        gui_argv.extend(["--runtime-dir", str(args.runtime_dir)])
    if args.ensure_tray:
        gui_argv.append("--ensure-tray")
    if args.withdraw:
        gui_argv.append("--withdraw")
    if args.headless_self_check:
        gui_argv.append("--headless-self-check")
    return int(gui_main(gui_argv))


def _cmd_status(args: argparse.Namespace) -> int:
    res = _http_json(args.url, "/v1/status")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") == "ok" else 1


def _cmd_policy(args: argparse.Namespace) -> int:
    if args.revoke_unlock:
        res = _http_json(
            args.url,
            "/v1/policy/privacy_unlock",
            method="POST",
            payload={"action": "revoke", "scope": args.unlock_scope},
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "ok" else 1

    if args.unlock_scope:
        res = _http_json(
            args.url,
            "/v1/policy/privacy_unlock",
            method="POST",
            payload={
                "action": "grant",
                "scope": args.unlock_scope,
                "ttl_sec": args.ttl,
                "reason": "cli_delegated_unlock",
            },
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("status") == "ok" else 1

    patch: dict[str, Any] = {}
    if args.presence_mode:
        patch["presence_mode"] = args.presence_mode
    if args.observation_mode:
        patch["observation_mode"] = args.observation_mode
    if args.precheck_mode:
        patch["precheck_mode"] = args.precheck_mode

    if patch:
        res = _http_json(args.url, "/v1/policy", method="POST", payload=patch)
    else:
        res = _http_json(args.url, "/v1/policy", method="GET")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") == "ok" else 1


def _cmd_sleep(args: argparse.Namespace) -> int:
    payload: dict[str, Any] = {}
    if args.project:
        payload["project"] = args.project
    res = _http_json(args.url, "/v1/sleep/trigger", method="POST", payload=payload, timeout=120.0)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") == "ok" else 1


def _cmd_mods(args: argparse.Namespace) -> int:
    if getattr(args, "plan_cleanup", False):
        res = _http_json(args.url, "/v1/mods/managed/plan_cleanup", method="POST", payload={})
    elif args.restore:
        res = _http_json(
            args.url,
            "/v1/mods/managed/restore",
            method="POST",
            payload={"trash_entry": args.restore},
        )
    else:
        res = _http_json(args.url, "/v1/mods/managed", method="GET")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") == "ok" else 1


def _cmd_jobs(args: argparse.Namespace) -> int:
    if args.enqueue:
        payload: dict[str, Any] = {"query": args.enqueue}
        if args.job_kind:
            payload["job_kind"] = args.job_kind
        if args.worker_tier:
            payload["worker_tier"] = args.worker_tier
        res = _http_json(args.url, "/v1/jobs/enqueue", method="POST", payload=payload)
    elif args.cancel:
        res = _http_json(args.url, "/v1/jobs/cancel", method="POST", payload={"job_id": args.cancel})
    elif args.poll_callbacks:
        res = _http_json(args.url, "/v1/jobs/poll_callbacks", method="POST", payload={})
    else:
        res = _http_json(args.url, "/v1/jobs", method="GET")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") == "ok" else 1


def _cmd_actions(args: argparse.Namespace) -> int:
    if args.approve:
        if not args.token:
            print("error: --approve requires --token <approval_token>", file=sys.stderr)
            return 2
        res = _http_json(
            args.url,
            "/v1/actions/approve",
            method="POST",
            payload={"action_id": args.approve, "approval_token": args.token},
        )
    elif args.rollback:
        res = _http_json(
            args.url,
            "/v1/actions/rollback",
            method="POST",
            payload={"action_id": args.rollback},
        )
    else:
        res = _http_json(args.url, "/v1/actions", method="GET")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") == "ok" else 1


def _cmd_ask_screen(args: argparse.Namespace) -> int:
    res = _http_json(
        args.url,
        "/v1/sensory/screen_ask",
        method="POST",
        payload={
            "question": args.question,
            "speak_tts": bool(args.speak),
            "play_audio": bool(args.play_audio),
        },
        timeout=60.0,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("status") in ("ok", "blocked") else 1


def _cmd_demo_speech(args: argparse.Namespace) -> int:
    wait_sec = max(0.0, float(getattr(args, "wait_ready_sec", 0.0) or 0.0))
    if wait_sec > 0.0:
        deadline = time.monotonic() + wait_sec
        ready = False
        while time.monotonic() < deadline:
            try:
                health = _http_json(args.url, "/health", method="GET", timeout=1.0)
                if health.get("status") == "ok":
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.25)
        if not ready:
            print(json.dumps({"status": "timeout", "url": args.url}, ensure_ascii=False, separators=(",", ":")))
            return 1
        time.sleep(0.3)

    payload: dict[str, Any] = {
        "emotion": args.emotion,
        "lang": args.lang,
        "play_audio": False,
    }
    if args.text:
        payload["text"] = args.text
    res = _http_json(
        args.url,
        "/v1/avatar/demo_utterance",
        method="POST",
        payload=payload,
        timeout=15.0,
    )
    print(json.dumps(res, ensure_ascii=False, separators=(",", ":")))
    return 0 if res.get("status") == "ok" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reverie",
        description="reverie-core: Resident conversational & adaptive partner AI CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    default_url = f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"

    p_serve = sub.add_parser("serve", help="Run the resident reverie-core HTTP/SSE daemon")
    p_serve.add_argument("--host", default=DEFAULT_HOST)
    p_serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_serve.add_argument("--engram-url", default=DEFAULT_ENGRAM_URL)
    p_serve.add_argument("--runtime-dir", default="")
    p_serve.add_argument("--avatar-assets-dir", default="")
    p_serve.add_argument("--open-hud", action="store_true")
    p_serve.add_argument("--open-avatar", action="store_true")
    p_serve.add_argument("--no-background-loop", action="store_true")
    p_serve.add_argument("--no-sse-relay", action="store_true")
    p_serve.set_defaults(func=_cmd_serve)

    p_tray = sub.add_parser("tray", help="Run daemon with zero-console Win32 system tray and global hotkeys")
    p_tray.add_argument("--host", default=DEFAULT_HOST)
    p_tray.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_tray.add_argument("--engram-url", default=DEFAULT_ENGRAM_URL)
    p_tray.add_argument("--runtime-dir", default="")
    p_tray.add_argument("--avatar-assets-dir", default="")
    p_tray.add_argument("--open-gui", action="store_true", help="Open zero-browser Native Partner GUI on startup")
    p_tray.add_argument("--open-avatar", action="store_true")
    p_tray.add_argument("--open-hud", action="store_true")
    p_tray.add_argument("--minimized", action="store_true", help="Start silently in system tray with no UI popups")
    p_tray.add_argument("--no-hotkeys", action="store_true")
    p_tray.add_argument("--no-background-loop", action="store_true")
    p_tray.add_argument("--no-sse-relay", action="store_true")
    p_tray.add_argument("--play-audio", action="store_true")
    p_tray.add_argument("--headless-dry-run", action="store_true")
    p_tray.set_defaults(func=_cmd_tray)

    p_gui = sub.add_parser("gui", help="Open zero-dependency dark-slate Native Desktop Partner GUI")
    p_gui.add_argument("--host", default=DEFAULT_HOST)
    p_gui.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_gui.add_argument("--runtime-dir", default="")
    p_gui.add_argument("--lang", choices=["auto", "ja", "en"], default="auto")
    p_gui.add_argument("--ensure-tray", action="store_true")
    p_gui.add_argument("--withdraw", action="store_true")
    p_gui.add_argument("--headless-self-check", action="store_true")
    p_gui.set_defaults(func=_cmd_gui)

    p_status = sub.add_parser("status", help="Show daemon status, telemetry, and policy")
    p_status.add_argument("--url", default=default_url)
    p_status.set_defaults(func=_cmd_status)

    p_policy = sub.add_parser("policy", help="Inspect or update live policy and temporary unlocks")
    p_policy.add_argument("--url", default=default_url)
    p_policy.add_argument(
        "--presence-mode",
        choices=["strict_silence", "silent_observer_rom", "murmur_observer", "companion_chat", "adaptive_learned"],
    )
    p_policy.add_argument("--observation-mode", choices=["metadata_only", "ambient_screen_learn", "input_habit_and_assist"])
    p_policy.add_argument("--precheck-mode", choices=["cached_fast", "strict_live", "off"])
    p_policy.add_argument("--unlock-scope", default="")
    p_policy.add_argument("--ttl", type=float, default=120.0)
    p_policy.add_argument("--revoke-unlock", action="store_true")
    p_policy.set_defaults(func=_cmd_policy)

    p_sleep = sub.add_parser("sleep", help="Trigger sleep .aimod consolidation & storage governance")
    p_sleep.add_argument("--url", default=default_url)
    p_sleep.add_argument("--project", default="")
    p_sleep.set_defaults(func=_cmd_sleep)

    p_mods = sub.add_parser("mods", help="List managed .aimod cartridges or restore from .trash/")
    p_mods.add_argument("--url", default=default_url)
    p_mods.add_argument("--restore", default="")
    p_mods.add_argument("--plan-cleanup", action="store_true", help="Plan managed mod cleanup (dry-run)")
    p_mods.set_defaults(func=_cmd_mods)

    p_jobs = sub.add_parser("jobs", help="List, enqueue, cancel background jobs or poll callbacks")
    p_jobs.add_argument("--url", default=default_url)
    p_jobs.add_argument("--enqueue", default="", metavar="QUERY")
    p_jobs.add_argument("--job-kind", default="")
    p_jobs.add_argument("--worker-tier", default="")
    p_jobs.add_argument("--cancel", default="", metavar="JOB_ID")
    p_jobs.add_argument("--poll-callbacks", action="store_true")
    p_jobs.set_defaults(func=_cmd_jobs)

    p_actions = sub.add_parser("actions", help="List, approve, or roll back pending agency actions")
    p_actions.add_argument("--url", default=default_url)
    p_actions.add_argument("--approve", default="", metavar="ACTION_ID")
    p_actions.add_argument("--token", default="", metavar="APPROVAL_TOKEN")
    p_actions.add_argument("--rollback", default="", metavar="ACTION_ID")
    p_actions.set_defaults(func=_cmd_actions)

    p_ask = sub.add_parser("ask-screen", help="Ask a spatial screen translation/explanation question")
    p_ask.add_argument("question")
    p_ask.add_argument("--url", default=default_url)
    p_ask.add_argument("--speak", action="store_true")
    p_ask.add_argument("--play-audio", action="store_true")
    p_ask.set_defaults(func=_cmd_ask_screen)

    p_demo = sub.add_parser("demo-speech", help="Emit a silent standalone 50Hz lip-sync demo utterance")
    p_demo.add_argument("--url", default=default_url)
    p_demo.add_argument("--text", default="")
    p_demo.add_argument("--emotion", default="cheerful")
    p_demo.add_argument("--lang", default="bilingual")
    p_demo.add_argument("--wait-ready-sec", type=float, default=0.0, help="Wait up to N seconds for /health before emitting")
    p_demo.set_defaults(func=_cmd_demo_speech)

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
