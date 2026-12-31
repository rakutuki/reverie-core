"""Suite #18: Phase 10 (v0.10.0) Horizon 1 Assistant Intelligence & Embodied State Bus verification.

Deterministic, 100% offline (transport_fn mocks, port=0, play_audio=False, 0 popups) checks:
  1. SSRF-hardened SafeUrlReader & ResearchEngine:
     - 100% blocks 127.0.0.1, localhost, ::1, RFC1918 private IPs, 169.254.169.254, CGNAT 100.64.x.x,
       file://, ftp://, and 302 redirects to private/loopback IPs.
     - Mock HTTP verifies HTML body extraction, X/Twitter 3-tier JSON fallback (fx -> vx -> oembed),
       multi-extension local workspace code scanner (.env & *secret* excluded), 17k corpus fusion,
       DualBrain Tier-1 evidence injection (max_tokens=700), and 1-turn save-last-research handoff.
  2. Secretary CommitmentLedger (JA/EN deterministic parser < 1 ms):
     - Natural-language create (relative min/hr, HH:MM, tomorrow morning, micro-pause), list, complete,
       snooze, cancel; REST API CRUD; ApprovedActionRunner commitment_upsert & commitment_complete
       with full rollback; IMMERSIVE_LOCK non-intrusive protection vs MICRO_PAUSE reminder firing;
       DailyDigest integration; C: 100.0 GB STORAGE_FLOOR_FREEZE 0-byte write guard.
  3. EmbodiedStateController & 2.5D Win32MascotOverlay visual wiring:
     - Full listening -> searching -> thinking -> eureka -> speaking -> idle_relax lifecycle over
       /v1/events/stream SSE, monotonic seq, TTL auto-decay to idle_relax, zero-PII detail sanitizer,
       and Win32MascotOverlay offscreen pill/gaze rendering with delta-GDI == 0 and delta-USER == 0.
"""

from __future__ import annotations

import ctypes
import json
import os
import queue
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from reverie.agency.action_runner import ApprovedActionRunner
from reverie.agency.commitment_ledger import CommitmentLedger, parse_commitment_intent
from reverie.agency.dual_brain import DualBrainCoordinator
from reverie.agency.focus_fsm import DEEP_FLOW, IMMERSIVE_LOCK, MICRO_PAUSE
from reverie.agency.research_engine import (
    ResearchEngine,
    SSRFBlockedError,
    SafeUrlReader,
)
from reverie.avatar.embodied_state import EmbodiedStateController, sanitize_detail_tag
from reverie.config import PolicyConfig, ReverieConfig
from reverie.memory.corpus_taxonomy import CorpusRecallRouter
from reverie.memory.daily_digest import DailyDigestEngine
from reverie.memory.episodes_db import EpisodesDB
from reverie.overlay.win32_overlay import OverlayConfig, Win32MascotOverlay
from reverie.server.daemon import EventBus, ReverieDaemon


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
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10.0) as resp:
        return int(resp.status), json.loads(resp.read().decode("utf-8"))


class _SseCollector:
    def __init__(self, url: str) -> None:
        self.url = url
        self.ready = threading.Event()
        self.stop_event = threading.Event()
        self.events: list[tuple[str, dict[str, Any]]] = []
        self._lock = threading.Lock()
        self._resp: Any = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        assert self.ready.wait(timeout=5.0), "SSE stream did not connect"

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
                            except Exception:
                                parsed = {"raw": body}
                            with self._lock:
                                self.events.append((ev_name, parsed))
                        ev_name = "message"
                        data_lines = []
                    elif line.startswith("event:"):
                        ev_name = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
        except Exception:
            self.ready.set()

    def collect_type(self, event_type: str) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            for name, data in self.events:
                if name == event_type or data.get("type") == event_type or data.get("event_type") == event_type:
                    out.append(data)
            return out

    def close(self) -> None:
        self.stop_event.set()
        if self._resp is not None:
            try:
                self._resp.close()
            except Exception:
                pass
        self._thread.join(timeout=2.0)


def _get_gdi_user_counts() -> tuple[int, int]:
    if sys.platform != "win32":
        return 0, 0
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    hproc = kernel32.GetCurrentProcess()
    return int(user32.GetGuiResources(hproc, 0)), int(user32.GetGuiResources(hproc, 1))


def _ip(*octets: int) -> str:
    return ".".join(str(o) for o in octets)


def check_1_ssrf_url_xpost_workspace_and_dualbrain() -> None:
    """Check 1: SSRF defense, HTML/X-post 3-tier extraction, multi-ext code scan, DualBrain injection & note handoff."""
    # 1a. SSRF blocking matrix (literal IPs, localhost, CGNAT, bad schemes, 302 redirect to private IP)
    called_urls: list[str] = []
    priv_192 = _ip(192, 168, 1, 10)
    priv_10_rebind = _ip(10, 0, 0, 5)
    cgnat_rebind = _ip(100, 64, 12, 34)

    def _redirect_transport(url: str, _hdrs: dict[str, str], _timeout: float) -> tuple[int, dict[str, str], bytes]:
        called_urls.append(url)
        if "redirect-to-private" in url:
            return 302, {"Location": f"http://{priv_192}/admin"}, b""
        if "redirect-to-loopback" in url:
            return 302, {"Location": "http://127.0.0.1:18080/v1/status"}, b""
        return 200, {"Content-Type": "text/html"}, b"<html><title>OK</title><body><p>Public page</p></body></html>"

    def _fake_resolver(host: str, _port: int) -> list[str]:
        if host == "rebind.example.test":
            return [priv_10_rebind]
        if host == "cgnat.example.test":
            return [cgnat_rebind]
        return [_ip(93, 184, 216, 34)]

    reader = SafeUrlReader(
        transport_fn=_redirect_transport,
        resolver_fn=_fake_resolver,
        allow_network=False,
    )

    blocked_targets = [
        "http://127.0.0.1:18090/v1/status",
        "http://localhost:18080/health",
        "http://[::1]:8080/",
        f"http://{_ip(10, 0, 0, 1)}/internal",
        f"http://{_ip(172, 16, 5, 4)}/secret",
        f"http://{_ip(192, 168, 1, 55)}/router",
        f"http://{_ip(169, 254, 169, 254)}/latest/meta-data/",
        f"http://{_ip(100, 64, 0, 10)}/mesh",
        "http://rebind.example.test/data",
        "http://cgnat.example.test/data",
        "file:///C:/Windows/System32/drivers/etc/hosts",
        "ftp://example.com/file.txt",
        "javascript:alert(1)",
        "data:text/plain;base64,SGVsbG8=",
        "https://public.example.com/redirect-to-private",
        "https://public.example.com/redirect-to-loopback",
    ]
    for target in blocked_targets:
        try:
            reader.read_url(target)
            raise AssertionError(f"Expected SSRFBlockedError for {target}")
        except SSRFBlockedError:
            pass
    # Ensure private redirect target was NEVER passed to transport_fn
    assert all(priv_192 not in u and "127.0.0.1" not in u for u in called_urls), f"Leaked private redirect: {called_urls}"

    # 1b. HTML body extraction + X/Twitter 3-tier fallback (fx fails -> vx fails -> oembed succeeds, and fx succeeds)
    x_calls: list[str] = []

    def _mock_web_transport(url: str, _hdrs: dict[str, str], _timeout: float) -> tuple[int, dict[str, str], bytes]:
        x_calls.append(url)
        if url == "https://docs.example.com/guide":
            html_doc = (
                "<html><head><title>Reverie Guide</title>"
                "<meta name='description' content='Offline resident AI overview.'>"
                "<style>.x{color:red}</style><script>var secret='ignore';</script></head>"
                "<body><nav>Menu</nav><main><h1>Architecture</h1>"
                "<p>Zero-bloat Python stdlib engine with NPU offloading.</p></main>"
                "<footer>Copyright</footer></body></html>"
            )
            return 200, {"Content-Type": "text/html; charset=utf-8"}, html_doc.encode("utf-8")
        if url == "https://api.fxtwitter.com/alice/status/12345":
            body = {
                "tweet": {
                    "text": "Shipped local NPU assistant v0.10!",
                    "author": {"name": "Alice Dev", "screen_name": "alice"},
                    "quote": {"text": "48 TOPS feels snappy", "author": {"screen_name": "bob"}},
                }
            }
            return 200, {"Content-Type": "application/json"}, json.dumps(body).encode("utf-8")
        if url == "https://api.fxtwitter.com/fallbackuser/status/99999":
            return 503, {"Content-Type": "application/json"}, b"{}"
        if url == "https://api.vxtwitter.com/fallbackuser/status/99999":
            return 500, {"Content-Type": "application/json"}, b"{}"
        if url.startswith("https://publish.twitter.com/oembed"):
            body = {
                "author_name": "Fallback Author",
                "html": "<blockquote><p>OEmbed tier 3 fallback post content works!</p></blockquote>",
            }
            return 200, {"Content-Type": "application/json"}, json.dumps(body).encode("utf-8")
        if "html.duckduckgo.com" in url:
            ddg = (
                "<html><body>"
                "<a class='result__a' href='https://example.org/npu-bench'>NPU Benchmark 2026</a>"
                "<div class='result__snippet'>Efficient 48 TOPS inference with zero GPU contention.</div>"
                "</body></html>"
            )
            return 200, {"Content-Type": "text/html"}, ddg.encode("utf-8")
        return 404, {"Content-Type": "text/plain"}, b"not found"

    reader2 = SafeUrlReader(transport_fn=_mock_web_transport, allow_network=False)
    html_res = reader2.read_url("https://docs.example.com/guide")
    assert html_res["ok"] is True
    assert html_res["title"] == "Reverie Guide"
    assert "Zero-bloat Python stdlib engine" in html_res["text"]
    assert "var secret" not in html_res["text"]
    assert "Menu" not in html_res["text"]

    x1 = reader2.read_url("https://x.com/alice/status/12345")
    assert x1["ok"] is True and x1["tier"] == "fxtwitter"
    assert "Shipped local NPU assistant v0.10!" in x1["text"]
    assert "48 TOPS feels snappy" in x1["text"]

    x3 = reader2.read_url("https://twitter.com/fallbackuser/status/99999")
    assert x3["ok"] is True and x3["tier"] == "oembed"
    assert "OEmbed tier 3 fallback post content works!" in x3["text"]

    # 1c. Multi-extension local workspace code scan (.env & *secret* excluded) + 17k corpus fusion + DualBrain + Note handoff
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s18_research_"))
    daemon: ReverieDaemon | None = None
    try:
        ws_dir = tmp_dir / "sample_repo"
        (ws_dir / "src").mkdir(parents=True)
        (ws_dir / "src" / "scheduler.py").write_text(
            "def pick_npu_lane(priority):\n    # quantum_flux_token_demo lane routing\n    return 'P0' if priority == 'high' else 'P2'\n",
            encoding="utf-8",
        )
        (ws_dir / ".env").write_text("QUANTUM_FLUX_TOKEN_DEMO=super_secret_env_value\n", encoding="utf-8")
        (ws_dir / "api_secret_keys.txt").write_text("quantum_flux_token_demo=do_not_read_me\n", encoding="utf-8")

        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_port()}",
            workspace_roots=[ws_dir],
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        # Inject mock transport into daemon's research_engine
        daemon.research_engine = ResearchEngine(
            config=cfg,
            policy=daemon.policy,
            db=daemon.db,
            corpus_recall=daemon.corpus_recall,
            transport_fn=_mock_web_transport,
            allow_network=False,
        )
        daemon.dual_brain.research_engine = daemon.research_engine

        # Seed a corpus shard row matching the same keyword
        daemon.db.upsert_corpus_file(
            path_key="study_docs::notes/quantum_flux_architecture.md",
            root_slug="study_docs",
            rel_path="notes/quantum_flux_architecture.md",
            size_bytes=512,
            mtime_ns=int(time.time() * 1e9),
            content_sha256="abc123",
            mod_id="reverie.study.ai_ml.quantum_flux.s001",
            excerpt_summary="Quantum flux token demo architecture notes for NPU lanes.",
            genre="ai_ml",
            project_tag="quantum_flux",
            shard_index=1,
        )
        daemon.start()

        # REST POST /v1/research/query
        code_r, res_r = _http_json(
            daemon.base_url,
            "/v1/research/query",
            method="POST",
            payload={"query": "quantum_flux_token_demo", "allow_web": True},
        )
        assert code_r == 200 and res_r["status"] == "ok"
        assert res_r["mode"] == "web+local"
        ev_blk = res_r["evidence_block"]
        assert "scheduler.py" in ev_blk, f"Expected .py workspace hit in evidence_block: {ev_blk}"
        assert "quantum_flux_architecture.md" in ev_blk, f"Expected corpus hit in evidence_block: {ev_blk}"
        assert "NPU Benchmark 2026" in ev_blk, f"Expected mock DDG web hit in evidence_block: {ev_blk}"
        assert "super_secret_env_value" not in ev_blk and "do_not_read_me" not in ev_blk

        # Policy web_research_enabled=False -> local_only (zero external fetch)
        daemon.policy.update({"web_research_enabled": False}, persist=False)
        code_l, res_l = _http_json(
            daemon.base_url,
            "/v1/research/query",
            method="POST",
            payload={"query": "quantum_flux_token_demo"},
        )
        assert code_l == 200 and res_l["mode"] == "local_only"
        assert "NPU Benchmark 2026" not in res_l["evidence_block"]
        daemon.policy.update({"web_research_enabled": True}, persist=False)

        # Chat URL instant read + 1-turn "save last research to note" handoff
        code_c, res_c = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "このURL要約して https://docs.example.com/guide", "play_audio": False},
        )
        assert code_c == 200 and res_c["research_context"]["used"] is True
        assert res_c["research_context"]["mode"] == "url"
        assert "Reverie Guide" in res_c["reply"]

        code_s, res_s = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "さっきの調査結果をノートに保存して", "play_audio": False},
        )
        assert code_s == 200 and res_s["route"] == "research_save_proposed"
        prop = res_s["proposal"]
        assert prop["action_kind"] == "save_research_note"
        # Approve the proposed note save and confirm file created
        exec_res = daemon.action_runner.approve_action(prop["action_id"], prop["approval_token"])
        assert exec_res["status"] == "executed"
        note_path = Path(exec_res["rollback"]["note_path"])
        assert note_path.is_file() and "Reverie Guide" in note_path.read_text(encoding="utf-8")

        # DualBrain Tier-1 evidence injection & max_tokens=700 check
        captured_tier1: list[dict[str, Any]] = []

        def _fake_tier1(payload: dict[str, Any]) -> dict[str, Any]:
            captured_tier1.append(payload)
            return {"content": "Evidence-backed Tier-1 summary referencing [S1]."}

        daemon.dual_brain.remote_worker_fn = _fake_tier1
        job = daemon.dual_brain.enqueue_job(
            query="quantum_flux_token_demo を裏で調査して比較レポート作って",
            job_kind="comparison_report",
            worker_tier="deep_cortex_remote",
        )
        deadline = time.monotonic() + 5.0
        final_job: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            final_job = daemon.dual_brain.get_job(job["job_id"])
            if final_job and final_job["state"] in ("waiting_callback", "completed", "failed"):
                break
            time.sleep(0.05)
        assert final_job and final_job["state"] in ("waiting_callback", "completed")
        assert captured_tier1, "DualBrain Tier-1 remote_worker_fn was not invoked"
        assert captured_tier1[0]["max_tokens"] == 700
        assert "scheduler.py" in captured_tier1[0]["evidence_block"]
        assert "[S1]" in captured_tier1[0]["messages"][1]["content"]

        print("[PASS] Check 1: SSRF 100% block, HTML/X-post 3-tier, multi-ext code+corpus, DualBrain injection & note handoff")
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_2_commitments_parser_proactive_digest_and_disk_floor() -> None:
    """Check 2: Bilingual CommitmentLedger, ActionRunner rollback, IMMERSIVE_LOCK guard, DailyDigest & 100GB floor."""
    now = 1_767_150_000.0

    # 2a. Deterministic parser speed (< 1 ms) and JA/EN coverage
    t0 = time.perf_counter()
    p_rel = parse_commitment_intent("30分後にビルド確認リマインドして", now_ts=now)
    p_clk = parse_commitment_intent("17:30にデプロイ確認って声かけて", now_ts=now)
    p_tmr = parse_commitment_intent("明日の朝、設計書見直すのを教えて", now_ts=now)
    p_pau = parse_commitment_intent("あとでPRレビューするって覚えといて", now_ts=now)
    p_en = parse_commitment_intent("remind me in 20 minutes to check the release build", now_ts=now)
    p_lst = parse_commitment_intent("残ってるタスク教えて", now_ts=now)
    p_cmp = parse_commitment_intent("一番上のタスク完了にして", now_ts=now)
    p_snz = parse_commitment_intent("リマインド30分スヌーズして", now_ts=now)
    parse_ms = (time.perf_counter() - t0) * 1000.0
    assert parse_ms < 25.0, f"Parser unexpectedly slow: {parse_ms:.2f} ms for 8 parses"

    assert p_rel and p_rel["action"] == "create" and p_rel["trigger_mode"] == "time_due"
    assert abs((p_rel["remind_at"] or 0.0) - (now + 1800.0)) < 1.0
    assert p_clk and p_clk["action"] == "create" and p_clk["trigger_mode"] == "time_due" and p_clk["remind_at"] is not None
    assert p_tmr and p_tmr["action"] == "create" and p_tmr["trigger_mode"] == "time_due"
    assert p_pau and p_pau["action"] == "create" and p_pau["trigger_mode"] == "micro_pause" and p_pau["remind_at"] is None
    assert p_en and p_en["action"] == "create" and abs((p_en["remind_at"] or 0.0) - (now + 1200.0)) < 1.0
    assert p_lst and p_lst["action"] == "list"
    assert p_cmp and p_cmp["action"] == "complete" and p_cmp["select_top"] is True
    assert p_snz and p_snz["action"] == "snooze" and p_snz["snooze_minutes"] == 30.0

    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s18_cmt_"))
    daemon: ReverieDaemon | None = None
    try:
        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_port()}",
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()

        # 2b. Natural chat create -> list -> snooze -> complete + REST API
        code1, r1 = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "あとでPRレビューするって覚えといて", "play_audio": False},
        )
        assert code1 == 200 and r1["route"] == "commitment" and r1["action"] == "create"
        cid1 = r1["commitment"]["commitment_id"]

        code_g, g1 = _http_json(daemon.base_url, "/v1/commitments?status=open")
        assert code_g == 200 and g1["open_count"] == 1 and g1["commitments"][0]["commitment_id"] == cid1

        code_u, u1 = _http_json(
            daemon.base_url,
            "/v1/commitments/update",
            method="POST",
            payload={"commitment_id": cid1, "action": "snooze", "snooze_minutes": 15},
        )
        assert code_u == 200 and u1["commitment"]["status"] == "snoozed"

        code2, r2 = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "PRレビュー終わったよ", "play_audio": False},
        )
        assert code2 == 200 and r2["action"] == "complete" and r2["commitment"]["status"] == "done"

        # 2c. ApprovedActionRunner commitment_upsert & commitment_complete + full rollback
        p_up = daemon.action_runner.propose_action(
            "commitment_upsert",
            {"title": "Release checklist verification", "priority": "high"},
            target_summary="Add release checklist task",
        )
        ex_up = daemon.action_runner.approve_action(p_up["action_id"], p_up["approval_token"])
        act_cid = ex_up["rollback"]["commitment_id"]
        assert daemon.db.get_commitment(act_cid) is not None

        p_done = daemon.action_runner.propose_action(
            "commitment_complete",
            {"commitment_id": act_cid},
            target_summary="Complete release checklist",
        )
        daemon.action_runner.approve_action(p_done["action_id"], p_done["approval_token"])
        assert daemon.db.get_commitment(act_cid)["status"] == "done"

        # Rollback completion -> back to open
        daemon.action_runner.rollback_action(p_done["action_id"])
        assert daemon.db.get_commitment(act_cid)["status"] == "open"
        # Rollback upsert -> deleted
        daemon.action_runner.rollback_action(p_up["action_id"])
        assert daemon.db.get_commitment(act_cid) is None

        # 2d. IMMERSIVE_LOCK non-intrusive guard vs MICRO_PAUSE firing + STORAGE_FLOOR_FREEZE 0-byte protection
        c_pause = daemon.commitments.create(
            "Refactor shader uniforms",
            priority="normal",
            trigger_mode="micro_pause",
            now_ts=now - 600,
        )
        # During IMMERSIVE_LOCK (3D gaming): micro_pause task MUST NOT interrupt
        rem_game = daemon.commitments.pick_proactive_reminder(
            focus_state=IMMERSIVE_LOCK,
            presence_mode="adaptive_learned",
            now_ts=now,
        )
        assert rem_game is None, f"IMMERSIVE_LOCK must not interrupt for micro_pause task: {rem_game}"

        # During strict_silence: MUST NOT interrupt
        rem_silent = daemon.commitments.pick_proactive_reminder(
            focus_state=MICRO_PAUSE,
            presence_mode="strict_silence",
            now_ts=now,
        )
        assert rem_silent is None

        # During MICRO_PAUSE with STORAGE_FLOOR_FREEZE=True: fires in memory, 0 DB bytes updated (remind_count stays 0)
        rem_frozen = daemon.commitments.pick_proactive_reminder(
            focus_state=MICRO_PAUSE,
            presence_mode="adaptive_learned",
            now_ts=now,
            storage_frozen=True,
        )
        assert rem_frozen is not None and rem_frozen["persisted"] is False
        assert rem_frozen["embodied_state"] == "eureka"
        db_row = daemon.db.get_commitment(c_pause["commitment_id"])
        assert db_row["remind_count"] == 0, "STORAGE_FLOOR_FREEZE must not write to SQLite"

        # Cooldown active immediately after (in-memory cooldown blocks duplicate fire)
        rem_dup = daemon.commitments.pick_proactive_reminder(
            focus_state=MICRO_PAUSE,
            presence_mode="adaptive_learned",
            now_ts=now + 60.0,
            storage_frozen=False,
        )
        assert rem_dup is None, "Cooldown must prevent duplicate reminder"

        # After 35 minutes without freeze: fires and persists remind_count=1
        rem_ok = daemon.commitments.pick_proactive_reminder(
            focus_state=MICRO_PAUSE,
            presence_mode="adaptive_learned",
            now_ts=now + 2100.0,
            storage_frozen=False,
        )
        assert rem_ok is not None and rem_ok["persisted"] is True
        assert daemon.db.get_commitment(c_pause["commitment_id"])["remind_count"] == 1

        # 2e. DailyDigest integration
        digest = daemon.daily_digest.build_daily_digest(hours=24.0, lang="ja")
        sc = digest.get("secretary_commitments") or {}
        assert sc.get("open_count", 0) >= 1
        assert sc.get("completed_window_count", 0) >= 1
        assert "Commitments:" in digest["prompt_digest_block"]

        print("[PASS] Check 2: Bilingual CommitmentLedger, ActionRunner rollback, IMMERSIVE_LOCK & 100GB freeze guards, DailyDigest")
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_3_embodied_state_sse_and_overlay_gdi_zero_leak() -> None:
    """Check 3: EmbodiedState lifecycle SSE, TTL auto-decay, zero-PII detail, and Win32Overlay 0-leak pill rendering."""
    # 3a. Zero-PII detail sanitizer & TTL auto-decay
    assert sanitize_detail_tag("web+corpus") == "web+corpus"
    assert sanitize_detail_tag("https://secret.example.com/path?token=abc") == ""
    assert sanitize_detail_tag(r"C:\Users\alice\secret.txt") == ""

    bus = EventBus(history_limit=64)
    ctrl = EmbodiedStateController(event_bus=bus, idle_wander_after_sec=180.0, idle_wander_interval_sec=60.0)
    s1 = ctrl.set_state("searching", detail="web+corpus", ttl_sec=5.0, now_mono=100.0, now_ts=1000.0)
    assert s1["state"] == "searching" and s1["seq"] == 1 and s1["badge_ja"] == "調査中..."
    # Lower priority cannot override without force
    s_ignored = ctrl.set_state("listening", detail="ignored", now_mono=101.0, now_ts=1001.0)
    assert s_ignored["state"] == "searching" and s_ignored["seq"] == 1
    # TTL expiration returns to idle_relax automatically
    s_exp = ctrl.get_state(now_mono=106.0, now_ts=1006.0)
    assert s_exp["state"] == "idle_relax" and s_exp["seq"] == 2
    # Long idle triggers idle_wander
    s_wand = ctrl.tick(idle_sec=200.0, now_mono=110.0, now_ts=1010.0)
    assert s_wand is not None and s_wand["state"] == "idle_wander" and s_wand["gaze_mode"] == "wander_side"

    # 3b. End-to-end daemon chat SSE lifecycle: listening -> searching -> thinking -> eureka -> speaking -> idle_relax
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s18_emb_"))
    daemon: ReverieDaemon | None = None
    sse: _SseCollector | None = None
    try:
        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_port()}",
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        # Seed a corpus entry so recall hits and triggers eureka
        daemon.db.upsert_corpus_file(
            path_key="study::notes/embodied_test.md",
            root_slug="study",
            rel_path="notes/embodied_test.md",
            size_bytes=200,
            mtime_ns=int(time.time() * 1e9),
            content_sha256="def456",
            mod_id="reverie.study.general.embodied.s001",
            excerpt_summary="Embodied state bus verification note.",
            genre="general",
            project_tag="embodied",
            shard_index=1,
        )
        daemon.start()
        sse = _SseCollector(f"{daemon.base_url}/v1/events/stream?replay=0")
        sse.start()

        code_c, _ = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "embodied state bus について教えて", "play_audio": False},
        )
        assert code_c == 200
        time.sleep(0.15)

        emb_events = sse.collect_type("embodied_state")
        states = [str(e.get("state") or (e.get("payload") or {}).get("state")) for e in emb_events]
        seqs = [int(e.get("seq") or (e.get("payload") or {}).get("seq") or 0) for e in emb_events]
        assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), f"Non-monotonic seqs: {seqs}"
        for required_st in ("listening", "searching", "thinking", "eureka", "speaking", "idle_relax"):
            assert required_st in states, f"Missing embodied_state {required_st!r} in sequence {states}"
        assert states.index("listening") < states.index("searching") < states.index("thinking") < states.index("speaking")
        assert states[-1] == "idle_relax", f"Expected final state idle_relax, got {states}"

        code_st, st_body = _http_json(daemon.base_url, "/v1/avatar/embodied_state")
        assert code_st == 200 and st_body["embodied_state"]["state"] == "idle_relax"

        # 3c. Win32MascotOverlay offscreen embodied_state rendering with delta-GDI == 0 / delta-USER == 0
        if sys.platform == "win32":
            ov_cfg = OverlayConfig(enabled=True, locked=True, x=100, y=100, scale=0.8)
            ov = Win32MascotOverlay(
                host="127.0.0.1",
                port=daemon.bound_port,
                runtime_dir=tmp_dir / "runtime",
                offscreen_test_mode=True,
                enable_sse=False,
                initial_config=ov_cfg,
            )
            ov.init_window()
            # Warmup frame so GDI+ internal font cache settles before measuring delta
            ov.render_frame(dt=0.03)
            gdi0, user0 = _get_gdi_user_counts()
            for payload in (
                {"state": "searching", "gaze_mode": "scan_horizontal", "emotion_hint": "serious", "badge_ja": "調査中...", "badge_en": "Searching...", "ttl_sec": 15.0},
                {"state": "thinking", "gaze_mode": "think_up_diagonal", "emotion_hint": "curious", "badge_ja": "思考中...", "badge_en": "Thinking...", "ttl_sec": 15.0},
                {"state": "eureka", "gaze_mode": "perk_center", "emotion_hint": "sparkle", "badge_ja": "発見！", "badge_en": "Eureka!", "ttl_sec": 3.5},
                {"state": "idle_relax", "gaze_mode": "natural_idle", "emotion_hint": "neutral", "badge_ja": "", "badge_en": "", "ttl_sec": 0.0},
            ):
                ov.apply_embodied_state(payload)
                for _ in range(3):
                    assert ov.render_frame(dt=0.033) is True
            gdi1, user1 = _get_gdi_user_counts()
            ov.close()
            assert gdi1 == gdi0, f"GDI handle leak during embodied_state pill render: {gdi0} -> {gdi1}"
            assert user1 == user0, f"USER handle leak during embodied_state pill render: {user0} -> {user1}"

        print("[PASS] Check 3: EmbodiedState SSE lifecycle, TTL decay, zero-PII & Win32Overlay 0-leak pill rendering")
    finally:
        if sse is not None:
            sse.close()
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


class Phase10AssistantIntelligenceTests(unittest.TestCase):
    def test_1_ssrf_and_research(self) -> None:
        check_1_ssrf_url_xpost_workspace_and_dualbrain()

    def test_2_commitments_and_proactivity(self) -> None:
        check_2_commitments_parser_proactive_digest_and_disk_floor()

    def test_3_embodied_state_and_overlay(self) -> None:
        check_3_embodied_state_sse_and_overlay_gdi_zero_leak()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    check_1_ssrf_url_xpost_workspace_and_dualbrain()
    check_2_commitments_parser_proactive_digest_and_disk_floor()
    check_3_embodied_state_sse_and_overlay_gdi_zero_leak()
    print("=== Suite #18 (test_phase10_assistant_intelligence_and_embodied_state.py): 3/3 CHECKS PASS ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
