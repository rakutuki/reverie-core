# Phase 3 (`v0.3.0`) Execution Prompt — `reverie-core` (2.5D Live2D-Style Layered Companion Stage, Auto-Avatar Game Power Saver, Zero-Console Win32 Tray & Hotkeys, Build Log Watcher & Godot 4 C# SDK)

`<WORKSPACE_ROOT>\reverie-core`（現在 `v0.2.0` タグ / `HEAD c4fa786`、既存全 8 スイート / 22 テスト PASS）において、`GEMINI.md`（§4 の 4-Tier クォータ節約サブエージェント委譲ポリシーを含む）および更新済み `docs/00_MASTER_ARCHITECTURE.md`（`v0.3` ロードマップ統合版）に基づき、**`reverie-core` Phase 3 (`v0.3.0`)** を実装し、オフライン決定論テスト全 11 スイートおよび Windows 11 実機無音 E2E スモーク監査まで完走してください。

---

## 0. 事前必読ドキュメントと絶対厳守ルール（Hard Invariants）

作業開始前に必ず以下を確認してください（`GEMINI.md` §4 の Tier-1〜Tier-4 ルールに従い、既存 Live2D HTML のリグ座標調査などは Tier-2、ファイル非重複の並列実装・単体テストは Tier-3 `claude-dispatcher`、Win32 トレイ／ハンドル解放・Path Jail 監査は Tier-4＋フォールバック時のメイン直接レビューを活用すること）。

1. `reverie-core` 側:
   - `GEMINI.md`
   - `docs/00_MASTER_ARCHITECTURE.md`
   - `docs/results/PHASE2_V06_DUAL_BRAIN_AUDIT.md`
2. 既存 2D Live2D 風 26 レイヤーアバター仕様の参照（**読み取り専用 — 外部フォルダ内のファイルは 1 バイトも変更・移動・削除しないこと、また数十 MB の PNG を Git にコピーしないこと**）:
   - ローカル非公開フォルダ内の `<PERSONAL_ARCHIVE_DIR>/<custom_avatar_layers>/avatar_rig_spec.md`（全 26 レイヤー PNG 名・1664×2496 基準ピボット座標・5 母音・白目 `source-atop` 虹彩クリップ・2 次バネダンパー髪物理・6 衣装オーバーレイ仕様）
   - 必要箇所のみ参照: `<PERSONAL_ARCHIVE_DIR>/<custom_avatar_layers>/avatar_rig_preview.html`
3. C# SDK スタイル参照（**読み取り専用 — `engram-kernel-ai` 側は 1 バイトも変更しないこと**）:
   - `engram-kernel-ai\sdk\godot_csharp\EngramKernelClient.cs`

### ハード不変条件（違反禁止）
1. **上流・外部資産完全不変 ＆ ゼロ追加依存**:
   - `engram-kernel-ai` リポジトリおよび外部アセットフォルダ（`<PERSONAL_ARCHIVE_DIR>`）への変更は **`0 bytes`**。
   - `reverie-core` の `.venv` は引き続き **Python 標準ライブラリ ＋ `psutil` のみ**（追加 `pip` パッケージ **`0` 個**、npm / 外部 CDN **`0` 個**）。
   - 大容量の PNG / VRM バイナリを Git リポジトリ内にコピーしないこと（ローカルディレクトリからの読み取り専用 Path-Jailed HTTP 配信 ＋ 画像不在時でも 100% 動作する単一 HTML 内蔵 Canvas2D プロシージャルアバターフォールバックとすること）。
2. **無音・ゼロポップアップ・Win32 ハンドルリークゼロ・`cp932` パイプ耐性**:
   - すべての自動テストおよび実機スモークテストでは **`play_audio=False`**・ブラウザ／ウィンドウポップアップ **`0` 回**・システムトレイ実アイコン残留 **`0` 個**（ヘッドレス／ドライラン検証モード対応）・`CeVIO-*` 音声 **`0` 件** を徹底すること。
   - Win32 `ctypes` 構造体・API（`WNDPROC`, `LPARAM`, `WPARAM`, `HWND`, `HICON`, `HMENU`, `NOTIFYICONDATAW` 等）は **64-bit Windows ABI 完全準拠** とし、破棄時に GDI / USER / Menu / Icon ハンドルおよびスレッドリークが **`0`** であることを検証すること。
   - 全 CLI・テスト `main()` 冒頭で `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` を設定すること。
3. **既存 Phase 1〜2（全 8 スイート）互換・OSS 公開クリーン分離 ＆ Git / PII 衛生**:
   - **OSS 公開クリーン分離原則（`GEMINI.md` §2.7 厳守）**: 将来このリポジトリをそのまま OSS 公開できるよう、**Git 追跡されるソースコード（`src/`）・SDK（`sdk/`）・テスト（`tests/`）・HTML（`ui_*.html`）の中には、特定個人のフォルダ名（例: `<PERSONAL_ARCHIVE_DIR>` や特定日付フォルダ名、個人キャラクター固有名詞）を一切ハードコードしてはならない**。
   - アバターレイヤーのリグ座標定義やパーツ対応表は汎用的な **`avatar_rig.json`（既定の標準 26 レイヤー `1664×2496` テンプレートをコード内汎用定数として持ち、任意のカスタムキャラクターパック側 `avatar_rig.json` で上書きできる仕組み）** として実装し、実機ユーザーのローカルキャラ画像フォルダ接続はすべて Git 追跡外の **`runtime/avatar.local.json` または環境変数 `REVERIE_AVATAR_ASSETS_DIR` / CLI `--avatar-assets-dir`** で外出し注入すること！
   - また `ModGovernor.write_reverie_meta()` で刻印する `reverie_meta.json` に公開区分フィールド **`"distribution_tier": "private_local"`**（既定値；明示スクラブ付きエクスポート時のみ `"sanitized_shareable"`）を追加し、「学習手順・エンジン（公開 OSS）」と「個人の学んだデータ（非公開 `runtime/` Vault）」がメタデータレベルでも明確に分離されるようにすること。
   - Loopback-only（非ローカル IP・偽装転送ヘッダは `HTTP 403`）、ポート `:8080` バインド禁止、`ui_hud.html < 62 KB` / `ui_avatar.html < 68 KB`（両方とも外部 `http(s)://` / CDN **`0` 件**）。
   - コード・テスト・監査レポート内にプライベート LAN IP（`<LAN_UPSTREAM_HOST>:8080`）、OS ユーザー名生パス（`<USER_HOME>`）、簡体字混入 **`0` 件**。完了時は `git commit` を行わず未コミット状態で報告すること。

---

## 1. Track 3-A: 汎用 2.5D Live2D 風レイヤー・アバターステージ ＆ Auto-Avatar Game Power Saver（`src/reverie/avatar/` 新設 + `src/reverie/server/ui_avatar.html`）

1. **汎用アバターパック＆状態マネージャー（`src/reverie/avatar/avatar_service.py`）**:
   - **OSS クリーンな外部アバターディレクトリ解決（個人フォルダ名・キャラ名ハードコード `0` 件）**:
     - 優先順：① CLI `--avatar-assets-dir` / `config.avatar_assets_dir` → ② 環境変数 `REVERIE_AVATAR_ASSETS_DIR` → ③ `runtime/avatar.local.json` 内の `"assets_dir"` → ④ `runtime/avatars/layers/`（Git 追跡外）。※ `src/` 内に `<PERSONAL_ARCHIVE_DIR>` 等の個人アーカイブパス文字列を絶対に書かないこと（実機ユーザーの既存 26 レイヤー資産と繋ぐ際は、セットアップヘルパーまたは `runtime/avatar.local.json` へのローカル設定保存で接続する）。
     - `assets_dir` 内に頭部ベース画像（例: `02b_head_face.png` または `avatar_rig.json` 指定のベースレイヤー）が存在する場合は `mode="layered_25d"` として許可拡張子（`.png`, `.webp`, `.jpg`, `.json`, `.vrm`）の読み取り専用ホワイトリストカタログを構築し、未設定・未配置時はエラーにせず `mode="procedural_2d"`（内蔵 Canvas2D 標準コンパニオン）で 100% 動作させる（将来の `.vrm` 配置時も `vrm_available: bool` スロットで安全配信できる構造とする）。
   - **厳格な Read-Only Asset Path Jail**:
     - `resolve_asset_bytes(filename)` はファイル名単体（`/`、`\`、`..`、`:`、隠しファイル、許可外拡張子は `AvatarAssetSecurityError` → `HTTP 403` 拒否）のみを解決し、解決先が `avatar_assets_dir` 直下かつ symlink 脱出がないことを検証してバイト列と `Content-Type`（＋ローカルキャッシュヘッダ）を返す。
   - **衣装・表示設定 ＆ Auto-Avatar Game Power Saver**:
     - `AvatarConfig`（`render_mode`: `"auto"` | `"layered_25d"` | `"procedural_2d"`, `outfit`: `"maid"` | `"hoodie"` | `"yukata"` | `"navy_dress"` | `"fantasy"` | `"bikini"`, `headdress`: `bool`, `auto_power_save_in_game`: `True`, `obs_chroma_bg`: `"transparent"` | `"dark"` | `"green"` | `"blue"`）を保持・ライブ切替可能にする。
     - `compute_effective_power_state(focus_state, engram_status)`：`auto_power_save_in_game=True` かつ（`focus_state == "IMMERSIVE_LOCK"` または `:18080` `auto_game.detected_games` 非空）のとき `power_saver_active=True`（目標 FPS `12`・物理揺れ簡略化・非発話時は静止省電力、発話チャンク到着時のみ口パク更新）を返し、SSE `avatar_state_change` でも通知する。
2. **単一オフライン HTML アバターステージ（`src/reverie/server/ui_avatar.html`、`< 68 KB`・外部 `http(s)://` `0` 件）**:
   - `GET /avatar` で配信（Edge/Chrome `--app=http://127.0.0.1:18090/avatar` でコンパクトなデスクトップキャラクター窓、または OBS 透過／クロマキー窓として利用可能）。
   - **2.5D Live2D 風 26 レイヤー描画エンジン ＋ 内蔵 Procedural 2D エンジン**:
     - `layered_25d` 利用可能時は標準 26 レイヤーリグ仕様（`1664×2496` 空間：`u = W / 1664` スケーリング、首ピボット `(832, 539)`、足元呼吸ピボット `(832, 2346)`、左右サイド髪 `(706, 405)` / `(938, 405)` ＆後ろ髪 `(832, 460)` の 2 次バネダンパー揺れ、白目 `03a_sclera.png` `source-atop` マスク内の `03b_iris.png` 独立視線、左右半分クリップによる独立瞬き／ウインク、5 母音＋閉口 `06_mouth_{smile,open,i,u,e,o}.png` の口中心 `(831, 486)` 連続スケール変形、衣装オーバーレイ切替）で描画する。
     - レイヤー未検出時（または手動 `procedural_2d` 切替時）は、同一キャンバス上で上品なアニメ調プロシージャル 2D コンパニオン（呼吸・瞬き・虹彩視線追従・5 母音口形・感情エフェクト）を描画する。
   - **`:18090/v1/events/stream` 完全連動（マイク不要の AI 発話直結リップシンク）**:
     - `tts_speech_chunk`（`utterance_id`, `chunk_index`, `is_final_chunk`, `audio_meta.rms_envelope_50hz`, `audio_meta.viseme_peaks`）をチャンク順に連結再生し、50 Hz（20 ms 刻み）で開口度と 5 母音（`a/i/u/e/o`）を滑らかに駆動する。Barge-In（`stop_tts`）時は即座に閉じ口（`smile`）へ戻す。
     - `gaze_target_xy`（画面座標、例 `[911, 573]`）を受信した際、画面サイズ正規化でその方向へ虹彩と顔の向きを滑らかに向け、数秒後に正面へ戻る。
     - `emotion` / `emotion_hint`（`warm`, `gentle`, `cheerful`, `proud`, `curious`, `sleepy`）で表情と感情エフェクト（赤面・星目・汗など）を切り替える。
     - コンパクトなオーバーレイ字幕吹き出し、衣装・背景（Dark / Green / Blue）・省電力バッジ切替ミニバー（`H` キーで UI を隠すクリーン配信モード対応）、およびワンクリック音声／チャット入力バーを備える。

---

## 2. Track 3-B: ゼロコンソール Win32 タスクトレイ常駐 ＆ グローバルホットキー（`src/reverie/tray/` 新設 + `START-REVERIE-TRAY.bat`）

1. **64-bit 安全 Win32 トレイ＆ホットキーコントローラ（`src/reverie/tray/win32_tray.py`）**:
   - **追加パッケージゼロ（`ctypes` 標準のみ）** で以下を実装する（テスト時は実際の OS トレイアイコンやホットキーを奪わずにコマンドディスパッチ・メニュー構築・ホットキー衝突縮退・クリーン終了を 100% 検証できる `headless_dry_run: bool = False` モードを備えること）：
     - `Shell_NotifyIconW` によるシステムトレイ常駐アイコン（コード生成の軽量 16×16 / 32×32 メモリアイコンまたは標準アプリケーションアイコン使用、終了時 `NIM_DELETE` + `DestroyIcon` + `DestroyMenu` + `DestroyWindow` 必須でハンドルリーク `0`）。
     - 右クリックポップアップメニュー：`Open Ambient HUD (/hud)` / `Open Avatar Stage (/avatar)` / `Presence: Adaptive` / `Presence: Companion Chat` / `Presence: Strict Silence` / `Screen Ask (stream_tts)` / `Barge-In Stop TTS` / `Trigger Sleep Consolidation` / `Revoke Privacy Unlocks` / `Exit Reverie`。
     - **グローバルホットキー（`RegisterHotKey` / `UnregisterHotKey`）**:
       - 既定バインド（設定変更・個別無効化可、`:18080` の `Alt+Shift+T/H/V/M` と非衝突）：
         - `Alt+Shift+R`: HUD / チャット窓オープン（またはクイックボイス呼びかけイベント発行）
         - `Alt+Shift+Q`: オンデマンド空間画面質問（`screen_ask` with `speak_tts=True, play_audio=config_default`）
         - `Alt+Shift+X`: 即時 Barge-In 停止（`stop_tts`）
         - `Alt+Shift+A`: アバターステージ（`/avatar`）オープン
       - 他のアプリが既に同じホットキーを登録していて `RegisterHotKey` が `False` を返した場合、**例外で落ちず** `skipped_hotkeys` に記録して残りの機能で正常起動すること。
2. **CLI サブコマンド ＆ ゼロコンソール起動バッチ**:
   - `reverie tray [--port 18090] [--engram-url http://127.0.0.1:18080] [--open-avatar] [--open-hud] [--no-hotkeys]` を `src/reverie/cli.py` に追加（デーモンを同一プロセス内で起動し、トレイの `Exit` またはシグナルで `daemon.stop()` とトレイ破棄を `< 1 秒` でクリーン完了させる）。
   - リポジトリルートに `START-REVERIE-TRAY.bat` を追加（`.venv\Scripts\pythonw.exe` があればコンソール窓を出さずに `reverie.cli tray --open-avatar` をバックグラウンド起動、`--console` 指定時は `python.exe` で起動）。

---

## 3. Track 3-C: 軽量ビルド／エラーログウォッチャー ＆ Godot 4 C# 単一ファイル SDK（`src/reverie/senses/log_watcher.py` & `sdk/godot_csharp/`）

1. **インクリメンタル・ビルド／エラーログウォッチャー（`src/reverie/senses/log_watcher.py`）**:
   - 監視対象ログファイルリスト（`config.watched_log_paths` または `POST /v1/senses/watch_log` でランタイム登録可能。Path Jail として登録ワークスペースルートまたは `runtime/` 配下の `.log` / `.txt` のみ許可し、`.env` や認証ファイルは `PrivacyFilter` で拒否）のファイルサイズと最終読み取りオフセット `offset` を保持し、追記差分のみを $O(1)$ シーク（最大読み取りチャンク上限 `64 KB`）で検査する。
   - Python `Traceback` / C# `error CS\d+` / Rust `error[E\d+]` / `FAILED` / `Build FAILED` パターンを検知して `scrub_sensitive_text()` でサニタイズし、`daemon.run_sense_tick()` と統合する：
     - エラー検知時、`ApprovedActionRunner.propose_action("enqueue_background_task", ...)` 付きの提案カード（*「ログにビルド／テストエラーが出ているみたい。裏ワーカーで原因箇所を洗っておこうか？」*）を生成し、`AdaptivePresenceEngine` ゲート通過時に HUD / アバターへ配信する（1 クリック承認で Phase 2 の `DualBrainCoordinator` 裏調査ジョブがそのまま走り出す閉ループ）。
2. **Godot 4 (.NET 8 / C# 12) 単一ファイル非同期クライアント SDK（`sdk/godot_csharp/`）**:
   - `sdk/godot_csharp/ReveriePartnerClient.cs`（外部 NuGet 依存 **`0` 個**、`System.Net.Http` / `System.Text.Json` のみ、全非同期メソッド `ConfigureAwait(false)` 徹底）および `sdk/godot_csharp/README.md` を作成する：
     - `GetStatusAsync`, `GetAvatarStateAsync`, `SetPolicyAsync`, `SendChatAsync`, `AskScreenAsync`, `StopTtsBargeInAsync`, `ApproveActionAsync`, `RollbackActionAsync`
     - **`SubscribeEventsAsync(CancellationToken)`**: `:18090/v1/events/stream` を非同期ストリーミング購読して型付き `ReverieSseEvent` を逐次返し、さらにゲーム／3D VRM ノードの `_Process(double delta)` からそのまま呼べる **`LipSync50HzPlayer`**（`tts_speech_chunk` のチャンクキュー連結＋経過時間に応じた現在の `mouthOpen [0..1]`・現在母音 `currentVowel`・視線 `gazeTargetXY`・感情 `currentEmotion` を $O(1)$ で補間計算するヘルパークラス）を同一ファイル内に同梱する。

---

## 4. Track 3-D: `:18090` デーモン統合 ＆ Ambient HUD ナビゲーション更新（`daemon.py`, `ui_hud.html`, `pyproject.toml`）

1. **`:18090` 新規エンドポイント追加（すべて Loopback-only `HTTP 403` 保護）**:
   - `GET /avatar` : `ui_avatar.html` 配信
   - `GET /v1/avatar/state` ＆ `POST /v1/avatar/config` : 現在のアバターモード（`layered_25d` / `procedural_2d`）、利用可能衣装一覧、アクティブ衣装、`power_saver_active`（ゲーム連動省電力状態）、ホットキー状態の取得・変更
   - `GET /v1/avatar/assets/<filename>` : Path-Jailed ローカルレイヤー PNG / アセット読み取り専用配信
   - `GET /v1/senses/watched_logs` ＆ `POST /v1/senses/watch_log` : ビルド／エラーログ監視パスの確認・登録・即時スキャン
2. **`ui_hud.html` 連携リンク ＆ パッケージバージョン `"0.3.0"` 更新**:
   - `ui_hud.html`（`< 62 KB`・外部 URL `0` 件維持）のヘッダに `[ 🎭 Avatar Stage ]`（`/avatar` を開くボタン）と監視ログエラー検知バッジを追加する。
   - `pyproject.toml`（`package-data` の `server/*.html` で `ui_avatar.html` も自動包含されることを確認）、`src/reverie/__init__.py`、`daemon.py` のバージョンを `"0.3.0"` に更新し、`uv pip install -e .` を同期する。

---

## 5. Track 3-E: 決定論テスト全 11 スイート ＆ Windows 11 実機無音 E2E スモーク監査

1. **新規オフライン決定論テスト 3 スイート追加（既存 8 本と合わせて計 11 スイート、すべて `port=0`・`play_audio=False`・ポップアップ `0`・合計 `< 35 秒` 完走）**:
   - `tests/test_avatar_stage_and_power_saver.py` :
     - ① 一時モックレイヤーディレクトリ（ダミー PNG 配置）での `layered_25d` 認識・`GET /v1/avatar/assets/02b_head_face.png` 配信・パストラバーサル（`../`, `.env`, `.exe`, `:`）の `HTTP 403` 遮断、② アセット不在時の `procedural_2d` 無エラー自動フォールバック、③ 衣装切替（`POST /v1/avatar/config`）、④ 3D ゲーム検知（`IMMERSIVE_LOCK` または `:18080` `auto_game.detected_games=["Godot.exe"]`）時の `power_saver_active == True` 自動遷移と終了後の `False` 復帰、⑤ `ui_avatar.html` `< 68 KB` ＆ 外部 `http(s)://` `0` 件 ＆ `tts_speech_chunk` 5 母音リップシンク JS ハンドラ存在検証。
   - `tests/test_tray_hotkeys_and_log_watcher.py` :
     - ① `Win32TraySupervisor(headless_dry_run=True)` でのメニュー構築・各トレイアクション（Presence 3 モード切替、Barge-In、Privacy Revoke、Sleep Trigger）ディスパッチ・ホットキー衝突時の非クラッシュ `skipped_hotkeys` 記録・クリーン停止（スレッド／ハンドルリーク `0`）、② Windows 実機上での短時間オフスクリーントレイメッセージウィンドウ生成→破棄の GDI/USER ハンドル差分 `Δ <= 0`（リークゼロ）検証、③ `BuildLogWatcher` の $O(1)$ 追記シークエラー検知 → 秘密トークンスクラブ → `enqueue_background_task` 提案カード生成 → 1 クリック承認による `DualBrainCoordinator` 裏調査ジョブ完走までの閉ループ検証（ワークスペース外パスや `.env` 監視登録の拒否テスト含む）。
   - `tests/test_godot_csharp_sdk.py` :
     - `sdk/godot_csharp/ReveriePartnerClient.cs` の静的契約検査（外部 NuGet `0`・全 `await` の `ConfigureAwait(false)` 遵守・ハードコード LAN IP `0`）に加え、環境に `dotnet` CLI が存在する場合は一時インメモリ／一時フォルダ `.csproj` で実際に `dotnet build` → テストハーネス実行して稼働中の `ReverieDaemon(port=0)` と `GetStatusAsync` ＆ `SubscribeEventsAsync`（`tts_speech_chunk` → `LipSync50HzPlayer` 母音・開口度補間）E2E 通信を実測検証する（`dotnet` 不在環境では静的 AST/正規表現検査へグレースフルフォールバック）。
2. **Windows 11 実機無音 E2E スモーク（48 TOPS NPU `:18080` + 外部 26 レイヤー実資産の `runtime/avatar.local.json` ローカルバインド確認）**:
   - Git 追跡コード側には個人フォルダ名を一切書かず、一時実行ディレクトリ（および必要に応じユーザー用の Git 非追跡 `runtime/avatar.local.json`）に既存の 26 レイヤーフォルダパスを外出し指定して読み取り専用マウント（元フォルダ変更 `0 B` 確認）し、`/v1/avatar/state`（`mode="layered_25d"`, 利用可能レイヤー・6 衣装認識）と画像配信を確認する。あわせて実機 `:18080`（`engram-kernel-ai v0.6.0`、`play_audio=False` 無音・ポップアップ `0`）からの `speak_stream` で `:18090/v1/events/stream` へ流れる `tts_speech_chunk` 50 Hz 波形・`gaze_target_xy`・ゲームモード連動 `power_saver_active`・`reverie_meta.json` の `"distribution_tier": "private_local"` 刻印・終了後の残存スレッド／孤児 PID **`0` 件**・`engram-kernel-ai` / 外部アセットフォルダ変更 **`0 B`** を検証する。
   - さらに `src/`, `sdk/`, `tests/` 内に個人アーカイブフォルダ名（`<PERSONAL_ARCHIVE_DIR>` 等）・OS ユーザー名・プライベート LAN IP が **`0` 件** であることを自動スキャンで証明すること。
3. **監査レポート出力 ＆ 未コミットクリーン報告**:
   - 全実測値を `docs/results/PHASE3_AVATAR_TRAY_AND_SDK_AUDIT.md`（プライベート LAN IP・OS ユーザー名・簡体字混入 `0` 件）に記録し、**全 11 スイート PASS** を確認したうえで、`git commit` は行わず報告してください。
