"""Local HTTP/SSE event bus daemon (127.0.0.1:18090) for reverie-core.

Provides mind-body decoupled REST + 50 Hz avatar/HUD SSE streaming, live policy
switching, verbal privacy delegation unlock, v0.5.0 sensory orchestration, sleep
consolidation, and sandboxed managed Mod governance using Python stdlib + psutil only.
"""

from __future__ import annotations

import ipaddress
import json
import math
import queue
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
from reverie.agency.dual_brain import (
    DualBrainCoordinator,
    classify_dual_brain_request,
    is_job_status_query,
)
from reverie.agency.focus_fsm import (
    IMMERSIVE_LOCK,
    MICRO_PAUSE,
    PRIVACY_SHIELD,
    UserFocusFSM,
)
from reverie.agency.proactive_gate import AdaptivePresenceEngine, ProposalCandidate
from reverie.avatar.avatar_service import AvatarAssetSecurityError, AvatarService
from reverie.config import FORBIDDEN_LOCAL_PORT, PolicyConfig, ReverieConfig
from reverie.memory.context_prewarmer import ContextPreWarmer
from reverie.memory.engram_client import EngramKernelClient
from reverie.memory.episodes_db import EpisodesDB
from reverie.memory.mod_governor import ModGovernanceViolationError, ModGovernor
from reverie.memory.sleep_consolidator import SleepConsolidator
from reverie.senses.log_watcher import BuildLogWatcher, LogWatcherSecurityError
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
_UI_HUD_PATH = Path(__file__).resolve().parent / "ui_hud.html"
_UI_AVATAR_PATH = Path(__file__).resolve().parent / "ui_avatar.html"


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
    """Strictly verify loopback socket peer, forwarding headers, Host, Origin, and Sec-Fetch-Site."""
    if not _is_loopback_address(client_ip):
        return False
    if headers is not None and hasattr(headers, "get"):
        xff = headers.get("X-Forwarded-For")
        if xff:
            for part in str(xff).split(","):
                if not _is_loopback_address(part):
                    return False
        forwarded = headers.get("Forwarded")
        if forwarded:
            for seg in str(forwarded).split(","):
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
        self.telemetry = SystemTelemetry(
            managed_mods_dir=config.managed_mods_dir,
            vault_budget_mb=config.managed_vault_budget_mb,
            disk_green_gb=config.disk_green_gb,
            disk_yellow_gb=config.disk_yellow_gb,
        )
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
        )
        self.glossary = GlossaryCurator(
            engram=self.engram,
            governor=self.governor,
            managed_mods_dir=config.managed_mods_dir,
            db=self.db,
        )
        self.event_bus = EventBus(history_limit=120)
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
        self._tray_supervisor: Any = None
        self._last_power_saver_active: bool | None = None
        self._last_engram_status: dict[str, Any] | None = None
        self._log_error_count: int = 0
        self._asset_semaphore = threading.BoundedSemaphore(4)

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

    def start(self) -> tuple[str, int]:
        """Start the HTTP/SSE server, optional upstream SSE relay, and optional sense loop."""
        with self._lock:
            if self._httpd is not None:
                return self._bound_host, self._bound_port
            if self.config.port == FORBIDDEN_LOCAL_PORT:
                raise ValueError(f"Port {FORBIDDEN_LOCAL_PORT} is forbidden for local bind.")

            self._stop_event.clear()
            handler_cls = self._build_handler_class()
            self._httpd = _ReverieThreadingHTTPServer(
                (self.config.host, self.config.port), handler_cls
            )
            host, port = self._httpd.server_address[:2]
            self._bound_host = str(host)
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

        # Incremental Build / Error Log Watcher integration
        log_scan = self.scan_watched_logs_now(
            app_exe=snap.foreground_exe or "unknown",
            focus_state=focus_state,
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
        }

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
        return state

    def scan_watched_logs_now(
        self,
        *,
        app_exe: str | None = None,
        focus_state: str | None = None,
    ) -> dict[str, Any]:
        """Scan watched build/test logs incrementally and propose Dual-Brain triage on errors."""
        errors = self.log_watcher.scan_incremental()
        if not errors:
            return {"errors": [], "proposed_actions": [], "proposal": None}

        self._log_error_count += len(errors)
        first = errors[0]
        eff_focus = focus_state or self.fsm.current_state
        eff_exe = app_exe or self.probe.get_cached_window_snapshot().foreground_exe or "build"
        snippet = scrub_sensitive_text(str(first.get("snippet") or ""))[:320]
        log_name = str(first.get("log_name") or "build.log")

        proposed_actions: list[dict[str, Any]] = []
        try:
            act = self.action_runner.propose_action(
                action_kind="enqueue_background_task",
                params={
                    "query": f"ビルド／テストログエラー ({log_name}, {first.get('pattern')}) の原因箇所を調査して対処案をまとめて: {snippet}",
                    "job_kind": "log_diagnosis",
                    "active_project": self.active_project,
                },
                target_summary=f"{log_name} のビルド／テストエラー原因を裏ワーカーで調査",
            )
            proposed_actions.append(act)
        except Exception:
            act = None

        emitted_proposal: dict[str, Any] | None = None
        cand = ProposalCandidate(
            proposal_id=f"logerr-{int(time.time() * 1000) % 1000000:06d}",
            category="subtle_stuck_advice",
            title=f"ビルドエラー検知 ({log_name})",
            speech_text="ログにビルド／テストエラーが出ているみたい。裏ワーカーで原因箇所を洗っておこうか？",
            emotion="curious",
            utility=0.90,
            confidence=0.90,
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
                    "gate_meta": meta,
                },
            )

        self.event_bus.publish(
            "build_log_error",
            {
                "error_count": self._log_error_count,
                "new_errors": len(errors),
                "log_name": log_name,
                "pattern": first.get("pattern"),
                "snippet": snippet,
                "emotion": "curious",
                "proposed_action_id": act.get("action_id") if isinstance(act, dict) else None,
            },
        )
        return {
            "errors": errors,
            "proposed_actions": proposed_actions,
            "proposal": emitted_proposal,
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
        engram_status = self.engram.status(timeout_sec=probe_timeout)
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
            "avatar": {
                "mode": avatar_state.get("mode"),
                "outfit": (avatar_state.get("config") or {}).get("outfit"),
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

    def handle_chat(self, body: dict[str, Any]) -> dict[str, Any]:
        """Smart chat dispatcher: verbal unlock -> glossary -> screen query -> partner chat."""
        text = str(body.get("text") or body.get("message") or "").strip()
        if not text:
            raise ValueError("Missing required field 'text'.")

        play_audio = bool(body.get("play_audio", False))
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
            self.event_bus.publish(
                "partner_reply",
                {
                    "speech_text": reply,
                    "emotion": "gentle",
                    "focus_state": focus_state,
                    "active_project": self.active_project,
                },
            )
            return {
                "status": "ok",
                "route": "privacy_unlock",
                "reply": reply,
                "emotion": "gentle",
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
            self.event_bus.publish(
                "partner_reply",
                {
                    "speech_text": reply,
                    "emotion": "proud",
                    "focus_state": focus_state,
                    "active_project": self.active_project,
                },
            )
            return {
                "status": "ok",
                "route": "glossary_upsert",
                "reply": reply,
                "emotion": "proud",
                "glossary_result": res,
            }

        # 3. Spatial screen query intent
        screen_intent = parse_screen_query_intent(text)
        if screen_intent.get("is_screen_query"):
            screen_kwargs: dict[str, Any] = {}
            if "stream_tts" in body and body.get("stream_tts") is not None:
                screen_kwargs["stream_tts"] = bool(body.get("stream_tts"))
            res = self.screen_bridge.ask_screen(
                question=text,
                window_query=str(body.get("window_query") or screen_intent.get("window_query") or "foreground"),
                region_hint=str(body.get("region_hint") or screen_intent.get("region_hint") or "auto"),
                speaker_hint=str(body.get("speaker_hint") or screen_intent.get("speaker_hint") or ""),
                target_lang=str(body.get("target_lang") or screen_intent.get("target_lang") or "ja"),
                style_mode=str(body.get("style_mode") or screen_intent.get("style_mode") or "persona_explain"),
                speak_tts=bool(body.get("speak_tts", screen_intent.get("speak_tts", False))),
                play_audio=play_audio,
                scopes=body.get("scopes"),
                image_bmp_base64=body.get("image_bmp_base64"),
                precheck_mode=body.get("precheck_mode"),
                **screen_kwargs,
            )
            reply = str(res.get("speech_text") or "")
            if res.get("status") == "blocked":
                reply = "今はプライバシー保護中の画面だから、読み取りを止めてあるよ。必要なら一時アンロックを指示してね。"
            return {
                "status": res.get("status", "ok"),
                "route": "screen_query",
                "reply": reply,
                "emotion": "curious" if res.get("status") == "ok" else "gentle",
                "screen_result": res,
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

        # 4. Progress-aware partner chat (optional stream_tts)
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
        job_snippet = self.dual_brain.build_context_snippet()
        status_query = is_job_status_query(text)
        context_line = f"Active project: {self.active_project or 'none'}, focus_state: {focus_state}, presence_mode: {self.policy.presence_mode}."
        system_content = (
            "あなたはユーザーの傍らに常駐する温かく簡潔な相棒パートナー AI（Reverie）です。"
            "日本語で自然に返答してください。" + context_line
        )
        if job_snippet:
            system_content += f"\n現在の裏ジョブ状況:\n{job_snippet}"
        messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": scrub_sensitive_text(text)},
        ]

        stream_tts = bool(body.get("stream_tts", False))
        speak_result: dict[str, Any] | None = None
        first_audio_ready_ms: Any = None
        reply = ""
        if stream_tts:
            raw_speak = self.voice_relay.speak_stream(
                messages=messages,
                priority="p0",
                max_new_tokens=int(body.get("max_new_tokens", 160)),
                play_audio=play_audio,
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
            if status_query and not engram_online and job_snippet:
                reply = (
                    "今は :18080 エンジンがオフライン縮退モードだけど、"
                    f"手元のジョブ台帳だとこういう状況だよ。\n{job_snippet}"
                )
            elif focus_state == IMMERSIVE_LOCK:
                reply = "ゲーム中でも話しかけてくれて嬉しいよ！今はオフライン待機中だけど、そばで見守ってるからね。"
            else:
                proj_part = f"（{self.active_project} 作業中）" if self.active_project else ""
                reply = f"受け取ったよ{proj_part}。今は :18080 エンジンがオフライン縮退モードだから、接続できたらすぐ本調子で答えるね。"

        recalled_mods = list((engram_resp.get("ek_meta") or {}).get("auto_recalled_mods") or [])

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

        self.event_bus.publish(
            "partner_reply",
            {
                "speech_text": reply,
                "emotion": emotion,
                "focus_state": focus_state,
                "active_project": self.active_project,
                "mounted_mods": recalled_mods,
            },
        )
        if bool(body.get("demo_lip_sync", False)) and not engram_online:
            self.emit_demo_utterance(text=reply, emotion=emotion, play_audio=False)
        result: dict[str, Any] = {
            "status": "ok",
            "route": "chat",
            "reply": reply,
            "emotion": emotion,
            "active_project": self.active_project,
            "focus_state": focus_state,
            "engram_online": engram_online,
            "ek_meta": engram_resp.get("ek_meta") if isinstance(engram_resp, dict) else None,
        }
        if stream_tts:
            result["speak_result"] = speak_result
            result["first_audio_ready_ms"] = first_audio_ready_ms
        return result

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

            def _read_json_body(self) -> dict[str, Any] | None:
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
                if length > _MAX_REQUEST_BODY_BYTES:
                    self._prepare_early_reject()
                    self._send_json(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                        {"error": "payload_too_large", "message": "Request body exceeds 8 MiB limit."},
                    )
                    return None
                if length == 0:
                    return {}
                ct_hdr = (self.headers.get("Content-Type") or "").strip().lower()
                if ct_hdr and "application/json" not in ct_hdr:
                    self._prepare_early_reject()
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {
                            "error": "forbidden_content_type",
                            "message": "POST JSON endpoints require Content-Type: application/json.",
                        },
                    )
                    return None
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

                    if path == "/v1/ui/prefs":
                        saved = save_ui_prefs(daemon.config.runtime_dir, body)
                        daemon.event_bus.publish("ui_prefs_updated", {"lang": saved["lang"]})
                        self._send_json(HTTPStatus.OK, {"status": "ok", **saved})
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
                        {"error": "avatar_asset_security_violation", "message": str(exc)},
                    )
                except FileNotFoundError as exc:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "not_found", "message": str(exc)},
                    )
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {
                            "error": "internal_server_error",
                            "message": scrub_sensitive_text(f"{type(exc).__name__}: {exc}"),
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

                        evt_id = str(evt.get("event_id") or "")
                        evt_name = str(evt.get("event_type") or evt.get("type") or "message")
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

            def do_POST(self) -> None:  # noqa: N802
                if not self._enforce_loopback():
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                body = self._read_json_body()
                if body is None:
                    return

                try:
                    if path == "/v1/ui/prefs":
                        saved = save_ui_prefs(daemon.config.runtime_dir, body)
                        daemon.event_bus.publish("ui_prefs_updated", {"lang": saved["lang"]})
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
                        extra = {
                            k: v
                            for k, v in body.items()
                            if k
                            not in {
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
                            }
                        }
                        if "stream_tts" in body and body.get("stream_tts") is not None:
                            extra["stream_tts"] = bool(body.get("stream_tts"))
                        res = daemon.screen_bridge.ask_screen(
                            question=str(body.get("question") or ""),
                            window_query=str(body.get("window_query") or "foreground"),
                            region_hint=str(body.get("region_hint") or "auto"),
                            speaker_hint=str(body.get("speaker_hint") or ""),
                            target_lang=str(body.get("target_lang") or "ja"),
                            style_mode=str(body.get("style_mode") or "persona_explain"),
                            speak_tts=bool(body.get("speak_tts", False)),
                            play_audio=bool(body.get("play_audio", False)),
                            scopes=body.get("scopes"),
                            image_bmp_base64=body.get("image_bmp_base64"),
                            precheck_mode=body.get("precheck_mode"),
                            **extra,
                        )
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

                    if path == "/v1/sensory/stop_tts":
                        snap = daemon.probe.get_cached_window_snapshot()
                        explicit_app = body.get("app_exe")
                        if explicit_app:
                            barge_app = str(explicit_app)
                            allow_record = bool(body.get("record_barge_in", True))
                        else:
                            shielded = daemon.privacy.check_probe(daemon.probe).blocked
                            barge_app = "" if shielded else (snap.foreground_exe or "")
                            allow_record = bool(body.get("record_barge_in", True)) and not shielded
                        res = daemon.voice_relay.stop_tts(
                            muted=body.get("muted"),
                            app_exe=barge_app,
                            focus_state=str(body.get("focus_state") or daemon.fsm.current_state),
                            record_barge_in=allow_record,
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
                        daemon.event_bus.publish(
                            "avatar_state_change",
                            {
                                "mode": state.get("mode"),
                                "config": state.get("config"),
                                "power_saver_active": state.get("power_saver_active"),
                                "power_state": state.get("power_state"),
                            },
                        )
                        self._send_json(HTTPStatus.OK, state)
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
                except ActionSecurityViolationError as exc:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "action_security_violation", "message": str(exc)},
                    )
                except AvatarAssetSecurityError as exc:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "avatar_asset_security_violation", "message": str(exc)},
                    )
                except LogWatcherSecurityError as exc:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "log_watcher_security_violation", "message": str(exc)},
                    )
                except ModGovernanceViolationError as exc:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "mod_governance_violation", "message": str(exc)},
                    )
                except KeyError as exc:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "not_found", "message": str(exc)},
                    )
                except (ValueError, FileNotFoundError) as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "bad_request", "message": str(exc)},
                    )
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {
                            "error": "internal_server_error",
                            "message": scrub_sensitive_text(f"{type(exc).__name__}: {exc}"),
                        },
                    )

        return ReverieHTTPRequestHandler
