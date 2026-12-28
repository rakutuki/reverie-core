# Phase 2 (`v0.2.0`) Execution Prompt — `reverie-core` × `engram-kernel-ai v0.6.0` (Async Dual-Brain Reflex/Worker Lanes, Sentence-Streaming TTS, `P0/P1/P2` Preemption, Approved Action Runner & Storage Cleanup Planner)

`<WORKSPACE_ROOT>\reverie-core`（現在 `v0.1.0` タグ / `HEAD 4c19e14`、既存全 5 スイート / 13 テスト PASS）において、`GEMINI.md`（§4 の 4-Tier クォータ節約サブエージェント委譲ポリシーを含む）および更新済み `docs/00_MASTER_ARCHITECTURE.md`（`v0.2`）に基づき、上流 **`engram-kernel-ai v0.6.0`**（タグ `v0.6.0` / `HEAD 1da0390`、全 33 スイート / 156 項目 PASS）の新規 API・SSE 契約を全面統合した **`reverie-core` Phase 2 (`v0.2.0`)** を実装し、オフライン決定論テスト全スイート（既存 5 本＋新規 Phase 2 スイート群）および Windows 11 実機 48 TOPS NPU 静音 E2E ベンチマーク監査まで完走してください。

---

## 0. 事前必読ドキュメントと絶対厳守ルール（Non-Negotiable Invariants）

作業開始前に必ず以下を確認してください（メインエージェントのクォータ節約のため、`GEMINI.md` §4 の Tier-1〜Tier-4 ルールに従い、外部リポジトリの長いコード照合は Tier-2、ファイル非重複の並列実装・単体テストは Tier-3 `claude-dispatcher`、高難度の並行性／セキュリティ精査は Tier-4＋フォールバック時のメイン直接最終レビューを活用すること）。

1. `reverie-core` 側:
   - `GEMINI.md`
   - `docs/00_MASTER_ARCHITECTURE.md`
   - `docs/results/PHASE1_V05_SENSORY_MVP_AUDIT.md`
2. `engram-kernel-ai v0.6.0` 側（**読み取り専用 — `engram-kernel-ai` 内のファイルは 1 バイトたりとも変更しないこと**）:
   - `<WORKSPACE_ROOT>\engram-kernel-ai\08_manuals\05_V06_STREAMING_PREEMPTION_AND_ASYNC_DUAL_BRAIN_SPEC.md`（Track A / B / C 全体仕様書）
   - `<WORKSPACE_ROOT>\engram-kernel-ai\05_poc_and_eval\results\STAGE20_STREAMING_TTS_AND_PREEMPTION_AUDIT.md`（実機 NPU 計測値・入出力契約）
   - 必要箇所のみ抜粋参照: `poc/poc_a_router/ek_daemon.py`（`POST /v1/voice/speak_stream`, `GET /v1/scheduler/status`, `/v1/status` 内 `"scheduler"` ＆ `"auto_game"`, `X-Engram-Priority` / `"priority"`, `"stream_tts": true`）

### ハード不変条件（違反禁止）
1. **上流不変 ＆ ゼロ追加依存**:
   - `engram-kernel-ai` リポジトリの `git diff` / `git status` は **`0 bytes`** を維持すること。
   - `reverie-core` の `.venv` は引き続き **Python 標準ライブラリ ＋ `psutil` のみ**（追加 `pip` パッケージ **`0` 個**、npm / 外部 CDN **`0` 個**）。
   - `reverie-core` 単体常駐 Private RAM **`< 60 MB`**、アイドル CPU **`< 0.5%`**、3D ゲーム中 GPU 負荷 **`0%`** を維持すること。
2. **無音・ゼロポップアップ・`cp932` パイプ耐性**:
   - すべての自動テストおよび実機 NPU ベンチマークは **`play_audio=False`**・画面ポップアップ **`0` 回** で実行し、音声エンジンは Microsoft OneCore / Desktop 音声のみを使用すること（**`CeVIO-*` 音声の列挙・指定・起動は絶対禁止**）。
   - すべての CLI・テストスクリプトの `main()` 冒頭に `if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")` を配置し、`PYTHONUTF8=1` 無しの Windows `cp932` パイプ実行でも一切クラッシュしないこと。
3. **Phase 1 (`v0.1.0`) 可変ポリシー・セキュリティ・衛生基準の 100% 維持**:
   - `PolicyConfig`（`presence_mode`, `observation_mode`, `privacy_categories`, `grant_temporary_unlock` 非有限 TTL 拒否付き口頭一時委任アンロック、`< 0.05 ms` `cached_fast` 事前検査）と既存 5 テストスイートの後方互換を 100% 維持すること。
   - Loopback-only 境界（非ループバック IP および偽装 `X-Forwarded-For` / `Forwarded` は `HTTP 403`）、ローカルポート `:8080` バインド禁止、`ModGovernor` 4 重安全ガード（`runtime/managed_mods/` Path Jail・`authored_by == "reverie-core"`・`:18080` `Pinned` 保護・`.trash/` 退避＆復元）。
   - `ui_hud.html` は単一ファイル **`< 62 KB`** かつ外部 `http(s)://` / CDN **`0` 件**。
   - コード・テスト出力・監査レポート内のプライベート LAN IP（`<LAN_UPSTREAM_HOST>:8080` にマスク）、OS ユーザー名生パス（`<USER_HOME>` にマスク）、および簡体字混入 **`0` 件**。完了時は `git commit` を行わず未コミット状態で報告すること。

---

## 1. Track 2-A: `EngramKernelClient` (`v0.6.0` 完全対応)・オフライン高速プローブ・`P0/P1/P2` 優先度 ＆ ストリーミング TTS 中継（`engram_client.py`, `voice_hud_relay.py`, `screen_query_bridge.py`, `sleep_consolidator.py`）

1. **`EngramKernelClient` の `v0.6.0` 拡張 ＆ オフライン高速プローブ（`src/reverie/memory/engram_client.py`）**:
   - **`fast_probe_timeout_sec` の導入（既定 `0.8` 秒）**:
     - `health()`, `status()`, `scheduler_status()` 等の軽量死活・テレメトリ取得では短い `fast_probe_timeout_sec` を使用し（または `_request(..., timeout_sec=...)` で呼び出し単位上書き可能にし）、`:18080` 未起動時のオフライン縮退応答を従来の `~2.6 s` から **`< 1.0 s`** へ高速化する（推論・コンパイル系は従来通り `timeout_sec=30.0` 秒を維持）。
   - **優先度伝播（`X-Engram-Priority` ヘッダ ＋ JSON `"priority"`）**:
     - `_request()` に `priority: str | None = None`（`"p0"` | `"p1"` | `"p2"`）を追加し、指定時は HTTP ヘッダ `X-Engram-Priority: <prio>` を付与する（POST JSON ペイロード側にも未設定なら `"priority": <prio>` を添える）。
   - **新規 `v0.6.0` API メソッド追加**:
     - `voice_speak_stream(...) -> dict[str, Any]` : `POST /v1/voice/speak_stream`（`prompt`, `messages`, `system_prompt`, `persona_id`, `max_new_tokens`, `temperature`, `priority="p0"`, `lang`, `voice_hint`, `rate`, `play_audio=False`, `emit_hud=True`, `speaker_label`, `emotion_hint`, `gaze_target_xy`, `region_tag`, `ttl_ms`）。※ `voice_hint` に `"cevio"`（大文字小文字不問）が含まれる指定はクライアント側でも安全のため空文字（既定 OneCore/Desktop 音声）へサニタイズして拒否すること。
     - `scheduler_status() -> dict[str, Any]` : `GET /v1/scheduler/status`（`p0_count`, `p1_count`, `p2_count`, `preempt_count`, `barge_in_abort_count`, `last_preempt_latency_ms`, `active_priority`, `queue_depths`）。
     - `perception_translate_query(..., stream_tts: bool = False, priority: str = "p0", ...)` および `translate(..., stream_tts: bool = False, priority: str = "p1", ...)` の `"stream_tts"` / `"priority"` 対応。
     - `chat_completions(..., priority: str = "p1", ...)` 対応。
2. **`tts_speech_chunk` 完全中継 ＆ 上流直結 Barge-In ＆ アクティブ発話状態追跡（`src/reverie/sensory/voice_hud_relay.py`）**:
   - `speak_stream(...)` ラッパーを追加（`strict_silence` 中の `proactive=True` 能動声かけ時は `suppressed` を返して無音抑止し、明示会話・引き受け相槌・非 `strict_silence` の完了コールバックは `priority="p0"` で `:18080/v1/voice/speak_stream` を呼ぶ）。
   - **SSE リレーのチャンク重複排除と状態追跡**:
     - `:18080/v1/hud/events` から届く `event_type == "tts_speech_chunk"` について、`utterance_id`, `chunk_index` (`0..N-1`), `is_final_chunk` (`bool`), `committed_text`, `tts_commit_delta`, `persona_id`, `emotion_hint`, `gaze_target_xy`, `audio_meta`（`duration_ms`, `rms_envelope_50hz`, `viseme_peaks`）を 1 フィールドも落とさず `:18090/v1/events/stream` へ中継する（`event_id` が同一チャンク間でユニーク、または `(utterance_id, chunk_index)` 複合キーで誤って第 2 チャンク以降を重複破棄しないよう `_mark_new()` を必ず検証・補強すること！）。
     - `TurnTakingCallbackGate` が「今ストリーミング発話／再生中か」を $O(1)$ で参照できるよう、進行中 `utterance_id`（`is_final_chunk=False` 受信〜推定再生完了または `stop_tts` まで）および最後の音声アクティビティ時刻 `last_speech_end_mono` をスレッドセーフに追跡する `is_speaking_active()` プロパティを提供する。
   - **上流直結 Barge-In**:
     - `stop_tts()` 呼び出し時、`:18080/v1/voice/tts/stop` を即座に叩いて上流 NPU の進行中ストリーマまで 1 トークン境界キャンセルさせ、ローカルの `is_speaking_active()` 状態も即クリアする。
3. **全 `P2_BACKGROUND` 背景リクエストへの優先度付与 ＆ `preempted: true` 非エラー再試行制御（`screen_query_bridge.py`, `sleep_consolidator.py`, `daemon.py`）**:
   - `ScreenQueryBridge.ask_screen()`（オンデマンド画面質問）は `priority="p0"`、かつ `speak_tts=True` 時は `stream_tts=True`（`:18080` が `stream_tts` 結果を返した場合は二重で単発 `voice_tts_speak` を呼ばないよう制御し、レガシー応答時のみフォールバック）に対応する。
   - `ScreenQueryBridge.run_ambient_screen_digest_tick()`（背景画面学習）および `SleepConsolidator.run_sleep_cycle()` 内の背景要約／推論呼び出しにはすべて `priority="p2"`（`X-Engram-Priority: p2`）を付与する。
   - 上流から HTTP `200` `{"status": "preempted", "preempted": True, "partial_text": "..."}` が返った場合、**絶対にエラーや失敗として扱わず**、`status="preempted_deferred"` として記録し、`p2_retry_backoff_sec`（例: 次回センスティック以降、`P0` アイドル確認後、最大リトライ回数制限付き）で静かに再試行するキュー制御を実装する。

---

## 2. Track 2-B（Track C 本丸）：NPU `P0` 即時相槌 × 裏ワーカー非同期デュアルブレイン ＆ 会話切れ目コールバック（`src/reverie/agency/dual_brain.py` 新設 + `daemon.py` 統合）

新規モジュール `src/reverie/agency/dual_brain.py` を作成し、「喋りながら裏で重い調査・作業を同時進行する」2 レーン協調エンジンを実装してください。

1. **重作業トリアージ判定（`classify_dual_brain_request(text, body)`）**:
   - 明示フラグ `body.get("async_job") is True`、または自然言語の重作業依頼パターン（例: *「裏で〜を調査して」「ビルドログ／エラー原因を詳しく洗っておいて」「ワークスペース横断で〜を探してまとめて」「あとで〜を比較レポートにして」* 等。単発の短い質問・挨拶・画面翻訳・用語登録・口頭アンロックは誤爆させないこと）を軽量判定し、`{needs_background_job: bool, job_kind: str, brief_topic: str}` を返す。
2. **Fast Reflex Lane（System 1：引き受け相槌の即時ストリーミング発話 & NPU 即解放）**:
   - `needs_background_job == True` のとき：
     1. `BackgroundJobRegistry` に新規ジョブ（`job_id`, `query`, `job_kind`, `active_project`, `state="queued"`, `stage="initializing"`, `created_at`）を即登録し、SSE `job_queued` を配信する。
     2. `:18080/v1/voice/speak_stream`（`priority="p0"`, `max_new_tokens=48`, `play_audio=play_audio`）またはオフライン縮退テンプレートで 1 文の簡潔な引き受け相槌（例: *「了解、裏でログと原因を洗っておくね！終わったら声をかけるから、そのまま作業を続けてて。」*）を発話生成し、ワーカースレッドを非同期起動したうえで **ワーカー完了を待たずに HTTP レスポンス（`route="dual_brain_accepted"`, `job_id`, `ack_reply`, `first_audio_ready_ms`）を即返却して NPU を解放** する。
3. **Background Worker Lane（System 2：3 段階ワーカー自動選択 ＆ `P2` プリエンプト耐性実行）**:
   - 専用デーモンワーカープール（上限同時実行数 `max_concurrent_jobs=2`、シャットダウン時 `cancel_event` で `< 1 秒` クリーン停止）でジョブを実行し、ステージ進行ごとに `BackgroundJobRegistry`（`state="running"`, `stage`, `progress_pct`）と SSE `job_progress` を更新する。
   - **3 段階ワーカー選択ロジック（`select_worker_tier()`）**:
     1. **Tier-1 (`deep_cortex_remote`)**: `config.deep_cortex_url`（例: `<LAN_UPSTREAM_HOST>:8080/v1/chat/completions`、実 IP は設定ファイル／環境変数注入のみとしコード内ハードコード禁止）または登録カスタムワーカーコールバックが設定かつ高速ヘルスプローブ OK の場合、PII スクラブ済みペイロードで Tier-1 へ送信。
     2. **Tier-2 (`local_non_game_subworker`)**: Tier-1 未設定／オフライン時、`:18080/v1/status` の `auto_game.detected_games` が空かつ現在の `focus_state != "IMMERSIVE_LOCK"` であれば、ローカルワークスペース解析（対象プロジェクトの直近エピソード・ログ・Markdown FTS5 横断収集）＋サブワーカー要約を実行。
     3. **Tier-3 (`npu_p2_slice`)**: 外出先や 3D ゲーム稼働中は、収集した要約コンテキストを `:18080/v1/chat/completions`（または生成 API）へ **`priority="p2"`（`X-Engram-Priority: p2`）** で投入する。もし途中でユーザーの `P0` 会話が割り込んで `{"status": "preempted", "preempted": True}` が返った場合は、`stage="yielded_to_p0_chat"`（`preempt_yield_count += 1`）を記録し、短いバックオフ（例: `0.3〜0.8 s`）後に自動リトライして完走させる（最大リトライ超過時はローカル構造化サマリへ安全フォールバック）。
4. **進捗認識雑談（Progress-Aware Companion Chat）**:
   - 裏ジョブが `queued` / `running`（または完了コールバック待機中）の間に `POST /v1/chat` で通常の雑談や *「さっき頼んだ調査どうなった？」* が来た場合、ワーカーを一切ブロックせず `BackgroundJobRegistry.build_context_snippet()`（1〜2 行の簡潔なジョブ状況）をシステムプロンプトへ注入し、NPU `P0`（`speak_stream=True` 指定時は `/v1/voice/speak_stream`）で現在の進行ステップを自然に即答する。
5. **会話切れ目コールバックゲート（`TurnTakingCallbackGate`）**:
   - ジョブ完了時、結果サマリ（PII スクラブ済み）と推奨フォローアップアクション（例: `save_research_note` 承認ボタン）を完了待機キューへ格納する。
   - 以下の **全条件** が揃うまで音声コールバック発話をホールドする（`poll_callbacks()` はセンスティックおよびテストからの明示トリガーの両方で評価可能にする）：
     1. 音声キャプチャ VAD が発話中でないこと（`:18080` の最新 `voice.vad_active` / ローカル VAD フラグが `False`）。
     2. `voice_relay.is_speaking_active()` が `False` かつ直近発話終了から `min_turn_gap_sec`（既定 `1.5` 秒、テスト時は設定変更可）以上経過していること。
     3. `focus_state != "PRIVACY_SHIELD"` であること。
     4. **`presence_mode` 分岐**:
        - `presence_mode == "strict_silence"` の場合：**音声（TTS）は一切発声せず**（`tts_spoken=False`）、フォーカス非奪取の HUD 完了カード（SSE `job_completed_callback`, `silent_card_only=True`）のみを静かに配信して完了とする。
        - `companion_chat` または `adaptive_learned`（会話可能タイミング / `MICRO_PAUSE` 等）の場合：`:18080/v1/voice/speak_stream`（`priority="p0"`, `play_audio=False` デフォルト）で 1〜2 文の相棒口調完了報告を発話しつつ、SSE `job_completed_callback` で詳細カード＋1 クリック承認アクション（調査ノート保存等）を配信する。

---

## 3. Track 2-C: ホワイトリスト制 1 クリック Approved Action Runner ＆ ロールバック台帳（`src/reverie/agency/action_runner.py` 新設 + `episodes_db.py`）

1. **`action_audit_log` テーブル追加（`src/reverie/memory/episodes_db.py`）**:
   - 既存 DB マイグレーション互換を保ちつつ `action_audit_log`（`id`, `action_id`, `action_kind`, `status`, `target_summary`, `params_json`, `rollback_json`, `created_at`, `executed_at`, `rolled_back_at`）を追加する。
2. **ホワイトリスト制 `ApprovedActionRunner`（`src/reverie/agency/action_runner.py`）**:
   - **任意シェル実行（`subprocess` / `os.system` / `eval`）は絶対禁止**。以下の安全・可逆なホワイトリスト `action_kind` のみを受理し、未知の `action_kind`・期限切れ／不正な `approval_token`・改ざんパラメータは `ActionSecurityViolationError`（HTTP `403`）で拒否する：
     1. `glossary_upsert` : 用語ペアを `GlossaryCurator.upsert_term()` で登録（`rollback`：登録前の値への復元または `delete_glossary`）。
     2. `apply_mod_profile` : 指定 `.aimod` のマウントまたは 2-Slot バジェット適用（`rollback`：適用前マウント状態へのアンマウント／復元）。
     3. `save_research_note` : ジョブ調査結果やメモを `runtime/notes/<safe_slug>.md`（`runtime/notes/` Path Jail 厳守・パストラバーサル拒否・`scrub_sensitive_text()` 適用済み）へアトミック保存（`rollback`：`runtime/notes/.trash/` への退避）。
     4. `compact_managed_mods` : `ModGovernor` の整理プランを実行して対象自己生成 Mod を月次アーカイブ統合／`.trash/` 退避（`rollback`：退避された `trash_entry` 群の `restore_from_trash`）。
     5. `enqueue_background_task` : 承認された定型調査タスクを `BackgroundJobRegistry` へ投入（`rollback`：ジョブのキャンセル `cancel_job`）。
   - `propose_action(...)` でワンタイム `approval_token`（HMAC または暗号学的乱数 `secrets.token_urlsafe(24)`、有効期限 TTL 付き）を発行し、`approve_action(action_id, approval_token)` で検証・実行、`rollback_action(action_id)` で逆操作を実行して SSE `action_executed` / `action_rolled_back` を配信する。

---

## 4. Track 2-D: 世代・容量認識 Mod 整理プランナー ＆ `:18090` API / Ambient HUD `v0.2.0` アップグレード（`mod_governor.py`, `daemon.py`, `ui_hud.html`, `cli.py`）

1. **世代・容量認識 `plan_storage_cleanup()`（`src/reverie/memory/mod_governor.py`）**:
   - 既存の 4 重安全ガードと `evaluate_storage_and_govern()` を維持したまま、現在の Vault 使用量・Mod 総数（`max_managed_mods`）・トピック／月別の古い世代（`max_generations_per_topic`, 既定 `5`）をスキャンして **非破壊の整理見積もりプラン**（`candidates`, `estimated_reclaim_bytes`, `compaction_groups`, `pinned_protected_count`）を返す `plan_storage_cleanup()` を実装する。
   - 整理候補が見つかった場合、`ApprovedActionRunner` の `compact_managed_mods` アクション付き提案カードを生成でき、承認実行後にいつでも `.trash/` からワンクリック復元できることを保証する。
2. **`:18090` デーモン API 拡張（`src/reverie/server/daemon.py`）**:
   - `GET /v1/status` に `:18080` の `scheduler` スナップショット、アクティブ／待機中 `jobs` サマリ、保留中 `actions` 件数を追加。
   - `POST /v1/chat` に `stream_tts: bool`（既定 `False`、音声モード時は `True` で `/v1/voice/speak_stream` 利用）および重作業自動トリアージ（`dual_brain_accepted`）＋進捗認識コンテキスト注入を統合。
   - `POST /v1/sensory/speak_stream` : `/v1/voice/speak_stream` 中継エンドポイント。
   - `GET /v1/jobs` ＆ `POST /v1/jobs/enqueue` ＆ `POST /v1/jobs/cancel` ＆ `POST /v1/jobs/poll_callbacks`
   - `GET /v1/actions` ＆ `POST /v1/actions/propose` ＆ `POST /v1/actions/approve` ＆ `POST /v1/actions/rollback`
   - `POST /v1/mods/managed/plan_cleanup`
3. **Ambient Companion HUD `v0.2.0`（`src/reverie/server/ui_hud.html`）**:
   - **単一 HTML `< 62 KB`・外部 `http(s)://` / CDN `0` 件厳守** のまま以下を統合する：
     - **`tts_speech_chunk` 連続 50 Hz 口パク再生キュー**: `chunk_index = 0..N-1` の `rms_envelope_50hz` / `viseme_peaks` を `utterance_id` 単位でシームレスにキュー連結して口パク波形バーを駆動し、Barge-In（`stop_tts`）時に即時フラッシュ停止する。
     - **Dual-Brain Background Jobs ミニバー**: 実行中ジョブのステージ進捗表示・キャンセルボタン・完了レポートカード表示。
     - **Approved Actions カード & Rollback 履歴**: 提案アクションの `[承認して実行 (Approve)]` と実行後の `[元に戻す (Rollback)]` ボタン。
     - **NPU Scheduler & Storage Cleanup 表示**: `:18080` の `P0/P1/P2` キュー・プリエンプト回数バッジと、`[整理プラン見積もり]` → 承認退避 → `.trash/` 復元導線。
4. **CLI 拡張（`src/reverie/cli.py`）**:
   - 既存サブコマンドを維持しつつ `reverie jobs`（一覧・投入・キャンセル）および `reverie actions`（一覧・承認・ロールバック）を追加し、`pyproject.toml` と `daemon.py` のバージョン表記を `"0.2.0"` へ更新する。

---

## 5. Track 2-E: オフライン決定論テスト全 8 スイート ＆ Windows 11 実機 48 TOPS NPU (`engram-kernel-ai v0.6.0`) 無音 E2E ベンチマーク監査

1. **`tests/_mock_engram_v05.py` の `v0.6.0` 上位互換拡張（既存 5 スイート無破壊）**:
   - `POST /v1/voice/speak_stream`（複数チャンク分割＋`/v1/hud/events` への `tts_speech_chunk` `chunk_index=0..N-1, is_final_chunk=True` SSE 配信＋`stop_tts` による途中キャンセルシミュレーション）、`GET /v1/scheduler/status`、`X-Engram-Priority: p0|p1|p2` 記録、およびテスト用 `simulate_p2_preemption` フック（`P2` リクエストに `{"status": "preempted", "preempted": True, "partial_text": "..."}` を返す機能）を追加する。
2. **新規オフライン決定論テスト 3 スイート追加（既存 5 本と合わせて計 8 スイート、すべて `port=0`・`play_audio=False`・外部プロセス不要で合計 `< 25 秒` 完走）**:
   - `tests/test_v06_streaming_and_preemption.py` :
     - `speak_stream` 呼び出しから `:18080/v1/hud/events` → `:18090/v1/events/stream` への `tts_speech_chunk`（`chunk_index=0..N-1`, `is_final_chunk`, 50 Hz `rms_envelope_50hz`）が欠落・重複ゼロで全チャンク中継されること。
     - `VoiceHudRelay` の `CeVIO-*` `voice_hint` 拒否サニタイズ、および Barge-In（`/v1/sensory/stop_tts`）による上流キャンセル伝播と `is_speaking_active()` 即時解除。
     - `ambient_screen_learn` / `sleep` の `X-Engram-Priority: p2` ヘッダ付与、`preempted: true` 応答時の非エラー扱い＆自動バックオフ再試行完走、および `:18080` 未起動時の高速プローブ（`< 1.2 秒` 以内に `/v1/status` が `offline_degraded` 応答）検証。
   - `tests/test_dual_brain_async_and_callbacks.py` :
     - 重作業依頼チャットでワーカー完了を待たず即座に `dual_brain_accepted`（引き受け相槌＋`job_id`）が返り、ジョブ実行中に ① 通常の雑談 と ② *「さっきの調査どうなった？」* への進捗スナップショット入り即答がブロックゼロで成立すること。
     - 裏ジョブが `Tier-3 (npu_p2_slice)` 実行中に `P0` 会話プリエンプション（`preempted: true`）を受けても自動リトライで完走すること。
     - `TurnTakingCallbackGate` 検証：① VAD アクティブ中 または 別発話再生中は完了コールバック発話がホールドされ、無音区間到達後に発火すること、② `presence_mode == "strict_silence"` 時は音声（TTS）が `0` 回で HUD 完了カードのみ静かに届くこと。
   - `tests/test_approved_actions_and_cleanup_plan.py` :
     - ホワイトリスト外 `action_kind`・不正／期限切れ／再利用 `approval_token`・`runtime/notes/` 外パストラバーサルの `HTTP 403` 遮断。
     - `glossary_upsert`, `save_research_note`（秘密トークン自動スクラブ確認）, `compact_managed_mods`（`plan_storage_cleanup()` → 承認統合退避 → `rollback` による `.trash/` 完全復元）の実行＆ワンクリック・ロールバック往復検証。
3. **Windows 11 実機 48 TOPS NPU (`engram-kernel-ai v0.6.0`) 無音 E2E ベンチマーク監査**:
   - 一時作業ディレクトリ・`play_audio=False`・画面ポップアップ `0` 回・OneCore/Desktop 音声限定（`CeVIO-*` ゼロ）で実機 `:18080`（`v0.6.0` NPU デーモン）と `:18090`（`reverie-core v0.2.0`）を接続し、以下 4 項目を実測する：
     1. **文単位ストリーミング発話 ＆ `:18090` 50 Hz `tts_speech_chunk` 中継実測**: `POST /v1/sensory/speak_stream`（相棒口調 2〜3 文）の `first_audio_ready_ms` vs `total_wall_ms`（高速化倍率）、全チャンクの `:18090/v1/events/stream` 到達順序（`0..N-1`, 末尾 `is_final_chunk=True`）、重複・欠落 `0` 文字、簡体字 `0` 件。
     2. **実機 `P2 -> P0` プリエンプション耐性**: `reverie-core` から `priority="p2"` の背景タスクを走らせている最中に `priority="p0"` の相棒ストリーミング発話を投入し、上流 `/v1/scheduler/status` の `preempt_count` 加算・`last_preempt_latency_ms`（`< 60 ms` 目安）と、中断された `P2` タスクの自動リトライ完走を確認。
     3. **喋りながら裏作業（Track C Dual-Brain E2E）**: 重い調査ジョブを依頼 → ① 即時引き受け相槌（`dual_brain_accepted`）返却レイテンシ、② 裏ジョブ実行中の進捗質問（*「さっきの調査どうなった？」*）への無遅延応答、③ ジョブ完了後の `TurnTakingCallbackGate` 完了報告コールバック＋`save_research_note` 1 クリック承認保存＆ロールバック完走を確認。
     4. **フットプリント ＆ ゼロリーク確認**: `reverie-core` 単体 Private RAM（`< 60 MB`）、オフライン高速 `/v1/status` 応答時間（`< 1.0 s`）、終了後の残存スレッド／孤児ワーカー PID **`0` 件**、一時ディレクトリ完全削除、および **`engram-kernel-ai` 側 `git status` / `git diff` == `0 B`**。
4. **監査レポート出力 ＆ 未コミットクリーン確認**:
   - 全実測結果を `docs/results/PHASE2_V06_DUAL_BRAIN_AUDIT.md`（プライベート LAN IP・OS ユーザー名・簡体字混入 `0` 件）にまとめ、**全 8 スイート PASS** と両リポジトリの衛生状態を確認したうえで、`git commit` は行わず報告してください。
