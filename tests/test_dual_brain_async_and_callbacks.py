"""非同期デュアルブレイン協調・P2 プリエンプション耐性・ターンテイキング完了報告ゲートのテスト。"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

_TESTS_DIR = Path(__file__).resolve().parent
_ROOT_DIR = _TESTS_DIR.parent
_SRC_DIR = _ROOT_DIR / "src"
for _p in (str(_SRC_DIR), str(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _mock_engram_v05 import MockEngramV05Server
from reverie.agency.dual_brain import classify_dual_brain_request, is_job_status_query
from reverie.config import ReverieConfig
from reverie.server.daemon import ReverieDaemon


def _http_get_json(url: str, timeout: float = 5.0) -> dict[str, Any]:
    req = urllib.request.Request(url=url, headers={"Accept": "application/json"}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_post_json(url: str, payload: dict[str, Any], timeout: float = 5.0) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _wait_for_job_states(
    daemon: ReverieDaemon,
    job_id: str,
    target_states: set[str],
    timeout_sec: float = 2.5,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        last = daemon.dual_brain.get_job(job_id)
        if last is not None and last.get("state") in target_states:
            return last
        time.sleep(0.03)
    raise AssertionError(f"Job {job_id} did not reach {sorted(target_states)} within {timeout_sec}s; last={last}")


def _wait_for_callback_ready(
    daemon: ReverieDaemon,
    job_id: str,
    timeout_sec: float = 2.5,
) -> dict[str, Any]:
    """ジョブが waiting_callback かつ callback_gate に積まれるまで待機する。"""
    deadline = time.monotonic() + timeout_sec
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        last = daemon.dual_brain.get_job(job_id)
        if (
            last is not None
            and last.get("state") == "waiting_callback"
            and job_id in daemon.dual_brain.callback_gate.pending_job_ids()
        ):
            return last
        time.sleep(0.03)
    raise AssertionError(
        f"Job {job_id} did not become callback-ready within {timeout_sec}s; "
        f"last={last}, pending={daemon.dual_brain.callback_gate.pending_job_ids()}"
    )


def _make_daemon(tmp_dir: str, engram_url: str) -> ReverieDaemon:
    cfg = ReverieConfig.from_runtime_dir(
        tmp_dir,
        engram_url=engram_url,
        port=0,
        workspace_roots=[Path(tmp_dir)],
    )
    return ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=True)


def test_immediate_ack_and_progress_aware_chat_without_blocking() -> None:
    """重作業依頼への即答 ACK と、裏ジョブ実行中の非ブロッキング雑談・進捗参照を検証する。"""
    heavy_cls = classify_dual_brain_request("裏でビルドログとエラー原因を詳しく洗っておいて")
    assert heavy_cls["needs_background_job"] is True, heavy_cls
    assert heavy_cls["job_kind"] == "log_analysis", heavy_cls

    casual_cls = classify_dual_brain_request("おはよう")
    assert casual_cls["needs_background_job"] is False, casual_cls

    status_text = "さっき頼んだ調査どうなった？"
    assert is_job_status_query(status_text) is True
    assert classify_dual_brain_request(status_text)["needs_background_job"] is False

    with tempfile.TemporaryDirectory() as tmp_dir:
        with MockEngramV05Server() as mock_engram:
            daemon = _make_daemon(tmp_dir, mock_engram.base_url)
            daemon.start()
            try:
                t0 = time.monotonic()
                ack_resp = _http_post_json(
                    f"{daemon.base_url}/v1/chat",
                    {
                        "text": "裏でビルドログのエラー原因を詳しく調査してまとめておいて",
                        "simulate_work_delay_sec": 0.8,
                        "play_audio": False,
                    },
                )
                elapsed = time.monotonic() - t0

                assert elapsed < 0.7, f"Expected immediate ACK (<0.7s), got {elapsed:.3f}s"
                assert ack_resp["route"] == "dual_brain_accepted", ack_resp
                job_id = ack_resp.get("job_id")
                assert isinstance(job_id, str) and job_id, ack_resp
                assert isinstance(ack_resp.get("ack_reply"), str) and ack_resp["ack_reply"].strip(), ack_resp
                assert isinstance(ack_resp.get("reply"), str) and ack_resp["reply"].strip(), ack_resp

                # ジョブ実行中に通常の雑談がブロックされず応答すること
                casual_resp = _http_post_json(
                    f"{daemon.base_url}/v1/chat",
                    {"text": "今ちょっと休憩してるよ", "play_audio": False},
                )
                assert casual_resp["route"] == "chat", casual_resp
                assert casual_resp.get("status") == "ok", casual_resp

                # ジョブ実行中の進捗確認で system メッセージへ進捗スニペットが注入されること
                progress_resp = _http_post_json(
                    f"{daemon.base_url}/v1/chat",
                    {"text": status_text, "play_audio": False},
                )
                assert progress_resp["route"] == "chat", progress_resp
                assert progress_resp.get("status") == "ok", progress_resp

                with mock_engram._lock:
                    calls = list(mock_engram.calls)
                progress_call = None
                for call in reversed(calls):
                    if call.get("path") != "/v1/chat/completions":
                        continue
                    msgs = (call.get("body") or {}).get("messages") or []
                    if any(
                        m.get("role") == "user" and status_text in str(m.get("content") or "")
                        for m in msgs
                    ):
                        progress_call = call
                        break
                assert progress_call is not None, "Expected upstream /v1/chat/completions call for progress query"
                sys_msgs = [
                    str(m.get("content") or "")
                    for m in (progress_call["body"].get("messages") or [])
                    if m.get("role") == "system"
                ]
                assert sys_msgs, progress_call
                combined_sys = "\n".join(sys_msgs)
                assert job_id in combined_sys, combined_sys
                assert "裏ジョブ:" in combined_sys, combined_sys

                # GET /v1/jobs で対象ジョブが一覧に現れること
                jobs_listing = _http_get_json(f"{daemon.base_url}/v1/jobs")
                assert jobs_listing["status"] == "ok", jobs_listing
                listed_ids = {j["job_id"] for j in jobs_listing.get("jobs") or []}
                assert job_id in listed_ids, listed_ids

                # ワーカー完了後、save_research_note の推奨アクションが付与されること
                done_job = _wait_for_job_states(
                    daemon,
                    job_id,
                    {"waiting_callback", "completed"},
                    timeout_sec=2.5,
                )
                rec = done_job.get("recommended_action")
                assert isinstance(rec, dict), done_job
                assert rec.get("action_kind") == "save_research_note", rec
                assert rec.get("status") == "proposed", rec
                assert rec.get("action_id") and rec.get("approval_token"), rec
            finally:
                daemon.stop()


def test_tier3_npu_p2_slice_survives_p0_preemption_and_completes() -> None:
    """ゲーム検知時の Tier-3 npu_p2_slice 自動選択・P0 プリエンプション再試行完走・クリーン停止を検証する。"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        with MockEngramV05Server() as mock_engram:
            mock_engram.auto_game_detected = ["GodotGame.exe"]
            mock_engram.simulate_p2_preemption_count = 2

            daemon = _make_daemon(tmp_dir, mock_engram.base_url)
            daemon.dual_brain.p2_retry_backoff_sec = 0.05
            daemon.start()
            try:
                enq = _http_post_json(
                    f"{daemon.base_url}/v1/jobs/enqueue",
                    {"query": "裏でエラーログを調査して", "focus_state": "IMMERSIVE_LOCK"},
                )
                job_id = enq.get("job_id")
                assert isinstance(job_id, str) and job_id, enq

                done_job = _wait_for_job_states(
                    daemon,
                    job_id,
                    {"waiting_callback", "completed"},
                    timeout_sec=3.0,
                )
                assert done_job["worker_tier"] == "npu_p2_slice", done_job
                assert done_job["preempt_yield_count"] >= 2, done_job
                assert done_job["state"] in ("waiting_callback", "completed"), done_job
                assert isinstance(done_job.get("result_summary"), str) and done_job["result_summary"].strip(), done_job

                with mock_engram._lock:
                    p2_calls = [
                        c
                        for c in mock_engram.calls
                        if c.get("path") in ("/v1/chat/completions", "/v1/voice/speak_stream")
                        and c.get("priority") == "p2"
                    ]
                assert len(p2_calls) >= 3, f"Expected >=3 p2 generation calls, got {len(p2_calls)}"
            finally:
                daemon.stop()
            assert daemon.dual_brain.registry.alive_thread_count() == 0


def test_turn_taking_callback_gate_holds_during_speech_and_respects_strict_silence() -> None:
    """VAD・発話中・ターン間隔のホールド制御と strict_silence での無音カード配信を検証する。"""
    with tempfile.TemporaryDirectory() as tmp_dir:
        with MockEngramV05Server() as mock_engram:
            daemon = _make_daemon(tmp_dir, mock_engram.base_url)
            daemon.dual_brain.callback_gate.min_turn_gap_sec = 0.15
            daemon.start()
            try:
                # Part A: VAD / TTS 発話中 / 発話直後はホールドし、無音間隔経過後に音声付きで配信
                enq_a = _http_post_json(
                    f"{daemon.base_url}/v1/jobs/enqueue",
                    {"query": "裏でワークスペースのメモを調査して", "focus_state": "MICRO_PAUSE"},
                )
                job_id_a = enq_a["job_id"]
                _wait_for_callback_ready(daemon, job_id_a, timeout_sec=2.5)

                # Case 1: VAD アクティブ中はホールド
                r_vad = _http_post_json(
                    f"{daemon.base_url}/v1/jobs/poll_callbacks",
                    {"vad_active": True, "play_audio": False},
                )
                assert r_vad["delivered"] == [], r_vad
                assert r_vad["pending_callbacks"] >= 1, r_vad

                # Case 2: TTS 発話中はホールド
                daemon.voice_relay.mark_speaking_started("utt_busy", ttl_sec=5.0)
                r_tts = _http_post_json(
                    f"{daemon.base_url}/v1/jobs/poll_callbacks",
                    {"vad_active": False, "play_audio": False},
                )
                assert r_tts["delivered"] == [], r_tts
                assert r_tts["pending_callbacks"] >= 1, r_tts

                # Case 3: 発話終了直後（min_turn_gap_sec 未満）はホールド、経過後に配信
                daemon.voice_relay.mark_speaking_finished("utt_busy")
                r_gap = _http_post_json(
                    f"{daemon.base_url}/v1/jobs/poll_callbacks",
                    {"vad_active": False, "play_audio": False},
                )
                assert r_gap["delivered"] == [], r_gap
                assert r_gap["pending_callbacks"] >= 1, r_gap

                time.sleep(0.18)
                r_fire = _http_post_json(
                    f"{daemon.base_url}/v1/jobs/poll_callbacks",
                    {"vad_active": False, "play_audio": False},
                )
                assert len(r_fire["delivered"]) == 1, r_fire
                cb_a = r_fire["delivered"][0]
                assert cb_a["job_id"] == job_id_a, cb_a
                assert cb_a["tts_spoken"] is True, cb_a
                assert cb_a["silent_card_only"] is False, cb_a
                assert daemon.dual_brain.get_job(job_id_a)["state"] == "completed"

                recent_events = daemon.event_bus.recent(limit=50)
                sse_a = [
                    e
                    for e in recent_events
                    if e.get("type") == "job_completed_callback" and e.get("job_id") == job_id_a
                ]
                assert sse_a, f"Expected job_completed_callback SSE event for {job_id_a}"
                assert sse_a[-1]["tts_spoken"] is True, sse_a[-1]
                assert sse_a[-1]["silent_card_only"] is False, sse_a[-1]

                # Part B: strict_silence では TTS を一切呼ばず HUD カードのみ配信
                pol_resp = _http_post_json(
                    f"{daemon.base_url}/v1/policy",
                    {"presence_mode": "strict_silence"},
                )
                assert pol_resp["policy"]["presence_mode"] == "strict_silence", pol_resp
                tts_before = mock_engram.tts_call_count

                enq_b = _http_post_json(
                    f"{daemon.base_url}/v1/jobs/enqueue",
                    {"query": "裏で比較レポートをまとめて", "focus_state": "MICRO_PAUSE"},
                )
                job_id_b = enq_b["job_id"]
                _wait_for_callback_ready(daemon, job_id_b, timeout_sec=2.5)

                r_silent = _http_post_json(
                    f"{daemon.base_url}/v1/jobs/poll_callbacks",
                    {"vad_active": False, "play_audio": False},
                )
                assert len(r_silent["delivered"]) == 1, r_silent
                cb_b = r_silent["delivered"][0]
                assert cb_b["job_id"] == job_id_b, cb_b
                assert cb_b["silent_card_only"] is True, cb_b
                assert cb_b["tts_spoken"] is False, cb_b
                assert mock_engram.tts_call_count == tts_before, (
                    f"Expected zero TTS calls under strict_silence: before={tts_before}, after={mock_engram.tts_call_count}"
                )
                job_b = daemon.dual_brain.get_job(job_id_b)
                assert job_b is not None and job_b["state"] == "completed", job_b
                assert job_b["silent_card_only"] is True, job_b
            finally:
                daemon.stop()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    tests = [
        test_immediate_ack_and_progress_aware_chat_without_blocking,
        test_tier3_npu_p2_slice_survives_p0_preemption_and_completes,
        test_turn_taking_callback_gate_holds_during_speech_and_respects_strict_silence,
    ]
    for fn in tests:
        fn()
    print(f"[PASS] test_dual_brain_async_and_callbacks.py ({len(tests)}/{len(tests)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
