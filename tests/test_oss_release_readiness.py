"""Suite #12: OSS Public Beta (v0.3.1) release readiness verification.

4 deterministic, silent (play_audio=False, port=0, 0 popups) checks:
  1. All tracked files (git ls-files, including GEMINI.md & docs/prompts/*.md) have
     0 OS username matches, 0 personal folder/character literals, valid Apache-2.0 LICENSE,
     and valid cross-linked README.md + README.ja.md.
  2. Standalone offline POST /v1/avatar/demo_utterance (with :18080 unreachable, port=0,
     play_audio=False) streams valid 50 Hz tts_speech_chunk (rms_envelope_50hz, 5-vowel
     viseme_peaks, is_final_chunk=True) over /v1/events/stream; CLI demo-speech succeeds;
     ui_avatar.html < 68 KB and ui_hud.html < 62 KB with 0 external http(s):// URLs.
  3. SETUP-REVERIE.bat --verify-only --non-interactive exits 0 without modifying .venv
     or runtime/avatar.local.json.
  4. scripts/export_public_repo.py exports to a temporary directory and passes full
     git log -p --all zero-PII / zero-binary audit while leaving local main & tags intact
     and cleaning up 100% of temporary directories on exit.
"""

from __future__ import annotations

import getpass
import importlib.util
import json
import os
import queue
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from reverie.cli import main as cli_main
from reverie.config import ReverieConfig
from reverie.server.daemon import ReverieDaemon


def _forbidden_personal_literals() -> list[str]:
    """Build forbidden literals programmatically so this test file never stores raw tokens."""
    return [
        "".join(["X", "_", "Archive"]),
        "".join(["ku", "zu", "ha"]),
        "".join(["ca", "rol"]),
    ]


def _pick_closed_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_get_raw(base_url: str, path: str) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(f"{base_url}{path}", method="GET")
    with urllib.request.urlopen(req, timeout=10.0) as resp:
        return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read()


def _http_post_json(base_url: str, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10.0) as resp:
        return int(resp.status), json.loads(resp.read().decode("utf-8"))


class _SseCollector:
    """Minimal background SSE subscriber for /v1/events/stream."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.ready = threading.Event()
        self.stop_event = threading.Event()
        self.events: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self._resp: Any = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        assert self.ready.wait(timeout=5.0), "SSE stream did not connect within 5s"

    def _run(self) -> None:
        req = urllib.request.Request(self.url, headers={"Accept": "text/event-stream"})
        try:
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                self._resp = resp
                self.ready.set()
                ev_name = "message"
                data_lines: list[str] = []
                while not self.stop_event.is_set():
                    raw = resp.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if line == "":
                        if data_lines:
                            body = "\n".join(data_lines)
                            try:
                                parsed = json.loads(body)
                            except json.JSONDecodeError:
                                parsed = {"raw": body}
                            self.events.put((ev_name, parsed))
                        ev_name = "message"
                        data_lines = []
                    elif line.startswith("event:"):
                        ev_name = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
        except Exception:
            self.ready.set()

    def wait_for(self, event_type: str, timeout: float = 5.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.05, deadline - time.monotonic())
            try:
                name, data = self.events.get(timeout=remaining)
            except queue.Empty:
                break
            if name == event_type or data.get("type") == event_type or data.get("event_type") == event_type:
                return data
        raise AssertionError(f"Timed out waiting for SSE event {event_type!r}")

    def close(self) -> None:
        self.stop_event.set()
        if self._resp is not None:
            try:
                self._resp.close()
            except Exception:
                pass
        self._thread.join(timeout=2.0)


def _rmtree_force(path: Path) -> None:
    def _onerror(func: Any, target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except Exception:
            pass

    if path.exists():
        shutil.rmtree(path, onerror=_onerror)


def check_1_tracked_files_zero_pii_and_docs() -> None:
    """Check 1: 0 OS username, 0 personal literals across git ls-files, valid LICENSE & bilingual READMEs."""
    git_files_out = subprocess.check_output(
        ["git", "ls-files"],
        cwd=str(REPO_ROOT),
        text=True,
        encoding="utf-8",
    )
    tracked_files = [f.strip() for f in git_files_out.splitlines() if f.strip()]
    # Also include newly added Phase 3.1 release files even before git add.
    extra_release_files = [
        "LICENSE",
        "README.md",
        "README.ja.md",
        "SETUP-REVERIE.bat",
        "PREVIEW-REVERIE-DEMO.bat",
        "scripts/export_public_repo.py",
        "tests/test_oss_release_readiness.py",
    ]
    all_files = sorted(set(tracked_files) | {f for f in extra_release_files if (REPO_ROOT / f).is_file()})
    assert "GEMINI.md" in all_files
    assert any(f.startswith("docs/prompts/") for f in all_files)

    username = (getpass.getuser() or "").strip()
    user_pat = re.compile(re.escape(username), re.IGNORECASE) if len(username) >= 3 else None
    personal_pats = [(tok, re.compile(re.escape(tok), re.IGNORECASE)) for tok in _forbidden_personal_literals()]

    for rel in all_files:
        fpath = REPO_ROOT / rel
        if not fpath.is_file():
            continue
        data = fpath.read_bytes()
        if b"\0" in data[:4096]:
            continue
        text = data.decode("utf-8", errors="replace")
        if user_pat is not None:
            assert not user_pat.search(text), f"OS username leak found in {rel}"
        for _tok, pat in personal_pats:
            assert not pat.search(text), f"Personal literal leak found in {rel}"

    # Verify Apache-2.0 LICENSE
    lic_path = REPO_ROOT / "LICENSE"
    assert lic_path.is_file(), "Root LICENSE file is missing"
    lic_text = lic_path.read_text(encoding="utf-8")
    assert "Apache License" in lic_text and "Version 2.0, January 2004" in lic_text
    assert len(lic_text) >= 10000, "LICENSE appears truncated"

    # Verify cross-linked bilingual README.md and README.ja.md
    expected_cross_link = "[English](./README.md) | [日本語](./README.ja.md)"
    for name in ("README.md", "README.ja.md"):
        p = REPO_ROOT / name
        assert p.is_file(), f"{name} is missing"
        lines = p.read_text(encoding="utf-8").splitlines()
        assert lines and lines[0].strip() == expected_cross_link, f"{name} line 1 mismatch: {lines[:1]!r}"
        full = "\n".join(lines)
        for required_tok in ("SETUP-REVERIE.bat", "PREVIEW-REVERIE-DEMO.bat", "START-REVERIE-TRAY.bat", "Apache"):
            assert required_tok in full, f"{name} missing {required_tok!r}"
    print("[PASS] Check 1: Tracked files zero-PII, Apache-2.0 LICENSE, and cross-linked bilingual READMEs")


def check_2_standalone_demo_utterance_and_html_guards() -> None:
    """Check 2: Offline standalone POST /v1/avatar/demo_utterance -> 50 Hz SSE + HTML constraints."""
    dead_port = _pick_closed_loopback_port()
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s12_demo_"))
    daemon: ReverieDaemon | None = None
    sse: _SseCollector | None = None
    try:
        cfg = ReverieConfig(
            host="127.0.0.1",
            port=0,
            engram_url=f"http://127.0.0.1:{dead_port}",
            runtime_dir=tmp_dir / "runtime",
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()

        # Verify /avatar, /hud, /ui size & 0 external URL invariants
        av_code, _, av_bytes = _http_get_raw(daemon.base_url, "/avatar")
        assert av_code == 200
        assert len(av_bytes) < 68 * 1024, f"ui_avatar.html too large: {len(av_bytes)} bytes"
        av_text = av_bytes.decode("utf-8")
        assert not re.search(r"https?://", av_text, re.IGNORECASE), "ui_avatar.html contains external URL"
        assert "btnDemo" in av_text and "/v1/avatar/demo_utterance" in av_text

        for route in ("/hud", "/ui"):
            h_code, _, h_bytes = _http_get_raw(daemon.base_url, route)
            assert h_code == 200, f"GET {route} returned {h_code}"
            assert len(h_bytes) < 62 * 1024, f"ui_hud.html too large: {len(h_bytes)} bytes"
            h_text = h_bytes.decode("utf-8")
            assert not re.search(r"https?://", h_text, re.IGNORECASE), "ui_hud.html contains external URL"

        # Subscribe to /v1/events/stream and trigger offline POST /v1/avatar/demo_utterance
        sse = _SseCollector(f"{daemon.base_url}/v1/events/stream?replay=0")
        sse.start()

        status_code, resp = _http_post_json(
            daemon.base_url,
            "/v1/avatar/demo_utterance",
            {"play_audio": False, "emotion": "cheerful"},
        )
        assert status_code == 200
        assert resp.get("status") == "ok" and resp.get("demo") is True
        assert resp.get("is_final_chunk") is True

        evt = sse.wait_for("tts_speech_chunk", timeout=5.0)
        payload = evt.get("payload") if isinstance(evt.get("payload"), dict) else evt
        assert payload.get("is_final_chunk") is True, f"Missing is_final_chunk=True in {payload}"
        assert payload.get("play_audio") is False
        assert payload.get("demo_synthetic") is True
        audio_meta = payload.get("audio_meta") or {}
        rms = audio_meta.get("rms_envelope_50hz")
        peaks = audio_meta.get("viseme_peaks")
        assert isinstance(rms, list) and len(rms) >= 50, f"Invalid rms_envelope_50hz: {rms}"
        assert isinstance(peaks, list) and len(peaks) >= 5, f"Invalid viseme_peaks: {peaks}"
        vowels = {str(p.get("viseme", "")).lower()[:1] for p in peaks if isinstance(p, dict)}
        for v in ("a", "i", "u", "e", "o"):
            assert v in vowels, f"Missing vowel {v!r} in demo viseme_peaks: {peaks}"
        gaze = payload.get("gaze_target_xy")
        assert isinstance(gaze, list) and len(gaze) == 2

        # Also verify CLI subcommand `reverie demo-speech`
        rc = cli_main(["demo-speech", "--url", daemon.base_url, "--text", "CLI demo test"])
        assert rc == 0, f"CLI demo-speech exited with {rc}"
        evt2 = sse.wait_for("tts_speech_chunk", timeout=5.0)
        p2 = evt2.get("payload") if isinstance(evt2.get("payload"), dict) else evt2
        assert "CLI demo test" in str(p2.get("committed_text") or "")

        print("[PASS] Check 2: Offline standalone demo_utterance 50 Hz SSE + CLI + HTML guards")
    finally:
        if sse is not None:
            sse.close()
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_3_setup_bat_verify_only_idempotent() -> None:
    """Check 3: SETUP-REVERIE.bat --verify-only --non-interactive exits 0 without mutating .venv or avatar.local.json."""
    setup_bat = REPO_ROOT / "SETUP-REVERIE.bat"
    assert setup_bat.is_file(), "SETUP-REVERIE.bat is missing"
    preview_bat = REPO_ROOT / "PREVIEW-REVERIE-DEMO.bat"
    assert preview_bat.is_file(), "PREVIEW-REVERIE-DEMO.bat is missing"

    pyvenv_cfg = REPO_ROOT / ".venv" / "pyvenv.cfg"
    assert pyvenv_cfg.is_file(), ".venv/pyvenv.cfg expected in local test workspace"
    before_venv_mtime = pyvenv_cfg.stat().st_mtime_ns

    local_cfg = REPO_ROOT / "runtime" / "avatar.local.json"
    existed_before = local_cfg.exists()
    before_local_bytes = local_cfg.read_bytes() if existed_before else None
    before_local_mtime = local_cfg.stat().st_mtime_ns if existed_before else None

    proc = subprocess.run(
        ["cmd.exe", "/c", "SETUP-REVERIE.bat", "--verify-only", "--non-interactive"],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, f"SETUP-REVERIE.bat failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
    assert pyvenv_cfg.stat().st_mtime_ns == before_venv_mtime, ".venv/pyvenv.cfg was modified in --verify-only mode!"
    if existed_before:
        assert local_cfg.read_bytes() == before_local_bytes
        assert local_cfg.stat().st_mtime_ns == before_local_mtime
    else:
        assert not local_cfg.exists(), "runtime/avatar.local.json must not be created in --verify-only mode!"
    print("[PASS] Check 3: SETUP-REVERIE.bat --verify-only --non-interactive exits 0 non-destructively")


def check_4_public_exporter_zero_pii_and_cleanup() -> None:
    """Check 4: scripts/export_public_repo.py exports to temp dir, passes git log -p --all audit, and cleans up."""
    exporter_path = REPO_ROOT / "scripts" / "export_public_repo.py"
    assert exporter_path.is_file(), "scripts/export_public_repo.py is missing"

    # Snapshot local repo HEAD & tags to prove 100% non-destructive behavior
    head_before = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), text=True).strip()
    tags_before = subprocess.check_output(["git", "tag", "-l"], cwd=str(REPO_ROOT), text=True).strip()

    spec = importlib.util.spec_from_file_location("export_public_repo", exporter_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    tmp_root = Path(tempfile.mkdtemp(prefix="reverie_s12_pub_"))
    out_dir = tmp_root / "reverie-core-public"
    try:
        res = mod.export_public_repo(out_dir=out_dir, source_dir=REPO_ROOT, overwrite=True)
        assert res["ok"] is True, f"Public repo export audit failed: {res['violations']}"
        assert res["violations"] == []
        assert res["commit_count"] == 1
        assert res["file_count"] >= 60
        assert res["max_file_bytes"] < 5 * 1024 * 1024

        # Also run CLI --audit-only --json to verify CLI entrypoint
        cli_proc = subprocess.run(
            [sys.executable, str(exporter_path), "--out-dir", str(out_dir), "--audit-only", "--json"],
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        assert cli_proc.returncode == 0, f"CLI --audit-only failed: {cli_proc.stdout}\n{cli_proc.stderr}"
        cli_res = json.loads(cli_proc.stdout)
        assert cli_res["ok"] is True and cli_res["violations"] == []

        # Confirm local main HEAD & tags are completely untouched
        head_after = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), text=True).strip()
        tags_after = subprocess.check_output(["git", "tag", "-l"], cwd=str(REPO_ROOT), text=True).strip()
        assert head_after == head_before, "Local HEAD was unexpectedly modified!"
        assert tags_after == tags_before, "Local tags were unexpectedly modified!"
        for tag in ("v0.1.0", "v0.2.0", "v0.3.0"):
            assert tag in tags_after.splitlines(), f"Expected tag {tag} missing"

        print(
            f"[PASS] Check 4: Clean public Git export verified "
            f"({res['file_count']} files, max={res['max_file_bytes']} B, 0 violations)"
        )
    finally:
        _rmtree_force(tmp_root)
        assert not tmp_root.exists(), f"Temp directory was not cleaned up: {tmp_root}"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    check_1_tracked_files_zero_pii_and_docs()
    check_2_standalone_demo_utterance_and_html_guards()
    check_3_setup_bat_verify_only_idempotent()
    check_4_public_exporter_zero_pii_and_cleanup()
    print("=== Suite #12 (test_oss_release_readiness.py): 4/4 CHECKS PASS ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
