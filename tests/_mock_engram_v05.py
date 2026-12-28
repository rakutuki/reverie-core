"""In-process v0.6.0-compatible (v0.5.0 backward compatible) mock engram-kernel-ai (:18080) server for offline tests."""

from __future__ import annotations

import json
import queue
import re
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


class _MockHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class MockEngramV05Server:
    """Faithful in-process mock of engram-kernel-ai v0.5.0 HTTP + SSE APIs (port=0)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._httpd: _MockHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

        self.calls: list[dict[str, Any]] = []
        self.ocr_call_count: int = 0
        self.tts_call_count: int = 0
        self.tune_call_count: int = 0
        self.compile_call_count: int = 0

        # --- v0.6.0 scheduler / priority state ---
        self.p0_count: int = 0
        self.p1_count: int = 0
        self.p2_count: int = 0
        self.preempt_count: int = 0
        self.barge_in_abort_count: int = 0
        self.last_preempt_latency_ms: float = 0.0
        self.max_preempt_latency_ms: float = 0.0
        self.active_priority: str | None = None
        self.queue_depths: dict[str, int] = {"p0": 0, "p1": 0, "p2": 0}
        self.auto_game_detected: list[str] = []
        self.vad_active: bool = False
        # Preemption test hooks.
        self.simulate_p2_preemption_count: int = 0
        self.simulate_p2_preemption: bool = False
        # Streaming TTS (speak_stream) state.
        self.speak_stream_chunk_delay_sec: float = 0.0
        self._active_stream_cancels: dict[str, threading.Event] = {}
        self._utt_seq: int = 0

        self.pinned_mods: list[str] = ["official.studio.persona_warm_partner"]
        self.auto_paged_mods: list[str] = []
        self.mounted_mods: list[str] = [
            "official.studio.persona_warm_partner",
            "official.studio.skill_translate_ja_en",
        ]
        self.shelf_dirs: list[str] = []
        self.shelf_mods: list[dict[str, Any]] = []
        self.combined_lora_alpha: float = 1.30  # Deliberately > 1.0 to verify budget normalization!
        self.lora_budget_status: str = "over_amplified"

        self.glossary: dict[str, dict[str, Any]] = {}
        self._sessions: dict[str, dict[str, Any]] = {}
        self.tts_muted: bool = False
        self.capture_active: bool = False
        self._hud_seq: int = 0
        self._hud_subs: set[queue.Queue[dict[str, Any] | None]] = set()
        self._hud_recent: list[dict[str, Any]] = []

        self.screen_blocks: list[dict[str, Any]] = [
            {
                "block_id": "blk_top",
                "region_tag": "top-left",
                "is_subtitle_band": False,
                "speaker_prefix": "System",
                "bbox": [40, 30, 420, 60],
                "relative_bbox": [40, 30, 420, 60],
                "center_norm": [0.13, 0.06],
                "line_count": 1,
                "text": "Quest: Activate the Starlight Beacon (星明りの灯台)",
            },
            {
                "block_id": "blk_br",
                "region_tag": "bottom-right",
                "is_subtitle_band": True,
                "speaker_prefix": "Alice",
                "bbox": [1200, 820, 620, 140],
                "relative_bbox": [1200, 820, 620, 140],
                "center_norm": [0.79, 0.82],
                "line_count": 2,
                "text": "Alice: Hold on! The Starlight Beacon is powering up!",
            },
        ]

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> str:
        handler_cls = self._make_handler()
        self._httpd = _MockHTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = int(self._httpd.server_address[1])
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.1},
            daemon=True,
            name="mock-engram-v05",
        )
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            subs = list(self._hud_subs)
            self._hud_subs.clear()
        for q in subs:
            try:
                q.put_nowait(None)
            except Exception:
                pass
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
            except Exception:
                pass
            try:
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def __enter__(self) -> "MockEngramV05Server":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def publish_hud_event(self, event_type: str, fields: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._hud_seq += 1
            seq = self._hud_seq
            bbox = list(fields.get("source_bbox") or [1200, 820, 620, 140])
            gaze = fields.get("gaze_target_xy")
            if not gaze:
                gaze = [bbox[0] + bbox[2] // 2, bbox[1] + bbox[3] // 2]
            evt: dict[str, Any] = {
                "event_id": f"hud_{seq:06d}_{int(time.time() * 1000) % 100000}",
                "seq": seq,
                "timestamp": time.time(),
                "event_type": event_type,
                "source_window": fields.get("source_window"),
                "source_bbox": bbox,
                "gaze_target_xy": gaze,
                "region_tag": fields.get("region_tag", "bottom-right"),
                "speaker_label": fields.get("speaker_label", ""),
                "source_text": fields.get("source_text", ""),
                "committed_text": fields.get("committed_text", ""),
                "provisional_text": fields.get("provisional_text", ""),
                "tts_commit_delta": fields.get("tts_commit_delta", ""),
                "persona_id": fields.get("persona_id", "official.studio.persona_warm_partner"),
                "style_mode": fields.get("style_mode", "persona_explain"),
                "emotion_hint": fields.get("emotion_hint", "warm"),
                "ttl_ms": int(fields.get("ttl_ms", 8000)),
            }
            if "audio_meta" in fields and fields["audio_meta"] is not None:
                evt["audio_meta"] = fields["audio_meta"]
            for _k in ("utterance_id", "chunk_index", "is_final_chunk"):
                if _k in fields:
                    evt[_k] = fields[_k]
            self._hud_recent.append(evt)
            subs = list(self._hud_subs)
        for q in subs:
            try:
                q.put_nowait(evt)
            except Exception:
                pass
        return evt

    # ------------------------------------------------------------------
    # v0.6.0 scheduler / streaming-TTS helpers
    # ------------------------------------------------------------------
    _SCHEDULED_PATHS = frozenset(
        {
            "/v1/perception/screen",
            "/v1/perception/translate_query",
            "/v1/chat/completions",
            "/v1/mods/compile",
            "/v1/translate",
            "/v1/voice/speak_stream",
            "/v1/voice/tts/speak",
        }
    )
    _PREEMPTIBLE_PATHS = frozenset(
        {
            "/v1/perception/screen",
            "/v1/chat/completions",
            "/v1/mods/compile",
            "/v1/translate",
            "/v1/voice/speak_stream",
        }
    )

    @staticmethod
    def _normalize_priority(value: Any) -> str | None:
        if value is None:
            return None
        v = str(value).strip().lower()
        return v if v in ("p0", "p1", "p2") else None

    def scheduler_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": "ok",
                "busy": self.active_priority is not None,
                "active_priority": self.active_priority,
                "active_label": f"mock_{self.active_priority}" if self.active_priority else "",
                "p0_waiting_count": int(self.queue_depths.get("p0", 0)),
                "p0_preempt_signal": False,
                "queue_depths": dict(self.queue_depths),
                "p0_count": self.p0_count,
                "p1_count": self.p1_count,
                "p2_count": self.p2_count,
                "preempt_count": self.preempt_count,
                "barge_in_abort_count": self.barge_in_abort_count,
                "last_preempt_latency_ms": self.last_preempt_latency_ms,
                "max_preempt_latency_ms": self.max_preempt_latency_ms,
                "last_p0_wait_ms": 0.0,
            }

    def _voice_snapshot(self) -> dict[str, Any]:
        return {
            "stt_backend": "mock_stt",
            "tts_backend": "mock_tts",
            "capture_active": self.capture_active,
            "vad_active": self.vad_active,
            "tts_queue_depth": 0,
            "tts_muted": self.tts_muted,
        }

    def _auto_game_snapshot(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "detected_games": list(self.auto_game_detected),
            "auto_switched_active": bool(self.auto_game_detected),
        }

    def _note_scheduled(self, priority: str | None) -> None:
        with self._lock:
            if priority == "p0":
                self.p0_count += 1
            elif priority == "p1":
                self.p1_count += 1
            elif priority == "p2":
                self.p2_count += 1

    def consume_preemption(self, path: str, priority: str | None) -> bool:
        """Return True (and update counters) when this P2 request should be preempted."""
        if priority != "p2" or path not in self._PREEMPTIBLE_PATHS:
            return False
        with self._lock:
            if self.simulate_p2_preemption_count > 0:
                self.simulate_p2_preemption_count -= 1
            elif not self.simulate_p2_preemption:
                return False
            self.preempt_count += 1
            self.last_preempt_latency_ms = 18.4
            self.max_preempt_latency_ms = max(self.max_preempt_latency_ms, 18.4)
            return True

    def next_utterance_id(self) -> str:
        with self._lock:
            self._utt_seq += 1
            return f"utt_{self._utt_seq:06d}"

    @staticmethod
    def _split_chunks(text: str, min_chunks: int = 2, max_chunks: int = 3) -> list[str]:
        parts = [p.strip() for p in re.findall(r"[^。！？!?\n]+[。！？!?]?", text) if p.strip()]
        if len(parts) > max_chunks:
            parts = parts[: max_chunks - 1] + ["".join(parts[max_chunks - 1 :])]
        if len(parts) < min_chunks:
            joined = "".join(parts) or text.strip() or "…"
            if len(joined) > 1:
                mid = max(1, len(joined) // 2)
                parts = [joined[:mid], joined[mid:]]
            else:
                parts = [joined]
        return parts

    @staticmethod
    def _make_audio_meta(text: str, idx: int = 0) -> dict[str, Any]:
        base = [0.12, 0.45, 0.82, 0.64, 0.30, 0.74, 0.50, 0.10]
        env = base[idx % len(base):] + base[: idx % len(base)]
        return {
            "duration_ms": round(max(80.0, len(text) * 55.0), 1),
            "voice_lang": "ja-JP",
            "voice_name": "MockPartnerVoice",
            "sample_rate": 24000,
            "peak_dbfs": -3.2,
            "active_ratio": 0.78,
            "rms_envelope_50hz": env,
            "viseme_peaks": [
                {"t_ms": 20, "level": 0.45, "viseme": "ee"},
                {"t_ms": 40, "level": 0.82, "viseme": "aa"},
                {"t_ms": 100, "level": 0.74, "viseme": "oo"},
            ],
        }

    def plan_stream_tts(self, text: str, min_chunks: int = 2, max_chunks: int = 3) -> list[dict[str, Any]]:
        pieces = self._split_chunks(text, min_chunks, max_chunks)
        n = len(pieces)
        return [
            {
                "chunk_index": i,
                "text": t,
                "is_final_chunk": i == n - 1,
                "audio_meta": self._make_audio_meta(t, i),
            }
            for i, t in enumerate(pieces)
        ]

    def emit_stream_chunk(
        self,
        utterance_id: str,
        chunk: dict[str, Any],
        committed: str,
        fields: dict[str, Any],
        emit_hud: bool = True,
        count_tts: bool = True,
    ) -> dict[str, Any] | None:
        if count_tts:
            with self._lock:
                self.tts_call_count += 1
        if not emit_hud:
            return None
        payload = dict(fields)
        payload.update(
            {
                "utterance_id": utterance_id,
                "chunk_index": chunk["chunk_index"],
                "is_final_chunk": chunk["is_final_chunk"],
                "committed_text": committed,
                "tts_commit_delta": chunk["text"],
                "audio_meta": chunk["audio_meta"],
            }
        )
        return self.publish_hud_event("tts_speech_chunk", payload)

    def emit_stream_tts(
        self, utterance_id: str, plan: list[dict[str, Any]], fields: dict[str, Any], emit_hud: bool = True
    ) -> dict[str, Any]:
        if plan:
            with self._lock:
                self.tts_call_count += 1
        committed = ""
        ids: list[str] = []
        for chunk in plan:
            committed += chunk["text"]
            evt = self.emit_stream_chunk(
                utterance_id, chunk, committed, fields, emit_hud, count_tts=False
            )
            if evt:
                ids.append(evt["event_id"])
        return {
            "status": "ok",
            "utterance_id": utterance_id,
            "chunks_count": len(plan),
            "chunks": [dict(c) for c in plan],
            "full_text": committed,
            "hud_event_ids": ids,
        }

    def _apply_glossary(self, text: str, scopes: list[str] | None = None) -> tuple[str, list[dict[str, Any]]]:
        out = text
        hits: list[dict[str, Any]] = []
        allowed_scopes = set(scopes or ["global"])
        with self._lock:
            entries = list(self.glossary.values())
        for e in entries:
            if e["scope"] in allowed_scopes or e["scope"] == "global":
                src = e["source_term"]
                if src.lower() in out.lower():
                    out = re.sub(re.escape(src), e["target_term"], out, flags=re.IGNORECASE)
                    hits.append(
                        {
                            "entry_id": e["entry_id"],
                            "matched_source": src,
                            "target_term": e["target_term"],
                            "scope": e["scope"],
                            "priority": e["priority"],
                            "direction": e["direction"],
                            "notes": e["notes"],
                        }
                    )
        return out, hits

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        srv = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, code: int, data: dict[str, Any]) -> None:
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _headers_dict(self) -> dict[str, Any]:
                hdrs: dict[str, Any] = {k: v for k, v in self.headers.items()}
                hdrs["X-Engram-Priority"] = self.headers.get("X-Engram-Priority")
                return hdrs

            def _preempt_response(self, path: str) -> None:
                partial = "途中生成テキスト"
                payload: dict[str, Any] = {
                    "status": "preempted",
                    "preempted": True,
                    "partial_text": partial,
                    "abort_reason": "preempted_by_p0",
                    "priority": "p2",
                }
                if path == "/v1/chat/completions":
                    payload.update(
                        {
                            "id": "chatcmpl-mock-preempted",
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": "qwen3-1.7b-52k-mock",
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": partial},
                                    "finish_reason": "preempted",
                                }
                            ],
                            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
                            "ek_meta": {
                                "gateway_route": "LOCAL_DIRECT",
                                "auto_recalled_mods": list(srv.auto_paged_mods),
                                "preempted": True,
                                "abort_reason": "preempted_by_p0",
                            },
                        }
                    )
                self._send_json(HTTPStatus.OK, payload)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0:
                    return {}
                return json.loads(self.rfile.read(length).decode("utf-8"))

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                q = urllib.parse.parse_qs(parsed.query)
                with srv._lock:
                    srv.calls.append(
                        {
                            "method": "GET",
                            "path": path,
                            "priority": srv._normalize_priority(self.headers.get("X-Engram-Priority")),
                            "headers": self._headers_dict(),
                        }
                    )

                if path in ("/health", "/v1/status"):
                    with srv._lock:
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "model_id": "qwen3-1.7b-52k-mock",
                                "core_profile": "balanced",
                                "active_core_family": "qwen3-1.7b-52k",
                                "device": "NPU",
                                "mods": list(srv.mounted_mods),
                                "pinned_mods": list(srv.pinned_mods),
                                "auto_paged_mods": list(srv.auto_paged_mods),
                                "active_lora_slots": {
                                    "base_lang": {"mod_id": "official.studio.persona_warm_partner", "alpha": 0.65},
                                    "domain": {"mod_id": "official.studio.skill_translate_ja_en", "alpha": round(max(0.0, srv.combined_lora_alpha - 0.65), 2)},
                                },
                                "combined_lora_alpha": srv.combined_lora_alpha,
                                "lora_budget_status": srv.lora_budget_status,
                                "glossary_count": len(srv.glossary),
                                "scheduler": srv.scheduler_snapshot(),
                                "auto_game": srv._auto_game_snapshot(),
                                "voice": srv._voice_snapshot(),
                            },
                        )
                    return

                if path == "/v1/scheduler/status":
                    self._send_json(HTTPStatus.OK, srv.scheduler_snapshot())
                    return

                if path == "/v1/mods/shelf":
                    with srv._lock:
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "auto_recall_enabled": True,
                                "shelf_dirs": list(srv.shelf_dirs),
                                "pinned_mods": list(srv.pinned_mods),
                                "auto_paged_mods": list(srv.auto_paged_mods),
                                "shelf_mods": list(srv.shelf_mods),
                                "quarantined_mods": [],
                                "evicted_auto_mods": [],
                            },
                        )
                    return

                if path == "/v1/glossary":
                    scope = (q.get("scope") or [None])[0]
                    with srv._lock:
                        entries = list(srv.glossary.values())
                        scopes = sorted({e["scope"] for e in entries})
                    if scope:
                        filtered = [e for e in entries if e["scope"] == scope]
                    else:
                        filtered = entries
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "total_count": len(entries),
                            "filtered_count": len(filtered),
                            "scopes": scopes,
                            "entries": filtered,
                        },
                    )
                    return

                if path == "/v1/hud/recent":
                    with srv._lock:
                        evts = list(srv._hud_recent[-20:])
                    self._send_json(
                        HTTPStatus.OK,
                        {"status": "ok", "count": len(evts), "subscribers": len(srv._hud_subs), "events": evts},
                    )
                    return

                if path == "/v1/hud/events":
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    sub_q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=128)
                    with srv._lock:
                        srv._hud_subs.add(sub_q)
                    try:
                        self.wfile.write(b": connected\n\n")
                        self.wfile.flush()
                        while not srv._stop_event.is_set():
                            try:
                                evt = sub_q.get(timeout=0.25)
                            except queue.Empty:
                                continue
                            if evt is None:
                                break
                            frame = (
                                f"id: {evt['event_id']}\n"
                                f"event: {evt['event_type']}\n"
                                f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                            )
                            self.wfile.write(frame.encode("utf-8"))
                            self.wfile.flush()
                    except OSError:
                        pass
                    finally:
                        with srv._lock:
                            srv._hud_subs.discard(sub_q)
                        self.close_connection = True
                    return

                if path == "/v1/voice/status":
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "stt_backend": "mock_stt",
                            "tts_backend": "mock_tts",
                            "capture_active": srv.capture_active,
                            "tts_muted": srv.tts_muted,
                            "tts_queue_depth": 0,
                        },
                    )
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found", "path": path})

            def do_POST(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                body = self._read_json()
                priority = srv._normalize_priority(body.get("priority")) or srv._normalize_priority(
                    self.headers.get("X-Engram-Priority")
                )
                if path in srv._SCHEDULED_PATHS:
                    if priority is None:
                        priority = "p0" if path == "/v1/voice/speak_stream" else "p1"
                    srv._note_scheduled(priority)
                with srv._lock:
                    srv.calls.append(
                        {
                            "method": "POST",
                            "path": path,
                            "body": body,
                            "priority": priority,
                            "headers": self._headers_dict(),
                        }
                    )

                if srv.consume_preemption(path, priority):
                    self._preempt_response(path)
                    return

                if path == "/v1/chat/completions":
                    msgs = body.get("messages") or []
                    last = str((msgs[-1] if msgs else {}).get("content") or "")
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "id": "chatcmpl-mock",
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": "qwen3-1.7b-52k-mock",
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {
                                        "role": "assistant",
                                        "content": f"うん、聞いてるよ！（{last[:32]}）",
                                    },
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {"prompt_tokens": 10, "completion_tokens": 12, "total_tokens": 22},
                            "ek_meta": {"gateway_route": "LOCAL_DIRECT", "auto_recalled_mods": list(srv.auto_paged_mods)},
                        },
                    )
                    return

                if path == "/v1/mods/shelf/config":
                    with srv._lock:
                        if body.get("add_shelf_dir"):
                            d = str(body["add_shelf_dir"])
                            if d not in srv.shelf_dirs:
                                srv.shelf_dirs.append(d)
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "shelf_dirs": list(srv.shelf_dirs),
                                "pinned_mods": list(srv.pinned_mods),
                                "auto_paged_mods": list(srv.auto_paged_mods),
                                "config_elapsed_ms": 0.4,
                            },
                        )
                    return

                if path == "/v1/mods/mount":
                    p = Path(str(body.get("path") or ""))
                    mod_id = p.name[:-6] if p.name.endswith(".aimod") else p.name
                    with srv._lock:
                        if mod_id not in srv.mounted_mods:
                            srv.mounted_mods.append(mod_id)
                        if mod_id not in srv.auto_paged_mods and mod_id not in srv.pinned_mods:
                            srv.auto_paged_mods.append(mod_id)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "mod_id": mod_id,
                            "display_name": mod_id,
                            "activated": True,
                            "mods": list(srv.mounted_mods),
                            "switch_elapsed_ms": 1.2,
                        },
                    )
                    return

                if path == "/v1/mods/unmount":
                    mod_id = str(body.get("mod_id") or "")
                    with srv._lock:
                        if mod_id in srv.mounted_mods:
                            srv.mounted_mods.remove(mod_id)
                        if mod_id in srv.auto_paged_mods:
                            srv.auto_paged_mods.remove(mod_id)
                    self._send_json(
                        HTTPStatus.OK,
                        {"status": "ok", "unmounted_mod_id": mod_id, "mods": list(srv.mounted_mods), "switch_elapsed_ms": 0.5},
                    )
                    return

                if path == "/v1/mods/tune":
                    with srv._lock:
                        srv.tune_call_count += 1
                        if body.get("normalize_two_slot_budget"):
                            srv.combined_lora_alpha = float(body.get("target_budget", 1.0))
                            srv.lora_budget_status = "safe"
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "status": "ok",
                                "normalized": bool(body.get("normalize_two_slot_budget")),
                                "combined_lora_alpha": srv.combined_lora_alpha,
                                "lora_budget_status": srv.lora_budget_status,
                            },
                        )
                    return

                if path == "/v1/mods/compile":
                    mod_id = str(body.get("mod_id") or "reverie.compiled")
                    out_dir = Path(str(body.get("out_dir") or "."))
                    out_path = out_dir if out_dir.name.endswith(".aimod") else (out_dir / f"{mod_id}.aimod")
                    out_path.mkdir(parents=True, exist_ok=True)
                    src_path = body.get("source_path")
                    content = ""
                    if src_path and Path(src_path).is_file():
                        content = Path(src_path).read_text(encoding="utf-8")
                    (out_path / "aimod.json").write_text(
                        json.dumps({"mod_id": mod_id, "display_name": body.get("display_name", mod_id)}, ensure_ascii=False),
                        encoding="utf-8",
                    )
                    (out_path / "knowledge.md").write_text(content, encoding="utf-8")
                    with srv._lock:
                        srv.compile_call_count += 1
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "mod_id": mod_id,
                            "display_name": body.get("display_name", mod_id),
                            "out_path": str(out_path),
                            "mounted": bool(body.get("mount", False)),
                            "registered_to_shelf": True,
                            "compile_report": {"chunks": 1},
                        },
                    )
                    return

                if path == "/v1/glossary/upsert":
                    items = body.get("entries") if isinstance(body.get("entries"), list) else [body]
                    ids: list[str] = []
                    with srv._lock:
                        for item in items:
                            src = str(item.get("source_term") or "").strip()
                            tgt = str(item.get("target_term") or "").strip()
                            scope = str(item.get("scope") or "global").strip()
                            direction = str(item.get("direction") or "both").strip()
                            eid = str(item.get("entry_id") or f"{scope.lower()}::{direction.lower()}::{src.lower()}")
                            srv.glossary[eid] = {
                                "entry_id": eid,
                                "source_term": src,
                                "target_term": tgt,
                                "direction": direction,
                                "scope": scope,
                                "priority": int(item.get("priority", 100)),
                                "notes": str(item.get("notes") or ""),
                                "updated_at": time.time(),
                            }
                            ids.append(eid)
                        total = len(srv.glossary)
                        scopes = sorted({e["scope"] for e in srv.glossary.values()})
                    self._send_json(
                        HTTPStatus.OK,
                        {"status": "ok", "upserted_count": len(ids), "upserted_ids": ids, "total_count": total, "scopes": scopes, "elapsed_ms": 0.2},
                    )
                    return

                if path == "/v1/glossary/export_aimod":
                    scope = str(body.get("scope") or "global")
                    mod_id = str(body.get("mod_id") or f"reverie.glossary.{scope}")
                    out_dir = Path(str(body.get("out_dir") or "."))
                    out_path = out_dir if out_dir.name.endswith(".aimod") else (out_dir / f"{mod_id}.aimod")
                    out_path.mkdir(parents=True, exist_ok=True)
                    with srv._lock:
                        entries = [e for e in srv.glossary.values() if e["scope"] == scope]
                    (out_path / "aimod.json").write_text(
                        json.dumps({"mod_id": mod_id, "scope": scope, "override_mode": "replace"}, ensure_ascii=False),
                        encoding="utf-8",
                    )
                    (out_path / "glossary.json").write_text(
                        json.dumps(entries, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "scope": scope,
                            "entry_count": len(entries),
                            "mod_id": mod_id,
                            "display_name": body.get("display_name", mod_id),
                            "override_mode": "replace",
                            "out_path": str(out_path),
                            "folder_name": out_path.name,
                            "pure_data_verified": True,
                            "compile_report": {"entries": len(entries)},
                            "elapsed_ms": 1.0,
                            "mounted": bool(body.get("mount", False)),
                        },
                    )
                    return

                if path == "/v1/perception/screen":
                    with srv._lock:
                        srv.ocr_call_count += 1
                        blocks = list(srv.screen_blocks)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "matched_window": {"hwnd": 1001, "pid": 4242, "process_name": "GameDemo.exe", "title_redacted": "Star Odyssey", "bbox": [0, 0, 1920, 1080], "is_foreground": True},
                            "capture_bbox": [0, 0, 1920, 1080],
                            "capture_method": "bitblt",
                            "capture_ms": 4.2,
                            "ocr_lang_used": "en",
                            "ocr_ms": 18.0,
                            "total_ms": 22.5,
                            "line_count": len(blocks),
                            "blocks": blocks,
                        },
                    )
                    return

                if path == "/v1/perception/translate_query":
                    with srv._lock:
                        srv.ocr_call_count += 1
                        blocks = list(srv.screen_blocks)
                    region_hint = str(body.get("region_hint") or "auto").lower()
                    speaker_hint = str(body.get("speaker_hint") or "").lower()
                    selected = blocks[-1]
                    for b in blocks:
                        if region_hint != "auto" and b["region_tag"] == region_hint:
                            selected = b
                            break
                        if speaker_hint and speaker_hint in b["speaker_prefix"].lower():
                            selected = b
                            break
                    applied, hits = srv._apply_glossary(selected["text"], body.get("scopes"))
                    style_mode = str(body.get("style_mode") or "literal_clean")
                    if style_mode == "persona_explain":
                        translated = f"アリスが『待って！{applied}が起動し始めてるよ！』って言ってるよ。"
                    else:
                        translated = f"待って！{applied}が起動している。"
                    stream_plan: list[dict[str, Any]] = []
                    stream_utt = ""
                    if body.get("stream_tts"):
                        stream_plan = srv.plan_stream_tts(translated, 2, 2)
                        stream_utt = srv.next_utterance_id()
                    hud_evt = srv.publish_hud_event(
                        "screen_translate",
                        {
                            "source_bbox": selected["bbox"],
                            "region_tag": selected["region_tag"],
                            "speaker_label": body.get("speaker_hint") or selected["speaker_prefix"],
                            "source_text": selected["text"],
                            "committed_text": translated,
                            "provisional_text": "",
                            "tts_commit_delta": "",
                            "style_mode": style_mode,
                            "emotion_hint": "warm",
                            "audio_meta": stream_plan[0]["audio_meta"] if stream_plan else None,
                        },
                    )
                    stream_summary = None
                    if stream_plan:
                        stream_summary = srv.emit_stream_tts(
                            stream_utt,
                            stream_plan,
                            {
                                "source_bbox": selected["bbox"],
                                "region_tag": selected["region_tag"],
                                "speaker_label": body.get("speaker_hint") or selected["speaker_prefix"],
                                "source_text": selected["text"],
                                "style_mode": style_mode,
                                "emotion_hint": "warm",
                                "gaze_target_xy": hud_evt["gaze_target_xy"],
                            },
                            bool(body.get("emit_hud", True)),
                        )
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "matched_window": {"process_name": "GameDemo.exe", "title_redacted": "Star Odyssey"},
                            "selected_block": selected,
                            "all_blocks_count": len(blocks),
                            "auto_scopes": ["global", "game:gamedemo"],
                            "effective_scopes": body.get("scopes") or ["global"],
                            "translation": {
                                "status": "ok",
                                "source_text": selected["text"],
                                "translated_text": translated,
                                "glossary_hits": hits,
                                "style_mode": style_mode,
                                "combined_lora_alpha": srv.combined_lora_alpha,
                            },
                            "hud_event_id": hud_evt["event_id"],
                            "hud_event": hud_evt,
                            **({"stream_tts": stream_summary} if stream_summary else {}),
                            "capture_ms": 4.0,
                            "ocr_ms": 18.0,
                            "translate_ms": 42.0,
                            "total_wall_ms": 64.0,
                        },
                    )
                    return

                if path == "/v1/voice/tts/speak":
                    text = str(body.get("text") or "")
                    play_audio = bool(body.get("play_audio", False))
                    env = [0.12, 0.45, 0.82, 0.64, 0.30, 0.74, 0.50, 0.10]
                    visemes = [
                        {"t_ms": 20, "level": 0.45, "viseme": "ee"},
                        {"t_ms": 40, "level": 0.82, "viseme": "aa"},
                        {"t_ms": 100, "level": 0.74, "viseme": "oo"},
                    ]
                    audio_meta = {
                        "duration_ms": 160.0,
                        "voice_lang": "ja-JP",
                        "voice_name": "MockPartnerVoice",
                        "sample_rate": 24000,
                        "peak_dbfs": -3.2,
                        "active_ratio": 0.78,
                        "rms_envelope_50hz": env,
                        "viseme_peaks": visemes,
                    }
                    with srv._lock:
                        srv.tts_call_count += 1
                    hud_evt = None
                    if body.get("emit_hud", True):
                        hud_evt = srv.publish_hud_event(
                            "tts_speech",
                            {
                                "source_bbox": [1200, 820, 620, 140],
                                "gaze_target_xy": [1510, 890],
                                "region_tag": body.get("region_tag", "bottom-right"),
                                "speaker_label": body.get("speaker_label", ""),
                                "source_text": body.get("source_text", ""),
                                "committed_text": text,
                                "tts_commit_delta": text,
                                "persona_id": body.get("persona_id", "official.studio.persona_warm_partner"),
                                "style_mode": body.get("style_mode", "persona_explain"),
                                "emotion_hint": body.get("emotion_hint") or "warm",
                                "audio_meta": audio_meta,
                            },
                        )
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "text": text,
                            "voice_name": "MockPartnerVoice",
                            "voice_lang": "ja-JP",
                            "backend": "mock_tts",
                            "duration_ms": 160.0,
                            "tts_ms": 12.0,
                            "wall_ms": 14.0,
                            "lipsync_ms": 1.2,
                            "sample_rate": 24000,
                            "rms_envelope_50hz": env,
                            "viseme_peaks": visemes,
                            "play_audio": play_audio,
                            "queued_for_playback": play_audio,
                            "tts_queue_depth": 0,
                            "hud_event_id": hud_evt["event_id"] if hud_evt else None,
                            "hud_event": hud_evt,
                        },
                    )
                    return

                if path == "/v1/voice/tts/stop":
                    with srv._lock:
                        if "muted" in body and body["muted"] is not None:
                            srv.tts_muted = bool(body["muted"])
                        cancelled = list(srv._active_stream_cancels.keys())
                        for ev in srv._active_stream_cancels.values():
                            ev.set()
                        if cancelled:
                            srv.barge_in_abort_count += 1
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "flushed_items": 1,
                            "tts_queue_depth": 0,
                            "tts_muted": srv.tts_muted,
                            "cancelled_utterances": cancelled,
                            "cancelled_utterances_count": len(cancelled),
                        },
                    )
                    return

                if path == "/v1/voice/speak_stream":
                    t0 = time.perf_counter()
                    prompt = body.get("prompt")
                    msgs = body.get("messages") or []
                    if prompt:
                        last = str(prompt)
                    elif msgs and isinstance(msgs[-1], dict):
                        last = str(msgs[-1].get("content") or "")
                    else:
                        last = ""
                    full_text = "うん、聞いてるよ！" + (f"{last[:16]}の話だね。" if last else "") + "続きを教えてね？"
                    plan = srv.plan_stream_tts(full_text, 2, 3)
                    utt_id = srv.next_utterance_id()
                    cancel_ev = threading.Event()
                    with srv._lock:
                        srv._active_stream_cancels[utt_id] = cancel_ev
                        srv.active_priority = priority
                    fields = {
                        "persona_id": body.get("persona_id") or "official.studio.persona_warm_partner",
                        "emotion_hint": body.get("emotion_hint") or "warm",
                        "region_tag": body.get("region_tag") or "bottom-right",
                        "ttl_ms": int(body.get("ttl_ms") or 8000),
                        "style_mode": "persona_explain",
                    }
                    if body.get("gaze_target_xy"):
                        fields["gaze_target_xy"] = list(body["gaze_target_xy"])
                    emit_hud = bool(body.get("emit_hud", True))
                    delay = float(srv.speak_stream_chunk_delay_sec or 0.0)
                    committed = ""
                    emitted: list[dict[str, Any]] = []
                    cancelled_flag = False
                    try:
                        for i, chunk in enumerate(plan):
                            if cancel_ev.is_set() or srv._stop_event.is_set():
                                cancelled_flag = True
                                break
                            committed += chunk["text"]
                            srv.emit_stream_chunk(utt_id, chunk, committed, fields, emit_hud)
                            emitted.append(
                                {
                                    "chunk_index": chunk["chunk_index"],
                                    "text": chunk["text"],
                                    "is_final_chunk": chunk["is_final_chunk"],
                                    "duration_ms": chunk["audio_meta"]["duration_ms"],
                                    "audio_meta": chunk["audio_meta"],
                                }
                            )
                            if delay > 0 and i < len(plan) - 1:
                                cancel_ev.wait(delay)
                    finally:
                        with srv._lock:
                            srv._active_stream_cancels.pop(utt_id, None)
                            if not srv._active_stream_cancels:
                                srv.active_priority = None
                    wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "cancelled" if cancelled_flag else "ok",
                            "utterance_id": utt_id,
                            "priority": priority,
                            "preempted": False,
                            "barge_in_cancelled": cancelled_flag,
                            "abort_reason": "barge_in" if cancelled_flag else None,
                            "full_text": committed if cancelled_flag else full_text,
                            "chunks_count": len(emitted),
                            "chunks": emitted,
                            "ttft_ms": 8.0,
                            "first_chunk_text_ms": 9.5,
                            "first_audio_ready_ms": 21.0,
                            "total_generation_ms": 35.0,
                            "total_wall_ms": wall_ms,
                            "speedup_vs_full_wait": 1.8,
                        },
                    )
                    return

                if path == "/v1/glossary/delete":
                    entry_id = body.get("entry_id")
                    src_term = str(body.get("source_term") or "").strip().lower()
                    scope = body.get("scope")
                    deleted: list[str] = []
                    with srv._lock:
                        for eid, e in list(srv.glossary.items()):
                            if entry_id:
                                match = eid == str(entry_id)
                            elif src_term:
                                match = e["source_term"].strip().lower() == src_term and (
                                    not scope or e["scope"] == str(scope)
                                )
                            else:
                                match = False
                            if match:
                                del srv.glossary[eid]
                                deleted.append(eid)
                        total = len(srv.glossary)
                        scopes = sorted({e["scope"] for e in srv.glossary.values()})
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "deleted_count": len(deleted),
                            "deleted_ids": deleted,
                            "total_count": total,
                            "scopes": scopes,
                            "elapsed_ms": 0.2,
                        },
                    )
                    return

                if path == "/v1/translate":
                    src_text = str(body.get("text") or body.get("source_text") or "")
                    applied, hits = srv._apply_glossary(src_text, body.get("scopes"))
                    style_mode = str(body.get("style_mode") or "literal_clean")
                    translated = f"訳({applied})" if applied else ""
                    want_stream = bool(body.get("stream_tts"))
                    plan = srv.plan_stream_tts(translated or "…", 2, 2) if want_stream else []
                    utt_id = srv.next_utterance_id() if want_stream else ""
                    hud_evt = None
                    stream_summary = None
                    if body.get("emit_hud", want_stream):
                        hud_evt = srv.publish_hud_event(
                            "translate",
                            {
                                "source_text": src_text,
                                "committed_text": translated,
                                "style_mode": style_mode,
                                "emotion_hint": "warm",
                                "audio_meta": plan[0]["audio_meta"] if plan else None,
                            },
                        )
                    if plan:
                        stream_summary = srv.emit_stream_tts(
                            utt_id,
                            plan,
                            {
                                "source_text": src_text,
                                "style_mode": style_mode,
                                "emotion_hint": "warm",
                                "gaze_target_xy": hud_evt["gaze_target_xy"] if hud_evt else None,
                            },
                            bool(body.get("emit_hud", True)),
                        )
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "source_text": src_text,
                            "translated_text": translated,
                            "glossary_hits": hits,
                            "style_mode": style_mode,
                            "combined_lora_alpha": srv.combined_lora_alpha,
                            "priority": priority,
                            "hud_event_id": hud_evt["event_id"] if hud_evt else None,
                            "hud_event": hud_evt,
                            **({"stream_tts": stream_summary} if stream_summary else {}),
                            "total_wall_ms": 30.0,
                        },
                    )
                    return

                if path == "/v1/voice/duplex_step":
                    sid = str(body.get("session_id") or "voice_default")
                    chunk = str(body.get("override_stt_text") or "").strip()
                    is_end = bool(body.get("is_utterance_end", True))
                    reset = bool(body.get("reset", False))
                    with srv._lock:
                        if reset or sid not in srv._sessions:
                            srv._sessions[sid] = {"committed": "", "spoken_len": 0, "chunks": 0}
                        st = srv._sessions[sid]
                        st["chunks"] += 1
                        applied, _ = srv._apply_glossary(chunk, body.get("scopes"))
                        translated_chunk = f"訳({applied})" if applied else ""
                        if is_end and translated_chunk:
                            delta = ("" if not st["committed"] else " ") + translated_chunk
                            st["committed"] += delta
                            provisional = ""
                            tts_delta = delta.strip()
                        else:
                            # Commit first half on non-final or keep provisional cleanly without repeating
                            if translated_chunk and st["chunks"] >= 2:
                                delta = ("" if not st["committed"] else " ") + translated_chunk
                                st["committed"] += delta
                                provisional = ""
                                tts_delta = delta.strip()
                            else:
                                provisional = translated_chunk
                                tts_delta = ""
                        committed = st["committed"]
                    tts_obj = None
                    hud_evt = None
                    if body.get("speak_tts", True) and tts_delta:
                        audio_meta = {
                            "duration_ms": 120.0,
                            "voice_lang": "ja-JP",
                            "rms_envelope_50hz": [0.2, 0.6, 0.8, 0.3],
                            "viseme_peaks": [{"t_ms": 40, "level": 0.8, "viseme": "aa"}],
                        }
                        hud_evt = srv.publish_hud_event(
                            "live_caption",
                            {
                                "source_bbox": [200, 900, 800, 100],
                                "gaze_target_xy": [600, 950],
                                "committed_text": committed,
                                "provisional_text": provisional,
                                "tts_commit_delta": tts_delta,
                                "emotion_hint": "warm",
                                "audio_meta": audio_meta,
                            },
                        )
                        tts_obj = {"status": "ok", "text": tts_delta, "play_audio": bool(body.get("play_audio", False)), "rms_envelope_50hz": audio_meta["rms_envelope_50hz"], "viseme_peaks": audio_meta["viseme_peaks"]}
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "mode": body.get("mode", "session"),
                            "session_id": sid,
                            "committed_text": committed,
                            "provisional_text": provisional,
                            "tts_commit_delta": tts_delta,
                            "tts_spoken": bool(tts_obj),
                            "tts": tts_obj,
                            "hud_event_id": hud_evt["event_id"] if hud_evt else None,
                            "hud_event": hud_evt,
                            "total_wall_ms": 22.0,
                        },
                    )
                    return

                if path == "/v1/voice/capture/start":
                    srv.capture_active = True
                    self._send_json(HTTPStatus.OK, {"status": "ok", "capture_active": True, "source": body.get("source", "mic"), "play_audio": bool(body.get("play_audio", False))})
                    return

                if path == "/v1/voice/capture/stop":
                    srv.capture_active = False
                    self._send_json(HTTPStatus.OK, {"status": "ok", "capture_active": False, "segments_processed": 0})
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found", "path": path})

        return Handler
