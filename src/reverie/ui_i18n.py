"""Zero-dependency bilingual (`ja` <-> `en`) UI localization & persistent preferences for reverie-core.

Shared across:
  - Native Desktop Partner GUI (`src/reverie/gui/native_gui.py`)
  - Win32 System Tray Supervisor (`src/reverie/tray/win32_tray.py`)
  - Resident HTTP/SSE Daemon `/v1/ui/prefs` (`src/reverie/server/daemon.py`)
  - 2.5D `/avatar` Stage & Web `/hud`

Uses Python stdlib only (`ctypes`, `json`, `locale`, `os`, `pathlib`, `sys`, `uuid`).
"""

from __future__ import annotations

import ctypes
import json
import locale
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Mapping

SUPPORTED_LANGS: tuple[str, ...] = ("ja", "en")
DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
UI_PREFS_FILENAME = "ui_prefs.json"

STRINGS: dict[str, dict[str, str]] = {
    "ja": {
        # Window & header
        "app_title": "Reverie Partner Console — 常駐パートナー管理",
        "brand_title": "reverie-core",
        "brand_subtitle": "ネイティブ常駐パートナー GUI",
        "lang_toggle_btn": "日本語 | EN",
        "btn_open_avatar": "🎭 2.5D アバターを開く",
        "status_loading": "起動中 / LOADING",
        "status_paired": "連携稼働中 / PAIRED ONLINE",
        "status_standalone": "単体モード / STANDALONE",
        "status_offline": "停止中 / OFFLINE",
        "boot_banner_connecting": "Reverie デーモン (:18090) へ接続中... {elapsed:.1f}秒",
        "boot_banner_engram_loading": "Reverie 準備完了 · Brain (:18080) NPU ロード待ち... {elapsed:.1f}秒",
        "boot_banner_standalone": "単体モード稼働中 (:18090) · engram 未起動でも 50Hz 口パクデモ利用可",
        "boot_banner_offline": "Reverie デーモンが停止中です。",
        "btn_start_daemon": "デーモンを起動",
        "pill_paired_detail": "連携稼働中 · {url} · Brain: {device} · {profile}",
        "pill_standalone_detail": "単体モード · {url} · 50Hz デモ利用可",
        "pill_loading_detail": "起動中 · Brain (:18080) NPU ロード中... {elapsed:.1f}秒",
        "footer_tray_note": "ウィンドウを閉じてもタスクトレイ常駐は継続します（UIメモリ 0 MB へ完全解放）",
        "footer_port_info": "ローカル接続: {url} · ブラウザ不要ネイティブ GUI",
        # Tabs
        "tab_partner": "相棒・プレゼンス",
        "tab_jobs": "裏調査・安全アクション",
        "tab_memory": "記憶・Mod管理",
        "tab_privacy": "プライバシー・診断",
        # Tab 1: Partner & Presence
        "sec_presence": "プレゼンス距離感モード (Presence Policy)",
        "mode_adaptive": "自動寄り添い (Adaptive)",
        "mode_companion": "対話モード (Companion)",
        "mode_silent": "集中サイレント (Strict Silence)",
        "lbl_presence_info": "現在状態: {focus} · プロジェクト: {project} · 観測: {obs}",
        "sec_quick_chat": "クイック対話 (POST /v1/chat)",
        "chat_placeholder": "話しかける・画面質問・用語登録（Enter で送信）...",
        "btn_send": "送信",
        "chat_sending": "応答を取得中...",
        "chat_welcome": "Reverie ネイティブ管理画面へようこそ。ブラウザを開かずにすぐ会話やデモ操作ができます。",
        "sec_quick_actions": "音声・2.5D アバター操作",
        "btn_demo_lipsync": "50Hz 口パクデモ発話",
        "btn_screen_ask": "画面に質問 (Alt+Shift+Q)",
        "btn_stop_tts": "発話停止 (Alt+Shift+X)",
        "lbl_avatar_outfit": "衣装:",
        "lbl_avatar_emotion": "表情デモ:",
        "btn_avatar_apply": "アバター適用",
        "lbl_avatar_status": "描画: {mode} · 衣装: {outfit} · 省電力12fps: {power}",
        "val_on": "有効",
        "val_off": "通常",
        # Tab 2: Async Jobs & Agency
        "sec_jobs": "System-2 バックグラウンド裏調査ジョブ",
        "lbl_job_query": "調査依頼:",
        "btn_job_enqueue": "裏ジョブ投入",
        "btn_job_cancel": "選択をキャンセル",
        "btn_refresh": "更新",
        "col_job_id": "ジョブ ID",
        "col_job_kind": "種別",
        "col_job_state": "状態",
        "col_job_summary": "内容・要約",
        "sec_agency": "提案・承認アクション (Level-2 Approved Actions)",
        "col_act_id": "ID",
        "col_act_kind": "種別",
        "col_act_status": "状態",
        "col_act_summary": "概要",
        "btn_act_approve": "承認して実行",
        "btn_act_rollback": "ロールバック",
        "sec_log_watcher": "ビルドログ監視 (BuildLogWatcher)",
        "btn_add_log": "ログを追加",
        "lbl_watched_logs": "監視中ログ: {count}件 · 検知エラー: {errors}件",
        # Tab 3: Memory & Mods
        "sec_mods": "管理下 .aimod カートリッジ (ModGovernor Vault)",
        "col_mod_id": "Mod ID",
        "col_mod_tier": "ライフサイクル",
        "col_mod_dist": "公開区分",
        "col_mod_size": "サイズ",
        "btn_mod_trash": "ゴミ箱へ移動",
        "btn_mod_restore": "ゴミ箱から復元",
        "btn_sleep_run": "睡眠記憶結晶化を実行",
        "lbl_vault_info": "Vault: {used_mb} MB · 空きディスク: {free_gb} GB ({tier}) · ゴミ箱: {trash}件",
        "sec_glossary": "動的用語集クイック登録 (Glossary)",
        "lbl_gl_src": "原語:",
        "lbl_gl_tgt": "訳語:",
        "lbl_gl_scope": "スコープ:",
        "btn_gl_add": "用語を登録",
        "col_gl_src": "原語",
        "col_gl_tgt": "訳語",
        "col_gl_scope": "スコープ",
        # Tab 4: Privacy & Status
        "sec_privacy": "可変プライバシー境界 & 一時委任アンロック (TTL)",
        "lbl_unlock_scope": "対象カテゴリ:",
        "btn_unlock_15m": "15分 一時解錠",
        "btn_unlock_60m": "60分 一時解錠",
        "btn_revoke_unlocks": "一時解錠を取消",
        "lbl_unlock_status": "有効な一時解錠: {summary} · 保護遮断回数: {blocked}",
        "val_none": "なし（全保護有効）",
        "sec_diag": "システム診断 & ホットキー状態",
        "lbl_diag_ram": "常駐メモリ: {ram_mb} MB · Brain (:18080): {brain}",
        "lbl_diag_hotkeys": "ホットキー (Alt+Shift+R/Q/X/A): {status}",
        "btn_open_hud": "Web HUD (/hud) を開く",
        # Generic messages
        "msg_action_ok": "完了しました",
        "msg_select_row": "一覧から項目を選択してください。",
        "msg_enter_text": "テキストを入力してください。",
        "msg_enter_glossary": "原語と訳語の両方を入力してください。",
        "msg_daemon_launched": "Reverie トレイ常駐デーモンを起動しました...",
        "msg_offline_err": "Reverie デーモン (:18090) に接続できません。",
        # Tray menu labels & tooltip
        "tray_open_gui": "Reverie 管理画面を開く",
        "tray_open_avatar": "2.5D アバターステージを開く (/avatar)",
        "tray_open_hud": "Web HUD を開く (/hud)",
        "tray_presence_adaptive": "プレゼンス: 自動寄り添い (Adaptive)",
        "tray_presence_companion": "プレゼンス: 対話モード (Companion)",
        "tray_presence_silent": "プレゼンス: 集中サイレント (Silent)",
        "tray_screen_ask": "画面に質問 (Alt+Shift+Q)",
        "tray_barge_in": "発話停止 / Barge-In (Alt+Shift+X)",
        "tray_sleep_consolidate": "睡眠記憶結晶化を実行",
        "tray_revoke_unlocks": "プライバシー一時解錠を取消",
        "tray_lang_toggle": "表示言語: 日本語 ⇄ English",
        "tray_exit": "Reverie を終了",
        "tray_tip": "Reverie パートナー常駐 (:{port})",
    },
    "en": {
        # Window & header
        "app_title": "Reverie Partner Console — Resident Partner Control",
        "brand_title": "reverie-core",
        "brand_subtitle": "Native Resident Partner GUI",
        "lang_toggle_btn": "EN | 日本語",
        "btn_open_avatar": "🎭 Open 2.5D Avatar",
        "status_loading": "LOADING / 起動中",
        "status_paired": "PAIRED ONLINE",
        "status_standalone": "STANDALONE DEMO",
        "status_offline": "OFFLINE",
        "boot_banner_connecting": "Connecting to Reverie daemon (:18090)... {elapsed:.1f}s",
        "boot_banner_engram_loading": "Reverie Ready · Waiting for engram (:18080) NPU boot... {elapsed:.1f}s",
        "boot_banner_standalone": "Standalone Mode (:18090) · 50Hz lip-sync demo ready without engram",
        "boot_banner_offline": "Reverie daemon is currently offline.",
        "btn_start_daemon": "Start Daemon",
        "pill_paired_detail": "PAIRED ONLINE · {url} · Brain: {device} · {profile}",
        "pill_standalone_detail": "STANDALONE · {url} · 50Hz Demo Ready",
        "pill_loading_detail": "LOADING · Brain (:18080) NPU boot... {elapsed:.1f}s",
        "footer_tray_note": "Closing this window keeps Reverie resident in the system tray (frees 100% UI RAM)",
        "footer_port_info": "Local loopback: {url} · Zero-Browser Native GUI",
        # Tabs
        "tab_partner": "Partner & Presence",
        "tab_jobs": "Async Jobs & Agency",
        "tab_memory": "Memory & Mods",
        "tab_privacy": "Privacy & Status",
        # Tab 1: Partner & Presence
        "sec_presence": "Presence Mode (Adaptive / Companion / Silent)",
        "mode_adaptive": "Adaptive Learned",
        "mode_companion": "Companion Chat",
        "mode_silent": "Strict Silence",
        "lbl_presence_info": "Focus: {focus} · Project: {project} · Observation: {obs}",
        "sec_quick_chat": "Quick Partner Chat (POST /v1/chat)",
        "chat_placeholder": "Chat, ask about screen, or register a glossary term (Enter to send)...",
        "btn_send": "Send",
        "chat_sending": "Waiting for partner reply...",
        "chat_welcome": "Welcome to Reverie Native Console. Chat or test 50Hz lip-sync directly with zero browser overhead.",
        "sec_quick_actions": "Voice & 2.5D Avatar Controls",
        "btn_demo_lipsync": "Test 50Hz Lip-Sync",
        "btn_screen_ask": "Screen Ask (Alt+Shift+Q)",
        "btn_stop_tts": "Stop Speech (Alt+Shift+X)",
        "lbl_avatar_outfit": "Outfit:",
        "lbl_avatar_emotion": "Emotion:",
        "btn_avatar_apply": "Apply Avatar",
        "lbl_avatar_status": "Mode: {mode} · Outfit: {outfit} · 12fps Game Saver: {power}",
        "val_on": "ACTIVE",
        "val_off": "NORMAL",
        # Tab 2: Async Jobs & Agency
        "sec_jobs": "System-2 Dual-Brain Background Jobs",
        "lbl_job_query": "Task query:",
        "btn_job_enqueue": "Enqueue Job",
        "btn_job_cancel": "Cancel Selected",
        "btn_refresh": "Refresh",
        "col_job_id": "Job ID",
        "col_job_kind": "Kind",
        "col_job_state": "State",
        "col_job_summary": "Query / Summary",
        "sec_agency": "Proposals & Level-2 Approved Actions",
        "col_act_id": "ID",
        "col_act_kind": "Kind",
        "col_act_status": "Status",
        "col_act_summary": "Summary",
        "btn_act_approve": "Approve",
        "btn_act_rollback": "Rollback",
        "sec_log_watcher": "Build Log Watcher",
        "btn_add_log": "Add Log File",
        "lbl_watched_logs": "Watched logs: {count} · Detected errors: {errors}",
        # Tab 3: Memory & Mods
        "sec_mods": "Managed .aimod Cartridges (ModGovernor Vault)",
        "col_mod_id": "Mod ID",
        "col_mod_tier": "Lifecycle",
        "col_mod_dist": "Tier",
        "col_mod_size": "Size",
        "btn_mod_trash": "Move to Trash",
        "btn_mod_restore": "Restore from Trash",
        "btn_sleep_run": "Run Sleep Consolidation",
        "lbl_vault_info": "Vault: {used_mb} MB · Disk Free: {free_gb} GB ({tier}) · Trash: {trash}",
        "sec_glossary": "Dynamic Glossary Quick Add",
        "lbl_gl_src": "Source:",
        "lbl_gl_tgt": "Target:",
        "lbl_gl_scope": "Scope:",
        "btn_gl_add": "Add Term",
        "col_gl_src": "Source",
        "col_gl_tgt": "Target",
        "col_gl_scope": "Scope",
        # Tab 4: Privacy & Status
        "sec_privacy": "Tunable Privacy Shield & Temporary TTL Unlock",
        "lbl_unlock_scope": "Category:",
        "btn_unlock_15m": "Unlock 15m",
        "btn_unlock_60m": "Unlock 60m",
        "btn_revoke_unlocks": "Revoke Unlocks",
        "lbl_unlock_status": "Active unlocks: {summary} · Shield blocks: {blocked}",
        "val_none": "None (all shields active)",
        "sec_diag": "System Diagnostics & Global Hotkeys",
        "lbl_diag_ram": "Resident RAM: {ram_mb} MB · Brain (:18080): {brain}",
        "lbl_diag_hotkeys": "Hotkeys (Alt+Shift+R/Q/X/A): {status}",
        "btn_open_hud": "Open Web HUD (/hud)",
        # Generic messages
        "msg_action_ok": "Done",
        "msg_select_row": "Select an item from the list first.",
        "msg_enter_text": "Enter text first.",
        "msg_enter_glossary": "Enter both source and target terms.",
        "msg_daemon_launched": "Launched Reverie resident tray daemon...",
        "msg_offline_err": "Cannot reach Reverie daemon (:18090).",
        # Tray menu labels & tooltip
        "tray_open_gui": "Open Reverie Control Panel",
        "tray_open_avatar": "Open 2.5D Avatar Stage (/avatar)",
        "tray_open_hud": "Open Web HUD (/hud)",
        "tray_presence_adaptive": "Presence: Adaptive",
        "tray_presence_companion": "Presence: Companion Chat",
        "tray_presence_silent": "Presence: Strict Silence",
        "tray_screen_ask": "Screen Ask (Alt+Shift+Q)",
        "tray_barge_in": "Stop Speech / Barge-In (Alt+Shift+X)",
        "tray_sleep_consolidate": "Run Sleep Consolidation",
        "tray_revoke_unlocks": "Revoke Privacy Unlocks",
        "tray_lang_toggle": "Language: English ⇄ 日本語",
        "tray_exit": "Exit Reverie",
        "tray_tip": "Reverie Resident Partner (:{port})",
    },
}

assert set(STRINGS["ja"]) == set(STRINGS["en"]), "ui_i18n.STRINGS key mismatch between 'ja' and 'en'!"


def detect_default_ui_lang(
    *,
    win_lang_id: int | None = None,
    locale_name: str | None = None,
) -> str:
    """Detect initial UI language (`ja` on Japanese Windows / locale, else `en`)."""
    if win_lang_id is not None:
        return "ja" if (int(win_lang_id) & 0x3FF) == 0x11 else "en"

    if locale_name is None and sys.platform == "win32":
        try:
            lang_id = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            if lang_id > 0:
                return "ja" if (lang_id & 0x3FF) == 0x11 else "en"
        except Exception:
            pass

    cand = locale_name
    if cand is None:
        try:
            cand = locale.getlocale()[0] or ""
        except Exception:
            cand = ""
    low = str(cand or "").strip().lower()
    if low.startswith("ja") or "japanese" in low:
        return "ja"
    return "en"


def normalize_lang(lang: str | None) -> str:
    """Normalize a language identifier to `'ja'` or `'en'`."""
    if lang is not None:
        low = str(lang).strip().lower()
        if low in ("ja", "jp", "ja-jp", "japanese"):
            return "ja"
        if low in ("en", "en-us", "en-gb", "english"):
            return "en"
    return detect_default_ui_lang()


def t(key: str, lang: str = "ja", **kwargs: Any) -> str:
    """Lookup localized UI string by key and language, safely formatting placeholders."""
    norm = "ja" if str(lang).strip().lower().startswith("ja") else "en"
    template = STRINGS[norm].get(key) or STRINGS["en"].get(key) or key
    if kwargs:
        try:
            return template.format(**kwargs)
        except Exception:
            return template
    return template


def get_ui_prefs_path(runtime_dir: Path | str | None = None) -> Path:
    """Resolve `runtime/ui_prefs.json` path (never touches `avatar.local.json`)."""
    if runtime_dir is None:
        return DEFAULT_REPO_ROOT / "runtime" / UI_PREFS_FILENAME
    return Path(runtime_dir).resolve() / UI_PREFS_FILENAME


def load_ui_prefs(runtime_dir: Path | str | None = None) -> dict[str, Any]:
    """Load persisted UI preferences from `runtime/ui_prefs.json` safely."""
    path = get_ui_prefs_path(runtime_dir)
    saved_lang: str | None = None
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, Mapping) and raw.get("lang") is not None:
                saved_lang = str(raw["lang"])
        except Exception:
            saved_lang = None
    return {"lang": normalize_lang(saved_lang)}


def save_ui_prefs(runtime_dir: Path | str | None, prefs: Mapping[str, Any]) -> dict[str, Any]:
    """Atomically write UTF-8 JSON UI preferences under `runtime/ui_prefs.json`."""
    if not isinstance(prefs, Mapping):
        raise ValueError("prefs must be a mapping")
    raw_lang = prefs.get("lang")
    if raw_lang is None:
        raise ValueError("Missing required field 'lang' ('ja' or 'en').")
    low = str(raw_lang).strip().lower()
    if low not in ("ja", "en"):
        raise ValueError(f"Unsupported UI language {raw_lang!r}; expected 'ja' or 'en'.")

    normalized = {"lang": low}
    path = get_ui_prefs_path(runtime_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(json.dumps(normalized, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return normalized


__all__ = [
    "DEFAULT_REPO_ROOT",
    "STRINGS",
    "SUPPORTED_LANGS",
    "UI_PREFS_FILENAME",
    "detect_default_ui_lang",
    "get_ui_prefs_path",
    "load_ui_prefs",
    "normalize_lang",
    "save_ui_prefs",
    "t",
]
