"""Suite #16: Phase 6 (v0.6.0) Hierarchical Genre Taxonomy, Micro-Shard .aimod Rotation,
2-Stage Pinpoint Corpus Recall & Silent Multi-PC Murmur Observer Mode (`murmur_observer`).

6 deterministic, silent (port=0, play_audio=False, withdraw=True, 0 popups) checks:
  1. Hybrid genre & project_tag classifier accuracy (< 1 ms/file) + 100% OS username stripping.
  2. Micro-shard `.aimod` rotation (`max_files_per_shard=5`) across local + simulated SSH roots,
     O(1) rescan shard stability, C: 100.0 GB STORAGE_FLOOR_FREEZE (0 B written), and unified
     Right-to-Forget removing all shards + staging + FTS5 rows.
  3. 2-Stage FTS5 + CJK bigram recall (`GET /v1/memory/recall`, `GET /v1/memory/taxonomy`),
     FTS5 operator injection immunity, and grounded `/v1/chat` injection (including offline synthesis).
  4. `murmur_observer` zero-audio lock (proactive TTS/proposals/callbacks suppressed), study progress
     & multi-PC transition murmurs (`ambient_murmur` SSE), privacy shield suppression, and zero PII/IPs.
  5. Confirmation & correction feedback learning (`POST /v1/murmurs/feedback` + `/v1/chat`
     `route="murmur_feedback"`) updating `activity_murmur_log` and `workflow.confirmed_activities`.
  6. Native GUI headless self-check (`< 100 ms` close, `< 45 MB` RAM), bilingual `ui_i18n` parity,
     0 Simplified-Chinese leak chars, HTML size/0-external-URL budgets, SETUP-REVERIE.bat ASCII+CRLF,
     and clean public export audit (`scripts/export_public_repo.py`).
"""

from __future__ import annotations

import getpass
import http.server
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
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from reverie.agency.focus_fsm import MICRO_PAUSE
from reverie.agency.proactive_gate import ProposalCandidate
from reverie.config import ReverieConfig
from reverie.gui.native_gui import run_headless_self_check
from reverie.memory.corpus_taxonomy import CANONICAL_GENRES, classify_corpus_item
from reverie.memory.self_study_config import make_root_slug, make_ssh_root_slug
from reverie.memory.ssh_remote_learner import SshCommandResult
from reverie.senses.win32_probe import WindowSnapshot
from reverie.server.daemon import ReverieDaemon
from reverie.ui_i18n import STRINGS

_SIMPLIFIED_CN_LEAK_RE = re.compile(r"[\u8f7d\u6362\u8bbe\u8bca\u8fd0\u5173\u8bed\u6001]")


def _pick_closed_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _rmtree_force(path: Path) -> None:
    def _onerror(func: Any, target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
            func(target)
        except Exception:
            pass

    if path.exists():
        shutil.rmtree(path, onerror=_onerror)


def _http_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 25.0,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers: dict[str, str] = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            return int(exc.code), json.loads(body)
        except Exception:
            return int(exc.code), {"raw": body}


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
            with urllib.request.urlopen(req, timeout=20.0) as resp:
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

    def wait_for(
        self,
        event_type: str,
        *,
        kind: str | None = None,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.05, deadline - time.monotonic())
            try:
                name, data = self.events.get(timeout=remaining)
            except queue.Empty:
                break
            if name == event_type or data.get("type") == event_type or data.get("event_type") == event_type:
                if kind is None or data.get("kind") == kind:
                    return data
        raise AssertionError(f"Timed out waiting for SSE event {event_type!r} (kind={kind!r})")

    def close(self) -> None:
        self.stop_event.set()
        if self._resp is not None:
            try:
                self._resp.close()
            except Exception:
                pass
        self._thread.join(timeout=2.0)


class _LocalPythonSshTransport:
    """In-process mock SSH transport executing stdin Python inspector against a mapped local temp dir."""

    def __init__(self, path_map: dict[str, str] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.path_map = dict(path_map or {})

    def run(
        self,
        ssh_target: str,
        port: int,
        remote_cmd: str,
        stdin_bytes: bytes,
        timeout_sec: float,
    ) -> SshCommandResult:
        self.calls.append({"ssh_target": ssh_target, "port": port, "remote_cmd": remote_cmd})
        payload_text = stdin_bytes.decode("utf-8")
        for virtual_p, real_p in self.path_map.items():
            payload_text = payload_text.replace(virtual_p, real_p.replace("\\", "/"))
        proc = subprocess.run(
            [sys.executable, "-"],
            input=payload_text.encode("utf-8"),
            capture_output=True,
            timeout=max(5.0, float(timeout_sec)),
        )
        return SshCommandResult(
            returncode=int(proc.returncode),
            stdout=proc.stdout or b"",
            stderr=proc.stderr or b"",
            timed_out=False,
        )


def _start_mock_pc_monitor(state_holder: dict[str, Any]) -> tuple[http.server.ThreadingHTTPServer, str]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] == "/api/state":
                body = json.dumps(state_holder["state"]).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


# ---------------------------------------------------------------------------
# Check 1: Hybrid Genre & Project Classifier + Zero-PII Tagging
# ---------------------------------------------------------------------------


def check_1_hybrid_classifier_and_zero_pii() -> None:
    """Verify 6 canonical domains classify accurately in < 1 ms/file with 0 OS username leakage."""
    live_user = (getpass.getuser() or "").strip().lower()
    synth_user = "alice_secret_user"
    cases = [
        (
            "engram_lab/notes/openvino_npu_gguf.md",
            "# OpenVINO NPU GGUF Quantization\nLoRA adapter benchmark and Qwen tokenizer inference throughput.",
            "ai_llm",
            "engram_lab",
        ),
        (
            "avatar_studio/scripts/VrmShaderRig.cs",
            "public class VrmShaderRig { // VRM humanoid blendshape bone rig HLSL shader collider }",
            "gamedev_3d",
            "avatar_studio",
        ),
        (
            "dashboard_kit/components/Panel.tsx",
            "export function Panel() { return <div className='frontend'>WebSocket SSE component</div>; }",
            "app_web",
            "dashboard_kit",
        ),
        (
            "infra_ops/setup_sshd.ps1",
            "# PowerShell OpenSSH sshd Tailscale icacls telemetry watchdog deploy script",
            "system_ops",
            "infra_ops",
        ),
        (
            "warehouse_db/migrations/001_init.sql",
            "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT); ALTER TABLE items ADD COLUMN tag TEXT;",
            "data_schema",
            "warehouse_db",
        ),
        (
            "daily_journal/essays/autumn_reflections.md",
            "# Autumn Reflections\nToday I walked by the river and wrote down quiet thoughts about pacing creative work.",
            "writing_docs",
            "daily_journal",
        ),
    ]

    t0 = time.perf_counter()
    for rel, excerpt, exp_genre, exp_proj in cases:
        genre, proj = classify_corpus_item(rel, excerpt, os_usernames={synth_user})
        assert genre in CANONICAL_GENRES
        assert genre == exp_genre, f"{rel}: expected genre {exp_genre!r}, got {genre!r}"
        assert proj == exp_proj, f"{rel}: expected project_tag {exp_proj!r}, got {proj!r}"
    avg_ms = ((time.perf_counter() - t0) * 1000.0) / len(cases)
    assert avg_ms < 1.0, f"Classifier too slow: {avg_ms:.3f} ms/file"

    # Zero-PII: OS username segments must be 100% stripped from project_tag
    for bad_rel in (
        f"Users/{synth_user}/Projects/my_shader_app/rig.cs",
        f"{synth_user}/notes.md",
        f"Users/{live_user}/Desktop/doc.md" if len(live_user) >= 3 else "Users/placeholder/doc.md",
        f"{live_user}/readme.md" if len(live_user) >= 3 else "user_home/readme.md",
    ):
        _g, tag = classify_corpus_item(bad_rel, "Sample text", os_usernames={synth_user})
        assert synth_user not in tag.lower(), f"Synthetic username leaked into project_tag: {tag!r}"
        if len(live_user) >= 3:
            assert live_user not in tag.lower(), f"Live OS username leaked into project_tag: {tag!r}"
        assert re.match(r"^[a-z0-9][a-z0-9_-]{0,23}$", tag), f"Invalid project_tag format: {tag!r}"

    print(f"[PASS] Check 1: Hybrid classifier 6/6 accurate ({avg_ms:.3f} ms/file) & 0 OS username tags")


# ---------------------------------------------------------------------------
# Check 2: Micro-Shard .aimod Rotation & Unified Right-to-Forget
# ---------------------------------------------------------------------------


def check_2_micro_shard_rotation_and_forget() -> None:
    """Verify max_files_per_shard=5 splitting on local+SSH, rescan stability, disk freeze & Right-to-Forget."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s16_shards_"))
    daemon: ReverieDaemon | None = None
    try:
        local_root = tmp_dir / "local_corpus"
        ai_dir = local_root / "llm_lab"
        gd_dir = local_root / "vrm_studio"
        ai_dir.mkdir(parents=True)
        gd_dir.mkdir(parents=True)

        # 8 ai_llm files -> s01 (5) + s02 (3)
        for i in range(1, 9):
            (ai_dir / f"npu_note_{i:02d}.md").write_text(
                f"# OpenVINO NPU Note {i}\nGGUF LoRA tokenizer inference benchmark preemption case {i}.\n",
                encoding="utf-8",
            )
        # 5 gamedev_3d files -> s01 (5)
        for i in range(1, 6):
            (gd_dir / f"shader_{i:02d}.cs").write_text(
                f"public class VrmBoneRig{i} {{ // VRM humanoid blendshape HLSL shader rig collider {i} }}\n",
                encoding="utf-8",
            )

        # Simulated SSH Ubuntu root with 6 ai_llm files -> s01 (5) + s02 (1)
        remote_sim = tmp_dir / "ubuntu_remote"
        rem_ai = remote_sim / "ubuntu_rag"
        rem_ai.mkdir(parents=True)
        for i in range(1, 7):
            (rem_ai / f"rag_bench_{i:02d}.md").write_text(
                f"# Ubuntu RAG Benchmark {i}\nOpenVINO ONNX embedding transformer FTS5 inference run {i}.\n",
                encoding="utf-8",
            )

        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            host="127.0.0.1",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_loopback_port()}",
            workspace_roots=[tmp_dir],
        )
        virtual_remote = "/home/dev/SimUbuntuWorkspace"
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.ssh_learner.transport = _LocalPythonSshTransport({virtual_remote: str(remote_sim)})
        daemon.telemetry.disk_free_gb_override = 180.0
        daemon.start()

        code_c, res_c = _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={
                "enabled": True,
                "study_roots": [str(local_root)],
                "remote_ssh_roots": [
                    {
                        "alias": "ubuntu_box",
                        "ssh_target": "dev@ubuntu-sim",
                        "remote_path": virtual_remote,
                        "port": 22,
                        "remote_os": "auto",
                        "linked_mesh_node": "ubuntu",
                        "enabled": True,
                    }
                ],
                "max_files_per_tick": 30,
                "max_files_per_shard": 5,
                "disk_min_free_gb": 100.0,
                "enforce_c_drive_floor": True,
            },
        )
        assert code_c == 200, f"Config update failed: {res_c}"

        code_s, res_s = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={"force": True})
        assert code_s == 200 and res_s["status"] == "ok", f"Scan failed: {res_s}"
        assert res_s["scan"]["processed_files"] == 13
        assert res_s["ssh_scan"]["processed_files"] == 6

        local_slug = make_root_slug(local_root)
        ssh_slug = make_ssh_root_slug("ubuntu_box", "dev@ubuntu-sim", virtual_remote)

        expected_local_shards = [
            f"reverie.rom.{local_slug}.ai_llm.llm_lab.s01",
            f"reverie.rom.{local_slug}.ai_llm.llm_lab.s02",
            f"reverie.rom.{local_slug}.gamedev_3d.vrm_studio.s01",
        ]
        for mid in expected_local_shards:
            mdir = cfg.managed_mods_dir / f"{mid}.aimod"
            assert mdir.is_dir(), f"Missing expected micro-shard: {mdir}"
            meta = json.loads((mdir / "reverie_meta.json").read_text(encoding="utf-8"))
            assert meta["distribution_tier"] == "private_local"
            assert meta["authored_by"] == "reverie-core"
            assert meta["shard_index"] in (1, 2)

        assert (cfg.managed_mods_dir / f"reverie.rom.{ssh_slug}.ai_llm.ubuntu_rag.s01.aimod").is_dir()
        assert (cfg.managed_mods_dir / f"reverie.rom.{ssh_slug}.ai_llm.ubuntu_rag.s02.aimod").is_dir()

        s1_rows = daemon.db.list_corpus_shard_files(local_slug, "ai_llm", "llm_lab", 1)
        s2_rows = daemon.db.list_corpus_shard_files(local_slug, "ai_llm", "llm_lab", 2)
        gd_rows = daemon.db.list_corpus_shard_files(local_slug, "gamedev_3d", "vrm_studio", 1)
        assert len(s1_rows) == 5 and len(s2_rows) == 3 and len(gd_rows) == 5

        # O(1) rescan stability: modify one file in s01 and verify it stays in shard_index == 1
        first_s1_rel = s1_rows[0]["rel_path"]
        target_file = local_root / first_s1_rel
        target_file.write_text(target_file.read_text(encoding="utf-8") + "\nUpdated benchmark metric.\n", encoding="utf-8")
        code_r, res_r = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={"force": True})
        assert code_r == 200 and res_r["scan"]["processed_files"] == 1
        updated_row = daemon.db.get_corpus_file(s1_rows[0]["path_key"])
        assert updated_row is not None and int(updated_row["shard_index"]) == 1

        # Verify C: 100.0 GB STORAGE_FLOOR_FREEZE writes 0 B
        (ai_dir / "npu_note_09.md").write_text("# Frozen Note\nOpenVINO NPU GGUF.\n", encoding="utf-8")
        daemon.telemetry.disk_free_gb_override = 99.3
        code_fz, res_fz = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={"force": True})
        assert code_fz == 200 and res_fz["status"] == "frozen_disk_floor"
        assert res_fz["scan"]["bytes_written"] == 0
        daemon.telemetry.disk_free_gb_override = 180.0

        # Unified Right-to-Forget: removes ALL local shards, staging .md files, index rows, and FTS5 rows
        code_fg, res_fg = _http_json(
            daemon.base_url,
            "/v1/self_study/forget_root",
            method="POST",
            payload={"root_slug": local_slug, "remove_config": True},
        )
        assert code_fg == 200 and res_fg["status"] == "ok"
        assert len(res_fg.get("trashed_mods") or []) == 3
        assert not list(cfg.managed_mods_dir.glob(f"reverie.rom.{local_slug}*.aimod"))
        assert not list((cfg.runtime_dir / "rom_staging").glob(f"{local_slug}*.md"))
        assert daemon.db.list_corpus_files(local_slug) == []
        assert daemon.db.search_corpus_fts("VrmBoneRig1", root_slug=local_slug) == []

        print("[PASS] Check 2: Micro-shard rotation (local+SSH), rescan stability, freeze 0B & Right-to-Forget")
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


# ---------------------------------------------------------------------------
# Check 3: 2-Stage FTS5 + CJK Bigram Recall & Grounded /v1/chat Integration
# ---------------------------------------------------------------------------


def check_3_fts5_cjk_recall_and_grounded_chat() -> None:
    """Verify unspaced Japanese recall, FTS5 operator injection safety, taxonomy & offline /v1/chat synthesis."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s16_recall_"))
    daemon: ReverieDaemon | None = None
    try:
        study_dir = tmp_dir / "kb_root"
        (study_dir / "avatar_rig").mkdir(parents=True)
        (study_dir / "npu_kernel").mkdir(parents=True)
        (study_dir / "avatar_rig" / "bone_shader.cs").write_text(
            "public class VrmBoneShader {\n"
            "  // VRMシェーダのボーン制御とBlendShape補正の実装メモ\n"
            "  // Humanoid rig mesh collider update loop\n"
            "}\n",
            encoding="utf-8",
        )
        (study_dir / "npu_kernel" / "preemption_design.md").write_text(
            "# NPUプリエンプション設計\n"
            "OpenVINO NPU 上で P2 バックグラウンド推論を P0 音声発話へ 38ms 以内でプリエンプションする設計。\n",
            encoding="utf-8",
        )

        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            host="127.0.0.1",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_loopback_port()}",
            workspace_roots=[tmp_dir],
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.telemetry.disk_free_gb_override = 180.0
        daemon.start()

        _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={"enabled": True, "study_roots": [str(study_dir)], "max_files_per_tick": 20},
        )
        code_s, res_s = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={})
        assert code_s == 200 and res_s["scan"]["processed_files"] == 2

        # Verify GET /v1/memory/taxonomy
        code_t, res_t = _http_json(daemon.base_url, "/v1/memory/taxonomy")
        assert code_t == 200 and res_t["status"] == "ok"
        tax = res_t["taxonomy"]
        assert tax["total_files"] == 2 and tax["total_shards"] == 2
        assert tax["by_genre"].get("gamedev_3d") == 1 and tax["by_genre"].get("ai_llm") == 1

        # Unspaced Japanese CJK bigram queries
        q1 = urllib.parse.quote("VRMシェーダのボーン制御")
        code_r1, res_r1 = _http_json(daemon.base_url, f"/v1/memory/recall?q={q1}&limit=4")
        assert code_r1 == 200 and res_r1["hit_count"] >= 1
        assert "bone_shader.cs" in res_r1["hits"][0]["rel_path"]
        assert res_r1["latency_ms"] < 50.0

        q2 = urllib.parse.quote("NPUプリエンプション設計")
        code_r2, res_r2 = _http_json(daemon.base_url, f"/v1/memory/recall?q={q2}&limit=4")
        assert code_r2 == 200 and res_r2["hit_count"] >= 1
        assert "preemption_design.md" in res_r2["hits"][0]["rel_path"]

        # Malicious FTS5 operator injection strings -> HTTP 200 & 0 SQLite errors
        for evil in ('NEAR("a" * ) OR : --', '"""(((***))) AND NOT ^ : ;', 'a-b:c* "unclosed'):
            qe = urllib.parse.quote(evil)
            code_e, res_e = _http_json(daemon.base_url, f"/v1/memory/recall?q={qe}&limit=4")
            assert code_e == 200 and res_e["status"] == "ok", f"FTS5 injection failed for {evil!r}: {res_e}"

        # Offline /v1/chat grounded recall injection
        code_ch, res_ch = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "NPUプリエンプション設計について教えて", "play_audio": False},
        )
        assert code_ch == 200 and res_ch["route"] == "chat"
        assert res_ch.get("recalled_shards"), f"Expected recalled_shards in chat response: {res_ch}"
        assert "preemption_design.md" in res_ch["reply"]

        print("[PASS] Check 3: 2-stage FTS5+CJK recall, injection immunity & offline grounded /v1/chat")
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


# ---------------------------------------------------------------------------
# Check 4: murmur_observer Zero-Audio Study & Multi-PC Murmurs + Privacy Shield
# ---------------------------------------------------------------------------


def check_4_murmur_observer_zero_audio_and_privacy() -> None:
    """Verify murmur_observer emits study+activity text-only murmurs with 0 TTS, privacy block & 0 PII."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s16_murmur_"))
    daemon: ReverieDaemon | None = None
    sse: _SseCollector | None = None
    mon_srv: http.server.ThreadingHTTPServer | None = None
    try:
        synth_ip = "192.168.55.44"  # synthetic-test-ip
        mon_state: dict[str, Any] = {
            "state": {
                "pcs": {
                    "notebook": {"online": True, "host": "SECRET-LAPTOP-HOST", "hw": {"cpu_pct": 22.0, "arc_util": 8.0}},
                    "desktop": {"online": True, "host": "SECRET-DESKTOP-HOST", "hw": {"cpu_pct": 15.0, "nv_util": 12.0}},
                }
            }
        }
        mon_srv, mon_url = _start_mock_pc_monitor(mon_state)

        study_dir = tmp_dir / "study_ai"
        (study_dir / "kernel_lab").mkdir(parents=True)
        (study_dir / "kernel_lab" / "lora_note.md").write_text(
            f"# OpenVINO LoRA Notes\nEndpoint {synth_ip} benchmark with Qwen NPU.\n",
            encoding="utf-8",
        )

        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            host="127.0.0.1",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_loopback_port()}",
            workspace_roots=[tmp_dir],
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.telemetry.disk_free_gb_override = 180.0
        daemon.murmur_engine.min_activity_interval_sec = 0.0
        daemon.start()

        # Switch to murmur_observer
        code_p, res_p = _http_json(
            daemon.base_url,
            "/v1/policy",
            method="POST",
            payload={"presence_mode": "murmur_observer"},
        )
        assert code_p == 200 and res_p["policy"]["presence_mode"] == "murmur_observer"

        # Verify 100% proactive audio/proposal/callback suppression
        cand = ProposalCandidate(
            proposal_id="p_test",
            category="casual_checkin",
            title="Test",
            speech_text="Hi",
            emotion="gentle",
            utility=0.9,
            confidence=0.9,
            app_exe="code.exe",
            focus_state=MICRO_PAUSE,
        )
        allowed, meta = daemon.presence.can_emit_proactive(cand)
        assert allowed is False and meta["reason"] == "murmur_observer_suppressed"
        tts_res = daemon.voice_relay.speak("hello", proactive=True, play_audio=False)
        assert tts_res["status"] == "suppressed" and tts_res["reason"] == "murmur_observer"
        stream_res = daemon.voice_relay.speak_stream(prompt="hello", proactive=True, play_audio=False)
        assert stream_res["status"] == "suppressed" and stream_res["tts_spoken"] is False
        ok_cb, reason_cb = daemon.dual_brain.callback_gate.can_deliver_voice(MICRO_PAUSE)
        assert ok_cb is False and reason_cb == "murmur_observer_suppressed"

        # Configure mesh + self-study
        _http_json(
            daemon.base_url,
            "/v1/mesh/config",
            method="POST",
            payload={"enabled": True, "pc_monitor_url": mon_url, "remote_busy_gpu_pct": 75.0},
        )
        daemon.multi_pc_mesh.poll_once(force=True)
        _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={"enabled": True, "study_roots": [str(study_dir)]},
        )

        sse = _SseCollector(f"{daemon.base_url}/v1/events/stream?replay=0")
        sse.start()

        # 1) Study progress murmur
        code_sc, res_sc = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={})
        assert code_sc == 200 and res_sc["scan"]["processed_files"] == 1
        evt_study = sse.wait_for("ambient_murmur", kind="study_progress", timeout=5.0)
        assert evt_study["play_audio"] is False and evt_study["text_only"] is True
        assert evt_study["inferred_genre"] == "ai_llm"

        # 2) Multi-PC GPU transition: desktop GPU 12% -> 89% while notebook edits code
        daemon.probe._cached_snapshot = WindowSnapshot(
            hwnd=101,
            pid=101,
            foreground_exe="Code.exe",
            foreground_title="corpus_taxonomy.py - Visual Studio Code",
            idle_sec=2.0,
            is_fullscreen_or_busy=False,
            captured_at=time.time(),
        )
        daemon.active_project = "reverie-core"
        mon_state["state"]["pcs"]["desktop"]["hw"]["nv_util"] = 89.0
        daemon.multi_pc_mesh.poll_once(force=True)

        code_ev, res_ev = _http_json(
            daemon.base_url,
            "/v1/murmurs/evaluate_once",
            method="POST",
            payload={"force": True, "use_cached": True},
        )
        assert code_ev == 200 and res_ev["emitted"] is True
        evt_act = sse.wait_for("ambient_murmur", kind="activity_observation", timeout=5.0)
        assert evt_act["play_audio"] is False and evt_act["text_only"] is True
        assert "desktop" in evt_act["pc_target"]
        assert "デスクトップPC" in evt_act["murmur_text"] or "Desktop PC" in evt_act["murmur_text"]

        # 3) Privacy shield suppresses murmurs when password manager is foreground
        daemon.probe._cached_snapshot = WindowSnapshot(
            hwnd=102,
            pid=102,
            foreground_exe="1Password.exe",
            foreground_title="1Password Vault - Secrets",
            idle_sec=1.0,
            is_fullscreen_or_busy=False,
            captured_at=time.time(),
        )
        code_priv, res_priv = _http_json(
            daemon.base_url,
            "/v1/murmurs/evaluate_once",
            method="POST",
            payload={"force": True, "use_cached": True},
        )
        assert code_priv == 200 and res_priv["emitted"] is False and res_priv["murmur"] is None

        # Verify 0 raw hostnames / usernames / IPs in recent murmurs
        code_rec, res_rec = _http_json(daemon.base_url, "/v1/murmurs/recent?limit=10")
        assert code_rec == 200 and len(res_rec["murmurs"]) >= 2
        joined_mrm = json.dumps(res_rec["murmurs"], ensure_ascii=False)
        for forbidden in ("SECRET-LAPTOP-HOST", "SECRET-DESKTOP-HOST", synth_ip):
            assert forbidden not in joined_mrm, f"Leaked {forbidden!r} into murmurs!"
        live_user = (getpass.getuser() or "").strip()
        if len(live_user) >= 3:
            assert live_user.lower() not in joined_mrm.lower(), "OS username leaked into murmurs!"

        print("[PASS] Check 4: murmur_observer zero-audio lock, study+multi-PC murmurs, privacy block & 0 PII")
    finally:
        if sse is not None:
            sse.close()
        if daemon is not None:
            daemon.stop()
        if mon_srv is not None:
            mon_srv.shutdown()
            mon_srv.server_close()
        _rmtree_force(tmp_dir)


# ---------------------------------------------------------------------------
# Check 5: Confirmation & Correction Feedback Learning
# ---------------------------------------------------------------------------


def check_5_murmur_feedback_and_preference_learning() -> None:
    """Verify button confirmation & natural chat correction update DB + workflow.confirmed_activities."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s16_fb_"))
    daemon: ReverieDaemon | None = None
    try:
        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            host="127.0.0.1",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_loopback_port()}",
            workspace_roots=[tmp_dir],
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.telemetry.disk_free_gb_override = 180.0
        daemon.policy.update({"presence_mode": "murmur_observer"}, persist=False)
        daemon.probe._cached_snapshot = WindowSnapshot(
            hwnd=103,
            pid=103,
            foreground_exe="Code.exe",
            foreground_title="main.py - Visual Studio Code",
            idle_sec=3.0,
            is_fullscreen_or_busy=False,
            captured_at=time.time(),
        )
        daemon.active_project = "reverie-core"
        daemon.start()

        # Emit observation #1 and confirm via POST /v1/murmurs/feedback
        code_e1, res_e1 = _http_json(
            daemon.base_url,
            "/v1/murmurs/evaluate_once",
            method="POST",
            payload={"force": True, "use_cached": True},
        )
        assert code_e1 == 200 and res_e1["emitted"] is True
        m1_id = res_e1["murmur"]["murmur_id"]

        code_f1, res_f1 = _http_json(
            daemon.base_url,
            "/v1/murmurs/feedback",
            method="POST",
            payload={"murmur_id": m1_id, "verdict": "confirm"},
        )
        assert code_f1 == 200 and res_f1["status"] == "ok" and res_f1["verdict"] == "confirm"
        row1 = daemon.db.get_activity_murmur(m1_id)
        assert row1 is not None and row1["feedback_verdict"] == "confirm"

        # Emit observation #2 and correct naturally via POST /v1/chat
        code_e2, res_e2 = _http_json(
            daemon.base_url,
            "/v1/murmurs/evaluate_once",
            method="POST",
            payload={"force": True, "use_cached": True},
        )
        assert code_e2 == 200 and res_e2["emitted"] is True
        m2_id = res_e2["murmur"]["murmur_id"]

        code_ch, res_ch = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "違うよ、今はVRMリグ調整をしてるよ", "play_audio": False},
        )
        assert code_ch == 200 and res_ch["route"] == "murmur_feedback", f"Unexpected chat route: {res_ch}"
        assert res_ch["feedback_result"]["verdict"] == "correct"
        row2 = daemon.db.get_activity_murmur(m2_id)
        assert row2 is not None and row2["feedback_verdict"] == "correct"
        assert "VRMリグ調整" in row2["corrected_activity"]
        assert row2["inferred_genre"] == "gamedev_3d"

        # Verify GET /v1/memory/preferences contains workflow.confirmed_activities
        code_pr, res_pr = _http_json(daemon.base_url, "/v1/memory/preferences")
        assert code_pr == 200
        prefs_by_key = {p["pref_key"]: p for p in res_pr["preferences"]}
        assert "workflow.confirmed_activities" in prefs_by_key, f"Missing confirmed_activities: {prefs_by_key}"
        assert "VRMリグ調整" in prefs_by_key["workflow.confirmed_activities"]["pref_value"]

        print("[PASS] Check 5: Murmur confirmation & natural chat correction distilled into preferences")
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


# ---------------------------------------------------------------------------
# Check 6: GUI Headless Self-Check, i18n Parity, HTML/ASCII Guards & Clean Export
# ---------------------------------------------------------------------------


def check_6_gui_i18n_html_and_public_export() -> None:
    """Verify Native GUI (< 100 ms close, < 45 MB RAM), i18n parity, HTML/BAT hygiene & clean export."""
    # 1) Native GUI headless self-check
    gui_res = run_headless_self_check()
    assert gui_res["status"] == "ok"
    assert float(gui_res["close_ms"]) < 100.0, f"GUI close exceeded 100 ms: {gui_res['close_ms']} ms"
    assert float(gui_res["private_mb"]) < 45.0, f"GUI RAM exceeded 45 MB: {gui_res['private_mb']} MB"

    # 2) Bilingual ui_i18n parity + 0 Simplified-Chinese leak chars
    assert set(STRINGS["ja"]) == set(STRINGS["en"]), "ui_i18n key mismatch"
    for required_key in (
        "mode_murmur",
        "murmur_section_title",
        "btn_murmur_now",
        "btn_murmur_confirm",
        "btn_murmur_correct",
        "dlg_murmur_correct_title",
        "lbl_murmur_correct_prompt",
        "lbl_taxonomy_summary",
    ):
        assert required_key in STRINGS["ja"] and required_key in STRINGS["en"]

    for scan_file in (
        REPO_ROOT / "src" / "reverie" / "ui_i18n.py",
        REPO_ROOT / "src" / "reverie" / "memory" / "corpus_taxonomy.py",
        REPO_ROOT / "src" / "reverie" / "senses" / "murmur_engine.py",
        REPO_ROOT / "src" / "reverie" / "gui" / "native_gui.py",
        REPO_ROOT / "src" / "reverie" / "server" / "ui_avatar.html",
        REPO_ROOT / "src" / "reverie" / "server" / "ui_hud.html",
        REPO_ROOT / "README.md",
        REPO_ROOT / "README.ja.md",
    ):
        txt = scan_file.read_text(encoding="utf-8")
        m = _SIMPLIFIED_CN_LEAK_RE.search(txt)
        assert m is None, f"Simplified-Chinese leak char {m.group(0)!r} found in {scan_file.name}"

    # 3) HTML size & 0 external URL budgets
    av_bytes = (REPO_ROOT / "src" / "reverie" / "server" / "ui_avatar.html").read_bytes()
    hud_bytes = (REPO_ROOT / "src" / "reverie" / "server" / "ui_hud.html").read_bytes()
    assert len(av_bytes) < 68 * 1024, f"ui_avatar.html too large: {len(av_bytes)} B"
    assert len(hud_bytes) < 62 * 1024, f"ui_hud.html too large: {len(hud_bytes)} B"
    av_txt = av_bytes.decode("utf-8")
    hud_txt = hud_bytes.decode("utf-8")
    assert not re.search(r"https?://", av_txt, re.IGNORECASE)
    assert not re.search(r"https?://", hud_txt, re.IGNORECASE)
    assert "murmurBubble" in av_txt and "ambient_murmur" in av_txt
    import reverie as _rev; assert "murmur_observer" in hud_txt and "ambient_murmur" in hud_txt and f"v{_rev.__version__}" in hud_txt

    # 4) SETUP-REVERIE.bat pure ASCII + CRLF
    bat_bytes = (REPO_ROOT / "SETUP-REVERIE.bat").read_bytes()
    assert all(b < 128 for b in bat_bytes), "SETUP-REVERIE.bat contains non-ASCII byte"
    assert b"\r\n" in bat_bytes and b"\n" not in bat_bytes.replace(b"\r\n", b""), (
        "SETUP-REVERIE.bat must use CRLF line endings exclusively"
    )

    # 5) Clean public repo export includes all Phase 6 modules with 0 violations
    exporter_path = REPO_ROOT / "scripts" / "export_public_repo.py"
    spec = importlib.util.spec_from_file_location("export_public_repo_s16", exporter_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tmp_pub = Path(tempfile.mkdtemp(prefix="reverie_s16_pub_"))
    out_dir = tmp_pub / "public_export"
    try:
        exp_res = mod.export_public_repo(out_dir=out_dir, source_dir=REPO_ROOT, overwrite=True)
        assert exp_res["ok"] is True and exp_res["violations"] == [], f"Export violations: {exp_res['violations']}"
        for req_rel in (
            "src/reverie/memory/corpus_taxonomy.py",
            "src/reverie/senses/murmur_engine.py",
            "tests/test_taxonomy_recall_and_murmur_observer.py",
        ):
            assert (out_dir / req_rel).is_file(), f"Missing exported Phase 6 file: {req_rel}"
    finally:
        _rmtree_force(tmp_pub)

    print(
        f"[PASS] Check 6: GUI self-check (close={gui_res['close_ms']} ms, RAM={gui_res['private_mb']} MB), "
        f"i18n/HTML/BAT guards & clean public export (0 violations)"
    )


def check_7_fine_grained_browser_activity_and_dedup() -> None:
    """WP3 regression: fine-grained browser activity recognition, natural fallback & privacy block."""
    from types import SimpleNamespace
    from reverie.config import PolicyConfig
    from reverie.senses.murmur_engine import AmbientMurmurEngine
    from reverie.senses.privacy_filter import PrivacyFilter

    policy = PolicyConfig(presence_mode="murmur_observer")
    privacy = PrivacyFilter(policy)
    lang_box = {"lang": "ja"}
    engine = AmbientMurmurEngine(
        policy=policy,
        db=None,
        privacy=privacy,
        event_bus=None,
        telemetry=None,
        get_lang_cb=lambda: lang_box["lang"],
        min_activity_interval_sec=0.0,
    )

    def _obs(exe: str, title: str, idle_sec: float = 1.0, proj: str | None = None) -> dict | None:
        snap = SimpleNamespace(
            foreground_exe=exe,
            foreground_title=title,
            idle_sec=idle_sec,
            typing_velocity=0.5 if idle_sec < 5.0 else 0.0,
        )
        return engine.evaluate_activity_transition(probe_snapshot=snap, active_project=proj, force=True)

    # 1. Gemini typing vs browsing
    r_gem_type = _obs("chrome.exe", "Gemini - Google Chrome", idle_sec=1.2)
    assert r_gem_type is not None
    assert "Gemini" in r_gem_type["murmur_text"] and "プロンプト" in r_gem_type["murmur_text"]
    assert "一般・その他" not in r_gem_type["murmur_text"]
    assert r_gem_type["inferred_genre"] == "ai_llm"

    r_gem_read = _obs("msedge.exe", "Gemini - Microsoft Edge", idle_sec=14.0)
    assert r_gem_read is not None and "Gemini" in r_gem_read["murmur_text"]
    assert "設計や相談" in r_gem_read["murmur_text"]

    # 2. Tech / Writing / Video / SNS / Local dev
    r_gh = _obs("chrome.exe", "Pull Request #128 - GitHub - Google Chrome", idle_sec=8.0)
    assert r_gh is not None and "GitHub" in r_gh["murmur_text"]

    r_note = _obs("chrome.exe", "記事の下書き - note - Google Chrome", idle_sec=2.0)
    assert r_note is not None and r_note["inferred_genre"] == "writing_docs"

    r_yt = _obs("brave.exe", "Vulkan Tutorial - YouTube - Brave", idle_sec=20.0)
    assert r_yt is not None and "YouTube" in r_yt["murmur_text"]

    r_ag = _obs("Antigravity.exe", "Antigravity Workspace", idle_sec=1.0, proj="sample-app")
    assert r_ag is not None and "Antigravity" in r_ag["murmur_text"]

    # 3. Untitled browser tab & generic fallback must NEVER produce duplicated wording
    r_tab = _obs("chrome.exe", "新しいタブ - Google Chrome", idle_sec=2.0)
    assert r_tab is not None
    assert "一般・その他" not in r_tab["murmur_text"]
    assert r_tab["murmur_text"].count("ノートPC") <= 1

    r_unknown = _obs("unknown_tool.exe", "Untitled", idle_sec=10.0)
    assert r_unknown is not None
    assert "一般・その他" not in r_unknown["murmur_text"]
    assert r_unknown["murmur_text"].count("ノートPC") <= 1

    # 4. English i18n check
    lang_box["lang"] = "en"
    r_en = _obs("chrome.exe", "Gemini - Google Chrome", idle_sec=1.0)
    assert r_en is not None and "Gemini" in r_en["murmur_text"] and "prompt" in r_en["murmur_text"].lower()
    r_en_tab = _obs("chrome.exe", "New Tab - Google Chrome", idle_sec=8.0)
    assert r_en_tab is not None and "General / Misc" not in r_en_tab["murmur_text"]
    lang_box["lang"] = "ja"

    # 5. Privacy shield & raw URL/query stripping
    assert _obs("msedge.exe", "InPrivate - Microsoft Edge", idle_sec=1.0) is None
    assert _obs("chrome.exe", "Sign in - Accounts - Google Chrome", idle_sec=1.0) is None
    assert _obs("chrome.exe", "オンラインバンキング - 残高照会 - Google Chrome", idle_sec=1.0) is None
    r_url = _obs("chrome.exe", "https://example.invalid/private?token=secret123 - Google Chrome", idle_sec=2.0)
    assert r_url is not None
    assert "https://" not in r_url["murmur_text"] and "secret123" not in r_url["murmur_text"]

    print("[PASS] Check 7: Fine-grained browser activity murmurs (JA/EN), zero duplication & privacy gate")


def check_8_phase9_recall_rerank_daily_digest_and_forget() -> None:
    """Phase 9 (v0.9.0) regression: WP1 recency/activity/diversity/follow-up recall, WP2/WP3 DailyDigest,
    3-layer <=1600-char chat injection, multi-turn history, C: 100GB freeze 0B & forget_activity."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s16_phase9_"))
    daemon: ReverieDaemon | None = None
    mock_engram_srv: http.server.ThreadingHTTPServer | None = None
    captured_requests: list[dict[str, Any]] = []

    class _CaptureEngramHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            p = self.path.split("?", 1)[0]
            if p == "/health":
                body = json.dumps({"status": "ok", "ready": True, "device": "Intel(R) AI Boost"}).encode("utf-8")
            elif p == "/v1/mods/shelf":
                body = json.dumps({"status": "ok", "mods": [], "pinned_mods": []}).encode("utf-8")
            else:
                body = json.dumps({"status": "ok"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            p = self.path.split("?", 1)[0]
            n = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(n) if n > 0 else b"{}"
            try:
                req_json = json.loads(raw.decode("utf-8"))
            except Exception:
                req_json = {}
            captured_requests.append({"path": p, "body": req_json})
            if p == "/v1/chat/completions":
                out = {
                    "id": "chatcmpl-p9",
                    "choices": [
                        {"index": 0, "message": {"role": "assistant", "content": "承知したよ、直近の履歴とシャードを踏まえて確認したよ。"}}
                    ],
                    "ek_meta": {"auto_recalled_mods": []},
                }
            else:
                out = {"status": "ok"}
            body = json.dumps(out, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    try:
        live_user = (getpass.getuser() or "").strip()
        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            host="127.0.0.1",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_closed_loopback_port()}",
            workspace_roots=[tmp_dir],
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.telemetry.disk_free_gb_override = 180.0
        daemon.start()

        now = time.time()
        old_ts = now - 60.0 * 86400.0
        fresh_ts = now - 1200.0

        # Seed corpus for WP1: recency, recent-project boost, diversity cap, follow-up expansion
        # 4 files in the SAME shard (shard_mono) + 2 files in distinct shards (shard_alt1, shard_alt2)
        for idx in range(1, 5):
            daemon.db.upsert_corpus_file(
                path_key=f"local:alpha_mono/item_{idx}.md",
                root_slug="local_ws",
                rel_path=f"alpha_mono/item_{idx}.md",
                size_bytes=512,
                mtime_ns=int(fresh_ts * 1e9),
                content_sha256=f"sha_mono_{idx}",
                mod_id="reverie.rom.local_ws.ai_llm.alpha_mono.s01",
                excerpt_summary=f"QuantumScheduler pipeline tuning note {idx} for NPU latency budget.",
                ingested_at=fresh_ts,
                genre="ai_llm",
                project_tag="alpha_mono",
                shard_index=1,
            )
        daemon.db.upsert_corpus_file(
            path_key="local:beta_alt/scheduler_old.md",
            root_slug="local_ws",
            rel_path="beta_alt/scheduler_old.md",
            size_bytes=512,
            mtime_ns=int(old_ts * 1e9),
            content_sha256="sha_beta_old",
            mod_id="reverie.rom.local_ws.ai_llm.beta_alt.s01",
            excerpt_summary="QuantumScheduler pipeline tuning note legacy baseline.",
            ingested_at=old_ts,
            genre="ai_llm",
            project_tag="beta_alt",
            shard_index=1,
        )
        daemon.db.upsert_corpus_file(
            path_key="local:gamma_fresh/scheduler_fresh.md",
            root_slug="local_ws",
            rel_path="gamma_fresh/scheduler_fresh.md",
            size_bytes=512,
            mtime_ns=int(fresh_ts * 1e9),
            content_sha256="sha_gamma_fresh",
            mod_id="reverie.rom.local_ws.ai_llm.gamma_fresh.s01",
            excerpt_summary="QuantumScheduler pipeline tuning note fresh active work.",
            ingested_at=fresh_ts,
            genre="ai_llm",
            project_tag="gamma_fresh",
            shard_index=1,
        )

        # 1a) Recency + recent_project_tags boost + diversity cap (max 2 per shard when limit=4)
        rec = daemon.corpus_recall.recall(
            "QuantumScheduler pipeline tuning",
            recent_project_tags=["gamma_fresh"],
            limit=4,
            lang="ja",
            now_ts=now,
        )
        assert rec["latency_ms"] < 15.0, f"Recall too slow: {rec['latency_ms']} ms"
        hits = rec["hits"]
        assert len(hits) == 4
        assert hits[0]["project_tag"] == "gamma_fresh", f"Expected fresh recent project first, got {hits[0]}"
        mono_cnt = sum(1 for h in hits if h["mod_id"] == "reverie.rom.local_ws.ai_llm.alpha_mono.s01")
        assert mono_cnt <= 2, f"Diversity cap violated: {mono_cnt} hits from single shard"

        # 1b) Elliptical follow-up expansion from recent chat_turns
        prev_turns = [
            {
                "role": "user",
                "content": "QuantumScheduler の設定ファイルを確認して",
                "created_at": now - 120.0,
                "referenced_mods": ["reverie.rom.local_ws.ai_llm.gamma_fresh.s01"],
            },
            {
                "role": "assistant",
                "content": "gamma_fresh のシャードを確認したよ。",
                "created_at": now - 110.0,
                "referenced_mods": ["reverie.rom.local_ws.ai_llm.gamma_fresh.s01"],
            },
        ]
        rec_fu = daemon.corpus_recall.recall(
            "それをもっと詳しく教えて",
            recent_chat_turns=prev_turns,
            limit=3,
            lang="ja",
            now_ts=now,
        )
        assert rec_fu["expanded_query_used"] is True
        assert rec_fu["hit_count"] >= 1
        assert any("scheduler" in h["rel_path"].lower() for h in rec_fu["hits"])

        # 2) Seed Multi-PC episodes + activity_murmur_log (including confirmed/corrected & raw OS path trap) + prefs
        daemon.db.record_or_extend_episode(
            app_exe="code.exe",
            window_title=f"reverie-core - C:\\Users\\{live_user or 'devuser'}\\secret_proj\\main.py",
            active_project="gamma_fresh",
            focus_state="DEEP_FLOW",
            delta_sec=1800.0,
            summary="Implementing Phase 9 daily digest engine",
        )
        daemon.db.insert_activity_murmur(
            murmur_id="m_desk_1",
            kind="activity_observation",
            pc_target="desktop",
            inferred_genre="gamedev_3d",
            inferred_activity="ゲーム起動中",
            murmur_text="デスクトップPCでゲーム起動中だね！",
            created_at=now - 600.0,
        )
        daemon.db.update_activity_murmur_feedback(
            murmur_id="m_desk_1",
            feedback_verdict="correct",
            corrected_activity="Elden Ring 探索プレイ",
            corrected_genre="gamedev_3d",
            feedback_at=now - 550.0,
        )
        daemon.db.insert_activity_murmur(
            murmur_id="m_nb_1",
            kind="activity_observation",
            pc_target="notebook",
            inferred_genre="ai_llm",
            inferred_activity="Gemini と設計相談",
            murmur_text="Gemini と設計相談中だね！",
            created_at=now - 300.0,
        )
        daemon.db.upsert_preference(
            pref_key="workflow.focus_rhythm",
            category="workflow",
            display_label="集中リズム",
            pref_value="夜はAI設計とコード編集に集中する傾向",
            confidence=0.92,
            evidence_count=6,
            pinned=True,
        )

        # 2a) GET /v1/memory/daily_digest (< 15 ms, zero PII / raw OS paths, corrected label prioritized)
        code_dg, dg = _http_json(daemon.base_url, "/v1/memory/daily_digest?hours=24&lang=ja")
        assert code_dg == 200 and dg["status"] == "ok"
        assert dg["latency_ms"] < 15.0, f"Daily digest too slow: {dg['latency_ms']} ms"
        assert len(dg["prompt_digest_block"]) < 700
        desk_acts = dg["multi_pc_activities"]["nodes"]["desktop"]["activities"]
        assert desk_acts and desk_acts[0]["activity"] == "Elden Ring 探索プレイ"
        assert desk_acts[0]["confirmed"] is True
        assert dg["self_study_growth"]["total_indexed_files"] >= 6
        assert dg["self_study_growth"]["new_or_updated_files"] >= 5
        dg_dump = json.dumps(dg, ensure_ascii=False)
        assert "C:\\Users\\" not in dg_dump and "/home/" not in dg_dump
        if len(live_user) >= 3:
            assert live_user.lower() not in dg_dump.lower()

        # 2b) POST /v1/memory/daily_digest (offline fallback + silent 50Hz lip-sync + partner_reply SSE)
        sse = _SseCollector(f"{daemon.base_url}/v1/events/stream?replay=0")
        sse.start()
        try:
            code_dp, dp = _http_json(
                daemon.base_url,
                "/v1/memory/daily_digest",
                method="POST",
                payload={"hours": 24, "narrate": True, "crystallize": False, "play_audio": False, "lang": "ja"},
            )
            assert code_dp == 200 and dp["route"] == "daily_digest"
            assert "Elden Ring 探索プレイ" in dp["reply"]
            assert dp["tts"]["mode"] == "silent_lipsync"
            ev = sse.wait_for("partner_reply", timeout=3.0)
            assert "Elden Ring 探索プレイ" in str(ev.get("speech_text") or "")
        finally:
            sse.close()

        # 2c) Conversational temporal recap question via POST /v1/chat
        code_q, res_q = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "今日何してたっけ？", "play_audio": False},
        )
        assert code_q == 200 and res_q["route"] == "daily_digest"
        assert "Elden Ring 探索プレイ" in res_q["reply"]
        assert res_q["memory_context"]["used_activity_digest"] is True

        # 2d) C: < 100.0 GB hard floor freeze -> 0 bytes written; normal -> daily .aimod crystallized
        code_fl, _ = _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={"disk_min_free_gb": 100.0, "enforce_c_drive_floor": True},
        )
        assert code_fl == 200
        daemon.telemetry.disk_free_gb_override = 99.1
        code_cf, res_cf = _http_json(
            daemon.base_url,
            "/v1/memory/daily_digest",
            method="POST",
            payload={"hours": 24, "narrate": False, "crystallize": True},
        )
        assert code_cf == 200
        assert res_cf["crystallize_result"]["status"] == "frozen_disk_floor"
        assert res_cf["crystallize_result"]["bytes_written"] == 0
        assert not list(cfg.managed_mods_dir.glob("reverie.journal.daily_*.aimod"))

        daemon.telemetry.disk_free_gb_override = 180.0
        code_co, res_co = _http_json(
            daemon.base_url,
            "/v1/memory/daily_digest",
            method="POST",
            payload={"hours": 24, "narrate": False, "crystallize": True},
        )
        assert code_co == 200 and res_co["crystallize_result"]["status"] == "ok"
        assert res_co["crystallize_result"]["bytes_written"] > 0
        daily_mod_id = res_co["crystallize_result"]["mod_id"]
        daily_meta = json.loads((cfg.managed_mods_dir / f"{daily_mod_id}.aimod" / "reverie_meta.json").read_text(encoding="utf-8"))
        assert daily_meta["authored_by"] == "reverie-core"
        assert daily_meta["distribution_tier"] == "private_local"

        # 3) Multi-turn 3-layer chat injection with mock online :18080 (<= 1,600 chars budget)
        mock_engram_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CaptureEngramHandler)
        mock_engram_srv.daemon_threads = True
        threading.Thread(target=mock_engram_srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        daemon.engram.base_url = f"http://127.0.0.1:{mock_engram_srv.server_address[1]}"
        daemon.engram._circuit_open_until = 0.0

        code_c1, res_c1 = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "QuantumScheduler の設定について教えて", "play_audio": False},
        )
        assert code_c1 == 200 and res_c1["engram_online"] is True
        assert res_c1["memory_context"]["recalled_hit_count"] >= 1
        assert res_c1["memory_context"]["used_activity_digest"] is True
        assert res_c1["memory_context"]["injected_chars"] <= 1600

        captured_requests.clear()
        code_c2, res_c2 = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "それをもっと詳しく教えて", "play_audio": False},
        )
        assert code_c2 == 200 and res_c2["engram_online"] is True
        mc2 = res_c2["memory_context"]
        assert mc2["history_turns_used"] >= 2, f"Expected multi-turn history injected, got {mc2}"
        assert mc2["expanded_query_used"] is True
        assert mc2["injected_chars"] <= 1600
        chat_reqs = [r for r in captured_requests if r["path"] == "/v1/chat/completions"]
        assert chat_reqs, "Expected /v1/chat/completions call"
        sent_msgs = chat_reqs[-1]["body"]["messages"]
        assert len(sent_msgs) >= 4, f"Expected system + history turns + user, got {len(sent_msgs)}"
        assert "[直近マルチPC活動・習慣]" in sent_msgs[0]["content"]
        assert "[想起されたローカル/SSH学習知識]" in sent_msgs[0]["content"]

        # 4) POST /v1/memory/forget_activity: PC-scoped delete then 24h window delete
        code_fd, res_fd = _http_json(
            daemon.base_url,
            "/v1/memory/forget_activity",
            method="POST",
            payload={"hours": 24, "pc_target": "desktop", "include_chat_turns": False},
        )
        assert code_fd == 200 and res_fd["deleted_murmurs"] == 1 and res_fd["deleted_episodes"] == 0
        _, dg_after_desk = _http_json(daemon.base_url, "/v1/memory/daily_digest?hours=24")
        assert "desktop" not in dg_after_desk["multi_pc_activities"]["nodes"]
        assert "notebook" in dg_after_desk["multi_pc_activities"]["nodes"]

        code_fa, res_fa = _http_json(
            daemon.base_url,
            "/v1/memory/forget_activity",
            method="POST",
            payload={"hours": 24, "include_chat_turns": False},
        )
        assert code_fa == 200 and res_fa["deleted_murmurs"] >= 1 and res_fa["deleted_episodes"] >= 1
        assert daemon.db.count_episodes() == 0

        print(
            f"[PASS] Check 8: Phase 9 recall ({rec['latency_ms']:.2f}ms), DailyDigest ({dg['latency_ms']:.2f}ms), "
            f"3-layer multi-turn chat ({mc2['injected_chars']}c<=1600c), floor 0B & forget_activity"
        )
    finally:
        if mock_engram_srv is not None:
            mock_engram_srv.shutdown()
            mock_engram_srv.server_close()
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    check_1_hybrid_classifier_and_zero_pii()
    check_2_micro_shard_rotation_and_forget()
    check_3_fts5_cjk_recall_and_grounded_chat()
    check_4_murmur_observer_zero_audio_and_privacy()
    check_5_murmur_feedback_and_preference_learning()
    check_6_gui_i18n_html_and_public_export()
    check_7_fine_grained_browser_activity_and_dedup()
    check_8_phase9_recall_rerank_daily_digest_and_forget()
    print("=== Suite #16 (test_taxonomy_recall_and_murmur_observer.py): 8/8 CHECKS PASS ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
