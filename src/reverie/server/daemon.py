"""Local HTTP/SSE event bus daemon (127.0.0.1:18090) for reverie-core.

Provides mind-body decoupled REST + 50 Hz avatar/HUD SSE streaming, live policy
switching, verbal privacy delegation unlock, v0.5.0 sensory orchestration, sleep
consolidation, and sandboxed managed Mod governance using Python stdlib + psutil only.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import math
import queue
import re
import sys
import threading
import time
import urllib.parse
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from reverie import __version__ as REVERIE_VERSION

from reverie.agency.action_runner import (
    ActionSecurityViolationError,
    ApprovedActionRunner,
)
from reverie.agency.commitment_ledger import CommitmentLedger
from reverie.agency.dual_brain import (
    DualBrainCoordinator,
    classify_dual_brain_request,
    is_job_status_query,
)
from reverie.agency.focus_fsm import (
    DEEP_FLOW,
    IDLE_REVERIE,
    IMMERSIVE_LOCK,
    MICRO_PAUSE,
    PRIVACY_SHIELD,
    UserFocusFSM,
)
from reverie.agency.morning_briefing import (
    MorningBriefingEngine,
    parse_daily_focus_intent,
    parse_morning_briefing_intent,
)
from reverie.agency.proactive_gate import AdaptivePresenceEngine, ProposalCandidate
from reverie.agency.research_engine import (
    ResearchEngine,
    SSRFBlockedError,
    detect_research_intent,
    is_save_last_research_intent,
)
from reverie.agency.stuck_assist import (
    StuckDiagnosisEngine,
    detect_stuck_chat_intent,
    parse_resolution_report_intent,
)
from reverie.avatar.avatar_service import AvatarAssetSecurityError, AvatarService
from reverie.avatar.embodied_state import EmbodiedStateController
from reverie.avatar.lipsync_synth import synthesize_text_lipsync_50hz
from reverie.gui import launch_avatar_window, spawn_mascot_overlay, spawn_mascot_overlay_3d
from reverie.overlay.win32_overlay import (
    VALID_OVERLAY_BACKENDS,
    OverlayConfig,
    load_overlay_config,
    save_overlay_config,
)
from reverie.config import FORBIDDEN_LOCAL_PORT, PolicyConfig, ReverieConfig
from reverie.memory.context_prewarmer import ContextPreWarmer
from reverie.memory.corpus_taxonomy import CorpusRecallRouter
from reverie.memory.daily_digest import DailyDigestEngine
from reverie.memory.engram_client import EngramKernelClient
from reverie.memory.episodes_db import EpisodesDB
from reverie.memory.mod_governor import ModGovernanceViolationError, ModGovernor
from reverie.memory.working_memory import WorkingMemoryScratchpad, is_save_last_finding_intent
from reverie.memory.preference_profiler import PreferenceProfiler
from reverie.memory.rom_corpus_learner import ReadOnlyCorpusLearner, scrub_text_and_home
from reverie.memory.self_study_config import (
    SELF_STUDY_FILENAME,
    SelfStudyConfig,
    SelfStudyConfigError,
    parse_self_study_instruction,
)
from reverie.memory.sleep_consolidator import SleepConsolidator
from reverie.memory.ssh_remote_learner import SshRemoteCorpusLearner
from reverie.senses.clipboard_assist import (
    ClipboardAssistEngine,
    detect_clipboard_chat_intent,
)
from reverie.senses.log_watcher import BuildLogWatcher, LogWatcherSecurityError
from reverie.senses.multi_pc_mesh import (
    MULTI_PC_MESH_FILENAME,
    MultiPcMeshConfig,
    MultiPcMeshConfigError,
    PcMonitorHubBridge,
    is_allowed_satellite_peer,
)
from reverie.senses.murmur_engine import (
    AmbientMurmurEngine,
    parse_murmur_feedback_instruction,
)
from reverie.senses.privacy_filter import PrivacyFilter, scrub_sensitive_text
from reverie.senses.system_telemetry import SystemTelemetry
from reverie.senses.win32_probe import Win32Probe
from reverie.senses.workspace_detector import WorkspaceDetector
from reverie.sensory.glossary_curator import GlossaryCurator, parse_glossary_instruction
from reverie.sensory.screen_query_bridge import (
    ScreenQueryBridge,
    parse_screen_query_intent,
)
from reverie.sensory.voice_hud_relay import VoiceHudRelay
from reverie.ui_i18n import load_ui_prefs, save_ui_prefs

_MAX_REQUEST_BODY_BYTES = 8 * 1024 * 1024  # 8 MiB
_MAX_SATELLITE_BODY_BYTES = 16 * 1024  # 16 KiB
_MIN_SATELLITE_TOKEN_LEN = 24
_UI_HUD_PATH = Path(__file__).resolve().parent / "ui_hud.html"
_UI_AVATAR_PATH = Path(__file__).resolve().parent / "ui_avatar.html"
_VRM_RUNTIME_JS_PATH = Path(__file__).resolve().parent / "vrm_webgl_lite.js"
_NATUPY_LITE_JS_PATH = Path(__file__).resolve().parent / "natupy_lite.js"
_NATUPY_VOLUMES = frozenset(
    {"100", "200", "300", "400", "534.21", "635.07", "743.54", "859.93", "984.55"}
)
_NATUPY_CONDITIONS = frozenset({"none", "bra", "sports", "bikini"})
_MESH_STATUS_KEYWORDS = (
    "デスクトップ",
    "desktop",
    "ubuntu",
    "マルチpc",
    "multi-pc",
    "別pc",
    "他のpc",
    "gpu",
)


def _is_loopback_address(addr: str) -> bool:
    """Return True if *addr* represents a local loopback address."""
    cleaned = (addr or "").strip()
    if not cleaned:
        return False
    # Strip optional IPv6 brackets or port suffix on IPv4
    if cleaned.startswith("[") and "]" in cleaned:
        cleaned = cleaned[1 : cleaned.index("]")]
    elif cleaned.count(":") == 1 and "." in cleaned:
        cleaned = cleaned.split(":", 1)[0]
    lower = cleaned.lower()
    if lower in ("localhost", "127.0.0.1", "::1", "::ffff:127.0.0.1"):
        return True
    try:
        ip_obj = ipaddress.ip_address(cleaned)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
            return ip_obj.ipv4_mapped.is_loopback
        return ip_obj.is_loopback
    except ValueError:
        return False


def is_loopback_client(client_ip: str, headers: Any = None) -> bool:
    """Strictly verify loopback socket peer, all forwarding headers, Host, Origin, and Sec-Fetch-Site."""
    if not _is_loopback_address(client_ip):
        return False
    if headers is not None and hasattr(headers, "get"):
        get_all = getattr(headers, "get_all", None)
        xff_list = (
            [str(v) for v in (get_all("X-Forwarded-For") or []) if v]
            if callable(get_all)
            else ([str(headers.get("X-Forwarded-For"))] if headers.get("X-Forwarded-For") else [])
        )
        for xff in xff_list:
            for part in xff.split(","):
                if not _is_loopback_address(part):
                    return False
        fwd_list = (
            [str(v) for v in (get_all("Forwarded") or []) if v]
            if callable(get_all)
            else ([str(headers.get("Forwarded"))] if headers.get("Forwarded") else [])
        )
        for forwarded in fwd_list:
            for seg in forwarded.split(","):
                for kv in seg.split(";"):
                    kv_s = kv.strip()
                    if kv_s.lower().startswith("for="):
                        val = kv_s[4:].strip().strip('"')
                        if not _is_loopback_address(val):
                            return False
        host_hdr = headers.get("Host")
        if host_hdr:
            if not _is_loopback_address(str(host_hdr)):
                return False
        origin_hdr = headers.get("Origin")
        if origin_hdr:
            orig_s = str(origin_hdr).strip()
            if orig_s.lower() == "null":
                return False
            parsed_orig = urllib.parse.urlparse(orig_s)
            if not parsed_orig.hostname or not _is_loopback_address(parsed_orig.hostname):
                return False
        sfs = headers.get("Sec-Fetch-Site")
        if sfs and str(sfs).strip().lower() == "cross-site":
            return False
    return True


class EventBus:
    """Thread-safe local SSE event broadcaster with non-blocking shutdown."""

    def __init__(self, history_limit: int = 100) -> None:
        self._lock = threading.RLock()
        self._subscribers: set[queue.Queue[dict[str, Any] | None]] = set()
        self._recent: deque[dict[str, Any]] = deque(maxlen=max(1, history_limit))
        self._seq = 0
        self._closed = False

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def publish(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            seq = self._seq
            event: dict[str, Any] = dict(payload or {})
            event.setdefault("event_id", f"rev_{seq:06d}_{int(time.time() * 1000) % 100000}")
            event.setdefault("seq", seq)
            event.setdefault("timestamp", time.time())
            event["type"] = event_type
            event.setdefault("event_type", event_type)
            self._recent.append(event)
            subs = list(self._subscribers)

        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass
        return event

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._recent)
        if limit <= 0:
            return []
        return items[-limit:]

    def subscribe(self, replay: int = 0) -> queue.Queue[dict[str, Any] | None]:
        q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=256)
        with self._lock:
            if replay > 0:
                for item in list(self._recent)[-replay:]:
                    try:
                        q.put_nowait(item)
                    except queue.Full:
                        break
            if self._closed:
                q.put_nowait(None)
            else:
                self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any] | None]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def close_all(self) -> None:
        with self._lock:
            self._closed = True
            subs = list(self._subscribers)
            self._subscribers.clear()
        for q in subs:
            try:
                q.put_nowait(None)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(None)
                except Exception:
                    pass


def _is_client_disconnect_error(exc: BaseException | None) -> bool:
    """Return True when *exc* represents a normal client socket abort/reset."""
    if exc is None:
        return False
    if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
        return True
    if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (10053, 10054, 10058):
        return True
    return False


class _ReverieThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if _is_client_disconnect_error(exc):
            return
        super().handle_error(request, client_address)


class ReverieDaemon:
    """Resident partner orchestrator + loopback HTTP/SSE event bus daemon."""

    def __init__(
        self,
        config: ReverieConfig,
        enable_background_loop: bool = False,
        enable_sse_relay: bool = True,
    ) -> None:
        if config.port == FORBIDDEN_LOCAL_PORT:
            raise ValueError(
                f"Port {FORBIDDEN_LOCAL_PORT} is reserved for upstream Deep Cortex and cannot be bound locally."
            )
        config.ensure_dirs()
        self.config = config
        self.policy: PolicyConfig = config.policy
        self.enable_background_loop = bool(enable_background_loop)
        self.enable_sse_relay = bool(enable_sse_relay)

        self.probe = Win32Probe()
        self.privacy = PrivacyFilter(self.policy)
        self.workspace_detector = WorkspaceDetector(config.workspace_roots)
        self_study_path = config.runtime_dir / SELF_STUDY_FILENAME
        self.self_study_config = SelfStudyConfig.load(
            self_study_path,
            runtime_dir=config.runtime_dir,
        )
        self.telemetry = SystemTelemetry(
            managed_mods_dir=config.managed_mods_dir,
            vault_budget_mb=config.managed_vault_budget_mb,
            disk_green_gb=config.disk_green_gb,
            disk_yellow_gb=config.disk_yellow_gb,
        )
        if bool(getattr(config, "enable_c_drive_floor_by_default", False)) or self_study_path.is_file():
            self._sync_telemetry_from_self_study()
        self.db = EpisodesDB(config.episodes_db_path)
        self.fsm = UserFocusFSM()
        self.presence = AdaptivePresenceEngine(self.policy, self.db)
        self.engram = EngramKernelClient(
            config.engram_url,
            fast_probe_timeout_sec=config.fast_probe_timeout_sec,
        )
        self.prewarmer = ContextPreWarmer(self.engram, config.managed_mods_dir)
        self.governor = ModGovernor(
            managed_mods_dir=config.managed_mods_dir,
            engram=self.engram,
            db=self.db,
            trash_retention_days=config.trash_retention_days,
        )
        self.sleep = SleepConsolidator(
            db=self.db,
            engram=self.engram,
            governor=self.governor,
            runtime_dir=config.runtime_dir,
            managed_mods_dir=config.managed_mods_dir,
            telemetry=self.telemetry,
        )
        self.rom_learner = ReadOnlyCorpusLearner(
            config=self.self_study_config,
            db=self.db,
            engram=self.engram,
            governor=self.governor,
            telemetry=self.telemetry,
            runtime_dir=config.runtime_dir,
            managed_mods_dir=config.managed_mods_dir,
        )
        mesh_path = config.runtime_dir / MULTI_PC_MESH_FILENAME
        self.multi_pc_mesh_config = MultiPcMeshConfig.load(mesh_path)
        self.multi_pc_mesh = PcMonitorHubBridge(
            self.multi_pc_mesh_config,
            privacy_filter=self.privacy,
            timeout_sec=0.6,
        )
        self.ssh_learner = SshRemoteCorpusLearner(
            config=self.self_study_config,
            db=self.db,
            engram=self.engram,
            governor=self.governor,
            telemetry=self.telemetry,
            runtime_dir=config.runtime_dir,
            managed_mods_dir=config.managed_mods_dir,
            multi_pc_mesh=self.multi_pc_mesh,
            corpus_lock=self.rom_learner.corpus_lock,
        )
        self.preference_profiler = PreferenceProfiler(
            db=self.db,
            engram=self.engram,
            governor=self.governor,
            telemetry=self.telemetry,
            runtime_dir=config.runtime_dir,
            managed_mods_dir=config.managed_mods_dir,
            rom_learner=self.rom_learner,
            ssh_learner=self.ssh_learner,
            multi_pc_mesh=self.multi_pc_mesh,
        )
        self._last_self_study_mono: float = 0.0
        self._self_study_min_interval_sec: float = 60.0
        self.glossary = GlossaryCurator(
            engram=self.engram,
            governor=self.governor,
            managed_mods_dir=config.managed_mods_dir,
            db=self.db,
        )
        self.event_bus = EventBus(history_limit=120)
        self.embodied_state = EmbodiedStateController(event_bus=self.event_bus)
        self.sleep.embodied_state = self.embodied_state
        self.corpus_recall = CorpusRecallRouter(
            db=self.db,
            engram=self.engram,
            managed_mods_dir=config.managed_mods_dir,
        )
        self.research_engine = ResearchEngine(
            config=config,
            policy=self.policy,
            db=self.db,
            corpus_recall=self.corpus_recall,
        )
        self.commitments = CommitmentLedger(
            db=self.db,
            event_bus=self.event_bus,
        )
        self.working_memory = WorkingMemoryScratchpad(
            db=self.db,
            telemetry=self.telemetry,
        )
        self.stuck_assist = StuckDiagnosisEngine(
            config=config,
            db=self.db,
            corpus_recall=self.corpus_recall,
            privacy=self.privacy,
        )
        self.daily_digest = DailyDigestEngine(
            db=self.db,
            multi_pc_mesh=self.multi_pc_mesh,
            governor=self.governor,
            telemetry=self.telemetry,
            engram=self.engram,
            privacy=self.privacy,
            runtime_dir=config.runtime_dir,
            managed_mods_dir=config.managed_mods_dir,
        )
        self.morning_briefing = MorningBriefingEngine(
            db=self.db,
            commitments=self.commitments,
            working_memory=self.working_memory,
            policy=self.policy,
            telemetry=self.telemetry,
            event_bus=self.event_bus,
        )
        self.clipboard_assist = ClipboardAssistEngine(
            policy=self.policy,
            privacy=self.privacy,
            probe=self.probe,
            stuck_diagnosis=self.stuck_assist,
            research_engine=self.research_engine,
            commitments=self.commitments,
            working_memory=self.working_memory,
            engram=self.engram,
            event_bus=self.event_bus,
        )
        self.murmur_engine = AmbientMurmurEngine(
            policy=self.policy,
            db=self.db,
            privacy=self.privacy,
            event_bus=self.event_bus,
            telemetry=self.telemetry,
            multi_pc_mesh=self.multi_pc_mesh,
            preference_profiler=self.preference_profiler,
            get_lang_cb=lambda: str(load_ui_prefs(self.config.runtime_dir).get("lang") or "ja"),
        )
        self.screen_bridge = ScreenQueryBridge(
            policy=self.policy,
            probe=self.probe,
            privacy=self.privacy,
            engram=self.engram,
            prewarmer=self.prewarmer,
            db=self.db,
            glossary_curator=self.glossary,
            event_sink=self.event_bus.publish,
        )
        self.voice_relay = VoiceHudRelay(
            policy=self.policy,
            engram=self.engram,
            presence_engine=self.presence,
            publish_event_cb=self.event_bus.publish,
        )
        self.action_runner = ApprovedActionRunner(
            db=self.db,
            runtime_dir=config.runtime_dir,
            governor=self.governor,
            glossary=self.glossary,
            engram=self.engram,
            prewarmer=self.prewarmer,
            dual_brain=None,
            event_bus=self.event_bus,
        )
        self.dual_brain = DualBrainCoordinator(
            config=config,
            policy=self.policy,
            engram=self.engram,
            voice_relay=self.voice_relay,
            db=self.db,
            event_bus=self.event_bus,
            action_runner=self.action_runner,
            research_engine=self.research_engine,
            embodied_state=self.embodied_state,
            working_memory=self.working_memory,
            min_turn_gap_sec=config.callback_min_turn_gap_sec,
            play_audio=False,
        )
        self.action_runner.dual_brain = self.dual_brain
        self.avatar = AvatarService(
            runtime_dir=config.runtime_dir,
            assets_dir=config.avatar_assets_dir,
        )
        self.log_watcher = BuildLogWatcher(
            allowed_roots=config.workspace_roots,
            runtime_dir=config.runtime_dir,
            privacy=self.privacy,
        )
        for lp in config.watched_log_paths:
            try:
                self.log_watcher.register_log(lp, start_at_end=False)
            except Exception:
                pass
        if self.policy.auto_discover_project_logs:
            try:
                self.log_watcher.discover_project_logs(max_logs=8, max_depth=2, start_at_end=True)
            except Exception:
                pass
        self._tray_supervisor: Any = None
        self._last_power_saver_active: bool | None = None
        self._last_engram_status: dict[str, Any] | None = None
        self._log_error_count: int = 0
        self._asset_semaphore = threading.BoundedSemaphore(4)
        self._overlay_lock = threading.RLock()
        self._overlay_config: OverlayConfig = load_overlay_config(config.runtime_dir)
        self._overlay_proc: Any = None
        self._overlay_active_backend: str = str(self._overlay_config.backend or "25d")
        self._overlay_game_downgraded: bool = False

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._httpd: _ReverieThreadingHTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        self._bg_thread: threading.Thread | None = None
        self._bound_host: str = config.host
        self._bound_port: int = config.port
        self._started_at: float = time.time()
        self.active_project: str | None = None
        self._last_focus_state: str = self.fsm.current_state
        self._last_tick_ts: float = time.monotonic()
        self._demo_counter: int = 0

    @property
    def bound_port(self) -> int:
        return self._bound_port

    @property
    def base_url(self) -> str:
        return f"http://{self._bound_host}:{self._bound_port}"

    def _sync_telemetry_from_self_study(self) -> None:
        """Synchronize SystemTelemetry limits from the active SelfStudyConfig."""
        self.telemetry.configure_limits(
            vault_budget_mb=self.self_study_config.vault_budget_mb,
            disk_green_gb=max(
                self.config.disk_green_gb,
                self.self_study_config.disk_consolidate_free_gb,
            ),
            disk_hard_floor_gb=self.self_study_config.disk_min_free_gb,
            enforce_c_drive_floor=self.self_study_config.enforce_c_drive_floor,
        )

    def get_self_study_status(self) -> dict[str, Any]:
        """Return self-study configuration, telemetry, index counts, taxonomy, and local/SSH learner summary."""
        counts = self.db.count_corpus_files_by_root()
        ssh_summary = self.ssh_learner.get_status_summary()
        taxonomy = self.db.get_corpus_taxonomy_summary()
        return {
            "status": "ok",
            "config": self.self_study_config.snapshot(),
            "telemetry": self.telemetry.sample().to_dict(),
            "indexed_files_by_root": counts,
            "total_indexed_files": int(sum(counts.values())),
            "taxonomy": taxonomy,
            "last_scan_result": self.rom_learner.last_scan_result,
            "last_ssh_scan_result": self.ssh_learner.last_scan_result,
            "learner": self.rom_learner.get_status_summary(),
            "ssh_learner": ssh_summary,
            "remote_ssh_roots": ssh_summary["roots"],
        }

    def _emit_study_murmurs(
        self,
        local_scan: dict[str, Any] | None,
        ssh_scan: dict[str, Any] | None,
        *,
        emit_murmur: bool = False,
    ) -> list[dict[str, Any]]:
        """Emit silent text-only study progress murmurs when local/SSH scans indexed new files."""
        emitted: list[dict[str, Any]] = []
        total_indexed = int(sum(self.db.count_corpus_files_by_root().values()))
        if isinstance(local_scan, dict) and int(local_scan.get("processed_files") or 0) > 0:
            m = self.murmur_engine.on_study_scan_completed(
                source="local",
                processed_files=int(local_scan.get("processed_files") or 0),
                total_indexed_files=total_indexed,
                genres_touched=local_scan.get("genres_touched"),
                shards_updated=local_scan.get("shards_updated"),
                emit_murmur=emit_murmur,
            )
            if m is not None:
                emitted.append(m)
        if isinstance(ssh_scan, dict) and int(ssh_scan.get("processed_files") or 0) > 0:
            root_results = ssh_scan.get("root_results") or []
            any_root_emitted = False
            for r_res in root_results:
                if not isinstance(r_res, dict) or int(r_res.get("processed_files") or 0) <= 0:
                    continue
                m = self.murmur_engine.on_study_scan_completed(
                    source="ssh",
                    processed_files=int(r_res.get("processed_files") or 0),
                    total_indexed_files=total_indexed,
                    genres_touched=r_res.get("genres_touched") or ssh_scan.get("genres_touched"),
                    shards_updated=r_res.get("shards_updated") or ssh_scan.get("shards_updated"),
                    alias=str(r_res.get("alias") or ""),
                    linked_mesh_node=str(r_res.get("linked_mesh_node") or ""),
                    emit_murmur=emit_murmur,
                )
                if m is not None:
                    emitted.append(m)
                    any_root_emitted = True
            if not any_root_emitted:
                m = self.murmur_engine.on_study_scan_completed(
                    source="ssh",
                    processed_files=int(ssh_scan.get("processed_files") or 0),
                    total_indexed_files=total_indexed,
                    genres_touched=ssh_scan.get("genres_touched"),
                    shards_updated=ssh_scan.get("shards_updated"),
                    emit_murmur=emit_murmur,
                )
                if m is not None:
                    emitted.append(m)
        return emitted

    def start(self) -> tuple[str, int]:
        """Start the HTTP/SSE server, optional upstream SSE relay, and optional sense loop."""
        with self._lock:
            if self._httpd is not None:
                return self._bound_host, self._bound_port
            if self.config.port == FORBIDDEN_LOCAL_PORT:
                raise ValueError(f"Port {FORBIDDEN_LOCAL_PORT} is forbidden for local bind.")

            self._stop_event.clear()
            handler_cls = self._build_handler_class()
            allow_sat, sat_tok = self.multi_pc_mesh_config.get_satellite_auth_state()
            bind_host = self.config.host
            if (
                bind_host == "127.0.0.1"
                and self.config.port != 0
                and allow_sat
                and len(sat_tok) >= _MIN_SATELLITE_TOKEN_LEN
            ):
                bind_host = "0.0.0.0"
            self._httpd = _ReverieThreadingHTTPServer(
                (bind_host, self.config.port), handler_cls
            )
            host, port = self._httpd.server_address[:2]
            self._bound_host = "127.0.0.1" if str(host) in ("0.0.0.0", "") else str(host)
            self._bound_port = int(port)
            self._started_at = time.time()

            self._http_thread = threading.Thread(
                target=self._httpd.serve_forever,
                kwargs={"poll_interval": 0.2},
                name="reverie-http-server",
                daemon=True,
            )
            self._http_thread.start()

            if self.enable_sse_relay:
                self.voice_relay.start_relay()

            if self.enable_background_loop:
                self._bg_thread = threading.Thread(
                    target=self._background_sense_loop,
                    name="reverie-sense-loop",
                    daemon=True,
                )
                self._bg_thread.start()

            return self._bound_host, self._bound_port

    def stop(self) -> None:
        """Stop background threads, SSE relay, HTTP server, and SQLite connection cleanly."""
        self._stop_event.set()
        try:
            self.dual_brain.stop(timeout_sec=1.0)
        except Exception:
            pass
        try:
            self.voice_relay.close()
        except Exception:
            pass
        try:
            self.event_bus.publish("overlay_shutdown", {"reason": "daemon_stop"})
        except Exception:
            pass
        self._terminate_overlay_process()
        try:
            self.event_bus.close_all()
        except Exception:
            pass

        httpd = None
        http_thread = None
        bg_thread = None
        with self._lock:
            httpd = self._httpd
            self._httpd = None
            http_thread = self._http_thread
            self._http_thread = None
            bg_thread = self._bg_thread
            self._bg_thread = None

        if bg_thread is not None and bg_thread.is_alive():
            bg_thread.join(timeout=1.0)
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if http_thread is not None and http_thread.is_alive():
            http_thread.join(timeout=1.0)

        try:
            self.db.close()
        except Exception:
            pass

    def close(self) -> None:
        self.stop()

    def __enter__(self) -> "ReverieDaemon":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def _background_sense_loop(self) -> None:
        interval = max(0.25, float(self.config.poll_interval_sec))
        while not self._stop_event.is_set():
            try:
                self.run_sense_tick()
            except Exception:
                pass
            self._stop_event.wait(interval)

    def run_sense_tick(self, delta_sec: float | None = None) -> dict[str, Any]:
        """Run one deterministic Layer-0 sense + FSM + pre-warm + proactive cycle."""
        now_mono = time.monotonic()
        if delta_sec is None:
            delta_sec = max(0.1, min(30.0, now_mono - self._last_tick_ts))
        self._last_tick_ts = now_mono

        obs_mode = self.policy.observation_mode
        snap = self.probe.sample(observation_mode=obs_mode)
        decision = self.privacy.check_window(snap.foreground_exe, snap.foreground_title)
        focus_state = self.fsm.evaluate(
            snap,
            privacy_blocked=decision.blocked,
            idle_reverie_sec=self.config.idle_reverie_sec,
        )

        if focus_state != self._last_focus_state:
            self._last_focus_state = focus_state
            self.event_bus.publish(
                "state_change",
                {
                    "focus_state": focus_state,
                    "active_project": self.active_project,
                    "privacy_blocked": decision.blocked,
                },
            )

        # Privacy Shield 0 B guarantee: never write DB, never pre-warm, never OCR.
        if decision.blocked:
            return {
                "status": "privacy_shielded",
                "focus_state": PRIVACY_SHIELD,
                "privacy_blocked": True,
                "matched_category": decision.matched_category,
                "active_project": self.active_project,
                "episode_recorded": False,
                "ocr_called": False,
            }

        project = self.workspace_detector.detect_project(
            snap.foreground_exe, snap.foreground_title
        )
        if project:
            self.active_project = project

        ep_id = self.db.record_or_extend_episode(
            app_exe=snap.foreground_exe or "unknown",
            window_title=scrub_sensitive_text(snap.foreground_title or ""),
            active_project=self.active_project or "",
            focus_state=focus_state,
            delta_sec=float(delta_sec),
            summary="",
            source_kind="window_dwell",
        )

        prewarm_result: dict[str, Any] = {"status": "noop"}
        if self.active_project:
            prewarm_result = self.prewarmer.on_project_switch(self.active_project)

        ambient_result: dict[str, Any] = {"status": "skipped", "ocr_called": False}
        if obs_mode == "ambient_screen_learn":
            ambient_result = self.screen_bridge.run_ambient_screen_digest_tick(force=False)

        emitted_proposal: dict[str, Any] | None = None
        error_hint = str(ambient_result.get("error_hint") or "")
        if snap.stuck_pause_detected or error_hint:
            cand = self.presence.build_stuck_advice(
                app_exe=snap.foreground_exe or "unknown",
                focus_state=focus_state,
                active_project=self.active_project,
                context_hint=error_hint,
            )
            allowed, meta = self.presence.maybe_emit_proposal(cand)
            if allowed:
                emitted_proposal = cand.to_dict()
                self.event_bus.publish(
                    "ambient_proposal",
                    {
                        "proposal": emitted_proposal,
                        "speech_text": cand.speech_text,
                        "emotion": cand.emotion,
                        "focus_state": focus_state,
                        "active_project": self.active_project,
                        "actions": cand.actions,
                        "gate_meta": meta,
                    },
                )

        callbacks = self.dual_brain.poll_callbacks(focus_state=focus_state)

        # Auto-Avatar Power Saver sync
        power_state = self.avatar.compute_effective_power_state(
            focus_state=focus_state,
            engram_status=self._last_engram_status,
        )
        ps_active = bool(power_state.get("power_saver_active"))
        if self._last_power_saver_active is not None and ps_active != self._last_power_saver_active:
            self.event_bus.publish(
                "avatar_state_change",
                {
                    "power_saver_active": ps_active,
                    "power_state": power_state,
                    "focus_state": focus_state,
                },
            )
        self._last_power_saver_active = ps_active
        self.sync_overlay_game_power_save(focus_state=focus_state)

        # Incremental Build / Error Log Watcher integration
        log_scan = self.scan_watched_logs_now(
            app_exe=snap.foreground_exe or "unknown",
            focus_state=focus_state,
        )

        # Throttled background read-only self-study slice
        self_study_slice: dict[str, Any] | None = None
        study_eligible = (
            self.policy.presence_mode in ("silent_observer_rom", "murmur_observer")
            or (
                self.self_study_config.enabled
                and self.self_study_config.auto_study_on_idle
                and focus_state == IDLE_REVERIE
            )
        )
        game_active = bool(
            ((self._last_engram_status or {}).get("auto_game") or {}).get("game_active")
        )
        if (
            study_eligible
            and focus_state != IMMERSIVE_LOCK
            and not game_active
            and (now_mono - self._last_self_study_mono) >= self._self_study_min_interval_sec
            and (self.self_study_config.study_roots or self.self_study_config.remote_ssh_roots)
            and not self.telemetry.sample().storage_freeze_active
        ):
            self._last_self_study_mono = now_mono
            try:
                scan_slice = self.rom_learner.scan_once() if self.self_study_config.study_roots else None
                ssh_slice = None
                if self.self_study_config.remote_ssh_roots:
                    if self.multi_pc_mesh_config.enabled and self.multi_pc_mesh_config.pc_monitor_url:
                        self.multi_pc_mesh.poll_once(force=False)
                    ssh_slice = self.ssh_learner.scan_once(force=False)
                prof_slice = self.preference_profiler.refresh_profile(crystallize_mod=False)
                study_murmurs = self._emit_study_murmurs(scan_slice, ssh_slice)
                self_study_slice = {
                    "scan": scan_slice,
                    "ssh_scan": ssh_slice,
                    "profile": prof_slice,
                    "murmurs": study_murmurs,
                }
            except Exception:
                self_study_slice = None

        # Silent text-only activity observation murmur (murmur_observer mode)
        activity_murmur: dict[str, Any] | None = None
        if self.policy.presence_mode == "murmur_observer":
            try:
                activity_murmur = self.murmur_engine.evaluate_activity_transition(
                    probe_snapshot=snap,
                    active_project=self.active_project,
                    focus_state=focus_state,
                    force=False,
                )
            except Exception:
                activity_murmur = None

        # v0.10.0: Embodied state TTL/idle-wander tick & FocusFSM-aware proactive commitment reminder
        idle_val = float(getattr(snap, "idle_sec", 0.0) or 0.0)
        try:
            self.embodied_state.tick(idle_sec=idle_val)
        except Exception:
            pass
        commitment_reminder = self._proactive_commitment_tick(focus_state=focus_state)
        morning_briefing_auto = self._auto_morning_briefing_tick(
            focus_state=focus_state,
            idle_sec=idle_val,
            privacy_blocked=False,
        )

        return {
            "status": "ok",
            "focus_state": focus_state,
            "privacy_blocked": False,
            "active_project": self.active_project,
            "episode_id": ep_id,
            "episode_recorded": True,
            "prewarm": prewarm_result,
            "ambient": ambient_result,
            "emitted_proposal": emitted_proposal,
            "callbacks_delivered": callbacks,
            "power_saver_active": ps_active,
            "log_errors": log_scan["errors"],
            "log_error_actions": log_scan["proposed_actions"],
            "log_error_proposal": log_scan["proposal"],
            "self_study": self_study_slice,
            "activity_murmur": activity_murmur,
            "commitment_reminder": commitment_reminder,
            "morning_briefing_auto": morning_briefing_auto,
            "embodied_state": self.embodied_state.get_state(),
        }

    def _auto_morning_briefing_tick(
        self,
        *,
        focus_state: str,
        idle_sec: float,
        privacy_blocked: bool = False,
        now_ts: float | None = None,
        local_hour: int | None = None,
        play_audio: bool | None = None,
    ) -> dict[str, Any] | None:
        """朝初回（1日1回）および長時間離席復帰時の自動作戦会議チェック（距離感ガード厳守）。"""
        ui_lang = str(load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        try:
            ev = self.morning_briefing.maybe_emit_auto_briefing(
                focus_state=focus_state,
                idle_sec=idle_sec,
                privacy_blocked=privacy_blocked,
                presence_mode=self.policy.presence_mode,
                lang=ui_lang,
                now_ts=now_ts,
                local_hour=local_hour,
                storage_frozen=self._is_storage_frozen(),
            )
        except Exception:
            return None
        if ev is None:
            return None

        msg = str(ev.get("message") or "")
        if ev.get("delivery_mode") == "murmur_silent":
            self.event_bus.publish(
                "ambient_murmur",
                {
                    "kind": "morning_briefing",
                    "pc_target": "notebook",
                    "pc_label": "ノートPC" if ui_lang.startswith("ja") else "Notebook",
                    "murmur_text": msg,
                    "speak_audio": False,
                    "briefing_kind": ev.get("kind", "morning"),
                },
            )
        else:
            self.embodied_state.set_state("eureka", detail="morning_briefing", force=True)
            self._dispatch_partner_reply_speech(
                msg,
                emotion="sparkle",
                focus_state=focus_state,
                explicit_play_audio=play_audio,
                extra_partner_payload={"morning_briefing": ev.get("briefing")},
            )
        return ev

    def _proactive_commitment_tick(
        self,
        *,
        focus_state: str,
        now_ts: float | None = None,
        play_audio: bool | None = None,
    ) -> dict[str, Any] | None:
        """FocusFSM・プレゼンス・C: 100GB 床凍結を配慮して期限/一息リマインドを優しく声かけする。"""
        try:
            snap_tele = self.telemetry.sample()
            storage_frozen = bool(getattr(snap_tele, "storage_freeze_active", False))
        except Exception:
            storage_frozen = False
        ui_lang = str(load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        try:
            rem = self.commitments.pick_proactive_reminder(
                focus_state=focus_state,
                presence_mode=self.policy.presence_mode,
                now_ts=now_ts,
                storage_frozen=storage_frozen,
                lang=ui_lang,
            )
        except Exception:
            return None
        if rem is None:
            return None
        self.embodied_state.set_state("eureka", detail="commitment_reminder", force=True)
        self._dispatch_partner_reply_speech(
            str(rem.get("message") or ""),
            emotion=str(rem.get("emotion") or "sparkle"),
            focus_state=focus_state,
            explicit_play_audio=play_audio,
            extra_partner_payload={"commitment_reminder": rem.get("commitment")},
        )
        return rem

    def attach_tray_supervisor(self, tray: Any) -> None:
        """Attach an active Win32TraySupervisor so status/avatar endpoints expose hotkey info."""
        with self._lock:
            self._tray_supervisor = tray

    def _get_hotkeys_status(self) -> dict[str, Any]:
        with self._lock:
            tray = self._tray_supervisor
        if tray is not None and hasattr(tray, "get_status"):
            try:
                st = tray.get_status()
                if isinstance(st, dict):
                    return {
                        "enabled": bool(st.get("running")),
                        "registered_hotkeys": list(st.get("registered_hotkeys") or []),
                        "skipped_hotkeys": list(st.get("skipped_hotkeys") or []),
                    }
            except Exception:
                pass
        return {
            "enabled": False,
            "registered_hotkeys": [],
            "skipped_hotkeys": [],
        }

    def get_avatar_state(self, engram_status: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return full avatar stage state and emit SSE if game power-saver state changed."""
        if engram_status is None:
            engram_status = self.engram.status()
        self._last_engram_status = engram_status if isinstance(engram_status, dict) else None
        state = self.avatar.get_state(
            focus_state=self.fsm.current_state,
            engram_status=self._last_engram_status,
            hotkeys=self._get_hotkeys_status(),
        )
        ps_active = bool(state.get("power_saver_active"))
        if self._last_power_saver_active is not None and ps_active != self._last_power_saver_active:
            self.event_bus.publish(
                "avatar_state_change",
                {
                    "mode": state.get("mode"),
                    "config": state.get("config"),
                    "power_saver_active": ps_active,
                    "power_state": state.get("power_state"),
                    "focus_state": self.fsm.current_state,
                },
            )
        self._last_power_saver_active = ps_active
        state["embodied_state"] = self.embodied_state.get_state()
        return state

    def get_avatar_catalog(self, engram_status: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return multi-profile avatar catalog without exposing raw OS filesystem paths."""
        if engram_status is None:
            engram_status = self.engram.status()
        self._last_engram_status = engram_status if isinstance(engram_status, dict) else None
        return self.avatar.get_catalog(
            focus_state=self.fsm.current_state,
            engram_status=self._last_engram_status,
        )

    def _broadcast_avatar_updated(self, state: dict[str, Any], catalog: dict[str, Any]) -> None:
        payload = {
            "mode": state.get("mode"),
            "active_profile": catalog.get("active_profile"),
            "resolved_profile": catalog.get("resolved_profile"),
            "render_mode": catalog.get("render_mode"),
            "effective_mode": catalog.get("effective_mode"),
            "config": state.get("config"),
            "power_saver_active": state.get("power_saver_active"),
            "power_state": state.get("power_state"),
        }
        self.event_bus.publish("avatar_config_updated", payload)
        self.event_bus.publish("avatar_state_change", payload)

    def _overlay_proc_status(self) -> tuple[bool, int | None]:
        with self._overlay_lock:
            proc = self._overlay_proc
            if proc is not None:
                if proc.poll() is None:
                    return True, int(proc.pid)
                self._overlay_proc = None
            return False, None

    def _terminate_overlay_process(self, *, grace_sec: float = 0.08) -> None:
        with self._overlay_lock:
            proc = self._overlay_proc
            self._overlay_proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and grace_sec > 0.0:
                try:
                    proc.wait(timeout=grace_sec)
                except Exception:
                    pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=0.09)
                except Exception:
                    proc.kill()
                    try:
                        proc.wait(timeout=0.09)
                    except Exception:
                        pass
        except Exception:
            pass

    def _spawn_overlay_backend(self, backend: str, *, locked: bool) -> str | None:
        """Spawn the requested overlay backend process (`25d` or `3d_vrm`)."""
        eff = "3d_vrm" if str(backend) == "3d_vrm" else "25d"
        if self._stop_event.is_set():
            return None
        if eff == "3d_vrm":
            proc = spawn_mascot_overlay_3d(
                host=self._bound_host,
                port=self._bound_port,
                runtime_dir=self.config.runtime_dir,
                locked=locked,
            )
            tag = "win32_overlay_3d"
        else:
            proc = spawn_mascot_overlay(
                host=self._bound_host,
                port=self._bound_port,
                runtime_dir=self.config.runtime_dir,
                locked=locked,
            )
            tag = "win32_overlay"
        if proc is None:
            return None
        orphan = False
        with self._overlay_lock:
            if self._stop_event.is_set() or (
                self._overlay_proc is not None and self._overlay_proc.poll() is None
            ):
                orphan = True
            else:
                self._overlay_proc = proc
                self._overlay_active_backend = eff
        if orphan:
            try:
                proc.terminate()
                proc.wait(timeout=0.09)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=0.09)
                except Exception:
                    pass
            return None
        return tag

    def sync_overlay_game_power_save(
        self,
        *,
        focus_state: str | None = None,
        spawn_process: bool = True,
    ) -> dict[str, Any]:
        """Auto-fallback 3D VRM overlay -> 2.5D during IMMERSIVE_LOCK (0 MB 3D VRAM/RAM) and restore after."""
        eff_focus = str(focus_state or self.fsm.current_state or "")
        av_cfg = self.avatar.get_state(
            focus_state=eff_focus,
            engram_status=self._last_engram_status,
            hotkeys=self._get_hotkeys_status(),
        ).get("config") or {}
        auto_ps = bool(av_cfg.get("auto_power_save_in_game", True))
        in_game = (eff_focus == IMMERSIVE_LOCK) and auto_ps

        running, _pid = self._overlay_proc_status()
        changed = False
        with self._overlay_lock:
            cfg_backend = str(self._overlay_config.backend or "25d")
            enabled_now = bool(self._overlay_config.enabled)
            locked_now = bool(self._overlay_config.locked)

        if in_game and cfg_backend == "3d_vrm" and not self._overlay_game_downgraded:
            changed = True
            with self._overlay_lock:
                self._overlay_game_downgraded = True
                self._overlay_active_backend = "25d"
            if running:
                self.event_bus.publish("overlay_shutdown", {"reason": "game_power_save"})
                self._terminate_overlay_process(grace_sec=0.04)
            if spawn_process and (running or enabled_now):
                self._spawn_overlay_backend("25d", locked=locked_now)
        elif (not in_game) and self._overlay_game_downgraded:
            changed = True
            with self._overlay_lock:
                self._overlay_game_downgraded = False
                target_b = str(self._overlay_config.backend or "25d")
                self._overlay_active_backend = target_b
            if running and target_b == "3d_vrm":
                self.event_bus.publish("overlay_shutdown", {"reason": "game_power_save_restore"})
                self._terminate_overlay_process(grace_sec=0.04)
            if spawn_process and (running or enabled_now) and target_b == "3d_vrm":
                self._spawn_overlay_backend("3d_vrm", locked=locked_now)

        status = self.get_overlay_status()
        if changed:
            self.event_bus.publish(
                "overlay_state_updated",
                {
                    "reason": "game_power_save" if self._overlay_game_downgraded else "game_power_save_restore",
                    "backend": status["backend"],
                    "active_backend": status["active_backend"],
                    "game_downgraded": status["game_downgraded"],
                    "config": status["config"],
                    "running": status["running"],
                    "pid": status["pid"],
                    "effective_avatar_mode": status["effective_avatar_mode"],
                },
            )
        return status

    def get_overlay_status(self) -> dict[str, Any]:
        """Return Win32 desktop mascot overlay status (zero raw filesystem paths)."""
        running, pid = self._overlay_proc_status()
        with self._overlay_lock:
            cfg_dict = self._overlay_config.to_dict()
            cfg_backend = str(cfg_dict.get("backend") or "25d")
            game_down = bool(self._overlay_game_downgraded)
            if game_down:
                active_backend = "25d"
            elif running:
                active_backend = str(self._overlay_active_backend or cfg_backend)
            else:
                active_backend = cfg_backend
        av_state = self.avatar.get_state(
            focus_state=self.fsm.current_state,
            engram_status=self._last_engram_status,
            hotkeys=self._get_hotkeys_status(),
        )
        return {
            "status": "ok",
            "running": running,
            "pid": pid,
            "backend": cfg_backend,
            "active_backend": active_backend,
            "game_downgraded": game_down,
            "config": cfg_dict,
            "effective_avatar_mode": str(av_state.get("mode") or "procedural_2d"),
        }

    def update_overlay_config(self, patch: dict[str, Any], *, spawn_process: bool = True) -> dict[str, Any]:
        """Validate, persist, hot-swap backend if running, and broadcast overlay config updates."""
        if not isinstance(patch, dict):
            raise ValueError("overlay config patch must be a JSON object")
        work_patch = dict(patch)
        if "spawn_process" in work_patch:
            spawn_process = bool(work_patch.pop("spawn_process"))
        allowed = {"enabled", "locked", "x", "y", "scale", "opacity", "hover_fade_when_locked", "backend"}
        unknown = set(work_patch) - allowed
        if unknown:
            raise ValueError(f"Unknown overlay config key(s): {sorted(unknown)}")
        running_before, _ = self._overlay_proc_status()
        with self._overlay_lock:
            prev_backend = str(self._overlay_config.backend or "25d")
            merged = self._overlay_config.to_dict()
            for k, v in work_patch.items():
                if k in ("enabled", "locked", "hover_fade_when_locked"):
                    if not isinstance(v, bool):
                        raise ValueError(f"{k} must be a bool")
                    merged[k] = v
                elif k in ("x", "y"):
                    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
                        raise ValueError(f"{k} must be an int or null")
                    merged[k] = v
                elif k in ("scale", "opacity"):
                    if not isinstance(v, (int, float)) or isinstance(v, bool):
                        raise ValueError(f"{k} must be a number")
                    merged[k] = float(v)
                elif k == "backend":
                    bv = str(v or "").strip().lower()
                    if bv not in VALID_OVERLAY_BACKENDS:
                        raise ValueError(f"backend must be one of {VALID_OVERLAY_BACKENDS}, got {v!r}")
                    merged[k] = bv
            self._overlay_config = save_overlay_config(merged, self.config.runtime_dir)
            new_backend = str(self._overlay_config.backend or "25d")
            locked_now = bool(self._overlay_config.locked)
            if new_backend == "25d":
                self._overlay_game_downgraded = False
            if not self._overlay_game_downgraded:
                self._overlay_active_backend = new_backend

        if new_backend != prev_backend and running_before:
            self.event_bus.publish("overlay_shutdown", {"reason": "backend_switch", "backend": new_backend})
            self._terminate_overlay_process(grace_sec=0.04)
            if spawn_process and not self._stop_event.is_set():
                eff_target = "25d" if self._overlay_game_downgraded else new_backend
                self._spawn_overlay_backend(eff_target, locked=locked_now)

        status = self.get_overlay_status()
        self.event_bus.publish(
            "overlay_state_updated",
            {
                "backend": status["backend"],
                "active_backend": status["active_backend"],
                "game_downgraded": status["game_downgraded"],
                "config": status["config"],
                "running": status["running"],
                "pid": status["pid"],
                "effective_avatar_mode": status["effective_avatar_mode"],
            },
        )
        return status

    def handle_overlay_action(self, action: str, *, spawn_process: bool = True) -> dict[str, Any]:
        """Handle overlay lifecycle, click-through lock, and position/scale reset actions."""
        act = str(action or "").strip().lower()
        if act not in ("open", "close", "toggle", "lock", "unlock", "toggle_lock", "reset"):
            raise ValueError(
                f"Invalid overlay action {action!r}; expected open|close|toggle|lock|unlock|toggle_lock|reset"
            )
        running, _pid = self._overlay_proc_status()
        if act == "toggle":
            with self._overlay_lock:
                act = "close" if (running or self._overlay_config.enabled) else "open"

        launched_mode: str | None = None
        reset_position = False
        if act == "reset":
            with self._overlay_lock:
                merged = self._overlay_config.to_dict()
                merged["x"] = None
                merged["y"] = None
                merged["scale"] = 1.0
                self._overlay_config = save_overlay_config(merged, self.config.runtime_dir)
                reset_position = True
        elif act in ("lock", "unlock", "toggle_lock"):
            with self._overlay_lock:
                cur_locked = bool(self._overlay_config.locked)
                new_locked = True if act == "lock" else (False if act == "unlock" else (not cur_locked))
                merged = self._overlay_config.to_dict()
                merged["locked"] = new_locked
                self._overlay_config = save_overlay_config(merged, self.config.runtime_dir)
        elif act == "open":
            with self._overlay_lock:
                merged = self._overlay_config.to_dict()
                merged["enabled"] = True
                self._overlay_config = save_overlay_config(merged, self.config.runtime_dir)
                locked_now = bool(self._overlay_config.locked)
                cfg_backend = str(self._overlay_config.backend or "25d")
            eff_target = "25d" if self._overlay_game_downgraded else cfg_backend
            if spawn_process and not self._stop_event.is_set() and not running:
                launched_mode = self._spawn_overlay_backend(eff_target, locked=locked_now)
        elif act == "close":
            with self._overlay_lock:
                merged = self._overlay_config.to_dict()
                merged["enabled"] = False
                self._overlay_config = save_overlay_config(merged, self.config.runtime_dir)
            self.event_bus.publish("overlay_shutdown", {"reason": "user_close"})
            self._terminate_overlay_process(grace_sec=0.05)

        status = self.get_overlay_status()
        status["action"] = act
        if launched_mode is not None:
            status["launched"] = launched_mode
        self.event_bus.publish(
            "overlay_state_updated",
            {
                "action": act,
                "locked": bool(status["config"]["locked"]),
                "enabled": bool(status["config"]["enabled"]),
                "backend": status["backend"],
                "active_backend": status["active_backend"],
                "game_downgraded": status["game_downgraded"],
                "reset_position": reset_position,
                "config": status["config"],
                "running": status["running"],
                "pid": status["pid"],
                "effective_avatar_mode": status["effective_avatar_mode"],
            },
        )
        return status

    def _is_storage_frozen(self) -> bool:
        """C ドライブ 100.0 GB 床凍結（STORAGE_FLOOR_FREEZE）状態を返す。"""
        try:
            snap = self.telemetry.sample()
            return bool(getattr(snap, "storage_freeze_active", False))
        except Exception:
            return False

    def scan_watched_logs_now(
        self,
        *,
        app_exe: str | None = None,
        focus_state: str | None = None,
        cooldown_sec: float = 300.0,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Scan watched build/test logs incrementally, run < 25 ms stuck diagnosis, and emit presence-aware assistance."""
        errors = self.log_watcher.scan_incremental()
        if not errors:
            return {"errors": [], "proposed_actions": [], "proposal": None, "diagnosis": None, "murmur": None}

        self._log_error_count += len(errors)
        first = errors[0]
        eff_focus = focus_state or self.fsm.current_state
        eff_exe = app_exe or self.probe.get_cached_window_snapshot().foreground_exe or "build"
        ui_lang = str(load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        snippet = scrub_sensitive_text(str(first.get("snippet") or ""))[:320]
        log_name = str(first.get("log_name") or "build.log")

        # Always run < 25 ms deterministic 3-point local diagnosis & quietly update WorkingMemory
        report = self.stuck_assist.diagnose_error(
            first,
            active_project=self.active_project,
            lang=ui_lang,
        )
        report_dict = report.to_dict()
        candidate_fix = (
            str((report.past_resolution or {}).get("resolution_note") or "")
            if isinstance(report.past_resolution, dict)
            else ""
        )
        self.working_memory.set_last_error(
            {
                "fingerprint": report.fingerprint,
                "error_kind": report.error_kind,
                "summary": report.exception_line,
                "exception_line": report.exception_line,
                "file_hint": report.file_hint,
                "line_no": report.line_no,
                "log_name": log_name,
                "candidate_fix": candidate_fix,
                "repeat_count": report.repeat_count,
                "is_repeated_stuck": report.is_repeated_stuck,
            },
            storage_frozen=self._is_storage_frozen(),
        )

        # strict_silence / silent_observer_rom / IMMERSIVE_LOCK (3D game): 0 audio & 0 popup interruptions
        pmode = self.policy.presence_mode
        if pmode in ("strict_silence", "silent_observer_rom") or eff_focus == IMMERSIVE_LOCK:
            return {
                "errors": errors,
                "proposed_actions": [],
                "proposal": None,
                "diagnosis": report_dict,
                "murmur": None,
            }

        # murmur_observer: audio 0 strictly, emit 1-line text-only stuck_hint murmur with per-fingerprint cooldown
        if pmode == "murmur_observer":
            emitted_murmur: dict[str, Any] | None = None
            if self.stuck_assist.should_emit_proactive(
                report.fingerprint, cooldown_sec=cooldown_sec, now_ts=now_ts
            ):
                self.stuck_assist.mark_proactive_emitted(report.fingerprint, now_ts=now_ts)
                hint_text = self.stuck_assist.build_murmur_hint(report, lang=ui_lang)
                emitted_murmur = {
                    "murmur_id": f"stuck_{report.fingerprint}_{int(time.time() * 1000) % 100000}",
                    "created_at": time.time(),
                    "kind": "stuck_hint",
                    "pc_target": "notebook",
                    "inferred_genre": "dev",
                    "inferred_activity": log_name,
                    "murmur_text": hint_text,
                    "play_audio": False,
                    "text_only": True,
                    "fingerprint": report.fingerprint,
                    "has_past_resolution": report.past_resolution is not None,
                    "storage_freeze_active": self._is_storage_frozen(),
                }
                self.event_bus.publish("ambient_murmur", emitted_murmur)
                self.event_bus.publish(
                    "stuck_diagnosis_ready",
                    {
                        "fingerprint": report.fingerprint,
                        "error_kind": report.error_kind,
                        "exception_line": report.exception_line,
                        "file_hint": report.file_hint,
                        "line_no": report.line_no,
                        "log_name": log_name,
                        "has_past_resolution": report.past_resolution is not None,
                        "quick_advice": report.quick_advice_ja if ui_lang.startswith("ja") else report.quick_advice_en,
                        "play_audio": False,
                    },
                )
            return {
                "errors": errors,
                "proposed_actions": [],
                "proposal": None,
                "diagnosis": report_dict,
                "murmur": emitted_murmur,
            }

        # companion_chat / adaptive_learned (non-game)
        proposed_actions: list[dict[str, Any]] = []
        try:
            act = self.action_runner.propose_action(
                action_kind="enqueue_background_task",
                params={
                    "query": (
                        f"ビルド／テストログエラー ({log_name}, {first.get('pattern')}) の原因箇所を調査して対処案をまとめて: "
                        f"{report.exception_line}\n{snippet}"
                    ),
                    "job_kind": "log_diagnosis",
                    "active_project": self.active_project,
                },
                target_summary=f"{log_name} のビルド／テストエラー原因を裏ワーカーで調査",
            )
            proposed_actions.append(act)
        except Exception:
            act = None

        emitted_proposal: dict[str, Any] | None = None
        if self.stuck_assist.should_emit_proactive(
            report.fingerprint, cooldown_sec=cooldown_sec, now_ts=now_ts
        ):
            self.stuck_assist.mark_proactive_emitted(report.fingerprint, now_ts=now_ts)
            self.embodied_state.set_state("searching", detail="stuck_diagnosis", force=True)
            self.embodied_state.set_state("eureka", detail="stuck_hint_ready", force=True)
            speech_text = report.quick_advice_ja if ui_lang.startswith("ja") else report.quick_advice_en
            cand = ProposalCandidate(
                proposal_id=f"logerr-{int(time.time() * 1000) % 1000000:06d}",
                category="subtle_stuck_advice",
                title=f"エラー検知 ({log_name}: {report.error_kind})",
                speech_text=speech_text,
                emotion="curious",
                utility=0.92 if report.past_resolution is not None else 0.90,
                confidence=0.92 if report.past_resolution is not None else 0.90,
                app_exe=eff_exe,
                focus_state=eff_focus,
                active_project=self.active_project,
                actions=[
                    {"id": "accept", "label": "裏で調査する"},
                    {"id": "snooze", "label": "あとで"},
                    {"id": "dismiss", "label": "大丈夫"},
                ],
            )
            allowed, meta = self.presence.maybe_emit_proposal(cand)
            if allowed:
                emitted_proposal = cand.to_dict()
                self.event_bus.publish(
                    "ambient_proposal",
                    {
                        "proposal": emitted_proposal,
                        "speech_text": cand.speech_text,
                        "emotion": cand.emotion,
                        "focus_state": eff_focus,
                        "active_project": self.active_project,
                        "actions": cand.actions,
                        "proposed_action_id": act.get("action_id") if isinstance(act, dict) else None,
                        "diagnosis": {
                            "fingerprint": report.fingerprint,
                            "file_hint": report.file_hint,
                            "line_no": report.line_no,
                            "has_past_resolution": report.past_resolution is not None,
                        },
                        "gate_meta": meta,
                    },
                )
            self.event_bus.publish(
                "stuck_diagnosis_ready",
                {
                    "fingerprint": report.fingerprint,
                    "error_kind": report.error_kind,
                    "exception_line": report.exception_line,
                    "file_hint": report.file_hint,
                    "line_no": report.line_no,
                    "log_name": log_name,
                    "repeat_count": report.repeat_count,
                    "has_past_resolution": report.past_resolution is not None,
                    "quick_advice": speech_text,
                    "proposed_action_id": act.get("action_id") if isinstance(act, dict) else None,
                },
            )

        self.event_bus.publish(
            "build_log_error",
            {
                "error_count": self._log_error_count,
                "new_errors": len(errors),
                "log_name": log_name,
                "pattern": first.get("pattern"),
                "fingerprint": report.fingerprint,
                "exception_line": report.exception_line,
                "file_hint": report.file_hint,
                "line_no": report.line_no,
                "snippet": snippet,
                "emotion": "curious",
                "proposed_action_id": act.get("action_id") if isinstance(act, dict) else None,
            },
        )
        return {
            "errors": errors,
            "proposed_actions": proposed_actions,
            "proposal": emitted_proposal,
            "diagnosis": report_dict,
            "murmur": None,
        }

    def _classify_brain_link(self, engram_status: dict[str, Any] | None) -> dict[str, Any]:
        """Classify live :18080 brain pairing state without blocking :18090."""
        st = engram_status if isinstance(engram_status, dict) else {}
        offline = bool(st.get("offline_degraded")) or st.get("status") == "offline_degraded" or not st
        if offline:
            link_state = "standalone_demo"
            engram_ready = False
        elif st.get("status") == "starting" or st.get("ready") is False:
            link_state = "engram_loading"
            engram_ready = False
        else:
            link_state = "paired_online"
            engram_ready = True

        elapsed_raw = st.get("startup_elapsed_ms")
        try:
            elapsed_ms = float(elapsed_raw) if elapsed_raw is not None else 0.0
        except (TypeError, ValueError):
            elapsed_ms = 0.0

        return {
            "brain_link_state": link_state,
            "state": link_state,
            "engram_url": self.config.engram_url,
            "engram_online": not offline,
            "engram_ready": engram_ready,
            "engram_startup_phase": str(st.get("startup_phase") or ""),
            "engram_startup_elapsed_ms": elapsed_ms,
            "engram_startup_detail": str(st.get("startup_detail") or ""),
            "engram_device": str(st.get("device") or ""),
            "engram_core_profile": str(st.get("core_profile") or ""),
        }

    def get_status(self) -> dict[str, Any]:
        """Return aggregated daemon status, telemetry, policy, and :18080 status."""
        probe_timeout = min(0.16, float(self.engram.fast_probe_timeout_sec))
        engram_status = self.engram.status(timeout_sec=probe_timeout, force=True)
        self._last_engram_status = engram_status if isinstance(engram_status, dict) else None
        brain_link = self._classify_brain_link(self._last_engram_status)
        brain_link_state = brain_link["brain_link_state"]
        engram_online = bool(brain_link["engram_online"])
        if isinstance(engram_status, dict) and engram_status.get("scheduler") is not None:
            scheduler_snap = engram_status.get("scheduler")
        elif brain_link_state == "paired_online":
            scheduler_snap = self.engram.scheduler_status(timeout_sec=probe_timeout)
        elif brain_link_state == "engram_loading":
            scheduler_snap = {"status": "starting"}
        else:
            scheduler_snap = {"status": "offline_degraded"}
        mounted_mods = (
            list(engram_status.get("mods") or [])
            if brain_link_state == "paired_online" and isinstance(engram_status, dict)
            else []
        )
        tele = self.telemetry.sample().to_dict()
        pending_actions_count = sum(
            1
            for a in self.action_runner.list_actions(limit=50)
            if a.get("status") == "proposed"
        )
        avatar_state = self.avatar.get_state(
            focus_state=self.fsm.current_state,
            engram_status=self._last_engram_status,
            hotkeys=self._get_hotkeys_status(),
        )
        ui_prefs = load_ui_prefs(self.config.runtime_dir)
        mesh_snap = self.multi_pc_mesh.get_status(refresh=False)
        return {
            "status": "ok",
            "version": REVERIE_VERSION,
            "uptime_s": round(max(0.0, time.time() - self._started_at), 2),
            "bound_host": self._bound_host,
            "bound_port": self._bound_port,
            "focus_state": self.fsm.current_state,
            "active_project": self.active_project,
            "policy": self.policy.snapshot(),
            "ui_prefs": ui_prefs,
            "active_unlocks": self.privacy.active_unlocks(),
            "privacy_blocked_count": self.privacy.blocked_count,
            "engram_online": engram_online,
            "brain_link_state": brain_link_state,
            "brain_link": brain_link,
            "engram_status": engram_status,
            "scheduler": scheduler_snap,
            "mounted_mods": mounted_mods,
            "telemetry": tele,
            "self_study": {
                "enabled": self.self_study_config.enabled,
                "study_root_count": len(self.self_study_config.study_roots),
                "remote_ssh_root_count": len(self.self_study_config.remote_ssh_roots),
                "disk_min_free_gb": self.self_study_config.disk_min_free_gb,
                "storage_freeze_active": bool(tele.get("storage_freeze_active", False)),
            },
            "mesh": {
                "enabled": bool(mesh_snap.get("enabled")),
                "hub_online": bool(mesh_snap.get("hub_online")),
                "online_nodes": list(mesh_snap.get("online_nodes") or []),
                "node_count": len(mesh_snap.get("nodes") or {}),
            },
            "avatar": {
                "mode": avatar_state.get("mode"),
                "outfit": (avatar_state.get("config") or {}).get("outfit"),
                "headdress": bool((avatar_state.get("config") or {}).get("headdress", True)),
                "choker": bool((avatar_state.get("config") or {}).get("choker", True)),
                "power_saver_active": bool(avatar_state.get("power_saver_active")),
            },
            "watched_logs_count": len(self.log_watcher.list_watched_logs()),
            "log_error_count": self._log_error_count,
            "jobs": {
                "active_count": len(self.dual_brain.registry.active_jobs()),
                "recent": self.dual_brain.list_jobs(limit=10),
            },
            "pending_actions_count": pending_actions_count,
            "pending_proposals_count": len(self.presence.list_pending()),
            "open_commitments_count": len(self.commitments.list(status="open", limit=30)),
            "embodied_state": self.embodied_state.get_state(),
            "working_memory": {
                "active_slot_count": int(self.working_memory.snapshot().get("active_slot_count", 0)),
                "active_constraints_count": int(self.working_memory.snapshot().get("active_constraints_count", 0)),
                "has_error_context": bool(self.working_memory.snapshot().get("has_error_context", False)),
                "working_topic": str((self.working_memory.get_focus_topic() or {}).get("topic") or ""),
            },
            "sse_subscribers": self.event_bus.subscriber_count,
            "relay_running": self.voice_relay.is_running,
        }

    def emit_demo_utterance(
        self,
        *,
        text: str | None = None,
        emotion: str | None = None,
        emotion_hint: str | None = None,
        gaze_target_xy: list[float] | tuple[float, ...] | None = None,
        play_audio: bool = False,
        lang: str = "bilingual",
        utterance_id: str | None = None,
    ) -> dict[str, Any]:
        """Emit a deterministic, strictly silent 50 Hz lip-sync demo utterance over SSE.

        Works 100% offline even when engram-kernel-ai :18080 is unreachable.
        """
        _ = play_audio  # Strictly silent: never play OS audio for synthetic demo utterances.
        default_text = "Hello! Reverie standalone 50Hz lip-sync demo is live. こんにちは、リヴァリーだよ！"
        raw_text = str(text).strip() if text is not None and str(text).strip() else default_text
        demo_text = scrub_sensitive_text(raw_text)[:500]
        eff_emotion = (str(emotion_hint or emotion or "cheerful").strip().lower() or "cheerful")[:32]
        eff_lang = (str(lang or "bilingual").strip().lower() or "bilingual")[:32]

        eff_gaze = [0.5, 0.38]
        if isinstance(gaze_target_xy, (list, tuple)) and len(gaze_target_xy) >= 2:
            try:
                gx = float(gaze_target_xy[0])
                gy = float(gaze_target_xy[1])
                if math.isfinite(gx) and math.isfinite(gy):
                    eff_gaze = [gx, gy]
            except (TypeError, ValueError):
                pass

        with self._lock:
            self._demo_counter += 1
            counter = self._demo_counter
        eff_utt_id = (
            str(utterance_id).strip()[:64]
            if utterance_id and str(utterance_id).strip()
            else f"demo-{counter}"
        )

        # 75 samples at 50 Hz (20 ms step = 1500 ms), covering aa/ii/uu/ee/oo + sil.
        num_samples = 75
        rms_env: list[float] = []
        vowel_windows = ((3, 14), (15, 27), (28, 40), (41, 53), (54, 68))
        for i in range(num_samples):
            val = 0.0
            for idx_w, (s, e) in enumerate(vowel_windows):
                if s <= i <= e:
                    phase = (i - s) / max(1, (e - s))
                    peak = 0.78 + 0.14 * ((idx_w % 2) * 0.6 + 0.4)
                    val = peak * math.sin(math.pi * phase)
                    break
            rms_env.append(round(max(0.0, min(0.92, val)), 4))

        viseme_peaks = [
            {"t_ms": 0, "viseme": "sil"},
            {"t_ms": 60, "viseme": "aa"},
            {"t_ms": 300, "viseme": "ii"},
            {"t_ms": 560, "viseme": "uu"},
            {"t_ms": 820, "viseme": "ee"},
            {"t_ms": 1080, "viseme": "oo"},
            {"t_ms": 1380, "viseme": "sil"},
        ]

        audio_meta: dict[str, Any] = {
            "sample_rate_hz": 50,
            "duration_ms": len(rms_env) * 20,
            "rms_envelope_50hz": rms_env,
            "viseme_peaks": viseme_peaks,
        }

        payload: dict[str, Any] = {
            "event_type": "tts_speech_chunk",
            "utterance_id": eff_utt_id,
            "chunk_index": 0,
            "is_final_chunk": True,
            "is_final": True,
            "committed_text": demo_text,
            "tts_commit_delta": demo_text,
            "audio_meta": audio_meta,
            "emotion_hint": eff_emotion,
            "gaze_target_xy": eff_gaze,
            "lang": eff_lang,
            "demo_synthetic": True,
            "play_audio": False,
        }
        self.event_bus.publish("tts_speech_chunk", payload)

        return {
            "status": "ok",
            "demo": True,
            "utterance_id": eff_utt_id,
            "chunk_index": 0,
            "is_final_chunk": True,
            "text": demo_text,
            "emotion_hint": eff_emotion,
            "gaze_target_xy": eff_gaze,
            "audio_meta": audio_meta,
        }

    def _is_active_game(self, focus_state: str | None = None) -> bool:
        """Return True if local focus or multi-PC mesh indicates an active fullscreen/3D game."""
        eff_focus = str(focus_state or self.fsm.current_state or "")
        if eff_focus == IMMERSIVE_LOCK:
            return True
        try:
            snap = self.probe.get_cached_window_snapshot()
            if getattr(snap, "is_fullscreen_or_busy", False):
                return True
        except Exception:
            pass
        if isinstance(self._last_engram_status, dict):
            auto_game = self._last_engram_status.get("auto_game")
            if isinstance(auto_game, dict) and bool(auto_game.get("auto_switched_active")):
                return True
        try:
            mesh_snap = self.multi_pc_mesh.get_status(refresh=False)
            nodes = mesh_snap.get("nodes") if isinstance(mesh_snap, dict) else None
            if isinstance(nodes, dict):
                for nd in nodes.values():
                    if not isinstance(nd, dict):
                        continue
                    if bool(nd.get("game_active") or nd.get("is_gaming") or nd.get("active_game")):
                        return True
                    act_str = str(nd.get("activity") or nd.get("activity_state") or "").lower()
                    if act_str in ("gaming", "game", "in_game"):
                        return True
        except Exception:
            pass
        return False

    def _is_game_or_deep_focus_active(self, focus_state: str | None = None) -> bool:
        """Return True if active gaming or DEEP_FLOW focus is detected (used for proactive mute)."""
        eff_focus = str(focus_state or self.fsm.current_state or "")
        if eff_focus == DEEP_FLOW:
            return True
        return self._is_active_game(focus_state)

    def _resolve_tts_policy(
        self,
        *,
        explicit_play_audio: bool | None = None,
        focus_state: str | None = None,
        proactive: bool = False,
    ) -> tuple[bool, bool, str]:
        """Resolve `(should_call_engram_tts, play_audio, reason)` from persistent prefs & presence mode."""
        prefs = load_ui_prefs(self.config.runtime_dir)
        tts_enabled = bool(prefs.get("tts_voice_enabled", True))
        auto_mute_game = bool(prefs.get("auto_mute_tts_in_game", True))
        mode = str(self.policy.presence_mode or "adaptive_learned")
        allow_os = bool(getattr(self.config, "allow_os_audio_playback", True))

        if proactive:
            if mode == "silent_observer_rom":
                return (False, False, "silent_observer_rom")
            if mode == "murmur_observer":
                return (False, False, "murmur_observer")
            if mode == "strict_silence":
                return (False, False, "strict_silence")
            if not tts_enabled:
                return (False, False, "tts_disabled")
            if auto_mute_game and self._is_game_or_deep_focus_active(focus_state):
                return (False, False, "auto_muted_in_game")
            return (True, allow_os, "proactive_tts")

        if explicit_play_audio is not None:
            if not explicit_play_audio:
                return (False, False, "explicit_silent")
            return (True, allow_os, "explicit_play_audio")

        if mode == "silent_observer_rom":
            return (False, False, "silent_observer_rom")
        if mode == "murmur_observer":
            return (False, False, "murmur_observer")
        if not tts_enabled:
            return (False, False, "tts_disabled")
        if auto_mute_game and self._is_active_game(focus_state):
            return (False, False, "auto_muted_in_game")
        return (True, allow_os, "policy_tts_enabled")

    def _emit_silent_lipsync_chunk(
        self,
        text: str,
        *,
        emotion: str = "gentle",
        utterance_id: str | None = None,
        reason: str = "silent_lipsync",
    ) -> dict[str, Any]:
        """Publish a silent 50 Hz 5-vowel lip-sync chunk + text bubble over SSE."""
        safe_text = scrub_sensitive_text(str(text or "").strip())[:500]
        audio_meta = synthesize_text_lipsync_50hz(safe_text)
        with self._lock:
            self._demo_counter += 1
            seq = self._demo_counter
        utt_id = str(utterance_id or f"reply-{seq}")[:64]
        payload: dict[str, Any] = {
            "event_type": "tts_speech_chunk",
            "utterance_id": utt_id,
            "chunk_index": 0,
            "is_final_chunk": True,
            "is_final": True,
            "committed_text": safe_text,
            "speech_text": safe_text,
            "tts_commit_delta": safe_text,
            "audio_meta": audio_meta,
            "emotion_hint": str(emotion or "gentle").strip().lower() or "gentle",
            "play_audio": False,
            "synthetic_lipsync": True,
            "reason": reason,
        }
        self.event_bus.publish("tts_speech_chunk", payload)
        return payload

    def _dispatch_partner_reply_speech(
        self,
        reply: str,
        *,
        emotion: str = "gentle",
        focus_state: str = MICRO_PAUSE,
        explicit_play_audio: bool | None = None,
        already_spoken_stream: bool = False,
        extra_partner_payload: dict[str, Any] | None = None,
        engram_online_hint: bool | None = None,
    ) -> dict[str, Any]:
        """Publish `partner_reply` and drive :18080 TTS audio or silent 50 Hz lip-sync fallback."""
        safe_reply = scrub_sensitive_text(str(reply or "").strip())
        partner_payload: dict[str, Any] = {
            "speech_text": safe_reply,
            "emotion": emotion,
            "focus_state": focus_state,
            "active_project": self.active_project,
        }
        if isinstance(extra_partner_payload, dict):
            partner_payload.update(extra_partner_payload)
        self.event_bus.publish("partner_reply", partner_payload)

        if not safe_reply:
            return {"tts_spoken": False, "play_audio": False, "mode": "empty", "reason": "empty_reply"}
        self.embodied_state.set_state("speaking", detail="partner_reply", emotion_hint=emotion, force=True)
        try:
            if already_spoken_stream:
                return {"tts_spoken": True, "play_audio": bool(explicit_play_audio), "mode": "stream_tts", "reason": "stream_tts"}

            want_tts, eff_play_audio, reason = self._resolve_tts_policy(
                explicit_play_audio=explicit_play_audio,
                focus_state=focus_state,
                proactive=False,
            )
            can_try_engram = want_tts and (engram_online_hint is not False) and (not self.engram.is_circuit_open)
            if can_try_engram:
                tts_res = self.voice_relay.speak(
                    text=safe_reply[:500],
                    lang="auto",
                    play_audio=eff_play_audio,
                    emit_hud=True,
                    emotion_hint=emotion,
                    focus_state=focus_state,
                    proactive=False,
                )
                tts_failed = (
                    bool(tts_res.get("offline_degraded"))
                    or str(tts_res.get("status", "")).lower() in ("offline_degraded", "error", "suppressed")
                )
                if not tts_failed:
                    return {
                        "tts_spoken": True,
                        "play_audio": eff_play_audio,
                        "mode": "engram_tts",
                        "reason": reason,
                        "tts_result": tts_res,
                    }
                reason = "engram_offline_fallback"

            chunk = self._emit_silent_lipsync_chunk(safe_reply, emotion=emotion, reason=reason)
            return {
                "tts_spoken": False,
                "play_audio": False,
                "mode": "silent_lipsync",
                "reason": reason,
                "audio_meta": chunk["audio_meta"],
            }
        finally:
            self.embodied_state.clear_state(expected_state="speaking", detail="reply_done")

    def stop_voice_speech(
        self,
        *,
        muted: bool | None = None,
        app_exe: str | None = None,
        focus_state: str | None = None,
        record_barge_in: bool = True,
        reason: str = "user_stop",
    ) -> dict[str, Any]:
        """Stop upstream :18080 TTS, clear speaking state, and broadcast `tts_stop` over SSE."""
        snap = self.probe.get_cached_window_snapshot()
        if app_exe:
            barge_app = str(app_exe)
            allow_record = bool(record_barge_in)
        else:
            shielded = self.privacy.check_probe(self.probe).blocked
            barge_app = "" if shielded else (snap.foreground_exe or "")
            allow_record = bool(record_barge_in) and not shielded
        res = self.voice_relay.stop_tts(
            muted=muted,
            app_exe=barge_app,
            focus_state=str(focus_state or self.fsm.current_state),
            record_barge_in=allow_record,
            emit_stop_event=True,
            reason=reason,
        )
        return res

    def _handle_self_study_chat_intent(
        self,
        intent: dict[str, Any],
        focus_state: str,
        *,
        explicit_play_audio: bool | None = None,
    ) -> dict[str, Any]:
        """Execute user-instructed read-only self-study configuration or scan directly from chat."""
        action = str(intent.get("action") or "")
        emotion = "proud"
        result_payload: dict[str, Any] = {"action": action}
        try:
            if action == "add_local_root":
                raw_path = str(intent.get("path") or "").strip()
                updated = self.self_study_config.update({"add_root": raw_path, "enabled": True}, persist=True)
                self._sync_telemetry_from_self_study()
                tele = self.telemetry.sample().to_dict()
                self.event_bus.publish("self_study_updated", {"action": "config", "config": updated, "telemetry": tele})
                slugs = updated.get("root_slugs") or {}
                matched_slug = ""
                for k, v in slugs.items():
                    if k.rstrip("\\/").lower() == raw_path.rstrip("\\/").lower():
                        matched_slug = str(v)
                        break
                slug_note = f"（スラッグ: {matched_slug}）" if matched_slug else ""
                reply = (
                    f"読み取り専用の学習フォルダを追加して、自動ROM学習もオンにしておいたよ{slug_note}。"
                    "元のファイルは1バイトも変更しないから安心してね。"
                )
                result_payload["config"] = updated

            elif action == "add_ssh_root":
                entry = dict(intent.get("entry") or {})
                updated = self.self_study_config.update({"add_ssh_root": entry, "enabled": True}, persist=True)
                self._sync_telemetry_from_self_study()
                tele = self.telemetry.sample().to_dict()
                probe = self.ssh_learner.test_connection(
                    ssh_target=str(entry.get("ssh_target") or ""),
                    remote_path=str(entry.get("remote_path") or ""),
                    port=int(entry.get("port", 22)),
                    remote_os=str(entry.get("remote_os") or "auto"),
                    alias=str(entry.get("alias") or "ssh_probe"),
                    timeout_sec=3.5,
                )
                self.event_bus.publish("self_study_updated", {"action": "config", "config": updated, "telemetry": tele})
                al = entry.get("alias", "remote")
                node = entry.get("linked_mesh_node") or "-"
                result_payload["config"] = updated
                result_payload["ssh_test"] = probe
                if probe.get("status") == "ok":
                    cnt = int(probe.get("top_entries_count") or 0)
                    reply = (
                        f"SSHリモート学習先（alias: {al}, 連携ノード: {node}）を登録して、"
                        f"読み取り専用の接続テストも通ったよ！（直下 {cnt} 件を確認・自動ROM学習オン）"
                    )
                else:
                    emotion = "gentle"
                    p_st = probe.get("status", "unreachable")
                    p_msg = str(probe.get("message") or "")[:120]
                    reply = (
                        f"SSHリモート学習先（alias: {al}, 連携ノード: {node}）を設定に登録して自動ROM学習もオンにしたよ。"
                        f"ただ今の接続テストは [{p_st}]（{p_msg}）だったから、"
                        "相手PCがスリープ中か、SSH公開鍵認証（パスワードなしログイン）の設定を確認してみてね。"
                    )

            elif action in ("enable_study", "disable_study"):
                en = action == "enable_study"
                updated = self.self_study_config.update({"enabled": en}, persist=True)
                self._sync_telemetry_from_self_study()
                tele = self.telemetry.sample().to_dict()
                self.event_bus.publish("self_study_updated", {"action": "config", "config": updated, "telemetry": tele})
                result_payload["config"] = updated
                reply = (
                    "自動ROM学習をオンにしたよ！アイドル時に読み取り専用で少しずつ学んでいくね。"
                    if en
                    else "自動ROM学習をオフにして停止したよ。再開したくなったらまた声をかけてね。"
                )

            elif action == "scan_now":
                has_local = bool(self.self_study_config.study_roots)
                has_ssh = bool(self.self_study_config.remote_ssh_roots)
                local_res = self.rom_learner.scan_once() if (has_local or not has_ssh) else None
                ssh_res = self.ssh_learner.scan_once() if has_ssh else None
                prof_res = self.preference_profiler.refresh_profile(crystallize_mod=False)
                self._emit_study_murmurs(local_res, ssh_res)
                tele = self.telemetry.sample().to_dict()
                self.event_bus.publish(
                    "self_study_updated",
                    {"action": "scan_once", "scan": local_res, "ssh_scan": ssh_res, "profile": prof_res, "telemetry": tele},
                )
                l_cnt = int((local_res or {}).get("processed_files") or 0)
                s_cnt = int((ssh_res or {}).get("processed_files") or 0)
                result_payload["scan"] = local_res
                result_payload["ssh_scan"] = ssh_res
                reply = f"今すぐ差分学習を1回実行したよ！（新規索引: ローカル {l_cnt} 件 / SSH {s_cnt} 件）"
            else:
                raise SelfStudyConfigError(f"Unsupported self-study action: {action}")

        except SelfStudyConfigError as exc:
            emotion = "gentle"
            safe_err = scrub_text_and_home(str(exc))
            result_payload["error"] = safe_err
            reply = f"そのパスは読み取り専用ガードの安全制限に引っかかったため追加できなかったよ（{safe_err}）。"

        tts_meta = self._dispatch_partner_reply_speech(
            reply,
            emotion=emotion,
            focus_state=focus_state,
            explicit_play_audio=explicit_play_audio,
        )
        return {
            "status": "ok" if "error" not in result_payload else "rejected",
            "route": "self_study_manage",
            "reply": reply,
            "emotion": emotion,
            "tts": tts_meta,
            "self_study_result": result_payload,
        }

    @staticmethod
    def _parse_avatar_overlay_chat_intent(text: str) -> dict[str, Any] | None:
        """Detect natural JA/EN avatar render mode & Win32 desktop overlay commands."""
        low = text.strip().lower()
        if not low:
            return None

        # Overlay unlock (check BEFORE lock so 'ロック解除' doesn't match 'ロック')
        has_overlay_noun = any(
            k in low
            for k in (
                "オーバーレイ",
                "マスコット",
                "マウス貫通",
                "貫通",
                "overlay",
                "mascot",
                "click-through",
                "click through",
            )
        )
        if has_overlay_noun:
            has_ov_switch = any(
                k in low
                for k in (
                    "切り替え",
                    "切替",
                    "にして",
                    "に戻して",
                    "変更",
                    "switch",
                    "use ",
                    "to 3d",
                    "to 2.5d",
                    "to 2d",
                )
            )
            if has_ov_switch:
                if any(k in low for k in ("2.5d", "25d", "2d")):
                    return {"kind": "overlay_backend", "backend": "25d"}
                if any(k in low for k in ("3d", "vrm")):
                    return {"kind": "overlay_backend", "backend": "3d_vrm"}
            if any(
                k in low
                for k in (
                    "ロックを解除",
                    "ロック解除",
                    "ロックを外",
                    "貫通解除",
                    "貫通を解除",
                    "アンロック",
                    "unlock",
                    "disable click-through",
                    "disable click through",
                )
            ):
                return {"kind": "overlay_action", "action": "unlock"}
            if any(
                k in low
                for k in (
                    "ロックして",
                    "ロックに",
                    "貫通して",
                    "貫通にして",
                    "貫通ロック",
                    "マウス貫通",
                    "lock overlay",
                    "lock mascot",
                    "click-through",
                    "click through",
                )
            ):
                return {"kind": "overlay_action", "action": "lock"}
            if any(
                k in low
                for k in (
                    "隠して",
                    "閉じて",
                    "消して",
                    "非表示",
                    "hide overlay",
                    "close overlay",
                    "hide mascot",
                    "close mascot",
                )
            ):
                return {"kind": "overlay_action", "action": "close"}
            if any(
                k in low
                for k in (
                    "表示して",
                    "出して",
                    "開いて",
                    "見せて",
                    "show overlay",
                    "open overlay",
                    "show mascot",
                    "open mascot",
                )
            ):
                return {"kind": "overlay_action", "action": "open"}

        # Render mode switches
        has_switch_verb = any(
            k in low
            for k in (
                "切り替え",
                "切替",
                "にして",
                "に戻して",
                "変更",
                "モード",
                "switch to",
                "use ",
                "mode",
            )
        )
        if has_switch_verb:
            if any(k in low for k in ("3d vrm", "vrm_3d", "vrmモード", "vrmに", "3dモード", "3dに")):
                return {"kind": "avatar_mode", "render_mode": "vrm_3d"}
            if any(k in low for k in ("2.5d", "layered_25d", "live2d")):
                return {"kind": "avatar_mode", "render_mode": "layered_25d"}
            if any(k in low for k in ("2dモード", "2dに", "procedural_2d", "プロシージャル", "2d procedural")):
                return {"kind": "avatar_mode", "render_mode": "procedural_2d"}
            if any(k in low for k in ("アバター", "モデル", "avatar", "描画")) and any(
                k in low for k in ("自動", "オート", "auto")
            ):
                return {"kind": "avatar_mode", "render_mode": "auto"}
        return None

    def _handle_avatar_overlay_chat_intent(
        self,
        intent: dict[str, Any],
        *,
        focus_state: str,
        spawn_overlay: bool = True,
        explicit_play_audio: bool | None = None,
    ) -> dict[str, Any]:
        kind = str(intent.get("kind") or "")
        if kind == "overlay_backend":
            target_backend = str(intent.get("backend") or "25d")
            ov = self.update_overlay_config({"backend": target_backend}, spawn_process=spawn_overlay)
            reply = (
                "了解、透過デスクトップマスコットを 3D VRM オーバーレイ（D3D11 + DirectComposition）に切り替えたよ！"
                if target_backend == "3d_vrm"
                else "了解、透過デスクトップマスコットを軽量 2.5D オーバーレイに戻したよ。"
            )
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion="cheerful",
                focus_state=focus_state,
                explicit_play_audio=explicit_play_audio,
            )
            return {
                "status": "ok",
                "route": "avatar_overlay_manage",
                "reply": reply,
                "emotion": "cheerful",
                "tts": tts_meta,
                "overlay_status": ov,
            }
        if kind == "overlay_action":
            act = str(intent.get("action") or "toggle")
            ov = self.handle_overlay_action(act, spawn_process=spawn_overlay)
            reply_map = {
                "open": "了解、透過デスクトップマスコットを表示するね。",
                "close": "了解、透過デスクトップマスコットを閉じたよ。",
                "lock": "了解、透過マスコットをマウス貫通ロック（Alt+Shift+L で解除可能）にしたよ。",
                "unlock": "了解、透過マスコットのロックを解除したよ。ドラッグで移動できるよ。",
            }
            reply = reply_map.get(act, f"了解、オーバーレイ操作（{act}）を反映したよ。")
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion="cheerful",
                focus_state=focus_state,
                explicit_play_audio=explicit_play_audio,
            )
            return {
                "status": "ok",
                "route": "avatar_overlay_manage",
                "reply": reply,
                "emotion": "cheerful",
                "tts": tts_meta,
                "overlay_status": ov,
            }

        rm = str(intent.get("render_mode") or "auto")
        res = self.avatar.select_avatar(
            {"render_mode": rm},
            persist=True,
            focus_state=focus_state,
            engram_status=self._last_engram_status,
        )
        state = self.get_avatar_state()
        catalog = res.get("catalog") or self.get_avatar_catalog()
        self._broadcast_avatar_updated(state, catalog)
        eff = str(state.get("mode") or rm)
        reply = f"了解、アバター描画モードを {rm}（実効: {eff}）に切り替えたよ。"
        tts_meta = self._dispatch_partner_reply_speech(
            reply,
            emotion="cheerful",
            focus_state=focus_state,
            explicit_play_audio=explicit_play_audio,
        )
        return {
            "status": "ok",
            "route": "avatar_overlay_manage",
            "reply": reply,
            "emotion": "cheerful",
            "tts": tts_meta,
            "avatar_state": state,
            "avatar_catalog": catalog,
        }

    @staticmethod
    def _parse_forget_activity_chat_intent(text: str) -> dict[str, Any] | None:
        """Detect natural JA/EN requests to forget recent activity / game logs."""
        raw = str(text or "").strip()
        if not raw:
            return None
        low = raw.lower()
        has_verb = any(
            k in low
            for k in (
                "忘れて",
                "忘却",
                "消して",
                "削除",
                "クリア",
                "リセット",
                "forget",
                "clear",
                "delete",
                "wipe",
                "erase",
            )
        )
        has_target = any(
            k in low
            for k in (
                "行動ログ",
                "行動履歴",
                "活動ログ",
                "活動履歴",
                "作業履歴",
                "ゲーム履歴",
                "ゲームログ",
                "activity log",
                "activity history",
                "game history",
                "activity records",
            )
        )
        if not (has_verb and has_target):
            return None

        hours: float | None = 24.0
        if any(k in low for k in ("全期間", "全部", "すべて", "全て", "all history", "all activity", "everything")):
            hours = None
        elif any(k in low for k in ("1時間", "１時間", "1h", "last hour", "past hour")):
            hours = 1.0
        elif any(k in low for k in ("1週間", "今週", "7日", "7d", "last week")):
            hours = 168.0
        elif any(k in low for k in ("昨日", "48時間", "48h", "2日")):
            hours = 48.0

        pc_target: str | None = None
        if any(k in low for k in ("デスクトップ", "desktop")):
            pc_target = "desktop"
        elif any(k in low for k in ("ubuntu", "ウブントゥ", "linux")):
            pc_target = "ubuntu"
        elif any(k in low for k in ("ノートpc", "ノート", "notebook", "laptop")):
            pc_target = "notebook"

        include_chat = any(k in low for k in ("会話も", "チャットも", "対話も", "including chat", "with chat"))
        return {
            "hours": hours,
            "pc_target": pc_target,
            "include_chat_turns": include_chat,
        }

    @staticmethod
    def _parse_daily_digest_chat_intent(text: str) -> dict[str, Any] | None:
        """Detect JA/EN temporal / recap / recent self-study summary questions."""
        raw = str(text or "").strip()
        if not raw:
            return None
        low = raw.lower()
        triggers = (
            "今日のふりかえり",
            "今日の振り返り",
            "日次ふりかえり",
            "日次振り返り",
            "ふりかえり",
            "振り返り",
            "今日何してた",
            "今日何をしてた",
            "今日なにをしてた",
            "今日なにしてた",
            "今日やったこと",
            "今日の作業",
            "今日の活動",
            "今日の学習",
            "最近どんなファイルを学習",
            "最近何を学習",
            "最近なにを学習",
            "最近の学習",
            "最近何してた",
            "昨日から",
            "デスクトップpcで何してた",
            "デスクトップで何してた",
            "ubuntuで何してた",
            "daily digest",
            "daily recap",
            "recap today",
            "what did i work on",
            "what did i do today",
            "what have i been working on",
            "what did you learn recently",
            "recent self-study",
            "today's summary",
            "todays summary",
        )
        if not any(k in low for k in triggers):
            return None

        hours = 24.0
        if any(k in low for k in ("1時間", "１時間", "直近1h", "past hour", "last hour")):
            hours = 1.0
        elif any(k in low for k in ("昨日", "48時間", "yesterday", "2日")):
            hours = 48.0
        elif any(k in low for k in ("今週", "最近", "7日", "this week", "recently", "past week")):
            hours = 168.0

        pc_target: str | None = None
        if any(k in low for k in ("デスクトップ", "desktop")):
            pc_target = "desktop"
        elif any(k in low for k in ("ubuntu", "ウブントゥ", "linux")):
            pc_target = "ubuntu"
        elif any(k in low for k in ("ノートpc", "ノート側", "notebook", "laptop")):
            pc_target = "notebook"

        return {"hours": hours, "pc_target": pc_target}

    @staticmethod
    def _build_history_window(
        recent_turns: list[dict[str, Any]],
        *,
        max_chars: int = 450,
        max_messages: int = 6,
    ) -> tuple[list[dict[str, str]], int]:
        """Build a <= 450-char sliding window of recent scrubbed chat turns (newest-first fit, chronological output)."""
        if not recent_turns or max_chars <= 0 or max_messages <= 0:
            return [], 0
        picked_rev: list[dict[str, str]] = []
        used = 0
        per_msg_cap = 140
        for turn in reversed(recent_turns):
            if len(picked_rev) >= max_messages:
                break
            role = str(turn.get("role") or "").strip().lower()
            if role not in ("user", "assistant"):
                continue
            content = scrub_sensitive_text(str(turn.get("content") or "").strip())
            if not content:
                continue
            content = " ".join(content.split())
            if len(content) > per_msg_cap:
                content = content[: per_msg_cap - 1].rstrip() + "…"
            if used + len(content) > max_chars:
                remain = max_chars - used
                if remain >= 36 and len(picked_rev) < 2:
                    content = content[: remain - 1].rstrip() + "…"
                else:
                    break
            picked_rev.append({"role": role, "content": content})
            used += len(content)
        picked_rev.reverse()
        return picked_rev, used

    def handle_daily_digest(
        self,
        body: dict[str, Any],
        *,
        question_text: str | None = None,
        record_turn: bool = False,
    ) -> dict[str, Any]:
        """Generate (and optionally narrate / crystallize) a multi-PC + self-study daily digest."""
        raw_hours = body.get("hours", 24.0)
        if isinstance(raw_hours, bool) or not isinstance(raw_hours, (int, float)):
            raise ValueError("'hours' must be a finite positive number.")
        hours = float(raw_hours)
        if not math.isfinite(hours) or hours <= 0.0:
            raise ValueError("'hours' must be a finite positive number.")

        raw_pc = body.get("pc_target")
        pc_target = str(raw_pc).strip().lower() if isinstance(raw_pc, str) and raw_pc.strip() else None
        ui_lang = str(body.get("lang") or load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        norm_lang = "ja" if ui_lang.strip().lower().startswith("ja") else "en"
        narrate = bool(body.get("narrate", True))
        crystallize = bool(body.get("crystallize", False))
        explicit_play_audio: bool | None = (
            bool(body["play_audio"]) if ("play_audio" in body and body.get("play_audio") is not None) else None
        )
        focus_state = self.fsm.current_state

        digest = self.daily_digest.build_daily_digest(
            hours=hours,
            pc_target=pc_target,
            lang=norm_lang,
        )

        crystallize_result: dict[str, Any] | None = None
        if crystallize:
            with self.embodied_state.scoped("consolidating", detail="daily_digest"):
                crystallize_result = self.daily_digest.crystallize_daily_digest(
                    hours=hours,
                    pc_target=pc_target,
                    lang=norm_lang,
                    digest=digest,
                )

        reply = str(digest.get("narrative_summary") or "")
        engram_online = False
        if narrate and not self.engram.is_circuit_open:
            prompt_block = str(digest.get("prompt_digest_block") or "")
            if norm_lang == "ja":
                sys_msg = (
                    "あなたはユーザーの傍らに常駐する温かく簡潔な相棒パートナー AI（Reverie）です。"
                    "以下の実測ダイジェストデータのみを根拠に、具体的な件数・ジャンル・各PCでの活動を交えて"
                    "自然な会話調（3〜4文）で温かくふりかえりを伝えてください。データにない事実は創作しないでください。\n"
                    f"{prompt_block}"
                )
                user_msg = scrub_sensitive_text(question_text) if question_text else "今日のふりかえりを教えて。"
            else:
                sys_msg = (
                    "You are Reverie, a warm and concise resident partner AI. "
                    "Based strictly on the factual digest block below, give a friendly 3-4 sentence recap "
                    "citing real counts, genres, and multi-PC activities without fabricating details.\n"
                    f"{prompt_block}"
                )
                user_msg = scrub_sensitive_text(question_text) if question_text else "Give me my daily digest recap."
            engram_resp = self.engram.chat_completions(
                messages=[
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": user_msg},
                ],
                priority="p1",
                max_new_tokens=180,
                ek_allow_upstream=False,
            )
            engram_online = not bool(engram_resp.get("offline_degraded"))
            if engram_online:
                choices = engram_resp.get("choices") or []
                if choices and isinstance(choices[0], dict):
                    llm_reply = str((choices[0].get("message") or {}).get("content") or "").strip()
                    if llm_reply:
                        reply = scrub_sensitive_text(llm_reply)

        rep_shards = list((digest.get("self_study_growth") or {}).get("representative_shards") or [])
        if record_turn:
            decision = self.privacy.check_probe(self.probe)
            if not decision.blocked:
                self.db.record_chat_turn(
                    role="user",
                    content=scrub_sensitive_text(question_text or "今日のふりかえり"),
                    emotion="neutral",
                    active_project=self.active_project,
                )
                self.db.record_chat_turn(
                    role="assistant",
                    content=scrub_sensitive_text(reply),
                    emotion="warm",
                    active_project=self.active_project,
                    referenced_mods=rep_shards[:4],
                )

        tts_meta: dict[str, Any] | None = None
        if narrate:
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion="warm",
                focus_state=focus_state,
                explicit_play_audio=explicit_play_audio,
                extra_partner_payload={
                    "route": "daily_digest",
                    "recalled_shards": rep_shards[:4],
                },
                engram_online_hint=engram_online,
            )

        res: dict[str, Any] = {
            "status": "ok",
            "route": "daily_digest",
            "reply": reply,
            "emotion": "warm",
            "engram_online": engram_online,
            "digest": digest,
            "tts": tts_meta,
            "memory_context": {
                "recalled_shards": rep_shards[:4],
                "recalled_hit_count": len(rep_shards[:4]),
                "used_activity_digest": True,
                "history_turns_used": 0,
                "expanded_query_used": False,
            },
        }
        try:
            self.working_memory.set_last_finding(
                origin="daily_digest",
                title=question_text or "Daily Digest",
                summary=reply,
                sources=rep_shards[:4],
                storage_frozen=self._is_storage_frozen(),
            )
        except Exception:
            pass
        if crystallize_result is not None:
            res["crystallize_result"] = crystallize_result
            if crystallize_result.get("status") == "frozen_disk_floor":
                res["storage_freeze_active"] = True
        return res

    def handle_research_query(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /v1/research/query: SSRF 防御付き URL/Web/ローカルコード・17k 記憶横断リサーチ。"""
        query = str(body.get("query") or body.get("text") or "").strip()
        raw_urls = body.get("urls")
        urls = [str(u).strip() for u in raw_urls if str(u).strip()] if isinstance(raw_urls, list) else None
        if not query and not urls:
            raise ValueError("Missing required field 'query' or 'urls'.")
        allow_web = body.get("allow_web")
        if allow_web is not None:
            allow_web = bool(allow_web)
        ui_lang = str(body.get("lang") or load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        max_chars = int(body.get("max_block_chars") or 1400)

        self.embodied_state.set_state("searching", detail="research_api", force=True)
        try:
            bundle = self.research_engine.research(
                query or " ".join(urls or []),
                urls=urls,
                allow_web=allow_web,
                active_project=self.active_project,
                lang=ui_lang,
                max_block_chars=max_chars,
            )
            summary = ResearchEngine.synthesize_offline_answer(bundle, lang=ui_lang)
            ctx = bundle.to_context_dict()
            self.research_engine.record_result(
                query=query or " ".join(urls or []),
                summary=summary,
                mode=bundle.mode,
                sources=ctx["sources"],
            )
            self.working_memory.set_last_finding(
                origin="research",
                title=bundle.query or (query or "Research"),
                summary=summary,
                sources=ctx["sources"],
                storage_frozen=self._is_storage_frozen(),
            )
            self.working_memory.set_focus_topic(
                bundle.query or query,
                active_project=self.active_project or "",
                storage_frozen=self._is_storage_frozen(),
            )
            if bundle.items:
                self.embodied_state.set_state("eureka", detail="research_ready", force=True)
            else:
                self.embodied_state.clear_state(expected_state="searching")
            return {
                "status": "ok",
                "query": bundle.query,
                "mode": bundle.mode,
                "research_context": ctx,
                "evidence_block": bundle.evidence_block,
                "summary": summary,
            }
        except Exception:
            self.embodied_state.clear_state(expected_state="searching")
            raise

    def handle_chat(self, body: dict[str, Any]) -> dict[str, Any]:
        """Smart chat dispatcher with embodied_state lifecycle protection."""
        self.embodied_state.set_state("listening", detail="chat_input", force=True)
        try:
            return self._handle_chat_inner(body)
        finally:
            self.embodied_state.clear_state(expected_state="listening")
            self.embodied_state.clear_state(expected_state="searching")
            self.embodied_state.clear_state(expected_state="thinking")

    def _handle_chat_inner(self, body: dict[str, Any]) -> dict[str, Any]:
        """Smart chat dispatcher: verbal unlock -> glossary -> commitments -> research -> partner chat."""
        text = str(body.get("text") or body.get("message") or "").strip()
        if not text:
            raise ValueError("Missing required field 'text'.")

        explicit_play_audio: bool | None = (
            bool(body["play_audio"]) if ("play_audio" in body and body.get("play_audio") is not None) else None
        )
        play_audio = bool(explicit_play_audio) if explicit_play_audio is not None else False
        snap = self.probe.get_cached_window_snapshot()
        app_exe = snap.foreground_exe or "chat"
        focus_state = self.fsm.current_state

        # 1. Verbal privacy delegation unlock / revoke
        unlock_intent = self.privacy.parse_verbal_unlock_intent(text)
        if unlock_intent is not None:
            if unlock_intent.get("action") == "revoke":
                res = self.privacy.revoke_unlock(unlock_intent.get("scope"))
                reply = "了解、プライバシー保護を元のロック状態に戻したよ。"
            else:
                res = self.privacy.grant_temporary_unlock(
                    scope=str(unlock_intent.get("scope") or "password_managers"),
                    ttl_sec=float(unlock_intent.get("ttl_sec") or 120.0),
                    reason=str(unlock_intent.get("reason") or text),
                )
                ttl_val = int(round(float(res.get("ttl_sec", 120))))
                scope_val = res.get("scope", "password_managers")
                reply = (
                    f"わかったよ。{scope_val} の保護を {ttl_val} 秒間だけ一時アンロックするね。"
                    "終わったらすぐ再ロックするし、生のパスワードは記憶には残さないから安心して。"
                )
            self.event_bus.publish(
                "privacy_unlock_change",
                {
                    "action": unlock_intent.get("action"),
                    "result": res,
                    "active_unlocks": self.privacy.active_unlocks(),
                },
            )
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion="gentle",
                focus_state=focus_state,
                explicit_play_audio=explicit_play_audio,
            )
            return {
                "status": "ok",
                "route": "privacy_unlock",
                "reply": reply,
                "emotion": "gentle",
                "tts": tts_meta,
                "unlock_result": res,
                "active_unlocks": self.privacy.active_unlocks(),
            }

        # 2. Glossary registration instruction
        glossary_intent = parse_glossary_instruction(text)
        if glossary_intent is not None:
            scope = str(body.get("scope") or glossary_intent.get("scope") or "global")
            res = self.glossary.upsert_term(
                source_term=glossary_intent["source_term"],
                target_term=glossary_intent["target_term"],
                scope=scope,
                direction=glossary_intent.get("direction", "both"),
                force_user_override=bool(body.get("force_user_override", False)),
            )
            if res.get("protected"):
                reply = (
                    f"『{glossary_intent['source_term']}』は手動登録済みの訳語"
                    f"（{res.get('existing_target')}）があるから、上書きせずに保護しておいたよ。"
                )
            else:
                reply = (
                    f"覚えたよ！『{glossary_intent['source_term']}』は"
                    f"『{glossary_intent['target_term']}』（scope: {scope}）として訳すね。"
                )
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion="proud",
                focus_state=focus_state,
                explicit_play_audio=explicit_play_audio,
            )
            return {
                "status": "ok",
                "route": "glossary_upsert",
                "reply": reply,
                "emotion": "proud",
                "tts": tts_meta,
                "glossary_result": res,
            }

        # 2.5. Conversational self-study management (local folders / SSH roots / enable / scan)
        study_intent = parse_self_study_instruction(text)
        if study_intent is not None:
            return self._handle_self_study_chat_intent(
                study_intent,
                focus_state,
                explicit_play_audio=explicit_play_audio,
            )

        # 2.6. Conversational confirmation / correction feedback for activity observation murmurs
        fb_intent = parse_murmur_feedback_instruction(
            text,
            has_recent_observation=self.murmur_engine.has_recent_observation(within_sec=600.0),
        )
        if fb_intent is not None:
            fb_res = self.murmur_engine.record_feedback(
                verdict=str(fb_intent.get("verdict") or "confirm"),
                corrected_activity=str(fb_intent.get("corrected_activity") or ""),
                corrected_genre=str(fb_intent.get("corrected_genre") or ""),
            )
            verdict = str(fb_intent.get("verdict") or "confirm")
            if verdict == "confirm":
                reply = "よかった、合ってたんだね！この作業パターンも覚えておくよ。"
            elif verdict == "correct":
                learned_act = str(fb_res.get("learned_activity") or fb_intent.get("corrected_activity") or "")
                reply = (
                    f"教えてくれてありがとう！今は『{learned_act}』なんだね。"
                    "しっかり覚えて次からの観察に活かすよ。"
                )
            else:
                reply = "わかったよ、今は静かに見守ってるね。"
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion="warm",
                focus_state=focus_state,
                explicit_play_audio=explicit_play_audio,
            )
            return {
                "status": str(fb_res.get("status") or "ok"),
                "route": "murmur_feedback",
                "reply": reply,
                "emotion": "warm",
                "tts": tts_meta,
                "feedback_result": fb_res,
            }

        # 2.6 Conversational avatar render mode & Win32 overlay commands
        ao_intent = self._parse_avatar_overlay_chat_intent(text)
        if ao_intent is not None:
            return self._handle_avatar_overlay_chat_intent(
                ao_intent,
                focus_state=focus_state,
                spawn_overlay=bool(body.get("spawn_overlay", True)),
                explicit_play_audio=explicit_play_audio,
            )

        # 2.7 Conversational Right-to-Forget for activity logs
        forget_act_intent = self._parse_forget_activity_chat_intent(text)
        if forget_act_intent is not None:
            del_res = self.db.delete_activity_window(
                hours=forget_act_intent.get("hours"),
                pc_target=forget_act_intent.get("pc_target"),
                include_chat_turns=bool(forget_act_intent.get("include_chat_turns", False)),
            )
            self.event_bus.publish(
                "self_study_updated",
                {"action": "forget_activity", "result": del_res},
            )
            ui_lang_fa = str(load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
            tot_del = int(del_res.get("total_deleted") or 0)
            pc_lbl = str(forget_act_intent.get("pc_target") or "")
            if ui_lang_fa.startswith("ja"):
                scope_part = f"（対象PC: {pc_lbl}）" if pc_lbl else ""
                reply = f"了解、指定範囲の行動ログを {tot_del} 件すっかり忘却しておいたよ{scope_part}。"
            else:
                scope_part = f" ({pc_lbl})" if pc_lbl else ""
                reply = f"Done — I forgot {tot_del} activity log entries{scope_part}."
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion="gentle",
                focus_state=focus_state,
                explicit_play_audio=explicit_play_audio,
            )
            return {
                "status": "ok",
                "route": "forget_activity",
                "reply": reply,
                "emotion": "gentle",
                "tts": tts_meta,
                "forget_result": del_res,
            }

        # 2.75 WorkingMemory cross-route handoff pre-check (< 1 ms)
        ui_lang_wm = str(body.get("lang") or load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        wm_ref = self.working_memory.resolve_working_reference(text)

        # 2.76 Working context / constraint reset intent
        reset_intent = wm_ref.get("reset_intent")
        if isinstance(reset_intent, dict):
            slot_target = str(reset_intent.get("slot") or "all")
            clr_res = self.working_memory.clear(
                slot_target,
                storage_frozen=self._is_storage_frozen(),
            )
            self.event_bus.publish(
                "working_context_updated",
                {"action": "clear", "slot": slot_target, "snapshot": self.working_memory.snapshot()},
            )
            if ui_lang_wm.startswith("ja"):
                reply = (
                    "了解、短期の回答ルール（制約）を解除したよ！"
                    if slot_target == "session_constraints"
                    else "了解、現在の作業文脈（ワーキングメモリ）をすっきりリセットしたよ！"
                )
            else:
                reply = (
                    "Cleared your active session constraints!"
                    if slot_target == "session_constraints"
                    else "Cleared your active working memory context!"
                )
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion="gentle",
                focus_state=focus_state,
                explicit_play_audio=explicit_play_audio,
            )
            return {
                "status": "ok",
                "route": "working_context_reset",
                "slot": slot_target,
                "clear_result": clr_res,
                "reply": reply,
                "emotion": "gentle",
                "tts": tts_meta,
            }

        # 2.77 Short-term session constraint registration
        constraint_intent = wm_ref.get("constraint_intent")
        if isinstance(constraint_intent, dict):
            c_str = str(constraint_intent.get("constraint") or "").strip()
            if c_str:
                active_constraints = self.working_memory.add_session_constraint(
                    c_str,
                    storage_frozen=self._is_storage_frozen(),
                )
                self.event_bus.publish(
                    "working_context_updated",
                    {"action": "constraint_added", "constraints": active_constraints},
                )
                if bool(constraint_intent.get("only_constraint", True)):
                    reply = (
                        f"わかったよ！しばらく『{c_str}』のルールで返答するね。（解除したい時は「制約を解除して」と言ってね）"
                        if ui_lang_wm.startswith("ja")
                        else f'Got it — I will follow "{c_str}" for this session. Say "clear constraints" anytime to reset.'
                    )
                    tts_meta = self._dispatch_partner_reply_speech(
                        reply,
                        emotion="cheerful",
                        focus_state=focus_state,
                        explicit_play_audio=explicit_play_audio,
                    )
                    return {
                        "status": "ok",
                        "route": "working_constraint_set",
                        "constraints": active_constraints,
                        "reply": reply,
                        "emotion": "cheerful",
                        "tts": tts_meta,
                    }
                residual = str(constraint_intent.get("residual_text") or "").strip()
                if residual:
                    text = residual
                    wm_ref = self.working_memory.resolve_working_reference(text)

        # 2.78 Natural-language error resolution learning ("直った！原因は〇〇だった")
        res_learn_intent = parse_resolution_report_intent(text)
        if isinstance(res_learn_intent, dict):
            last_err = self.working_memory.get_last_error()
            note = str(res_learn_intent.get("resolution_note") or "")
            fp = str((last_err or {}).get("fingerprint") or "")
            err_kind = str((last_err or {}).get("error_kind") or "generic_error")
            err_sum = str((last_err or {}).get("exception_line") or (last_err or {}).get("summary") or note)
            f_hint = str((last_err or {}).get("file_hint") or "")
            learn_res = self.stuck_assist.learn_resolution(
                fingerprint=fp,
                error_kind=err_kind,
                error_summary=err_sum,
                resolution_note=note,
                file_hint=f_hint,
                project_tag=str(self.active_project or ""),
                storage_frozen=self._is_storage_frozen(),
            )
            if learn_res.get("saved"):
                self.embodied_state.set_state("eureka", detail="resolution_learned", force=True)
                reply = (
                    f"解決お疲れさま！『{note}』を今回のエラー解決メモとして覚えたよ。次同じエラーが出たらすぐ思い出すね！"
                    if ui_lang_wm.startswith("ja")
                    else f'Awesome! Saved "{note}" as the fix memory for this error so I can remind you next time.'
                )
            else:
                reply = (
                    f"解決お疲れさま！今はディスク空き容量保護（100GB床凍結）中だからディスク保存は控えたけど、『{note}』は今のセッションで覚えておくね。"
                    if ui_lang_wm.startswith("ja")
                    else f'Glad it is fixed! Disk floor freeze is active so I skipped disk write, keeping "{note}" in session memory.'
                )
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion="proud",
                focus_state=focus_state,
                explicit_play_audio=explicit_play_audio,
            )
            return {
                "status": "ok",
                "route": "error_resolution_learned",
                "learn_result": learn_res,
                "reply": reply,
                "emotion": "proud",
                "tts": tts_meta,
            }

        # 2.8 Conversational Daily Digest / temporal recap questions
        digest_intent = self._parse_daily_digest_chat_intent(text)
        if digest_intent is not None:
            return self.handle_daily_digest(
                {
                    "hours": digest_intent.get("hours", 24.0),
                    "pc_target": digest_intent.get("pc_target"),
                    "lang": body.get("lang"),
                    "narrate": True,
                    "crystallize": False,
                    "play_audio": explicit_play_audio,
                },
                question_text=text,
                record_turn=True,
            )

        # 2.82 Morning Briefing & Daily Focus Goal pinning (v0.12.0)
        focus_intent = parse_daily_focus_intent(
            text,
            recent_briefing_active=self.morning_briefing.is_recent_briefing_active(),
        )
        if isinstance(focus_intent, dict):
            return self.handle_daily_focus(
                {
                    "focus_goal": focus_intent.get("focus_goal") or None,
                    "status": "achieved" if focus_intent.get("action") == "achieve" else "active",
                    "project_tag": self.active_project or "",
                    "lang": body.get("lang"),
                    "play_audio": explicit_play_audio,
                },
                focus_state=focus_state,
            )

        briefing_intent = parse_morning_briefing_intent(text)
        if isinstance(briefing_intent, dict):
            return self.handle_morning_briefing(
                {
                    "kind": briefing_intent.get("kind", "morning"),
                    "lang": body.get("lang"),
                    "narrate": True,
                    "play_audio": explicit_play_audio,
                },
                focus_state=focus_state,
                record_turn=True,
                question_text=text,
            )

        # 2.84 Explicit-trigger Safe Clipboard Assist (v0.12.0, zero background polling)
        clip_intent = detect_clipboard_chat_intent(text)
        if isinstance(clip_intent, dict):
            return self.handle_clipboard_assist(
                {
                    "instruction": clip_intent.get("instruction", text),
                    "mode": clip_intent.get("mode", "auto"),
                    "text_override": body.get("clipboard_text_override"),
                    "lang": body.get("lang"),
                    "play_audio": explicit_play_audio,
                    "narrate": True,
                },
                focus_state=focus_state,
                record_turn=True,
            )

        # 2.85 Save last finding (Research / DualBrain / StuckDiagnosis / DailyDigest) to research note
        if is_save_last_research_intent(text) or bool(wm_ref.get("save_finding_intent")):
            last_finding = self.working_memory.get_last_finding()
            last_res = self.research_engine.get_last_result()
            ui_lang_sr = str(body.get("lang") or load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
            target_title = ""
            target_summary = ""
            target_origin = "research"
            if isinstance(last_finding, dict) and str(last_finding.get("summary") or "").strip():
                target_title = str(last_finding.get("title") or "Working Finding")
                target_summary = str(last_finding.get("summary") or "")
                target_origin = str(last_finding.get("origin") or "research")
            elif isinstance(last_res, dict) and str(last_res.get("summary") or "").strip():
                target_title = str(last_res.get("query") or "Research Note")
                target_summary = str(last_res.get("summary") or "")
                target_origin = "research"
            else:
                reply = (
                    "まだ直近の調査・診断結果がないみたい。先に調べたいテーマやエラーを教えてね！"
                    if ui_lang_sr.startswith("ja")
                    else "There is no recent research or diagnosis result to save yet. Ask me to investigate a topic or error first!"
                )
                tts_meta = self._dispatch_partner_reply_speech(
                    reply, emotion="curious", focus_state=focus_state, explicit_play_audio=explicit_play_audio
                )
                return {"status": "ok", "route": "research_save_empty", "reply": reply, "emotion": "curious", "tts": tts_meta}
            slug = f"{target_origin}_{int(time.time())}"
            proposal = self.action_runner.propose_action(
                action_kind="save_research_note",
                params={
                    "slug": slug,
                    "title": target_title,
                    "content": target_summary,
                },
                target_summary=f"ノート保存 ({target_origin}): {target_title[:70]}",
            )
            self.embodied_state.set_state("eureka", detail="note_proposed", force=True)
            reply = (
                f"了解！直近の結果（『{target_title[:40]}』）をノートに保存する提案を用意したよ。承認ボタンで保存できるよ！"
                if ui_lang_sr.startswith("ja")
                else f'Prepared a save-note proposal for your last {target_origin} result ("{target_title[:40]}"). Approve to save!'
            )
            tts_meta = self._dispatch_partner_reply_speech(
                reply, emotion="cheerful", focus_state=focus_state, explicit_play_audio=explicit_play_audio
            )
            return {
                "status": "ok",
                "route": "research_save_proposed",
                "reply": reply,
                "emotion": "cheerful",
                "proposal": proposal,
                "finding_origin": target_origin,
                "last_research": last_res,
                "last_finding": last_finding,
                "tts": tts_meta,
            }

        # 2.9 Secretary Commitments & Reminders natural-language intent (JA/EN, < 1 ms, with WorkingMemory deictic expansion)
        ui_lang_cmt = str(body.get("lang") or load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        cmt_input_text = str(wm_ref.get("expanded_commitment_text") or text)
        cmt_res = self.commitments.handle_chat_intent(
            cmt_input_text,
            active_project=self.active_project,
            lang=ui_lang_cmt,
        )
        if cmt_res is not None:
            hint_st = str(cmt_res.get("embodied_state_hint") or "eureka")
            if hint_st != "idle_relax":
                self.embodied_state.set_state(hint_st, detail=f"commitment_{cmt_res.get('action', 'ok')}", force=True)
            cmt_obj = cmt_res.get("commitment")
            if isinstance(cmt_obj, dict):
                self.working_memory.add_entities(
                    [str(cmt_obj.get("commitment_id") or ""), str(cmt_obj.get("title") or "")],
                    storage_frozen=self._is_storage_frozen(),
                )
            reply = str(cmt_res.get("reply") or "")
            emo = str(cmt_res.get("emotion") or "cheerful")
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion=emo,
                focus_state=focus_state,
                explicit_play_audio=explicit_play_audio,
            )
            return {
                "status": "ok",
                "route": "commitment",
                "action": cmt_res.get("action"),
                "commitment": cmt_obj,
                "commitments": cmt_res.get("commitments"),
                "resolved_from": wm_ref.get("resolved_from"),
                "reply": reply,
                "emotion": emo,
                "tts": tts_meta,
            }

        # 2.94 Spatial & Dev Screen Query v2 (runs before follow-up stuck check so "今の画面のエラー見て" goes to OCR+Stuck)
        stuck_intent = detect_stuck_chat_intent(text, has_last_error=wm_ref.get("last_error") is not None)
        screen_intent = parse_screen_query_intent(text)
        if screen_intent.get("is_screen_query") and (
            not isinstance(stuck_intent, dict) or stuck_intent.get("kind") != "pasted_error"
        ):
            screen_body: dict[str, Any] = {
                "question": text,
                "window_query": str(body.get("window_query") or screen_intent.get("window_query") or "foreground"),
                "region_hint": str(body.get("region_hint") or screen_intent.get("region_hint") or "auto"),
                "speaker_hint": str(body.get("speaker_hint") or screen_intent.get("speaker_hint") or ""),
                "target_lang": str(body.get("target_lang") or screen_intent.get("target_lang") or "ja"),
                "style_mode": str(body.get("style_mode") or screen_intent.get("style_mode") or "persona_explain"),
                "query_mode": str(body.get("query_mode") or screen_intent.get("query_mode") or "dialogue_translate"),
                "speak_tts": bool(body.get("speak_tts", screen_intent.get("speak_tts", False))),
                "play_audio": play_audio,
                "scopes": body.get("scopes"),
                "image_bmp_base64": body.get("image_bmp_base64"),
                "precheck_mode": body.get("precheck_mode"),
                "lang": body.get("lang"),
            }
            if "stream_tts" in body and body.get("stream_tts") is not None:
                screen_body["stream_tts"] = bool(body.get("stream_tts"))
            res = self.handle_screen_ask(screen_body)
            reply = str(res.get("reply") or res.get("speech_text") or "")
            return {
                "status": res.get("status", "ok"),
                "route": "screen_query",
                "reply": reply,
                "emotion": "curious" if res.get("status") == "ok" else "gentle",
                "screen_result": res,
            }

        # 2.95 Stuck Diagnosis direct route (pasted traceback or follow-up about last error)
        if isinstance(stuck_intent, dict):
            last_err = wm_ref.get("last_error")
            if bool(stuck_intent.get("delegate_dual_brain")):
                # Enrich query with last_error_context before handing off to DualBrain
                err_extra = ""
                if isinstance(last_err, dict):
                    err_extra = (
                        f" [対象エラー: {last_err.get('exception_line') or last_err.get('summary')} "
                        f"@ {last_err.get('file_hint')}:{last_err.get('line_no')}]"
                    )
                enriched_q = f"{text}{err_extra}".strip()
                return self.dual_brain.accept_and_dispatch(
                    text=enriched_q,
                    body=body,
                    focus_state=focus_state,
                    active_project=self.active_project,
                    play_audio=play_audio,
                )
            target_input: dict[str, Any] | str | None = (
                stuck_intent["snippet"] if stuck_intent.get("kind") == "pasted_error" else last_err
            )
            if target_input is None:
                reply = (
                    "いま手元に直近のエラー記録がないみたい。エラーログを貼り付けてくれるか、ログ監視に登録してくれたらすぐ 3 点突合で診断するよ！"
                    if ui_lang_wm.startswith("ja")
                    else "I don't have a recent error on file yet. Paste the traceback or register a build log and I will diagnose it immediately!"
                )
                tts_meta = self._dispatch_partner_reply_speech(
                    reply, emotion="curious", focus_state=focus_state, explicit_play_audio=explicit_play_audio
                )
                return {"status": "ok", "route": "stuck_diagnosis", "diagnosis": None, "reply": reply, "emotion": "curious", "tts": tts_meta}

            diag_out = self.handle_stuck_diagnose(
                {"error_event": target_input, "lang": ui_lang_wm, "question": text, "use_llm": bool(body.get("use_llm", False))},
            )
            reply = str(diag_out.get("reply") or "")
            tts_meta = self._dispatch_partner_reply_speech(
                reply, emotion="curious", focus_state=focus_state, explicit_play_audio=explicit_play_audio
            )
            return {
                "status": "ok",
                "route": "stuck_diagnosis",
                "diagnosis": diag_out.get("diagnosis"),
                "reply": reply,
                "emotion": "curious",
                "tts": tts_meta,
            }

        # 3.5. Async Dual-Brain heavy-task triage
        triage = classify_dual_brain_request(text, body)
        if triage.get("needs_background_job"):
            decision = self.privacy.check_probe(self.probe)
            if not decision.blocked:
                self.presence.record_engagement(
                    app_exe=app_exe,
                    focus_state=focus_state,
                    category="casual_checkin",
                    engaged=True,
                    outcome="accept",
                )
            return self.dual_brain.accept_and_dispatch(
                text=text,
                body=body,
                focus_state=focus_state,
                active_project=self.active_project,
                play_audio=play_audio,
            )

        # 4. Progress-aware partner chat (3-layer memory budget <= 1,600 chars + multi-turn continuity)
        decision = self.privacy.check_probe(self.probe)
        if not decision.blocked:
            self.presence.record_engagement(
                app_exe=app_exe,
                focus_state=focus_state,
                category="casual_checkin",
                engaged=True,
                outcome="accept",
            )

        emotion = "warm" if focus_state == IMMERSIVE_LOCK else "gentle"
        ui_lang = str(load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        job_snippet = self.dual_brain.build_context_snippet()
        status_query = is_job_status_query(text)
        text_low = text.lower()
        mesh_query = any(k in text_low for k in _MESH_STATUS_KEYWORDS)
        mesh_line = self.multi_pc_mesh.mesh_summary()

        # Working Context Block (<= 260 chars): active session_constraints, focus_topic, recent error/finding
        working_block, working_meta = self.working_memory.build_prompt_block(
            max_chars=260,
            query=text,
            lang=ui_lang,
        )

        # Layer C (<= 300 chars): Recent 30-min multi-turn chat sliding window
        recent_turns = self.db.get_recent_chat_turns_within(within_sec=1800.0, limit=8)
        history_messages, history_chars = self._build_history_window(
            recent_turns,
            max_chars=300,
            max_messages=6,
        )

        # Layer B (<= 260 chars): Recent multi-PC activity, episodes & confirmed habits snapshot
        activity_snapshot = self.daily_digest.build_compact_activity_snapshot(
            hours=6.0,
            max_chars=260,
            lang=ui_lang,
        )

        # Layer A (<= 950 chars, total Working + A + B + C <= 1,600 chars)
        research_intent = detect_research_intent(text)
        explicit_urls = body.get("urls") if isinstance(body.get("urls"), list) else None
        needs_quick_research = bool(research_intent.get("needs_research") or explicit_urls or body.get("allow_web") is True)
        self.embodied_state.set_state(
            "searching",
            detail="web+corpus" if needs_quick_research else "corpus_recall",
            force=True,
        )
        recent_project_tags = self.db.list_recent_active_project_tags(hours=24.0, limit=8)
        recall_query = text
        wm_topic = str(working_meta.get("working_topic") or "").strip()
        if wm_topic and len(text) < 28:
            recall_query = f"{text} {wm_topic}"
        recall_res = self.corpus_recall.recall(
            recall_query,
            active_project=self.active_project,
            recent_project_tags=recent_project_tags,
            recent_chat_turns=recent_turns,
            limit=4,
            lang=ui_lang,
        )
        recalled_hits = [
            h for h in (recall_res.get("hits") or []) if float(h.get("score", 0.0)) >= 0.35
        ]
        recalled_shards: list[str] = []
        for h in recalled_hits:
            mid = str(h.get("mod_id") or "")
            if mid and mid not in recalled_shards:
                recalled_shards.append(mid)

        total_mem_budget = 1600
        recall_budget = max(
            180,
            min(950, total_mem_budget - len(working_block) - history_chars - len(activity_snapshot)),
        )
        recall_snippet = (
            self.corpus_recall.format_recall_context(recalled_hits, max_chars=recall_budget)
            if recalled_hits
            else ""
        )
        # Hard guard: len(Working) + len(LayerA) + len(LayerB) + len(LayerC) <= 1,600 chars
        if len(working_block) + len(recall_snippet) + len(activity_snapshot) + history_chars > total_mem_budget:
            avail_recall = max(0, total_mem_budget - len(working_block) - len(activity_snapshot) - history_chars)
            if len(recall_snippet) > avail_recall:
                recall_snippet = (
                    (recall_snippet[: avail_recall - 1].rstrip() + "…") if avail_recall > 20 else ""
                )
        if len(working_block) + len(recall_snippet) + len(activity_snapshot) + history_chars > total_mem_budget:
            avail_act = max(0, total_mem_budget - len(working_block) - len(recall_snippet) - history_chars)
            if len(activity_snapshot) > avail_act:
                activity_snapshot = (
                    (activity_snapshot[: avail_act - 1].rstrip() + "…") if avail_act > 20 else ""
                )
        if len(working_block) + len(recall_snippet) + len(activity_snapshot) + history_chars > total_mem_budget:
            avail_wm = max(0, total_mem_budget - len(recall_snippet) - len(activity_snapshot) - history_chars)
            if len(working_block) > avail_wm:
                working_block = (
                    (working_block[: avail_wm - 1].rstrip() + "…") if avail_wm > 16 else working_block[:avail_wm]
                )
        injected_chars = len(working_block) + len(recall_snippet) + len(activity_snapshot) + history_chars

        # Step 3.2: Quick URL / Web + Local cross-source research when requested
        research_bundle: Any = None
        research_context: dict[str, Any] = {
            "used": False,
            "mode": "local_only",
            "source_count": 0,
            "sources": [],
            "blocked_urls": [],
        }
        if needs_quick_research:
            research_bundle = self.research_engine.research(
                text,
                urls=[str(u) for u in explicit_urls] if explicit_urls else None,
                allow_web=body.get("allow_web"),
                active_project=self.active_project,
                lang=ui_lang,
                max_block_chars=1400,
            )
            research_context = research_bundle.to_context_dict()

        context_line = f"Active project: {self.active_project or 'none'}, focus_state: {focus_state}, presence_mode: {self.policy.presence_mode}."
        system_content = (
            "あなたはユーザーの傍らに常駐する温かく簡潔な相棒パートナー AI（Reverie）です。"
            "日本語で自然に返答してください。" + context_line
        )
        if working_block:
            system_content += f"\n[現在の作業文脈・短期ルール]\n{working_block}"
        if mesh_line:
            system_content += f"\n自宅 LAN マルチ PC 稼働状況: {mesh_line}"
        if activity_snapshot:
            system_content += f"\n[直近マルチPC活動・習慣]\n{activity_snapshot}"
        if recall_snippet:
            system_content += f"\n[想起されたローカル/SSH学習知識]\n{recall_snippet}"
        if research_bundle is not None and research_bundle.evidence_block:
            system_content += (
                "\n[横断リサーチ根拠（出典番号 [S1] 等を活かして正確に要約・回答すること）]\n"
                f"{research_bundle.evidence_block}"
            )
        if job_snippet:
            system_content += f"\n現在の裏ジョブ状況:\n{job_snippet}"
        messages: list[dict[str, str]] = [{"role": "system", "content": system_content}]
        messages.extend(history_messages)
        messages.append({"role": "user", "content": scrub_sensitive_text(text)})

        self.embodied_state.set_state(
            "thinking",
            detail="research_synth" if needs_quick_research else "npu_inference",
            force=True,
        )

        stream_tts = bool(body.get("stream_tts", False))
        speak_result: dict[str, Any] | None = None
        first_audio_ready_ms: Any = None
        reply = ""
        if stream_tts:
            _want_stream_tts, stream_play_audio, _stream_reason = self._resolve_tts_policy(
                explicit_play_audio=explicit_play_audio,
                focus_state=focus_state,
                proactive=False,
            )
            raw_speak = self.voice_relay.speak_stream(
                messages=messages,
                priority="p0",
                max_new_tokens=int(body.get("max_new_tokens", 160)),
                play_audio=stream_play_audio,
                emit_hud=True,
                persona_id=str(body.get("persona") or ""),
                emotion_hint=emotion,
                focus_state=focus_state,
                proactive=False,
            )
            speak_result = raw_speak if isinstance(raw_speak, dict) else {"status": "ok", "response": raw_speak}
            speak_status = str(speak_result.get("status", "")).lower()
            engram_online = not bool(speak_result.get("offline_degraded")) and speak_status not in (
                "offline_degraded",
                "error",
                "suppressed",
            )
            if engram_online:
                reply = str(
                    speak_result.get("full_text")
                    or speak_result.get("text")
                    or ((speak_result.get("hud_event") or {}).get("committed_text") if isinstance(speak_result.get("hud_event"), dict) else "")
                    or ""
                ).strip()
            first_audio_ready_ms = speak_result.get("first_audio_ready_ms")
            if first_audio_ready_ms is None and isinstance(speak_result.get("hud_event"), dict):
                first_audio_ready_ms = speak_result["hud_event"].get("first_audio_ready_ms")
            engram_resp = speak_result
        else:
            priority = str(body.get("priority") or ("p0" if status_query else "p1"))
            default_allow_up = False if status_query else True
            chat_max_tok = int(body.get("max_new_tokens") or body.get("max_tokens") or 120)
            engram_resp = self.engram.chat_completions(
                messages=messages,
                persona=body.get("persona"),
                profile=body.get("profile"),
                ek_allow_upstream=bool(body.get("ek_allow_upstream", default_allow_up)),
                priority=priority,
                max_new_tokens=chat_max_tok,
            )
            engram_online = not bool(engram_resp.get("offline_degraded"))
            if engram_online:
                choices = engram_resp.get("choices") or []
                if choices and isinstance(choices[0], dict):
                    msg = choices[0].get("message") or {}
                    reply = str(msg.get("content") or "").strip()

        if not reply:
            if research_bundle is not None and (research_bundle.items or research_bundle.blocked_urls):
                reply = ResearchEngine.synthesize_offline_answer(research_bundle, lang=ui_lang)
            elif recalled_hits:
                reply = self.corpus_recall.synthesize_offline_answer(
                    text,
                    recalled_hits,
                    mesh_summary=mesh_line if mesh_query else "",
                    lang=ui_lang,
                )
            elif mesh_query and mesh_line:
                reply = f"現在の自宅 LAN マルチ PC メッシュ状況だよ: {mesh_line}"
            elif status_query and not engram_online and job_snippet:
                reply = (
                    "今は :18080 エンジンがオフライン縮退モードだけど、"
                    f"手元のジョブ台帳だとこういう状況だよ。\n{job_snippet}"
                )
            elif focus_state == IMMERSIVE_LOCK:
                reply = "ゲーム中でも話しかけてくれて嬉しいよ！今はオフライン待機中だけど、そばで見守ってるからね。"
            else:
                proj_part = f"（{self.active_project} 作業中）" if self.active_project else ""
                reply = f"受け取ったよ{proj_part}。今は :18080 エンジンがオフライン縮退モードだから、接続できたらすぐ本調子で答えるね。"

        if research_bundle is not None:
            self.research_engine.record_result(
                query=text,
                summary=reply,
                mode=research_bundle.mode,
                sources=research_context["sources"],
            )
            self.working_memory.set_last_finding(
                origin="research",
                title=research_bundle.query or text[:80],
                summary=reply,
                sources=research_context["sources"],
                storage_frozen=self._is_storage_frozen(),
            )
        try:
            self.working_memory.set_focus_topic(
                text[:80],
                active_project=str(self.active_project or ""),
                storage_frozen=self._is_storage_frozen(),
            )
            if recalled_hits:
                ents = [str(h.get("rel_path") or h.get("mod_id") or "") for h in recalled_hits[:3]]
                self.working_memory.add_entities(ents, storage_frozen=self._is_storage_frozen())
        except Exception:
            pass

        if research_context["used"] or recalled_hits or engram_online:
            self.embodied_state.set_state("eureka", detail="answer_ready", force=True)

        recalled_mods = list((engram_resp.get("ek_meta") or {}).get("auto_recalled_mods") or [])
        for sh_id in recalled_shards:
            if sh_id not in recalled_mods:
                recalled_mods.append(sh_id)

        if not decision.blocked:
            self.db.record_chat_turn(
                role="user",
                content=scrub_sensitive_text(text),
                emotion="neutral",
                active_project=self.active_project,
            )
            self.db.record_chat_turn(
                role="assistant",
                content=scrub_sensitive_text(reply),
                emotion=emotion,
                active_project=self.active_project,
                referenced_mods=recalled_mods,
            )

        tts_meta = self._dispatch_partner_reply_speech(
            reply,
            emotion=emotion,
            focus_state=focus_state,
            explicit_play_audio=explicit_play_audio,
            already_spoken_stream=bool(stream_tts and engram_online),
            extra_partner_payload={
                "mounted_mods": recalled_mods,
                "recalled_shards": recalled_shards,
            },
            engram_online_hint=engram_online,
        )
        result: dict[str, Any] = {
            "status": "ok",
            "route": "chat",
            "reply": reply,
            "emotion": emotion,
            "tts": tts_meta,
            "active_project": self.active_project,
            "focus_state": focus_state,
            "engram_online": engram_online,
            "recalled_shards": recalled_shards,
            "recalled_hits": recalled_hits,
            "research_context": research_context,
            "memory_context": {
                "recalled_shards": recalled_shards,
                "recalled_hit_count": len(recalled_hits),
                "used_activity_digest": bool(activity_snapshot),
                "history_turns_used": len(history_messages),
                "expanded_query_used": bool(recall_res.get("expanded_query_used", False)),
                "injected_chars": injected_chars,
                "working_topic": str(working_meta.get("working_topic") or ""),
                "active_constraints_count": int(working_meta.get("active_constraints_count") or 0),
                "used_error_context": bool(working_meta.get("used_error_context", False)),
            },
            "ek_meta": engram_resp.get("ek_meta") if isinstance(engram_resp, dict) else None,
        }
        if stream_tts:
            result["speak_result"] = speak_result
            result["first_audio_ready_ms"] = first_audio_ready_ms
        return result

    def handle_stuck_diagnose(self, body: dict[str, Any]) -> dict[str, Any]:
        """オンデマンド 3 点根拠突合エラー診断を実行し WorkingMemory ＆ SSE を更新する。"""
        ui_lang = str(body.get("lang") or load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        raw_ev = body.get("error_event")
        snippet = str(body.get("snippet") or "").strip()
        log_name = str(body.get("log_name") or "").strip()

        target: dict[str, Any] | str | None = None
        if raw_ev is not None:
            target = raw_ev
        elif snippet:
            target = {"snippet": snippet, "log_name": log_name or "manual"}
        else:
            last_err = self.working_memory.get_last_error()
            if last_err is not None:
                target = last_err
            else:
                scan_errs = self.log_watcher.scan_incremental()
                if scan_errs:
                    target = scan_errs[0]

        if target is None:
            return {
                "status": "ok",
                "diagnosis": None,
                "reply": (
                    "直近のエラーは検知されていないよ。"
                    if ui_lang.startswith("ja")
                    else "No recent errors detected."
                ),
            }

        self.embodied_state.set_state("searching", detail="stuck_diagnosis", force=True)
        try:
            report = self.stuck_assist.diagnose_error(
                target,
                active_project=self.active_project,
                lang=ui_lang,
            )
            rdict = report.to_dict()
            cand_fix = (
                str((report.past_resolution or {}).get("resolution_note") or "")
                if isinstance(report.past_resolution, dict)
                else ""
            )
            frozen = self._is_storage_frozen()
            self.working_memory.set_last_error(
                {
                    "fingerprint": report.fingerprint,
                    "error_kind": report.error_kind,
                    "summary": report.exception_line,
                    "exception_line": report.exception_line,
                    "file_hint": report.file_hint,
                    "line_no": report.line_no,
                    "log_name": report.log_name or log_name,
                    "candidate_fix": cand_fix,
                    "repeat_count": report.repeat_count,
                    "is_repeated_stuck": report.is_repeated_stuck,
                },
                storage_frozen=frozen,
            )
            advice = report.quick_advice_ja if ui_lang.startswith("ja") else report.quick_advice_en
            summary_for_note = f"{advice}\n\n{report.prompt_evidence_block}".strip()
            self.working_memory.set_last_finding(
                origin="stuck_diagnosis",
                title=f"エラー診断: {report.exception_line[:70]}",
                summary=summary_for_note,
                sources=[h.get("rel_path", "") for h in report.corpus_hits[:3]],
                storage_frozen=frozen,
            )
            self.embodied_state.set_state("eureka", detail="stuck_diagnosis_ready", force=True)
            self.event_bus.publish(
                "stuck_diagnosis_ready",
                {
                    "fingerprint": report.fingerprint,
                    "error_kind": report.error_kind,
                    "exception_line": report.exception_line,
                    "file_hint": report.file_hint,
                    "line_no": report.line_no,
                    "log_name": report.log_name,
                    "has_past_resolution": report.past_resolution is not None,
                    "quick_advice": advice,
                },
            )
            return {
                "status": "ok",
                "diagnosis": rdict,
                "reply": advice,
            }
        except Exception:
            self.embodied_state.clear_state(expected_state="searching")
            raise

    # ------------------------------------------------------------------
    # Phase 12 (v0.12.0): Morning Briefing, Safe Clipboard Assist & Screen Query v2
    # ------------------------------------------------------------------
    def handle_morning_briefing(
        self,
        body: dict[str, Any],
        *,
        focus_state: str | None = None,
        record_turn: bool = False,
        question_text: str = "",
    ) -> dict[str, Any]:
        """朝の作戦会議・再開ブリーフィングを実行し、必要に応じて発話・WorkingMemory 記録を行う。"""
        eff_lang = str(body.get("lang") or load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        kind = str(body.get("kind") or "morning").strip().lower()
        narrate = bool(body.get("narrate", True))
        mark_flag = bool(body.get("mark_briefed", True))
        explicit_play_audio = body.get("play_audio") if "play_audio" in body else None
        f_state = focus_state or self.fsm.current_state
        frozen = self._is_storage_frozen()

        briefing = self.morning_briefing.build_briefing(kind=kind, lang=eff_lang)
        if mark_flag:
            self.morning_briefing.mark_briefed(kind=kind, storage_frozen=frozen)

        reply = str(briefing.get("narrative_summary") or "")
        title = (
            "朝の作戦会議"
            if (kind == "morning" and eff_lang.startswith("ja"))
            else ("作業再開ブリーフィング" if eff_lang.startswith("ja") else f"{kind.title()} Briefing")
        )
        try:
            self.working_memory.set_last_finding(
                origin="morning_briefing",
                title=title,
                summary=reply,
                storage_frozen=frozen,
            )
            self.event_bus.publish(
                "working_context_updated",
                {"action": "morning_briefing", "snapshot": self.working_memory.snapshot()},
            )
        except Exception:
            pass

        tts_meta: dict[str, Any] | None = None
        if narrate and reply:
            self.embodied_state.set_state("eureka", detail="morning_briefing", force=True)
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion="sparkle",
                focus_state=f_state,
                explicit_play_audio=explicit_play_audio,
                extra_partner_payload={"morning_briefing": briefing},
            )

        if record_turn and not frozen:
            try:
                if question_text:
                    self.db.record_chat_turn("user", question_text, "neutral", self.active_project, [])
                self.db.record_chat_turn("assistant", reply, "sparkle", self.active_project, [])
            except Exception:
                pass

        return {
            "status": "ok",
            "route": "morning_briefing",
            "briefing": briefing,
            "reply": reply,
            "emotion": "sparkle",
            "tts": tts_meta,
        }

    def handle_daily_focus(
        self,
        body: dict[str, Any],
        *,
        focus_state: str | None = None,
    ) -> dict[str, Any]:
        """今日のフォーカス目標を登録・達成更新し、WorkingMemory へピン留めする。"""
        eff_lang = str(body.get("lang") or load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        raw_goal = body.get("focus_goal")
        focus_goal = str(raw_goal).strip() if raw_goal is not None else None
        status = str(body.get("status") or "active").strip().lower()
        proj = str(body.get("project_tag") or self.active_project or "")
        explicit_play_audio = body.get("play_audio") if "play_audio" in body else None
        f_state = focus_state or self.fsm.current_state
        frozen = self._is_storage_frozen()

        plan = self.morning_briefing.set_today_focus_plan(
            focus_goal=focus_goal,
            project_tag=proj,
            status=status,
            storage_frozen=frozen,
        )
        self.event_bus.publish(
            "working_context_updated",
            {"action": "daily_focus", "plan": plan, "snapshot": self.working_memory.snapshot()},
        )
        goal_txt = str(plan.get("focus_goal") or "")
        if status == "achieved":
            reply = (
                f"おつかれさま！今日の目標『{goal_txt or 'フォーカス目標'}』達成おめでとう！"
                if eff_lang.startswith("ja")
                else f'Awesome work! Marked today\'s focus goal ("{goal_txt or "Daily Focus"}") as achieved!'
            )
            emo = "proud"
        else:
            reply = (
                f"了解！今日の最優先目標を『{goal_txt}』にピン留めしたよ。一緒に進めていこうね！"
                if eff_lang.startswith("ja")
                else f'Pinned today\'s focus goal to "{goal_txt}"! Let\'s tackle it together.'
            )
            emo = "cheerful"
        self.embodied_state.set_state("eureka", detail="daily_focus", force=True)
        tts_meta = self._dispatch_partner_reply_speech(
            reply,
            emotion=emo,
            focus_state=f_state,
            explicit_play_audio=explicit_play_audio,
            extra_partner_payload={"daily_focus_plan": plan},
        )
        return {
            "status": "ok",
            "route": "daily_focus",
            "plan": plan,
            "reply": reply,
            "emotion": emo,
            "tts": tts_meta,
            "working_memory": self.working_memory.snapshot(),
        }

    def handle_clipboard_assist(
        self,
        body: dict[str, Any],
        *,
        focus_state: str | None = None,
        record_turn: bool = False,
    ) -> dict[str, Any]:
        """明示トリガー限定の安全クリップボード補助（生秘密鍵は DB/記憶へ 0 bytes 保護）。"""
        eff_lang = str(body.get("lang") or load_ui_prefs(self.config.runtime_dir).get("lang") or "ja")
        instruction = str(body.get("instruction") or "").strip()
        mode = str(body.get("mode") or "auto").strip().lower()
        text_override = body.get("text_override")
        narrate = bool(body.get("narrate", True))
        explicit_play_audio = body.get("play_audio") if "play_audio" in body else None
        f_state = focus_state or self.fsm.current_state
        frozen = self._is_storage_frozen()

        res = self.clipboard_assist.assist(
            instruction=instruction,
            mode=mode,
            text_override=str(text_override) if text_override is not None else None,
            active_project=str(self.active_project or ""),
            lang=eff_lang,
            storage_frozen=frozen,
        )
        status = str(res.get("status") or "ok")
        reply = str(res.get("reply") or "")
        emo = str(res.get("emotion") or ("gentle" if status.startswith("blocked") else "warm"))

        # 秘密鍵・保護窓遮断時は WorkingMemory・DB へ 1 バイトも書かない
        if status == "ok":
            self.event_bus.publish(
                "working_context_updated",
                {"action": "clipboard_assist", "category": res.get("category"), "snapshot": self.working_memory.snapshot()},
            )
            if record_turn and not frozen and reply:
                try:
                    self.db.record_chat_turn(
                        "assistant",
                        reply,
                        emo,
                        self.active_project,
                        [],
                    )
                except Exception:
                    pass

        tts_meta: dict[str, Any] | None = None
        if narrate and reply:
            if status == "ok":
                self.embodied_state.set_state("eureka", detail="clipboard_assist", force=True)
            tts_meta = self._dispatch_partner_reply_speech(
                reply,
                emotion=emo,
                focus_state=f_state,
                explicit_play_audio=explicit_play_audio,
                extra_partner_payload={"clipboard_category": res.get("category")},
            )

        return {
            "status": status,
            "route": "clipboard_assist",
            "category": res.get("category", "none"),
            "clipboard_result": res,
            "reply": reply,
            "emotion": emo,
            "tts": tts_meta,
        }

    def handle_screen_ask(self, body: dict[str, Any]) -> dict[str, Any]:
        """ScreenQueryBridge v2: 画面 OCR 結果からの StuckDiagnosisEngine 自動突合＆WorkingMemory 直結。"""
        question = str(body.get("question") or "")
        intent = parse_screen_query_intent(question) if question else {}
        query_mode = str(body.get("query_mode") or intent.get("query_mode") or "dialogue_translate")
        eff_lang = str(
            body.get("lang")
            or body.get("target_lang")
            or load_ui_prefs(self.config.runtime_dir).get("lang")
            or "ja"
        )
        known_keys = {
            "question",
            "window_query",
            "region_hint",
            "speaker_hint",
            "target_lang",
            "style_mode",
            "speak_tts",
            "play_audio",
            "scopes",
            "image_bmp_base64",
            "precheck_mode",
            "stream_tts",
            "query_mode",
            "lang",
        }
        extra: dict[str, Any] = {k: v for k, v in body.items() if k not in known_keys}
        extra["query_mode"] = query_mode
        if "stream_tts" in body and body.get("stream_tts") is not None:
            extra["stream_tts"] = bool(body.get("stream_tts"))

        res = self.screen_bridge.ask_screen(
            question=question,
            window_query=str(body.get("window_query") or intent.get("window_query") or "foreground"),
            region_hint=str(body.get("region_hint") or intent.get("region_hint") or "auto"),
            speaker_hint=str(body.get("speaker_hint") or intent.get("speaker_hint") or ""),
            target_lang=str(body.get("target_lang") or intent.get("target_lang") or "ja"),
            style_mode=str(body.get("style_mode") or intent.get("style_mode") or "persona_explain"),
            speak_tts=bool(body.get("speak_tts", intent.get("speak_tts", False))),
            play_audio=bool(body.get("play_audio", False)),
            scopes=body.get("scopes"),
            image_bmp_base64=body.get("image_bmp_base64"),
            precheck_mode=body.get("precheck_mode"),
            **extra,
        )

        reply = str(res.get("speech_text") or "")
        if res.get("status") == "blocked":
            reply = (
                "今はプライバシー保護中の画面だから、読み取りを止めてあるよ。必要なら一時アンロックを指示してね。"
                if eff_lang.startswith("ja")
                else "Screen reading is paused for a privacy-protected window. Grant a temporary unlock if needed."
            )
            res["reply"] = reply
            return res

        if res.get("status") == "ok":
            frozen = self._is_storage_frozen()
            ocr_text = str(res.get("ocr_text") or "").strip()
            combined_screen_text = "\n".join(x for x in (ocr_text, reply) if x).strip()

            has_error_sig = bool(
                combined_screen_text
                and (
                    query_mode == "error_diagnose"
                    or (detect_stuck_chat_intent(combined_screen_text) or {}).get("kind") == "pasted_error"
                    or bool(
                        re.search(
                            r"Traceback|Exception|Error:|FAILED|error\s+(?:CS|TS|C|E)\d+|SyntaxError|TypeError|ValueError|ImportError|ModuleNotFoundError",
                            combined_screen_text,
                        )
                    )
                )
            )
            if has_error_sig and combined_screen_text:
                try:
                    diag = self.stuck_assist.diagnose_error(
                        combined_screen_text,
                        active_project=self.active_project,
                        lang=eff_lang,
                    )
                    diag_dict = diag.to_dict()
                    res["stuck_diagnosis"] = diag_dict
                    advice = str(
                        diag_dict.get("quick_advice_ja") if eff_lang.startswith("ja") else diag_dict.get("quick_advice_en")
                    ).strip()
                    if advice:
                        reply = f"{reply}\n{advice}".strip() if (reply and advice not in reply) else advice
                        res["speech_text"] = reply
                    self.working_memory.set_last_error(
                        {
                            "fingerprint": diag_dict.get("fingerprint", ""),
                            "error_kind": diag_dict.get("error_kind", "generic_error"),
                            "exception_line": diag_dict.get("exception_line", ""),
                            "file_hint": diag_dict.get("file_hint", ""),
                            "line_no": diag_dict.get("line_no"),
                            "log_name": "screen_query",
                            "candidate_fix": (
                                (diag_dict.get("past_resolution") or {}).get("resolution_note", "")
                                if isinstance(diag_dict.get("past_resolution"), dict)
                                else ""
                            ),
                        },
                        storage_frozen=frozen,
                    )
                    self.event_bus.publish(
                        "stuck_diagnosis_ready",
                        {
                            "fingerprint": diag_dict.get("fingerprint", ""),
                            "error_kind": diag_dict.get("error_kind", "generic_error"),
                            "quick_advice": advice,
                            "source": "screen_query",
                        },
                    )
                except Exception:
                    pass

            summary_for_wm = reply or ocr_text[:300]
            if summary_for_wm:
                try:
                    self.working_memory.set_last_finding(
                        origin="screen_query",
                        title=(question or "画面確認")[:80],
                        summary=summary_for_wm,
                        storage_frozen=frozen,
                    )
                    self.event_bus.publish(
                        "working_context_updated",
                        {"action": "screen_query", "snapshot": self.working_memory.snapshot()},
                    )
                except Exception:
                    pass

        res["reply"] = reply
        return res

    def _build_handler_class(self) -> type[BaseHTTPRequestHandler]:
        daemon = self

        class ReverieHTTPRequestHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                # Keep resident daemon stdout clean & silent during tests.
                return

            def _prepare_early_reject(self, max_drain_bytes: int = 65536) -> None:
                """Drain small unread request bodies before early error replies to avoid Winsock TCP RST and HTTP/1.1 framing desync."""
                self.close_connection = True
                cl_hdr = self.headers.get("Content-Length") if self.headers is not None else None
                if not cl_hdr:
                    return
                try:
                    length = int(cl_hdr)
                except ValueError:
                    return
                if 0 < length <= max_drain_bytes:
                    try:
                        self.rfile.read(length)
                    except OSError:
                        pass

            def _enforce_loopback(self) -> bool:
                client_ip = self.client_address[0] if self.client_address else ""
                if not is_loopback_client(client_ip, self.headers):
                    self._prepare_early_reject()
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {
                            "error": "forbidden_non_loopback",
                            "message": "Loopback access only.",
                        },
                    )
                    return False
                return True

            def _send_json(self, status_code: int, data: dict[str, Any]) -> None:
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                try:
                    self.send_response(int(status_code))
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Cache-Control", "no-store")
                    if getattr(self, "close_connection", False):
                        self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(raw)
                    self.wfile.flush()
                except OSError as exc:
                    if _is_client_disconnect_error(exc):
                        self.close_connection = True
                        return
                    raise

            def _send_html(self, status_code: int, html_bytes: bytes) -> None:
                try:
                    self.send_response(int(status_code))
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(html_bytes)
                    self.wfile.flush()
                except OSError as exc:
                    if _is_client_disconnect_error(exc):
                        self.close_connection = True
                        return
                    raise

            def _send_binary(
                self,
                status_code: int,
                data: bytes,
                content_type: str,
                cache_control: str = "private, max-age=300",
            ) -> None:
                try:
                    self.send_response(int(status_code))
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", cache_control)
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(data)
                    self.wfile.flush()
                except OSError as exc:
                    if _is_client_disconnect_error(exc):
                        self.close_connection = True
                        return
                    raise

            def _read_json_body(
                self,
                *,
                max_bytes: int = _MAX_REQUEST_BODY_BYTES,
                require_json_content_type: bool = False,
            ) -> dict[str, Any] | None:
                cl_hdr = self.headers.get("Content-Length")
                if not cl_hdr:
                    return {}
                try:
                    length = int(cl_hdr)
                except ValueError:
                    self._prepare_early_reject()
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "bad_request", "message": "Invalid Content-Length."},
                    )
                    return None
                if length < 0:
                    self._prepare_early_reject()
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "bad_request", "message": "Negative Content-Length."},
                    )
                    return None
                if length > max_bytes:
                    self._prepare_early_reject()
                    self._send_json(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                        {
                            "error": "payload_too_large",
                            "message": f"Request body exceeds {max_bytes} byte limit.",
                        },
                    )
                    return None
                ct_hdr = (self.headers.get("Content-Type") or "").strip().lower()
                if (require_json_content_type and "application/json" not in ct_hdr) or (
                    ct_hdr and "application/json" not in ct_hdr
                ):
                    self._prepare_early_reject()
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {
                            "error": "forbidden_content_type",
                            "message": "POST JSON endpoints require Content-Type: application/json.",
                        },
                    )
                    return None
                if length == 0:
                    return {}
                raw = self.rfile.read(length)
                try:
                    obj = json.loads(raw.decode("utf-8"))
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "bad_request", "message": f"Invalid JSON: {exc}"},
                    )
                    return None
                if not isinstance(obj, dict):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "bad_request", "message": "JSON body must be an object."},
                    )
                    return None
                return obj

            def do_GET(self) -> None:  # noqa: N802
                if not self._enforce_loopback():
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)

                try:
                    if path in ("/", "/hud", "/ui"):
                        if not _UI_HUD_PATH.is_file():
                            self._send_json(
                                HTTPStatus.INTERNAL_SERVER_ERROR,
                                {"error": "ui_missing", "message": "ui_hud.html not found."},
                            )
                            return
                        self._send_html(HTTPStatus.OK, _UI_HUD_PATH.read_bytes())
                        return

                    if path == "/avatar":
                        if not _UI_AVATAR_PATH.is_file():
                            self._send_json(
                                HTTPStatus.INTERNAL_SERVER_ERROR,
                                {"error": "ui_missing", "message": "ui_avatar.html not found."},
                            )
                            return
                        self._send_html(HTTPStatus.OK, _UI_AVATAR_PATH.read_bytes())
                        return

                    if path == "/v1/avatar/state":
                        self._send_json(HTTPStatus.OK, daemon.get_avatar_state())
                        return

                    if path == "/v1/avatar/catalog":
                        self._send_json(HTTPStatus.OK, daemon.get_avatar_catalog())
                        return

                    if path == "/v1/avatar/vrm_meta":
                        self._send_json(HTTPStatus.OK, daemon.avatar.get_vrm_meta())
                        return

                    if path == "/v1/avatar/vrm_model":
                        with daemon._asset_semaphore:
                            data, content_type = daemon.avatar.resolve_active_vrm_bytes()
                        self._send_binary(HTTPStatus.OK, data, content_type)
                        return

                    if path == "/v1/avatar/vrm_runtime.js":
                        if not _VRM_RUNTIME_JS_PATH.is_file():
                            self._send_json(
                                HTTPStatus.NOT_FOUND,
                                {"error": "vrm_runtime_missing", "message": "vrm_webgl_lite.js not found."},
                            )
                            return
                        self._send_binary(
                            HTTPStatus.OK,
                            _VRM_RUNTIME_JS_PATH.read_bytes(),
                            "application/javascript; charset=utf-8",
                        )
                        return

                    if path == "/v1/avatar/natupy_lite.js":
                        if not _NATUPY_LITE_JS_PATH.is_file():
                            self._send_json(
                                HTTPStatus.NOT_FOUND,
                                {"error": "natupy_lite_missing", "message": "natupy_lite.js not found."},
                            )
                            return
                        self._send_binary(
                            HTTPStatus.OK,
                            _NATUPY_LITE_JS_PATH.read_bytes(),
                            "application/javascript; charset=utf-8",
                        )
                        return

                    if path == "/v1/avatar/natupy_coeff":
                        raw_vols = query.get("volume") or []
                        raw_conds = query.get("condition") or []
                        vol = str(raw_vols[0]).strip() if len(raw_vols) == 1 else ""
                        cond = str(raw_conds[0]).strip() if len(raw_conds) == 1 else ""
                        if vol not in _NATUPY_VOLUMES or cond not in _NATUPY_CONDITIONS:
                            self._send_json(
                                HTTPStatus.BAD_REQUEST,
                                {
                                    "error": "invalid_natupy_coeff_params",
                                    "message": "Invalid volume or condition parameter.",
                                },
                            )
                            return
                        coeff_dir = (Path(daemon.config.runtime_dir) / "natupy_coeffs").resolve(strict=False)
                        target = (coeff_dir / f"{vol}_{cond}.json").resolve(strict=False)
                        if target.parent != coeff_dir or target.is_symlink() or not target.is_file():
                            self._send_json(
                                HTTPStatus.NOT_FOUND,
                                {
                                    "error": "natupy_coeff_not_found",
                                    "message": "Requested coefficient file is not installed.",
                                },
                            )
                            return
                        self._send_binary(
                            HTTPStatus.OK,
                            target.read_bytes(),
                            "application/json; charset=utf-8",
                        )
                        return

                    if path == "/v1/overlay/status":
                        self._send_json(HTTPStatus.OK, daemon.get_overlay_status())
                        return

                    if path == "/v1/mesh/status":
                        raw_ref = str((query.get("refresh") or ["1"])[0]).strip().lower()
                        do_refresh = raw_ref not in ("0", "false", "no")
                        self._send_json(
                            HTTPStatus.OK,
                            daemon.multi_pc_mesh.get_status(refresh=do_refresh),
                        )
                        return

                    if path == "/v1/mesh/config":
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "config": daemon.multi_pc_mesh_config.snapshot(include_secret=False),
                            },
                        )
                        return

                    if path.startswith("/v1/avatar/assets/"):
                        raw_segment = path[len("/v1/avatar/assets/") :]
                        if ".." in raw_segment or "%2e%2e" in raw_segment.lower():
                            raise AvatarAssetSecurityError("Path traversal rejected in asset URL.")
                        filename = urllib.parse.unquote(raw_segment)
                        with daemon._asset_semaphore:
                            data, content_type = daemon.avatar.resolve_asset_bytes(filename)
                        self._send_binary(HTTPStatus.OK, data, content_type)
                        return

                    if path == "/v1/senses/watched_logs":
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "watched_logs": daemon.log_watcher.list_watched_logs(),
                                "error_count": daemon._log_error_count,
                            },
                        )
                        return

                    if path in ("/health", "/v1/status"):
                        self._send_json(HTTPStatus.OK, daemon.get_status())
                        return

                    if path == "/v1/ui/prefs":
                        prefs = load_ui_prefs(daemon.config.runtime_dir)
                        self._send_json(HTTPStatus.OK, {"status": "ok", **prefs})
                        return

                    if path == "/v1/self_study/status":
                        self._send_json(HTTPStatus.OK, daemon.get_self_study_status())
                        return

                    if path == "/v1/self_study/config":
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "config": daemon.self_study_config.snapshot(),
                                "telemetry": daemon.telemetry.sample().to_dict(),
                            },
                        )
                        return

                    if path == "/v1/memory/preferences":
                        raw_cat = (query.get("category") or [None])[0]
                        cat = (
                            raw_cat.strip()
                            if isinstance(raw_cat, str) and raw_cat.strip()
                            else None
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "preferences": daemon.db.list_preferences(category=cat),
                            },
                        )
                        return

                    if path == "/v1/memory/taxonomy":
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "taxonomy": daemon.db.get_corpus_taxonomy_summary(),
                            },
                        )
                        return

                    if path == "/v1/memory/recall":
                        q_text = str((query.get("q") or query.get("query") or [""])[0])
                        genre_f = (query.get("genre") or [None])[0]
                        root_f = (query.get("root_slug") or [None])[0]
                        try:
                            lim = int((query.get("limit") or ["4"])[0])
                        except ValueError:
                            lim = 4
                        ui_lang = str(load_ui_prefs(daemon.config.runtime_dir).get("lang") or "ja")
                        res = daemon.corpus_recall.recall(
                            q_text,
                            active_project=daemon.active_project,
                            recent_project_tags=daemon.db.list_recent_active_project_tags(hours=24.0, limit=8),
                            recent_chat_turns=daemon.db.get_recent_chat_turns_within(within_sec=1800.0, limit=8),
                            genre=genre_f,
                            root_slug=root_f,
                            limit=lim,
                            lang=ui_lang,
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/memory/daily_digest":
                        raw_h = (query.get("hours") or ["24"])[0]
                        try:
                            h_val = float(raw_h)
                        except (TypeError, ValueError):
                            h_val = 24.0
                        if not math.isfinite(h_val) or h_val <= 0.0:
                            h_val = 24.0
                        pc_f = (query.get("pc_target") or [None])[0]
                        lang_f = (query.get("lang") or [None])[0]
                        eff_lang = (
                            str(lang_f).strip()
                            if isinstance(lang_f, str) and lang_f.strip()
                            else str(load_ui_prefs(daemon.config.runtime_dir).get("lang") or "ja")
                        )
                        res = daemon.daily_digest.build_daily_digest(
                            hours=h_val,
                            pc_target=pc_f if isinstance(pc_f, str) and pc_f.strip() else None,
                            lang=eff_lang,
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/briefing/morning":
                        lang_b = (query.get("lang") or [None])[0]
                        kind_b = str((query.get("kind") or ["morning"])[0] or "morning").strip()
                        eff_lang_b = (
                            str(lang_b).strip()
                            if isinstance(lang_b, str) and lang_b.strip()
                            else str(load_ui_prefs(daemon.config.runtime_dir).get("lang") or "ja")
                        )
                        res_b = daemon.morning_briefing.build_briefing(kind=kind_b, lang=eff_lang_b)
                        self._send_json(HTTPStatus.OK, res_b)
                        return

                    if path == "/v1/murmurs/recent":
                        try:
                            lim = int((query.get("limit") or ["20"])[0])
                        except ValueError:
                            lim = 20
                        kind_f = (query.get("kind") or [None])[0]
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "murmurs": daemon.murmur_engine.recent_murmurs(
                                    limit=lim,
                                    kind=kind_f if isinstance(kind_f, str) and kind_f.strip() else None,
                                ),
                            },
                        )
                        return

                    if path == "/v1/policy":
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "policy": daemon.policy.snapshot(),
                                "active_unlocks": daemon.privacy.active_unlocks(),
                            },
                        )
                        return

                    if path == "/v1/events/stream":
                        self._handle_sse_stream(query)
                        return

                    if path == "/v1/sensory/glossary":
                        scope = (query.get("scope") or [None])[0]
                        self._send_json(HTTPStatus.OK, daemon.glossary.list_terms(scope=scope))
                        return

                    if path == "/v1/proposals":
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "proposals": daemon.presence.list_pending(),
                            },
                        )
                        return

                    if path == "/v1/jobs":
                        try:
                            limit = int((query.get("limit") or ["20"])[0])
                        except ValueError:
                            limit = 20
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "jobs": daemon.dual_brain.list_jobs(limit=limit),
                                "active_count": len(daemon.dual_brain.registry.active_jobs()),
                                "pending_callbacks": daemon.dual_brain.callback_gate.pending_count(),
                            },
                        )
                        return

                    if path == "/v1/actions":
                        try:
                            limit = int((query.get("limit") or ["50"])[0])
                        except ValueError:
                            limit = 50
                        include_raw = str((query.get("include_tokens") or ["0"])[0]).strip().lower()
                        include_tokens = include_raw in ("1", "true", "yes")
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "actions": daemon.action_runner.list_actions(
                                    limit=limit,
                                    include_pending_tokens=bool(include_tokens),
                                ),
                            },
                        )
                        return

                    if path == "/v1/avatar/embodied_state":
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "embodied_state": daemon.embodied_state.get_state(),
                            },
                        )
                        return

                    if path == "/v1/commitments":
                        st_q = str((query.get("status") or ["open"])[0]).strip().lower()
                        try:
                            lim_q = int((query.get("limit") or ["30"])[0])
                        except ValueError:
                            lim_q = 30
                        items = daemon.commitments.list(status=st_q, limit=lim_q)
                        open_cnt = len(items) if st_q == "open" else len(daemon.commitments.list(status="open", limit=200))
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "commitments": items,
                                "open_count": open_cnt,
                            },
                        )
                        return

                    if path == "/v1/diagnostics/stuck":
                        watched = daemon.log_watcher.list_watched_logs()
                        res_list = daemon.db.list_error_resolutions(limit=50)
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "last_error_context": daemon.working_memory.get_last_error(),
                                "last_report": daemon.stuck_assist.get_last_report(),
                                "watched_logs": watched,
                                "watched_logs_count": len(watched),
                                "resolutions_count": len(res_list),
                                "log_error_count": daemon._log_error_count,
                            },
                        )
                        return

                    if path == "/v1/diagnostics/resolutions":
                        try:
                            lim_r = int((query.get("limit") or ["30"])[0])
                        except ValueError:
                            lim_r = 30
                        items = daemon.db.list_error_resolutions(limit=lim_r)
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "resolutions": items,
                                "count": len(items),
                            },
                        )
                        return

                    if path == "/v1/memory/working_context":
                        snap_wm = daemon.working_memory.snapshot()
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                **snap_wm,
                            },
                        )
                        return

                    if path == "/v1/mods/managed":
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "managed_mods": daemon.governor.list_managed_mods(),
                                "trash_mods": daemon.governor.list_trash_mods(),
                                "telemetry": daemon.telemetry.sample().to_dict(),
                                "audit_logs": daemon.db.get_mod_audit_logs(limit=30),
                            },
                        )
                        return

                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "not_found", "path": path},
                    )
                except AvatarAssetSecurityError as exc:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "avatar_asset_security_violation", "message": scrub_text_and_home(str(exc))},
                    )
                except FileNotFoundError as exc:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "not_found", "message": scrub_text_and_home(str(exc))},
                    )
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {
                            "error": "internal_server_error",
                            "message": scrub_text_and_home(f"{type(exc).__name__}: {exc}"),
                        },
                    )

            def _handle_sse_stream(self, query: dict[str, list[str]]) -> None:
                try:
                    replay = int((query.get("replay") or ["0"])[0])
                except ValueError:
                    replay = 0
                try:
                    max_events = int((query.get("max_events") or ["0"])[0])
                except ValueError:
                    max_events = 0
                try:
                    timeout_sec = float((query.get("timeout_sec") or ["0"])[0])
                except ValueError:
                    timeout_sec = 0.0

                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()

                sub_q = daemon.event_bus.subscribe(replay=max(0, replay))
                sent = 0
                started = time.monotonic()
                last_heartbeat = started
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()

                    while not daemon._stop_event.is_set():
                        if timeout_sec > 0 and (time.monotonic() - started) >= timeout_sec:
                            break
                        try:
                            evt = sub_q.get(timeout=0.35)
                        except queue.Empty:
                            now = time.monotonic()
                            if (now - last_heartbeat) >= 10.0:
                                self.wfile.write(b": heartbeat\n\n")
                                self.wfile.flush()
                                last_heartbeat = now
                            continue

                        if evt is None:
                            break

                        evt_id = str(evt.get("event_id") or "").replace("\r", "").replace("\n", "")
                        evt_name = (
                            str(evt.get("event_type") or evt.get("type") or "message")
                            .replace("\r", "")
                            .replace("\n", "")
                        )
                        payload_json = json.dumps(evt, ensure_ascii=False)
                        frame = f"id: {evt_id}\nevent: {evt_name}\ndata: {payload_json}\n\n"
                        self.wfile.write(frame.encode("utf-8"))
                        self.wfile.flush()
                        sent += 1
                        last_heartbeat = time.monotonic()
                        if max_events > 0 and sent >= max_events:
                            break
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    daemon.event_bus.unsubscribe(sub_q)
                    self.close_connection = True

            def _handle_satellite_heartbeat(self) -> None:
                """Strict Bearer-authenticated LAN/Loopback-only satellite heartbeat handler."""
                client_ip = self.client_address[0] if self.client_address else ""
                if not is_allowed_satellite_peer(client_ip, self.headers):
                    self._prepare_early_reject()
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "forbidden_satellite_auth", "message": "Forbidden."},
                    )
                    return
                allow_sat, expected = daemon.multi_pc_mesh_config.get_satellite_auth_state()
                auth_hdr = (self.headers.get("Authorization") or "").strip()
                provided = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
                # Compare fixed-length SHA-256 digests in constant time to prevent token length oracle
                tok_ok = (
                    allow_sat
                    and len(expected) >= _MIN_SATELLITE_TOKEN_LEN
                    and bool(provided)
                    and hmac.compare_digest(
                        hashlib.sha256(provided.encode("utf-8")).digest(),
                        hashlib.sha256(expected.encode("utf-8")).digest(),
                    )
                )
                if not tok_ok:
                    self._prepare_early_reject()
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "forbidden_satellite_auth", "message": "Forbidden."},
                    )
                    return
                body = self._read_json_body(
                    max_bytes=_MAX_SATELLITE_BODY_BYTES,
                    require_json_content_type=True,
                )
                if body is None:
                    return
                try:
                    res = daemon.multi_pc_mesh.ingest_satellite_heartbeat(body)
                    daemon.event_bus.publish(
                        "mesh_updated",
                        {"source": "satellite", "node_id": res.get("node_id")},
                    )
                    self._send_json(HTTPStatus.OK, res)
                except ValueError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "bad_request", "message": scrub_text_and_home(str(exc))},
                    )

            def do_POST(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                if path == "/v1/mesh/satellite_heartbeat":
                    self._handle_satellite_heartbeat()
                    return
                if not self._enforce_loopback():
                    return
                body = self._read_json_body()
                if body is None:
                    return

                try:
                    if path == "/v1/ui/prefs":
                        saved = save_ui_prefs(daemon.config.runtime_dir, body)
                        daemon.event_bus.publish("ui_prefs_updated", dict(saved))
                        self._send_json(HTTPStatus.OK, {"status": "ok", **saved})
                        return

                    if path == "/v1/policy":
                        patch = dict(body)
                        persist = bool(patch.pop("persist", True))
                        updated = daemon.policy.update(patch, persist=persist)
                        daemon.event_bus.publish("policy_change", {"policy": updated})
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "policy": updated,
                                "active_unlocks": daemon.privacy.active_unlocks(),
                            },
                        )
                        return

                    if path == "/v1/policy/privacy_unlock":
                        if body.get("action") == "revoke" or body.get("revoke") is True:
                            res = daemon.privacy.revoke_unlock(body.get("scope"))
                        else:
                            res = daemon.privacy.grant_temporary_unlock(
                                scope=str(body.get("scope") or "password_managers"),
                                ttl_sec=float(body.get("ttl_sec", 120.0)),
                                reason=str(body.get("reason") or ""),
                            )
                        unlocks = daemon.privacy.active_unlocks()
                        daemon.event_bus.publish(
                            "privacy_unlock_change",
                            {"result": res, "active_unlocks": unlocks},
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {"status": "ok", "result": res, "active_unlocks": unlocks},
                        )
                        return

                    if path == "/v1/chat":
                        res = daemon.handle_chat(body)
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/sensory/screen_ask":
                        res = daemon.handle_screen_ask(body)
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/sensory/ambient_tick":
                        res = daemon.screen_bridge.run_ambient_screen_digest_tick(
                            force=bool(body.get("force", True)),
                            image_bmp_base64=body.get("image_bmp_base64"),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/sensory/glossary/upsert":
                        source_term = str(body.get("source_term") or "").strip()
                        target_term = str(body.get("target_term") or "").strip()
                        if not source_term or not target_term:
                            raise ValueError("Both 'source_term' and 'target_term' are required.")
                        res = daemon.glossary.upsert_term(
                            source_term=source_term,
                            target_term=target_term,
                            scope=str(body.get("scope") or "global"),
                            direction=str(body.get("direction") or "both"),
                            priority=int(body.get("priority", 100)),
                            force_user_override=bool(body.get("force_user_override", False)),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/sensory/glossary/export_aimod":
                        scope = str(body.get("scope") or "global")
                        res = daemon.glossary.export_scope_to_aimod(
                            scope=scope,
                            mount=bool(body.get("mount", False)),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/sensory/voice_step":
                        res = daemon.voice_relay.voice_step(
                            session_id=str(body.get("session_id") or "voice_default"),
                            override_stt_text=body.get("override_stt_text"),
                            audio_wav_base64=body.get("audio_wav_base64"),
                            mode=str(body.get("mode") or "session"),
                            source_lang=str(body.get("source_lang") or "auto"),
                            target_lang=str(body.get("target_lang") or "ja"),
                            style_mode=str(body.get("style_mode") or "literal_clean"),
                            is_utterance_end=bool(body.get("is_utterance_end", True)),
                            reset=bool(body.get("reset", False)),
                            scopes=body.get("scopes"),
                            speak_tts=bool(body.get("speak_tts", True)),
                            play_audio=bool(body.get("play_audio", False)),
                            emit_hud=bool(body.get("emit_hud", True)),
                            speaker_label=str(body.get("speaker_label") or ""),
                            emotion_hint=str(body.get("emotion_hint") or ""),
                            focus_state=str(body.get("focus_state") or daemon.fsm.current_state),
                            explicit_session=bool(body.get("explicit_session", True)),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/sensory/speak":
                        text = str(body.get("text") or "").strip()
                        if not text:
                            raise ValueError("Missing required field 'text'.")
                        extra = {
                            k: v
                            for k, v in body.items()
                            if k
                            not in {
                                "text",
                                "lang",
                                "play_audio",
                                "emit_hud",
                                "focus_state",
                                "proactive",
                            }
                        }
                        res = daemon.voice_relay.speak(
                            text=text,
                            lang=str(body.get("lang") or "auto"),
                            play_audio=bool(body.get("play_audio", False)),
                            emit_hud=bool(body.get("emit_hud", True)),
                            focus_state=str(body.get("focus_state") or daemon.fsm.current_state),
                            proactive=bool(body.get("proactive", False)),
                            **extra,
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path in ("/v1/sensory/stop_tts", "/v1/voice/stop"):
                        res = daemon.stop_voice_speech(
                            muted=body.get("muted"),
                            app_exe=body.get("app_exe"),
                            focus_state=body.get("focus_state"),
                            record_barge_in=bool(body.get("record_barge_in", True)),
                            reason=str(body.get("reason") or "user_stop"),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/sensory/capture/start":
                        res = daemon.voice_relay.capture_start(**body)
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/sensory/capture/stop":
                        res = daemon.voice_relay.capture_stop()
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/proposals/respond" or (
                        path.startswith("/v1/proposals/") and path.endswith("/respond")
                    ):
                        proposal_id = str(body.get("proposal_id") or "")
                        if not proposal_id and path != "/v1/proposals/respond":
                            parts = path.strip("/").split("/")
                            if len(parts) == 4:
                                proposal_id = parts[2]
                        action = str(body.get("action") or "dismiss")
                        if not proposal_id:
                            raise ValueError("Missing 'proposal_id'.")
                        res = daemon.presence.respond_proposal(proposal_id, action)
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/sleep/trigger":
                        sleep_res = daemon.sleep.run_sleep_cycle(
                            project_filter=body.get("project"),
                            glossary_curator=daemon.glossary,
                        )
                        gov_res = daemon.governor.evaluate_storage_and_govern(
                            daemon.telemetry.sample()
                        )
                        if sleep_res.get("status") == "frozen_disk_floor":
                            self._send_json(
                                HTTPStatus.OK,
                                {
                                    "status": "frozen_disk_floor",
                                    "storage_freeze_active": True,
                                    "sleep": sleep_res,
                                    "governance": gov_res,
                                },
                            )
                            return
                        daemon.event_bus.publish(
                            "sleep_consolidated",
                            {
                                "sleep": sleep_res,
                                "governance": gov_res,
                                "emotion": "sleepy",
                                "speech_text": "記憶と用語集を整理して .aimod に結晶化しておいたよ。",
                            },
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {"status": "ok", "sleep": sleep_res, "governance": gov_res},
                        )
                        return

                    if path == "/v1/self_study/config":
                        updated = daemon.self_study_config.update(body, persist=True)
                        daemon._sync_telemetry_from_self_study()
                        tele = daemon.telemetry.sample().to_dict()
                        daemon.event_bus.publish(
                            "self_study_updated",
                            {"action": "config", "config": updated, "telemetry": tele},
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {"status": "ok", "config": updated, "telemetry": tele},
                        )
                        return

                    if path == "/v1/mesh/config":
                        updated = daemon.multi_pc_mesh_config.update(body, persist=True)
                        daemon.event_bus.publish("mesh_updated", {"action": "config", "config": updated})
                        self._send_json(HTTPStatus.OK, {"status": "ok", "config": updated})
                        return

                    if path == "/v1/self_study/ssh_test":
                        res = daemon.ssh_learner.test_connection(
                            ssh_target=str(body.get("ssh_target") or ""),
                            remote_path=str(body.get("remote_path") or ""),
                            port=body.get("port", 22),
                            remote_os=str(body.get("remote_os") or "auto"),
                            alias=str(body.get("alias") or "ssh_probe"),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/self_study/scan_once":
                        has_local = bool(daemon.self_study_config.study_roots)
                        has_ssh = bool(daemon.self_study_config.remote_ssh_roots)
                        scan_res = daemon.rom_learner.scan_once() if (has_local or not has_ssh) else None
                        if scan_res is not None and scan_res.get("status") == "frozen_disk_floor":
                            tele = daemon.telemetry.sample().to_dict()
                            self._send_json(
                                HTTPStatus.OK,
                                {
                                    "status": "frozen_disk_floor",
                                    "storage_freeze_active": True,
                                    "scan": scan_res,
                                    "ssh_scan": None,
                                    "profile": None,
                                    "telemetry": tele,
                                },
                            )
                            return

                        ssh_scan_res: dict[str, Any] | None = None
                        if has_ssh:
                            if (
                                daemon.multi_pc_mesh_config.enabled
                                and daemon.multi_pc_mesh_config.pc_monitor_url
                                and not daemon.telemetry.sample().storage_freeze_active
                            ):
                                daemon.multi_pc_mesh.poll_once(force=True)
                            ssh_scan_res = daemon.ssh_learner.scan_once(
                                force=bool(body.get("force", False)),
                                alias=body.get("alias"),
                            )
                            if ssh_scan_res.get("status") == "frozen_disk_floor":
                                tele = daemon.telemetry.sample().to_dict()
                                self._send_json(
                                    HTTPStatus.OK,
                                    {
                                        "status": "frozen_disk_floor",
                                        "storage_freeze_active": True,
                                        "scan": scan_res or ssh_scan_res,
                                        "ssh_scan": ssh_scan_res,
                                        "profile": None,
                                        "telemetry": tele,
                                    },
                                )
                                return

                        eff_scan = scan_res if scan_res is not None else (ssh_scan_res or {"status": "ok"})
                        prof_res = daemon.preference_profiler.refresh_profile(
                            crystallize_mod=bool(body.get("crystallize_preferences", False))
                        )
                        study_murmurs = daemon._emit_study_murmurs(
                            scan_res,
                            ssh_scan_res,
                            emit_murmur=bool(body.get("emit_murmur", False)),
                        )
                        tele = daemon.telemetry.sample().to_dict()
                        daemon.event_bus.publish(
                            "self_study_updated",
                            {
                                "action": "scan_once",
                                "scan": eff_scan,
                                "ssh_scan": ssh_scan_res,
                                "profile": prof_res,
                                "telemetry": tele,
                            },
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": eff_scan.get("status", "ok"),
                                "storage_freeze_active": False,
                                "scan": eff_scan,
                                "ssh_scan": ssh_scan_res,
                                "profile": prof_res,
                                "murmurs": study_murmurs,
                                "telemetry": tele,
                            },
                        )
                        return

                    if path == "/v1/murmurs/feedback":
                        verdict = str(body.get("verdict") or "confirm").strip().lower()
                        res = daemon.murmur_engine.record_feedback(
                            murmur_id=body.get("murmur_id"),
                            verdict=verdict,
                            corrected_activity=str(body.get("corrected_activity") or ""),
                            corrected_genre=str(body.get("corrected_genre") or ""),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/murmurs/evaluate_once":
                        if bool(body.get("refresh_mesh", False)) and daemon.multi_pc_mesh_config.enabled:
                            daemon.multi_pc_mesh.poll_once(force=True)
                        use_cached = bool(body.get("use_cached", True))
                        snap = (
                            daemon.probe.get_cached_window_snapshot()
                            if use_cached
                            else daemon.probe.sample(observation_mode=daemon.policy.observation_mode)
                        )
                        obs = daemon.murmur_engine.evaluate_activity_transition(
                            probe_snapshot=snap,
                            active_project=body.get("active_project", daemon.active_project),
                            focus_state=str(body.get("focus_state") or daemon.fsm.current_state),
                            force=bool(body.get("force", True)),
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "emitted": obs is not None,
                                "murmur": obs,
                            },
                        )
                        return

                    if path == "/v1/self_study/forget_root":
                        target = str(
                            body.get("root") or body.get("root_slug") or body.get("path") or ""
                        ).strip()
                        if not target:
                            raise ValueError("Provide 'root', 'root_slug', or 'path'.")
                        remove_cfg = bool(body.get("remove_config", True))
                        res = daemon.preference_profiler.forget_study_root(
                            target,
                            daemon.self_study_config,
                            remove_config=remove_cfg,
                        )
                        updated_cfg = daemon.self_study_config.snapshot()
                        daemon.event_bus.publish(
                            "self_study_updated",
                            {"action": "forget_root", "result": res, "config": updated_cfg},
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {**res, "config": updated_cfg},
                        )
                        return

                    if path == "/v1/memory/daily_digest":
                        res = daemon.handle_daily_digest(body, record_turn=False)
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/memory/forget_activity":
                        raw_h = body.get("hours", 24.0)
                        if body.get("all") is True or raw_h is None:
                            h_val: float | None = None
                        else:
                            if isinstance(raw_h, bool) or not isinstance(raw_h, (int, float)):
                                raise ValueError("'hours' must be a positive number or null.")
                            h_val = float(raw_h)
                            if not math.isfinite(h_val) or h_val <= 0.0:
                                raise ValueError("'hours' must be a positive number or null.")
                        raw_pc = body.get("pc_target")
                        pc_t = str(raw_pc).strip().lower() if isinstance(raw_pc, str) and raw_pc.strip() else None
                        inc_chat = bool(body.get("include_chat_turns", False))
                        del_res = daemon.db.delete_activity_window(
                            hours=h_val,
                            pc_target=pc_t,
                            include_chat_turns=inc_chat,
                        )
                        daemon.event_bus.publish(
                            "self_study_updated",
                            {"action": "forget_activity", "result": del_res},
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "hours": h_val,
                                "pc_target": pc_t,
                                "include_chat_turns": inc_chat,
                                **del_res,
                            },
                        )
                        return

                    if path == "/v1/memory/preferences/forget":
                        if body.get("clear_all") is True:
                            res = daemon.preference_profiler.forget_all_preferences(
                                keep_pinned=bool(body.get("keep_pinned", False))
                            )
                        else:
                            pref_key = str(body.get("pref_key") or "").strip()
                            if not pref_key:
                                raise ValueError(
                                    "Missing required field 'pref_key' (or set 'clear_all': true)."
                                )
                            res = daemon.preference_profiler.forget_preference(pref_key)
                        daemon.event_bus.publish(
                            "self_study_updated",
                            {"action": "forget_preference", "result": res},
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/memory/preferences/upsert":
                        pref_key = str(body.get("pref_key") or "").strip()
                        pref_value_raw = body.get("pref_value")
                        if (
                            not pref_key
                            or pref_value_raw is None
                            or not str(pref_value_raw).strip()
                        ):
                            raise ValueError("Both 'pref_key' and 'pref_value' are required.")
                        if len(pref_key) > 96 or any(
                            ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-"
                            for ch in pref_key
                        ):
                            raise ValueError(
                                "Invalid 'pref_key'; expected 1-96 ASCII alphanumeric/._- characters."
                            )
                        category = str(body.get("category") or "workflow").strip() or "workflow"
                        if category not in ("workflow", "schedule", "topic", "interaction"):
                            raise ValueError(
                                f"Invalid category {category!r}; expected one of workflow/schedule/topic/interaction."
                            )
                        display_label_raw = body.get("display_label")
                        display_label = (
                            str(display_label_raw).strip()
                            if display_label_raw is not None and str(display_label_raw).strip()
                            else pref_key
                        )[:128]
                        pref_value_clean = str(pref_value_raw).strip()[:512]
                        raw_conf = body.get("confidence", 0.9)
                        if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
                            raise ValueError("'confidence' must be a finite number.")
                        confidence = float(raw_conf)
                        if not math.isfinite(confidence):
                            raise ValueError("'confidence' must be a finite number.")
                        pinned = bool(body.get("pinned", True))
                        rec = daemon.db.upsert_preference(
                            pref_key=pref_key,
                            category=category,
                            display_label=scrub_text_and_home(display_label),
                            pref_value=scrub_text_and_home(pref_value_clean),
                            confidence=confidence,
                            pinned=pinned,
                            force_override_pinned=True,
                        )
                        daemon.event_bus.publish(
                            "self_study_updated",
                            {"action": "upsert_preference", "preference": rec},
                        )
                        self._send_json(HTTPStatus.OK, {"status": "ok", "preference": rec})
                        return

                    if path == "/v1/sensory/speak_stream":
                        prompt = body.get("prompt")
                        messages = body.get("messages")
                        if (prompt is None or not str(prompt).strip()) and not (
                            isinstance(messages, list) and len(messages) > 0
                        ):
                            raise ValueError("Missing required field 'prompt' or 'messages'.")
                        priority = str(body.get("priority") or "p0").strip().lower()
                        if priority not in ("p0", "p1", "p2"):
                            raise ValueError(
                                f"Invalid priority {priority!r}; expected one of ('p0', 'p1', 'p2')."
                            )
                        res = daemon.voice_relay.speak_stream(
                            prompt=str(prompt) if prompt is not None else None,
                            messages=messages if isinstance(messages, list) else None,
                            system_prompt=body.get("system_prompt"),
                            persona_id=str(body.get("persona_id") or ""),
                            max_new_tokens=int(body.get("max_new_tokens", 160)),
                            temperature=float(body.get("temperature", 0.0)),
                            priority=priority,
                            lang=str(body.get("lang") or "auto"),
                            voice_hint=str(body.get("voice_hint") or ""),
                            rate=int(body.get("rate", 0)),
                            play_audio=bool(body.get("play_audio", False)),
                            emit_hud=bool(body.get("emit_hud", True)),
                            speaker_label=str(body.get("speaker_label") or ""),
                            emotion_hint=body.get("emotion_hint"),
                            gaze_target_xy=body.get("gaze_target_xy"),
                            region_tag=str(body.get("region_tag") or "bottom-center"),
                            ttl_ms=int(body.get("ttl_ms", 8000)),
                            focus_state=str(body.get("focus_state") or daemon.fsm.current_state),
                            proactive=bool(body.get("proactive", False)),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/jobs/enqueue":
                        query_text = str(body.get("query") or "").strip()
                        if not query_text:
                            raise ValueError("Missing required field 'query'.")
                        res = daemon.dual_brain.enqueue_job(
                            query=query_text,
                            job_kind=str(body.get("job_kind") or "deep_research"),
                            active_project=body.get("active_project", daemon.active_project),
                            focus_state=str(body.get("focus_state") or daemon.fsm.current_state),
                            worker_tier=body.get("worker_tier"),
                            simulate_work_delay_sec=float(body.get("simulate_work_delay_sec") or 0.0),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/jobs/cancel":
                        job_id = str(body.get("job_id") or "").strip()
                        if not job_id:
                            raise ValueError("Missing required field 'job_id'.")
                        res = daemon.dual_brain.cancel_job(job_id)
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/jobs/poll_callbacks":
                        delivered = daemon.dual_brain.poll_callbacks(
                            focus_state=str(body.get("focus_state") or daemon.fsm.current_state),
                            vad_active=bool(body.get("vad_active", False)),
                            play_audio=body.get("play_audio"),
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "delivered": delivered,
                                "pending_callbacks": daemon.dual_brain.callback_gate.pending_count(),
                            },
                        )
                        return

                    if path == "/v1/actions/propose":
                        res = daemon.action_runner.propose_action(
                            action_kind=str(body.get("action_kind") or ""),
                            params=body.get("params"),
                            target_summary=str(body.get("target_summary") or ""),
                            ttl_sec=body.get("ttl_sec", 600.0),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/actions/approve":
                        action_id = str(body.get("action_id") or "").strip()
                        approval_token = body.get("approval_token")
                        if not action_id or not isinstance(approval_token, str) or not approval_token:
                            raise ValueError("Both 'action_id' and 'approval_token' are required.")
                        res = daemon.action_runner.approve_action(
                            action_id=action_id,
                            approval_token=approval_token,
                            params=body.get("params"),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/actions/rollback":
                        action_id = str(body.get("action_id") or "").strip()
                        if not action_id:
                            raise ValueError("Missing required field 'action_id'.")
                        res = daemon.action_runner.rollback_action(action_id)
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/mods/managed/plan_cleanup":
                        plan = daemon.governor.plan_storage_cleanup(
                            telemetry=daemon.telemetry.sample(),
                            max_managed_mods=int(
                                body.get("max_managed_mods", daemon.config.max_managed_mods)
                            ),
                            max_generations_per_topic=int(
                                body.get(
                                    "max_generations_per_topic",
                                    daemon.config.max_generations_per_topic,
                                )
                            ),
                            vault_budget_mb=float(
                                body.get("vault_budget_mb", daemon.config.managed_vault_budget_mb)
                            ),
                        )
                        if body.get("propose_action", True) and (
                            plan["candidates"] or plan["compaction_groups"]
                        ):
                            proposed = daemon.action_runner.propose_action(
                                action_kind="compact_managed_mods",
                                params=plan["recommended_action_params"],
                                target_summary=(
                                    f"管理 Mod クリーンアップ: 退避候補 {len(plan['candidates'])} 件 / "
                                    f"圧縮グループ {len(plan['compaction_groups'])} 件"
                                ),
                            )
                            plan["proposed_action"] = proposed
                        self._send_json(HTTPStatus.OK, plan)
                        return

                    if path == "/v1/mods/managed/trash":
                        target = body.get("mod_id") or body.get("path")
                        if not target:
                            raise ValueError("Provide 'mod_id' or 'path'.")
                        res = daemon.governor.safe_trash_mod(
                            target,
                            reason=str(body.get("reason") or "manual_trash"),
                            target_mod_id=body.get("target_mod_id"),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/mods/managed/restore":
                        entry = str(body.get("trash_entry") or body.get("trash_entry_name") or "").strip()
                        if not entry:
                            raise ValueError("Provide 'trash_entry'.")
                        res = daemon.governor.restore_from_trash(entry)
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/avatar/config":
                        daemon.avatar.update_config(body)
                        state = daemon.get_avatar_state()
                        catalog = daemon.get_avatar_catalog()
                        daemon._broadcast_avatar_updated(state, catalog)
                        self._send_json(HTTPStatus.OK, state)
                        return

                    if path == "/v1/avatar/select":
                        patch = {k: v for k, v in body.items() if k != "persist"}
                        res = daemon.avatar.select_avatar(
                            patch,
                            persist=bool(body.get("persist", True)),
                            focus_state=daemon.fsm.current_state,
                            engram_status=daemon._last_engram_status,
                        )
                        state = daemon.get_avatar_state()
                        catalog = res.get("catalog") or daemon.get_avatar_catalog()
                        daemon._broadcast_avatar_updated(state, catalog)
                        self._send_json(
                            HTTPStatus.OK,
                            {"status": "ok", "state": state, "catalog": catalog},
                        )
                        return

                    if path == "/v1/avatar/register_source":
                        raw_src = str(body.get("path") or "").strip()
                        if not raw_src:
                            raise ValueError("Missing required field 'path'.")
                        res = daemon.avatar.register_source(
                            raw_src,
                            label=str(body.get("label") or ""),
                            profile_id=str(body.get("profile_id") or ""),
                            activate=bool(body.get("activate", True)),
                        )
                        state = daemon.get_avatar_state()
                        catalog = res.get("catalog") or daemon.get_avatar_catalog()
                        daemon._broadcast_avatar_updated(state, catalog)
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "profile": res.get("profile"),
                                "catalog": catalog,
                                "state": state,
                            },
                        )
                        return

                    if path == "/v1/avatar/unregister_profile":
                        pid = str(body.get("profile_id") or "").strip()
                        if not pid:
                            raise ValueError("Missing required field 'profile_id'.")
                        res = daemon.avatar.unregister_profile(pid)
                        state = daemon.get_avatar_state()
                        catalog = res.get("catalog") or daemon.get_avatar_catalog()
                        daemon._broadcast_avatar_updated(state, catalog)
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "removed": res.get("removed"),
                                "catalog": catalog,
                                "state": state,
                            },
                        )
                        return

                    if path == "/v1/overlay/config":
                        self._send_json(HTTPStatus.OK, daemon.update_overlay_config(body))
                        return

                    if path == "/v1/overlay/action":
                        act = str(body.get("action") or "").strip()
                        spawn_proc = bool(body.get("spawn_process", True))
                        self._send_json(
                            HTTPStatus.OK,
                            daemon.handle_overlay_action(act, spawn_process=spawn_proc),
                        )
                        return

                    if path == "/v1/avatar/demo_utterance":
                        res = daemon.emit_demo_utterance(
                            text=body.get("text"),
                            emotion=body.get("emotion"),
                            emotion_hint=body.get("emotion_hint"),
                            gaze_target_xy=body.get("gaze_target_xy"),
                            play_audio=False,
                            lang=str(body.get("lang") or "bilingual"),
                            utterance_id=body.get("utterance_id"),
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/research/query":
                        res = daemon.handle_research_query(body)
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/commitments":
                        title = str(body.get("title") or "").strip()
                        if not title:
                            raise ValueError("Missing required field 'title'.")
                        rec = daemon.commitments.create(
                            title=title,
                            detail=str(body.get("detail") or ""),
                            priority=str(body.get("priority") or "normal"),
                            due_at=body.get("due_at"),
                            remind_at=body.get("remind_at"),
                            trigger_mode=body.get("trigger_mode"),
                            project_tag=str(body.get("project_tag") or daemon.active_project or ""),
                            source=str(body.get("source") or "api"),
                        )
                        self._send_json(HTTPStatus.OK, {"status": "ok", "commitment": rec})
                        return

                    if path == "/v1/commitments/update":
                        cid = str(body.get("commitment_id") or "").strip()
                        act = str(body.get("action") or "").strip().lower()
                        if not cid or not act:
                            raise ValueError("Missing required field 'commitment_id' or 'action'.")
                        snooze_m = float(body.get("snooze_minutes") or 30.0)
                        res = daemon.commitments.update(cid, act, snooze_minutes=snooze_m)
                        if res.get("status") == "not_found":
                            self._send_json(HTTPStatus.NOT_FOUND, res)
                            return
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/v1/diagnostics/stuck/diagnose":
                        res_diag = daemon.handle_stuck_diagnose(body)
                        self._send_json(HTTPStatus.OK, res_diag)
                        return

                    if path == "/v1/diagnostics/resolutions":
                        action = str(body.get("action") or "upsert").strip().lower()
                        if action == "delete":
                            fp_del = str(body.get("fingerprint") or "").strip()
                            if not fp_del:
                                raise ValueError("Missing required field 'fingerprint'.")
                            deleted = daemon.db.delete_error_resolution(fp_del)
                            self._send_json(HTTPStatus.OK, {"status": "ok", "deleted": deleted, "fingerprint": fp_del})
                            return
                        note = str(body.get("resolution_note") or "").strip()
                        if not note:
                            raise ValueError("Missing required field 'resolution_note'.")
                        last_err = daemon.working_memory.get_last_error() or {}
                        fp_val = str(body.get("fingerprint") or last_err.get("fingerprint") or "").strip()
                        kind_val = str(body.get("error_kind") or last_err.get("error_kind") or "generic_error").strip()
                        sum_val = str(body.get("error_summary") or last_err.get("exception_line") or note).strip()
                        f_hint = str(body.get("file_hint") or last_err.get("file_hint") or "").strip()
                        learn_res = daemon.stuck_assist.learn_resolution(
                            fingerprint=fp_val,
                            error_kind=kind_val,
                            error_summary=sum_val,
                            resolution_note=note,
                            file_hint=f_hint,
                            project_tag=str(body.get("project_tag") or daemon.active_project or ""),
                            storage_frozen=daemon._is_storage_frozen(),
                        )
                        self._send_json(HTTPStatus.OK, {"status": "ok", **learn_res})
                        return

                    if path == "/v1/briefing/morning":
                        res_mb = daemon.handle_morning_briefing(body)
                        self._send_json(HTTPStatus.OK, res_mb)
                        return

                    if path == "/v1/briefing/focus":
                        res_df = daemon.handle_daily_focus(body)
                        self._send_json(HTTPStatus.OK, res_df)
                        return

                    if path == "/v1/assist/clipboard":
                        res_ca = daemon.handle_clipboard_assist(body)
                        self._send_json(HTTPStatus.OK, res_ca)
                        return

                    if path == "/v1/memory/working_context/clear":
                        slot_target = str(body.get("slot") or "all").strip()
                        clr = daemon.working_memory.clear(
                            slot_target,
                            storage_frozen=daemon._is_storage_frozen(),
                        )
                        daemon.event_bus.publish(
                            "working_context_updated",
                            {"action": "clear", "slot": slot_target, "snapshot": daemon.working_memory.snapshot()},
                        )
                        self._send_json(HTTPStatus.OK, {"status": "ok", **clr})
                        return

                    if path == "/v1/senses/watch_log":
                        action = str(body.get("action") or "register").strip().lower()
                        if action == "scan":
                            scan_res = daemon.scan_watched_logs_now()
                            self._send_json(
                                HTTPStatus.OK,
                                {
                                    "status": "ok",
                                    "watched_logs": daemon.log_watcher.list_watched_logs(),
                                    **scan_res,
                                },
                            )
                            return
                        raw_log_path = str(body.get("path") or "").strip()
                        if not raw_log_path:
                            raise ValueError("Missing required field 'path'.")
                        if action == "unregister":
                            removed = daemon.log_watcher.unregister_log(raw_log_path)
                            self._send_json(
                                HTTPStatus.OK,
                                {
                                    "status": "ok",
                                    "removed": removed,
                                    "watched_logs": daemon.log_watcher.list_watched_logs(),
                                },
                            )
                            return
                        entry = daemon.log_watcher.register_log(
                            raw_log_path,
                            start_at_end=bool(body.get("start_at_end", False)),
                        )
                        out: dict[str, Any] = {
                            "status": "ok",
                            "entry": entry,
                            "watched_logs": daemon.log_watcher.list_watched_logs(),
                        }
                        if bool(body.get("scan_now", False)):
                            out["scan"] = daemon.scan_watched_logs_now()
                        self._send_json(HTTPStatus.OK, out)
                        return

                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "not_found", "path": path},
                    )
                except (ActionSecurityViolationError, SSRFBlockedError) as exc:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "action_security_violation", "message": str(exc)},
                    )
                except AvatarAssetSecurityError as exc:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "avatar_asset_security_violation", "message": scrub_text_and_home(str(exc))},
                    )
                except LogWatcherSecurityError as exc:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "log_watcher_security_violation", "message": str(exc)},
                    )
                except ModGovernanceViolationError as exc:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "mod_governance_violation", "message": scrub_text_and_home(str(exc))},
                    )
                except KeyError as exc:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "not_found", "message": scrub_text_and_home(str(exc))},
                    )
                except (SelfStudyConfigError, MultiPcMeshConfigError, ValueError, FileNotFoundError) as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "bad_request", "message": scrub_text_and_home(str(exc))},
                    )
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {
                            "error": "internal_server_error",
                            "message": scrub_text_and_home(f"{type(exc).__name__}: {exc}"),
                        },
                    )

        return ReverieHTTPRequestHandler
