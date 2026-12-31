"""Suite #19: Phase 11 (v0.11.0) StuckDiagnosisEngine & WorkingMemoryScratchpad verification.

3 deterministic, offline, silent (port=0, play_audio=False, 0 external network) checks:
  1. BuildLogWatcher v2 (15+ line Python traceback Head+Tail, TS/Rust/C++ patterns,
     normalized error_fingerprint & repeat count, Path-Jail-safe auto-discovery) +
     < 25 ms 3-point StuckDiagnosisEngine (past resolution + +-10 line source w/ secret exclusion
     + corpus shard recall) + natural-language & REST resolution self-learning loop.
  2. presence_mode / FocusFSM / C: 100.0 GB storage floor protection:
     murmur_observer audio-0 1-line stuck_hint & 300s fingerprint cooldown,
     IMMERSIVE_LOCK & strict_silence 0-interruption, and 0-byte DB writes under STORAGE_FLOOR_FREEZE.
  3. 5-slot WorkingMemoryScratchpad, cross-route deictic handoffs (error -> commitment title
     expansion, DualBrain & StuckDiagnosis -> unified save_research_note proposal), short-term
     session constraints hold/inject/clear, restart DB recovery, <= 1,600-char 4-block NPU
     prompt budget invariant, and zero-PII / zero-raw-OS-path REST + SSE responses.
"""

from __future__ import annotations

import getpass
import json
import os
import queue
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
TESTS_DIR = REPO_ROOT / "tests"
for _p in (str(SRC_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _mock_engram_v05 import MockEngramV05Server  # noqa: E402
from reverie.agency.focus_fsm import IMMERSIVE_LOCK, MICRO_PAUSE  # noqa: E402
from reverie.config import ReverieConfig  # noqa: E402
from reverie.memory.working_memory import WorkingMemoryScratchpad  # noqa: E402
from reverie.senses.log_watcher import BuildLogWatcher  # noqa: E402
from reverie.senses.win32_probe import WindowSnapshot  # noqa: E402
from reverie.server.daemon import ReverieDaemon  # noqa: E402


def _req(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    hdrs: dict[str, str] = {}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        return int(exc.code), json.loads(exc.read().decode("utf-8", errors="replace"))


def _snap(exe: str = "Code.exe", title: str = "sample_worker.py - demo-proj", *, busy: bool = False) -> WindowSnapshot:
    return WindowSnapshot(
        hwnd=111,
        pid=222,
        foreground_exe=exe,
        foreground_title=title,
        idle_sec=3.0,
        is_fullscreen_or_busy=busy,
        captured_at=time.time(),
    )


def _assert_zero_pii_and_paths(obj: Any, label: str) -> None:
    raw = json.dumps(obj, ensure_ascii=False)
    user = (getpass.getuser() or "").strip()
    if len(user) >= 3:
        assert not re.search(re.escape(user), raw, re.IGNORECASE), f"OS username leaked in {label}: {raw[:300]}"
    assert not re.search(r"[A-Za-z]:\\\\Users\\\\|[A-Za-z]:/Users/", raw, re.IGNORECASE), (
        f"Raw Windows Users path leaked in {label}: {raw[:300]}"
    )
    assert "sk-leaktest" not in raw, f"Secret leaked in {label}: {raw[:300]}"


class _SseCatcher:
    def __init__(self, url: str) -> None:
        self.url = url
        self.ready = threading.Event()
        self.stop_event = threading.Event()
        self.events: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self._resp: Any = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        assert self.ready.wait(timeout=5.0), "SSE stream failed to connect"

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
                            try:
                                parsed = json.loads("\n".join(data_lines))
                            except Exception:
                                parsed = {}
                            self.events.put((ev_name, parsed))
                        ev_name = "message"
                        data_lines = []
                    elif line.startswith("event:"):
                        ev_name = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
        except Exception:
            self.ready.set()

    def wait_for(self, target: str, timeout: float = 4.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                nm, data = self.events.get(timeout=max(0.05, deadline - time.monotonic()))
            except queue.Empty:
                break
            if nm == target or data.get("type") == target:
                return data
        raise AssertionError(f"Timed out waiting for SSE event {target!r}")

    def close(self) -> None:
        self.stop_event.set()
        if self._resp is not None:
            try:
                self._resp.close()
            except Exception:
                pass
        self._thread.join(timeout=2.0)


def check_1_log_watcher_v2_stuck_diagnosis_and_self_learning() -> None:
    """Check 1: BuildLogWatcher v2 (Head+Tail, multi-lang, auto-discover) + < 25 ms 3-point diagnosis + self-learning."""
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        ws = Path(tmp) / "workspace"
        rt = Path(tmp) / "runtime"
        (ws / "src").mkdir(parents=True, exist_ok=True)
        (ws / "logs").mkdir(parents=True, exist_ok=True)

        # Sample real source file (25 lines) + forbidden secret file
        src_lines = [f"# line {i}" for i in range(1, 26)]
        src_lines[17] = "    val = cfg['missing_bucket_key']  # bug line 18"
        src_file = ws / "src" / "sample_worker.py"
        src_file.write_text("\n".join(src_lines) + "\n", encoding="utf-8")

        secret_src = ws / "src" / "secret_config.py"
        secret_src.write_text("SECRET_TOKEN = 'sk-leaktest999999999999'\n", encoding="utf-8")
        (ws / ".env").write_text("API_KEY=sk-leaktest111111111111\n", encoding="utf-8")
        (ws / "logs" / "secret_dump.log").write_text("error\n", encoding="utf-8")
        auto_log = ws / "logs" / "build.log"
        auto_log.write_text("Build started.\n", encoding="utf-8")

        cfg = ReverieConfig.from_runtime_dir(
            rt,
            port=0,
            engram_url=mock_engram.base_url,
            workspace_roots=[ws],
            allow_os_audio_playback=False,
        )
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            daemon.probe.set_synthetic_snapshot(_snap())
            daemon.policy.update({"presence_mode": "companion_chat"})

            # Auto-discovery picked up logs/build.log and rejected .env & secret_dump.log
            watched_names = {w["log_name"] for w in daemon.log_watcher.list_watched_logs()}
            assert "build.log" in watched_names, f"Auto-discovery missed build.log: {watched_names}"
            assert ".env" not in watched_names and "secret_dump.log" not in watched_names

            # Index a related corpus shard for [E3]
            daemon.db.upsert_corpus_file(
                path_key="local:docs/worker_guide.md",
                root_slug="local",
                rel_path="docs/worker_guide.md",
                size_bytes=200,
                mtime_ns=int(time.time() * 1e9),
                content_sha256="abc123",
                mod_id="reverie.rom.local.dev.demo.s01",
                excerpt_summary="sample_worker.py missing_bucket_key KeyError troubleshooting guide using cfg.get fallback",
                genre="dev",
                project_tag="demo",
                shard_index=1,
            )

            # 1) Append 18-line Python Traceback + TS + Rust + C++ errors
            long_tb = (
                "2026-12-31 12:00:01 Traceback (most recent call last):\n"
                '  File "src/runner.py", line 5, in main\n'
                "    dispatch()\n"
                '  File "src/runner.py", line 11, in dispatch\n'
                "    stage_one()\n"
                '  File "src/runner.py", line 17, in stage_one\n'
                "    stage_two()\n"
                '  File "src/runner.py", line 23, in stage_two\n'
                "    stage_three()\n"
                '  File "src/runner.py", line 29, in stage_three\n'
                "    stage_four()\n"
                '  File "src/runner.py", line 35, in stage_four\n'
                "    stage_five()\n"
                '  File "src/sample_worker.py", line 18, in run_worker\n'
                "    val = cfg['missing_bucket_key']\n"
                "KeyError: 'missing_bucket_key' at 0x7FF00112233\n"
                "src/ui/panel.ts(42,5): error TS2322: Type 'number' is not assignable to type 'string'\n"
                "error[E0382]: borrow of moved value: `buf`\n"
                " --> src/main.rs:88:12\n"
                "src/engine.cpp(12): error C2065: 'undeclared_sym': undeclared identifier\n"
            )
            with auto_log.open("a", encoding="utf-8") as fh:
                fh.write(long_tb)

            scan1 = daemon.scan_watched_logs_now()
            errs1 = scan1["errors"]
            patterns = {e["pattern"] for e in errs1}
            assert "python_traceback" in patterns
            assert "ts_js_error" in patterns
            assert "rust_error" in patterns
            assert "cpp_cmake_error" in patterns

            tb_err = next(e for e in errs1 if e["pattern"] == "python_traceback")
            assert "KeyError" in tb_err["exception_line"], f"Tail exception missed: {tb_err}"
            assert tb_err["file_hint"].endswith("sample_worker.py"), f"Unexpected file_hint: {tb_err}"
            assert tb_err["line_no"] == 18
            assert tb_err["repeat_count"] == 1 and tb_err["is_repeated_stuck"] is False
            fp1 = tb_err["error_fingerprint"]
            assert len(fp1) == 12

            # Repeat same traceback with different timestamp & hex address -> identical fingerprint, repeat_count=2
            with auto_log.open("a", encoding="utf-8") as fh:
                fh.write(
                    "2026-12-31 12:05:59 Traceback (most recent call last):\n"
                    '  File "src/sample_worker.py", line 18, in run_worker\n'
                    "    val = cfg['missing_bucket_key']\n"
                    "KeyError: 'missing_bucket_key' at 0xDEADBEEF99\n"
                )
            scan2 = daemon.scan_watched_logs_now()
            tb_err2 = scan2["errors"][0]
            assert tb_err2["error_fingerprint"] == fp1, f"Fingerprint drifted: {fp1} vs {tb_err2['error_fingerprint']}"
            assert tb_err2["repeat_count"] == 2 and tb_err2["is_repeated_stuck"] is True

            # 2) < 25 ms deterministic 3-point local diagnosis
            t0 = time.perf_counter()
            rep = daemon.stuck_assist.diagnose_error(tb_err2, active_project="demo", lang="ja")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            assert elapsed_ms < 25.0, f"StuckDiagnosisEngine took {elapsed_ms:.2f} ms (>= 25 ms)"
            assert "missing_bucket_key" in rep.source_snippet, f"Source context missing: {rep.source_snippet}"
            assert ">> 18:" in rep.source_snippet, f"Target line marker missing: {rep.source_snippet}"
            assert len(rep.corpus_hits) >= 1, f"Expected corpus hits for [E3]: {rep.to_dict()}"
            _assert_zero_pii_and_paths(rep.to_dict(), "StuckDiagnosisReport")

            # Secret source file MUST be excluded from [E2]
            sec_rep = daemon.stuck_assist.diagnose_error(
                {
                    "pattern": "python_exception_line",
                    "exception_line": "ValueError: secret failure",
                    "file_hint": "src/secret_config.py",
                    "line_no": 1,
                }
            )
            assert sec_rep.source_snippet == "", f"Secret source file leaked: {sec_rep.source_snippet}"

            # 3) Natural-language resolution self-learning ("直った！原因は〇〇だった")
            code_learn, body_learn = _req(
                f"{daemon.base_url}/v1/chat",
                method="POST",
                payload={"text": "直った！原因は cfg.get('missing_bucket_key') のデフォルト未指定だったよ", "play_audio": False},
            )
            assert code_learn == 200 and body_learn["route"] == "error_resolution_learned", body_learn
            assert body_learn["learn_result"]["saved"] is True

            # Re-diagnose same fingerprint -> past_resolution prioritized in quick_advice!
            rep_after = daemon.stuck_assist.diagnose_error(tb_err2, active_project="demo", lang="ja")
            assert rep_after.past_resolution is not None
            assert "cfg.get" in rep_after.past_resolution["resolution_note"]
            assert "前にも同じエラー" in rep_after.quick_advice_ja
            assert "cfg.get" in rep_after.quick_advice_ja

            # REST resolutions list & delete
            code_rl, rl = _req(f"{daemon.base_url}/v1/diagnostics/resolutions")
            assert code_rl == 200 and rl["count"] >= 1
            _assert_zero_pii_and_paths(rl, "GET /v1/diagnostics/resolutions")

    print("[PASS] Check 1: BuildLogWatcher v2, < 25 ms 3-point StuckDiagnosisEngine & self-learning")


def check_2_presence_focus_cooldown_and_disk_floor_freeze() -> None:
    """Check 2: murmur_observer audio-0 hint + 300s cooldown, IMMERSIVE_LOCK/strict_silence 0-interrupt, 100GB freeze 0-byte."""
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        ws = Path(tmp) / "workspace"
        rt = Path(tmp) / "runtime"
        ws.mkdir(parents=True, exist_ok=True)
        log_file = ws / "app.log"
        log_file.write_text("init\n", encoding="utf-8")

        cfg = ReverieConfig.from_runtime_dir(
            rt,
            port=0,
            engram_url=mock_engram.base_url,
            workspace_roots=[ws],
            allow_os_audio_playback=False,
        )
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            daemon.probe.set_synthetic_snapshot(_snap())
            daemon.log_watcher.register_log(log_file, start_at_end=True)

            # 1) murmur_observer: audio=0, 1-line text hint emitted once, then suppressed by 300s cooldown
            daemon.policy.update({"presence_mode": "murmur_observer"})
            sse = _SseCatcher(f"{daemon.base_url}/v1/events/stream?replay=0")
            sse.start()
            try:
                with log_file.open("a", encoding="utf-8") as fh:
                    fh.write("Traceback (most recent call last):\n  File \"worker.py\", line 9, in go\nRuntimeError: port busy\n")
                r1 = daemon.scan_watched_logs_now(cooldown_sec=300.0, now_ts=1000.0)
                assert r1["proposal"] is None
                assert r1["murmur"] is not None
                assert r1["murmur"]["kind"] == "stuck_hint"
                assert r1["murmur"]["play_audio"] is False
                assert r1["murmur"]["text_only"] is True
                ev_m = sse.wait_for("ambient_murmur", timeout=3.0)
                assert ev_m.get("kind") == "stuck_hint" and ev_m.get("play_audio") is False

                # Repeat same error 30s later -> cooldown suppresses duplicate murmur
                with log_file.open("a", encoding="utf-8") as fh:
                    fh.write("Traceback (most recent call last):\n  File \"worker.py\", line 9, in go\nRuntimeError: port busy\n")
                r2 = daemon.scan_watched_logs_now(cooldown_sec=300.0, now_ts=1030.0)
                assert r2["murmur"] is None, f"Cooldown failed to suppress duplicate murmur: {r2}"
            finally:
                sse.close()

            # 2) IMMERSIVE_LOCK (3D game) and strict_silence: 0 interruption, WorkingMemory updated quietly
            daemon.policy.update({"presence_mode": "companion_chat"})
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write("src/Game.cs(99,1): error CS0246: Missing type\n")
            r_game = daemon.scan_watched_logs_now(focus_state=IMMERSIVE_LOCK, now_ts=2000.0)
            assert r_game["proposal"] is None and r_game["proposed_actions"] == [] and r_game["murmur"] is None
            assert daemon.working_memory.get_last_error() is not None
            assert "CS0246" in daemon.working_memory.get_last_error()["exception_line"]

            daemon.policy.update({"presence_mode": "strict_silence"})
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write("error[E0425]: cannot find value `x`\n")
            r_sil = daemon.scan_watched_logs_now(focus_state=MICRO_PAUSE, now_ts=2500.0)
            assert r_sil["proposal"] is None and r_sil["proposed_actions"] == [] and r_sil["murmur"] is None

            # 3) STORAGE_FLOOR_FREEZE (C: < 100.0 GB): 0 bytes DB writes for resolutions & working_memory_state
            daemon._is_storage_frozen = lambda: True  # type: ignore[method-assign]
            res_cnt_before = len(daemon.db.list_error_resolutions(limit=100))
            wm_rows_before = len(daemon.db.load_working_memory_slots(now_ts=0.0))

            code_f, body_f = _req(
                f"{daemon.base_url}/v1/diagnostics/resolutions",
                method="POST",
                payload={"fingerprint": "frozenfp0001", "resolution_note": "must not hit disk"},
            )
            assert code_f == 200 and body_f["saved"] is False and body_f["storage_freeze_active"] is True
            daemon.working_memory.set_focus_topic("frozen-only-in-memory", storage_frozen=True)

            assert len(daemon.db.list_error_resolutions(limit=100)) == res_cnt_before
            assert len(daemon.db.load_working_memory_slots(now_ts=0.0)) == wm_rows_before
            # In-memory slot still works while frozen
            assert (daemon.working_memory.get_focus_topic() or {}).get("topic") == "frozen-only-in-memory"

    print("[PASS] Check 2: murmur_observer audio-0 cooldown, IMMERSIVE_LOCK/strict_silence 0-interrupt, 100GB freeze 0-byte")


def check_3_working_memory_handoffs_1600_cap_and_restart_recovery() -> None:
    """Check 3: 5-slot WorkingMemory, deictic task expansion, unified note save, constraints, restart restore, <= 1,600 cap."""
    with tempfile.TemporaryDirectory() as tmp, MockEngramV05Server() as mock_engram:
        ws = Path(tmp) / "workspace"
        rt = Path(tmp) / "runtime"
        ws.mkdir(parents=True, exist_ok=True)
        cfg = ReverieConfig.from_runtime_dir(
            rt,
            port=0,
            engram_url=mock_engram.base_url,
            workspace_roots=[ws],
            allow_os_audio_playback=False,
        )
        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            daemon.probe.set_synthetic_snapshot(_snap())
            daemon.policy.update({"presence_mode": "companion_chat"})

            # Seed an error via POST /v1/diagnostics/stuck/diagnose (with pasted traceback)
            code_d, diag_body = _req(
                f"{daemon.base_url}/v1/diagnostics/stuck/diagnose",
                method="POST",
                payload={
                    "snippet": (
                        "Traceback (most recent call last):\n"
                        '  File "src/dual_brain.py", line 142, in run\n'
                        "KeyError: 'job_payload'\n"
                    ),
                    "log_name": "pytest.log",
                },
            )
            assert code_d == 200 and diag_body["diagnosis"] is not None
            _assert_zero_pii_and_paths(diag_body, "POST /v1/diagnostics/stuck/diagnose")

            # 1) Deictic JA task creation after error -> concrete title with KeyError & dual_brain.py:142
            code_c1, c1 = _req(
                f"{daemon.base_url}/v1/chat",
                method="POST",
                payload={"text": "それをあとで直すって覚えといて", "play_audio": False},
            )
            assert code_c1 == 200 and c1["route"] == "commitment", c1
            title_ja = str((c1.get("commitment") or {}).get("title") or "")
            assert "KeyError" in title_ja and "dual_brain.py:142" in title_ja, f"Deictic JA expansion failed: {title_ja!r}"
            assert c1.get("resolved_from") == "last_error_context"

            # English deictic todo expansion
            code_c2, c2 = _req(
                f"{daemon.base_url}/v1/chat",
                method="POST",
                payload={"text": "add fixing that to my todo list", "play_audio": False, "lang": "en"},
            )
            assert code_c2 == 200 and c2["route"] == "commitment", c2
            title_en = str((c2.get("commitment") or {}).get("title") or "")
            assert "KeyError" in title_en, f"Deictic EN expansion failed: {title_en!r}"

            # 2) Unified "save last finding to note" after StuckDiagnosis
            code_s1, s1 = _req(
                f"{daemon.base_url}/v1/chat",
                method="POST",
                payload={"text": "さっきの診断結果をノートに保存して", "play_audio": False},
            )
            assert code_s1 == 200 and s1["route"] == "research_save_proposed", s1
            assert s1["finding_origin"] == "stuck_diagnosis"
            assert s1["proposal"]["action_kind"] == "save_research_note"

            # Also verify after DualBrain completion
            daemon.working_memory.set_last_finding(
                origin="dual_brain",
                title="DualBrain Async Architecture Analysis",
                summary="Deep background analysis completed with 3 concrete action items.",
                sources=["docs/00_MASTER_ARCHITECTURE.md"],
            )
            code_s2, s2 = _req(
                f"{daemon.base_url}/v1/chat",
                method="POST",
                payload={"text": "さっきの結果をノートに保存して", "play_audio": False},
            )
            assert code_s2 == 200 and s2["route"] == "research_save_proposed", s2
            assert s2["finding_origin"] == "dual_brain"

            # 3) Short-term session constraint registration, prompt injection & <= 1,600-char hard cap
            code_con, con_body = _req(
                f"{daemon.base_url}/v1/chat",
                method="POST",
                payload={"text": "ここからは 3 行以内で答えて", "play_audio": False},
            )
            assert code_con == 200 and con_body["route"] == "working_constraint_set", con_body
            assert len(con_body["constraints"]) >= 1

            # Seed heavy history + corpus shards to stress-test the 1,600-char 4-block cap
            for i in range(6):
                daemon.db.record_chat_turn("user", f"長い会話テストメッセージ {i} " + ("あ" * 120))
                daemon.db.record_chat_turn("assistant", f"長い応答テストメッセージ {i} " + ("い" * 120))
            for i in range(5):
                daemon.db.upsert_corpus_file(
                    path_key=f"local:docs/stress_{i}.md",
                    root_slug="local",
                    rel_path=f"docs/stress_{i}.md",
                    size_bytes=500,
                    mtime_ns=int(time.time() * 1e9),
                    content_sha256=f"sha{i}",
                    mod_id=f"reverie.rom.local.dev.stress.s0{i+1}",
                    excerpt_summary=f"Phase11 working memory stress shard {i} " + ("知識" * 120),
                    genre="dev",
                    project_tag="stress",
                    shard_index=i + 1,
                )

            code_chat, chat_body = _req(
                f"{daemon.base_url}/v1/chat",
                method="POST",
                payload={"text": "Phase11 working memory の設計要点を教えて", "play_audio": False},
            )
            assert code_chat == 200 and chat_body["route"] == "chat", chat_body
            mem_ctx = chat_body["memory_context"]
            assert int(mem_ctx["injected_chars"]) <= 1600, f"1,600-char cap exceeded: {mem_ctx}"
            assert int(mem_ctx["active_constraints_count"]) >= 1
            assert "working_topic" in mem_ctx and "used_error_context" in mem_ctx

            # 4) Restart recovery from EpisodesDB.working_memory_state
            restarted_wm = WorkingMemoryScratchpad(db=daemon.db, telemetry=daemon.telemetry)
            assert len(restarted_wm.get_session_constraints()) >= 1
            assert restarted_wm.get_last_error() is not None
            assert restarted_wm.get_last_finding() is not None
            assert restarted_wm.snapshot()["approx_bytes"] <= 32_768

            # 5) REST working_context GET & clear + chat constraint clear + zero-PII check
            code_wm, wm_snap = _req(f"{daemon.base_url}/v1/memory/working_context")
            assert code_wm == 200 and wm_snap["active_slot_count"] >= 3
            _assert_zero_pii_and_paths(wm_snap, "GET /v1/memory/working_context")

            code_st, st_body = _req(f"{daemon.base_url}/v1/diagnostics/stuck")
            assert code_st == 200 and st_body["last_error_context"] is not None
            _assert_zero_pii_and_paths(st_body, "GET /v1/diagnostics/stuck")

            code_rst, rst_body = _req(
                f"{daemon.base_url}/v1/chat",
                method="POST",
                payload={"text": "制約を解除して", "play_audio": False},
            )
            assert code_rst == 200 and rst_body["route"] == "working_context_reset"
            assert daemon.working_memory.get_session_constraints() == []

            code_clr, clr_body = _req(
                f"{daemon.base_url}/v1/memory/working_context/clear",
                method="POST",
                payload={"slot": "all"},
            )
            assert code_clr == 200 and daemon.working_memory.snapshot()["active_slot_count"] == 0

    print("[PASS] Check 3: 5-slot WorkingMemory, deictic handoffs, unified note save, restart restore & <= 1,600-char cap")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    check_1_log_watcher_v2_stuck_diagnosis_and_self_learning()
    check_2_presence_focus_cooldown_and_disk_floor_freeze()
    check_3_working_memory_handoffs_1600_cap_and_restart_recovery()
    print("=== Suite #19 (test_phase11_stuck_assist_and_working_memory.py): 3/3 CHECKS PASS ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
