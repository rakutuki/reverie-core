# Phase 3 (`v0.3.0`) 2.5D レイヤー・アバターステージ、Win32 トレイ常駐、ビルドログウォッチャー ＆ Godot 4 C# SDK 監査レポート

- **対象リポジトリ**: `reverie-core` (`v0.3.0` / CLI: `reverie`)
- **連携バックエンド**: `engram-kernel-ai v0.6.0`（`http://127.0.0.1:18080`、非改変・疎結合 HTTP/SSE 連携）
- **監査実施日**: 2026-12-28
- **ランタイム依存**: Python 3.13 標準ライブラリ ＋ `psutil==7.2.2` のみ（追加 `pip` / NuGet / npm パッケージ `0` 個・外部 CDN `0` 件）
- **OSS 公開クリーン分離**: Git 追跡コード（`src/`, `sdk/`, `tests/`, `START-REVERIE-TRAY.bat`）への個人アーカイブフォルダ名・個人キャラクター固有名詞・OS ユーザー名・プライベート LAN IP ハードコード `0` 件

---

## 1. 合格ゲート総括（Quantitative Acceptance Gates）

| 検証項目 | 合格基準 | 実測値 | 判定 |
| :--- | :--- | :--- | :--- |
| `reverie-core` 単体常駐 Private RAM | `< 60 MB` | **`26.65 MB`**（RSS `47.78 MB`） | **PASS** |
| `ui_hud.html` 単一ファイル制約 | `< 62 KB`・外部 `http(s)://` / CDN `0` 件 | **`39,811 B`（38.88 KB）**・外部 URL **`0` 件** | **PASS** |
| `ui_avatar.html` 単一ファイル制約 | `< 68 KB`・外部 `http(s)://` / CDN `0` 件 | **`42,299 B`（41.31 KB）**・外部 URL **`0` 件** | **PASS** |
| オフライン決定論テスト全 11 スイート（`port=0`・静音） | 全 11 スイート PASS・`< 35 秒` | **11/11 スイート（32 テスト）PASS**・**`31.38 秒`**（`.NET 8` 実ビルド＆ライブ E2E 含む） | **PASS** |
| Windows 11 実機 Win32 ハンドルリーク検査 | `ΔGDI <= 0`・`ΔUSER <= 0`・残存スレッド `0` | **`ΔGDI <= 0`・`ΔUSER <= 0`・残存スレッド `0`**（可視トレイアイコン・ポップアップ `0`） | **PASS** |
| 外部 26 レイヤー実資産ローカルマウント（`runtime/avatar.local.json` 注入） | `layered_25d`・全 26 レイヤー・全 6 衣装・トラバーサル `403`・元フォルダ変更 `0 B` | **`26/26` レイヤー・`6/6` 衣装認識**・`02b_head_face.png` (`2,374,220 B`) 配信・`%2e%2e%2f` **`HTTP 403`**・元フォルダ変更 **`0 B`** | **PASS** |
| 実機 48 TOPS NPU ストリーミング発話 → `:18090` 50 Hz SSE 中継 | `play_audio=False`・全チャンク受信・50 Hz 波形＆視線中継・`CeVIO-*` `0`・簡体字 `0` | **`2/2` チャンク** (`[0, 1]`, `is_final_chunk=true`)・50 Hz 波形長 `[106, 189]`・ビゼームピーク `[53, 63]`・`gaze_target_xy: [911, 573]`・`Microsoft Haruka` のみ（`CeVIO-*` `0`・簡体字 `0`） | **PASS** |
| Auto-Avatar Game Power Saver 連動 | ゲーム検知時 `power_saver_active=True` (`12 fps`) → 終了後 `False` (`60 fps`) | ゲーム中 **`True / 12 fps`** → 終了後 **`False / 60 fps`**（`avatar_state_change` SSE 発行確認） | **PASS** |
| `reverie_meta.json` 公開区分刻印 | 既定 `"distribution_tier": "private_local"` | **`"private_local"`**（不正値は `ValueError` で拒否） | **PASS** |
| 上流・外部資産無変更 ＆ 終了時リーク確認 | `engram-kernel-ai` 変更 `0 B`・外部アセット変更 `0 B`・残存スレッド/PID `0` | `engram-kernel-ai` **`0 B`**・外部 26 レイヤー **`0 B`**・残存スレッド **`0`**・残存 PID **`0`** | **PASS** |

---

## 2. オフライン決定論テスト全 11 スイート結果

すべて `port=0`・インプロセス `v0.6.0` モック（`tests/_mock_engram_v05.py`）・`play_audio=False` 静音・ブラウザ/ポップアップ `0` 回・`cp932` パイプ耐性条件で検証しました。

| スイート | 検証内容 | 結果 |
| :--- | :--- | :--- |
| `tests/test_privacy_and_policy.py` | 既定遮断、TTL 口頭委任アンロック、`scrub_sensitive_text`、`cached_fast` 事前検査（Phase 1 回帰） | **PASS (3/3)** |
| `tests/test_adaptive_presence_and_habits.py` | プレゼンス 3 モード動的切替・親和度学習・Barge-In 抑制・`IInputAssistPlugin`（Phase 1 回帰） | **PASS (3/3)** |
| `tests/test_mod_governor_safety.py` | `ModGovernor` 4 重安全ガード（Path Jail・署名・Pin 保護・`.trash/` 復元）とストレージ 3 段階制御（Phase 1 回帰） | **PASS (2/2)** |
| `tests/test_sensory_v05_bridge.py` | 空間画面質問・2-Slot LoRA 予算調停・`ambient_screen_learn`・`GlossaryCurator`・Duplex・50 Hz SSE リレー（Phase 1 回帰） | **PASS (3/3)** |
| `tests/test_daemon_and_sleep_e2e.py` | 非ループバック `403`・`:8080` バインド禁止・`ui_hud.html` 制約・オフライン縮退・睡眠 `.aimod` 結晶化（Phase 1 回帰） | **PASS (2/2)** |
| `tests/test_v06_streaming_and_preemption.py` | `speak_stream` 50 Hz SSE 順序一致中継・`CeVIO-*` 拒否・Barge-In 中断・`P2` プリエンプション自動再試行（Phase 2 回帰） | **PASS (3/3)** |
| `tests/test_dual_brain_async_and_callbacks.py` | 非同期デュアルブレイン即時相槌・進捗雑談・`P2` 連続プリエンプション耐性・会話切れ目コールバックゲート（Phase 2 回帰） | **PASS (3/3)** |
| `tests/test_approved_actions_and_cleanup_plan.py` | ホワイトリスト外・トークン改ざん `403`・`glossary_upsert`/`save_research_note`/`compact_managed_mods` 承認＆ロールバック（Phase 2 回帰） | **PASS (3/3)** |
| `tests/test_avatar_stage_and_power_saver.py` | 一時レイヤー `layered_25d` マウント・Path Jail `403`・資産不在時 `procedural_2d` 自動フォールバック・衣装/背景ライブ切替・`IMMERSIVE_LOCK` ＆ `:18080` ゲーム検知連動省電力（`12 fps` ⇄ `60 fps`）・`ui_avatar.html`/`ui_hud.html` サイズ＆ゼロ URL 制約・`distribution_tier` 刻印 | **PASS (5/5)** |
| `tests/test_tray_hotkeys_and_log_watcher.py` | `Win32TraySupervisor(headless_dry_run=True)` の 10 メニュー実行＆ホットキー衝突時非クラッシュ `skipped_hotkeys` 記録、Windows 実機 `offscreen_window_only` の `ΔGDI <= 0` / `ΔUSER <= 0` リークゼロ検証、`BuildLogWatcher` の Path Jail `403` ＆ $O(1)$ 追記エラー検知→秘密スクラブ→`enqueue_background_task` 提案→1 クリック承認→裏ジョブ完走閉ループ | **PASS (3/3)** |
| `tests/test_godot_csharp_sdk.py` | `ReveriePartnerClient.cs` 静的契約（外部 NuGet `0`・全 `await` `ConfigureAwait(false)`・LAN IP/個人パス `0`）＋ **`.NET 8.0.424` 実 `dotnet build` → 実稼働 `ReverieDaemon(port=0)` ライブ接続（`GetStatusAsync`, `GetAvatarStateAsync`, `SetPolicyAsync`, `SendChatAsync`, `SubscribeEventsAsync` による `tts_speech_chunk` 受信 → `LipSync50HzPlayer` 50 Hz 開口度・5 母音補間 → `StopBargeIn()` 復帰）** | **PASS (2/2)** |

---

## 3. Windows 11 実機 48 TOPS NPU ＆ 外部 26 レイヤー実資産 無音 E2E スモーク結果

- **実行環境**: Windows 11 / `Intel(R) AI Boost`（48 TOPS NPU）/ `qwen3-1.7b-52k-triage-v2-int4-ov`（`:18080` ヘッドレス起動 `5.36 秒`、`play_audio=False` 無音、ポップアップ `0` 回）
- **外部 26 レイヤー資産マウント（ソースコード非ハードコード）**:
  - 一時作業ディレクトリ内の `runtime/avatar.local.json` へローカルレイヤーフォルダを外出し指定して起動。
  - `GET /v1/avatar/state`: `mode="layered_25d"`, `layered_25d_available=true`, **`available_layers=26`**, **`available_outfits=["maid", "hoodie", "yukata", "navy_dress", "fantasy", "bikini"]`**。JSON レスポンス内に OS ユーザー名・生パス非露出を確認。
  - `GET /v1/avatar/assets/02b_head_face.png`（`2,374,220 B`, PNG マジック一致）・`outfit_01_maid.png`（`2,489,737 B`）を配信し、URL エンコード済みトラバーサル要求は `HTTP 403` で遮断。
  - 実行前後の外部アセットフォルダ SHA-256 フィンガープリント完全一致（変更 **`0 B`**）。
- **実機 48 TOPS NPU 50 Hz ストリーミング発話＆視線中継**:
  - `POST /v1/sensory/speak_stream`（`priority="p0"`, `play_audio=False`, `gaze_target_xy=[911, 573]`, `emotion_hint="cheerful"`）
  - 出力全文: `今日も元気でいてね！少しでも温かい気持ちで過ごせたら嬉しいよ。`（簡体字 **`0` 件**）
  - `:18090/v1/events/stream` 受信: **`2/2` チャンク**（`chunk_indices=[0, 1]`, `is_final_chunk=true`）、50 Hz `rms_envelope_50hz` 長 `[106, 189]`、`viseme_peaks` 件数 `[53, 63]`、`gaze_target_xy=[[911, 573]]`、`first_audio_ready_ms=1,240.55 ms`、`total_wall_ms=1,261.01 ms`、音声 `Microsoft Haruka`（`CeVIO-*` **`0` 件**）。
- **省電力・フットプリント・ゼロリーク**:
  - `IMMERSIVE_LOCK` 遷移で `power_saver_active=true` (`target_fps=12`) → 通常窓復帰で `false` (`target_fps=60`)。
  - `reverie-core` 単体 Private RAM: **`26.65 MB`**（RSS `47.78 MB`）。
  - 終了後残存ワーカースレッド **`0` 本**、上流 NPU プロセス正常終了、`engram-kernel-ai` 側 `git status` 変更 **`0 B`**。

---

## 4. Tier-4 クロスモデル監査（`claude-opus-5-5-high`）および修正項目

フォールバックなしで `claude-opus-5-5-high` による読み取り専用セキュリティ・64-bit Win32 ABI・並行性監査を実施しました。64-bit Win32 構造体レイアウト（`WNDCLASSEXW=80 B`, `NOTIFYICONDATAW=976 B`, `ICONINFO=32 B`, `MSG=48 B`）、解放順序・デッドロック耐性・symlink 脱出遮断・C# `ConfigureAwait(false)` 準拠はすべて合格判定を得たうえで、検出された **P0 全 2 件・P1 全 4 件および主要 P2** をリリース前に全修正しました：

1. **[P0-1 修正] デーモン全体の CSRF・DNS リバインディング対策（`daemon.py`）**:
   - `is_loopback_client()` に `Host` のループバック検証、`Origin`（`"null"` 含む非ループバック拒否）、`Sec-Fetch-Site: cross-site` 遮断を追加。
   - `_read_json_body()` でボディ付き POST に対する非 JSON `Content-Type`（`text/plain` 等）の単純リクエスト CSRF を `HTTP 403` で拒否。
2. **[P0-2 修正] 秘密情報スクラブの抜け道封鎖 ＆ ログ切り詰め前全文スクラブ（`privacy_filter.py`, `log_watcher.py`）**:
   - `_KEY_VALUE_SECRET_RE` を `DB_PASSWORD=x`, `"client_secret": "x"`, `access_token=x` へ対応拡張し、途中切断 PEM、JWT (`eyJ...`)、AWS (`AKIA...`)、`github_pat_`、`xoxp-`、URL 埋め込み認証情報（`user:pass@`）のマスクを追加。
   - `BuildLogWatcher._scan_entry()` で 5 行窓切り詰め前にチャンク全文を `scrub_sensitive_text()` へ通すよう変更。
3. **[P1-1 修正] ログウォッチャーのプライバシー判定を `precheck_mode` から独立化（`log_watcher.py`）**:
   - `precheck_mode="off"` 設定時でも `login.log` / `payment.log` 等の保護ファイル名がすり抜けないよう、`PrivacyFilter._match_category()`（副作用なし）および `precheck_mode="cached_fast"` 明示呼び出しへ変更。
4. **[P1-2 / P1-3 修正] アバター資産 Path Jail 強化・TOCTOU 封鎖・同時配信制限（`avatar_service.py`, `daemon.py`）**:
   - カタログ照合＋解決後ファイル名一致チェック（8.3 短縮名回避防止）、単一 `open()` + `os.fstat()` + 上限読み取りによる TOCTOU 防止、`.json` の `avatar_rig.json` 限定、Windows 予約デバイス名（`CON`/`NUL`/`COM1` 等）拒否、`_deep_merge` 深さ上限追加。
   - `daemon._asset_semaphore = BoundedSemaphore(4)` による同時配信上限設定、`Cache-Control: private, max-age=300` 変更、500 エラーメッセージの `scrub_sensitive_text()` 適用。
5. **[P1-4 修正] Win32 トレイ再起動レース防止 ＆ ローカルハンドル解放（`win32_tray.py`, `cli.py`）**:
   - `start()` で旧スレッド生存中の多重起動を拒否し、`_window_thread_main()` の `finally` 解放をスレッドローカルハンドル基準に変更。`_cmd_tray()` も `daemon.start()` 直後から `try...finally` 保護へ強化。
6. **[C# SDK 修正] 長寿命 SSE タイムアウト分離 ＆ 空 `utterance_id` Barge-In 保護（`ReveriePartnerClient.cs`）**:
   - 内部生成 `HttpClient` を `Timeout.InfiniteTimeSpan` に設定し、通常 REST 呼び出しのみ linked `CancellationTokenSource` で個別タイムアウト適用。`viseme_peaks` の `"level"` キー対応および `StopBargeIn()` で空文字 `utterance_id` を停止リストへ混入させないガードを追加。

---

## 5. Phase 3 (`v0.3.0`) 新規・変更ファイル一覧

- **Track 3-A（汎用 2.5D レイヤーアバター ＆ Game Power Saver）**: `src/reverie/avatar/__init__.py`（新規）, `src/reverie/avatar/avatar_service.py`（新規）, `src/reverie/server/ui_avatar.html`（新規）
- **Track 3-B（ゼロコンソール Win32 トレイ常駐 ＆ グローバルホットキー）**: `src/reverie/tray/__init__.py`（新規）, `src/reverie/tray/win32_tray.py`（新規）, `START-REVERIE-TRAY.bat`（新規）
- **Track 3-C（ビルドログウォッチャー ＆ Godot 4 C# SDK）**: `src/reverie/senses/log_watcher.py`（新規）, `sdk/godot_csharp/ReveriePartnerClient.cs`（新規）, `sdk/godot_csharp/README.md`（新規）
- **Track 3-D（`:18090` 統合・CLI `tray`・Ambient HUD・`distribution_tier`・セキュリティ強化）**: `src/reverie/server/daemon.py`, `src/reverie/server/ui_hud.html`, `src/reverie/cli.py`, `src/reverie/config.py`, `src/reverie/memory/mod_governor.py`, `src/reverie/senses/privacy_filter.py`, `src/reverie/sensory/voice_hud_relay.py`, `src/reverie/__init__.py`, `pyproject.toml`
- **Track 3-E（新規決定論テスト 3 スイート ＆ 監査レポート）**: `tests/test_avatar_stage_and_power_saver.py`（新規）, `tests/test_tray_hotkeys_and_log_watcher.py`（新規）, `tests/test_godot_csharp_sdk.py`（新規）, `tests/test_v06_streaming_and_preemption.py`, `docs/results/PHASE3_AVATAR_TRAY_AND_SDK_AUDIT.md`（新規）
