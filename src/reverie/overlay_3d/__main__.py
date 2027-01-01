"""CLI entrypoint for `python -m reverie.overlay_3d`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from reverie.overlay.win32_overlay import load_overlay_config
from reverie.overlay_3d.window_host import Win32Vrm3DOverlay, run_offscreen_self_check


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m reverie.overlay_3d",
        description="Reverie Core D3D11 + DirectComposition 3D VRM transparent desktop overlay.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Reverie daemon host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=18090, help="Reverie daemon port (default: 18090)")
    parser.add_argument("--runtime-dir", default=None, help="Runtime directory path")
    lock_grp = parser.add_mutually_exclusive_group()
    lock_grp.add_argument("--locked", action="store_true", help="Start with click-through lock enabled.")
    lock_grp.add_argument("--unlocked", action="store_true", help="Start unlocked (draggable/zoomable).")
    parser.add_argument("--fps", type=int, default=30, help="Active target FPS (15-60, default: 30)")
    parser.add_argument("--vrm-file", default=None, help="Optional explicit local .vrm / .glb path")
    parser.add_argument(
        "--offscreen-test",
        action="store_true",
        help="Run headless WARP offscreen render & leak check and print JSON.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.offscreen_test:
        try:
            summary = run_offscreen_self_check(vrm_file=args.vrm_file, prefer_warp=True)
            print(json.dumps(summary, ensure_ascii=False))
            return 0
        except Exception as exc:
            print(json.dumps({"status": "error", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
            return 1

    runtime_dir = Path(args.runtime_dir).expanduser().resolve() if args.runtime_dir else None
    cfg = load_overlay_config(runtime_dir)
    if args.locked:
        cfg.locked = True
    elif args.unlocked:
        cfg.locked = False

    overlay = Win32Vrm3DOverlay(
        host=args.host,
        port=args.port,
        runtime_dir=runtime_dir,
        initial_config=cfg,
        vrm_file=args.vrm_file,
        target_fps=args.fps,
    )
    return overlay.run()


if __name__ == "__main__":
    raise SystemExit(main())
