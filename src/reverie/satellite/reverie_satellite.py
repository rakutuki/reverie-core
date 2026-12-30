"""超軽量・読み取り専用 LAN サテライトセンサー（`< 15 MB` RAM・標準ライブラリのみ）。

サブ PC（デスクトップ PC や Ubuntu 機）で任意実行し、前面アプリ名・タイトル・アイドル秒数を
**送信前にローカル `PrivacyFilter` ＆ `scrub_sensitive_text()` で完全スクラブ** したうえで、
メイン PC の `POST /v1/mesh/satellite_heartbeat` へ Bearer トークン認証付きで送信する。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Sequence

from reverie.config import PolicyConfig
from reverie.senses.privacy_filter import PrivacyFilter, scrub_sensitive_text

_NODE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _read_linux_load_pct() -> float | None:
    try:
        raw = Path("/proc/loadavg").read_text(encoding="utf-8").strip().split()[0]
        cpus = max(1, os.cpu_count() or 1)
        return round(min(100.0, (float(raw) / float(cpus)) * 100.0), 1)
    except Exception:
        return None


def collect_local_sample(
    node_id: str,
    *,
    privacy_filter: PrivacyFilter | None = None,
    foreground_exe_override: str | None = None,
    foreground_title_override: str | None = None,
    idle_sec_override: float | None = None,
) -> dict[str, Any]:
    """ローカル PC の前面アプリ／アイドル秒数を取得し、送信前に厳格スクラブする。"""
    nid = str(node_id or "").strip().lower()
    if not _NODE_ID_RE.match(nid):
        raise ValueError(f"Invalid node_id {node_id!r}; expected ^[a-z0-9][a-z0-9_-]{{0,31}}$")

    pf = privacy_filter or PrivacyFilter(PolicyConfig(default_shield=True))
    fg_exe = ""
    fg_title = ""
    idle_sec: float | None = None
    cpu_pct: float | None = None

    if foreground_exe_override is not None or foreground_title_override is not None:
        fg_exe = str(foreground_exe_override or "")
        fg_title = str(foreground_title_override or "")
        idle_sec = float(idle_sec_override) if idle_sec_override is not None else 0.0
    elif sys.platform == "win32":
        try:
            from reverie.senses.win32_probe import Win32Probe

            snap = Win32Probe().sample(observation_mode="metadata_only")
            fg_exe = snap.foreground_exe or ""
            fg_title = snap.foreground_title or ""
            idle_sec = round(float(snap.idle_sec), 2)
        except Exception:
            fg_exe = ""
            fg_title = ""
            idle_sec = None
    else:
        cpu_pct = _read_linux_load_pct()

    decision = pf.check_window(fg_exe, fg_title, precheck_mode="cached_fast")
    if decision.blocked:
        clean_app = ""
        clean_summary = "[privacy_shielded]"
    else:
        clean_app = scrub_sensitive_text(fg_exe)[:120]
        clean_summary = scrub_sensitive_text(fg_title)[:240]

    payload: dict[str, Any] = {
        "node_id": nid,
        "foreground_app": clean_app,
        "foreground_summary": clean_summary,
        "idle_sec": idle_sec,
        "privacy_shielded": bool(decision.blocked),
    }
    if cpu_pct is not None:
        payload["cpu_pct"] = cpu_pct
    return payload


def send_heartbeat(
    hub_url: str,
    token: str,
    payload: dict[str, Any],
    *,
    timeout_sec: float = 3.0,
) -> tuple[int, dict[str, Any]]:
    """サテライトハートビートを `POST /v1/mesh/satellite_heartbeat` へ送信する。"""
    base = str(hub_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise ValueError("hub_url must start with http:// or https://")
    tok = str(token or "").strip()
    if not tok:
        raise ValueError("Bearer token is required")
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/v1/mesh/satellite_heartbeat",
        data=data,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "Authorization": f"Bearer {tok}",
        },
        method="POST",
    )
    try:
        with _NO_PROXY_OPENER.open(req, timeout=max(0.5, float(timeout_sec))) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw.strip() else {}
        except Exception:
            body = {"error": f"http_{err.code}"}
        return int(err.code), body


def _load_token(token: str | None, token_file: str | None) -> str:
    if token and token.strip():
        return token.strip()
    if token_file:
        return Path(token_file).read_text(encoding="utf-8").strip()
    return os.environ.get("REVERIE_SATELLITE_TOKEN", "").strip()


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="reverie-core Lightweight Read-Only LAN Satellite")
    p.add_argument("--hub", default=os.environ.get("REVERIE_MESH_HUB_URL", "http://127.0.0.1:18090"))
    p.add_argument("--node", required=True, help="Clean node alias (e.g., desktop, ubuntu)")
    p.add_argument("--token", default="", help="Shared Bearer token (prefer --token-file or env)")
    p.add_argument("--token-file", default="", help="Path to UTF-8 file containing the shared Bearer token")
    p.add_argument("--interval", type=float, default=15.0, help="Heartbeat interval in seconds")
    p.add_argument("--once", action="store_true", help="Send a single heartbeat and exit")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    token = _load_token(args.token, args.token_file)
    if not token:
        print("[error] Bearer token is required (--token-file or REVERIE_SATELLITE_TOKEN).", file=sys.stderr)
        return 2

    pf = PrivacyFilter(PolicyConfig(default_shield=True))
    interval = max(2.0, float(args.interval))
    while True:
        sample = collect_local_sample(args.node, privacy_filter=pf)
        try:
            code, resp = send_heartbeat(args.hub, token, sample)
            if args.once:
                print(json.dumps({"http_status": code, "response": resp}, ensure_ascii=False))
                return 0 if code == 200 else 1
        except Exception as exc:
            if args.once:
                print(json.dumps({"http_status": 0, "error": str(exc)}, ensure_ascii=False))
                return 1
        if args.once:
            return 0
        time.sleep(interval)


__all__ = ["build_arg_parser", "collect_local_sample", "main", "send_heartbeat"]
