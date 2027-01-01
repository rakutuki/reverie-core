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
        "tab_memory": "記憶・自己学習",
        "tab_privacy": "マルチPC・プライバシー",
        # Tab 1: Partner & Presence
        "sec_presence": "プレゼンス距離感モード (Presence Policy)",
        "mode_adaptive": "自動寄り添い (Adaptive)",
        "mode_companion": "対話モード (Companion)",
        "mode_silent": "集中サイレント (Strict Silence)",
        "mode_rom_study": "ROM自己学習 (応答なし)",
        "mode_murmur": "実況つぶやき学習 (文字のみ・音声なし)",
        "murmur_section_title": "リアルタイム実況つぶやき (進捗・マルチPC行動確認)",
        "lbl_murmur_empty": "待機中 — 学習進捗やマルチPCの行動変化をテキストだけでそっとつぶやきます。",
        "btn_murmur_now": "今すぐ状況つぶやき",
        "btn_murmur_confirm": "合ってる",
        "btn_murmur_correct": "訂正する",
        "dlg_murmur_correct_title": "行動つぶやきの訂正",
        "lbl_murmur_correct_prompt": "今行っている作業を短く教えてください（学習に反映されます）:",
        "btn_murmur_save": "訂正を保存",
        "lbl_presence_info": "現在状態: {focus} · プロジェクト: {project} · 観測: {obs}",
        "sec_quick_chat": "クイック対話 (POST /v1/chat)",
        "chat_placeholder": "話しかける・画面質問・用語登録（Enter で送信）...",
        "btn_send": "送信",
        "btn_daily_digest": "今日のふりかえり",
        "chat_sending": "応答を取得中...",
        "chat_digest_loading": "今日のふりかえりを集計中...",
        "chat_mem_badge_both": "[記憶参照: {shards}シャード・直近行動ログ]",
        "chat_mem_badge_shards": "[記憶参照: {shards}シャード]",
        "chat_mem_badge_activity": "[記憶参照: 直近行動ログ]",
        "chat_welcome": "Reverie ネイティブ管理画面へようこそ。ブラウザを開かずにすぐ会話やデモ操作ができます。",
        "sec_quick_actions": "音声・2.5D アバター操作",
        "btn_demo_lipsync": "50Hz 口パクデモ発話",
        "btn_screen_ask": "画面に質問 (Alt+Shift+Q)",
        "btn_stop_tts": "発話停止 (Alt+Shift+X)",
        "chk_tts_voice_enabled": "音声読み上げ (TTS)",
        "chk_auto_mute_tts_in_game": "ゲーム中は自動消音",
        "lbl_avatar_outfit": "衣装:",
        "lbl_avatar_emotion": "表情デモ:",
        "chk_avatar_headdress": "カチューシャ",
        "btn_avatar_apply": "アバター適用",
        "lbl_avatar_status": "描画: {mode} · 衣装: {outfit} · 省電力12fps: {power}",
        "sec_avatar_overlay": "アバターモデル切替 ＆ 透過デスクトップマスコット",
        "lbl_avatar_profile": "モデル:",
        "lbl_avatar_render_mode": "描画方式:",
        "btn_avatar_add_folder": "+ フォルダ追加",
        "btn_avatar_add_vrm": "+ VRM追加",
        "mode_render_auto": "自動 (2.5D優先)",
        "mode_render_25d": "2.5D Live2D風",
        "mode_render_2d": "2D プロシージャル",
        "mode_render_vrm": "3D VRM",
        "chk_vrm_game_downgrade": "ゲーム中は自動で 2.5D 省電力へ退避",
        "btn_overlay_toggle": "透過マスコット表示 / 非表示",
        "btn_overlay_lock_toggle": "マウス貫通ロック (Alt+Shift+L)",
        "lbl_overlay_backend": "描画:",
        "lbl_overlay_scale": "サイズ:",
        "btn_overlay_reset_pos": "位置リセット",
        "chk_overlay_hover_fade": "ロック中マウス接近で半透明化",
        "badge_overlay_locked": "[LOCKED: マウス貫通中]",
        "badge_overlay_unlocked": "[UNLOCKED: 移動可]",
        "badge_overlay_closed": "[非表示]",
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
        # Tab 3: Disk Floor, Self-Study & Preferences Inspector
        "sec_disk_floor": "Cドライブ空き容量 & 100 GB 保護フロア (Storage Floor Guard)",
        "lbl_disk_floor_meter": "C: 空き {free_gb:.1f} GB / 保護下限 {floor_gb:.1f} GB (余裕 {headroom:+.1f} GB) · Vault {used_mb:.1f} / {budget_mb:.0f} MB",
        "badge_floor_ready": "学習可能 / READY",
        "badge_floor_consolidate": "整理推奨 / CONSOLIDATE",
        "badge_floor_freeze": "容量保護停止 / FLOOR FREEZE",
        "lbl_min_free_gb": "C: 空き下限 (GB):",
        "lbl_vault_cap_mb": "Vault上限 (MB):",
        "btn_save_limits": "設定保存",
        "sec_self_study": "読み取り専用 自己学習フォルダ (Strict Read-Only ROM Study)",
        "lbl_self_study_hint": "ワークスペース全体・ユーザーフォルダ・ドライブ全体も登録可（Windows/認証情報/AppData/キャッシュ/runtime は自動スキップ＆均等巡回）",
        "chk_auto_rom_study": "自動ROM学習を有効化",
        "btn_add_study_root": "+ 学習フォルダ追加 (読み取り専用)",
        "btn_add_ssh_root": "+ SSHリモート追加",
        "btn_forget_root": "忘却・除外",
        "btn_scan_now": "今すぐ差分学習",
        "col_root_path": "学習フォルダ / SSH",
        "col_root_slug": "スラッグ",
        "col_root_files": "索引ファイル数",
        "lbl_scan_summary": "索引合計: {total}件 · 状態: {status}",
        "lbl_taxonomy_summary": "ジャンル内訳 & シャード数: {summary}",
        "lbl_daily_digest_line": "24hふりかえり: {summary}",
        "lbl_daily_digest_empty": "24hふりかえり: まだ記録がありません",
        "dlg_ssh_title": "SSH リモート学習フォルダ追加 (読み取り専用)",
        "lbl_ssh_alias": "エイリアス:",
        "lbl_ssh_target": "SSH (user@host / alias):",
        "lbl_ssh_path": "リモートパス:",
        "lbl_ssh_port": "ポート:",
        "lbl_ssh_os": "リモートOS:",
        "lbl_ssh_mesh_node": "連携ノード:",
        "btn_ssh_test": "接続テスト",
        "btn_ssh_add": "追加",
        "btn_cancel": "キャンセル",
        "sec_preferences": "学習済み嗜好・習慣プロファイル (Right to Forget)",
        "col_pref_key": "キー",
        "col_pref_cat": "区分",
        "col_pref_val": "学習内容",
        "col_pref_pin": "固定",
        "btn_forget_pref": "選択項目を忘却",
        "btn_forget_activity_24h": "直近24hの行動ログを忘却",
        "msg_activity_forgotten": "直近24時間の行動ログを {count} 件忘却しました。",
        "msg_floor_frozen": "Cドライブ保護下限を下回っているため書き込み停止中です。",
        # Tab 4: Multi-PC Mesh, Privacy & Status
        "sec_mesh": "自宅 LAN マルチPC メッシュ (pc-monitor :8090)",
        "btn_mesh_refresh": "今すぐ更新",
        "lbl_mesh_hub_online": "Hub (:8090): 連携中",
        "lbl_mesh_hub_offline": "Hub (:8090): 未起動 (自動待機)",
        "col_mesh_node": "ノード",
        "col_mesh_state": "状態",
        "col_mesh_load": "CPU / GPU",
        "col_mesh_disk": "空き容量",
        "col_mesh_activity": "稼働状況",
        "sec_privacy": "可変プライバシー境界 & 一時委任アンロック (TTL)",
        "lbl_unlock_scope": "対象カテゴリ:",
        "btn_unlock_15m": "15分 一時解錠",
        "btn_unlock_60m": "60分 一時解錠",
        "btn_revoke_unlocks": "一時解錠を取消",
        "lbl_unlock_status": "有効な一時解錠: {summary} · 保護遮断回数: {blocked}",
        "val_none": "なし（全保護有効）",
        "sec_diag": "システム診断 & ホットキー状態",
        "lbl_diag_ram": "常駐メモリ: {ram_mb} MB · Brain (:18080): {brain}",
        "lbl_diag_hotkeys": "ホットキー (Alt+Shift+R/Q/X/A/L): {status}",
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
        "tray_toggle_overlay": "透過マスコット表示 / 非表示 (Alt+Shift+A)",
        "tray_toggle_overlay_lock": "マスコット貫通ロック切替 (Alt+Shift+L)",
        "tray_open_avatar": "2.5D / 3D アバターステージを開く (/avatar)",
        "tray_open_hud": "Web HUD を開く (/hud)",
        "tray_presence_adaptive": "プレゼンス: 自動寄り添い (Adaptive)",
        "tray_presence_companion": "プレゼンス: 対話モード (Companion)",
        "tray_presence_silent": "プレゼンス: 集中サイレント (Silent)",
        "tray_presence_rom": "プレゼンス: ROM自己学習 (無応答)",
        "tray_presence_murmur": "プレゼンス: 実況つぶやき学習 (文字のみ)",
        "tray_screen_ask": "画面に質問 (Alt+Shift+Q)",
        "tray_barge_in": "発話停止 / Barge-In (Alt+Shift+X)",
        "tray_sleep_consolidate": "睡眠記憶結晶化を実行",
        "tray_revoke_unlocks": "プライバシー一時解錠を取消",
        "tray_lang_toggle": "表示言語: 日本語 ⇄ English",
        "tray_exit": "Reverie を終了",
        "tray_tip": "Reverie パートナー常駐 (:{port})",
        # Phase 10: embodied_state, commitments, web research & sources
        "embodied_idle_relax": "待機中",
        "embodied_idle_wander": "ひと息中",
        "embodied_listening": "聞き取り中",
        "embodied_searching": "調査中...",
        "embodied_thinking": "思考中...",
        "embodied_eureka": "発見！",
        "embodied_speaking": "発話中",
        "embodied_consolidating": "記憶整理中",
        "chk_web_research": "Web調査許可",
        "sec_commitments": "秘書の約束・タスク",
        "lbl_cmt_input": "タスク:",
        "btn_cmt_add": "追加",
        "btn_cmt_complete": "完了 [✓]",
        "col_cmt_id": "ID",
        "col_cmt_title": "約束・タスク内容",
        "col_cmt_when": "リマインド",
        "col_cmt_priority": "優先",
        "cmt_when_pause": "一息時",
        "chat_research_badge": "[調査根拠: {summary}]",
        # Phase 11: stuck diagnosis & working memory
        "wm_ctx_empty": "文脈: 待機中",
        "wm_ctx_status": "文脈: {topic} | 制約:{constraints} | {err}",
        "wm_err_none": "エラーなし",
        "wm_err_active": "⚠ エラー検知済",
        "btn_diagnose_stuck": "エラー診断",
        "btn_reset_context": "文脈リセット",
        "msg_context_reset": "作業文脈をリセットしました",
        "msg_diag_none": "直近のエラーはありません",
        # Phase 12: morning briefing & safe clipboard assist
        "btn_morning_briefing": "作戦会議",
        "btn_clipboard_assist": "クリップボード補助",
        "chat_briefing_loading": "作戦会議を準備中...",
        "chat_clipboard_loading": "クリップボードを安全確認中...",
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
        "tab_memory": "Memory & Self-Study",
        "tab_privacy": "Multi-PC & Privacy",
        # Tab 1: Partner & Presence
        "sec_presence": "Presence Mode (Adaptive / Companion / Silent)",
        "mode_adaptive": "Adaptive Learned",
        "mode_companion": "Companion Chat",
        "mode_silent": "Strict Silence",
        "mode_rom_study": "Silent ROM Study",
        "mode_murmur": "Murmur Study (Text-Only, No Audio)",
        "murmur_section_title": "Live Text-Only Murmurs (Study Progress & Multi-PC Check)",
        "lbl_murmur_empty": "Standby — gentle text-only study & multi-PC murmurs appear here (0 audio).",
        "btn_murmur_now": "Check Activity Now",
        "btn_murmur_confirm": "Confirm",
        "btn_murmur_correct": "Correct",
        "dlg_murmur_correct_title": "Correct Activity Observation",
        "lbl_murmur_correct_prompt": "What are you actually working on right now? (Saved for future learning):",
        "btn_murmur_save": "Save Correction",
        "lbl_presence_info": "Focus: {focus} · Project: {project} · Observation: {obs}",
        "sec_quick_chat": "Quick Partner Chat (POST /v1/chat)",
        "chat_placeholder": "Chat, ask about screen, or register a glossary term (Enter to send)...",
        "btn_send": "Send",
        "btn_daily_digest": "Daily Digest",
        "chat_sending": "Waiting for partner reply...",
        "chat_digest_loading": "Building daily digest...",
        "chat_mem_badge_both": "[Memory: {shards} shards + activity log]",
        "chat_mem_badge_shards": "[Memory: {shards} shards]",
        "chat_mem_badge_activity": "[Memory: activity log]",
        "chat_welcome": "Welcome to Reverie Native Console. Chat or test 50Hz lip-sync directly with zero browser overhead.",
        "sec_quick_actions": "Voice & 2.5D Avatar Controls",
        "btn_demo_lipsync": "Test 50Hz Lip-Sync",
        "btn_screen_ask": "Screen Ask (Alt+Shift+Q)",
        "btn_stop_tts": "Stop Speech (Alt+Shift+X)",
        "chk_tts_voice_enabled": "Voice Speech (TTS)",
        "chk_auto_mute_tts_in_game": "Auto-Mute TTS in Games",
        "lbl_avatar_outfit": "Outfit:",
        "lbl_avatar_emotion": "Emotion:",
        "chk_avatar_headdress": "Headdress",
        "btn_avatar_apply": "Apply Avatar",
        "lbl_avatar_status": "Mode: {mode} · Outfit: {outfit} · 12fps Game Saver: {power}",
        "sec_avatar_overlay": "Avatar Model Switcher & Transparent Desktop Mascot",
        "lbl_avatar_profile": "Model:",
        "lbl_avatar_render_mode": "Render Mode:",
        "btn_avatar_add_folder": "+ Add Folder",
        "btn_avatar_add_vrm": "+ Add VRM",
        "mode_render_auto": "Auto (2.5D First)",
        "mode_render_25d": "2.5D Live2D-Style",
        "mode_render_2d": "2D Procedural",
        "mode_render_vrm": "3D VRM",
        "chk_vrm_game_downgrade": "Auto-downgrade VRM to 2.5D saver in games",
        "btn_overlay_toggle": "Show / Hide Mascot Overlay",
        "btn_overlay_lock_toggle": "Click-Through Lock (Alt+Shift+L)",
        "lbl_overlay_backend": "Overlay:",
        "lbl_overlay_scale": "Scale:",
        "btn_overlay_reset_pos": "Reset Position",
        "chk_overlay_hover_fade": "Ghost-fade on hover when locked",
        "badge_overlay_locked": "[LOCKED: Click-Through]",
        "badge_overlay_unlocked": "[UNLOCKED: Draggable]",
        "badge_overlay_closed": "[Hidden]",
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
        # Tab 3: Disk Floor, Self-Study & Preferences Inspector
        "sec_disk_floor": "C: Drive Free Space & Hard-Floor Budget Guard",
        "lbl_disk_floor_meter": "C: Free {free_gb:.1f} GB / Hard Floor {floor_gb:.1f} GB ({headroom:+.1f} GB headroom) · Vault {used_mb:.1f} / {budget_mb:.0f} MB",
        "badge_floor_ready": "READY",
        "badge_floor_consolidate": "CONSOLIDATE",
        "badge_floor_freeze": "FLOOR FREEZE",
        "lbl_min_free_gb": "Min Free (GB):",
        "lbl_vault_cap_mb": "Vault Cap (MB):",
        "btn_save_limits": "Save Limits",
        "sec_self_study": "Read-Only Self-Study Folders (Strict ROM Study)",
        "lbl_self_study_hint": "Broad workspaces, User Home, or entire drives allowed (Windows, credentials, AppData, caches & runtime auto-skipped with fair sampling)",
        "chk_auto_rom_study": "Enable Auto ROM Study",
        "btn_add_study_root": "+ Add Read-Only Folder",
        "btn_add_ssh_root": "+ Add SSH Remote",
        "btn_forget_root": "Forget Root",
        "btn_scan_now": "Scan Now",
        "col_root_path": "Study Folder / SSH",
        "col_root_slug": "Slug",
        "col_root_files": "Indexed Files",
        "lbl_scan_summary": "Total indexed: {total} · Status: {status}",
        "lbl_taxonomy_summary": "Genre Breakdown & Shards: {summary}",
        "lbl_daily_digest_line": "24h Digest: {summary}",
        "lbl_daily_digest_empty": "24h Digest: No recent activity yet",
        "dlg_ssh_title": "Add SSH Remote Study Folder (Read-Only)",
        "lbl_ssh_alias": "Alias:",
        "lbl_ssh_target": "SSH (user@host / alias):",
        "lbl_ssh_path": "Remote Path:",
        "lbl_ssh_port": "Port:",
        "lbl_ssh_os": "Remote OS:",
        "lbl_ssh_mesh_node": "Mesh Node:",
        "btn_ssh_test": "Test SSH",
        "btn_ssh_add": "Add",
        "btn_cancel": "Cancel",
        "sec_preferences": "Learned Preferences & Habits (Right to Forget)",
        "col_pref_key": "Key",
        "col_pref_cat": "Category",
        "col_pref_val": "Learned Value",
        "col_pref_pin": "Pinned",
        "btn_forget_pref": "Forget Selected",
        "btn_forget_activity_24h": "Forget 24h Activity",
        "msg_activity_forgotten": "Forgot {count} activity log entries (last 24h).",
        "msg_floor_frozen": "Writes frozen: C: drive below hard floor.",
        # Tab 4: Multi-PC Mesh, Privacy & Status
        "sec_mesh": "Home LAN Multi-PC Mesh (pc-monitor :8090)",
        "btn_mesh_refresh": "Refresh Mesh",
        "lbl_mesh_hub_online": "Hub (:8090): Connected",
        "lbl_mesh_hub_offline": "Hub (:8090): Offline (Standby)",
        "col_mesh_node": "Node",
        "col_mesh_state": "State",
        "col_mesh_load": "CPU / GPU",
        "col_mesh_disk": "Disk Free",
        "col_mesh_activity": "Activity",
        "sec_privacy": "Tunable Privacy Shield & Temporary TTL Unlock",
        "lbl_unlock_scope": "Category:",
        "btn_unlock_15m": "Unlock 15m",
        "btn_unlock_60m": "Unlock 60m",
        "btn_revoke_unlocks": "Revoke Unlocks",
        "lbl_unlock_status": "Active unlocks: {summary} · Shield blocks: {blocked}",
        "val_none": "None (all shields active)",
        "sec_diag": "System Diagnostics & Global Hotkeys",
        "lbl_diag_ram": "Resident RAM: {ram_mb} MB · Brain (:18080): {brain}",
        "lbl_diag_hotkeys": "Hotkeys (Alt+Shift+R/Q/X/A/L): {status}",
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
        "tray_toggle_overlay": "Show / Hide Desktop Mascot (Alt+Shift+A)",
        "tray_toggle_overlay_lock": "Toggle Mascot Click-Through Lock (Alt+Shift+L)",
        "tray_open_avatar": "Open 2.5D / 3D Avatar Stage (/avatar)",
        "tray_open_hud": "Open Web HUD (/hud)",
        "tray_presence_adaptive": "Presence: Adaptive",
        "tray_presence_companion": "Presence: Companion Chat",
        "tray_presence_silent": "Presence: Strict Silence",
        "tray_presence_rom": "Presence: Silent ROM Study",
        "tray_presence_murmur": "Presence: Murmur Study (Text-Only)",
        "tray_screen_ask": "Screen Ask (Alt+Shift+Q)",
        "tray_barge_in": "Stop Speech / Barge-In (Alt+Shift+X)",
        "tray_sleep_consolidate": "Run Sleep Consolidation",
        "tray_revoke_unlocks": "Revoke Privacy Unlocks",
        "tray_lang_toggle": "Language: English ⇄ 日本語",
        "tray_exit": "Exit Reverie",
        "tray_tip": "Reverie Resident Partner (:{port})",
        # Phase 10: embodied_state, commitments, web research & sources
        "embodied_idle_relax": "Idle",
        "embodied_idle_wander": "Relaxing",
        "embodied_listening": "Listening",
        "embodied_searching": "Searching...",
        "embodied_thinking": "Thinking...",
        "embodied_eureka": "Eureka!",
        "embodied_speaking": "Speaking",
        "embodied_consolidating": "Consolidating",
        "chk_web_research": "Allow Web Research",
        "sec_commitments": "Tasks & Reminders",
        "lbl_cmt_input": "Task:",
        "btn_cmt_add": "Add",
        "btn_cmt_complete": "Done [✓]",
        "col_cmt_id": "ID",
        "col_cmt_title": "Task / Reminder",
        "col_cmt_when": "Remind",
        "col_cmt_priority": "Priority",
        "cmt_when_pause": "On pause",
        "chat_research_badge": "[Sources: {summary}]",
        # Phase 11: stuck diagnosis & working memory
        "wm_ctx_empty": "Context: idle",
        "wm_ctx_status": "Context: {topic} | Rules:{constraints} | {err}",
        "wm_err_none": "No error",
        "wm_err_active": "⚠ Error ready",
        "btn_diagnose_stuck": "Diagnose",
        "btn_reset_context": "Reset Context",
        "msg_context_reset": "Working context reset",
        "msg_diag_none": "No recent errors",
        # Phase 12: morning briefing & safe clipboard assist
        "btn_morning_briefing": "Briefing",
        "btn_clipboard_assist": "Clipboard",
        "chat_briefing_loading": "Preparing briefing...",
        "chat_clipboard_loading": "Checking clipboard safely...",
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
    tts_voice_enabled = True
    auto_mute_tts_in_game = True
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, Mapping):
                if raw.get("lang") is not None:
                    saved_lang = str(raw["lang"])
                if isinstance(raw.get("tts_voice_enabled"), bool):
                    tts_voice_enabled = bool(raw["tts_voice_enabled"])
                if isinstance(raw.get("auto_mute_tts_in_game"), bool):
                    auto_mute_tts_in_game = bool(raw["auto_mute_tts_in_game"])
        except Exception:
            saved_lang = None
    return {
        "lang": normalize_lang(saved_lang),
        "tts_voice_enabled": tts_voice_enabled,
        "auto_mute_tts_in_game": auto_mute_tts_in_game,
    }


def save_ui_prefs(runtime_dir: Path | str | None, prefs: Mapping[str, Any]) -> dict[str, Any]:
    """Atomically write UTF-8 JSON UI preferences under `runtime/ui_prefs.json`."""
    if not isinstance(prefs, Mapping):
        raise ValueError("prefs must be a mapping")
    allowed_keys = {"lang", "tts_voice_enabled", "auto_mute_tts_in_game"}
    unknown_keys = set(prefs.keys()) - allowed_keys
    if unknown_keys:
        raise ValueError(f"Unsupported UI preference key(s): {sorted(unknown_keys)}")
    if not prefs:
        raise ValueError("At least one UI preference field ('lang', 'tts_voice_enabled', 'auto_mute_tts_in_game') is required.")

    current = load_ui_prefs(runtime_dir)
    if "lang" in prefs:
        raw_lang = prefs.get("lang")
        if raw_lang is None:
            raise ValueError("Field 'lang' must be 'ja' or 'en'.")
        low = str(raw_lang).strip().lower()
        if low not in ("ja", "en"):
            raise ValueError(f"Unsupported UI language {raw_lang!r}; expected 'ja' or 'en'.")
        current["lang"] = low

    for bool_key in ("tts_voice_enabled", "auto_mute_tts_in_game"):
        if bool_key in prefs:
            val = prefs.get(bool_key)
            if not isinstance(val, bool):
                raise ValueError(f"Field {bool_key!r} must be a bool, got {type(val).__name__}.")
            current[bool_key] = val

    normalized = {
        "lang": current["lang"],
        "tts_voice_enabled": bool(current["tts_voice_enabled"]),
        "auto_mute_tts_in_game": bool(current["auto_mute_tts_in_game"]),
    }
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
