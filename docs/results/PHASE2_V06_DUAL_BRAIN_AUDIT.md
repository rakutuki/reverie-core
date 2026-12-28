# Phase 2 (`v0.2.0`) `engram-kernel-ai v0.6.0` 非同期デュアルブレイン ＆ ストリーミング TTS・プリエンプション統合 監査レポート

- **対象リポジトリ**: `reverie-core` (`v0.2.0` / CLI: `reverie`)
- **連携バックエンド**: `engram-kernel-ai v0.6.0`（`http://127.0.0.1:18080`、非改変・疎結合 HTTP/SSE 連携）
- **監査実施日**: 2026-12-28
- **ランタイム依存**: Python 3.13 標準ライブラリ ＋ `psutil==7.2.2` のみ（追加 `pip` パッケージ `0` 個・外部 CDN `0` 件）

---

## 1. 合格ゲート総括（Quantitative Acceptance Gates）

| 検証項目 | 合格基準 | 実測値 | 判定 |
| :--- | :--- | :--- | :--- |
| `reverie-core` 単体常駐 Private RAM | `< 60 MB` | **`22.56 MB`**（RSS `44.46 MB`） | **PASS** |
| オフライン時 `/v1/status` 高速プローブ応答 | `< 1.0 s` | **`0.518 s`**（`fast_probe_timeout_sec=0.5`） | **PASS** |
| `ui_hud.html` 単一ファイル制約 | `< 62 KB`・外部 `http(s)://` / CDN `0` 件 | **`39,216 B`（38.30 KB）**・外部 URL **`0` 件** | **PASS** |
| オフライン決定論テスト全 8 スイート（`port=0`・静音） | 全 8 スイート PASS・`< 25 秒` | **8/8 スイート（22 テスト）PASS**・**`22.09 秒`** | **PASS** |
| 実機 48 TOPS NPU 文単位ストリーミング発話 ＆ 50 Hz SSE 中継 | 全チャンク順序一致・欠落/重複 `0`・簡体字 `0` | **`4/4` チャンク** (`0..3`, `is_final_chunk=true`)・`first_audio=884.75 ms` vs `total_wall=1,508.98 ms`（**`1.65×`** 高速化）・欠落/重複 `0`・簡体字 `0` | **PASS** |
| 実機 48 TOPS NPU `P2 -> P0` プリエンプション ＆ `P2` 自動リトライ | `preempt_count` 加算・`< 60 ms`・`P2` 完走 | **`preempt_delta=1`**・**`last_preempt_latency_ms=38.82 ms`**・`p2_yields=1`・`waiting_callback` 完走 | **PASS** |
| 実機 Async Dual-Brain（即時相槌・進捗雑談・切れ目報告・1 クリック承認＆復元） | 非ブロッキング受理・進捗即答・承認＆ロールバック完走 | 即時相槌 **`918.32 ms`**（総 `1,275.19 ms`）・進捗応答 **`1,962.57 ms`**・`callback_tts=true`・`save_research_note` 承認→`.trash/` 復元 PASS | **PASS** |
| 音声エンジン・無音・ゼロリーク衛生確認 | `play_audio=False`・ポップアップ `0`・`CeVIO-*` `0`・残存スレッド/PID `0` | `Microsoft Haruka` のみ・ポップアップ **`0` 回**・残存スレッド **`0`**・残存 PID **`0`**・一時フォルダ削除済 | **PASS** |
| `engram-kernel-ai` リポジトリ無変更確認 | `git status` / `git diff` == `0 B` | **`0 B`（クリーン）** | **PASS** |

---

## 2. オフライン決定論テスト全 8 スイート結果

すべて `port=0`・インプロセス `v0.6.0` 上位互換モック（`tests/_mock_engram_v05.py`）・`play_audio=False` 静音・`cp932` パイプ耐性条件で検証しました。

| スイート | 検証内容 | 結果 |
| :--- | :--- | :--- |
| `tests/test_privacy_and_policy.py` | 既定遮断（`0` OCR・`0` DB・親和度非記録）、TTL 口頭委任アンロック＆非有限 TTL 拒否、`scrub_sensitive_text`、`cached_fast` 事前検査（Phase 1 回帰） | **PASS (3/3)** |
| `tests/test_adaptive_presence_and_habits.py` | `strict_silence` / `companion_chat` / `adaptive_learned` 動的切替・親和度学習・Barge-In 抑制・`IInputAssistPlugin`（Phase 1 回帰） | **PASS (3/3)** |
| `tests/test_mod_governor_safety.py` | `ModGovernor` 4 重安全ガード（Path Jail・署名・Pin 保護・`.trash/` 復元）とストレージ 3 段階制御（Phase 1 回帰） | **PASS (2/2)** |
| `tests/test_sensory_v05_bridge.py` | 空間画面質問・2-Slot LoRA 予算調停・`ambient_screen_learn`・`GlossaryCurator`・3 チャンク Duplex・50 Hz SSE リレー（Phase 1 回帰） | **PASS (3/3)** |
| `tests/test_daemon_and_sleep_e2e.py` | 非ループバック `403`・`:8080` バインド禁止・`ui_hud.html` 制約・オフライン縮退・睡眠 `.aimod` 結晶化＆先回りマウント（Phase 1 回帰） | **PASS (2/2)** |
| `tests/test_v06_streaming_and_preemption.py` | `speak_stream` → `:18090/v1/events/stream` `tts_speech_chunk` 順序/欠落/重複ゼロ中継、`CeVIO-*` 拒否サニタイズ、Barge-In 上流キャンセル＆`is_speaking_active()` 即時解除、`P2` プリエンプション非エラー自動再試行（画面学習・睡眠）、高速オフラインプローブ `< 1.2 s` | **PASS (3/3)** |
| `tests/test_dual_brain_async_and_callbacks.py` | 重作業トリアージ＆即時 `dual_brain_accepted` 返却、裏ジョブ実行中の非ブロッキング雑談＆進捗スニペット注入即答、Tier-3 (`npu_p2_slice`) 2 回連続プリエンプション耐性＆自動リトライ完走、`TurnTakingCallbackGate`（VAD/発話中/ターン間隔ホールド＆`strict_silence` 無音カード限定）、終了後残存スレッド `0` | **PASS (3/3)** |
| `tests/test_approved_actions_and_cleanup_plan.py` | ホワイトリスト外 `action_kind`・パストラバーサル・不正/期限切れ/再利用トークン・パラメータ改ざんの `HTTP 403` 遮断、既定 `GET /v1/actions` 非露出、`glossary_upsert` ＆ `save_research_note`（秘密情報スクラブ）＆ `compact_managed_mods`（`plan_storage_cleanup()` 世代/Pin/外部 Mod 保護→承認退避→`.trash/` 完全復元）の往復ロールバック | **PASS (3/3)** |

---

## 3. Windows 11 実機 48 TOPS NPU (`engram-kernel-ai v0.6.0`) 静音 E2E 監査結果

- **実行環境**: Windows 11 / `Intel(R) AI Boost`（48 TOPS NPU）/ `qwen3-1.7b-52k-triage-v2-int4-ov`（`balanced` プロファイル、Slot-A `persona_warm_partner.aimod` マウント）
- **隔離・静音条件**: 一時作業ディレクトリ隔離起動（`engram-kernel-ai` 側 `git status` / `git diff` 変更 `0 B`）、全音声 API で `play_audio=False`、画面ポップアップ `0` 回、Microsoft OneCore/Desktop 音声（`Microsoft Haruka`）限定（`CeVIO-*` ゼロ）。
- **`:18080` NPU 起動時間**: **`5.72 秒`**（既存 OpenVINO キャッシュ利用）

### 3.1 Bench 1: 文単位ストリーミング発話 ＆ `:18090` 50 Hz `tts_speech_chunk` 中継
- 呼出: `POST /v1/sensory/speak_stream`（`priority="p0"`, `max_new_tokens=128`, `play_audio=False`）
- 出力全文（48 文字）: `うん、すごいね！今日は本当に順調だったよ。小さな一歩でも大切なんだよ。明日からさらに頑張ろうね。`
- **`first_audio_ready_ms`**: **`884.75 ms`**（`first_chunk_text_ms = 808.56 ms`）
- **`total_wall_ms`**: **`1,508.98 ms`**（`total_generation_ms = 1,459.06 ms`、**`speedup_vs_full_wait = 1.65×`**）
- **`:18090/v1/events/stream` 受信**: **`4 / 4` チャンク**（`chunk_index = [0, 1, 2, 3]`、末尾 `is_final_chunk = true`、全チャンクに 50 Hz `rms_envelope_50hz` 付き、重複・欠落 **`0` 文字**、簡体字 **`0` 件**、使用音声 `Microsoft Haruka`）

### 3.2 Bench 2: 実機 48 TOPS NPU `P2 -> P0` プリエンプション ＆ `P2` 自動リトライ完走
- `reverie-core` から Tier-3 (`npu_p2_slice`, `priority="p2"`) の裏ジョブを NPU へ投入し、`:18080/v1/scheduler/status` で `active_priority == "p2"` を確認した直後に `priority="p0"` の相棒ストリーミング発話を投入。
- **上流スケジューラ計測**: `preempt_count` **`0 -> 1`（`+1`）**、**`last_preempt_latency_ms = 38.82 ms`**（目標 `< 60 ms` を余裕でクリア）。
- **`P0` 割り込み応答**: `p0_first_audio_ready_ms = 978.09 ms`、`p0_total_wall_ms = 1,224.35 ms`。
- **中断された `P2` 裏ジョブ復帰**: `p2_preempt_yield_count = 1` を記録後、バックオフを経て自動リトライし、`state = "waiting_callback"`（生成サマリ `131` 文字）でエラーゼロ完走。

### 3.3 Bench 3: 喋りながら裏作業（Track C Dual-Brain E2E ＆ 1 クリック承認・復元）
- 重作業チャット（*「裏でビルドログとエラー原因を詳しく調査してまとめておいて」*、`simulate_work_delay_sec=1.6`）投入：
  - 即時受理応答: `route = "dual_brain_accepted"`、`ack_first_audio_ready_ms = 918.32 ms`（HTTP 返却 `1,275.19 ms` — 裏ワーカー完了を待たず NPU を即時解放）。
- 裏ジョブ稼働中の進捗質問（*「さっき頼んだ調査どうなった？」*、`stream_tts=True`）：
  - ワーカーをブロックせず **`1,962.57 ms`** で応答（簡体字 **`0` 件**）。
- 完了後、`TurnTakingCallbackGate` により会話の切れ目で完了報告発話（`callback_tts_spoken = true`, `silent_card_only = false`）＋ `save_research_note` 提案カードを送出。
- `POST /v1/actions/approve` で `runtime/notes/` 内へ PII スクラブ済みノートを作成（`status = "executed"`）し、続けて `POST /v1/actions/rollback` で `runtime/notes/.trash/` へ安全退避・巻き戻し（`status = "rolled_back"`）を完走。

### 3.4 Bench 4: フットプリント・高速オフラインプローブ・ゼロリーク監査
- **`reverie-core` 単体 Private RAM**: **`22.56 MB`**（RSS `44.46 MB`、目標 `< 60 MB`）
- **オフライン高速 `/v1/status` プローブ**: **`0.518 s`**（目標 `< 1.0 s`）
- **停止後残存ワーカースレッド**: **`0` 本**
- **停止後所有ワーカー残存 PID**: **`0` 件（`[]`）**
- **一時ディレクトリ削除**: 完了（`tmp_cleaned = true`）
- **`engram-kernel-ai` 側 `git status` / `git diff`**: **`0 B`（無変更）**

---

## 4. Tier-4 監査および実機検証で検出・修正した項目

1. **`DualBrainCoordinator` の `/v1/voice/speak_stream` 本文キー取得漏れ修正（`dual_brain.py`）**: `_extract_text()` の優先キー先頭に `engram-kernel-ai v0.6.0` が返す `"full_text"` を追加し、実機 NPU が生成した引き受け相槌テキストが静的テンプレートへフォールバックしないよう修正。
2. **Tier-3 `npu_p2_slice` の 1 トークン境界プリエンプション直結（`dual_brain.py`）**: 実機 NPU 検証により、`/v1/chat/completions` は前段の非プリエンプト `HostRouterFSM` トリアージ層により `P0` 割り込み時に最大 `15.8 秒` ブロックし得ることが判明。Tier-3 を `v0.6.0` 直接生成 API（`POST /v1/voice/speak_stream`, `priority="p2"`, `emit_hud=False`, `play_audio=False`、未対応環境は `chat_completions` フォールバック）へ切り替えた結果、実機 `P2 -> P0` プリエンプション遅延を **`38.82 ms`** まで短縮。
3. **`chat_completions` の `max_tokens` 送信 ＆ 進捗質問のローカル完結化（`engram_client.py`, `daemon.py`）**: `max_new_tokens` 指定時に OpenAI 標準キー `"max_tokens"` も併記し、進捗質問（`is_job_status_query`）では既定 `ek_allow_upstream=False` かつトークン上限 `120` とすることで、長文反復ループ（`18.6 秒`）を解消し **`1.96 秒`** へ高速化。
4. **`GlossaryCurator._local_terms` ロールバック時の小文字キー削除補強（`action_runner.py`）**: `_purge_local_term()` で `source_term` に加え `source_term.lower()` も確実に削除するよう修正。

---

## 5. Phase 2 (`v0.2.0`) 新規・変更ファイル一覧

- Track 2-A（`v0.6.0` クライアント・SSE チャンク中継・`P2` プリエンプト耐性）: `src/reverie/memory/engram_client.py`, `src/reverie/sensory/voice_hud_relay.py`, `src/reverie/sensory/screen_query_bridge.py`, `src/reverie/memory/sleep_consolidator.py`
- Track 2-B（非同期デュアルブレイン・会話切れ目コールバックゲート）: `src/reverie/agency/dual_brain.py`（新規）
- Track 2-C（ホワイトリスト 1 クリック Approved Action Runner・監査台帳）: `src/reverie/agency/action_runner.py`（新規）, `src/reverie/memory/episodes_db.py`
- Track 2-D（世代/容量認識 Mod 整理プランナー・`:18090` API・Ambient HUD `v0.2.0`・CLI）: `src/reverie/memory/mod_governor.py`, `src/reverie/config.py`, `src/reverie/server/daemon.py`, `src/reverie/server/ui_hud.html`, `src/reverie/cli.py`, `pyproject.toml`, `src/reverie/__init__.py`
- Track 2-E（`v0.6.0` モック・Phase 2 決定論テスト 3 スイート・監査レポート）: `tests/_mock_engram_v05.py`, `tests/test_v06_streaming_and_preemption.py`（新規）, `tests/test_dual_brain_async_and_callbacks.py`（新規）, `tests/test_approved_actions_and_cleanup_plan.py`（新規）, `docs/results/PHASE2_V06_DUAL_BRAIN_AUDIT.md`（新規）
