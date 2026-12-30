"""Suite #14: Phase 4.1 (v0.4.1) Silent Read-Only Self-Study, Broad Study-Root Registration,
O(1) Protected/Cache Auto-Skip, Anti-Bias Round-Robin Fair Sampling, C: Drive 100.0 GB Hard-Floor Freeze,
Passive Preference Profiler & Native GUI Tab 3 Memory Inspector verification.

6 deterministic, zero-popup, silent (port=0, play_audio=False, root.withdraw()) checks:
  1. Two-stage C: drive 100.0 GB hard-floor guard (150 GB ABUNDANT -> 108 GB CONSOLIDATE ->
     99.4 GB STORAGE_FLOOR_FREEZE with 0 bytes written on scan_once & sleep/trigger while chat stays 200 OK).
  2. Strict read-only source invariance (bit-identical size/mtime_ns/sha256), direct-target jail vs broad-root
     acceptance (parent containing runtime, <USER_HOME> -> user_home_<hash> with 0 username leak, C:\\ -> drive_c_<hash>),
     full secret & <USER_HOME> scrubbing, private_local .aimod metadata, and O(1) unchanged-file skip.
  3. silent_observer_rom zero-interruption suppression (proposals, proactive TTS, callback gate) +
     P2 -> P0 preemption yield safety (no premature index commit on preempted compile_mod).
  4. Passive PreferenceProfiler synthesis, pinned preference survival, Right-to-Forget (forget_preference
     & forget_study_root -> .trash/ + corpus_file_index purge).
  5. Headless Native GUI Tab 3 Memory & Self-Study inspector, ui_i18n JA==EN parity (0 CN leaks),
     and Suite #12 OSS clean export verification (4/4 PASS).
  6. Broad workspace/home simulation: HTTP 200 OK registration of wide parent containing runtime/, .ssh/,
     AppData/Local/Google/Chrome, .cache/, node_modules/; O(1) subtree auto-skip (0 leaks); fair round-robin
     sampling across 4 project folders on Tick 1 (no alphabetical starvation); subfolder domain profiling.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
TESTS_DIR = REPO_ROOT / "tests"
for _p in (str(SRC_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from reverie.agency.focus_fsm import DEEP_FLOW, IDLE_REVERIE, IMMERSIVE_LOCK, MICRO_PAUSE  # noqa: E402
from reverie.agency.proactive_gate import ProposalCandidate  # noqa: E402
from reverie.config import ReverieConfig  # noqa: E402
from reverie.memory.self_study_config import SelfStudyConfigError, make_root_slug, validate_study_root  # noqa: E402
from reverie.server.daemon import ReverieDaemon  # noqa: E402
from reverie.ui_i18n import STRINGS  # noqa: E402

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


def _pick_closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
        return int(resp.status), json.loads(resp.read().decode("utf-8"))


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int, str]]:
    """Record exact (size_bytes, mtime_ns, sha256) for every regular file under root."""
    out: dict[str, tuple[int, int, str]] = {}
    if not root.exists():
        return out
    for item in sorted(root.rglob("*")):
        if item.is_symlink() or not item.is_file():
            continue
        st = item.stat()
        digest = hashlib.sha256(item.read_bytes()).hexdigest()
        rel = item.relative_to(root).as_posix()
        out[rel] = (int(st.st_size), int(st.st_mtime_ns), digest)
    return out


def _make_daily_journal_mod(managed_mods_dir: Path, mod_id: str, age_days: int = 12) -> Path:
    mod_dir = managed_mods_dir / f"{mod_id}.aimod"
    mod_dir.mkdir(parents=True, exist_ok=True)
    ts = (datetime.now(timezone.utc) - timedelta(days=age_days)).timestamp()
    (mod_dir / "journal.md").write_text(f"# Journal {mod_id}\nSample daily notes.\n", encoding="utf-8")
    (mod_dir / "reverie_meta.json").write_text(
        json.dumps(
            {
                "authored_by": "reverie-core",
                "mod_id": mod_id,
                "lifecycle_tier": "daily_journal",
                "distribution_tier": "private_local",
                "created_at": ts,
                "updated_at": ts,
                "source_episode_ids": [1],
                "importance_score": 0.6,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return mod_dir


def check_1_two_stage_c_drive_hard_floor_freeze() -> None:
    """Check 1: 150 GB ABUNDANT -> 108 GB CONSOLIDATE -> 99.4 GB STORAGE_FLOOR_FREEZE (0 B written, chat 200 OK)."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s14_c1_"))
    daemon: ReverieDaemon | None = None
    try:
        rt_dir = tmp_dir / "runtime"
        study_dir = tmp_dir / "study_docs"
        study_dir.mkdir(parents=True, exist_ok=True)
        (study_dir / "guide.md").write_text("# Architecture Notes\nClean sample content.\n", encoding="utf-8")

        cfg = ReverieConfig.from_runtime_dir(
            rt_dir,
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_port()}",
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()

        # Configure two-stage hard floor: 115.0 GB consolidate, 100.0 GB freeze
        code, cfg_res = _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={
                "enabled": True,
                "disk_min_free_gb": 100.0,
                "disk_consolidate_free_gb": 115.0,
                "vault_budget_mb": 2048.0,
                "enforce_c_drive_floor": True,
                "add_root": str(study_dir),
            },
        )
        assert code == 200 and cfg_res["status"] == "ok"
        assert cfg_res["config"]["disk_min_free_gb"] == 100.0
        assert cfg_res["config"]["disk_consolidate_free_gb"] == 115.0

        # Stage 1: 150.0 GB -> ABUNDANT, ROM scan & sleep cycle succeed
        daemon.telemetry.disk_free_gb_override = 150.0
        snap_150 = daemon.telemetry.sample()
        assert snap_150.storage_tier == "ABUNDANT"
        assert snap_150.storage_freeze_active is False
        assert snap_150.disk_headroom_gb == 50.0

        code_s1, scan_150 = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={})
        assert code_s1 == 200 and scan_150["status"] == "ok"
        assert scan_150["storage_freeze_active"] is False
        assert scan_150["scan"]["processed_files"] == 1

        daemon.db.record_or_extend_episode("code.exe", "guide.md - workspace", "demo_proj", MICRO_PAUSE, 30.0)
        code_sl1, sl_150 = _http_json(daemon.base_url, "/v1/sleep/trigger", method="POST", payload={})
        assert code_sl1 == 200 and sl_150["status"] == "ok"
        assert sl_150["sleep"]["status"] == "ok"

        # Stage 2: 108.0 GB -> CONSOLIDATE (compacts old daily_journal mods while still > 100.0 GB)
        j1 = _make_daily_journal_mod(cfg.managed_mods_dir, "reverie.journal.20261201")
        j2 = _make_daily_journal_mod(cfg.managed_mods_dir, "reverie.journal.20261202")
        daemon.telemetry.disk_free_gb_override = 108.0
        snap_108 = daemon.telemetry.sample()
        assert snap_108.storage_tier == "CONSOLIDATE"
        assert snap_108.storage_freeze_active is False
        gov_108 = daemon.governor.evaluate_storage_and_govern(snap_108)
        assert gov_108["storage_tier"] == "CONSOLIDATE"
        assert not j1.exists() and not j2.exists(), "Old daily journals must compact in CONSOLIDATE (108 GB)"

        # Stage 3: 99.4 GB -> STORAGE_FLOOR_FREEZE (0 bytes written by scan_once & sleep/trigger, chat stays 200 OK!)
        (study_dir / "new_during_freeze.md").write_text("# Should Not Be Written\nFreeze test.\n", encoding="utf-8")
        daemon.db.record_or_extend_episode("code.exe", "freeze_test.py", "freeze_proj", MICRO_PAUSE, 20.0)

        daemon.telemetry.disk_free_gb_override = 99.4
        snap_99 = daemon.telemetry.sample()
        assert snap_99.storage_tier == "STORAGE_FLOOR_FREEZE"
        assert snap_99.storage_freeze_active is True
        assert snap_99.storage_freeze_reason == "disk_below_hard_floor"
        assert snap_99.disk_headroom_gb == -0.6

        mods_before = _snapshot_tree(cfg.managed_mods_dir)
        rom_stage_before = _snapshot_tree(rt_dir / "rom_staging")
        sleep_stage_before = _snapshot_tree(rt_dir / "sleep_staging")

        code_f1, scan_99 = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={})
        assert code_f1 == 200
        assert scan_99["status"] == "frozen_disk_floor"
        assert scan_99["storage_freeze_active"] is True
        assert scan_99["scan"]["bytes_written"] == 0

        code_f2, sl_99 = _http_json(daemon.base_url, "/v1/sleep/trigger", method="POST", payload={})
        assert code_f2 == 200
        assert sl_99["status"] == "frozen_disk_floor"
        assert sl_99["storage_freeze_active"] is True
        assert sl_99["sleep"]["status"] == "frozen_disk_floor"
        assert sl_99["sleep"]["bytes_written"] == 0

        # Confirm 0 new files / 0 new bytes written across managed_mods & staging dirs
        assert _snapshot_tree(cfg.managed_mods_dir) == mods_before, "managed_mods mutated during STORAGE_FLOOR_FREEZE!"
        assert _snapshot_tree(rt_dir / "rom_staging") == rom_stage_before, "rom_staging mutated during freeze!"
        assert _snapshot_tree(rt_dir / "sleep_staging") == sleep_stage_before, "sleep_staging mutated during freeze!"

        # P0 chat remains 100% online during STORAGE_FLOOR_FREEZE
        code_chat, chat_res = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "こんにちは、容量保護中でも会話できる？", "play_audio": False},
        )
        assert code_chat == 200 and chat_res["status"] == "ok" and chat_res.get("reply")

        print("[PASS] Check 1: Two-stage C: 100.0 GB hard-floor freeze (0 B written under 99.4 GB, chat 200 OK)")
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_2_strict_readonly_path_jail_and_secret_scrubbing() -> None:
    """Check 2: Strict read-only invariance, path/symlink/secret/binary jail, full scrub, and O(1) skip."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s14_c2_"))
    daemon: ReverieDaemon | None = None
    try:
        rt_dir = tmp_dir / "runtime"
        study_dir = tmp_dir / "external_study"
        outside_dir = tmp_dir / "outside_secret_area"
        study_dir.mkdir(parents=True, exist_ok=True)
        outside_dir.mkdir(parents=True, exist_ok=True)

        home_str = str(Path.home())
        secret_pw = "supersecret_phase4_pw"
        secret_aws = "".join(("AKIA", "IOSFODNN7EXAMPLE"))
        env_secret = "envleak_phase4_secret_999"

        # (a) clean .md and .py
        (study_dir / "design.md").write_text(
            "# Microkernel Design\n## Memory Socket\nPure-data cartridges stay lightweight.\n",
            encoding="utf-8",
        )
        (study_dir / "helper.py").write_text(
            "def compute_headroom(free_gb: float, floor_gb: float) -> float:\n    return free_gb - floor_gb\n",
            encoding="utf-8",
        )
        # (b) sensitive .md embedding DB_PASSWORD, quoted passphrase with space, AWS/Stripe keys, and local user home path
        quoted_pw = "correct horse battery staple"
        stripe_tok = "".join(("sk", "_live_", "phase4TestToken987654321"))
        (study_dir / "notes_sensitive.md").write_text(
            f'# Deployment Notes\nDB_PASSWORD={secret_pw}\n"password": "{quoted_pw}"\n'
            f"AWS_KEY={secret_aws}\nSTRIPE={stripe_tok}\nLocal path: {home_str}\\projects\\demo\n",
            encoding="utf-8",
        )
        # (c) .env secret file (MUST be skipped)
        (study_dir / ".env").write_text(f"SECRET_KEY={env_secret}\n", encoding="utf-8")
        # (d) binary file with NUL bytes disguised as .txt (MUST be skipped)
        (study_dir / "bin_disguised.txt").write_bytes(b"HEADER\x00\x01\x02BINARY_PAYLOAD_SECRET\x00")
        # (e) escaping symlink to outside_dir (create if OS permits)
        outside_file = outside_dir / "outside.md"
        outside_file.write_text("# OUTSIDE_LEAK_MARKER\nMust never be read.\n", encoding="utf-8")
        symlink_created = False
        try:
            os.symlink(outside_file, study_dir / "escape_link.md")
            symlink_created = True
        except OSError:
            symlink_created = False

        # Verify v0.4.1 direct-target rejection vs broad-root acceptance
        rt_dir.mkdir(parents=True, exist_ok=True)
        (rt_dir / "managed_mods").mkdir(parents=True, exist_ok=True)
        bad_roots: list[Any] = [
            Path("C:\\Windows"),
            rt_dir,
            rt_dir / "managed_mods",
            r"\\localhost\C$\Windows",
            r"\/localhost\C$\Windows",
            "C:",
        ]
        appdata_parent = Path.home() / "AppData"
        if appdata_parent.exists():
            bad_roots.append(appdata_parent)
        ssh_dir = Path.home() / ".ssh"
        if ssh_dir.exists():
            bad_roots.append(ssh_dir)
        # Synthetic symlink/reparse root must be rejected
        sym_root = tmp_dir / "sym_study_root"
        try:
            os.symlink(study_dir, sym_root, target_is_directory=True)
            bad_roots.append(sym_root)
        except OSError:
            pass
        for bad_root in bad_roots:
            if isinstance(bad_root, str) or bad_root.exists() or bad_root.is_symlink():
                try:
                    validate_study_root(bad_root, runtime_dir=rt_dir)
                    raise AssertionError(f"validate_study_root failed to reject {bad_root}")
                except SelfStudyConfigError:
                    pass

        # Broad roots MUST now succeed (parent containing rt_dir, Path.home(), and drive root C:\)
        assert validate_study_root(tmp_dir, runtime_dir=rt_dir) == tmp_dir.resolve()
        home_validated = validate_study_root(Path.home(), runtime_dir=rt_dir)
        assert home_validated == Path.home().resolve()
        home_slug = make_root_slug(Path.home())
        os_user = getpass.getuser().strip().lower()
        assert home_slug.startswith("user_home_"), f"Unexpected home slug: {home_slug}"
        if os_user:
            assert os_user not in home_slug.lower(), f"OS username leaked into home slug: {home_slug}"
            from reverie.memory.rom_corpus_learner import _scrub_rel_path
            scrubbed_rel = _scrub_rel_path(f"Users/{os_user}/Documents/proj/note.md")
            assert os_user not in scrubbed_rel.lower() and scrubbed_rel.startswith("<USER_HOME>/"), (
                f"OS username leaked in rel_path scrub: {scrubbed_rel!r}"
            )
        if Path("C:\\").exists():
            c_validated = validate_study_root(Path("C:\\"), runtime_dir=rt_dir)
            assert c_validated == Path("C:\\").resolve()
            c_slug = make_root_slug(Path("C:\\"))
            assert c_slug.startswith("drive_c_"), f"Unexpected drive slug: {c_slug}"

        # Snapshot every source file BEFORE scan
        src_before = _snapshot_tree(study_dir)
        assert len(src_before) == 5

        cfg = ReverieConfig.from_runtime_dir(
            rt_dir,
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_port()}",
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()
        daemon.telemetry.disk_free_gb_override = 180.0

        code_c, _ = _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={"enabled": True, "disk_min_free_gb": 100.0, "add_root": str(study_dir)},
        )
        assert code_c == 200

        # Scan #1
        code_s1, res1 = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={})
        assert code_s1 == 200 and res1["status"] == "ok"
        assert res1["scan"]["processed_files"] == 3, f"Expected 3 eligible files, got {res1['scan']}"

        # Verify bit-identical source invariance (size, mtime_ns, sha256)
        src_after = _snapshot_tree(study_dir)
        assert src_after == src_before, "ReadOnlyCorpusLearner mutated source directory files or timestamps!"

        # Verify compiled micro-shard .aimod metadata and 0 secret / 0 home path leaks
        slug = make_root_slug(study_dir)
        shard_dirs = sorted(cfg.managed_mods_dir.glob(f"reverie.rom.{slug}*.aimod"))
        assert shard_dirs, f"Expected ROM .aimod shard directory under {cfg.managed_mods_dir} for {slug}"
        for mod_dir in shard_dirs:
            assert mod_dir.is_dir(), f"Expected ROM .aimod directory at {mod_dir}"
            meta = json.loads((mod_dir / "reverie_meta.json").read_text(encoding="utf-8"))
            assert meta["authored_by"] == "reverie-core"
            assert meta["lifecycle_tier"] == "rom_corpus"
            assert meta["distribution_tier"] == "private_local"

        # Scan all generated text files in shard dirs & rom_staging
        generated_texts: list[str] = []
        for folder in (*shard_dirs, rt_dir / "rom_staging"):
            for f in folder.rglob("*"):
                if f.is_file():
                    generated_texts.append(f.read_text(encoding="utf-8", errors="replace"))
        joined = "\n".join(generated_texts)
        for forbidden in (secret_pw, quoted_pw, secret_aws, stripe_tok, env_secret, "BINARY_PAYLOAD_SECRET", "OUTSIDE_LEAK_MARKER"):
            assert forbidden not in joined, f"Forbidden secret/excluded token leaked into output: {forbidden!r}"
        assert home_str.lower() not in joined.lower(), "Raw OS user home path leaked into compiled ROM output!"
        assert "<REDACTED_SECRET>" in joined and "<USER_HOME>" in joined

        # Verify unsafe filename guard on reserved Windows device names & 8.3 shortnames
        assert daemon.rom_learner._is_unsafe_name("CON.txt") is True
        assert daemon.rom_learner._is_unsafe_name("PROGRA~1") is True

        # Scan #2: O(1) unchanged-file skip
        code_s2, res2 = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={})
        assert code_s2 == 200 and res2["status"] == "ok"
        assert res2["scan"]["processed_files"] == 0, f"Expected 0 processed on unchanged rescan: {res2['scan']}"
        assert res2["scan"]["skipped_unchanged"] >= 3

        print(
            f"[PASS] Check 2: Strict read-only invariance + path/secret/binary jail "
            f"(symlink_tested={symlink_created}) + O(1) rescan skip"
        )
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_3_silent_rom_suppression_and_p2_preemption_safety() -> None:
    """Check 3: silent_observer_rom 100% proactive suppression + P2 -> P0 preemption yield without index commit."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s14_c3_"))
    daemon: ReverieDaemon | None = None
    mock_httpd: ThreadingHTTPServer | None = None
    compile_state = {"preempt": True, "calls": 0, "priorities": []}

    class _MockCompileEngram(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return

        def _send(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path in ("/health", "/v1/status"):
                self._send(200, {"status": "ok", "ready": True, "device": "MockNPU", "core_profile": "balanced"})
                return
            if self.path == "/v1/mods/shelf":
                self._send(200, {"status": "ok", "pinned_mods": [], "mods": []})
                return
            self._send(200, {"status": "ok"})

        def do_POST(self) -> None:
            ln = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(ln) if ln > 0 else b"{}"
            body = json.loads(raw.decode("utf-8")) if raw else {}
            if self.path == "/v1/mods/compile":
                compile_state["calls"] += 1
                compile_state["priorities"].append(
                    str(self.headers.get("X-Engram-Priority") or body.get("priority") or "").lower()
                )
                if compile_state["preempt"]:
                    self._send(200, {"status": "preempted", "preempted": True, "reason": "p0_active"})
                    return
                out_dir = Path(str(body.get("out_dir") or ""))
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / "compiled.md").write_text("# Compiled Pure Data Mod\n", encoding="utf-8")
                self._send(200, {"status": "ok", "out_path": str(out_dir), "mod_id": body.get("mod_id")})
                return
            if self.path == "/v1/chat/completions":
                self._send(
                    200,
                    {"choices": [{"message": {"role": "assistant", "content": "明示チャットには通常応答するよ！"}}]},
                )
                return
            self._send(200, {"status": "ok"})

    try:
        mock_httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockCompileEngram)
        mock_httpd.daemon_threads = True
        engram_port = int(mock_httpd.server_address[1])
        threading.Thread(target=mock_httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

        rt_dir = tmp_dir / "runtime"
        study_dir = tmp_dir / "rom_docs"
        study_dir.mkdir(parents=True, exist_ok=True)
        (study_dir / "spec.md").write_text("# Preemption Spec\nMust retry cleanly after yield.\n", encoding="utf-8")

        cfg = ReverieConfig.from_runtime_dir(rt_dir, port=0, engram_url=f"http://127.0.0.1:{engram_port}")
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()
        daemon.telemetry.disk_free_gb_override = 180.0

        # Switch presence_mode to silent_observer_rom
        code_p, pol_res = _http_json(
            daemon.base_url,
            "/v1/policy",
            method="POST",
            payload={"presence_mode": "silent_observer_rom"},
        )
        assert code_p == 200 and pol_res["policy"]["presence_mode"] == "silent_observer_rom"

        # 100% suppression of proactive proposals in ALL focus states
        for state in (MICRO_PAUSE, IDLE_REVERIE, DEEP_FLOW, IMMERSIVE_LOCK):
            cand = ProposalCandidate(
                proposal_id=f"p_{state}",
                category="subtle_stuck_advice",
                title="Test",
                speech_text="Test",
                emotion="gentle",
                utility=1.0,
                confidence=1.0,
                app_exe="code.exe",
                focus_state=state,
            )
            allowed, meta = daemon.presence.can_emit_proactive(cand, bypass_cooldown=True)
            assert allowed is False and meta["reason"] == "silent_observer_rom_suppressed"

        # 100% suppression of proactive TTS
        tts_res = daemon.voice_relay.speak("Proactive hello", focus_state=MICRO_PAUSE, proactive=True, play_audio=False)
        assert tts_res["status"] == "suppressed" and tts_res["reason"] == "silent_observer_rom"

        # 100% suppression of background job callback auto-speech (job stays queued silently)
        job = daemon.dual_brain.registry.create_job("test query", job_kind="deep_research", brief_topic="test")
        daemon.dual_brain.registry.update_job(job["job_id"], state="waiting_callback", result_summary="done")
        daemon.dual_brain.callback_gate.enqueue_completed(job["job_id"])
        ok_cb, reason_cb = daemon.dual_brain.callback_gate.can_deliver_voice(focus_state=MICRO_PAUSE)
        assert ok_cb is False and reason_cb == "silent_observer_rom_suppressed"
        assert daemon.dual_brain.callback_gate.poll_callbacks(focus_state=MICRO_PAUSE) == []
        assert daemon.dual_brain.callback_gate.pending_count() == 1

        # Explicit user POST /v1/chat remains 100% responsive
        code_c, chat_res = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "ROMモードでも返事してくれる？", "play_audio": False},
        )
        assert code_c == 200 and "通常応答" in chat_res["reply"]

        # Preemption safety: preempted P2 compile yields cleanly WITHOUT committing index
        _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={"enabled": True, "disk_min_free_gb": 100.0, "add_root": str(study_dir)},
        )
        code_pre, res_pre = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={})
        assert code_pre == 200
        assert res_pre["status"] == "preempted_deferred"
        assert res_pre["scan"]["preempted"] is True
        assert "p2" in compile_state["priorities"]
        _, st_pre = _http_json(daemon.base_url, "/v1/self_study/status")
        assert st_pre["total_indexed_files"] == 0, "Preempted compile must NOT prematurely commit corpus_file_index!"

        # Next tick without preemption succeeds and commits cleanly
        compile_state["preempt"] = False
        code_ok, res_ok = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={})
        assert code_ok == 200 and res_ok["status"] == "ok"
        assert res_ok["scan"]["processed_files"] == 1
        _, st_ok = _http_json(daemon.base_url, "/v1/self_study/status")
        assert st_ok["total_indexed_files"] == 1

        print("[PASS] Check 3: silent_observer_rom 100% proactive suppression + P2->P0 preemption retry safety")
    finally:
        if mock_httpd is not None:
            mock_httpd.shutdown()
            mock_httpd.server_close()
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_4_preference_profiler_and_right_to_forget() -> None:
    """Check 4: PreferenceProfiler synthesis, pinned survival, forget_preference & forget_study_root."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s14_c4_"))
    daemon: ReverieDaemon | None = None
    try:
        rt_dir = tmp_dir / "runtime"
        study_dir = tmp_dir / "research_notes"
        study_dir.mkdir(parents=True, exist_ok=True)
        (study_dir / "kernel.md").write_text("# Engram Kernel\nMemory socket study notes.\n", encoding="utf-8")

        cfg = ReverieConfig.from_runtime_dir(
            rt_dir,
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_port()}",
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()
        daemon.telemetry.disk_free_gb_override = 200.0

        # Populate synthetic non-invasive metadata
        daemon.db.record_or_extend_episode("code.exe", "daemon.py - reverie-core", "reverie-core", DEEP_FLOW, 600.0)
        daemon.db.record_or_extend_episode("obsidian.exe", "notes.md", "research", MICRO_PAUSE, 240.0)
        for _ in range(4):
            daemon.db.record_presence_engagement("game.exe", IMMERSIVE_LOCK, engaged=True)
        for _ in range(4):
            daemon.db.record_presence_engagement("code.exe", DEEP_FLOW, engaged=False)

        _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={"enabled": True, "disk_min_free_gb": 100.0, "add_root": str(study_dir)},
        )
        code_sc, sc_res = _http_json(
            daemon.base_url,
            "/v1/self_study/scan_once",
            method="POST",
            payload={"crystallize_preferences": True},
        )
        assert code_sc == 200 and sc_res["status"] == "ok"

        # Verify synthesized preferences & private_local .aimod
        code_g, prefs_res = _http_json(daemon.base_url, "/v1/memory/preferences")
        assert code_g == 200 and prefs_res["status"] == "ok"
        keys = {p["pref_key"] for p in prefs_res["preferences"]}
        assert "workflow.top_apps" in keys
        assert "schedule.focus_peak_hours" in keys
        assert "topic.active_domains" in keys
        assert any(k.startswith("interaction.app_presence_") for k in keys)

        pref_mod_dir = cfg.managed_mods_dir / "reverie.persona.user_preferences.aimod"
        assert pref_mod_dir.is_dir(), "Expected reverie.persona.user_preferences.aimod"
        pref_meta = json.loads((pref_mod_dir / "reverie_meta.json").read_text(encoding="utf-8"))
        assert pref_meta["authored_by"] == "reverie-core"
        assert pref_meta["lifecycle_tier"] == "preference_profile"
        assert pref_meta["distribution_tier"] == "private_local"

        # Pin a custom preference via POST /v1/memory/preferences/upsert -> survives refresh
        code_u, up_res = _http_json(
            daemon.base_url,
            "/v1/memory/preferences/upsert",
            method="POST",
            payload={
                "pref_key": "workflow.top_apps",
                "category": "workflow",
                "display_label": "Primary Tools",
                "pref_value": "Pinned Custom Editor",
                "pinned": True,
            },
        )
        assert code_u == 200 and up_res["preference"]["pinned"] == 1
        daemon.preference_profiler.refresh_profile(crystallize_mod=False)
        pinned_row = daemon.db.get_preference("workflow.top_apps")
        assert pinned_row is not None and pinned_row["pref_value"] == "Pinned Custom Editor"

        # Forget a preference via POST /v1/memory/preferences/forget
        code_fp, fp_res = _http_json(
            daemon.base_url,
            "/v1/memory/preferences/forget",
            method="POST",
            payload={"pref_key": "schedule.focus_peak_hours"},
        )
        assert code_fp == 200 and fp_res["deleted"] is True
        assert daemon.db.get_preference("schedule.focus_peak_hours") is None
        daemon.preference_profiler.refresh_profile(crystallize_mod=False)
        assert daemon.db.get_preference("schedule.focus_peak_hours") is None, "Forgotten preference must not resurrect!"

        # Forget study root via POST /v1/self_study/forget_root -> moves all .aimod shards to .trash/ & purges index
        slug = make_root_slug(study_dir)
        rom_shards = sorted(cfg.managed_mods_dir.glob(f"reverie.rom.{slug}*.aimod"))
        assert rom_shards and all(p.is_dir() for p in rom_shards)
        code_fr, fr_res = _http_json(
            daemon.base_url,
            "/v1/self_study/forget_root",
            method="POST",
            payload={"root": str(study_dir), "remove_config": True},
        )
        assert code_fr == 200 and fr_res["status"] == "ok"
        assert not list(cfg.managed_mods_dir.glob(f"reverie.rom.{slug}*.aimod")), (
            "Forgotten ROM .aimod shards must be moved out of managed_mods/"
        )
        trash_names = [t["name"] for t in daemon.governor.list_trash_mods()]
        assert any(f"reverie.rom.{slug}" in name for name in trash_names), f"Expected ROM mod in .trash/: {trash_names}"
        assert daemon.db.list_corpus_files(root_slug=slug) == []
        assert str(study_dir.resolve()) not in daemon.self_study_config.study_roots

        print("[PASS] Check 4: PreferenceProfiler + pinned survival + Right-to-Forget (preference & study root)")
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_5_native_gui_tab3_i18n_and_oss_export() -> None:
    """Check 5: ui_i18n JA==EN parity (0 CN leaks), headless Native GUI Tab 3 self-check, & Suite #12 4/4 PASS."""
    assert set(STRINGS["ja"]) == set(STRINGS["en"]), "ui_i18n JA/EN key mismatch!"
    for required_key in (
        "mode_rom_study",
        "tray_presence_rom",
        "sec_disk_floor",
        "lbl_disk_floor_meter",
        "badge_floor_ready",
        "badge_floor_consolidate",
        "badge_floor_freeze",
        "sec_self_study",
        "lbl_self_study_hint",
        "btn_add_study_root",
        "btn_forget_root",
        "btn_scan_now",
        "sec_preferences",
        "btn_forget_pref",
    ):
        assert required_key in STRINGS["ja"] and required_key in STRINGS["en"], f"Missing i18n key: {required_key}"

    scan_files = [
        REPO_ROOT / "src" / "reverie" / "ui_i18n.py",
        REPO_ROOT / "src" / "reverie" / "gui" / "native_gui.py",
        REPO_ROOT / "src" / "reverie" / "memory" / "self_study_config.py",
        REPO_ROOT / "src" / "reverie" / "memory" / "rom_corpus_learner.py",
        REPO_ROOT / "src" / "reverie" / "memory" / "preference_profiler.py",
        REPO_ROOT / "src" / "reverie" / "server" / "ui_hud.html",
        REPO_ROOT / "README.md",
        REPO_ROOT / "README.ja.md",
    ]
    for p in scan_files:
        txt = p.read_text(encoding="utf-8")
        for ch in _FORBIDDEN_CN_CHARS:
            assert ch not in txt, f"Simplified-CN char {ch!r} leaked in {p.relative_to(REPO_ROOT)}"

    # Headless Native GUI Tab 3 self-check
    proc_gui = subprocess.run(
        [sys.executable, "-m", "reverie.gui", "--headless-self-check"],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc_gui.returncode == 0, f"Native GUI self-check failed:\n{proc_gui.stdout}\n{proc_gui.stderr}"
    gui_res = json.loads(proc_gui.stdout)
    assert gui_res["status"] == "ok"
    assert gui_res["tab3_ja"] == "記憶・自己学習"
    assert gui_res["tab3_en"] == "Memory & Self-Study"
    assert "100.0 GB" in gui_res["disk_floor_meter"]
    assert gui_res["private_mb"] == 0.0 or gui_res["private_mb"] < 45.0

    # Suite #12 OSS Release Readiness (4/4 PASS)
    proc_oss = subprocess.run(
        [sys.executable, str(TESTS_DIR / "test_oss_release_readiness.py")],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert proc_oss.returncode == 0, f"Suite #12 failed:\n{proc_oss.stdout}\n{proc_oss.stderr}"
    assert "4/4 CHECKS PASS" in proc_oss.stdout

    print(
        f"[PASS] Check 5: Native GUI Tab 3 ({gui_res['private_mb']} MB, JA<->EN "
        f"{gui_res['ja_to_en_ms']}/{gui_res['en_to_ja_ms']}ms) + i18n parity + Suite #12 OSS export 4/4 PASS"
    )


def check_6_broad_workspace_auto_skip_and_round_robin_fair_sampling() -> None:
    """Check 6: Broad workspace containing runtime/.ssh/AppData/.cache/node_modules -> HTTP 200 OK,
    O(1) protected/cache auto-skip (0 leaks), anti-bias round-robin across 4 projects on Tick 1,
    and subfolder domain extraction in PreferenceProfiler.
    """
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s14_c6_"))
    daemon: ReverieDaemon | None = None
    try:
        wide_workspace = tmp_dir / "wide_workspace"
        rt_dir = wide_workspace / "reverie-core" / "runtime"
        rt_dir.mkdir(parents=True, exist_ok=True)

        # Protected & heavy cache subtrees INSIDE wide_workspace (must be O(1) auto-skipped)
        (wide_workspace / ".ssh").mkdir(parents=True, exist_ok=True)
        (wide_workspace / ".ssh" / "id_rsa").write_text("PRIVATE_SSH_MARKER\n", encoding="utf-8")
        (wide_workspace / ".ssh" / "notes.md").write_text("# PRIVATE_SSH_MARKER\n", encoding="utf-8")

        chrome_dir = wide_workspace / "AppData" / "Local" / "Google" / "Chrome"
        chrome_dir.mkdir(parents=True, exist_ok=True)
        (chrome_dir / "Login Data").write_text("CHROME_SECRET_MARKER\n", encoding="utf-8")
        (chrome_dir / "profile.md").write_text("# CHROME_SECRET_MARKER\n", encoding="utf-8")

        cache_dir = wide_workspace / ".cache" / "pip"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "wheel.txt").write_text("CACHE_NOISE_MARKER\n", encoding="utf-8")

        nm_dir = wide_workspace / "node_modules" / "pkg"
        nm_dir.mkdir(parents=True, exist_ok=True)
        (nm_dir / "index.js").write_text("export const x = 'NODE_NOISE_MARKER';\n", encoding="utf-8")

        # 4 sibling project directories: alpha_heavy has 10 files; beta/gamma/delta have 2 each
        alpha_dir = wide_workspace / "alpha_heavy"
        alpha_dir.mkdir(parents=True, exist_ok=True)
        for i in range(1, 11):
            (alpha_dir / f"a{i:02d}.md").write_text(f"# Alpha Doc {i}\nHeavy folder content {i}.\n", encoding="utf-8")

        for proj_name, ext in (("beta_notes", ".md"), ("gamma_code", ".py"), ("delta_design", ".md")):
            pdir = wide_workspace / proj_name
            pdir.mkdir(parents=True, exist_ok=True)
            for idx in (1, 2):
                body = (
                    f"def {proj_name}_fn_{idx}():\n    return {idx}\n"
                    if ext == ".py"
                    else f"# {proj_name} doc {idx}\nSample notes for {proj_name}.\n"
                )
                (pdir / f"file_{idx}{ext}").write_text(body, encoding="utf-8")

        cfg = ReverieConfig.from_runtime_dir(
            rt_dir,
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_port()}",
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()
        daemon.telemetry.disk_free_gb_override = 200.0

        # Register wide_workspace (which contains daemon's own rt_dir!) with max_files_per_tick=4 -> HTTP 200 OK
        code_cfg, cfg_res = _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={
                "enabled": True,
                "disk_min_free_gb": 100.0,
                "max_files_per_tick": 4,
                "add_root": str(wide_workspace),
            },
        )
        assert code_cfg == 200 and cfg_res["status"] == "ok", f"Wide workspace rejected: {code_cfg} {cfg_res}"

        # Tick 1: assert 4 files processed, >=4 dirs pruned, and 1 file from each of the 4 project folders!
        code_s1, scan_res = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={})
        assert code_s1 == 200 and scan_res["status"] == "ok"
        scan = scan_res["scan"]
        assert scan["processed_files"] == 4, f"Expected 4 files processed on Tick 1, got {scan}"
        assert scan["pruned_dirs"] >= 4, f"Expected pruned_dirs >= 4, got {scan}"
        assert scan["buckets_sampled"] == 4, f"Expected 4 distinct buckets sampled, got {scan}"

        slug = make_root_slug(wide_workspace)
        indexed = daemon.db.list_corpus_files(root_slug=slug, limit=100)
        assert len(indexed) == 4, f"Expected 4 indexed rows, got {len(indexed)}"
        top_folders = {str(row["rel_path"]).split("/")[0] for row in indexed}
        expected_folders = {"alpha_heavy", "beta_notes", "gamma_code", "delta_design"}
        assert top_folders == expected_folders, (
            f"Round-robin fairness failed! Expected {expected_folders}, got {top_folders} "
            f"(rel_paths={[r['rel_path'] for r in indexed]})"
        )

        # Assert 0 secret/cache markers leaked into DB, rom_staging, or managed_mods
        inspect_blobs: list[str] = [json.dumps(indexed, ensure_ascii=False)]
        for folder in (rt_dir / "rom_staging", cfg.managed_mods_dir):
            if folder.exists():
                for f in folder.rglob("*"):
                    if f.is_file():
                        inspect_blobs.append(f.read_text(encoding="utf-8", errors="replace"))
        joined = "\n".join(inspect_blobs)
        for marker in ("PRIVATE_SSH_MARKER", "CHROME_SECRET_MARKER", "CACHE_NOISE_MARKER", "NODE_NOISE_MARKER"):
            assert marker not in joined, f"Protected/cache marker leaked into learned data: {marker}"

        # Refresh PreferenceProfiler -> assert subfolder domains extracted into topic.active_domains
        prof_res = daemon.preference_profiler.refresh_profile(crystallize_mod=False)
        assert prof_res["status"] == "ok"
        domains_row = daemon.db.get_preference("topic.active_domains")
        assert domains_row is not None, "Expected topic.active_domains preference row"
        domains_val = str(domains_row["pref_value"])
        for proj in expected_folders:
            assert proj in domains_val, f"Expected project domain {proj!r} in topic.active_domains={domains_val!r}"
        os_user = getpass.getuser().strip().lower()
        if os_user:
            assert os_user not in domains_val.lower(), f"OS username leaked into topic.active_domains: {domains_val!r}"

        print(
            f"[PASS] Check 6: Broad workspace HTTP 200 + O(1) auto-skip (pruned_dirs={scan['pruned_dirs']}) "
            f"+ Tick-1 fair round-robin ({sorted(top_folders)}) + subfolder domain profiling"
        )
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    check_1_two_stage_c_drive_hard_floor_freeze()
    check_2_strict_readonly_path_jail_and_secret_scrubbing()
    check_3_silent_rom_suppression_and_p2_preemption_safety()
    check_4_preference_profiler_and_right_to_forget()
    check_5_native_gui_tab3_i18n_and_oss_export()
    check_6_broad_workspace_auto_skip_and_round_robin_fair_sampling()
    print("=== Suite #14 (test_rom_study_and_disk_floor.py): 6/6 CHECKS PASS ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
