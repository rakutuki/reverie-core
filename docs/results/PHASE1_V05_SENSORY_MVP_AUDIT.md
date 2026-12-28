# Phase 1 MVP + `v0.5.0` 感覚器 ＆ 可変プレゼンス統合 監査レポート

- **対象リポジトリ**: `reverie-core` (`v0.1.0` / CLI: `reverie`)
- **連携バックエンド**: `engram-kernel-ai v0.5.0`（`http://127.0.0.1:18080`、非改変・疎結合 HTTP/SSE 連携）
- **監査実施日**: 2026-12-28
- **ランタイム依存**: Python 3.13 標準ライブラリ ＋ `psutil==7.2.2` のみ（外部フレームワーク・CDN ゼロ）

---

## 1. 合格ゲート総括（Quantitative Acceptance Gates）

| 検証項目 | 合格基準 | 実測値 | 判定 |
| :--- | :--- | :--- | :--- |
| `reverie-core` 単体常駐 Private RAM | `< 60 MB` | **`20.89 MB`**（RSS `42.23 MB`） | **PASS** |
| `reverie-core` アイドル CPU 使用率 | `< 0.5%` | **`0.0%`**（定常アイドル計測） | **PASS** |
| `precheck_mode="cached_fast"` 事前検査遅延 | `< 0.05 ms`（HTTP 0 回） | **`0.00449 ms`**（1,000 回平均、単発実測 `0.0197 ms`） | **PASS** |
| L0 プライバシー保護（`1Password.exe` / `InPrivate` / `.env`） | DB 残留 `0 B`・OCR 呼出 `0` 回・親和度非記録 | DB `0` 件・OCR `0` 回・`presence_affinity` 漏洩 `0` 件 | **PASS** |
| 口頭・API 一時委任アンロック（TTL 自動再ロック ＆ 即時 `revoke`） | TTL 中のみ解禁・失効後即遮断・`NaN/Inf` 拒否・長期スクラブ常時有効 | TTL 解禁→失効再遮断→口頭解禁→再ロック・非有限 TTL 拒否全検証済 | **PASS** |
| `strict_silence` vs `companion_chat` vs `adaptive_learned` | 集中時 `0` 発火／ゲーム中雑談可／反応学習＆詰まり助言 | 全 3 モード動的切替・親和度学習・Barge-In 抑制 PASS | **PASS** |
| `ModGovernor` 4 重安全ガード ＆ ストレージ 3 段階制御 | Path Jail / 署名 / Pin / `.trash` 復元 / Green-Yellow-Red | 全ガード遮断・Pin 事前保護・復元往復・圧縮退避 PASS | **PASS** |
| `ui_hud.html` 単一ファイル制約 | `< 62 KB`・外部 CDN / `http(s)://` `0` 件 | **`25,987 B`（25.4 KB）**・`http(s)://` **`0` 件** | **PASS** |
| オフライン決定論テスト全 5 スイート（`port=0`・静音） | 全スイート PASS・`< 20 秒` | **5/5 スイート（13 テスト）PASS**・**`15.33 秒`** | **PASS** |
| Windows 11 実機 48 TOPS NPU 静音 E2E（ポップアップ `0`・`play_audio=False`） | 画面質問・用語遵守・50Hz SSE 中継・音声 Duplex・Sleep 想起 | 全項目 PASS・簡体字 **`0` 件**・残存 PID **`0` 件** | **PASS** |
| `engram-kernel-ai` リポジトリ無変更確認 | `git status` 変更 `0 B` | **`0 B`（クリーン）** | **PASS** |

---

## 2. オフライン決定論テスト全 5 スイート結果

すべて `port=0`・インプロセス `v0.5.0` 互換モック（`tests/_mock_engram_v05.py`）・`play_audio=False` 静音条件で実行しました（合計 **`15.33 秒`**）。

| スイート | 検証内容 | 結果 |
| :--- | :--- | :--- |
| `tests/test_privacy_and_policy.py` | 既定遮断（`0` OCR・`0` DB・保護窓中チャット/Barge-In の `presence_affinity` 非記録）、`grant_temporary_unlock` TTL 自動失効・`NaN/Inf` TTL 拒否・口頭委任アンロック＆再ロック、`scrub_sensitive_text`、`cached_fast` 遅延・`off` 切替 | **PASS (3/3)** |
| `tests/test_adaptive_presence_and_habits.py` | `strict_silence`（`IMMERSIVE_LOCK` / `DEEP_FLOW` 0 発火）vs `companion_chat`（ゲーム中雑談＆声かけ）、`adaptive_learned` 反応学習・Barge-In 自動沈黙・Stuck Pause 助言・`IInputAssistPlugin` フック | **PASS (3/3)** |
| `tests/test_mod_governor_safety.py` | 4 重安全ガード（Path Jail 外遮断、ユーザー Mod 保護、`.dll` 純粋データ拒否、`:18080` `Pinned` 保護、アンマウント→`.trash/` 退避→パストラバーサル拒否→復元往復）、Green/Yellow/Red ストレージ制御 | **PASS (2/2)** |
| `tests/test_sensory_v05_bridge.py` | 空間画面質問パーサ（`右下`＋`アリス`＋`音声で`）・2-Slot LoRA 正規化（`Σα <= 1.00`）・`ambient_screen_learn` 画面学習（実 `foreground_exe` 記録・同一窓間引き・窓切替検知）、`GlossaryCurator` ユーザー語保護＆`.aimod` 結晶化、3 チャンク `voice_step` 重複ゼロ・Barge-In・`:18080` → `:18090` 50 Hz リップシンク＆視線 SSE 完全中継・`< 1 秒` クリーン終了 | **PASS (3/3)** |
| `tests/test_daemon_and_sleep_e2e.py` | 非ループバック `HTTP 403`・`:8080` ローカルバインド拒否、`ui_hud.html` サイズ＆外部 URL `0` 件、`:18080` 未起動時の安全縮退（チャット・用語集オフラインキャッシュ）、`/v1/policy` ライブ切替（`persist=false` 含む）、秘密情報スクラブ済み睡眠 `.aimod` 結晶化＆Context Pre-Warming | **PASS (2/2)** |

---

## 3. Windows 11 実機 48 TOPS NPU (`engram-kernel-ai v0.5.0`) 静音 E2E 監査結果

- **実行環境**: Windows 11 / `Intel(R) AI Boost`（48 TOPS NPU）/ `qwen3-1.7b-52k-triage-v2-int4-ov`（`balanced` プロファイル）
- **隔離・静音方針**: 一時作業ディレクトリ・一時オーバーレイへ隔離起動（`engram-kernel-ai` 側設定・キャッシュ無改変）、全音声 API で `play_audio=False`、Win32 GDI メモリ DIB によるオフスクリーン多領域 1280×720 BMP 生成（画面ポップアップ `0` 回）。

### 実測ログサマリー
1. **NPU 起動 ＆ 常駐コスト**:
   - `:18080` NPU 起動時間: **`8.03 秒`**
   - `reverie-core` Private RAM: **`20.89 MB`**（RSS `42.23 MB`）、アイドル CPU: **`0.0%`**
   - `cached_fast` 事前検査（1,000 回平均）: **`0.00449 ms`**
2. **自律用語登録 → 空間画面質問（`POST /v1/sensory/screen_ask`）**:
   - 用語登録: `Starlight Beacon` → `星明りの灯台`（`scope: "global"`, `status: "ok"`）
   - 質問: *「今の画面の右下のアリスがなんて言っているか翻訳して音声で教えて」*
   - 事前検査時間: **`0.0197 ms`**、合計応答時間: **`2614.3 ms`**
   - 2-Slot LoRA 調停後合計 alpha: **`1.0` (`safe`)**
   - 出力テキスト: `Alice：見て！今、星明りの灯台はとても輝いています！`
   - 架空用語遵守: **`100%`（`true`）**、簡体字混入: **`0` 件**
   - 視線ターゲット座標 `gaze_target_xy`: **`[911, 573]`**（1280×720 オフスクリーン画面の右下アリス台詞枠を正確に特定）
   - 静音 TTS 50 Hz リップシンク: `rms_envelope_50hz` **`323` サンプル**、`viseme_peaks` **`54` 件**
3. **3 チャンク静音音声 Duplex（`POST /v1/sensory/voice_step`, `play_audio=False`）**:
   - `tts_commit_delta` 重複: **`0` 件（`zero_duplicates: true`）**、簡体字混入: **`0` 件**
4. **`:18090/v1/events/stream` リアルタイム SSE 中継**:
   - 受信イベント数: **`5` 件**、`gaze_target_xy` 受信: **`true`**、`audio_meta.rms_envelope_50hz` 受信: **`true`**
5. **実機 Sleep `.aimod` コンパイル ＆ 1 ターン想起**:
   - `POST /v1/sleep/trigger`: 実機 `:18080/v1/mods/compile` で `reverie.topic.reverie_core.aimod` を生成（`offline_fallback_used: false`、秘密トークン・プライベート LAN IP の残留 `0` 件）
   - `ContextPreWarmer`: `reverie-core` 切替で `reverie.topic.reverie_core` を自動マウント（`prewarm_mounted_count: 1`）
   - 1 ターン想起（`POST /v1/chat`: *「Aetheris7749 のポート番号は何番ですか？」*）:
     - 応答: `Aetheris7749 のローカルポート番号は 18090 です。`
     - ルート: `LOCAL_DIRECT`、参照チャンク: `["md_000_002_0"]`、簡体字混入: **`0` 件**
6. **終了後クリーンアップ監査**:
   - 所有ワーカー（STT/TTS/デーモン）残存 PID: **`0` 件（`[]`）**
   - 一時ディレクトリ削除: 完了（`tmp_cleaned: true`）
   - `engram-kernel-ai` 側 `git status`: 変更 **`0 B`**

---

## 4. セキュリティ・並行性・仕様整合監査で検知・修正した項目

1. **非有限 TTL (`NaN` / `Inf`) による無期限アンロック防止（`privacy_filter.py`）**: `grant_temporary_unlock()` で `math.isfinite(float(ttl_sec))` を必須検証し、`NaN`/`Inf` による期限失効バイパスを完全に遮断。
2. **保護窓アクティブ時の `presence_affinity` 非記録保証（`daemon.py`）**: プライバシー保護中の前面窓（例: `1Password.exe`）で `POST /v1/chat` や `POST /v1/sensory/stop_tts` が呼ばれた際、保護対象の実行ファイル名が `episodes.db` の `presence_affinity` へ記録されないようガードを追加。
3. **`POST /v1/policy` の `persist` フラグ契約整合（`daemon.py`）**: `persist` キーをパッチ辞書から分離して `PolicyConfig.update()` へ渡すよう修正し、`persist=false` 指定時の `400 Bad Request` を解消。
4. **`ScreenQueryBridge` のスクラバ統一・`Win32Probe` 窓署名・オフライン検知修正（`screen_query_bridge.py`）**:
   - `reverie.senses.privacy_filter.scrub_sensitive_text` を最優先で参照するよう修正し、`ambient_screen_learn` 記録でもプライベート LAN IP（`<LAN_UPSTREAM_HOST>`）とユーザーパス（`<USER_HOME>`）を確実にマスク。
   - `_window_signature()` が `Win32Probe.get_cached_window_snapshot()` および `foreground_exe` / `foreground_title` を正しく読み取るよう修正し、同一窓間引き・窓切替トリガー・実 `app_exe` 記録を正常化。
   - `:18080` が `offline_degraded` を返した際に空ダイジェストを DB 記録せず `status="offline_degraded"` を返すよう修正。
5. **`GlossaryCurator` のオフライン縮退・Vault 境界強化（`glossary_curator.py`）**: `EngramKernelClient` の `offline_degraded` 応答を正確に検知してローカルキャッシュへフォールバックし、`_write_fallback_aimod()` でも `ModGovernor.assert_path_in_vault()` を通過させるよう補強。
6. **`EpisodesDB` / `ModGovernor` / `ContextPreWarmer` / `ui_hud.html` の仕様整合**:
   - `proposal_feedback` テーブルに `decay_weight` 列（既存 DB 向け自動マイグレーション含む）を実装。
   - `ModGovernor._compact_daily_journals()` で Pin 済み日次ジャーナルをマージ前に除外し、`reverie_meta.json` へ `recall_hit_count` を標準刻印。
   - `ContextPreWarmer.ensure_two_slot_budget()` が実機 `v0.5.0` の `lora_budget_status == "safe"` を認識するよう調整。
   - `ui_hud.html` の `playLipSync50Hz()` で `viseme_peaks` の配列・辞書両形式を処理し、SSE リスナに `screen_query` / `hud_event` / `ambient_screen_digest` を追加。

---

## 5. 実装ファイル一覧（Phase 1 MVP + `v0.5.0` 統合）

- パッケージ・起動: `pyproject.toml`, `START-REVERIE.bat`, `src/reverie/config.py`, `src/reverie/cli.py`
- Track 1-A（Layer-0 知覚・プライバシー・DB）: `src/reverie/senses/{win32_probe,privacy_filter,workspace_detector,system_telemetry}.py`, `src/reverie/memory/episodes_db.py`
- Track 1-B（可変プレゼンス・海馬連携・睡眠結晶化・4 重ガード）: `src/reverie/agency/{focus_fsm,proactive_gate}.py`, `src/reverie/memory/{engram_client,context_prewarmer,mod_governor,sleep_consolidator}.py`
- Track 1-C（`v0.5.0` 感覚器ブリッジ・自律用語集・50 Hz SSE リレー）: `src/reverie/sensory/{screen_query_bridge,glossary_curator,voice_hud_relay}.py`
- Track 1-D（`:18090` イベントバス・単一 HTML Ambient HUD）: `src/reverie/server/{daemon.py,ui_hud.html}`
- Track 1-E（決定論テストスイート 5 本＋モック）: `tests/{_mock_engram_v05,test_privacy_and_policy,test_adaptive_presence_and_habits,test_mod_governor_safety,test_sensory_v05_bridge,test_daemon_and_sleep_e2e}.py`
