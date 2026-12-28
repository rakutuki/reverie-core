# Phase 3.2 (`v0.3.2`) 監査レポート — Zero-Dependency Native Desktop Partner GUI・Brain ペアリング起動進捗・日英リアルタイム同期 UI

- **対象バージョン**: `reverie-core v0.3.2`（ペア動作先: `engram-kernel-ai v0.7.1` `:18080`）
- **依存関係**: Python 3.13 標準ライブラリ（`tkinter` / `tkinter.ttk` Tcl 8.6、`ctypes`、`locale`、`urllib.request`、`threading`、`queue`、`json` 等）＋ `psutil==7.2.2` のみ（追加 pip パッケージ **`0` 件**）
- **テスト結果**: **全 `13/13` スイート（計 41 検証項目）100% PASS**（Suite #10 トレイ後方互換・Suite #12 OSS 公開監査・Suite #13 新規 GUI/i18n 監査・`.NET 8` C# SDK ビルド＆50 Hz リップシンク検証を含む）
- **Git 状態**: ローカル作業ツリー未コミット（独立監査用に保持、GitHub への push なし）

---

## 1. 実装サマリー（Track 3.2-1 〜 3.2-4）

### Track 3.2-1: Brain ペアリング 3 状態・切断ログ衛生・共有日英 i18n
- **[`src/reverie/ui_i18n.py`](../../src/reverie/ui_i18n.py)**（新規）
  - Python 標準ライブラリのみで日英カタログ `STRINGS["ja"]` / `STRINGS["en"]`（キー完全一致をインポート時アサート）を実装。
  - `detect_default_ui_lang()` により Windows の `GetUserDefaultUILanguage()`（`0x0411` 等 `(lang_id & 0x3FF) == 0x11` → `"ja"`、それ以外 → `"en"`）および `locale.getlocale()` フォールバックで初回言語を自動判定。
  - `load_ui_prefs(runtime_dir)` / `save_ui_prefs(runtime_dir, prefs)` により gitignore 対象の `runtime/ui_prefs.json` へ原子的（`os.replace`）に保存（`runtime/avatar.local.json` には一切触れない）。
- **[`src/reverie/server/daemon.py`](../../src/reverie/server/daemon.py)**・**[`src/reverie/memory/engram_client.py`](../../src/reverie/memory/engram_client.py)**
  - `GET /health` および `GET /v1/status` に `brain_link_state` / `brain_link` を追加（既存フィールドは 100% 維持）。短タイムアウト（`<= 0.16 s`、プロキシ無効 `ProxyHandler({})`）で `:18080/v1/status` を非ブロッキング照会し、`standalone_demo` / `engram_loading`（`engram_startup_phase`, `engram_startup_elapsed_ms` 転送） / `paired_online`（`engram_device`, `engram_core_profile` 転送）の 3 状態を即時反映。
  - ループバック保護付き `GET /v1/ui/prefs`・`POST /v1/ui/prefs` を追加。保存と同時に `/v1/events/stream` へ SSE イベント `ui_prefs_updated`（`{"lang": "ja" | "en"}`）を配信し、全 UI サーフェスをリアルタイム同期。
  - `_ReverieThreadingHTTPServer.handle_error` および `_send_json` / `_send_html` / `_send_binary` でクライアント切断例外（`BrokenPipeError` / `ConnectionResetError` / `ConnectionAbortedError` / WinError `10053`, `10054`, `10058`）を静粛処理し、切断時トレースバック **`0` 行** を達成。
  - バージョンを `reverie.__version__`（`"0.3.2"`）へ統一（`pyproject.toml`・`src/reverie/__init__.py` 同期）。

### Track 3.2-2: ゼロ依存ダークスレート・ネイティブ常駐パートナー GUI
- **[`src/reverie/gui/__init__.py`](../../src/reverie/gui/__init__.py)**・**[`src/reverie/gui/__main__.py`](../../src/reverie/gui/__main__.py)**・**[`src/reverie/gui/native_gui.py`](../../src/reverie/gui/native_gui.py)**（新規）
  - `src/reverie/gui/__init__.py` は `tkinter` を一切 import せず、`launch_avatar_window()` と `spawn_native_gui()` のみを提供。これにより常駐デーモン／トレイプロセス内に Tk オブジェクトを `0` 個に維持。
  - `native_gui.py` は `importlib.util.spec_from_file_location` で `ui_i18n.py` のみを軽量読み込みし、独立プロセスとして `< 0.2 s` で起動（表示中 Private RAM **`30.0 MB`**、ウィンドウ `[×]` 閉じでプロセス完全終了・UI メモリ **`0 MB` 解放**）。
  - Per-Monitor v2 High-DPI 対応、Win32 Named Mutex `Local\ReverieCoreNativeGui_v032`＋既存ウィンドウ前面化による単一インスタンス保証、`engram-kernel-ai` `ek_gui.pyw` と統一されたダークスレート配色（`#0B1120` / `#162033` / `#0F172A` / `#38BDF8` / `#34D399` / `#FBBF24` / `#C084FC`）。
  - 上部ステータスバー（3 状態バッジ＋`engram_loading` 時のアニメーション進捗バー）、`[🎭 2.5D アバターを開く / Open 2.5D Avatar]` ボタン、`[日本語 | EN]` ライブ切替（実測 **`3.05〜6.36 ms`**）、および 4 つのネイティブタブ（`相棒・プレゼンス` / `裏調査・安全アクション` / `記憶・Mod管理` / `プライバシー・診断`）を搭載。
  - 全 HTTP 通信をバックグラウンドワーカースレッド＋`queue.Queue`＋`root.after(120, ...)` で非ブロッキング実行し、`/v1/events/stream` SSE 購読により外部からの言語切替も即時反映。
  - `--headless-self-check`（`root.withdraw()` 完全非表示）による CI 自動検証に対応。

### Track 3.2-3: 2.5D `/avatar`・Web `/hud` 日英同期・トレイ＆ランチャー刷新
- **[`src/reverie/server/ui_avatar.html`](../../src/reverie/server/ui_avatar.html)**（**`44.71 KB`** `< 68 KB`、外部 URL `0` 件）
  - ツールバーに `[日本語 | EN]` 切替ボタン（`#btnLang`）と Brain 連携バッジ（`#badgeBrain`）を追加。起動時に `GET /v1/ui/prefs` を読み込み、クリック時は `POST /v1/ui/prefs`、SSE `ui_prefs_updated` 受信時はリアルタイムに UI 文言を同期。
- **[`src/reverie/server/ui_hud.html`](../../src/reverie/server/ui_hud.html)**（**`43.28 KB`** `< 62 KB`、外部 URL `0` 件）
  - バージョン表記を `v0.3.2` へ更新し、`[日本語 | EN]` 切替（`/v1/ui/prefs`＋SSE `ui_prefs_updated` 同期）および `brain_link_state` 連動バナー（`#brainBanner`）を追加。
- **[`src/reverie/tray/win32_tray.py`](../../src/reverie/tray/win32_tray.py)**・**[`src/reverie/cli.py`](../../src/reverie/cli.py)**
  - `MENU_COMMANDS`（標準 10 項目）と `enable_native_gui_menu=False` の既定挙動を 100% 維持し、Suite #10 後方互換を無改変でパス。
  - `reverie.cli tray` 起動時は `enable_native_gui_menu=True` を有効化し、日英ローカライズ済みトレイメニュー・ツールチップ、ダブルクリックおよび先頭項目からのネイティブ GUI 起動、`2.5D アバターステージを開く (/avatar)` の Edge `--app` 起動、`表示言語: 日本語 ⇄ English` の SSE ブロードキャスト切替に対応。
  - `reverie gui` サブコマンド、および `reverie tray --open-gui` / `--minimized` フラグを追加。
- **純 ASCII + CRLF バッチランチャー**
  - [`START-REVERIE-TRAY.bat`](../../START-REVERIE-TRAY.bat): 既定で `--open-gui` を起動（ブラウザ起動メモリ `0 MB`、`--minimized` 指定時は無表示常駐）。
  - [`OPEN-REVERIE-GUI.bat`](../../OPEN-REVERIE-GUI.bat)（新規）: 1 クリックでネイティブ GUI を起動（`:18090` 未起動時はトレイデーモンを `--minimized` で自動起動）。
  - [`SETUP-REVERIE.bat`](../../SETUP-REVERIE.bat): 表示バージョンを `v0.3.2` に更新し、`OPEN-REVERIE-GUI.bat` 案内を追記。

### Track 3.2-4: 公開エクスポータ・ドキュメント・Suite #13
- [`scripts/export_public_repo.py`](../../scripts/export_public_repo.py): `REQUIRED_RELEASE_FILES` に `OPEN-REVERIE-GUI.bat` を追加（`runtime/ui_prefs.json` は `"runtime"` 除外対象として完全隔離）。
- [`README.md`](../../README.md)・[`README.ja.md`](../../README.ja.md)・[`docs/assets/reverie_core_architecture_overview.svg`](../../docs/assets/reverie_core_architecture_overview.svg): `v0.3.2` へ更新。公式キャッチコピー、純英語 SVG、`Godot` 前面記述ゼロを厳守。
- [`tests/test_native_gui_and_i18n.py`](../../tests/test_native_gui_and_i18n.py)（Suite #13・新規）: 5 つの決定的ゼロポップアップ検証チェックを実装。

---

## 2. 実測 KPI & ハード不変条件チェック結果

| 検証項目 | 基準（ゲート） | 実測値 | 判定 |
| :--- | :--- | :--- | :---: |
| `:18090` ステータス応答（未接続 `:18080` 時含む） | `< 200 ms` | **`158.4 ms`** | PASS |
| Brain ペアリング 3 状態遷移 (`standalone_demo` → `engram_loading` → `paired_online`) | 3 状態全確認 | すべて正常遷移 | PASS |
| クライアント強制切断・SSE 切断時トレースバック | `0` 行 | **`0` 行** | PASS |
| ネイティブ GUI 表示中 Private RAM | `< 45 MB`（目標 `~20–30 MB`） | **`30.0 MB`** | PASS |
| ネイティブ GUI 終了後（トレイ常駐時）UI RAM | `0 MB`（残存プロセス `0`） | **`0 MB`**（終了コード `0`） | PASS |
| ライブ言語切替 (`JA → EN` / `EN → JA`) | `< 50 ms` | **`6.36 ms`** / **`3.05 ms`** | PASS |
| トレイ GDI / USER ハンドルリーク（`enable_native_gui_menu=True`） | `<= 0` | **`0` / `0`** | PASS |
| `ui_avatar.html` サイズ・外部 URL | `< 68 KB`・`0` 件 | **`44.71 KB`**・**`0` 件** | PASS |
| `ui_hud.html` サイズ・外部 URL | `< 62 KB`・`0` 件 | **`43.28 KB`**・**`0` 件** | PASS |
| 簡体字リーク文字（8 文字種）検出数 | `0` 件 | **`0` 件** | PASS |
| `.bat` 4 本の文字コード・改行コード | 純 ASCII + CRLF | **4/4 純 ASCII + CRLF** | PASS |
| 追加 pip パッケージ数（`.venv`） | `0` 件（`stdlib + psutil` のみ） | **`0` 件**（`psutil==7.2.2` のみ） | PASS |
| 前面ドキュメント（README / SVG）の `Godot` 記述 | `0` 件（`./sdk/godot_csharp/` パス除く） | **`0` 件** | PASS |
| 公開エクスポータ（`export_public_repo.py`）PII / バイナリ監査 | `0` 違反（1 コミット） | **`0` 違反** | PASS |

---

## 3. 全 13 スイート回帰テスト実行ログ

実行コマンド: `.venv\Scripts\python.exe` により `tests/test_*.py` 全 13 本を順次実行（`port=0`、`play_audio=False`、`root.withdraw()`、ブラウザ起動 `0` 回）。

| # | テストスイート | 結果 | 所要時間 | 出力サマリー |
| :-: | :--- | :-: | --: | :--- |
| 01 | `test_adaptive_presence_and_habits.py` | PASS | 0.90s | `3/3` |
| 02 | `test_approved_actions_and_cleanup_plan.py` | PASS | 1.63s | `3/3` |
| 03 | `test_avatar_stage_and_power_saver.py` | PASS | 2.03s | `5/5` |
| 04 | `test_daemon_and_sleep_e2e.py` | PASS | 9.10s | `2/2` |
| 05 | `test_dual_brain_async_and_callbacks.py` | PASS | 2.78s | `3/3` |
| 06 | `test_godot_csharp_sdk.py` | PASS | 3.27s | `2/2`（.NET 8 ビルド＆50 Hz 検証） |
| 07 | `test_mod_governor_safety.py` | PASS | 0.58s | `2/2` |
| 08 | `test_native_gui_and_i18n.py`（**Suite #13**） | PASS | 27.28s | `5/5 CHECKS PASS` |
| 09 | `test_oss_release_readiness.py`（Suite #12） | PASS | 13.15s | `4/4 CHECKS PASS` |
| 10 | `test_privacy_and_policy.py` | PASS | 1.64s | `3/3` |
| 11 | `test_sensory_v05_bridge.py` | PASS | 1.48s | `3/3` |
| 12 | `test_tray_hotkeys_and_log_watcher.py`（Suite #10） | PASS | 1.32s | `3/3`（10 項目後方互換維持） |
| 13 | `test_v06_streaming_and_preemption.py` | PASS | 3.40s | `3/3` |

**合計**: **`13/13` スイート PASS（41/41 検証項目 PASS）**
