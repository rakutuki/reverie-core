"""engram-kernel-ai v0.5.0 のループバック HTTP API クライアント（純粋標準ライブラリ）。"""

from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


def sanitize_voice_hint(voice_hint: str) -> str:
    """CeVIO 系ボイス指定を無効化するサニタイザ。"""
    text = str(voice_hint or "")
    if "cevio" in text.lower():
        return ""
    return text


class EngramKernelClient:
    """engram-kernel-ai (:18080) と疎結合連携し、オフライン時は安全に縮退応答を返すクライアント。"""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:18080",
        timeout_sec: float = 30.0,
        fast_probe_timeout_sec: float = 0.8,
        circuit_cooldown_sec: float = 5.0,
    ) -> None:
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"Unsupported URL scheme in base_url: {parsed.scheme!r}")
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = max(0.5, float(timeout_sec))
        self.fast_probe_timeout_sec = max(0.1, float(fast_probe_timeout_sec))
        self.circuit_cooldown_sec = max(0.0, float(circuit_cooldown_sec))
        self.is_online: bool = False
        self._circuit_lock = threading.Lock()
        self._circuit_open_until: float = 0.0
        self._circuit_last_error: str = ""
        self._circuit_skipped_count: int = 0
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @property
    def is_circuit_open(self) -> bool:
        """オフライン高速スキップ用のサーキットブレーカーが開いているかを返す。"""
        with self._circuit_lock:
            return time.monotonic() < self._circuit_open_until

    def reset_circuit(self) -> None:
        """サーキットブレーカーのクールダウンを即時解除する。"""
        with self._circuit_lock:
            self._circuit_open_until = 0.0
            self._circuit_last_error = ""

    def _trip_circuit(self, error_text: str) -> None:
        if self.circuit_cooldown_sec <= 0.0:
            return
        with self._circuit_lock:
            self._circuit_open_until = time.monotonic() + self.circuit_cooldown_sec
            self._circuit_last_error = str(error_text or "offline_degraded")

    def _build_url(self, path: str, query: dict[str, Any] | None = None) -> str:
        url = f"{self.base_url}{path}"
        if query:
            filtered = {k: v for k, v in query.items() if v is not None}
            if filtered:
                url = f"{url}?{urllib.parse.urlencode(filtered)}"
        return url

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        priority: str | None = None,
        timeout_sec: float | None = None,
        bypass_circuit: bool = False,
    ) -> dict[str, Any]:
        if not bypass_circuit and self.circuit_cooldown_sec > 0.0:
            now = time.monotonic()
            with self._circuit_lock:
                if now < self._circuit_open_until:
                    self._circuit_skipped_count += 1
                    retry_after = round(max(0.0, self._circuit_open_until - now), 3)
                    last_err = self._circuit_last_error or "engram_circuit_open"
                    self.is_online = False
                    return {
                        "status": "offline_degraded",
                        "offline_degraded": True,
                        "circuit_open": True,
                        "retry_after_sec": retry_after,
                        "error": last_err,
                    }

        url = self._build_url(path, query=query)
        headers: dict[str, str] = {"Accept": "application/json"}
        body_payload = dict(payload) if payload is not None else None
        if priority is not None:
            prio = str(priority).strip().lower()
            if prio:
                headers["X-Engram-Priority"] = prio
                if body_payload is not None and not body_payload.get("priority"):
                    body_payload["priority"] = prio
        data: bytes | None = None
        if body_payload is not None:
            data = json.dumps(body_payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        eff_timeout = self.timeout_sec if timeout_sec is None else max(0.05, float(timeout_sec))
        req = urllib.request.Request(url=url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=eff_timeout) as resp:
                raw_bytes = resp.read()
                self.is_online = True
                self.reset_circuit()
                if not raw_bytes:
                    return {"status": "ok", "http_status": int(resp.status)}
                text = raw_bytes.decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    return {"status": "ok", "raw": text, "http_status": int(resp.status)}
                if isinstance(parsed, dict):
                    return parsed
                return {"status": "ok", "data": parsed, "http_status": int(resp.status)}
        except urllib.error.HTTPError as exc:
            self.is_online = True
            self.reset_circuit()
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                body = ""
            try:
                parsed_err = json.loads(body) if body else {}
            except json.JSONDecodeError:
                parsed_err = {"raw": body}
            if isinstance(parsed_err, dict):
                result = dict(parsed_err)
                result.setdefault("status", "error")
                result.setdefault("error", str(exc))
                result["http_status"] = int(exc.code)
                result["offline_degraded"] = False
                return result
            return {
                "status": "error",
                "http_status": int(exc.code),
                "error": str(exc),
                "raw": body,
                "offline_degraded": False,
            }
        except (
            urllib.error.URLError,
            OSError,
            TimeoutError,
            ConnectionError,
            http.client.HTTPException,
        ) as exc:
            self.is_online = False
            self._trip_circuit(str(exc))
            return {
                "status": "offline_degraded",
                "offline_degraded": True,
                "error": str(exc),
            }

    # --- ヘルス・ステータス ---

    def health(self, timeout_sec: float | None = None, *, force: bool = False) -> dict[str, Any]:
        eff_timeout = self.fast_probe_timeout_sec if timeout_sec is None else timeout_sec
        return self._request("GET", "/health", timeout_sec=eff_timeout, bypass_circuit=bool(force))

    def status(self, timeout_sec: float | None = None, *, force: bool = False) -> dict[str, Any]:
        eff_timeout = self.fast_probe_timeout_sec if timeout_sec is None else timeout_sec
        return self._request("GET", "/v1/status", timeout_sec=eff_timeout, bypass_circuit=bool(force))

    def scheduler_status(
        self, timeout_sec: float | None = None, *, force: bool = False
    ) -> dict[str, Any]:
        eff_timeout = self.fast_probe_timeout_sec if timeout_sec is None else timeout_sec
        return self._request(
            "GET", "/v1/scheduler/status", timeout_sec=eff_timeout, bypass_circuit=bool(force)
        )

    # --- 対話・推論 ---

    def chat_completions(
        self,
        messages: list[dict[str, Any]],
        persona: str | None = None,
        profile: str | None = None,
        ek_allow_upstream: bool = True,
        model: str | None = None,
        priority: str = "p1",
        max_new_tokens: int | None = None,
        temperature: float | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "messages": messages,
            "ek_allow_upstream": bool(ek_allow_upstream),
        }
        if persona is not None:
            body["persona"] = persona
        if profile is not None:
            body["profile"] = profile
        if model is not None:
            body["model"] = model
        if max_new_tokens is not None:
            body["max_tokens"] = int(max_new_tokens)
            body["max_new_tokens"] = int(max_new_tokens)
        if temperature is not None:
            body["temperature"] = float(temperature)
        return self._request(
            "POST",
            "/v1/chat/completions",
            payload=body,
            priority=priority,
            timeout_sec=timeout_sec,
            bypass_circuit=True,
        )

    # --- Mod Shelf / マウント / 2-Slot 制御 / コンパイル ---

    def get_mods_shelf(self) -> dict[str, Any]:
        return self._request("GET", "/v1/mods/shelf")

    def configure_mods_shelf(
        self,
        add_shelf_dir: str | None = None,
        shelf_dirs: list[str] | None = None,
        rescan: bool = False,
        auto_recall_enabled: bool | None = None,
        max_auto_mods: int | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"rescan": bool(rescan)}
        if add_shelf_dir is not None:
            body["add_shelf_dir"] = add_shelf_dir
        if shelf_dirs is not None:
            body["shelf_dirs"] = list(shelf_dirs)
        if auto_recall_enabled is not None:
            body["auto_recall_enabled"] = bool(auto_recall_enabled)
        if max_auto_mods is not None:
            body["max_auto_mods"] = int(max_auto_mods)
        return self._request("POST", "/v1/mods/shelf/config", payload=body)

    def mount_mod(self, path: str, activate: bool = True) -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/mods/mount",
            payload={"path": str(path), "activate": bool(activate)},
        )

    def unmount_mod(self, mod_id: str) -> dict[str, Any]:
        return self._request("POST", "/v1/mods/unmount", payload={"mod_id": mod_id})

    def pin_mod(self, mod_id: str, action: str = "pin") -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/mods/pin",
            payload={"mod_id": mod_id, "action": action},
        )

    def tune_mod(
        self,
        mod_id: str,
        alpha: float | None = None,
        cvec_weight: float | None = None,
        normalize_two_slot_budget: bool = False,
        target_budget: float = 1.0,
        persist: bool = False,
        reset_default: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "mod_id": mod_id,
            "normalize_two_slot_budget": bool(normalize_two_slot_budget),
            "target_budget": float(target_budget),
            "persist": bool(persist),
            "reset_default": bool(reset_default),
        }
        if alpha is not None:
            body["alpha"] = float(alpha)
        if cvec_weight is not None:
            body["cvec_weight"] = float(cvec_weight)
        return self._request("POST", "/v1/mods/tune", payload=body)

    def compile_mod(
        self,
        source_path: str | None = None,
        input_paths: list[str] | None = None,
        mod_id: str = "",
        display_name: str = "",
        out_dir: str = "",
        override_mode: str = "blend",
        mount: bool = False,
        register_to_shelf: bool = True,
        priority: str = "p2",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "mod_id": mod_id,
            "display_name": display_name,
            "out_dir": out_dir,
            "override_mode": override_mode,
            "mount": bool(mount),
            "register_to_shelf": bool(register_to_shelf),
        }
        if source_path is not None:
            body["source_path"] = str(source_path)
        if input_paths is not None:
            body["input_paths"] = [str(p) for p in input_paths]
        return self._request("POST", "/v1/mods/compile", payload=body, priority=priority)

    # --- 翻訳・動的用語集 ---

    def translate(
        self,
        text: str,
        source_lang: str = "auto",
        target_lang: str = "auto",
        scopes: list[str] | None = None,
        style_mode: str = "literal_clean",
        emit_hud: bool = False,
        stream_tts: bool = False,
        priority: str = "p1",
        play_audio: bool = False,
        voice_hint: str = "",
        rate: int = 0,
        **extra: Any,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "text": text,
            "source_lang": source_lang,
            "target_lang": target_lang,
            "style_mode": style_mode,
            "emit_hud": bool(emit_hud),
            "stream_tts": bool(stream_tts),
            "play_audio": bool(play_audio),
            "voice_hint": sanitize_voice_hint(voice_hint),
            "rate": int(rate),
        }
        if scopes is not None:
            body["scopes"] = list(scopes)
        body.update(extra)
        if "voice_hint" in body:
            body["voice_hint"] = sanitize_voice_hint(body["voice_hint"])
        return self._request("POST", "/v1/translate", payload=body, priority=priority, bypass_circuit=True)

    def translate_session(
        self,
        session_id: str,
        chunk_text: str,
        source_lang: str = "auto",
        target_lang: str = "ja",
        scopes: list[str] | None = None,
        is_utterance_end: bool = False,
        reset: bool = False,
        emit_hud: bool = False,
        **extra: Any,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "session_id": session_id,
            "chunk_text": chunk_text,
            "source_lang": source_lang,
            "target_lang": target_lang,
            "is_utterance_end": bool(is_utterance_end),
            "reset": bool(reset),
            "emit_hud": bool(emit_hud),
        }
        if scopes is not None:
            body["scopes"] = list(scopes)
        body.update(extra)
        return self._request("POST", "/v1/translate/session", payload=body)

    def list_glossary(self, scope: str | None = None) -> dict[str, Any]:
        query = {"scope": scope} if scope is not None else None
        return self._request("GET", "/v1/glossary", query=query)

    def upsert_glossary(self, entries: list[dict[str, Any]] | dict[str, Any]) -> dict[str, Any]:
        items = [entries] if isinstance(entries, dict) else list(entries)
        return self._request("POST", "/v1/glossary/upsert", payload={"entries": items})

    def delete_glossary(
        self,
        entry_id: str | None = None,
        source_term: str | None = None,
        scope: str | None = None,
        clear_scope: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"clear_scope": bool(clear_scope)}
        if entry_id is not None:
            body["entry_id"] = entry_id
        if source_term is not None:
            body["source_term"] = source_term
        if scope is not None:
            body["scope"] = scope
        return self._request("POST", "/v1/glossary/delete", payload=body)

    def export_glossary_aimod(
        self,
        scope: str,
        mod_id: str | None = None,
        display_name: str | None = None,
        out_dir: str | None = None,
        register_to_shelf: bool = True,
        mount: bool = False,
        priority: str = "p2",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "scope": scope,
            "register_to_shelf": bool(register_to_shelf),
            "mount": bool(mount),
        }
        if mod_id is not None:
            body["mod_id"] = mod_id
        if display_name is not None:
            body["display_name"] = display_name
        if out_dir is not None:
            body["out_dir"] = str(out_dir)
        return self._request("POST", "/v1/glossary/export_aimod", payload=body, priority=priority)

    # --- 空間画面認識・翻訳 ---

    def perception_windows(self, exclude_self: bool = True) -> dict[str, Any]:
        query = {"exclude_self": "1" if exclude_self else "0"}
        return self._request("GET", "/v1/perception/windows", query=query)

    def perception_screen(
        self,
        window_query: str = "foreground",
        ocr_lang: str = "auto",
        crop_bbox: list[int] | tuple[int, ...] | None = None,
        image_bmp_base64: str | None = None,
        exclude_self: bool = True,
        priority: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "window_query": window_query,
            "ocr_lang": ocr_lang,
            "exclude_self": bool(exclude_self),
        }
        if crop_bbox is not None:
            body["crop_bbox"] = list(crop_bbox)
        if image_bmp_base64 is not None:
            body["image_bmp_base64"] = image_bmp_base64
        body.update(extra)
        return self._request("POST", "/v1/perception/screen", payload=body, priority=priority)

    def perception_translate_query(
        self,
        window_query: str = "foreground",
        region_hint: str = "auto",
        speaker_hint: str = "",
        scopes: list[str] | None = None,
        target_lang: str = "ja",
        source_lang: str = "auto",
        style_mode: str = "literal_clean",
        emit_hud: bool = True,
        emotion_hint: str | None = None,
        ttl_ms: int = 8000,
        image_bmp_base64: str | None = None,
        stream_tts: bool = False,
        priority: str = "p0",
        play_audio: bool = False,
        voice_hint: str = "",
        rate: int = 0,
        **extra: Any,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "window_query": window_query,
            "region_hint": region_hint,
            "speaker_hint": speaker_hint,
            "target_lang": target_lang,
            "source_lang": source_lang,
            "style_mode": style_mode,
            "emit_hud": bool(emit_hud),
            "ttl_ms": int(ttl_ms),
            "stream_tts": bool(stream_tts),
            "play_audio": bool(play_audio),
            "voice_hint": sanitize_voice_hint(voice_hint),
            "rate": int(rate),
        }
        if scopes is not None:
            body["scopes"] = list(scopes)
        if emotion_hint is not None:
            body["emotion_hint"] = emotion_hint
        if image_bmp_base64 is not None:
            body["image_bmp_base64"] = image_bmp_base64
        body.update(extra)
        if "voice_hint" in body:
            body["voice_hint"] = sanitize_voice_hint(body["voice_hint"])
        return self._request(
            "POST", "/v1/perception/translate_query", payload=body, priority=priority, bypass_circuit=True
        )

    # --- HUD バス ---

    def hud_recent(self, limit: int = 20) -> dict[str, Any]:
        return self._request("GET", "/v1/hud/recent", query={"limit": int(limit)})

    def hud_publish(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/v1/hud/publish", payload=dict(payload))

    def hud_clear(self) -> dict[str, Any]:
        return self._request("POST", "/v1/hud/clear", payload={})

    # --- ローカル音声 STT / TTS / Duplex ---

    def voice_status(self, probe_voices: bool = False) -> dict[str, Any]:
        query = {"probe_voices": "1"} if probe_voices else None
        return self._request("GET", "/v1/voice/status", query=query)

    def voice_tts_speak(
        self,
        text: str,
        lang: str = "auto",
        play_audio: bool = False,
        emit_hud: bool = True,
        persona_id: str = "",
        speaker_label: str = "",
        emotion_hint: str = "",
        style_mode: str = "literal_clean",
        source_text: str = "",
        region_tag: str = "bottom-center",
        ttl_ms: int = 8000,
        voice_hint: str = "",
        rate: int = 0,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "text": text,
            "lang": lang,
            "play_audio": bool(play_audio),
            "emit_hud": bool(emit_hud),
            "persona_id": persona_id,
            "speaker_label": speaker_label,
            "emotion_hint": emotion_hint,
            "style_mode": style_mode,
            "source_text": source_text,
            "region_tag": region_tag,
            "ttl_ms": int(ttl_ms),
            "voice_hint": sanitize_voice_hint(voice_hint),
            "rate": int(rate),
        }
        return self._request("POST", "/v1/voice/tts/speak", payload=body, bypass_circuit=True)

    def voice_speak_stream(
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
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "persona_id": persona_id,
            "max_new_tokens": int(max_new_tokens),
            "temperature": float(temperature),
            "lang": lang,
            "voice_hint": sanitize_voice_hint(voice_hint),
            "rate": int(rate),
            "play_audio": bool(play_audio),
            "emit_hud": bool(emit_hud),
            "speaker_label": speaker_label,
            "region_tag": region_tag,
            "ttl_ms": int(ttl_ms),
        }
        if prompt is not None:
            body["prompt"] = prompt
        if messages is not None:
            body["messages"] = messages
        if system_prompt is not None:
            body["system_prompt"] = system_prompt
        if emotion_hint is not None:
            body["emotion_hint"] = emotion_hint
        if gaze_target_xy is not None:
            body["gaze_target_xy"] = list(gaze_target_xy)
        return self._request(
            "POST",
            "/v1/voice/speak_stream",
            payload=body,
            priority=priority,
            timeout_sec=timeout_sec,
            bypass_circuit=True,
        )

    def voice_tts_stop(self, muted: bool | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if muted is not None:
            body["muted"] = bool(muted)
        return self._request("POST", "/v1/voice/tts/stop", payload=body, bypass_circuit=True)

    def voice_duplex_step(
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
        scopes: list[str] | None = None,
        speak_tts: bool = True,
        play_audio: bool = False,
        emit_hud: bool = True,
        speaker_label: str = "",
        emotion_hint: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "session_id": session_id,
            "mode": mode,
            "source_lang": source_lang,
            "target_lang": target_lang,
            "style_mode": style_mode,
            "is_utterance_end": bool(is_utterance_end),
            "reset": bool(reset),
            "speak_tts": bool(speak_tts),
            "play_audio": bool(play_audio),
            "emit_hud": bool(emit_hud),
            "speaker_label": speaker_label,
            "emotion_hint": emotion_hint,
        }
        if override_stt_text is not None:
            body["override_stt_text"] = override_stt_text
        if audio_wav_base64 is not None:
            body["audio_wav_base64"] = audio_wav_base64
        if scopes is not None:
            body["scopes"] = list(scopes)
        return self._request("POST", "/v1/voice/duplex_step", payload=body)

    def voice_capture_start(
        self,
        source: str = "mic",
        session_id: str | None = None,
        source_lang: str = "auto",
        target_lang: str = "ja",
        style_mode: str = "literal_clean",
        speak_tts: bool = True,
        play_audio: bool = False,
        emit_hud: bool = True,
        scopes: list[str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "source": source,
            "source_lang": source_lang,
            "target_lang": target_lang,
            "style_mode": style_mode,
            "speak_tts": bool(speak_tts),
            "play_audio": bool(play_audio),
            "emit_hud": bool(emit_hud),
        }
        if session_id is not None:
            body["session_id"] = session_id
        if scopes is not None:
            body["scopes"] = list(scopes)
        return self._request("POST", "/v1/voice/capture/start", payload=body)

    def voice_capture_stop(self) -> dict[str, Any]:
        return self._request("POST", "/v1/voice/capture/stop", payload={})


__all__ = ["EngramKernelClient", "sanitize_voice_hint"]
