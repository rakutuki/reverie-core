# Phase 4 (`v0.4.0`) 監査・検証レポート：応答なし読み取り専用 ROM 自己学習・C ドライブ `100.0 GB` ハードフロア保護・受動嗜好プロファイラ・Native GUI 記憶インスペクタ

- **対象リポジトリ**: `reverie-core` (`v0.4.0`)
- **検証日**: 2026-12-29
- **依存関係**: Python 標準ライブラリ ＋ `psutil==7.2.2` のみ（追加 pip パッケージ **`0` 件**）
- **ペアリング先 `engram-kernel-ai` 差分**: **`0 bytes`**（無変更維持）
- **Git 作業ツリー状態**: 独立監査レビュー用に未コミット・未プッシュのまま保持

---

## 1. 実装サマリ（Track 4-A 〜 4-E）

| トラック | 主な追加・更新ファイル | 実装内容 |
| :--- | :--- | :--- |
| **4-A: `silent_observer_rom` ＆ C ドライブ `100.0 GB` 二段ハードフロア保護** | `src/reverie/config.py`<br>`src/reverie/memory/self_study_config.py`<br>`src/reverie/senses/system_telemetry.py`<br>`src/reverie/agency/proactive_gate.py`<br>`src/reverie/sensory/voice_hud_relay.py`<br>`src/reverie/agency/dual_brain.py` | ・`VALID_PRESENCE_MODES` に第 4 モード `"silent_observer_rom"` を追加し、能動ウィスパー提案・能動 TTS・裏ジョブ音声コールバック・ビルドログ能動通知を物理的に `0` 件へ抑止（明示 `POST /v1/chat` は 100% 応答継続）。<br>・Git 追跡外 `runtime/self_study.local.json` 管理クラス `SelfStudyConfig`（既定 `disk_min_free_gb=100.0`, `disk_consolidate_free_gb=115.0`, `vault_budget_mb=2048.0`, `enforce_c_drive_floor=True`）を新設。<br>・`SystemTelemetry` に `c_drive_free_gb`, `effective_free_gb`, `disk_hard_floor_gb`, `disk_headroom_gb`, `storage_freeze_active`, `storage_freeze_reason` を後方互換追加し、`115.0 GB`（`CONSOLIDATE`）→ `100.0 GB` / Vault 上限到達（`STORAGE_FLOOR_FREEZE`）の二段保護を実装。 |
| **4-B: 厳格読み取り専用インクリメンタル・コーパス学習器** | `src/reverie/memory/episodes_db.py`<br>`src/reverie/memory/mod_governor.py`<br>`src/reverie/memory/sleep_consolidator.py`<br>`src/reverie/memory/rom_corpus_learner.py` | ・`EpisodesDB` に `corpus_file_index` / `user_preference_profile` テーブルおよび CRUD を冪等追加。<br>・`ReadOnlyCorpusLearner` がホワイトリスト指定フォルダのみを `os.scandir(follow_symlinks=False)` ＋ `open(..., "rb")` で完全読み取り専用走査し、`(size_bytes, mtime_ns)` 一致ファイルを $O(1)$ スキップ。<br>・4 重安全ガード（シンボリックリンク／ジャンクション／UNC／8.3 短縮名／予約デバイス名遮断、`.env`/秘密ファイル/バイナリ除外、秘密情報＋`<USER_HOME>` 全文スクラブ、書込直前ハードフロア凍結判定）＋ `P2 -> P0` プリエンプション時の未確定保留・次回再試行安全性を実装。<br>・`SleepConsolidator` および `ModGovernor` に `STORAGE_FLOOR_FREEZE` 時の **`0 bytes` 書込凍結** を統合。 |
| **4-C: 受動的操作習慣・嗜好プロファイラ ＆ 忘却権** | `src/reverie/memory/preference_profiler.py` | ・キーロガー／生クリップボード監視ゼロで、既存の `episodes`・`presence_affinity`・`proposal_feedback`・`chat_turns`・`corpus_file_index` から `workflow.top_apps`・`schedule.focus_peak_hours`・`interaction.app_presence_*`・`topic.active_domains` を合成。<br>・Pin 済み嗜好の保護、`reverie.persona.user_preferences.aimod`（`"distribution_tier": "private_local"`）結晶化、および 1 クリック忘却（`forget_preference` / `forget_all_preferences` / `forget_study_root` → 索引削除＋`.trash/` 退避）を実装。 |
| **4-D: デーモン REST API ＆ Native Partner GUI Tab 3** | `src/reverie/server/daemon.py`<br>`src/reverie/cli.py`<br>`src/reverie/gui/native_gui.py`<br>`src/reverie/ui_i18n.py`<br>`src/reverie/tray/win32_tray.py`<br>`src/reverie/server/ui_hud.html` | ・ループバック限定 API（`GET /v1/self_study/status`, `GET/POST /v1/self_study/config`, `POST /v1/self_study/scan_once`, `POST /v1/self_study/forget_root`, `GET /v1/memory/preferences`, `POST /v1/memory/preferences/forget`, `POST /v1/memory/preferences/upsert`）および 60 秒スロットリング済みアイドル学習フックを統合。<br>・Native GUI Tab 1 に第 4 プレゼンス `ROM自己学習 (応答なし)` / `Silent ROM Study` を追加し、Tab 3（`記憶・自己学習` / `Memory & Self-Study`）へ C ドライブ `100.0 GB` 保護フロアメーター＆色分けバッジ・読み取り専用フォルダ管理・`[今すぐ差分学習]`・嗜好／Mod／用語集インスペクタ（1 クリック忘却）を日英完全同期で統合。<br>・`Win32TraySupervisor(enable_native_gui_menu=False)` の既定 10 項目 `MENU_COMMANDS` 互換を維持しつつ、`enable_native_gui_menu=True` に日英対応 `tray_presence_rom` を追加。 |
| **4-E: セットアップ・ドキュメント・Suite #14** | `pyproject.toml`, `src/reverie/__init__.py`<br>`SETUP-REVERIE.bat`, `scripts/export_public_repo.py`<br>`README.md`, `README.ja.md`<br>`docs/00_MASTER_ARCHITECTURE.md`<br>`docs/assets/reverie_core_architecture_overview.svg`<br>`tests/test_rom_study_and_disk_floor.py` | ・バージョンを `v0.4.0` へ更新（`SETUP-REVERIE.bat` は純粋 ASCII＋CRLF で `runtime/self_study.example.json` テンプレート生成を追加）。<br>・`tests/test_rom_study_and_disk_floor.py`（5 項目・ゼロポップアップ・静音・`cp932` 耐性）を新規作成。 |

---

## 2. Tier-4 クロスモデルセキュリティ・並行性監査（`claude-opus-5-5-high`）

`GEMINI.md` §4 に従い、読み取り専用 `plan` モードの **`claude-opus-5-5-high`**（フォールバックなし）による 9 ファイル横断監査を実施し、**CRITICAL 0 件** を確認したうえで、報告された HIGH・MEDIUM・LOW 指摘の重要箇所をすべて修正・回帰テスト化しました：

- **パスジェイル強化（H1 / M7 / M9 / L7）**: UNC・デバイスパス（`\\`, `//`）を `lstat` 前に即時拒否。環境変数由来の Windows システムフォルダ・AppData ブラウザ／認証プロファイル・`runtime_dir` について**子孫・祖先双方の包含関係**を拒否（`%LOCALAPPDATA%\Temp` は維持）。`SelfStudyConfig.update()` でのパス検証をロック外へ分離し、`load()` の破損 JSON に対する安全フォールバックを追加。
- **秘密情報スクラブ強化（H2）**: `privacy_filter.py` でスペース入り引用パスワード（`"password": "correct horse ..."`）・`apiKey` / `secret_key` / `private_key`・`sk_live_` / `hf_` / `glpat-` / `npm_` / `ya29.`・`PGP PRIVATE KEY BLOCK` を網羅マスクし、`rom_corpus_learner.py` の除外ファイルに `appsettings*.json`・`hosts.yml`・`kubeconfig*`・`*.tfvars` を追加。
- **忘却 vs 走査の排他制御（H3）**: `ReadOnlyCorpusLearner.corpus_lock` を新設し、`PreferenceProfiler.forget_study_root()` と `_crystallize_root()` を排他・再検証することで、忘却済みルートの復活レースを遮断。
- **完全無音ゲート ＆ ハードフロア厳密化（H5 / M1 / M3 / M5 / M6 / L4 / L6）**: `scan_watched_logs_now()` での `silent_observer_rom` 能動出力完全抑止、`ModGovernor` での `storage_freeze_reason == "disk_below_hard_floor"` 判定、`SleepConsolidator` のプロジェクト単位／用語集結晶化前の再凍結確認、`:18080` 返却 `out_path` の期待パス厳密照合、忘却時のステージング削除＆凍結中 `.aimod` 安全退避、`preferences/upsert` のキー形式／文字数検証、`SystemTelemetry` のシンボリックリンク除外をすべて実装。

---

## 3. 実機テレメトリ ＆ 全 14/14 回帰ゲート検証結果

### 3.1 実機 C ドライブ容量テレメトリ ＆ リソース計測
- **実機 C ドライブ空き容量**: `c_drive_free_gb = 524.44 GB` / 保護下限 `disk_hard_floor_gb = 100.0 GB` / 余裕 **`+424.44 GB`**（`storage_tier = ABUNDANT`, `storage_freeze_active = False`）
- **Native Partner GUI (`--headless-self-check`)**:
  - 表示中 Private RAM: **`30.9 MB`**（上限 `< 45 MB`・トレイ格納時 **`0 MB` 解放**）
  - 日英リアルタイム切替速度: **`JA -> EN 10.99 ms` / `EN -> JA 4.00 ms`**（上限 `< 50 ms`）
  - Tab 3 表示切替: `記憶・自己学習` ⇄ `Memory & Self-Study`、`100.0 GB` メーター表示確認済み
- **単一ファイル HTML 制約**: `ui_avatar.html` (`44.71 KB < 68 KB`)・`ui_hud.html` (`43.36 KB < 62 KB`)、外部 `http(s)://` URL **`0` 件**、簡体字混入 **`0` 件**

### 3.2 全 14/14 テストスイート実行結果（`PYTHONIOENCODING=cp932`・`PYTHONUTF8` 未設定）

| # | テストスイート | 所要時間 | 結果 |
| :-: | :--- | :-: | :---: |
| 01 | `tests/test_adaptive_presence_and_habits.py` | 0.97s | **PASS (3/3)** |
| 02 | `tests/test_approved_actions_and_cleanup_plan.py` | 1.80s | **PASS (3/3)** |
| 03 | `tests/test_avatar_stage_and_power_saver.py` | 1.91s | **PASS (5/5)** |
| 04 | `tests/test_daemon_and_sleep_e2e.py` | 8.98s | **PASS (2/2)** |
| 05 | `tests/test_dual_brain_async_and_callbacks.py` | 2.66s | **PASS (3/3)** |
| 06 | `tests/test_godot_csharp_sdk.py` (`.NET 8` 実ビルド) | 3.71s | **PASS (2/2)** |
| 07 | `tests/test_mod_governor_safety.py` | 0.58s | **PASS (2/2)** |
| 08 | `tests/test_native_gui_and_i18n.py` (Suite #13) | 26.86s | **PASS (5/5)** |
| 09 | `tests/test_oss_release_readiness.py` (Suite #12) | 13.59s | **PASS (4/4)** |
| 10 | `tests/test_privacy_and_policy.py` | 1.68s | **PASS (3/3)** |
| 11 | `tests/test_rom_study_and_disk_floor.py` (Suite #14) | 55.09s | **PASS (5/5)** |
| 12 | `tests/test_sensory_v05_bridge.py` | 1.46s | **PASS (3/3)** |
| 13 | `tests/test_tray_hotkeys_and_log_watcher.py` | 1.28s | **PASS (3/3)** |
| 14 | `tests/test_v06_streaming_and_preemption.py` | 3.44s | **PASS (3/3)** |
| **計** | **14 / 14 スイート（46 / 46 検証項目）** | **124s** | **100% PASS** |
