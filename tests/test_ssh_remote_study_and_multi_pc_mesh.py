"""Suite #15: Phase 5 (v0.5.0) Agentless SSH Read-Only Remote Self-Study,
Home LAN Multi-PC Context Mesh (pc-monitor :8090 + reverie-satellite) & Drop-In 3D VRM Hook.

7 deterministic, zero-popup, silent (port=0 / ephemeral free port, play_audio=False, root.withdraw()) checks:
  1. SSH config validation & option-injection block (HTTP 400 on dangerous targets/paths/OS user alias;
     HTTP 200 on clean Windows & Ubuntu targets; zero raw username/host in make_ssh_root_slug).
  2. Cross-OS stdin read-only inspector executed via local Python subprocess mock SshTransport:
     0 bytes remote mutation, fair round-robin across 3 sibling projects, .ssh/.env/.cache skip,
     full secret/remote-user/LAN-IP/CGNAT-IP scrubbing in private_local .aimod, O(1) unchanged skip,
     and 100.0 GB C: drive STORAGE_FLOOR_FREEZE (0 transport calls, 0 B written).
  3. Sleeping/offline remote fast skip via real SubprocessOpenSshTransport against closed loopback port
     (< 5.0 s, remote_offline_skipped, 0 popups) + Right-to-Forget on SSH root slug.
  4. PcMonitorHubBridge (:8090/api/state GET-only) raw hostname scrubbing, heavy GPU detection,
     offline /v1/chat multi-PC query, and game-aware SSH deferral until GPU cools down.
  5. Authenticated reverie-satellite security: disabled 403, missing/wrong Bearer 403, public WAN
     X-Forwarded-For 403, GET /v1/mesh/config never leaks raw token, valid 32-char Bearer LAN
     heartbeat accepted with privacy-shielded password manager scrubbing, and POST /v1/policy
     non-loopback still 403.
  6. Drop-in 3D VRM hook (GET /v1/avatar/vrm_meta with synthetic glTF header), ui_i18n JA == EN
     parity (0 Simplified-CN chars), headless Native GUI (Tab 3 SSH & Tab 4 Mesh, < 45 MB RAM),
     and Suite #12 OSS clean export (4/4 PASS).
  7. Authenticated LAN satellite 0.0.0.0 bind policy (strictly gated on port!=0 + enabled + >=32-char
     token, normalizing _bound_host to 127.0.0.1) & AmbientMurmurEngine._infer_remote_satellite_activity()
     regression (game/dev/browser detection, privacy/idle/OS-shell filtering, Priority 1.5 & Priority 2
     deferral tail).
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
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
TESTS_DIR = REPO_ROOT / "tests"
for _p in (str(SRC_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from reverie.config import ReverieConfig  # noqa: E402
from reverie.memory.self_study_config import make_ssh_root_slug  # noqa: E402
from reverie.memory.ssh_remote_learner import (  # noqa: E402
    SshCommandResult,
    SubprocessOpenSshTransport,
    resolve_ssh_binary,
)
from reverie.satellite.reverie_satellite import collect_local_sample, send_heartbeat  # noqa: E402
from reverie.server.daemon import ReverieDaemon  # noqa: E402
from reverie.ui_i18n import STRINGS  # noqa: E402

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_FORBIDDEN_CN_CHARS = tuple("\u8f7d\u6362\u8bbe\u8bca\u8fd0\u5173\u8bed\u6001")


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
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    hdrs = {"Accept": "application/json"}
    if data is not None:
        hdrs["Content-Type"] = "application/json; charset=utf-8"
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=hdrs, method=method)
    try:
        with _NO_PROXY.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw.strip() else {}
        except Exception:
            body = {"error": f"http_{err.code}", "raw": raw[:200]}
        return int(err.code), body


class _LocalSubprocessSshTransport:
    """Executes the exact stdin-fed _REMOTE_READONLY_INSPECTOR_PY locally via python subprocess."""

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
        payload_bytes = stdin_bytes
        if self.path_map:
            text = stdin_bytes.decode("utf-8")
            first_nl = text.find("\n")
            if first_nl > 0 and text.startswith("_REVERIE_CFG_JSON = "):
                cfg_lit = text[len("_REVERIE_CFG_JSON = ") : first_nl]
                cfg_obj = json.loads(json.loads(cfg_lit))
                rp = str(cfg_obj.get("remote_path") or "")
                if rp in self.path_map:
                    cfg_obj["remote_path"] = self.path_map[rp]
                    new_lit = json.dumps(json.dumps(cfg_obj, ensure_ascii=False))
                    payload_bytes = (f"_REVERIE_CFG_JSON = {new_lit}" + text[first_nl:]).encode("utf-8")
        proc = subprocess.run(
            [sys.executable, "-"],
            input=payload_bytes,
            capture_output=True,
            timeout=max(2.0, float(timeout_sec)),
        )
        return SshCommandResult(
            returncode=int(proc.returncode),
            stdout=proc.stdout or b"",
            stderr=proc.stderr or b"",
            timed_out=False,
        )


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int, str]]:
    snap: dict[str, tuple[int, int, str]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            rel = p.relative_to(root).as_posix()
            sha = hashlib.sha256(p.read_bytes()).hexdigest()
            snap[rel] = (int(st.st_size), int(st.st_mtime_ns), sha)
    return snap


def check_1_ssh_config_validation_and_option_injection_block() -> None:
    """Check 1: Block SSH option injection, shell metachars, sensitive remote paths & OS username alias."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s15_c1_"))
    daemon: ReverieDaemon | None = None
    try:
        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_free_port()}",
            enable_c_drive_floor_by_default=True,
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()

        os_user = (getpass.getuser() or "").strip().lower()
        bad_entries: list[dict[str, Any]] = [
            {"alias": "bad1", "ssh_target": "-oProxyCommand=calc", "remote_path": "D:/Workspace"},
            {"alias": "bad2", "ssh_target": "-V", "remote_path": "D:/Workspace"},
            {"alias": "bad3", "ssh_target": "user@host;rm -rf /", "remote_path": "/home/dev/work"},
            {"alias": "bad4", "ssh_target": "user@host with space", "remote_path": "/home/dev/work"},
            {"alias": "bad5", "ssh_target": "dev@linux-box", "remote_path": "/etc"},
            {"alias": "bad6", "ssh_target": "dev@linux-box", "remote_path": "~/.ssh"},
            {"alias": "bad7", "ssh_target": "dev@win-box", "remote_path": "C:/Windows"},
            {"alias": "bad8", "ssh_target": "dev@win-box", "remote_path": "C:/Users/dev/AppData/Roaming"},
        ]
        if os_user and len(os_user) >= 3:
            bad_entries.append(
                {"alias": os_user, "ssh_target": "dev@win-box", "remote_path": "D:/Workspace"}
            )

        for entry in bad_entries:
            code, body = _http_json(
                daemon.base_url,
                "/v1/self_study/config",
                method="POST",
                payload={"add_ssh_root": entry},
            )
            assert code == 400, f"Expected HTTP 400 for {entry}, got {code}: {body}"

        good_entries = [
            {
                "alias": "desktop_main",
                "ssh_target": "devuser@desktop-rig",
                "remote_path": "D:/Workspace",
                "port": 22,
                "remote_os": "windows",
                "linked_mesh_node": "desktop",
                "enabled": True,
            },
            {
                "alias": "ubuntu_box",
                "ssh_target": "builder@ubuntu-workstation",
                "remote_path": "/home/builder/projects",
                "port": 2222,
                "remote_os": "posix",
                "linked_mesh_node": "ubuntu",
                "enabled": True,
            },
        ]
        for entry in good_entries:
            code, body = _http_json(
                daemon.base_url,
                "/v1/self_study/config",
                method="POST",
                payload={"add_ssh_root": entry},
            )
            assert code == 200, f"Expected HTTP 200 for {entry}, got {code}: {body}"
            slug = body["config"]["ssh_root_slugs"][entry["alias"]]
            assert slug.startswith(f"ssh_{entry['alias']}_")
            for leak in ("devuser", "desktop-rig", "builder", "ubuntu-workstation"):
                assert leak not in slug, f"Raw target/user leaked into slug: {slug}"

        # Conversational self-study management via POST /v1/chat
        sim_remote = tmp_dir / "chat_ssh_sim"
        sim_remote.mkdir(parents=True)
        (sim_remote / "note.md").write_text("# Chat SSH\n", encoding="utf-8")
        daemon.ssh_learner.transport = _LocalSubprocessSshTransport({"~/workspace": str(sim_remote)})

        c_chat1, b_chat1 = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "Ubuntu機の ~/workspace をSSH学習に追加して"},
        )
        assert c_chat1 == 200 and b_chat1.get("route") == "self_study_manage" and b_chat1.get("status") == "ok"
        assert b_chat1["self_study_result"]["ssh_test"]["status"] == "ok"
        assert b_chat1["self_study_result"]["config"]["enabled"] is True

        c_chat2, b_chat2 = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "C:¥Windows を学習フォルダに追加して"},
        )
        assert c_chat2 == 200 and b_chat2.get("route") == "self_study_manage" and b_chat2.get("status") == "rejected"

        print("[PASS] Check 1: SSH config validation, option-injection block & chat self-study verified")
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_2_cross_os_ssh_crawl_round_robin_scrub_and_floor_freeze() -> None:
    """Check 2: Real stdin inspector, 0B remote mutation, 3-project round-robin, scrubbing, O(1) skip & 100GB freeze."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s15_c2_"))
    daemon: ReverieDaemon | None = None
    try:
        remote_sim = tmp_dir / "sim_remote_workspace"
        (remote_sim / "proj_alpha").mkdir(parents=True)
        (remote_sim / "proj_beta").mkdir(parents=True)
        (remote_sim / "proj_gamma").mkdir(parents=True)
        (remote_sim / ".ssh").mkdir(parents=True)
        (remote_sim / ".cache").mkdir(parents=True)

        fake_aws = "AKIA" + "IOSFODNN7EXAMPLE"
        fake_pw = "super_secret_pw_9981"
        synth_lan = "192.168.50.25"  # synthetic-test-ip
        synth_ts = "100.88.12.34"

        for i in range(8):
            (remote_sim / "proj_alpha" / f"doc_{i:02d}.md").write_text(
                f"# Alpha Doc {i}\nOwner: remoteuser99\nHome: /home/remoteuser99/work\n"
                f"API_KEY={fake_aws}\npassword={fake_pw}\nHost={synth_lan} TS={synth_ts}\n",
                encoding="utf-8",
            )
        for i in range(2):
            (remote_sim / "proj_beta" / f"spec_{i:02d}.md").write_text(
                f"# Beta Spec {i}\nNotes for project beta by remoteuser99.\n",
                encoding="utf-8",
            )
            (remote_sim / "proj_gamma" / f"note_{i:02d}.txt").write_text(
                f"Gamma Note {i} referencing {synth_lan}.\n",
                encoding="utf-8",
            )
        # Protected / secret files that MUST NEVER be read
        (remote_sim / ".ssh" / "id_rsa").write_text("PRIVATE_KEY_SHOULD_NOT_BE_READ\n", encoding="utf-8")
        (remote_sim / ".env").write_text("ENV_TOKEN=SHOULD_NOT_BE_READ_999\n", encoding="utf-8")
        (remote_sim / ".cache" / "cached.md").write_text("CACHE_SHOULD_NOT_BE_READ\n", encoding="utf-8")

        before_snap = _snapshot_tree(remote_sim)

        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_free_port()}",
            enable_c_drive_floor_by_default=True,
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.telemetry.disk_free_gb_override = 160.0
        daemon.multi_pc_mesh_config.update({"enabled": False}, persist=False)
        mock_transport = _LocalSubprocessSshTransport({"D:/SimRemoteWorkspace": str(remote_sim)})
        daemon.ssh_learner.transport = mock_transport
        daemon.start()

        ssh_entry = {
            "alias": "desktop_sim",
            "ssh_target": "remoteuser99@desktop-sim",
            "remote_path": "D:/SimRemoteWorkspace",
            "port": 22,
            "remote_os": "auto",
            "linked_mesh_node": "",
            "enabled": True,
        }
        code_cfg, _ = _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={"enabled": True, "max_files_per_tick": 3, "add_ssh_root": ssh_entry},
        )
        assert code_cfg == 200
        slug = make_ssh_root_slug(ssh_entry["alias"], ssh_entry["ssh_target"], ssh_entry["remote_path"])

        # Tick 1 (max_files_per_tick=3): MUST sample 1 file from EACH of the 3 sibling projects!
        code1, res1 = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={"force": True})
        assert code1 == 200 and res1["status"] == "ok", f"Tick 1 failed: {res1}"
        ssh1 = res1["ssh_scan"]
        assert ssh1["processed_files"] == 3, f"Expected 3 files on Tick 1, got {ssh1}"
        assert ssh1["buckets_sampled"] == 3, f"Expected 3 distinct project buckets, got {ssh1}"
        rows1 = daemon.db.list_corpus_files(slug, limit=50)
        top_dirs1 = {r["rel_path"].split("/", 1)[0] for r in rows1}
        assert top_dirs1 == {"proj_alpha", "proj_beta", "proj_gamma"}, f"Biased sampling: {top_dirs1}"

        # Verify compiled micro-shard .aimod dirs are private_local & scrubbed 100%
        shard_dirs = sorted(cfg.managed_mods_dir.glob(f"reverie.rom.{slug}*.aimod"))
        assert shard_dirs, f"Missing SSH ROM .aimod shard under {cfg.managed_mods_dir} for {slug}"
        digest_chunks: list[str] = []
        for mod_dir in shard_dirs:
            assert mod_dir.is_dir(), f"Missing SSH ROM .aimod: {mod_dir}"
            meta = json.loads((mod_dir / "reverie_meta.json").read_text(encoding="utf-8"))
            assert meta["distribution_tier"] == "private_local"
            assert meta["lifecycle_tier"] == "rom_corpus"
            digest_chunks.append((mod_dir / "knowledge.md").read_text(encoding="utf-8"))
        digest_text = "\n".join(digest_chunks)
        for forbidden in (
            fake_aws,
            fake_pw,
            "remoteuser99",
            synth_lan,
            synth_ts,
            "SHOULD_NOT_BE_READ",
            "PRIVATE_KEY_SHOULD_NOT_BE_READ",
        ):
            assert forbidden not in digest_text, f"Unscrubbed token {forbidden!r} leaked into SSH ROM shards"

        # Tick 2: raise max_files_per_tick=20 to ingest remaining 9 files, then Tick 3 must skip all 12 in O(1)
        _http_json(daemon.base_url, "/v1/self_study/config", method="POST", payload={"max_files_per_tick": 20})
        code2, res2 = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={"force": True})
        assert code2 == 200 and res2["ssh_scan"]["processed_files"] == 9
        assert res2["ssh_scan"]["skipped_unchanged"] == 3

        code3, res3 = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={"force": True})
        assert code3 == 200
        assert res3["ssh_scan"]["processed_files"] == 0
        assert res3["ssh_scan"]["skipped_unchanged"] == 12

        # Verify 0 bytes remote mutation
        after_snap = _snapshot_tree(remote_sim)
        assert after_snap == before_snap, "Simulated remote directory was mutated!"

        # Verify C: drive 100.0 GB STORAGE_FLOOR_FREEZE -> 0 transport calls, 0 B written!
        calls_before_freeze = len(mock_transport.calls)
        daemon.telemetry.disk_free_gb_override = 99.2
        code_f, res_f = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={"force": True})
        assert code_f == 200
        assert res_f["status"] == "frozen_disk_floor"
        assert res_f["storage_freeze_active"] is True
        assert len(mock_transport.calls) == calls_before_freeze, "SSH transport was invoked during STORAGE_FLOOR_FREEZE!"

        print("[PASS] Check 2: Cross-OS SSH read-only crawl, 3-project round-robin, scrubbing, O(1) skip & 100GB freeze")
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_3_offline_fast_skip_and_right_to_forget() -> None:
    """Check 3: Real ssh.exe fast skip against closed loopback port (< 5.0 s) & SSH Right-to-Forget."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s15_c3_"))
    daemon: ReverieDaemon | None = None
    try:
        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_free_port()}",
            enable_c_drive_floor_by_default=True,
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.telemetry.disk_free_gb_override = 160.0
        daemon.multi_pc_mesh_config.update({"enabled": False}, persist=False)
        daemon.start()

        closed_port = _pick_free_port()
        ssh_entry = {
            "alias": "sleeping_desktop",
            "ssh_target": "offlineuser@127.0.0.1",
            "remote_path": "D:/Workspace",
            "port": closed_port,
            "remote_os": "windows",
            "enabled": True,
        }
        code_add, add_body = _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={"enabled": True, "add_ssh_root": ssh_entry},
        )
        assert code_add == 200
        slug = add_body["config"]["ssh_root_slugs"]["sleeping_desktop"]

        # Test real SubprocessOpenSshTransport if ssh.exe exists (standard on Windows 10/11)
        if resolve_ssh_binary():
            assert isinstance(daemon.ssh_learner.transport, SubprocessOpenSshTransport)
            t0 = time.perf_counter()
            code_s, res_s = _http_json(
                daemon.base_url,
                "/v1/self_study/scan_once",
                method="POST",
                payload={"force": True},
                timeout=12.0,
            )
            elapsed = time.perf_counter() - t0
            assert code_s == 200
            assert elapsed < 5.0, f"Offline SSH skip took too long: {elapsed:.2f}s"
            assert res_s["ssh_scan"]["status"] == "remote_offline_skipped", f"Unexpected offline status: {res_s}"

            code_t, res_t = _http_json(
                daemon.base_url,
                "/v1/self_study/ssh_test",
                method="POST",
                payload=ssh_entry,
                timeout=10.0,
            )
            assert code_t == 200 and res_t["status"] == "unreachable"

        # Seed a synthetic SSH .aimod + index row and verify Right-to-Forget purges all of them cleanly
        mod_id = f"reverie.rom.{slug}"
        mod_dir = cfg.managed_mods_dir / f"{mod_id}.aimod"
        mod_dir.mkdir(parents=True, exist_ok=True)
        (mod_dir / "knowledge.md").write_text("# Temporary SSH digest\n", encoding="utf-8")
        daemon.governor.write_reverie_meta(
            mod_dir=mod_dir,
            mod_id=mod_id,
            lifecycle_tier="rom_corpus",
            source_episode_ids=[],
            importance_score=0.5,
            distribution_tier="private_local",
        )
        daemon.db.upsert_corpus_file(
            path_key=hashlib.sha256(f"{slug}:a.md".encode("utf-8")).hexdigest(),
            root_slug=slug,
            rel_path="a.md",
            size_bytes=10,
            mtime_ns=12345,
            content_sha256="deadbeef",
            mod_id=mod_id,
            excerpt_summary="test",
        )
        code_f, res_f = _http_json(
            daemon.base_url,
            "/v1/self_study/forget_root",
            method="POST",
            payload={"root_slug": slug, "remove_config": True},
        )
        assert code_f == 200 and res_f["status"] == "ok"
        assert res_f["config_removed"] is True
        assert res_f["deleted_index_rows"] == 1
        assert res_f["mod_action"] == "trashed"
        assert not mod_dir.exists()
        assert daemon.db.list_corpus_files(slug) == []
        assert daemon.self_study_config.remote_ssh_roots == []

        print("[PASS] Check 3: Sleeping/offline SSH fast skip (< 5.0 s) & SSH Right-to-Forget verified")
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_4_pc_monitor_hub_bridge_and_game_aware_ssh_deferral() -> None:
    """Check 4: Read-only :8090/api/state bridge, raw hostname scrub, and game-aware SSH deferral."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s15_c4_"))
    mock_state: dict[str, Any] = {"desktop_gpu": 84.0, "methods": []}

    class _MockPcMonitorHandler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            mock_state["methods"].append(("GET", self.path))
            if self.path == "/api/state":
                obj = {
                    "pcs": {
                        "notebook": {
                            "online": True,
                            "host": "RAW-NOTEBOOK-HOSTNAME",
                            "hw": {"cpu": 18.5, "disk_c_free_gb": 152.4},
                        },
                        "desktop": {
                            "online": True,
                            "host": "RAW-DESKTOP-HOSTNAME",
                            "hw": {
                                "cpu": 44.0,
                                "arc_present": True,
                                "arc_util": mock_state["desktop_gpu"],
                                "arc_mem_used": 9200 * 1024 * 1024,
                                "arc_mem_total": 24576 * 1024 * 1024,
                                "arc_temp": 66.0,
                                "amd_present": True,
                                "amd_util": 8.5,
                                "disk_c_free_gb": 210.0,
                            },
                        },
                        "ubuntu": {"online": False, "host": "RAW-UBUNTU-HOSTNAME"},
                    },
                    "alerts": [{"msg": "desktop RAW-DESKTOP-HOSTNAME gpu warm"}],
                }
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            mock_state["methods"].append(("POST", self.path))
            self.send_response(405)
            self.end_headers()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockPcMonitorHandler)
    httpd.daemon_threads = True
    mon_port = int(httpd.server_address[1])
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    daemon: ReverieDaemon | None = None
    try:
        sim_remote = tmp_dir / "desktop_docs"
        sim_remote.mkdir(parents=True)
        (sim_remote / "readme.md").write_text("# Desktop Project\nHello from desktop.\n", encoding="utf-8")

        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_free_port()}",
            enable_c_drive_floor_by_default=True,
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.telemetry.disk_free_gb_override = 160.0
        mock_transport = _LocalSubprocessSshTransport({"D:/DesktopDocs": str(sim_remote)})
        daemon.ssh_learner.transport = mock_transport
        daemon.start()

        code_mc, _ = _http_json(
            daemon.base_url,
            "/v1/mesh/config",
            method="POST",
            payload={
                "enabled": True,
                "pc_monitor_url": f"http://127.0.0.1:{mon_port}",
                "defer_ssh_when_remote_busy": True,
                "remote_busy_gpu_pct": 75.0,
            },
        )
        assert code_mc == 200

        code_ms, mesh = _http_json(daemon.base_url, "/v1/mesh/status?refresh=1")
        assert code_ms == 200 and mesh["hub_online"] is True
        raw_json = json.dumps(mesh, ensure_ascii=False)
        for leak in ("RAW-DESKTOP-HOSTNAME", "RAW-NOTEBOOK-HOSTNAME", "RAW-UBUNTU-HOSTNAME"):
            assert leak not in raw_json, f"Raw OS hostname leaked in /v1/mesh/status: {leak}"
        desk = mesh["nodes"]["desktop"]
        assert desk["activity_state"] == "heavy_game_or_compute"
        assert desk["busy_defer_ssh"] is True
        assert desk["vram_used_mb"] == 9200.0 and desk["vram_total_mb"] == 24576.0
        assert mesh["nodes"]["ubuntu"]["online"] is False

        # Offline /v1/chat multi-PC query reports live sanitized status
        code_chat, chat = _http_json(
            daemon.base_url,
            "/v1/chat",
            method="POST",
            payload={"text": "デスクトップPC今どんな状態？", "play_audio": False},
        )
        assert code_chat == 200 and "desktop" in chat["reply"] and "84%" in chat["reply"]

        # Register desktop SSH root linked to mesh node "desktop" -> MUST defer while GPU=84%!
        _http_json(
            daemon.base_url,
            "/v1/self_study/config",
            method="POST",
            payload={
                "enabled": True,
                "add_ssh_root": {
                    "alias": "desktop_rig",
                    "ssh_target": "dev@desktop-host",
                    "remote_path": "D:/DesktopDocs",
                    "remote_os": "auto",
                    "linked_mesh_node": "desktop",
                    "enabled": True,
                },
            },
        )
        code_d, res_d = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={})
        assert code_d == 200
        assert res_d["ssh_scan"]["status"] == "deferred_remote_busy", f"Expected deferral: {res_d}"
        assert len(mock_transport.calls) == 0, "SSH transport must not be called while remote GPU >= 75%"

        # Cool desktop GPU down to 10% -> scan_once MUST now proceed!
        mock_state["desktop_gpu"] = 10.0
        code_ok, res_ok = _http_json(daemon.base_url, "/v1/self_study/scan_once", method="POST", payload={})
        assert code_ok == 200
        assert res_ok["ssh_scan"]["status"] == "ok" and res_ok["ssh_scan"]["processed_files"] == 1
        assert len(mock_transport.calls) == 1

        # Verify pc-monitor bridge ONLY ever issued GET requests
        assert mock_state["methods"] and all(m == "GET" for m, _p in mock_state["methods"])

        print("[PASS] Check 4: PcMonitorHubBridge GET-only, hostname scrub & game-aware SSH deferral verified")
    finally:
        if daemon is not None:
            daemon.stop()
        httpd.shutdown()
        httpd.server_close()
        _rmtree_force(tmp_dir)


def check_5_authenticated_satellite_security_and_loopback_isolation() -> None:
    """Check 5: Satellite Bearer auth, WAN block, token hiding, privacy scrub & loopback isolation."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s15_c5_"))
    daemon: ReverieDaemon | None = None
    try:
        cfg = ReverieConfig.from_runtime_dir(
            tmp_dir / "runtime",
            port=0,
            engram_url=f"http://127.0.0.1:{_pick_free_port()}",
        )
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()

        secret_token = "rev_sat_tok_0123456789abcdef01234567"
        lan_ip = "192.168.50.30"  # synthetic-test-ip

        # 5a. Disabled by default -> 403
        code_dis, _ = _http_json(
            daemon.base_url,
            "/v1/mesh/satellite_heartbeat",
            method="POST",
            payload={"node_id": "desktop", "foreground_app": "code.exe"},
            headers={"Authorization": f"Bearer {secret_token}"},
        )
        assert code_dis == 403

        # 5b. Enable satellite + configure 32+ char token, confirm GET /v1/mesh/config never leaks raw token
        code_cfg, cfg_res = _http_json(
            daemon.base_url,
            "/v1/mesh/config",
            method="POST",
            payload={
                "allow_authenticated_lan_satellite": True,
                "satellite_shared_token": secret_token,
            },
        )
        assert code_cfg == 200 and cfg_res["config"]["token_configured"] is True
        assert secret_token not in json.dumps(cfg_res)

        code_get, get_res = _http_json(daemon.base_url, "/v1/mesh/config")
        assert code_get == 200 and get_res["config"]["token_configured"] is True
        assert secret_token not in json.dumps(get_res)

        # 5c. Missing / wrong Bearer token -> 403
        c_no_tok, _ = _http_json(
            daemon.base_url,
            "/v1/mesh/satellite_heartbeat",
            method="POST",
            payload={"node_id": "desktop"},
        )
        assert c_no_tok == 403
        c_bad_tok, _ = _http_json(
            daemon.base_url,
            "/v1/mesh/satellite_heartbeat",
            method="POST",
            payload={"node_id": "desktop"},
            headers={"Authorization": "Bearer wrong_token_value_12345678901234"},
        )
        assert c_bad_tok == 403

        # 5d. Public WAN X-Forwarded-For -> 403 even with valid Bearer token
        c_wan, _ = _http_json(
            daemon.base_url,
            "/v1/mesh/satellite_heartbeat",
            method="POST",
            payload={"node_id": "desktop"},
            headers={
                "Authorization": f"Bearer {secret_token}",
                "X-Forwarded-For": "198.51.100.7",
            },
        )
        assert c_wan == 403

        # 5e. Valid LAN heartbeat with password-manager title -> 200 & title scrubbed to [privacy_shielded]
        pm_sample = collect_local_sample(
            "desktop",
            foreground_exe_override="1Password.exe",
            foreground_title_override="1Password - Master Vault Secret",
            idle_sec_override=4.0,
        )
        assert pm_sample["privacy_shielded"] is True
        assert "Master Vault" not in pm_sample["foreground_summary"]

        # Also test server-side defense-in-depth with raw password manager payload directly over LAN XFF
        c_lan_pm, res_lan_pm = _http_json(
            daemon.base_url,
            "/v1/mesh/satellite_heartbeat",
            method="POST",
            payload={
                "node_id": "desktop",
                "foreground_app": "1Password.exe",
                "foreground_summary": "1Password - Secret Vault",
                "idle_sec": 3.0,
            },
            headers={
                "Authorization": f"Bearer {secret_token}",
                "X-Forwarded-For": lan_ip,
            },
        )
        assert c_lan_pm == 200 and res_lan_pm["privacy_shielded"] is True
        assert "Secret Vault" not in json.dumps(res_lan_pm)

        # Normal coding heartbeat via send_heartbeat helper
        code_ok, res_ok = send_heartbeat(
            daemon.base_url,
            secret_token,
            collect_local_sample(
                "desktop",
                foreground_exe_override="Code.exe",
                foreground_title_override="reverie-core - Visual Studio Code",
                idle_sec_override=2.5,
            ),
        )
        assert code_ok == 200 and res_ok["node"]["foreground_app"] == "Code.exe"

        # 5f. Non-loopback isolation: POST /v1/policy with X-Forwarded-For MUST STILL return 403!
        c_pol, _ = _http_json(
            daemon.base_url,
            "/v1/policy",
            method="POST",
            payload={"presence_mode": "companion_chat"},
            headers={
                "Authorization": f"Bearer {secret_token}",
                "X-Forwarded-For": lan_ip,
            },
        )
        assert c_pol == 403

        print("[PASS] Check 5: Authenticated reverie-satellite security & non-loopback isolation verified")
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_6_vrm_hook_i18n_headless_gui_and_oss_export() -> None:
    """Check 6: GET /v1/avatar/vrm_meta, ui_i18n parity (0 CN chars), headless GUI & Suite #12 export."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s15_c6_"))
    daemon: ReverieDaemon | None = None
    try:
        # 6a. ui_i18n JA == EN parity & 0 Simplified-CN leak chars
        assert set(STRINGS["ja"]) == set(STRINGS["en"])
        for lang_code in ("ja", "en"):
            for k, val in STRINGS[lang_code].items():
                for ch in _FORBIDDEN_CN_CHARS:
                    assert ch not in val, f"Simplified-CN char {ch!r} in ui_i18n[{lang_code}][{k}]"

        # 6b. GET /v1/avatar/vrm_meta with invalid stub vs valid 12-byte glTF header
        rt_dir = tmp_dir / "runtime"
        cfg = ReverieConfig.from_runtime_dir(rt_dir, port=0, engram_url=f"http://127.0.0.1:{_pick_free_port()}")
        daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
        daemon.start()

        c0, m0 = _http_json(daemon.base_url, "/v1/avatar/vrm_meta")
        assert c0 == 200 and m0["vrm_available"] is False and m0["format"] is None

        vrm_path = rt_dir / "avatar.vrm"
        vrm_path.write_bytes(b"NOT_GLTF_123")
        c_bad, m_bad = _http_json(daemon.base_url, "/v1/avatar/vrm_meta")
        assert c_bad == 200 and m_bad["vrm_available"] is False

        vrm_path.write_bytes(b"glTF\x02\x00\x00\x00\x0c\x00\x00\x00")
        c_ok, m_ok = _http_json(daemon.base_url, "/v1/avatar/vrm_meta")
        assert c_ok == 200
        assert m_ok["vrm_available"] is True
        assert m_ok["file_size_bytes"] == 12
        assert m_ok["format"] == "glb_vrm"
        assert str(rt_dir) not in json.dumps(m_ok)

        c_st, av_st = _http_json(daemon.base_url, "/v1/avatar/state")
        assert c_st == 200 and av_st["vrm_available"] is True

        # 6c. Headless Native GUI (Tab 3 SSH & Tab 4 Mesh, < 45 MB RAM)
        gui_proc = subprocess.run(
            [sys.executable, "-m", "reverie.gui", "--headless-self-check"],
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        assert gui_proc.returncode == 0, f"GUI self-check failed:\n{gui_proc.stdout}\n{gui_proc.stderr}"
        gui_res = json.loads(gui_proc.stdout)
        assert gui_res["status"] == "ok"
        assert gui_res["private_mb"] == 0.0 or gui_res["private_mb"] < 45.0

        # 6d. Suite #12 OSS clean export readiness (4/4 PASS)
        s12_proc = subprocess.run(
            [sys.executable, str(TESTS_DIR / "test_oss_release_readiness.py")],
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        assert s12_proc.returncode == 0, f"Suite #12 failed:\n{s12_proc.stdout}\n{s12_proc.stderr}"
        assert "4/4 CHECKS PASS" in s12_proc.stdout

        print(
            f"[PASS] Check 6: VRM glTF hook, i18n parity, headless GUI ({gui_res['private_mb']} MB) & Suite #12 PASS"
        )
    finally:
        if daemon is not None:
            daemon.stop()
        _rmtree_force(tmp_dir)


def check_7_lan_satellite_bind_and_remote_activity_murmur() -> None:
    """Check 7: LAN satellite 0.0.0.0 bind gating & _infer_remote_satellite_activity() regression."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="reverie_s15_c7_"))
    daemons: list[ReverieDaemon] = []
    try:
        valid_tok = "rev_sat_bind_tok_0123456789abcdef0123"

        def _start_with_mesh_cfg(
            name: str,
            *,
            port: int,
            allow_sat: bool,
            token: str,
        ) -> ReverieDaemon:
            rt = tmp_dir / name / "runtime"
            rt.mkdir(parents=True, exist_ok=True)
            (rt / "multi_pc_mesh.local.json").write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "allow_authenticated_lan_satellite": allow_sat,
                        "satellite_shared_token": token,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            cfg = ReverieConfig.from_runtime_dir(
                rt,
                host="127.0.0.1",
                port=port,
                engram_url=f"http://127.0.0.1:{_pick_free_port()}",
            )
            d = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
            daemons.append(d)
            d.start()
            return d

        # 7a. Disabled satellite on explicit port -> strictly 127.0.0.1
        d_dis = _start_with_mesh_cfg("bind_disabled", port=_pick_free_port(), allow_sat=False, token=valid_tok)
        assert d_dis._httpd is not None
        assert str(d_dis._httpd.server_address[0]) == "127.0.0.1"
        assert d_dis._bound_host == "127.0.0.1"

        # 7b. Enabled satellite with short token (< 32 chars) -> strictly 127.0.0.1
        d_short = _start_with_mesh_cfg("bind_short_tok", port=_pick_free_port(), allow_sat=True, token="short_token_123")
        assert d_short._httpd is not None
        assert str(d_short._httpd.server_address[0]) == "127.0.0.1"

        # 7c. Enabled satellite with valid token on ephemeral port=0 -> strictly 127.0.0.1
        d_ephem = _start_with_mesh_cfg("bind_port0", port=0, allow_sat=True, token=valid_tok)
        assert d_ephem._httpd is not None
        assert str(d_ephem._httpd.server_address[0]) == "127.0.0.1"

        # 7d. Enabled satellite with valid >=32-char token on explicit non-zero port -> binds 0.0.0.0,
        #     normalizes _bound_host & base_url to 127.0.0.1, and serves /health cleanly
        explicit_port = _pick_free_port()
        d_lan = _start_with_mesh_cfg("bind_lan_ok", port=explicit_port, allow_sat=True, token=valid_tok)
        assert d_lan._httpd is not None
        assert str(d_lan._httpd.server_address[0]) == "0.0.0.0"
        assert d_lan._bound_host == "127.0.0.1"
        assert d_lan.base_url == f"http://127.0.0.1:{explicit_port}"
        c_h, b_h = _http_json(d_lan.base_url, "/health")
        assert c_h == 200 and b_h["status"] == "ok"

        # 7e. AmbientMurmurEngine._infer_remote_satellite_activity() direct unit assertions
        eng = d_lan.murmur_engine
        # Guard filters: offline, privacy_shielded, idle >= 180s, OS shell
        assert (
            eng._infer_remote_satellite_activity(
                "desktop",
                {"online": False, "foreground_app": "SpaceQuest.exe", "foreground_summary": "SpaceQuest", "idle_sec": 1.0},
                "ja",
                False,
                "general",
                "作業",
            )
            is None
        )
        assert (
            eng._infer_remote_satellite_activity(
                "desktop",
                {"online": True, "foreground_app": "1Password.exe", "foreground_summary": "[privacy_shielded]", "idle_sec": 1.0},
                "ja",
                False,
                "general",
                "作業",
            )
            is None
        )
        assert (
            eng._infer_remote_satellite_activity(
                "desktop",
                {"online": True, "foreground_app": "SpaceQuest.exe", "foreground_summary": "SpaceQuest", "idle_sec": 180.0},
                "ja",
                False,
                "general",
                "作業",
            )
            is None
        )
        for shell_exe in ("explorer.exe", "LockApp.exe", "dwm.exe"):
            assert (
                eng._infer_remote_satellite_activity(
                    "desktop",
                    {"online": True, "foreground_app": shell_exe, "foreground_summary": "Desktop", "idle_sec": 2.0},
                    "ja",
                    False,
                    "general",
                    "作業",
                )
                is None
            )

        # Remote game (JA solo & EN dual-PC with local coding)
        game_info = {
            "online": True,
            "foreground_app": "SpaceQuest.exe",
            "foreground_summary": "SpaceQuest DX12",
            "gpu_util_pct": 68.0,
            "idle_sec": 4.0,
        }
        g_ja = eng._infer_remote_satellite_activity("desktop", game_info, "ja", False, "general", "ノートPC作業")
        assert g_ja is not None
        assert g_ja[0] == "desktop" and g_ja[1] == "gamedev_3d"
        assert "SpaceQuest DX12" in g_ja[3] and "プレイ中（起動中）" in g_ja[3]

        g_en_dual = eng._infer_remote_satellite_activity("desktop", game_info, "en", True, "ai_llm", "coding")
        assert g_en_dual is not None
        assert g_en_dual[0] == "desktop+notebook" and g_en_dual[1] == "ai_llm"
        assert "SpaceQuest DX12" in g_en_dual[3] and "Notebook" in g_en_dual[3]

        # Remote dev tool & browser
        dev_info = {
            "online": True,
            "foreground_app": "Code.exe",
            "foreground_summary": "engine-core - Visual Studio Code",
            "idle_sec": 2.0,
        }
        dev_ja = eng._infer_remote_satellite_activity("desktop", dev_info, "ja", True, "ai_llm", "コード編集")
        assert dev_ja is not None
        assert dev_ja[0] == "desktop+notebook" and dev_ja[1] == "ai_llm"
        assert "engine-core" in dev_ja[3]

        br_info = {
            "online": True,
            "foreground_app": "msedge.exe",
            "foreground_summary": "API Reference Portal",
            "idle_sec": 1.5,
        }
        br_ja = eng._infer_remote_satellite_activity("desktop", br_info, "ja", False, "general", "作業")
        assert br_ja is not None
        assert br_ja[0] == "desktop" and br_ja[1] == "general"
        assert "API Reference Portal" in br_ja[3]

        # 7f. Priority 1.5 end-to-end via satellite heartbeat + evaluate_activity_transition
        d_lan.policy.update({"presence_mode": "murmur_observer"})
        c_hb, _ = send_heartbeat(
            d_lan.base_url,
            valid_tok,
            collect_local_sample(
                "desktop",
                foreground_exe_override="SpaceQuest.exe",
                foreground_title_override="SpaceQuest DX12",
                idle_sec_override=3.0,
            ),
        )
        assert c_hb == 200
        m_sat = eng.evaluate_activity_transition(force=True)
        assert m_sat is not None and m_sat["pc_target"] == "desktop"
        assert "SpaceQuest DX12" in m_sat["murmur_text"]

        # 7g. Priority 2 fallback when satellite is idle >= 180s with heavy GPU & busy_defer_ssh toggle
        class _StubMesh:
            def __init__(self, defer: bool) -> None:
                self.defer = defer

            def get_status(self, refresh: bool = False) -> dict[str, Any]:
                return {
                    "nodes": {
                        "desktop": {
                            "online": True,
                            "activity_state": "heavy_game_or_compute",
                            "gpu_util_pct": 86.0,
                            "busy_defer_ssh": self.defer,
                            "foreground_app": "SpaceQuest.exe",
                            "foreground_summary": "SpaceQuest DX12",
                            "idle_sec": 240.0,
                        }
                    }
                }

        orig_mesh = eng.multi_pc_mesh
        try:
            eng.multi_pc_mesh = _StubMesh(defer=False)
            m_nondef = eng.evaluate_activity_transition(force=True)
            assert m_nondef is not None and "負荷に影響しない範囲" in m_nondef["murmur_text"]

            eng.multi_pc_mesh = _StubMesh(defer=True)
            m_def = eng.evaluate_activity_transition(force=True)
            assert m_def is not None and "SSH学習はそっと待機" in m_def["murmur_text"]
        finally:
            eng.multi_pc_mesh = orig_mesh

        print("[PASS] Check 7: LAN satellite 0.0.0.0 bind gating & _infer_remote_satellite_activity() verified")
    finally:
        for d in daemons:
            try:
                d.stop()
            except Exception:
                pass
        _rmtree_force(tmp_dir)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    check_1_ssh_config_validation_and_option_injection_block()
    check_2_cross_os_ssh_crawl_round_robin_scrub_and_floor_freeze()
    check_3_offline_fast_skip_and_right_to_forget()
    check_4_pc_monitor_hub_bridge_and_game_aware_ssh_deferral()
    check_5_authenticated_satellite_security_and_loopback_isolation()
    check_6_vrm_hook_i18n_headless_gui_and_oss_export()
    check_7_lan_satellite_bind_and_remote_activity_murmur()
    print("=== Suite #15 (test_ssh_remote_study_and_multi_pc_mesh.py): 7/7 CHECKS PASS ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
