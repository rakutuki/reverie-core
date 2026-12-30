"""音声 / HUD リレー (Track 1-C)。

- 全二重音声ステップ・TTS 発声・割り込み停止を engram (:18080) へ中継し、`hud_event` を重複排除して HUD へ転送する。
- 自前スレッドの SSE クライアントで `/v1/hud/events` を購読し、`HudOverlayEvent` を欠落なく
  `publish_event_cb(event_type, payload)` へ流す。`close()` はソケットを shutdown して数百 ms 内に停止する。
依存は Python 標準ライブラリのみ。
"""

from __future__ import annotations

import copy
import http.client
import json
import socket
import threading
import time
from collections import deque
from typing import Any, Callable
from urllib.parse import urlsplit

from reverie.avatar.lipsync_synth import synthesize_text_lipsync_50hz
from reverie.memory.engram_client import sanitize_voice_hint

__all__ = ["VoiceHudRelay"]

_SUPPRESS_FOCUS = ("IMMERSIVE_LOCK", "DEEP_FLOW")
_HUD_PATH = "/v1/hud/events"
_CONNECT_TIMEOUT_SEC = 0.35
_IDLE_READ_TIMEOUT_SEC = 60.0
_RECONNECT_DELAY_SEC = 0.25
_MAX_LINE = 1 << 20
_SKIP_SSE_EVENTS = {"ping", "heartbeat", "keepalive", "keep-alive"}


class VoiceHudRelay:
    def __init__(self, policy: Any, engram: Any, presence_engine: Any, publish_event_cb: Callable[..., Any]) -> None:
        self.policy = policy
        self.engram = engram
        self.presence_engine = presence_engine
        self.publish_event_cb = publish_event_cb

        self._seen_lock = threading.Lock()
        self._seen_order: deque[str] = deque()
        self._seen_ids: set[str] = set()
        self._seen_max = 256

        self._state_lock = threading.Lock()
        self._speak_lock = threading.Lock()
        self._active_utterances: dict[str, float] = {}
        self._last_speech_end_mono: float = 0.0
        self._vad_active: bool = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._conn: http.client.HTTPConnection | None = None
        self._last_event_id: str = ""
        self._stats = {"connects": 0, "events": 0, "published": 0, "duplicates": 0, "errors": 0}

    # ------------------------------------------------------------------
    # 発話状態トラッキング
    # ------------------------------------------------------------------
    @property
    def last_speech_end_mono(self) -> float:
        with self._speak_lock:
            return self._last_speech_end_mono

    @property
    def vad_active(self) -> bool:
        with self._speak_lock:
            return self._vad_active

    def set_vad_active(self, active: bool) -> None:
        with self._speak_lock:
            self._vad_active = bool(active)

    def mark_speaking_started(self, utterance_id: str, ttl_sec: float = 10.0) -> None:
        uid = str(utterance_id or "").strip()
        if not uid:
            return
        now = time.monotonic()
        deadline = now + max(0.5, float(ttl_sec))
        with self._speak_lock:
            self._active_utterances[uid] = deadline

    def mark_speaking_finished(self, utterance_id: str | None = None) -> None:
        now = time.monotonic()
        with self._speak_lock:
            if utterance_id is None or utterance_id == "":
                self._active_utterances.clear()
            else:
                self._active_utterances.pop(str(utterance_id), None)
            self._last_speech_end_mono = now

    def is_speaking_active(self, now_mono: float | None = None) -> bool:
        now = time.monotonic() if now_mono is None else float(now_mono)
        with self._speak_lock:
            expired = [uid for uid, deadline in self._active_utterances.items() if deadline <= now]
            for uid in expired:
                self._active_utterances.pop(uid, None)
            return bool(self._active_utterances)

    def _track_tts_chunk(self, hud_event: dict[str, Any]) -> None:
        utterance_id = str(hud_event.get("utterance_id") or "").strip()
        if not utterance_id:
            return
        is_final = bool(hud_event.get("is_final_chunk", False))
        now = time.monotonic()
        if is_final:
            with self._speak_lock:
                self._active_utterances.pop(utterance_id, None)
                self._last_speech_end_mono = now
            return
        audio_meta = hud_event.get("audio_meta")
        raw_dur = audio_meta.get("duration_ms") if isinstance(audio_meta, dict) else None
        if raw_dur is None:
            raw_dur = hud_event.get("duration_ms")
        try:
            duration_ms = float(raw_dur) if raw_dur is not None else 0.0
        except (TypeError, ValueError):
            duration_ms = 0.0
        deadline = now + max(8.0, duration_ms / 1000.0 + 3.0)
        with self._speak_lock:
            self._active_utterances[utterance_id] = deadline

    # ------------------------------------------------------------------
    # 重複排除 / 公開
    # ------------------------------------------------------------------
    def _mark_new(self, event_id: Any) -> bool:
        """未見の event_id なら登録して True。event_id が無ければ常に True。"""
        if event_id is None or event_id == "":
            return True
        key = str(event_id)
        with self._seen_lock:
            if key in self._seen_ids:
                return False
            self._seen_ids.add(key)
            self._seen_order.append(key)
            while len(self._seen_order) > self._seen_max:
                self._seen_ids.discard(self._seen_order.popleft())
        return True

    def _ensure_50hz_lipsync(self, hud_event: dict[str, Any], fallback_text: str = "") -> dict[str, Any]:
        """Ensure TTS HUD events carry a valid 50 Hz 5-vowel `audio_meta` envelope."""
        evt_type = str(hud_event.get("event_type") or "")
        if evt_type not in ("tts_speech_chunk", "tts_speech"):
            return hud_event
        meta = hud_event.get("audio_meta")
        has_env = isinstance(meta, dict) and isinstance(meta.get("rms_envelope_50hz"), list) and len(meta["rms_envelope_50hz"]) > 0
        if has_env:
            return hud_event
        txt = str(
            hud_event.get("tts_commit_delta")
            or hud_event.get("committed_text")
            or hud_event.get("speech_text")
            or hud_event.get("text")
            or fallback_text
            or ""
        ).strip()
        if not txt:
            return hud_event
        synth = synthesize_text_lipsync_50hz(txt)
        merged_meta = dict(meta) if isinstance(meta, dict) else {}
        merged_meta["sample_rate_hz"] = synth["sample_rate_hz"]
        merged_meta["rms_envelope_50hz"] = synth["rms_envelope_50hz"]
        if not merged_meta.get("viseme_peaks"):
            merged_meta["viseme_peaks"] = synth["viseme_peaks"]
        if not merged_meta.get("duration_ms"):
            merged_meta["duration_ms"] = synth["duration_ms"]
        enriched = dict(hud_event)
        enriched["audio_meta"] = merged_meta
        return enriched

    def _publish_hud(self, hud_event: Any, default_type: str = "hud_event", fallback_text: str = "") -> bool:
        if not isinstance(hud_event, dict):
            return False
        event_type = str(hud_event.get("event_type") or default_type)
        dedup_key: Any = hud_event.get("event_id")
        if event_type == "tts_speech_chunk":
            utterance_id = hud_event.get("utterance_id")
            chunk_index = hud_event.get("chunk_index")
            if utterance_id and chunk_index is not None:
                dedup_key = f"tts_chunk::{utterance_id}::{chunk_index}"
        if not self._mark_new(dedup_key):
            self._stats["duplicates"] += 1
            return False
        enriched = self._ensure_50hz_lipsync(hud_event, fallback_text=fallback_text)
        if event_type in ("tts_speech_chunk", "tts_speech"):
            self._track_tts_chunk(enriched)
        try:
            self.publish_event_cb(event_type, enriched)
            self._stats["published"] += 1
        except Exception:
            self._stats["errors"] += 1
            return False
        return True

    def _suppress_reason(self) -> str:
        mode = getattr(self.policy, "presence_mode", "")
        if mode in ("silent_observer_rom", "murmur_observer"):
            return mode
        return "strict_silence"

    def _suppressed(self, explicit: bool, focus_state: str) -> bool:
        if explicit:
            return False
        mode = getattr(self.policy, "presence_mode", "")
        if mode in ("silent_observer_rom", "murmur_observer"):
            return True
        return mode == "strict_silence" and focus_state in _SUPPRESS_FOCUS

    # ------------------------------------------------------------------
    # 音声 API
    # ------------------------------------------------------------------
    def voice_step(
        self,
        session_id: str = "voice_default",
        override_stt_text: str | None = None,
        audio_wav_base64: str | None = None,
        mode: str = "session",
        source_lang: str = "auto",
        target_lang: str = "ja",
        style_mode: str = "literal_clean",
        is_utterance_end: bool = True,
        reset: bool = False,
        scopes: Any = None,
        speak_tts: bool = True,
        play_audio: bool = False,
        emit_hud: bool = True,
        speaker_label: str = "",
        emotion_hint: str = "",
        focus_state: str = "MICRO_PAUSE",
        explicit_session: bool = True,
    ) -> dict[str, Any]:
        tts_suppressed = False
        suppress_reason = ""
        if speak_tts and self._suppressed(explicit_session, focus_state):
            speak_tts = False
            tts_suppressed = True
            suppress_reason = self._suppress_reason()
        try:
            resp = self.engram.voice_duplex_step(
                session_id=session_id,
                override_stt_text=override_stt_text,
                audio_wav_base64=audio_wav_base64,
                mode=mode,
                source_lang=source_lang,
                target_lang=target_lang,
                style_mode=style_mode,
                is_utterance_end=is_utterance_end,
                reset=reset,
                scopes=scopes,
                speak_tts=speak_tts,
                play_audio=play_audio,
                emit_hud=emit_hud,
                speaker_label=speaker_label,
                emotion_hint=emotion_hint,
            )
        except Exception as exc:
            return {"status": "offline_degraded", "error": f"{type(exc).__name__}: {exc}", "tts_suppressed": tts_suppressed}
        result = dict(resp) if isinstance(resp, dict) else {"status": "ok", "response": resp}
        if tts_suppressed:
            result["tts_suppressed"] = True
            result.setdefault("suppress_reason", suppress_reason or "strict_silence")
        self._publish_hud(result.get("hud_event"))
        return result

    def speak(
        self,
        text: str,
        lang: str = "auto",
        play_audio: bool = False,
        emit_hud: bool = True,
        focus_state: str = "MICRO_PAUSE",
        proactive: bool = False,
        **extra: Any,
    ) -> dict[str, Any]:
        if proactive and self._suppressed(False, focus_state):
            return {"status": "suppressed", "reason": self._suppress_reason()}
        if "voice_hint" in extra:
            extra = dict(extra)
            extra["voice_hint"] = sanitize_voice_hint(extra["voice_hint"])
        try:
            resp = self.engram.voice_tts_speak(
                text=text, lang=lang, play_audio=play_audio, emit_hud=emit_hud, **extra
            )
        except Exception as exc:
            return {"status": "offline_degraded", "error": f"{type(exc).__name__}: {exc}"}
        result = dict(resp) if isinstance(resp, dict) else {"status": "ok", "response": resp}
        if emit_hud and not result.get("offline_degraded") and str(result.get("status", "")).lower() not in ("offline_degraded", "error"):
            hud_evt = result.get("hud_event")
            if isinstance(hud_evt, dict):
                normalized = dict(hud_evt)
                normalized.setdefault("committed_text", text)
                normalized.setdefault("speech_text", text)
                if normalized.get("event_type") == "tts_speech":
                    # Preserve event_id for SSE deduplication while ensuring 50Hz lip-sync consumers receive tts_speech_chunk
                    normalized["event_type"] = "tts_speech_chunk"
                    normalized.setdefault("is_final_chunk", True)
                    normalized.setdefault("chunk_index", 0)
                self._publish_hud(normalized, default_type="tts_speech_chunk", fallback_text=text)
            else:
                raw_env = result.get("rms_envelope_50hz")
                raw_peaks = result.get("viseme_peaks")
                if isinstance(raw_env, list) and len(raw_env) > 0:
                    audio_meta: dict[str, Any] = {
                        "sample_rate_hz": 50,
                        "duration_ms": float(result.get("duration_ms") or len(raw_env) * 20),
                        "rms_envelope_50hz": raw_env,
                        "viseme_peaks": raw_peaks if isinstance(raw_peaks, list) else [],
                    }
                else:
                    audio_meta = synthesize_text_lipsync_50hz(text)
                fallback_evt: dict[str, Any] = {
                    "event_type": "tts_speech_chunk",
                    "event_id": result.get("hud_event_id") or f"tts_speak_{int(time.monotonic_ns())}",
                    "chunk_index": 0,
                    "is_final_chunk": True,
                    "committed_text": text,
                    "speech_text": text,
                    "tts_commit_delta": text,
                    "emotion_hint": extra.get("emotion_hint") or "warm",
                    "audio_meta": audio_meta,
                    "play_audio": bool(play_audio),
                }
                self._publish_hud(fallback_evt, default_type="tts_speech_chunk", fallback_text=text)
        return result

    def speak_stream(
        self,
        prompt: str | None = None,
        messages: list[dict[str, Any]] | None = None,
        system_prompt: str | None = None,
        persona_id: str = "",
        max_new_tokens: int = 160,
        temperature: float = 0.0,
        priority: str = "p0",
        lang: str = "auto",
        voice_hint: str = "",
        rate: int = 0,
        play_audio: bool = False,
        emit_hud: bool = True,
        speaker_label: str = "",
        emotion_hint: str | None = None,
        gaze_target_xy: list[int] | None = None,
        region_tag: str = "bottom-center",
        ttl_ms: int = 8000,
        focus_state: str = "MICRO_PAUSE",
        proactive: bool = False,
    ) -> dict[str, Any]:
        if proactive and self._suppressed(False, focus_state):
            return {"status": "suppressed", "reason": self._suppress_reason(), "tts_spoken": False}
        safe_voice_hint = sanitize_voice_hint(voice_hint)
        try:
            resp = self.engram.voice_speak_stream(
                prompt=prompt,
                messages=messages,
                system_prompt=system_prompt,
                persona_id=persona_id,
                max_new_tokens=max_new_tokens,
                temperature=temperature,
                priority=priority,
                lang=lang,
                voice_hint=safe_voice_hint,
                rate=rate,
                play_audio=play_audio,
                emit_hud=emit_hud,
                speaker_label=speaker_label,
                emotion_hint=emotion_hint,
                gaze_target_xy=gaze_target_xy,
                region_tag=region_tag,
                ttl_ms=ttl_ms,
            )
        except Exception as exc:
            return {"status": "offline_degraded", "error": f"{type(exc).__name__}: {exc}"}
        result = dict(resp) if isinstance(resp, dict) else {"status": "ok", "response": resp}
        self._publish_hud(result.get("hud_event"))
        # Fallback delivery for any chunk missed during upstream SSE reconnect (strictly deduped by utterance_id+chunk_index)
        if emit_hud and isinstance(result.get("chunks"), list) and result.get("utterance_id"):
            utt_id = str(result.get("utterance_id") or "")
            committed_acc = ""
            for raw_ch in result["chunks"]:
                if not isinstance(raw_ch, dict):
                    continue
                delta_txt = str(raw_ch.get("text") or "")
                committed_acc += delta_txt
                ch_evt: dict[str, Any] = {
                    "event_type": "tts_speech_chunk",
                    "utterance_id": utt_id,
                    "chunk_index": raw_ch.get("chunk_index", 0),
                    "is_final_chunk": bool(raw_ch.get("is_final_chunk", False)),
                    "committed_text": committed_acc,
                    "tts_commit_delta": delta_txt,
                    "audio_meta": raw_ch.get("audio_meta"),
                    "emotion_hint": emotion_hint or "warm",
                    "gaze_target_xy": gaze_target_xy,
                    "region_tag": region_tag,
                    "speaker_label": speaker_label,
                    "persona_id": persona_id,
                    "ttl_ms": ttl_ms,
                }
                self._publish_hud(ch_evt, default_type="tts_speech_chunk")
        return result

    def stop_tts(
        self,
        muted: bool | None = None,
        app_exe: str = "",
        focus_state: str = "MICRO_PAUSE",
        record_barge_in: bool = True,
        emit_stop_event: bool = True,
        reason: str = "user_stop",
    ) -> dict[str, Any]:
        self.mark_speaking_finished()
        try:
            resp = self.engram.voice_tts_stop(muted=muted)
            result = dict(resp) if isinstance(resp, dict) else {"status": "ok", "response": resp}
        except Exception as exc:
            result = {"status": "offline_degraded", "error": f"{type(exc).__name__}: {exc}"}
        recorded = False
        if record_barge_in and app_exe and self.presence_engine is not None:
            try:
                self.presence_engine.record_engagement(
                    app_exe=app_exe,
                    focus_state=focus_state,
                    category="casual_checkin",
                    engaged=False,
                    outcome="barge_in",
                )
                recorded = True
            except Exception:
                recorded = False
        result["barge_in_recorded"] = recorded
        if emit_stop_event:
            try:
                self.publish_event_cb(
                    "tts_stop",
                    {
                        "reason": str(reason or "user_stop"),
                        "muted": muted,
                        "barge_in_recorded": recorded,
                    },
                )
            except Exception:
                pass
        return result

    def capture_start(self, **kwargs: Any) -> dict[str, Any]:
        try:
            resp = self.engram.voice_capture_start(**kwargs)
            return dict(resp) if isinstance(resp, dict) else {"status": "ok", "response": resp}
        except Exception as exc:
            return {"status": "offline_degraded", "error": f"{type(exc).__name__}: {exc}"}

    def capture_stop(self) -> dict[str, Any]:
        try:
            resp = self.engram.voice_capture_stop()
            return dict(resp) if isinstance(resp, dict) else {"status": "ok", "response": resp}
        except Exception as exc:
            return {"status": "offline_degraded", "error": f"{type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------------
    # SSE リレー
    # ------------------------------------------------------------------
    @property
    def is_running(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive() and not self._stop_event.is_set())

    @property
    def relay_stats(self) -> dict[str, int]:
        return dict(self._stats)

    def start_relay(self) -> bool:
        """リレースレッドを起動する (既に稼働中なら何もしない)。"""
        with self._state_lock:
            t = self._thread
            if t is not None and t.is_alive():
                if not self._stop_event.is_set():
                    return True
                # 停止処理中: 短時間だけ終了を待つ
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.0)
            if t.is_alive():
                return False
        with self._state_lock:
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run, name="reverie-hud-relay", daemon=True)
            self._thread.start()
        return True

    def _abort_connection(self) -> None:
        """ブロック中の read を起こすため、アクティブなソケットを shutdown/close する。"""
        with self._state_lock:
            conn = self._conn
        if conn is None:
            return
        sock = getattr(conn, "sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def stop_relay(self, timeout_sec: float = 1.0) -> bool:
        self._stop_event.set()
        self._abort_connection()
        t = self._thread
        if t is None or t is threading.current_thread():
            return True
        t.join(timeout=max(0.0, timeout_sec))
        if t.is_alive():
            # 接続途中だった場合の取りこぼし対策で再度中断を試みる
            self._abort_connection()
            t.join(timeout=0.2)
        return not t.is_alive()

    def close(self) -> None:
        self.stop_relay(timeout_sec=1.0)

    def _endpoint(self) -> tuple[str, str, int, str]:
        base = str(getattr(self.engram, "base_url", "") or "http://127.0.0.1:18080")
        parts = urlsplit(base if "://" in base else f"http://{base}")
        scheme = parts.scheme or "http"
        host = parts.hostname or "127.0.0.1"
        port = parts.port or (443 if scheme == "https" else 80)
        prefix = (parts.path or "").rstrip("/")
        return scheme, host, port, prefix + _HUD_PATH

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._connect_and_stream()
            except Exception:
                if not self._stop_event.is_set():
                    self._stats["errors"] += 1
            if self._stop_event.wait(_RECONNECT_DELAY_SEC):
                break

    def _connect_and_stream(self) -> None:
        scheme, host, port, path = self._endpoint()
        if scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(host, port, timeout=_CONNECT_TIMEOUT_SEC)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=_CONNECT_TIMEOUT_SEC)
        with self._state_lock:
            self._conn = conn
        resp: http.client.HTTPResponse | None = None
        try:
            if self._stop_event.is_set():
                return
            conn.connect()
            if self._stop_event.is_set():
                return
            headers = {"Accept": "text/event-stream", "Cache-Control": "no-cache"}
            if self._last_event_id:
                headers["Last-Event-ID"] = self._last_event_id
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            if resp.status != 200 or self._stop_event.is_set():
                return
            self._stats["connects"] += 1
            # 以降は stop 時の shutdown で read を起こす。タイムアウトは長めのアイドル検知のみ。
            if conn.sock is not None:
                conn.sock.settimeout(_IDLE_READ_TIMEOUT_SEC)
            self._read_frames(resp)
        finally:
            with self._state_lock:
                self._conn = None
            try:
                if resp is not None:
                    resp.close()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass

    def _read_frames(self, resp: http.client.HTTPResponse) -> None:
        event_name = ""
        event_id = ""
        data_lines: list[str] = []
        while not self._stop_event.is_set():
            raw = resp.readline(_MAX_LINE)
            if not raw:
                return  # EOF -> 再接続
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line == "":
                if data_lines or event_name:
                    self._dispatch_frame(event_id, event_name, "\n".join(data_lines))
                if event_id:
                    self._last_event_id = event_id
                event_name, data_lines = "", []
                event_id = ""
                continue
            if line.startswith(":"):
                continue
            field, sep, value = line.partition(":")
            if sep and value.startswith(" "):
                value = value[1:]
            if field == "id":
                event_id = value
            elif field == "event":
                event_name = value
            elif field == "data":
                data_lines.append(value)

    def _dispatch_frame(self, sse_id: str, sse_event: str, data: str) -> None:
        if sse_event.lower() in _SKIP_SSE_EVENTS or not data.strip():
            return
        try:
            parsed = json.loads(data)
        except (ValueError, TypeError):
            self._stats["errors"] += 1
            return
        if not isinstance(parsed, dict):
            return
        payload = copy.deepcopy(parsed)
        if "event_id" not in payload and isinstance(payload.get("hud_event"), dict):
            payload = copy.deepcopy(payload["hud_event"])
        # SSE ヘッダ側の情報でのみ欠落フィールドを補完 (既存フィールドは一切改変しない)
        if sse_id and not payload.get("event_id"):
            payload["event_id"] = sse_id
        if sse_event and not payload.get("event_type"):
            payload["event_type"] = sse_event
        self._stats["events"] += 1
        self._publish_hud(payload, default_type=sse_event or "hud_event")
