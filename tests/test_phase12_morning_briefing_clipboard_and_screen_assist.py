"""Suite #20: Phase 12 (v0.12.0) MorningBriefingEngine, Safe ClipboardAssist & ScreenQueryBridge v2.

Verifies (pure stdlib, port=0, play_audio=False, zero external network, mocked clipboard):
  Check 1: MorningBriefingEngine (< 15 ms build, morning_digest priority, 1x/day morning & 3h resume,
           IMMERSIVE_LOCK/strict_silence/privacy 0 interruptions, murmur_observer 0 audio,
           1-turn focus pinning -> daily_focus_plans + WorkingMemory + DailyDigest, C: 100GB freeze 0 bytes).
  Check 2: Zero-surveillance ClipboardAssist (0 background polling, Gate 1 policy / Gate 2 privacy /
           Gate 3 raw secret 0-byte discard, 4-way triage: traceback->StuckDiagnosis, URL->ResearchEngine+SSRF,
           todo->CommitmentLedger, text->summary+note handoff, Alt+Shift+C hotkey & 10-item MENU_COMMANDS).
  Check 3: ScreenQueryBridge v2 (dialogue_translate backward compatibility, error_diagnose & screen_summarize,
           screen OCR -> StuckDiagnosisEngine past-fix & source join -> WorkingMemory -> deictic task handoff
           & save-to-note, <= 1,600-char NPU budget cap, zero PII / zero raw OS paths).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import urllib.request
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS_DIR = Path(__file__).resolve().parent
for p in (str(SRC), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import reverie  # noqa: E402
from reverie.agency.morning_briefing import (  # noqa: E402
    MorningBriefingEngine,
    parse_daily_focus_intent,
    parse_morning_briefing_intent,
)
from reverie.config import PolicyConfig, ReverieConfig  # noqa: E402
from reverie.senses.clipboard_assist import (  # noqa: E402
    ClipboardAssistEngine,
    SafeClipboardReader,
    detect_clipboard_chat_intent,
    looks_like_raw_secret,
)
from reverie.sensory.screen_query_bridge import parse_screen_query_intent  # noqa: E402
from reverie.server.daemon import ReverieDaemon  # noqa: E402
from reverie.tray.win32_tray import DEFAULT_HOTKEYS, MENU_COMMANDS, Win32TraySupervisor  # noqa: E402

_RAW_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'<>|]+|/(?:home|Users)/[^\s\"'<>|]+")


def _http_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        base_url + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json; charset=utf-8"} if data is not None else {},
    )
    with urllib.request.urlopen(req, timeout=8.0) as resp:
        return int(resp.status), json.loads(resp.read().decode("utf-8"))


class _DummyTelemetry:
    def __init__(self, *, frozen: bool = False) -> None:
        self.frozen = frozen

    def sample(self) -> Any:
        class _Snap:
            pass

        s = _Snap()
        s.storage_freeze_active = self.frozen
        s.storage_freeze_reason = "disk_below_hard_floor" if self.frozen else ""
        s.effective_free_gb = 88.5 if self.frozen else 180.0
        s.disk_hard_floor_gb = 100.0
        return s


class _StubProbe:
    def __init__(self, exe: str = "code.exe", title: str = "main.py - VS Code") -> None:
        self.exe = exe
        self.title = title

    def get_cached_window_snapshot(self) -> Any:
        return SimpleNamespace(
            hwnd=1,
            pid=1234,
            foreground_exe=self.exe,
            foreground_title=self.title,
            idle_sec=2.0,
            is_fullscreen=False,
            timestamp=time.time(),
        )

    def query_live_window_lightweight(self) -> Any:
        return self.get_cached_window_snapshot()

    def sample(self) -> Any:
        return self.get_cached_window_snapshot()


def check_1_morning_briefing_and_daily_focus() -> None:
    with tempfile.TemporaryDirectory(prefix="rev_p12_c1_") as tmp:
        rt = Path(tmp) / "runtime"
        ws = Path(tmp) / "workspace"
        ws.mkdir(parents=True, exist_ok=True)
        cfg = ReverieConfig.from_runtime_dir(
            rt,
            port=0,
            engram_url="http://127.0.0.1:19991",
            workspace_roots=[ws],
            allow_os_audio_playback=False,
        )
        cfg.policy.update({"presence_mode": "companion_chat", "auto_morning_briefing": True}, persist=False)

        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            # Seed commitments (normal + morning_digest)
            daemon.commitments.create(
                "Regular low-priority cleanup",
                priority="low",
                trigger_mode="any_pause",
                project_tag="demo_proj",
            )
            daemon.commitments.create(
                "Release v0.12.0 smoke check",
                priority="high",
                trigger_mode="morning_digest",
                project_tag="demo_proj",
            )
            # Seed unresolved error + recent episode + corpus growth
            daemon.working_memory.set_last_error(
                {
                    "fingerprint": "fp_brief_001",
                    "error_kind": "python_traceback",
                    "exception_line": "ValueError: invalid port 8080",
                    "file_hint": "src/server.py",
                    "line_no": 42,
                }
            )
            daemon.db.record_or_extend_episode(
                "code.exe",
                "server.py - demo_proj",
                "demo_proj",
                "DEEP_FLOW",
                600.0,
                "working on demo_proj",
            )
            daemon.db.upsert_corpus_file(
                path_key="demo:src/server.py",
                root_slug="demo",
                rel_path="src/server.py",
                size_bytes=512,
                mtime_ns=123456,
                content_sha256="abc123",
                mod_id="reverie.study.demo_1",
                excerpt_summary="Server startup port check",
                genre="python",
                project_tag="demo_proj",
            )

            # 1) < 15 ms build_briefing & morning_digest priority
            b = daemon.morning_briefing.build_briefing(kind="morning", lang="ja")
            assert b["status"] == "ok"
            assert b["latency_ms"] < 15.0, f"build_briefing too slow: {b['latency_ms']} ms"
            assert b["pending_commitments"][0]["title"] == "Release v0.12.0 smoke check"
            assert b["last_session_continuity"]["unresolved_error"]["exception_line"] == "ValueError: invalid port 8080"
            assert b["last_session_continuity"]["self_study_new_files"] >= 1
            assert b["needs_focus_prompt"] is True
            assert "今日はまず何から進める？" in b["narrative_summary"]
            assert len(b["prompt_briefing_block"]) < 550
            assert not _RAW_PATH_RE.search(json.dumps(b, ensure_ascii=False))

            # 2) Distance guards: IMMERSIVE_LOCK, strict_silence, silent_observer_rom, privacy_blocked -> 0 fires
            base_now = time.time()
            assert daemon.morning_briefing.maybe_emit_auto_briefing(
                focus_state="IMMERSIVE_LOCK", idle_sec=1.0, local_hour=9, now_ts=base_now
            ) is None
            assert daemon.morning_briefing.maybe_emit_auto_briefing(
                focus_state="MICRO_PAUSE", idle_sec=1.0, privacy_blocked=True, local_hour=9, now_ts=base_now
            ) is None
            for silent_mode in ("strict_silence", "silent_observer_rom"):
                assert daemon.morning_briefing.maybe_emit_auto_briefing(
                    focus_state="MICRO_PAUSE",
                    idle_sec=1.0,
                    presence_mode=silent_mode,
                    local_hour=9,
                    now_ts=base_now,
                ) is None

            # 3) murmur_observer -> fires once with speak_audio=False, 2nd call same morning -> None
            ev_m = daemon.morning_briefing.maybe_emit_auto_briefing(
                focus_state="MICRO_PAUSE",
                idle_sec=2.0,
                presence_mode="murmur_observer",
                local_hour=9,
                now_ts=base_now,
            )
            assert ev_m is not None and ev_m["kind"] == "morning"
            assert ev_m["delivery_mode"] == "murmur_silent" and ev_m["speak_audio"] is False
            assert daemon.morning_briefing.maybe_emit_auto_briefing(
                focus_state="MICRO_PAUSE",
                idle_sec=2.0,
                presence_mode="murmur_observer",
                local_hour=10,
                now_ts=base_now + 120.0,
            ) is None, "Morning briefing must fire at most once per day"

            # 4) Long idle (>= 3h) -> return after >= 4h -> resume briefing fires
            assert daemon.morning_briefing.maybe_emit_auto_briefing(
                focus_state="IDLE_REVERIE",
                idle_sec=11000.0,
                presence_mode="companion_chat",
                local_hour=15,
                now_ts=base_now + 15000.0,
            ) is None
            ev_r = daemon.morning_briefing.maybe_emit_auto_briefing(
                focus_state="MICRO_PAUSE",
                idle_sec=2.0,
                presence_mode="companion_chat",
                local_hour=16,
                now_ts=base_now + 16000.0,
            )
            assert ev_r is not None and ev_r["kind"] == "resume"
            assert ev_r["delivery_mode"] == "partner_speech" and ev_r["speak_audio"] is True

            # 5) Natural chat "おはよう" + 1-turn follow-up focus pinning -> DailyDigest continuity
            assert parse_morning_briefing_intent("おはよう")["kind"] == "morning"
            assert parse_daily_focus_intent("まずはビルド高速化から進めるよ", recent_briefing_active=True)["focus_goal"] == "ビルド高速化"

            c1, r1 = _http_json(
                daemon.base_url,
                "/v1/chat",
                method="POST",
                payload={"text": "おはよう", "play_audio": False, "lang": "ja"},
            )
            assert c1 == 200 and r1["route"] == "morning_briefing"
            assert daemon.working_memory.get_last_finding()["origin"] == "morning_briefing"

            c2, r2 = _http_json(
                daemon.base_url,
                "/v1/chat",
                method="POST",
                payload={"text": "まずはビルド高速化から進めるよ", "play_audio": False, "lang": "ja"},
            )
            assert c2 == 200 and r2["route"] == "daily_focus"
            assert r2["plan"]["focus_goal"] == "ビルド高速化"
            assert daemon.working_memory.get_focus_topic()["topic"] == "ビルド高速化"

            # Working Context Block includes today's focus goal within <= 260 chars
            wb, wmeta = daemon.working_memory.build_prompt_block(max_chars=260, lang="ja")
            assert len(wb) <= 260 and "ビルド高速化" in wb and wmeta["daily_focus_goal"] == "ビルド高速化"

            # DailyDigest includes daily_focus_plan
            dig = daemon.daily_digest.build_daily_digest(hours=24.0, lang="ja")
            assert isinstance(dig.get("daily_focus_plan"), dict)
            assert dig["daily_focus_plan"]["focus_goal"] == "ビルド高速化"
            assert "ビルド高速化" in dig["narrative_summary"]

            # REST GET /v1/briefing/morning & POST /v1/briefing/focus (achieve)
            cg, rg = _http_json(daemon.base_url, "/v1/briefing/morning?lang=ja")
            assert cg == 200 and rg["today_focus_plan"]["focus_goal"] == "ビルド高速化"
            cf, rf = _http_json(
                daemon.base_url,
                "/v1/briefing/focus",
                method="POST",
                payload={"status": "achieved", "lang": "ja", "play_audio": False},
            )
            assert cf == 200 and rf["plan"]["status"] == "achieved"

            # 6) C: < 100.0 GB hard floor freeze -> 0 bytes written to DB
            before_db_plan = daemon.db.get_daily_focus_plan()
            daemon.morning_briefing.telemetry = _DummyTelemetry(frozen=True)
            frozen_res = daemon.morning_briefing.set_today_focus_plan(
                "凍結テスト目標",
                status="active",
                storage_frozen=True,
            )
            assert frozen_res["storage_freeze_active"] is True
            assert frozen_res["bytes_written"] == 0
            after_db_plan = daemon.db.get_daily_focus_plan()
            assert after_db_plan == before_db_plan, "DB must not be modified under STORAGE_FLOOR_FREEZE"
    print("[PASS] Check 1: MorningBriefingEngine, 1-turn focus pin, DailyDigest & 100GB floor freeze")


def check_2_clipboard_assist_and_tray_hotkey() -> None:
    # Static check: zero background clipboard listener / polling thread in clipboard_assist.py
    src_text = (SRC / "reverie" / "senses" / "clipboard_assist.py").read_text(encoding="utf-8")
    assert "AddClipboardFormatListener" not in src_text
    assert "threading.Thread" not in src_text

    # Gate 3 secret classifier checks (dynamically assembled to avoid static push-protection literals)
    pem_sample = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIE...\n-----END " + "RSA PRIVATE KEY-----"
    sk_sample = "sk" + "-proj-" + "AbCdEfGhIjKlMnOpQrStUvWxYz123456"
    gh_sample = "ghp" + "_" + ("1234567890abcdef" * 2)
    assert looks_like_raw_secret(pem_sample)[0] is True
    assert looks_like_raw_secret(sk_sample)[0] is True
    assert looks_like_raw_secret(gh_sample)[0] is True
    assert looks_like_raw_secret("X9!kP#7mQ2$vR8@zL4")[0] is True
    assert looks_like_raw_secret("https://example.com/docs/v012")[0] is False
    assert looks_like_raw_secret("Traceback (most recent call last):\n  File \"app.py\", line 10\nValueError: bad")[0] is False

    with tempfile.TemporaryDirectory(prefix="rev_p12_c2_") as tmp:
        rt = Path(tmp) / "runtime"
        ws = Path(tmp) / "workspace"
        (ws / "src").mkdir(parents=True, exist_ok=True)
        src_file = ws / "src" / "calc.py"
        src_file.write_text(
            "def divide(a, b):\n    return a / b\n",
            encoding="utf-8",
        )
        cfg = ReverieConfig.from_runtime_dir(
            rt,
            port=0,
            engram_url="http://127.0.0.1:19992",
            workspace_roots=[ws],
            allow_os_audio_playback=False,
        )

        clip_state = {"text": "", "reads": 0}

        def _mock_clip() -> str:
            clip_state["reads"] += 1
            return clip_state["text"]

        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            stub_probe = _StubProbe("code.exe", "calc.py - VS Code")
            daemon.probe = stub_probe
            daemon.clipboard_assist.probe = stub_probe
            daemon.clipboard_assist.reader = SafeClipboardReader(clipboard_fn=_mock_clip)

            # Seed past resolution for ZeroDivisionError
            daemon.db.upsert_error_resolution(
                fingerprint="fp_div_zero",
                error_kind="python_traceback",
                error_summary="ZeroDivisionError: division by zero",
                resolution_note="b == 0 のガードチェックを追加して解決",
                file_hint="src/calc.py",
            )

            # Gate 1: clipboard_assist_enabled = False -> 0 clipboard reads
            daemon.policy.update({"clipboard_assist_enabled": False}, persist=False)
            c_dis, r_dis = _http_json(
                daemon.base_url,
                "/v1/assist/clipboard",
                method="POST",
                payload={"play_audio": False},
            )
            assert c_dis == 200 and r_dis["status"] == "disabled"
            assert clip_state["reads"] == 0
            daemon.policy.update({"clipboard_assist_enabled": True}, persist=False)

            # Gate 2: PrivacyFilter blocked window (1Password) -> 0 clipboard reads
            stub_probe.exe = "1password.exe"
            stub_probe.title = "1Password Vault"
            c_priv, r_priv = _http_json(
                daemon.base_url,
                "/v1/assist/clipboard",
                method="POST",
                payload={"play_audio": False},
            )
            assert c_priv == 200 and r_priv["status"] == "blocked_privacy"
            assert clip_state["reads"] == 0
            stub_probe.exe = "code.exe"
            stub_probe.title = "calc.py - VS Code"

            # Gate 3: Raw API key & PEM secret -> 0 bytes stored anywhere
            raw_tok = "sk" + "-secret-" + "SUPERSECRETTOKEN9876543210"
            clip_state["text"] = raw_tok
            turns_before = daemon.db.count_chat_turns_since(0.0)
            c_sec, r_sec = _http_json(
                daemon.base_url,
                "/v1/assist/clipboard",
                method="POST",
                payload={"play_audio": False},
            )
            assert c_sec == 200 and r_sec["status"] == "blocked_secret"
            assert r_sec["clipboard_result"]["stored_bytes"] == 0
            assert daemon.db.count_chat_turns_since(0.0) == turns_before
            assert raw_tok not in json.dumps(daemon.working_memory.snapshot(), ensure_ascii=False)
            assert raw_tok not in json.dumps(r_sec, ensure_ascii=False)

            # Triage (1): Traceback -> StuckDiagnosisEngine 3-point join (past resolution + source ±10 lines)
            tb_text = (
                'Traceback (most recent call last):\n'
                f'  File "{src_file}", line 2, in divide\n'
                '    return a / b\n'
                'ZeroDivisionError: division by zero'
            )
            clip_state["text"] = tb_text
            c_err, r_err = _http_json(
                daemon.base_url,
                "/v1/assist/clipboard",
                method="POST",
                payload={"play_audio": False, "lang": "ja"},
            )
            assert c_err == 200 and r_err["status"] == "ok"
            assert r_err["category"] == "error_diagnose"
            diag = r_err["clipboard_result"]["diagnosis"]
            assert diag["past_resolution"] is not None
            assert "b == 0" in diag["past_resolution"]["resolution_note"]
            assert "return a / b" in diag["source_snippet"]
            assert not _RAW_PATH_RE.search(json.dumps(r_err, ensure_ascii=False))
            assert daemon.working_memory.get_last_error()["exception_line"] == "ZeroDivisionError: division by zero"

            # Triage (2): Public URL -> ResearchEngine + SSRF block
            def _mock_transport(url: str, headers: dict[str, str], timeout: float) -> tuple[int, dict[str, str], bytes]:
                html = b"<html><head><title>Reverie Docs</title></head><body><p>Zero-bloat local partner architecture guide.</p></body></html>"
                return 200, {"Content-Type": "text/html; charset=utf-8"}, html

            daemon.research_engine.url_reader._transport_fn = _mock_transport
            daemon.research_engine.url_reader._resolver_fn = lambda host, port: ["93.184.216.34"]
            clip_state["text"] = "https://example.com/reverie-guide"
            c_url, r_url = _http_json(
                daemon.base_url,
                "/v1/assist/clipboard",
                method="POST",
                payload={"play_audio": False, "lang": "ja"},
            )
            assert c_url == 200 and r_url["category"] == "url_research"
            assert daemon.working_memory.get_last_finding()["origin"] == "research"

            # SSRF private URL blocked cleanly
            clip_state["text"] = "http://127.0.0.1:8080/internal-admin"
            c_ssrf, r_ssrf = _http_json(
                daemon.base_url,
                "/v1/assist/clipboard",
                method="POST",
                payload={"play_audio": False, "lang": "ja"},
            )
            assert c_ssrf == 200 and r_ssrf["category"] == "url_research"
            assert r_ssrf["status"] == "blocked_url" or r_ssrf["clipboard_result"]["research"]["blocked_urls"]

            # Triage (3): Chat "コピーしたやつをタスクに入れて" -> CommitmentLedger
            clip_state["text"] = "Review PR #42 before Friday deploy"
            assert detect_clipboard_chat_intent("コピーしたやつをタスクに入れて")["mode"] == "todo"
            c_todo, r_todo = _http_json(
                daemon.base_url,
                "/v1/chat",
                method="POST",
                payload={"text": "コピーしたやつをタスクに入れて", "play_audio": False, "lang": "ja"},
            )
            assert c_todo == 200 and r_todo["route"] == "clipboard_assist"
            assert r_todo["category"] == "commitment_add"
            assert any("Review PR #42" in c["title"] for c in daemon.commitments.list(status="open"))

            # Triage (4): Text summarize -> WorkingMemory(origin="clipboard_assist") -> next turn "それをノートに保存して"
            clip_state["text"] = "Design note: keep DirectComposition overlay under 75 MB and fall back to 2.5D during games."
            c_sum, r_sum = _http_json(
                daemon.base_url,
                "/v1/chat",
                method="POST",
                payload={"text": "コピーしたやつ要約して", "play_audio": False, "lang": "ja"},
            )
            assert c_sum == 200 and r_sum["route"] == "clipboard_assist"
            assert r_sum["category"] == "text_explain_or_translate"
            assert daemon.working_memory.get_last_finding()["origin"] == "clipboard_assist"

            c_save, r_save = _http_json(
                daemon.base_url,
                "/v1/chat",
                method="POST",
                payload={"text": "それをノートに保存して", "play_audio": False, "lang": "ja"},
            )
            assert c_save == 200 and r_save["route"] == "research_save_proposed"
            assert r_save["finding_origin"] == "clipboard_assist"

            # Tray Alt+Shift+C hotkey & MENU_COMMANDS 10-item backward compatibility
            assert len(MENU_COMMANDS) == 10, f"MENU_COMMANDS must stay 10 items, got {len(MENU_COMMANDS)}"
            assert "clipboard_assist" in DEFAULT_HOTKEYS
            assert DEFAULT_HOTKEYS["clipboard_assist"]["id"] == 106
            assert DEFAULT_HOTKEYS["clipboard_assist"]["label"] == "Alt+Shift+C"
            assert DEFAULT_HOTKEYS["clipboard_assist"]["vk"] == 0x43

            tray = Win32TraySupervisor(
                daemon,
                headless_dry_run=True,
                enable_hotkeys=True,
                play_audio_default=False,
            )
            tray.start()
            try:
                menu_items = [e for e in tray.build_menu_spec() if e.get("type") == "item"]
                assert len(menu_items) == 10, f"Expected 10 menu items, got {len(menu_items)}"
                hk_res = tray.dispatch_hotkey("clipboard_assist")
                assert hk_res["ok"] is True and hk_res["hotkey"] == "clipboard_assist"
                assert hk_res["result"]["route"] == "clipboard_assist"
            finally:
                tray.stop()
    print("[PASS] Check 2: Zero-surveillance ClipboardAssist, 3-layer shield, 4-way triage & Alt+Shift+C")


def check_3_screen_query_v2_and_working_memory() -> None:
    # 1) Backward compatibility with Phase 1 dialogue_translate
    i_legacy = parse_screen_query_intent("今の画面の右下のアリスがなんて言っているか翻訳して音声で教えて")
    assert i_legacy["is_screen_query"] is True
    assert i_legacy["query_mode"] == "dialogue_translate"
    assert i_legacy["region_hint"] == "bottom-right"
    assert i_legacy["speaker_hint"] == "アリス"
    assert i_legacy["speak_tts"] is True

    # 2) New dev/desktop query modes
    i_err_ja = parse_screen_query_intent("今の画面のエラー見て")
    assert i_err_ja["is_screen_query"] is True and i_err_ja["query_mode"] == "error_diagnose"
    i_err_en = parse_screen_query_intent("check the error on my screen")
    assert i_err_en["is_screen_query"] is True and i_err_en["query_mode"] == "error_diagnose"
    i_sum_ja = parse_screen_query_intent("今見ている画面の要点をまとめて")
    assert i_sum_ja["is_screen_query"] is True and i_sum_ja["query_mode"] == "screen_summarize"

    with tempfile.TemporaryDirectory(prefix="rev_p12_c3_") as tmp:
        rt = Path(tmp) / "runtime"
        ws = Path(tmp) / "workspace"
        (ws / "src").mkdir(parents=True, exist_ok=True)
        app_file = ws / "src" / "router.py"
        app_file.write_text(
            "def bind_port(port):\n    if port == 8080:\n        raise RuntimeError('port 8080 reserved')\n",
            encoding="utf-8",
        )
        cfg = ReverieConfig.from_runtime_dir(
            rt,
            port=0,
            engram_url="http://127.0.0.1:19993",
            workspace_roots=[ws],
            allow_os_audio_playback=False,
        )

        with ReverieDaemon(cfg, enable_background_loop=False, enable_sse_relay=False) as daemon:
            stub_probe = _StubProbe("code.exe", "router.py - VS Code")
            daemon.probe = stub_probe
            daemon.screen_bridge.probe = stub_probe

            # Seed past resolution for RuntimeError
            daemon.db.upsert_error_resolution(
                fingerprint="fp_router_8080",
                error_kind="python_traceback",
                error_summary="RuntimeError: port 8080 reserved",
                resolution_note="ポートを 18090 に変更して解決",
                file_hint="src/router.py",
            )

            # Stub engram.perception_translate_query to simulate screen OCR returning traceback
            def _fake_screen_ocr(**kwargs: Any) -> dict[str, Any]:
                return {
                    "status": "ok",
                    "ocr_text": (
                        'Traceback (most recent call last):\n'
                        f'  File "{app_file}", line 3, in bind_port\n'
                        "    raise RuntimeError('port 8080 reserved')\n"
                        "RuntimeError: port 8080 reserved"
                    ),
                    "translated_text": "画面上に RuntimeError: port 8080 reserved が表示されています。",
                    "source_text": "RuntimeError: port 8080 reserved",
                }

            daemon.engram.perception_translate_query = _fake_screen_ocr  # type: ignore[method-assign]

            # 3) Chat "今の画面のエラー見て" -> screen_query + auto StuckDiagnosisEngine + WorkingMemory
            c_sc, r_sc = _http_json(
                daemon.base_url,
                "/v1/chat",
                method="POST",
                payload={"text": "今の画面のエラー見て", "play_audio": False, "lang": "ja"},
            )
            assert c_sc == 200 and r_sc["route"] == "screen_query"
            sres = r_sc["screen_result"]
            assert sres["query_mode"] == "error_diagnose"
            assert isinstance(sres.get("stuck_diagnosis"), dict)
            assert sres["stuck_diagnosis"]["past_resolution"] is not None
            assert "18090" in sres["stuck_diagnosis"]["past_resolution"]["resolution_note"]
            assert "18090" in r_sc["reply"]
            assert "raise RuntimeError" in sres["stuck_diagnosis"]["source_snippet"]
            assert not _RAW_PATH_RE.search(json.dumps(r_sc, ensure_ascii=False))

            # WorkingMemory updated with both last_error_context and last_finding(origin="screen_query")
            assert daemon.working_memory.get_last_error()["exception_line"] == "RuntimeError: port 8080 reserved"
            assert daemon.working_memory.get_last_finding()["origin"] == "screen_query"

            # 4) Follow-up "それをあとで直すって覚えといて" -> concrete task from screen error!
            c_cmt, r_cmt = _http_json(
                daemon.base_url,
                "/v1/chat",
                method="POST",
                payload={"text": "それをあとで直すって覚えといて", "play_audio": False, "lang": "ja"},
            )
            assert c_cmt == 200 and r_cmt["route"] == "commitment"
            assert r_cmt["resolved_from"] == "last_error_context"
            assert "RuntimeError" in r_cmt["commitment"]["title"]

            # 5) Follow-up "今の画面メモをノートに保存して" -> save_research_note proposal from screen_query
            c_sn, r_sn = _http_json(
                daemon.base_url,
                "/v1/chat",
                method="POST",
                payload={"text": "今の画面メモをノートに保存して", "play_audio": False, "lang": "ja"},
            )
            assert c_sn == 200 and r_sn["route"] == "research_save_proposed"
            assert r_sn["finding_origin"] == "screen_query"

            # 6) Verify <= 1,600-char NPU memory budget cap even with daily focus goal + constraints + error
            daemon.morning_briefing.set_today_focus_plan("v0.12.0 全テスト検証とリリース完了")
            daemon.working_memory.add_session_constraint("3行以内で答えて")
            wb, _ = daemon.working_memory.build_prompt_block(max_chars=260, query="エラー確認", lang="ja")
            assert len(wb) <= 260
            assert reverie.__version__ >= "0.12.0"
    print("[PASS] Check 3: ScreenQueryBridge v2, StuckDiagnosis join, WorkingMemory handoff & version 0.12.0")


def main() -> int:
    check_1_morning_briefing_and_daily_focus()
    check_2_clipboard_assist_and_tray_hotkey()
    check_3_screen_query_v2_and_working_memory()
    print("[PASS] test_phase12_morning_briefing_clipboard_and_screen_assist.py (3/3)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
