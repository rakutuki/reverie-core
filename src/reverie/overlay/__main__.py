"""CLI entrypoint for `python -m reverie.overlay`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from reverie.overlay.win32_overlay import (
    Win32MascotOverlay,
    load_overlay_config,
    run_headless_self_check,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m reverie.overlay",
        description="Reverie Core Win32 per-pixel alpha desktop mascot overlay.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Reverie daemon host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=18090, help="Reverie daemon port (default: 18090)")
    parser.add_argument("--runtime-dir", default=None, help="Runtime directory path")
    parser.add_argument(
        "--headless-self-check",
        action="store_true",
        help="Run offscreen self-check (alpha render, click-through lock, RAM, 0 leaks) and print JSON.",
    )
    parser.add_argument(
        "--locked",
        action="store_true",
        help="Start the overlay with OS-level click-through lock enabled.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.headless_self_check:
        try:
            summary = run_headless_self_check()
            print(json.dumps(summary, ensure_ascii=False))
            return 0
        except Exception as exc:
            print(json.dumps({"status": "error", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
            return 1

    runtime_dir = Path(args.runtime_dir).expanduser().resolve() if args.runtime_dir else None
    cfg = load_overlay_config(runtime_dir)
    if args.locked:
        cfg.locked = True
    overlay = Win32MascotOverlay(
        host=args.host,
        port=args.port,
        runtime_dir=runtime_dir,
        initial_config=cfg,
    )
    return overlay.run()


if __name__ == "__main__":
    raise SystemExit(main())
