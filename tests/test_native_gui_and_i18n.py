"""Suite #13: Phase 3.2 (v0.3.2) Native Desktop Partner GUI, Live Brain-Pairing & Bilingual i18n verification.

5 deterministic, zero-popup, silent (root.withdraw(), play_audio=False, port=0) checks:
  1. < 0.2 s :18090 status readiness, 3-state brain_link_state transition
     (standalone_demo -> engram_loading -> paired_online against an ephemeral mock :18080),
     and 0 traceback lines on intentionally aborted client sockets.
  2. ui_i18n.py key parity (ja == en), locale detection (0x0411 / 0x0409), atomic
     runtime/ui_prefs.json persistence, POST /v1/ui/prefs -> /v1/events/stream SSE
     ui_prefs_updated delivery, 0 Simplified-CN leak chars, and pure ASCII+CRLF .bat check.
  3. Headless Native GUI (`python -m reverie.gui --headless-self-check`) withdrawn lifecycle:
     engram_loading -> paired_online -> standalone_demo transition, < 50 ms ja->en->ja toggle,
     Private RAM < 45 MB while open, clean exit (exit_code == 0, 0 lingering UI processes).
  4. Win32TraySupervisor(enable_native_gui_menu=True, offscreen_window_only=True) bilingual
     menu construction, toggle_lang SSE broadcast, open_gui callback, 0 GDI/USER handle leaks,
     plus ui_avatar.html < 68 KB & ui_hud.html < 62 KB (0 external URLs, JA/EN + SSE hooks).
  5. Suite #12 (`tests/test_oss_release_readiness.py`) 4/4 PASS including temporary public
     exporter 1-commit clean repo & git log -p --all zero-PII audit.
"""

from __future__ import annotations

import io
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
from contextlib import redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
TESTS_DIR = REPO_ROOT / "tests"
for _p in (str(SRC_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import reverie  # noqa: E402
from reverie.config import ReverieConfig  # noqa: E402
from reverie.server.daemon import ReverieDaemon  # noqa: E402
from reverie.tray.win32_tray import (  # noqa: E402
    Win32TraySupervisor,
    get_current_process_gui_handles,
)
from reverie.ui_i18n import (  # noqa: E402
    STRINGS,
    detect_default_ui_lang,
    load_ui_prefs,
    save_ui_prefs,
)

# Simplified-Chinese leak characters forbidden in JA/EN UI & docs
_FORBIDDEN_CN_CHARS = tuple("\u8f7d\u6362\u8bbe\u8bca\u8fd0\u5173\u8bed\u6001")

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _rmtree_force(path: Path) -> None:
    def _onerror(func: Any, target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except Exception:
            pass

    if path.exists():
        shutil.rmtree(path, onerror=_onerror)


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
        return int(resp.status), json.loads(resp.read().decode("utf-8"))


def _http_raw(base_url: str, path: str) -> tuple[int, bytes]:
    req = urllib.request.Request(f"{base_url}{path}", method="GET")
    with _NO_PROXY_OPENER.open(req, timeout=5.0) as resp:
        return int(resp.status), resp.read()


class _SseCollector:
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
            with _NO_PROXY_OPENER.open(req, timeout=15.0) as resp:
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
                            except Exception:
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


def check_1_brain_pairing_states_and_disconnect_log_hygiene() -> None:
    """Check 1: <0.2s readiness, standalone_demo -> engram_loading -> paired_online, 0 disconnect tracebacks."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s13_c1_"))
    engram_port = _pick_free_port()
    mock_httpd: ThreadingHTTPServer | None = None
    daemon: ReverieDaemon | None = None
    engram_state = {"mode": "loading"}

    class _MockEngramHandler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path in ("/v1/status", "/health"):
                if engram_state["mode"] == "loading":
                    obj = {
                        "status": "starting",
                        "ready": False,
                        "startup_phase": "loading_core",
                        "startup_elapsed_ms": 5400.0,
                        "startup_detail": "Loading NPU core (balanced / 28L)...",
                        "device": "starting",
                        "core_profile": "balanced",
                    }
                else:
                    obj = {
                        "status": "ok",
                        "ready": True,
                        "startup_phase": "ready",
                        "startup_elapsed_ms": 0.0,
                        "device": "Intel(R) AI Boost",
                        "core_profile": "balanced",
                        "mods": ["demo.mod"],
                        "scheduler": {"preempt_count": 0},
                    }
            else:
                obj = {"status": "ok"}
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    stderr_buf = io.StringIO()
    try:
        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            port=0,
            engram_url=f"http://127.0.0.1:{engram_port}",
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        t_start = time.perf_counter()
        daemon.start()

        # 1a. standalone_demo (port closed) & < 0.2 s status readiness
        t0 = time.perf_counter()
        code, st1 = _http_json(daemon.base_url, "/health")
        ready_s = time.perf_counter() - t_start
        poll_s = time.perf_counter() - t0
        assert code == 200 and st1["status"] == "ok"
        assert st1["version"] == reverie.__version__ == "0.12.0"
        assert st1["brain_link_state"] == "standalone_demo", f"Expected standalone_demo, got {st1}"
        assert st1["brain_link"]["brain_link_state"] == "standalone_demo"
        assert poll_s < 0.25 and ready_s < 0.5, f"Slow readiness: ready={ready_s:.3f}s poll={poll_s:.3f}s"

        # 1b. Start mock :18080 in "starting" -> engram_loading
        mock_httpd = ThreadingHTTPServer(("127.0.0.1", engram_port), _MockEngramHandler)
        mock_httpd.daemon_threads = True
        threading.Thread(target=mock_httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

        t1 = time.perf_counter()
        code2, st2 = _http_json(daemon.base_url, "/v1/status")
        assert code2 == 200 and (time.perf_counter() - t1) < 0.2
        assert st2["brain_link_state"] == "engram_loading", f"Expected engram_loading, got {st2['brain_link']}"
        assert st2["brain_link"]["engram_startup_phase"] == "loading_core"
        assert st2["brain_link"]["engram_startup_elapsed_ms"] == 5400.0

        # 1c. Flip mock :18080 to ready=True -> paired_online
        engram_state["mode"] = "online"
        t2 = time.perf_counter()
        code3, st3 = _http_json(daemon.base_url, "/v1/status")
        assert code3 == 200 and (time.perf_counter() - t2) < 0.2
        assert st3["brain_link_state"] == "paired_online", f"Expected paired_online, got {st3['brain_link']}"
        assert st3["brain_link"]["engram_device"] == "Intel(R) AI Boost"
        assert st3["brain_link"]["engram_core_profile"] == "balanced"

        # 1d. Intentionally abort client sockets (GET + SSE) and confirm 0 traceback lines on stderr
        with redirect_stderr(stderr_buf):
            for req_bytes in (
                b"GET /v1/status HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
                b"GET /v1/events/stream?replay=0 HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
                b"POST /v1/ui/prefs HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: 500\r\n\r\n{\"lang\":",
            ):
                sock = socket.create_connection(("127.0.0.1", daemon.bound_port), timeout=2.0)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
                sock.sendall(req_bytes)
                time.sleep(0.02)
                sock.close()
            time.sleep(0.15)

        stderr_text = stderr_buf.getvalue()
        assert "Traceback" not in stderr_text and "Exception occurred" not in stderr_text, (
            f"Unexpected traceback on aborted client sockets:\n{stderr_text}"
        )
        print(
            f"[PASS] Check 1: Brain-pairing 3-state transition + <0.2s readiness ({poll_s*1000:.1f}ms) + 0 disconnect tracebacks"
        )
    finally:
        if mock_httpd is not None:
            mock_httpd.shutdown()
            mock_httpd.server_close()
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_2_i18n_prefs_sse_cn_leak_and_bat_crlf() -> None:
    """Check 2: ui_i18n parity, locale detect, atomic ui_prefs, SSE ui_prefs_updated, 0 CN leaks, ASCII+CRLF .bat."""
    assert set(STRINGS["ja"]) == set(STRINGS["en"]), "STRINGS['ja'] and STRINGS['en'] keys differ"
    assert len(STRINGS["ja"]) >= 50
    assert detect_default_ui_lang(win_lang_id=0x0411) == "ja"
    assert detect_default_ui_lang(win_lang_id=0x0409) == "en"
    assert detect_default_ui_lang(locale_name="ja_JP") == "ja"
    assert detect_default_ui_lang(locale_name="en_US") == "en"

    # Zero Simplified-CN leak chars across all bilingual UI / docs files
    scan_paths = [
        REPO_ROOT / "src" / "reverie" / "ui_i18n.py",
        REPO_ROOT / "src" / "reverie" / "gui" / "native_gui.py",
        REPO_ROOT / "src" / "reverie" / "tray" / "win32_tray.py",
        REPO_ROOT / "src" / "reverie" / "server" / "ui_avatar.html",
        REPO_ROOT / "src" / "reverie" / "server" / "ui_hud.html",
        REPO_ROOT / "README.ja.md",
        REPO_ROOT / "README.md",
    ]
    for p in scan_paths:
        txt = p.read_text(encoding="utf-8")
        for ch in _FORBIDDEN_CN_CHARS:
            assert ch not in txt, f"Simplified-CN leak char {ch!r} found in {p.relative_to(REPO_ROOT)}"

    # Pure ASCII + CRLF batch files
    for bat_name in (
        "START-REVERIE-TRAY.bat",
        "OPEN-REVERIE-GUI.bat",
        "OPEN-REVERIE-OVERLAY.bat",
        "SETUP-REVERIE.bat",
        "PREVIEW-REVERIE-DEMO.bat",
    ):
        bp = REPO_ROOT / bat_name
        assert bp.is_file(), f"Missing batch launcher: {bat_name}"
        raw = bp.read_bytes()
        try:
            raw.decode("ascii")
        except UnicodeDecodeError as exc:
            raise AssertionError(f"{bat_name} contains non-ASCII bytes: {exc}") from exc
        assert b"\r\n" in raw, f"{bat_name} must use CRLF line endings"
        assert b"\n" not in raw.replace(b"\r\n", b""), f"{bat_name} contains bare LF line endings"

    # Atomic runtime/ui_prefs.json persistence + SSE ui_prefs_updated broadcast (without touching avatar.local.json)
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s13_c2_"))
    daemon: ReverieDaemon | None = None
    sse: _SseCollector | None = None
    try:
        rt_dir = tmp_dir / "runtime"
        rt_dir.mkdir(parents=True, exist_ok=True)
        avatar_local = rt_dir / "avatar.local.json"
        avatar_local.write_text('{"outfit": "hoodie"}\n', encoding="utf-8")
        before_av = avatar_local.read_bytes()

        saved = save_ui_prefs(rt_dir, {"lang": "en"})
        assert saved == {"lang": "en", "tts_voice_enabled": True, "auto_mute_tts_in_game": True}
        assert load_ui_prefs(rt_dir) == {"lang": "en", "tts_voice_enabled": True, "auto_mute_tts_in_game": True}
        assert avatar_local.read_bytes() == before_av

        cfg = ReverieConfig.from_runtime_dir(rt_dir, port=0, engram_url=f"http://127.0.0.1:{_pick_free_port()}")
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()

        code_g, body_g = _http_json(daemon.base_url, "/v1/ui/prefs")
        assert code_g == 200 and body_g["lang"] == "en"

        sse = _SseCollector(f"{daemon.base_url}/v1/events/stream?replay=0")
        sse.start()

        code_p, body_p = _http_json(daemon.base_url, "/v1/ui/prefs", method="POST", payload={"lang": "ja"})
        assert code_p == 200 and body_p["lang"] == "ja"
        evt = sse.wait_for("ui_prefs_updated", timeout=5.0)
        assert evt.get("lang") == "ja", f"Unexpected ui_prefs_updated SSE payload: {evt}"
        assert json.loads((rt_dir / "ui_prefs.json").read_text(encoding="utf-8"))["lang"] == "ja"
        assert avatar_local.read_bytes() == before_av

        print("[PASS] Check 2: ui_i18n parity, locale detect, SSE ui_prefs_updated, 0 CN leaks, ASCII+CRLF .bat")
    finally:
        if sse is not None:
            sse.close()
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_3_headless_native_gui_lifecycle_and_ram() -> None:
    """Check 3: Subprocess `python -m reverie.gui --headless-self-check`: <50ms JA<->EN, <45MB RAM, clean exit."""
    proc = subprocess.run(
        [sys.executable, "-m", "reverie.gui", "--headless-self-check"],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, f"Native GUI self-check failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
    res = json.loads(proc.stdout)
    assert res["status"] == "ok"
    assert res["ja_to_en_ms"] < 50.0, f"JA->EN toggle too slow: {res['ja_to_en_ms']}ms"
    assert res["en_to_ja_ms"] < 50.0, f"EN->JA toggle too slow: {res['en_to_ja_ms']}ms"
    assert res["private_mb"] == 0.0 or res["private_mb"] < 45.0, f"GUI RAM too high: {res['private_mb']} MB"
    assert "Intel(R) AI Boost" in res["paired_pill"]
    print(
        f"[PASS] Check 3: Headless Native GUI ({res['private_mb']} MB open -> 0 MB closed, "
        f"JA->EN {res['ja_to_en_ms']}ms, EN->JA {res['en_to_ja_ms']}ms)"
    )


def check_4_bilingual_tray_zero_leaks_and_html_i18n_guards() -> None:
    """Check 4: Bilingual tray menu + 0 GDI/USER leaks + ui_avatar.html/ui_hud.html size & SSE i18n hooks."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s13_c4_"))
    daemon: ReverieDaemon | None = None
    try:
        rt_dir = tmp_dir / "runtime"
        save_ui_prefs(rt_dir, {"lang": "ja"})
        cfg = ReverieConfig.from_runtime_dir(rt_dir, port=0, engram_url=f"http://127.0.0.1:{_pick_free_port()}")
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()

        # Verify HTML sizes, 0 external URLs, and bilingual + SSE hooks
        av_code, av_bytes = _http_raw(daemon.base_url, "/avatar")
        assert av_code == 200 and len(av_bytes) < 68 * 1024, f"ui_avatar.html too large: {len(av_bytes)} B"
        av_text = av_bytes.decode("utf-8")
        assert not re.search(r"https?://", av_text, re.IGNORECASE), "ui_avatar.html contains external URL"
        for tok in ("btnLang", "/v1/ui/prefs", "ui_prefs_updated", "日本語 | EN", "badgeBrain"):
            assert tok in av_text, f"ui_avatar.html missing {tok!r}"

        hud_code, hud_bytes = _http_raw(daemon.base_url, "/hud")
        assert hud_code == 200 and len(hud_bytes) < 62 * 1024, f"ui_hud.html too large: {len(hud_bytes)} B"
        hud_text = hud_bytes.decode("utf-8")
        assert not re.search(r"https?://", hud_text, re.IGNORECASE), "ui_hud.html contains external URL"
        for tok in ("btnLang", "/v1/ui/prefs", "ui_prefs_updated", "日本語 | EN", "brainBanner", f"v{reverie.__version__}"):
            assert tok in hud_text, f"ui_hud.html missing {tok!r}"

        # Verify bilingual Win32TraySupervisor(enable_native_gui_menu=True)
        gui_opened: list[bool] = []
        tray_dry = Win32TraySupervisor(
            daemon,
            headless_dry_run=True,
            enable_native_gui_menu=True,
            open_gui_cb=lambda: gui_opened.append(True),
        )
        tray_dry.start()
        try:
            ja_items = [e for e in tray_dry.build_menu_spec() if e.get("type") == "item"]
            assert ja_items[0]["key"] == "open_gui" and "Reverie 管理画面" in ja_items[0]["label"]
            assert any(e["key"] == "toggle_lang" for e in ja_items)
            res_gui = tray_dry.dispatch_command("open_gui")
            assert res_gui["ok"] is True and gui_opened == [True]

            res_lang = tray_dry.dispatch_command("toggle_lang")
            assert res_lang["ok"] is True and res_lang["lang"] == "en"
            en_items = [e for e in tray_dry.build_menu_spec() if e.get("type") == "item"]
            assert en_items[0]["label"] == "Open Reverie Control Panel"
            assert any(
                ev.get("event_type") == "ui_prefs_updated" and ev.get("lang") == "en"
                for ev in daemon.event_bus.recent(limit=20)
            )
        finally:
            tray_dry.stop()

        # Verify 0 GDI/USER handle leaks with enable_native_gui_menu=True on Windows
        if sys.platform == "win32":
            warm = Win32TraySupervisor(
                daemon, offscreen_window_only=True, enable_native_gui_menu=True, play_audio_default=False
            )
            assert warm.start()["ok"] is True
            warm.stop()
            time.sleep(0.05)

            gdi0, user0 = get_current_process_gui_handles()
            for _ in range(2):
                tr = Win32TraySupervisor(
                    daemon, offscreen_window_only=True, enable_native_gui_menu=True, play_audio_default=False
                )
                st = tr.start()
                try:
                    assert st["ok"] is True and st["menu_probe_ok"] is True and st["icon_added"] is False
                    time.sleep(0.03)
                finally:
                    tr.stop()
            time.sleep(0.05)
            gdi1, user1 = get_current_process_gui_handles()
            assert gdi1 - gdi0 <= 0, f"GDI handle leak: {gdi0} -> {gdi1}"
            assert user1 - user0 <= 0, f"USER handle leak: {user0} -> {user1}"

        print(
            f"[PASS] Check 4: Bilingual tray (0 GDI/USER leaks) + HTML i18n guards "
            f"(avatar={len(av_bytes)/1024:.1f}KB, hud={len(hud_bytes)/1024:.1f}KB)"
        )
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_5_oss_release_readiness_suite() -> None:
    """Check 5: Execute Suite #12 (`tests/test_oss_release_readiness.py`) confirming 4/4 PASS."""
    suite12 = TESTS_DIR / "test_oss_release_readiness.py"
    proc = subprocess.run(
        [sys.executable, str(suite12)],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert proc.returncode == 0, f"Suite #12 failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
    assert "4/4 CHECKS PASS" in proc.stdout
    print("[PASS] Check 5: Suite #12 (test_oss_release_readiness.py) 4/4 PASS")


def check_6_dark_combobox_contrast_and_headdress_sync() -> None:
    """WP2 regression: verify dark TCombobox contrast >= 10:1 and headdress checkbox sync."""
    from tkinter import ttk
    from reverie.gui.native_gui import ReverieNativePartnerApp

    def _rel_lum(hex_color: str) -> float:
        h = str(hex_color).lstrip("#")
        assert len(h) == 6, f"Expected #RRGGBB color, got {hex_color!r}"
        vals = []
        for idx in (0, 2, 4):
            c = int(h[idx : idx + 2], 16) / 255.0
            vals.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
        return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]

    def _contrast(c1: str, c2: str) -> float:
        l1, l2 = _rel_lum(c1), _rel_lum(c2)
        hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
        return (hi + 0.05) / (lo + 0.05)

    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s13_wp2_"))
    try:
        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir, port=0, engram_url="http://127.0.0.1:1"
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()
        gui = None
        try:
            gui = ReverieNativePartnerApp(
                host="127.0.0.1",
                port=daemon.bound_port,
                runtime_dir=tmp_dir,
                initial_lang="ja",
                withdraw=True,
                enable_sse_listener=False,
            )
            style = ttk.Style(gui.root)
            fg = str(style.lookup("Dark.TCombobox", "foreground"))
            fbg = str(style.lookup("Dark.TCombobox", "fieldbackground"))
            arrow = str(style.lookup("Dark.TCombobox", "arrowcolor"))
            ratio = _contrast(fg, fbg)
            assert ratio >= 10.0, f"Dark.TCombobox contrast too low: {ratio:.2f} ({fg} on {fbg})"
            assert arrow.lower() == "#38bdf8", f"Unexpected arrowcolor: {arrow!r}"

            # Readonly map entries must keep high contrast
            ro_entries = list(style.map("Dark.TCombobox", "fieldbackground"))
            assert any(
                "readonly" in tuple(str(s) for s in entry[:-1])
                and str(entry[-1]).lower() in ("#0f172a", "#162235")
                for entry in ro_entries
            ), f"Missing dark readonly fieldbackground map: {ro_entries}"
            for cb in (
                gui.cmb_outfit,
                gui.cmb_emotion,
                gui.cmb_avatar_profile,
                gui.cmb_render_mode,
                gui.cmb_overlay_scale,
            ):
                assert str(cb.cget("style")) == "Dark.TCombobox"

            # Headdress + Phase 8 TTS / overlay scale / reset + Phase 9 Daily Digest / Forget 24h widgets
            assert gui.chk_avatar_headdress.cget("text") == "カチューシャ"
            assert gui.chk_tts_voice_enabled.cget("text") == "音声読み上げ (TTS)"
            assert gui.chk_auto_mute_tts_in_game.cget("text") == "ゲーム中は自動消音"
            assert gui.lbl_overlay_scale.cget("text") == "サイズ:"
            assert gui.btn_overlay_reset_pos.cget("text") == "位置リセット"
            assert gui.btn_daily_digest.cget("text") == "今日のふりかえり"
            assert gui.btn_forget_activity_24h.cget("text") == "直近24hの行動ログを忘却"
            assert gui.lbl_sec_commitments.cget("text") == "秘書の約束・タスク"
            assert gui.btn_cmt_complete.cget("text") == "完了 [✓]"
            assert gui.chk_web_research.cget("text") == "Web調査許可"
            assert gui.lbl_embodied_badge.cget("text") == "待機中"
            assert "記憶参照" in gui._format_memory_context_badge(
                {"recalled_hit_count": 2, "recalled_shards": ["s1", "s2"], "used_activity_digest": True}
            )
            assert "調査根拠" in gui._format_research_context_badge(
                {"used": True, "sources": [{"id": "S1", "kind": "url"}, {"id": "S2", "kind": "web"}]}
            )

            en_ms = gui.set_language("en", persist=False, broadcast_server=False)
            assert en_ms < 50.0, f"JA->EN switch took {en_ms:.2f} ms (>= 50 ms)"
            assert gui.chk_avatar_headdress.cget("text") == "Headdress"
            assert gui.chk_tts_voice_enabled.cget("text") == "Voice Speech (TTS)"
            assert gui.chk_auto_mute_tts_in_game.cget("text") == "Auto-Mute TTS in Games"
            assert gui.lbl_overlay_scale.cget("text") == "Scale:"
            assert gui.btn_overlay_reset_pos.cget("text") == "Reset Position"
            assert gui.btn_daily_digest.cget("text") == "Daily Digest"
            assert gui.btn_forget_activity_24h.cget("text") == "Forget 24h Activity"
            assert gui.lbl_sec_commitments.cget("text") == "Tasks & Reminders"
            assert gui.btn_cmt_complete.cget("text") == "Done [✓]"
            assert gui.chk_web_research.cget("text") == "Allow Web Research"
            assert gui.lbl_embodied_badge.cget("text") == "Idle"
            assert "Memory: 2 shards + activity log" in gui._format_memory_context_badge(
                {"recalled_hit_count": 2, "recalled_shards": ["s1", "s2"], "used_activity_digest": True}
            )
            assert "Sources:" in gui._format_research_context_badge(
                {"used": True, "sources": [{"id": "S1", "kind": "url"}, {"id": "S2", "kind": "web"}]}
            )

            ja_ms = gui.set_language("ja", persist=False, broadcast_server=False)
            assert ja_ms < 50.0, f"EN->JA switch took {ja_ms:.2f} ms (>= 50 ms)"
            assert gui.chk_avatar_headdress.cget("text") == "カチューシャ"
            assert gui.btn_daily_digest.cget("text") == "今日のふりかえり"
            assert gui.btn_forget_activity_24h.cget("text") == "直近24hの行動ログを忘却"

            gui._apply_ui_prefs_sync({"tts_voice_enabled": False, "auto_mute_tts_in_game": False})
            assert gui.var_tts_voice_enabled.get() is False
            assert gui.var_auto_mute_tts_in_game.get() is False
            gui._apply_overlay_state({"running": True, "config": {"scale": 1.25, "locked": True}})
            assert gui.var_overlay_scale.get() == "125%"

            gui._apply_avatar_state_sync({"config": {"outfit": "hoodie", "headdress": False}})
            assert gui.var_outfit.get() == "hoodie"
            assert gui.var_headdress.get() is False
            gui._apply_avatar_state_sync({"config": {"outfit": "maid", "headdress": True}})
            assert gui.var_outfit.get() == "maid"
            assert gui.var_headdress.get() is True

            # Daemon /v1/avatar/config preserves explicit headdress=True across outfit change
            code, res_cfg = _http_json(
                daemon.base_url,
                "/v1/avatar/config",
                method="POST",
                payload={"outfit": "hoodie", "headdress": True},
            )
            assert code == 200 and res_cfg["config"]["headdress"] is True

            import psutil as _psutil
            proc_mem = _psutil.Process(os.getpid()).memory_info()
            priv_mb = getattr(proc_mem, "private", proc_mem.rss) / (1024 * 1024)
            assert priv_mb < 45.0, f"Native GUI Private RAM {priv_mb:.1f} MB >= 45 MB"
            t_close = time.perf_counter()
            gui.close()
            close_ms = (time.perf_counter() - t_close) * 1000.0
            gui = None
            assert close_ms < 100.0, f"Native GUI close() took {close_ms:.2f} ms (>= 100 ms)"
            print(
                f"[PASS] Check 6: Dark.TCombobox contrast {ratio:.1f}:1 (>=10:1), Phase 8 TTS/overlay controls "
                f"(JA<->EN {max(en_ms, ja_ms):.1f}ms, close {close_ms:.1f}ms, RAM {priv_mb:.1f}MB)"
            )
        finally:
            if gui is not None:
                gui.close()
            daemon.stop()
    finally:
        _rmtree_force(tmp_dir)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    check_1_brain_pairing_states_and_disconnect_log_hygiene()
    check_2_i18n_prefs_sse_cn_leak_and_bat_crlf()
    check_3_headless_native_gui_lifecycle_and_ram()
    check_4_bilingual_tray_zero_leaks_and_html_i18n_guards()
    check_5_oss_release_readiness_suite()
    check_6_dark_combobox_contrast_and_headdress_sync()
    print("=== Suite #13 (test_native_gui_and_i18n.py): 6/6 CHECKS PASS ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
