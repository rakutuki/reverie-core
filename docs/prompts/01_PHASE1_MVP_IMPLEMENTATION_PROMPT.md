# Phase 1 MVP + `v0.5.0` Sensory & Adaptive Presence Execution Prompt — `reverie-core`

`<WORKSPACE_ROOT>\reverie-core` において、`GEMINI.md`（サブエージェント委譲ポリシーおよび可変ポリシー憲法を含む）および `docs/00_MASTER_ARCHITECTURE.md` の最新仕様に基づき、48 TOPS NPU 常駐マイクロカーネル **`engram-kernel-ai v0.5.0`**（`http://127.0.0.1:18080`）をオーケストレーションする「常駐・対話・自律学習パートナー AI」の **Phase 1 MVP（`v0.5.0` 感覚器 ＆ 可変プレゼンス／自律学習ポリシー統合版）** を実装し、オフライン決定論テスト全スイートおよび Windows 11 実機 48 TOPS NPU 静音 E2E 監査まで完走してください。

---

## 0. 事前必読ファイルと絶対厳守ルール（Invariants & Policy Separation）

作業開始前に必ず以下を読み込んでください（クォータ節約のため `GEMINI.md` §4 のサブエージェント委譲ポリシーに従うこと）。
1. `<WORKSPACE_ROOT>\reverie-core\GEMINI.md`
2. `<WORKSPACE_ROOT>\reverie-core\docs\00_MASTER_ARCHITECTURE.md`
3. 連携先 `engram-kernel-ai v0.5.0` API 契約の参照（**読み取り専用 — `engram-kernel-ai` リポジトリ内のファイルは 1 バイトたりとも変更しないこと**）:
   - `<WORKSPACE_ROOT>\engram-kernel-ai\08_manuals\01_DEVELOPER_AIMOD_AUTHORING_TUNING_AND_OPS_MANUAL.md`（§5.3 全 HTTP API リファレンス）
   - `<WORKSPACE_ROOT>\engram-kernel-ai\08_manuals\04_TRANSLATION_GLOSSARY_AND_SPECULATIVE_TURBO_SPEC.md`（Stage-17〜19 仕様）
   - `<WORKSPACE_ROOT>\engram-kernel-ai\poc\poc_a_router\ek_daemon.py`（正確な入出力 JSON キー確認用）

### 固定不変条件と可変ポリシーの分離原則
- **外部肥大化フレームワーク禁止（固定）**:
  - `uv venv .venv` で仮想環境を作成し、ランタイム依存は **Python 標準ライブラリ ＋ `psutil` のみ** とすること（FastAPI, Uvicorn, Electron, LangChain, ChromaDB, Pillow, OpenCV, npm / 外部 CDN 等は一切導入禁止）。
  - 単体常駐 Private RAM **`< 60 MB`**、アイドル CPU **`< 0.5%`** を達成すること。
  - CLI・テストの `main()` 冒頭には `if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")` を入れること。
- **Mechanism と Policy の分離（ハードコード禁止の排除）**:
  - 初期既定値は安全・低負荷側（`presence_mode="adaptive_learned"`, `observation_mode="metadata_only"`, `default_shield=True`, `precheck_mode="cached_fast"`）としつつ、**ゲーム中雑談／AI からの声かけ・バックグラウンド画面/操作リズム自律学習・パスワード管理等の保護カテゴリおよび口頭代替委任アンロック・事前検査モードはすべて `PolicyConfig`（`GET/POST /v1/policy` ＆ HUD UI）からリアルタイムに可変切替できること**。
- **静音テスト徹底 ＆ 隔離 Vault 4 重安全ガード（固定）**:
  - すべての自動テストおよび実機 NPU ベンチマークでは必ず `play_audio=False`・画面ポップアップ `0` 回で静音実行すること。
  - `reverie-core` が自律生成・圧縮・退避できる `.aimod` は **`runtime/managed_mods/` 配下かつ `reverie_meta.json` に `"authored_by": "reverie-core"` を持つ純粋データ `.aimod` のみ** とする。
- **環境・ポート・Git 保護**:
  - `engram-kernel-ai` リポジトリおよび `%LOCALAPPDATA%\hermes` の既存設定を一切変更しないこと。
  - ローカル `:8080` はバインド禁止。`reverie-core` 既定は `127.0.0.1:18090`（自動テストはすべて `port=0` ＆ `v0.5.0` 互換モック `:18080`）。
  - `runtime/`, `managed_mods/`, `*.db`, `*.aimod`, プライベート LAN IP（`<LAN_UPSTREAM_HOST>:8080`）、OS ユーザー名生パス（`<USER_HOME>`）を Git やレポートに含めないこと。完了時は `git commit` を行わず未コミット状態で報告すること。

---

## 1. Track 1-A: パッケージ基盤・可変 `PolicyConfig`・高速事前検査プライバシー ＆ エピソード／癖学習 DB（`config.py`, `src/reverie/senses/`, `episodes_db.py`）

1. **`pyproject.toml`・`.venv` ＆ 動的 `PolicyConfig`（`src/reverie/config.py`）**:
   - `pyproject.toml`（`psutil>=5.9`, `[project.scripts] reverie = "reverie.cli:main"`）を作成し、`uv venv .venv` ＆ `uv pip install -e .` でセットアップする。
   - スレッドセーフかつ JSON 永続化可能な `PolicyConfig` を実装し、以下の可変パラメータを保持する：
     - `presence_mode`: `"strict_silence"` | `"companion_chat"` | `"adaptive_learned"`（既定 `"adaptive_learned"`）
     - `observation_mode`: `"metadata_only"` | `"ambient_screen_learn"` | `"input_habit_and_assist"`（既定 `"metadata_only"`、`ambient_screen_interval_sec`: 既定 `45.0` 秒・画面変化時のみサンプリング）
     - `privacy_categories`: `{"password_managers": True, "private_browsing": True, "auth_payment": True, "secret_files": True}`（カテゴリ別 ON/OFF 可変）
     - `precheck_mode`: `"cached_fast"`（既定：メモリキャッシュ参照 **`< 0.05 ms`**）| `"strict_live"`（Win32 直接取得 **`< 0.2 ms`**）| `"off"`（バイパス **`0.00 ms`**）
2. **64-bit 安全 Win32 知覚プローブ ＆ 操作リズム観測フック（`src/reverie/senses/win32_probe.py`）**:
   - `ctypes.windll.user32` / `kernel32` / `shell32` ＋ `psutil` を用い、`foreground_exe`, `foreground_title`, `pid`, `idle_sec`（`GetLastInputInfo`）、`is_fullscreen_or_busy`、および最新スナップショットのインメモリキャッシュ（`get_cached_window_snapshot()`、`cached_fast` 事前検査用）を提供する。
   - `observation_mode == "input_habit_and_assist"` 時に有効化される軽量な入力テンポ・停滞（手が急に止まった瞬間＝詰まり候補）統計トラッカーと、許可アプリスコープ限定の入力補助プラグインフック `IInputAssistPlugin` を備える。
3. **可変プライバシーフィルタ ＆ 口頭代替委任アンロック（`src/reverie/senses/privacy_filter.py`）**:
   - `PolicyConfig.privacy_categories` に応じて保護対象を動的に判定する。
   - **一時委任アンロック（`grant_temporary_unlock(scope, ttl_sec=120, reason="")` / `revoke_unlock()`）**: ユーザーが口頭やチャットで *「パスワードマネージャーの画面を見てログインを手伝って」* 等の代替操作委任を行った際、指定スコープ（例: `"password_managers"` や特定 `app_exe`）を TTL 秒間だけ一時解禁して画面認識・対話支援を許可する（期限切れで自動再ロック）。
   - **長期記憶スクラブ安全弁**: 一時アンロック中またはカテゴリ OFF 時であっても、長期 `.aimod` コンパイル時や外部上位 LLM 送信時に API キー・PEM 秘密鍵・生パスワードらしきトークン・プライベート LAN IP を `<REDACTED_SECRET>` / `<LAN_UPSTREAM_HOST>` に置換する `scrub_sensitive_text()` は独立して機能させる。
4. **ワークスペース推定・テレメトリ ＆ SQLite WAL + FTS5 短期記憶／癖学習 DB（`workspace_detector.py`, `system_telemetry.py`, `episodes_db.py`）**:
   - `active_project` の $O(1)$ 推定と `psutil` による RAM・CPU・ディスク空き容量（`ABUNDANT` / `CONSOLIDATE` / `PRESSURE`）計測を実装する。
   - `runtime/episodes.db` に以下の 5 テーブルを実装する：
     - `episodes`（デバウンス滞在記録・自律画面学習ダイジェスト要約）
     - `chat_turns`（会話履歴・感情タグ・参照 Mod）
     - `proposal_feedback`（カテゴリ別 `accepted_count`, `dismissed_count`, `snoozed_until`, `decay_weight`）
     - **`presence_affinity`（ユーザー癖・空気読み自律学習テーブル：`app_exe`, `focus_state`, `engaged_count`, `ignored_or_dismissed_count`, `stuck_assist_accepted`, 適応親和度スコア `affinity_score` `0.0..1.0`）**
     - `mod_lifecycle_audit`（Mod 生成・圧縮・退避・復元の全監査履歴）

---

## 2. Track 1-B: 可変プレゼンス・癖学習プロアクティブエンジン・`:18080` 先回り海馬 ＆ 睡眠 `.aimod` 結晶化（`src/reverie/agency/` & `src/reverie/memory/`）

1. **`UserFocusFSM` ＆ `AdaptivePresenceEngine`（`focus_fsm.py`, `proactive_gate.py`）**:
   - 5 ステート（`PRIVACY_SHIELD`, `IMMERSIVE_LOCK`, `DEEP_FLOW`, `MICRO_PAUSE`, `IDLE_REVERIE`）を遷移判定し、`PolicyConfig.presence_mode` に応じて能動声かけ・アドバイスを制御する：
     - **`strict_silence`**: `IMMERSIVE_LOCK` / `DEEP_FLOW` 中の能動提案・能動発声を `0` 件に抑止。
     - **`companion_chat`（ゲーム・作業しながら雑談＆声かけ）**: 3D ゲーム中（`IMMERSIVE_LOCK`）や作業中でもユーザーとの会話・音声通話を常時許可し、クールダウンを守りつつ自然な区切りで AI から *「今何やってるの？」「順調に進んでる？」* といったさりげないカジュアル声かけ（`casual_checkin`）や画面状況コメントを出せるようにする。
     - **`adaptive_learned`（癖・空気読み自律学習）**: `presence_affinity` の学習スコアを参照し、過去に雑談が歓迎されたゲーム／アプリでは `companion_chat` 的に振る舞い、逆に Dismiss / Barge-In された集中アプリでは無言見守りに徹しつつ、**高速入力が急にピタッと止まった停滞（Stuck Pause）や同一エラー反復を察した時だけさりげなくワンポイントアドバイス（`subtle_stuck_advice`）を出す**。
   - ユーザーの反応（返信した＝`record_engagement(engaged=True)` ／ Dismiss・Barge-In・タイムアウト無反応＝`record_engagement(engaged=False)`）で `presence_affinity` と `proposal_feedback` が自動更新される閉ループを実装する。
2. **`:18080` `EngramKernelClient` (`v0.5.0` 完全対応) ＆ `ContextPreWarmer`（`engram_client.py`, `context_prewarmer.py`）**:
   - `:18080` の全連携 API（`/health`, `/v1/status`, `/v1/chat/completions`, `/v1/mods/*`, `/v1/translate*`, `/v1/glossary*`, `/v1/perception/*`, `/v1/hud/*`, `/v1/voice/*`）を `urllib.request` でサポートし、未起動時は `offline_degraded` で安全縮退する。
   - `active_project` 切替時の `.aimod` 無音先回りマウント、および `official.studio.persona_warm_partner`（Slot-A）＋ `official.studio.skill_translate_ja_en`（Slot-B）同時使用時の `/v1/mods/tune`（`Σα <= 1.00`）バジェット調停を行う。
3. **Sleep `.aimod` Consolidator ＆ 4 重安全ガード `ModGovernor`（`sleep_consolidator.py`, `mod_governor.py`）**:
   - `IDLE_REVERIE` または手動 `sleep` 実行時、未結晶化エピソード（`ambient_screen_learn` で学んだ知見を含む）を長期スクラブ済み Markdown にまとめ、`:18080/v1/mods/compile` で `runtime/managed_mods/reverie.topic.<project>.aimod` 等へ純粋データ `.aimod` 化する。
   - `ModGovernor` の 4 重安全ガード（Path Jail `runtime/managed_mods/` 限定、`authored_by == "reverie-core"` 必須、`:18080` `Pinned` 保護、アンマウント後の `.trash/` 退避＆復元）を実装する。

---

## 3. Track 1-C: `engram-kernel-ai v0.5.0` 感覚器・自律画面学習・同時音声通訳・50 Hz リップシンク統合（`src/reverie/sensory/`）

1. **超高速事前検査＆委任対応・空間画面リゾルバ ＆ 自律画面学習器（`src/reverie/sensory/screen_query_bridge.py`）**:
   - `parse_screen_query_intent(text)` で *「今の画面の右下のアリスがなんて言っているか翻訳して音声で教えて」* 等の空間質問から `{is_screen_query, window_query, region_hint, speaker_hint, target_lang, style_mode, speak_tts}` を抽出する。
   - **高速可変事前検査（`< 0.05 ms`）**: `precheck_mode` に従い、`cached_fast` 時はインメモリ窓キャッシュ辞書のみ（HTTP 往復 `0` 回）で `PrivacyFilter`（一時委任アンロック `grant_temporary_unlock` 状態も考慮）を判定する。保護中かつ未アンロック時は `status="blocked", reason="privacy_shield_active", ocr_called=False` を即返し、アンロック済みまたは保護対象外なら `:18080/v1/perception/translate_query`（＋`speak_tts=True` 時は `:18080/v1/voice/tts/speak`）を実行する。
   - **自律画面学習ティック（`run_ambient_screen_digest_tick()`）**: `PolicyConfig.observation_mode == "ambient_screen_learn"` が有効な場合のみ、指定インターバルかつウィンドウ／状況変化時に `0%`-GPU の `:18080/v1/perception/screen` で画面テキスト概要を取得し、①現在の活動コンテキスト要約の `episodes.db` 追記、②未知の固有名詞・エラーコード候補の `GlossaryCurator` / アドバイス候補への供給を行う。
2. **自律専門用語・仮想用語キュレータ（`src/reverie/sensory/glossary_curator.py`）**:
   - 会話指示（*「Starlight Beacon は『星明りの灯台』と訳して」* 等）・ワークスペース用語ファイル・`ambient_screen_learn` 抽出候補から `:18080/v1/glossary/upsert`（`notes="authored_by:reverie-core"`、ユーザー手動登録語は `force_user_override=True` 無しでは上書きしない）へスコープ別登録し、睡眠パスで `runtime/managed_mods/reverie.glossary.<scope_slug>.aimod` として結晶化できるようにする。
3. **同時音声通訳 ＆ 50 Hz リップシンク／視線 SSE リレー（`src/reverie/sensory/voice_hud_relay.py`）**:
   - `:18080/v1/voice/*` を `presence_mode` 連動でラップ（`companion_chat` や明示通訳セッション中はゲーム中でも自然な音声会話を許可、Barge-In 停止時は `AdaptivePresenceEngine` にもフィードバックして空気読み学習に反映）。
   - 所有スレッド管理の **SSE Relay Client** で `:18080/v1/hud/events` を購読し、`source_bbox`, `gaze_target_xy`, `region_tag`, `speaker_label`, `committed_text`, `provisional_text`, `tts_commit_delta`, `persona_id`, `emotion_hint`, および **`audio_meta`（`duration_ms`, `voice_lang`, `rms_envelope_50hz`, `viseme_peaks`）** を欠落ゼロで `:18090/v1/events/stream` へリアルタイム統合配信する（`close()` 時は `< 1 秒` でクリーン終了）。

---

## 4. Track 1-D: 心身分離イベントバス（`:18090`）・ポリシー切替対応 Ambient HUD・CLI ＆ ランチャー（`src/reverie/server/` & `cli.py`）

1. **ローカルイベントバスデーモン（`src/reverie/server/daemon.py`, 既定 `127.0.0.1:18090` ループバック限定 `HTTP 403` 保護）**:
   - `GET /` ＆ `GET /hud`, `GET /health` ＆ `GET /v1/status`, `GET /v1/events/stream` (50 Hz アバター統合 SSE)
   - **`GET /v1/policy` ＆ `POST /v1/policy`**（`presence_mode`, `observation_mode`, `privacy_categories`, `precheck_mode` のライブ切替）
   - **`POST /v1/policy/privacy_unlock`**（口頭／明示代替委任用の TTL 付き一時アンロック発行 ＆ 即時再ロック `revoke`）
   - `POST /v1/chat`（口頭委任アンロック指示・空間画面質問・用語登録・ゲーム中雑談・通常相談を自動判別ディスパッチ）
   - `POST /v1/sensory/screen_ask`, `GET/POST /v1/sensory/glossary*`, `POST /v1/sensory/{voice_step,speak,stop_tts,capture/start,capture/stop}`
   - `GET /v1/proposals` ＆ `POST /v1/proposals/respond`, `POST /v1/sleep/trigger`, `GET/POST /v1/mods/managed*`
2. **Ambient Companion HUD（`src/reverie/server/ui_hud.html`）**:
   - **外部 CDN `0`・外部 `http(s)://` リテラル `0`・単一 HTML ファイル（`< 62 KB`）** で実装する：
     - ヘッダに **`Presence Mode` 3 段切替ピル（`Silent` / `Chat & Game` / `Adaptive`）** と **`Observation` トグル（`Meta` / `Screen Learn`）**、一時委任アンロック中カウントダウンバッジ
     - 感情バッジ、視線座標 `gaze_target_xy`、および **`rms_envelope_50hz` で滑らかに動く 50 Hz 口パク／ボイス波形パルスバー**
     - クイックバー：**`[ 👁 画面を聞く ]`**、**`[ 🎙 音声通訳 / 雑談 ]`**、**`[ 🔇 Barge-In ]`**
     - 提案／さりげない声かけカード枠、チャット欄、および折りたたみ式 **Memory, Glossary & Policy パネル**（空き容量バー、`managed_mods/` 一覧、`[睡眠整理]`、`.trash/` `[復元]`、プライバシー事前検査モード切替）
3. **CLI（`src/reverie/cli.py`）＆ `START-REVERIE.bat`**:
   - `reverie serve`, `reverie status`, `reverie policy`, `reverie sleep`, `reverie mods`, `reverie ask-screen "<質問>"` サブコマンドとワンクリック起動バッチ `START-REVERIE.bat` を整備する。

---

## 5. Track 1-E: 自動回帰テスト全 5 スイート ＆ Windows 11 実機 48 TOPS NPU (`v0.5.0`) 静音 E2E 監査

1. **オフライン決定論テストスイート（`tests/`、すべて `port=0` ＆ `v0.5.0` 互換インプロセスモック `:18080` ＆ `play_audio=False` で `< 20 秒` 完走）**:
   - `tests/test_privacy_and_policy.py` :
     - 既定 `default_shield=True` での `1Password.exe` / `InPrivate` / `.env` 遮断（`0` OCR 呼び出し・DB `0 B`）
     - **口頭代替委任を想定した `grant_temporary_unlock("password_managers", ttl_sec=2)` 中のみ対象窓の `screen_ask` が解禁され、TTL 経過または `revoke` 後に再び即座に遮断されること**、かつ長期スクラブ関数が認証トークンを `<REDACTED_SECRET>` へマスクすることの検証
     - `precheck_mode="cached_fast"` の単発検査時間が平均 **`< 0.1 ms`**（HTTP 往復 `0` 回）であり、`"off"` 切替も即座に効くことの計測
   - `tests/test_adaptive_presence_and_habits.py` :
     - `strict_silence`（ゲーム中能動発火 `0` 件）vs `companion_chat`（ゲーム中でも雑談応答＆ *「今何やってるの？」* カジュアル声かけ許可）の動的切替検証
     - `adaptive_learned` において、声かけへの返答継続で `presence_affinity` が上昇して声かけが許可され、逆に連続 Dismiss / Barge-In で自動沈黙へ学習適応すること、および高速入力急停止（Stuck Pause）時にさりげないアドバイス候補が出ることの検証
   - `tests/test_mod_governor_safety.py` : 4 重安全ガード（Path Jail 外遮断、`authored_by` 不在ユーザー Mod 保護、`:18080` `Pinned` 保護、`.trash/` 退避 → 復元の完全往復、Green/Yellow/Red ストレージ遷移）。
   - `tests/test_sensory_v05_bridge.py` : 空間画面質問（`右下` + `アリス` + `音声で`）、`ambient_screen_learn` 画面学習ティック、`GlossaryCurator`（非上書き保護＋`reverie.glossary.<scope>.aimod` 結晶化）、3 チャンク `voice_step` 重複ゼロ `tts_commit_delta`、Barge-In、および `:18080/v1/hud/events` → `:18090/v1/events/stream` の `gaze_target_xy` + 50 Hz `rms_envelope_50hz` + `viseme_peaks` 完全中継検証。
   - `tests/test_daemon_and_sleep_e2e.py` : 非ループバック `HTTP 403`、`/v1/policy*` ライブ切替、Context Pre-Warming、睡眠 `.aimod` 結晶化、`ui_hud.html` `< 62 KB` ＆ 外部 CDN / `http(s)://` `0` 件検証。
2. **Windows 11 実機 ＆ 48 TOPS NPU (`engram-kernel-ai v0.5.0`) 静音 E2E スモーク監査**:
   - 実機 `reverie-core` 常駐 Private RAM **`< 60 MB`**、`cached_fast` 事前検査 **`< 0.05 ms`** 実測、自律用語登録 → オフスクリーン多領域画面に対する `POST /v1/sensory/screen_ask`（相棒口調＋架空用語 `100%` 遵守・簡体字 `0`・静音 TTS → `:18090/v1/events/stream` での `gaze_target_xy` ＆ 50 Hz `rms_envelope_50hz` ライブ受信）→ 3 チャンク静音音声 Duplex → 実機 Sleep `.aimod` コンパイル＆1 ターン想起を確認する（テスト後、所有ワーカー PID 残存 `0` 件・一時データ完全掃除・`engram-kernel-ai` 側 `git status` 変更 `0 B` を検証）。
3. **監査レポート出力**:
   - 全実測値を `docs/results/PHASE1_V05_SENSORY_MVP_AUDIT.md`（プライベート LAN IP・OS ユーザー名・簡体字混入 `0` 件）に記録し、全 5 スイート PASS と `engram-kernel-ai` 無変更を確認して未コミット状態で報告してください。
