"""v0.6.0 ストリーミング TTS リレー・Barge-In 割り込み・P2 プリエンプション・高速オフラインプローブ検証テスト。"""

from __future__ import annotations

import http.client
import json
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
_TESTS_DIR = _REPO_ROOT / "tests"
for _p in (str(_SRC_DIR), str(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _mock_engram_v05 import MockEngramV05Server  # noqa: E402
from reverie.config import ReverieConfig  # noqa: E402
from reverie.senses.win32_probe import WindowSnapshot  # noqa: E402
from reverie.server.daemon import ReverieDaemon  # noqa: E402


def _get_json(url: str, timeout: float = 5.0) -> dict[str, Any]:
    req = urllib.request.Request(url=url, method="GET", headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post_json(url: str, payload: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _wait_until(predicate: Any, timeout_sec: float = 2.0, poll_sec: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(poll_sec)
    return bool(predicate())


def _wait_for_relay_ready(mock: MockEngramV05Server, daemon: ReverieDaemon, timeout_sec: float = 2.0) -> None:
    """Mock 側の /v1/hud/events 登録と VoiceHudRelay 側の接続完了の両方を待つ。"""
    def _ready() -> bool:
        with mock._lock:
            has_sub = bool(mock._hud_subs)
        return has_sub and daemon.voice_relay.relay_stats.get("connects", 0) >= 1

    assert _wait_until(_ready, timeout_sec=timeout_sec), (
        f"SSE relay did not connect in time: stats={daemon.voice_relay.relay_stats}"
    )


def _find_unused_local_port() -> int:
    """ローカルで未使用のエフェメラルポート番号を取得して即座に解放する。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    assert port != 8080, "Unexpectedly allocated forbidden port 8080"
    return port


class _SSEReader:
    """ローカル SSE ストリーム (:18090/v1/events/stream) を背景スレッドで購読するヘルパー。"""

    def __init__(self, base_url: str, path: str = "/v1/events/stream") -> None:
        parts = urllib.parse.urlsplit(base_url)
        self.host = parts.hostname or "127.0.0.1"
        self.port = int(parts.port or 80)
        self.path = path
        self._lock = threading.Lock()
        self._events: list[tuple[str, dict[str, Any]]] = []
        self._error: BaseException | None = None
        self._connected = threading.Event()
        self._stop = threading.Event()
        self._conn: http.client.HTTPConnection | None = None
        self._thread = threading.Thread(target=self._run, name="test-sse-reader", daemon=True)

    def start(self, timeout_sec: float = 2.0) -> None:
        self._thread.start()
        assert self._connected.wait(timeout=timeout_sec), "SSE reader failed to connect in time"

    def _abort_socket(self) -> None:
        with self._lock:
            conn = self._conn
        if conn is not None and conn.sock is not None:
            try:
                conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.sock.close()
            except OSError:
                pass

    def stop(self, timeout_sec: float = 1.5) -> None:
        self._stop.set()
        self._abort_socket()
        if self._thread.is_alive():
            self._thread.join(timeout=timeout_sec)

    def events(self, event_type: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if event_type is None:
                return [dict(payload) for _, payload in self._events]
            return [
                dict(payload)
                for ev_name, payload in self._events
                if ev_name == event_type or payload.get("event_type") == event_type
            ]

    @property
    def error(self) -> BaseException | None:
        with self._lock:
            return self._error

    def _run(self) -> None:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=3.0)
        with self._lock:
            self._conn = conn
        resp: http.client.HTTPResponse | None = None
        try:
            conn.request(
                "GET",
                self.path,
                headers={"Accept": "text/event-stream", "Cache-Control": "no-cache"},
            )
            resp = conn.getresponse()
            if resp.status != 200:
                raise RuntimeError(f"Unexpected SSE HTTP status: {resp.status}")
            event_name = ""
            data_lines: list[str] = []
            while not self._stop.is_set():
                raw = resp.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line.startswith(":"):
                    # サーバーが購読登録を完了してから送る ': connected' を接続完了シグナルとする
                    self._connected.set()
                    continue
                if line == "":
                    if data_lines:
                        payload = json.loads("\n".join(data_lines))
                        if isinstance(payload, dict):
                            with self._lock:
                                self._events.append((event_name or str(payload.get("event_type") or ""), payload))
                    event_name = ""
                    data_lines = []
                    continue
                field, sep, value = line.partition(":")
                if sep and value.startswith(" "):
                    value = value[1:]
                if field == "event":
                    event_name = value
                elif field == "data":
                    data_lines.append(value)
        except Exception as exc:
            if not self._stop.is_set():
                with self._lock:
                    self._error = exc
        finally:
            self._connected.set()
            with self._lock:
                self._conn = None
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
            try:
                conn.close()
            except Exception:
                pass


def test_speak_stream_sse_chunk_relay_and_cevio_sanitization() -> None:
    """speak_stream の SSE チャンク欠落/重複ゼロ転送・CeVIO 無効化・P0 優先度・strict_silence 抑止を検証。"""
    with tempfile.TemporaryDirectory() as tmp:
        with MockEngramV05Server() as mock_engram:
            cfg = ReverieConfig.from_runtime_dir(
                tmp,
                port=0,
                engram_url=mock_engram.base_url,
            )
            daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=True)
            daemon.start()
            sse_reader = _SSEReader(daemon.base_url)
            try:
                _wait_for_relay_ready(mock_engram, daemon)
                sse_reader.start()

                resp = _post_json(
                    f"{daemon.base_url}/v1/sensory/speak_stream",
                    {
                        "prompt": "今日の進捗を2文で教えて",
                        "voice_hint": "CeVIO-Sato",
                        "play_audio": False,
                    },
                )
                assert resp["status"] == "ok", f"Unexpected speak_stream response: {resp}"
                chunks_count = int(resp["chunks_count"])
                assert chunks_count >= 2, f"Expected >=2 chunks, got {chunks_count}"
                assert float(resp["first_audio_ready_ms"]) > 0, (
                    f"Expected first_audio_ready_ms > 0, got {resp.get('first_audio_ready_ms')}"
                )
                utt_id = str(resp.get("utterance_id") or "")
                assert utt_id, "Expected non-empty utterance_id"

                # 上流モック側のサニタイズと P0 優先度ヘッダを確認
                with mock_engram._lock:
                    stream_calls = [c for c in mock_engram.calls if c["path"] == "/v1/voice/speak_stream"]
                assert len(stream_calls) == 1, f"Expected 1 upstream call, got {len(stream_calls)}"
                upstream_body = stream_calls[0]["body"]
                upstream_headers = stream_calls[0]["headers"]
                assert upstream_body.get("voice_hint") == "", (
                    f"Expected sanitized empty voice_hint, got {upstream_body.get('voice_hint')!r}"
                )
                assert "cevio" not in json.dumps(upstream_body, ensure_ascii=False).lower()
                assert upstream_headers.get("X-Engram-Priority") == "p0", (
                    f"Expected X-Engram-Priority=p0, got {upstream_headers.get('X-Engram-Priority')!r}"
                )

                # 全 tts_speech_chunk が :18090/v1/events/stream へ順序通り到着するのを待機
                def _all_chunks_arrived() -> bool:
                    evts = sse_reader.events("tts_speech_chunk")
                    return len(evts) >= chunks_count

                assert _wait_until(_all_chunks_arrived, timeout_sec=2.0), (
                    f"Timed out waiting for {chunks_count} SSE chunks; got {len(sse_reader.events('tts_speech_chunk'))}"
                )
                # もし重複フレームが続いていても検知できるよう短時間だけ待って再確認
                time.sleep(0.03)
                assert sse_reader.error is None, f"SSE reader encountered error: {sse_reader.error!r}"

                chunk_events = sse_reader.events("tts_speech_chunk")
                assert len(chunk_events) == chunks_count, (
                    f"Expected exactly {chunks_count} tts_speech_chunk events, got {len(chunk_events)}"
                )
                indices = [int(ev["chunk_index"]) for ev in chunk_events]
                assert indices == list(range(chunks_count)), f"Out-of-order or missing chunks: {indices}"
                assert len(set(indices)) == chunks_count, f"Duplicate chunk indices detected: {indices}"

                expected_committed = ""
                resp_chunks = resp["chunks"]
                for i, ev in enumerate(chunk_events):
                    assert ev["utterance_id"] == utt_id
                    delta = str(ev.get("tts_commit_delta") or "")
                    assert delta == resp_chunks[i]["text"], (
                        f"Chunk {i} delta mismatch: {delta!r} != {resp_chunks[i]['text']!r}"
                    )
                    expected_committed += delta
                    assert ev.get("committed_text") == expected_committed, (
                        f"Chunk {i} committed_text mismatch: {ev.get('committed_text')!r} != {expected_committed!r}"
                    )
                    if i == chunks_count - 1:
                        assert ev.get("is_final_chunk") is True
                    else:
                        assert ev.get("is_final_chunk") is False

                    audio_meta = ev.get("audio_meta")
                    assert isinstance(audio_meta, dict), f"Chunk {i} missing audio_meta"
                    assert isinstance(audio_meta.get("rms_envelope_50hz"), list) and audio_meta["rms_envelope_50hz"], (
                        f"Chunk {i} missing rms_envelope_50hz"
                    )
                    assert isinstance(audio_meta.get("viseme_peaks"), list) and audio_meta["viseme_peaks"], (
                        f"Chunk {i} missing viseme_peaks"
                    )

                # 最終チャンク到着後は発話中フラグが False に戻ること
                assert daemon.voice_relay.is_speaking_active() is False, (
                    "Expected is_speaking_active() to be False after final chunk"
                )

                # strict_silence + IMMERSIVE_LOCK 中の proactive speak_stream は抑止されること
                daemon.policy.update({"presence_mode": "strict_silence"}, persist=False)
                suppressed_resp = _post_json(
                    f"{daemon.base_url}/v1/sensory/speak_stream",
                    {
                        "prompt": "今何やってるの？",
                        "proactive": True,
                        "focus_state": "IMMERSIVE_LOCK",
                        "play_audio": False,
                    },
                )
                assert suppressed_resp["status"] == "suppressed", (
                    f"Expected suppressed status, got {suppressed_resp}"
                )
                with mock_engram._lock:
                    stream_calls_after = [c for c in mock_engram.calls if c["path"] == "/v1/voice/speak_stream"]
                assert len(stream_calls_after) == 1, "Suppressed proactive speak_stream must not call upstream"
            finally:
                sse_reader.stop()
                daemon.stop()


def test_barge_in_cancels_upstream_stream_and_clears_speaking_state() -> None:
    """stop_tts が上流 speak_stream を即時キャンセルし、発話状態をクリアすることを検証。"""
    with tempfile.TemporaryDirectory() as tmp:
        with MockEngramV05Server() as mock_engram:
            mock_engram.speak_stream_chunk_delay_sec = 0.25
            cfg = ReverieConfig.from_runtime_dir(
                tmp,
                port=0,
                engram_url=mock_engram.base_url,
            )
            daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=True)
            daemon.start()
            try:
                _wait_for_relay_ready(mock_engram, daemon)

                result_box: dict[str, Any] = {}
                error_box: list[BaseException] = []

                def _stream_worker() -> None:
                    try:
                        result_box["resp"] = _post_json(
                            f"{daemon.base_url}/v1/sensory/speak_stream",
                            {
                                "prompt": "今日の進捗を2文で教えて",
                                "play_audio": False,
                            },
                            timeout=5.0,
                        )
                    except BaseException as exc:  # pragma: no cover - 診断用
                        error_box.append(exc)

                worker = threading.Thread(target=_stream_worker, name="test-speak-stream-worker", daemon=True)
                worker.start()

                # チャンク 0 が SSE 経由で到着し発話中フラグが True になるまで待機（最大 0.35s）
                assert _wait_until(daemon.voice_relay.is_speaking_active, timeout_sec=0.35), (
                    "Expected is_speaking_active() to become True after chunk 0 arrived"
                )

                stop_resp = _post_json(f"{daemon.base_url}/v1/sensory/stop_tts", {})
                # stop_tts 完了直後に即座に発話中フラグが解除されていること
                assert daemon.voice_relay.is_speaking_active() is False, (
                    "Expected is_speaking_active() to be False immediately after stop_tts"
                )

                worker.join(timeout=2.0)
                assert not worker.is_alive(), "speak_stream worker thread did not finish after barge-in"
                assert not error_box, f"speak_stream worker raised error: {error_box[0]!r}"

                assert stop_resp["status"] == "ok", f"Unexpected stop_tts response: {stop_resp}"
                assert int(stop_resp.get("cancelled_utterances_count", 0)) >= 1, (
                    f"Expected cancelled_utterances_count >= 1, got {stop_resp}"
                )
                assert mock_engram.barge_in_abort_count >= 1, (
                    f"Expected barge_in_abort_count >= 1, got {mock_engram.barge_in_abort_count}"
                )

                stream_resp = result_box["resp"]
                assert stream_resp.get("barge_in_cancelled") is True or int(stream_resp.get("chunks_count", 99)) < 3, (
                    f"Expected stream to finish early due to barge-in, got {stream_resp}"
                )
                assert daemon.voice_relay.is_speaking_active() is False
            finally:
                daemon.stop()


def test_p2_priority_preemption_retry_and_fast_offline_probe() -> None:
    """P2 優先度のプリエンプション遅延リトライ（画面学習 / 睡眠統合）と高速オフラインプローブを検証。"""
    # Part A & B: オンライン Mock 環境で P2 優先度・プリエンプション・自動リトライを検証
    with tempfile.TemporaryDirectory() as tmp:
        with MockEngramV05Server() as mock_engram:
            cfg = ReverieConfig.from_runtime_dir(
                tmp,
                port=0,
                engram_url=mock_engram.base_url,
            )
            daemon = ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False)
            daemon.start()
            try:
                # --- Part A: Ambient Screen Learn P2 preemption -> deferred -> retry succeeds ---
                daemon.policy.update({"observation_mode": "ambient_screen_learn"}, persist=False)
                mock_engram.simulate_p2_preemption_count = 1
                daemon.screen_bridge.p2_retry_backoff_sec = 0.05
                daemon.probe.set_synthetic_snapshot(
                    WindowSnapshot(
                        hwnd=1001,
                        pid=4242,
                        foreground_exe="GameDemo.exe",
                        foreground_title="Star Odyssey",
                        idle_sec=5.0,
                        is_fullscreen_or_busy=False,
                        captured_at=time.time(),
                    )
                )

                first_tick = daemon.screen_bridge.run_ambient_screen_digest_tick(force=True)
                assert first_tick["status"] == "preempted_deferred", (
                    f"Expected preempted_deferred, got {first_tick}"
                )
                assert first_tick.get("preempted") is True
                with mock_engram._lock:
                    ocr_calls_1 = [c for c in mock_engram.calls if c["path"] == "/v1/perception/screen"]
                assert len(ocr_calls_1) == 1
                assert ocr_calls_1[0]["headers"].get("X-Engram-Priority") == "p2", (
                    f"Expected X-Engram-Priority=p2 on /v1/perception/screen, got {ocr_calls_1[0]['headers']}"
                )

                time.sleep(0.08)
                retry_tick = daemon.screen_bridge.run_ambient_screen_digest_tick(force=False)
                assert retry_tick["status"] == "ok", f"Expected retry ok, got {retry_tick}"
                assert retry_tick.get("db_recorded") is True

                # --- Part B: SleepConsolidator P2 priority + preemption retry ---
                daemon.db.record_or_extend_episode(
                    app_exe="GameDemo.exe",
                    window_title="Star Odyssey",
                    active_project="star_odyssey",
                    focus_state="MICRO_PAUSE",
                    delta_sec=120.0,
                    summary="Cleared beacon quest stage 1",
                    source_kind="window_dwell",
                )
                mock_engram.simulate_p2_preemption_count = 1
                daemon.sleep.p2_retry_backoff_sec = 0.05

                sleep_res = daemon.sleep.run_sleep_cycle()
                assert sleep_res["status"] == "ok", f"Expected sleep cycle ok after retry, got {sleep_res}"
                with mock_engram._lock:
                    compile_calls = [c for c in mock_engram.calls if c["path"] == "/v1/mods/compile"]
                assert len(compile_calls) >= 2, (
                    f"Expected at least 2 /v1/mods/compile calls (preempt + retry), got {len(compile_calls)}"
                )
                assert all(c["headers"].get("X-Engram-Priority") == "p2" for c in compile_calls), (
                    f"All /v1/mods/compile calls must carry X-Engram-Priority=p2: {compile_calls}"
                )
            finally:
                daemon.stop()

    # --- Part C: Fast offline probe (< 1.2s) ---
    unused_port = _find_unused_local_port()
    with tempfile.TemporaryDirectory() as offline_tmp:
        offline_cfg = ReverieConfig.from_runtime_dir(
            offline_tmp,
            port=0,
            engram_url=f"http://127.0.0.1:{unused_port}",
            fast_probe_timeout_sec=0.4,
        )
        offline_daemon = ReverieDaemon(
            offline_cfg,
            enable_background_loop=False,
            enable_sse_relay=False,
        )
        offline_daemon.start()
        try:
            t0 = time.perf_counter()
            status_resp = _get_json(f"{offline_daemon.base_url}/v1/status", timeout=3.0)
            elapsed = time.perf_counter() - t0
            assert elapsed < 1.2, f"Expected fast offline probe < 1.2s, got {elapsed:.3f}s"
            assert status_resp["status"] == "ok"
            assert status_resp["engram_online"] is False
            assert status_resp["scheduler"]["status"] == "offline_degraded"
            import reverie
            assert status_resp["version"] == reverie.__version__
        finally:
            offline_daemon.stop()


def test_engram_offline_circuit_breaker_and_recovery() -> None:
    """WP1 regression: offline background sync fast-skips via circuit breaker and recovers on force/chat."""
    import socket
    from reverie.memory.engram_client import EngramKernelClient

    # Find an unbound loopback port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]

    client = EngramKernelClient(
        base_url=f"http://127.0.0.1:{closed_port}",
        timeout_sec=1.0,
        fast_probe_timeout_sec=0.2,
        circuit_cooldown_sec=5.0,
    )
    assert client.is_circuit_open is False

    # First call trips the circuit breaker
    r1 = client.configure_mods_shelf(rescan=True)
    assert r1.get("offline_degraded") is True
    assert client.is_circuit_open is True

    # Subsequent 10 background calls must fast-skip in < 0.05s total (not 10 x 2s!)
    t0 = time.perf_counter()
    for _ in range(10):
        r_skip = client.configure_mods_shelf(rescan=True)
        assert r_skip.get("offline_degraded") is True
        assert r_skip.get("circuit_open") is True
    fast_elapsed = time.perf_counter() - t0
    assert fast_elapsed < 0.1, f"Circuit fast-skip too slow: {fast_elapsed:.3f}s"

    # Explicit reset clears the cooldown immediately
    client.reset_circuit()
    assert client.is_circuit_open is False

    # Recovery via live mock server using force=True health probe & chat_completions
    with MockEngramV05Server() as mock_engram:
        rec_client = EngramKernelClient(
            base_url=mock_engram.base_url,
            timeout_sec=2.0,
            fast_probe_timeout_sec=0.5,
            circuit_cooldown_sec=5.0,
        )
        # Artificially trip circuit then verify force=True & chat bypass and reset it
        rec_client._trip_circuit("simulated_offline")
        assert rec_client.is_circuit_open is True
        h_forced = rec_client.health(force=True)
        assert h_forced.get("offline_degraded") is not True
        assert rec_client.is_circuit_open is False

        rec_client._trip_circuit("simulated_offline_2")
        assert rec_client.is_circuit_open is True
        chat_res = rec_client.chat_completions([{"role": "user", "content": "ping"}])
        assert chat_res.get("offline_degraded") is not True
        assert rec_client.is_circuit_open is False


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    tests = [
        test_speak_stream_sse_chunk_relay_and_cevio_sanitization,
        test_barge_in_cancels_upstream_stream_and_clears_speaking_state,
        test_p2_priority_preemption_retry_and_fast_offline_probe,
        test_engram_offline_circuit_breaker_and_recovery,
    ]
    for fn in tests:
        fn()
    print(f"[PASS] test_v06_streaming_and_preemption.py ({len(tests)}/{len(tests)})")


if __name__ == "__main__":
    main()
