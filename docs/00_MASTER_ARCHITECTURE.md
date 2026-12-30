# reverie-core — Master Architecture & Governance Specification (v0.3 Roadmap Edition)

## 1. ビジョンと背景：なぜ「喋りながら裏で考え、静かに知識を蓄え、家庭内 PC を横断して寄り添う常駐パートナー」か

従来の「AI アシスタント」や「デスクトップエージェント」には、日常的に同居するうえで致命的な 3 つの課題がありました。

1. **リソース競合と肥大化**: 常時 VRAM 数 GB や Electron 数百 MB を占有し、肝心の 3D ゲーム（Godot 4 / 大規模 PvE）やローカルビルド・動画編集のフレームレートとメモリ帯域を奪う。
2. **お節介な割り込み・会話待ちフリーズ・プライバシー不安**: 重い調査を頼むと回答が終わるまで無言で固まり、逆に集中してコードを書いている最中にポップアップを出して思考（Flow State）を破壊する。
3. **記憶の揮発、あるいは単一セッションへの閉塞**: セッションを閉じれば昨日の文脈やユーザーの好み・操作の癖を忘れ、ノート PC からゲーム用デスクトップ PC へ席を移すと状況が分断される。

**`reverie-core`**（CLI: `reverie`）は、48 TOPS NPU に GPU 負荷 `0%` で常駐するマイクロカーネル **`engram-kernel-ai v0.6.0` (`127.0.0.1:18080`)** を「海馬・一次判断・文単位ストリーミング発話・単一 NPU `P0/P1/P2` プリエンプション・感覚器（画面OCR／音声STT・TTS／50 Hz連続口パクバス）バックエンド」としてオーケストレーションすることで、これらの課題を根本から解決します。

> **Reverie（夢想・追想）の設計哲学**
> - **距離感は自在に変えられる**: 完全沈黙（`strict_silence`）、応答ゼロで黙々とローカル知識とユーザーの癖だけを学ぶ **ROM 専・知識蓄積モード（`silent_observer_rom` — Phase 4）**、ゲーム中の気軽な雑談＆声かけ（`companion_chat`）、反応から空気を自律学習する（`adaptive_learned`）まで動的に切り替えられる。
> - **喋りながら裏で片付ける**: 重い調査は約 `0.5〜0.8 秒` で *「了解、裏で洗っておくね！」* と引き受け相槌を返して NPU を即解放し、雑談を続けながら裏ワーカーで非同期実行して会話の切れ目に報告する（**Async Dual-Brain & Turn-Taking Callback**）。
> - **アイドル時に記憶を結晶化し、家庭内 PC を横断して見守る**: 離席・睡眠時間に短期ログ・自己知識・嗜好プロファイルを純粋データ `.aimod` に結晶化し、さらには既存の多 PC 監視ハブ（`pc-monitor` `:8090` 等）や軽量サテライトを通じてノート PC・ゲーム用デスクトップ PC・Ubuntu 機の稼働文脈まで横断理解する（**Phase 4〜5 拡張構想**）。

---

## 2. 三層脳分離 ＆ 非同期デュアルブレイン・アーキテクチャ（Tri-Brain × Async Dual-Brain）

```text
+-----------------------------------------------------------------------------------+
|  [Body / Presentation Layer]  (Decoupled via 127.0.0.1:18090 Event Bus: REST/SSE) |
|   - Ambient Companion HUD (/hud: Offline single HTML, < 62 KB, 0 CDN)             |
|   - Phase 3: 2.5D Live2D-Style Layered Companion Stage (/avatar: Generic 26-Layer|
|     5-Vowel Lip-Sync, Iris Gaze, Spring Hair Physics, Multi-Outfit + Procedural) |
|   - Phase 3: Zero-Console Win32 Tray Supervisor & Global Hotkeys + Godot C# SDK   |
|   - Future Option: Local 3D VRM Slot (drop-in ready whenever 3D VRM matures)      |
+-----------------------------------------+-----------------------------------------+
                                          | tts_speech_chunk / Gaze / Emotion / Action
+-----------------------------------------v-----------------------------------------+
|  reverie-core Daemon (Python stdlib + psutil, < 60 MB RAM, < 0.5% Idle CPU)       |
|                                                                                   |
|  1. [Layer 0: Spinal Senses & Tunable Privacy] (0 LLM Tokens, Win32 + psutil)     |
|     - 64-bit Win32 Foreground/Idle/Fullscreen Probe + < 0.05ms Cached Precheck    |
|     - Category Privacy Shield + Verbal TTL Delegated Unlock + Long-Term Scrubber  |
|     - Short-Term Episodic & Habit Store: runtime/episodes.db (SQLite WAL + FTS5)  |
|                                                                                   |
|  2. [Fast Reflex & Async Dual-Brain Coordinator] (v0.2.0 Completed)               |
|     - Heavy-Task Triage -> Immediate P0 Ack via /v1/voice/speak_stream            |
|     - BackgroundJobRegistry (Progress-Aware Chat: "さっきの調査どうなった？")      |
|     - TurnTakingCallbackGate & Whitelisted ApprovedActionRunner (+ Rollback)      |
|                                                                                   |
|  3. [Sleep Consolidator, ROM Knowledge Ingoster & Mod Governor]                   |
|     - Context Pre-Warmer & 2-Slot LoRA Budget Arbiter (Σα <= 1.00)                |
|     - P2_BACKGROUND Ambient Screen Learn & Sleep .aimod Consolidation (~39ms Yield)|
|     - [Phase 4] Silent ROM Read-Only Corpus Indexing & User Preference Modeling   |
|     - [Phase 5] Home LAN Multi-PC Context Awareness (pc-monitor :8090 + Satellite)|
+-------------------+-------------------------------------------+-------------------+
   P0 / P1 / P2 HTTP+SSE (:127.0.0.1:18080)                     | Async System-2 Worker Lane
                    v                                           v
+---------------------------------------+   +---------------------------------------+
|  [Layer 1: Resident Hippocampus]      |   |  [Layer 2: Background Worker Lane]    |
|  engram-kernel-ai v0.6.0 (48TOPS NPU) |   |  1st: Desktop B70 (<LAN_HOST>:8080)   |
|  - Sentence-Streaming TTS (3.39x fast)|   |       or Hermes Background Job        |
|  - P2->P0 1-Token Preempt (38.82 ms)  |   |  2nd: Local Subworker (Non-Game only) |
|  - Upstream 11-tok Barge-In Abort     |   |  3rd: :18080 NPU P2_BACKGROUND Slice  |
+---------------------------------------+   +---------------------------------------+
```

---

## 3. Phase 3 (`v0.3.0`) 設計仕様：2.5D Live2D 風レイヤー身体化・Win32 トレイ常駐・ホットキー・Godot SDK

現在制作進行中の 3D VRM に無理に依存してブロッカーを作るのではなく、**26 パーツ（5母音 `a/i/u/e/o`＋閉口、白目マスク＋独立虹彩視線、左右独立ウインク、2次バネ重力髪揺れ、感情エフェクト 6 種、衣装 6 種）で構成される「汎用 2D Live2D 風レイヤースタジオ資産」** を第一級のメイン身体として `:18090` イベントバスへ直結します（将来の 3D `.vrm` 差し替えフックも抽象化したまま温存）。

### 3.1 2.5D Live2D 風レイヤー・アバターステージ（`GET /avatar` ＆ ローカルアセットブリッジ）
- **ゼロコピー・ローカルアセットマウント（Git 肥大化ゼロ）**:
  - 数十 MB の高解像度 PNG 群を `reverie-core` の Git リポジトリへ複製コミットせず、`ReverieConfig.avatar_assets_dir`（環境変数 `REVERIE_AVATAR_ASSETS_DIR` または `runtime/avatar.local.json` で設定可能）から `GET /v1/avatar/assets/<filename>` で読み取り専用・Path Jail 付きローカル配信します。
  - **内蔵プロシージャル 2D フォールバック**: 万一外部レイヤー画像フォルダが存在しないクリーン環境や自動テスト環境（`port=0`）でも、単一 HTML（`ui_avatar.html`, 外部 CDN `0` 件）内蔵の軽量 Canvas2D プロシージャルキャラクターへ自動フォールバックし、エラーゼロで 50 Hz 口パク・視線・感情表現がすべて動作します。
- **`:18090/v1/events/stream` リアルタイム身体駆動マッピング**:
  1. **50 Hz 5 母音リップシンク**: `tts_speech_chunk` の `utterance_id` / `chunk_index` キューから `rms_envelope_50hz` と `viseme_peaks`（`a/i/u/e/o/sil`）を再生時刻に同期させ、`06_mouth_{open,i,u,e,o,smile}.png` の切替＋口中心 `(831, 486)` 連続スケール変形を 50 fps で駆動（マイク不要で AI 自身のストリーミング発話に完全一致して口が動く）。
  2. **空間視線追従（`gaze_target_xy`）**: `screen_ask` 等で配信される画面ターゲット座標 `[x, y]` の方向へ、`03a_sclera.png` クリッピング内の `03b_iris.png` と頭部微細パララックスを滑らかに向ける。
  3. **感情エフェクト ＆ 衣装切替**: `emotion` / `emotion_hint`（`warm`, `gentle`, `cheerful`, `proud`, `curious`, `sleepy`）に応じて表情プリセットと感情エフェクト（赤面・星目・汗など）を自動遷移し、UI または API（`POST /v1/avatar/config`）から衣装（メイド・パーカー・浴衣・ドレス・ファンタジー等）を着せ替え可能にする。
  4. **Auto-Avatar Power Saver（3D ゲーム中 0% GPU 競合保証）**: `focus_state == "IMMERSIVE_LOCK"` または `:18080` `auto_game.detected_games` 検知時は、自動的に描画 FPS を省電力キャップ（例: 60 fps → 12 fps または静止待機＋発話時のみ口パク更新）へ落とし、3D ゲームの `Arc 140V` iGPU フレームレートを一切奪わない。

### 3.2 ゼロコンソール Win32 タスクトレイ常駐 ＆ グローバルホットキー（`src/reverie/tray/`）
- 追加 `pip` パッケージゼロ（64-bit 安全な `ctypes` `Shell_NotifyIconW` / `CreatePopupMenu` / `RegisterHotKey`）でシステムトレイ常駐スーパーバイザと `START-REVERIE-TRAY.bat`（`pythonw.exe` コンソール非表示起動）を提供。
- **トレイ右クリックメニュー**: `Open Ambient HUD` / `Open Avatar Stage` / `Presence Mode (Silent | Companion Chat | Adaptive)` / `Revoke Privacy Unlock` / `Trigger Sleep Consolidation` / `Quit`。
- **衝突安全グローバルホットキー**（既存アプリや `:18080` の `Alt+Shift+T/H/V/M` と一切衝突しないキー割当、既に使用中のキーはクラッシュせずスキップ記録）:
  - `Alt+Shift+R`: クイック相棒チャット／音声呼びかけ（HUD フォーカスまたはボイスステップ起動）
  - `Alt+Shift+Q`: 今見ている画面をワンタッチで相棒に聞く（`screen_ask` + `stream_tts=True`）
  - `Alt+Shift+X`: 即時 Barge-In 発話停止（`/v1/sensory/stop_tts` → 上流 NPU デコード即中断）
  - `Alt+Shift+A`: アバターステージ小窓の表示／前面化トグル

### 3.3 Godot 4 (.NET 8 / C#) 単一ファイル非同期クライアント SDK ＆ ビルドエラー検知ウォッチャー
- **`sdk/godot_csharp/ReveriePartnerClient.cs`**: NuGet 依存ゼロ・全 `await` `ConfigureAwait(false)` 徹底の単一 C# ファイル。`:18090/v1/events/stream` からの `tts_speech_chunk` 50 Hz 口パク補間・`gaze_target_xy`・`emotion` 購読とチャット／画面質問呼び出しを備え、将来 Godot 内で 2D/3D 相棒や透過オーバーレイを動かす際もそのまま利用可能。
- **軽量ワークスペース・ビルドログウォッチャー（`src/reverie/senses/log_watcher.py`）**: 登録ワークスペース内の指定ログ／テスト出力の末尾差分のみを $O(1)$ シーク監視し、同一エラー反復時に `MICRO_PAUSE` で *「ビルドエラーが出ているみたい。裏で原因を洗っておこうか？」*（1 クリック承認 → `enqueue_background_task`）を提案。

---

## 4. 将来構想の実現性評価とロードマップ組込（Phase 4 & Phase 5）

ユーザー提案の **①「応答なし ROM 専でのモデル知識蓄積・癖／嗜好の読み取り専用学習タイム」** および **②「ゲーム用デスクトップ PC を含む自宅 LAN 内マルチ PC 横断状況学習」** は、既存の `engram-kernel-ai v0.6.0` ＋ `reverie-core v0.2.0` ＋ `pc-monitor` 資産と極めて相性が良く、**両方とも追加重み学習（VRAM 消費）なしで高い実用性をもって実現可能** です。

### 4.1 技術的実現性とタイミング評価

| 構想テーマ | 実現性・既存資産との適合度 | 最適な導入タイミングと理由 |
| :--- | :--- | :--- |
| **① 応答なし ROM 専・知識蓄積＆嗜好学習モード (`silent_observer_rom`)** | **極めて高い（◎）**。声かけ・通知・TTS を物理的に `0` 件にロックしたまま、① ホワイトリスト指定フォルダ（設計書、`個人アーカイブ`、コード、記事下書き等）を `P2_BACKGROUND` で読み取り専用クロールして差分 `.aimod`（256d `.egm` + SQLite FTS5）へ自動コンパイルでき、② 操作遷移・よく使うツール・作業時間帯・好む話題／画風／技術領域を **`user_preference_profile`** として蓄積・結晶化できます（`P0` 作業が始まれば `38.8 ms` で即座に NPU を明け渡すため体感負荷ゼロ）。 | **Phase 4 (`v0.4.0` — Phase 3 の直後が最適）**。Phase 3 でトレイ常駐と UI が完成すると毎日長時間バックグラウンド稼働できるようになるため、そのタイミングで「黙って知識と好みを深める ROM 専タイム（手動切替＋スケジュール／アイドル自動遷移）」を入れると記憶の質が一気に跳ね上がります。 |
| **② 自宅 LAN マルチ PC 横断状況・ゲームデスクトップ連携 (`Multi-PC Context Mesh`)** | **高い（◎）**。すでに自宅 LAN には **ノート PC の `pc-monitor` Hub (`127.0.0.1:8090`) ＋ Desktop PC (`:8091`, B70) ＋ Ubuntu PC (`:8091`, 4070S)** が稼働しています。まずは `pc-monitor` Hub (`:8090`) を読み取り専用ポーリングするだけで追加エージェント無しで「今デスクトップ PC の CPU/GPU が高負荷＝デスクトップ側でゲーム／推論中」「空き容量低下」を把握でき、さらにデスクトップ PC 側に超軽量な **`reverie-satellite`（前面窓タイトル・アイドル秒数のみ送る読み取り専用センサー）** を置けば、どちらの PC に座っていても同じ相棒が文脈を引き継げます。 | **Phase 5 (`v0.5.0` — Phase 4 の次が最適）**。先に単一 PC 内の ROM 専・嗜好モデル（Phase 4）のスキーマを固めておくことで、Phase 5 ではデスクトップ PC 側のイベントを `host_id="desktop-main"` 付きで同じ記憶ストリームへ合流させるだけで綺麗に統合できるためです。 |

### 4.2 安全・プライバシー・OSS 公開分離ガードレール（Phase 3〜5 共通）
1. **OSS 公開可能な「学習手順・エンジン」と「個人学習データ・キャラクター資産」の完全分離（Public Mechanism vs. Private Data Isolation）**:
   - リポジトリ（`src/`, `docs/`, `sdk/`, `tests/`）には **誰でも再現・利用できる汎用的な学習パイプライン・2.5D レイヤーリグ仕様（`avatar_rig.example.json` 互換）・プロシージャル 2D 標準アバター・ROM 専クロール手順・マルチ PC 連携プロトコルのみ** を収録し、ユーザー固有の学んだ知識・癖（`presence_affinity` / `user_preference_profile`）・個人フォルダ名・個人キャラクター立ち絵アセットは **`runtime/`（またはリポジトリ外の `REVERIE_PRIVATE_VAULT_DIR` / `REVERIE_AVATAR_ASSETS_DIR`）に 100% 物理分離** する。
   - これにより、`git push` しても個人の嗜好やローカル記憶が外部に漏れるリスクを構造的にゼロとし、かつ配布可能な汎用知識 Mod だけを切り出したい場合に備えて `reverie_meta.json` に `"distribution_tier": "private_local"`（既定）と `"sanitized_shareable"`（明示スクラブ検査通過済み）の区分を持たせる。
2. **Strict Read-Only Corpus Crawl（Phase 4）**: ROM 専ファイル学習はユーザーがローカル設定（`runtime/study_roots.local.json`）で明示許可したディレクトリかつ純粋テキスト／Markdown／コード拡張子のみを読み取り専用オープンし、`PrivacyFilter`（`.env`, 秘密鍵, 認証情報, ブラウザプロファイル除外）と `scrub_sensitive_text()` を 100% 通過させる。学習結果から作られた `.aimod` も `runtime/managed_mods/`（`"distribution_tier": "private_local"`）内に隔離し、いつでも記憶単位で閲覧・忘却（`.trash/` 退避）可能とする。
3. **LAN メッシュ認証・最小テレメトリ原則（Phase 5）**: `pc-monitor` 連携はローカル `127.0.0.1:8090` の読み取り専用 API を優先利用し、デスクトップ PC サテライト通信を行う場合も LAN 限定バインド＋共有トークン認証＋L0 プライバシーフィルタ適用後のサニタイズ済みメタデータのみを転送する（LAN ホスト設定も `runtime/` ローカル設定に隔離し Git に一切残さない）。

### 4.3 Phase 4 (`v0.4.0`) 詳細設計：読み取り専用 ROM 自己学習・嗜好プロファイリング・C ドライブ空き容量 100 GB ハードフロア保護

1. **`silent_observer_rom`（応答なし ROM 専・自己学習プレゼンスモード）**:
   - `PolicyConfig.presence_mode` に第 4 モード `"silent_observer_rom"` を追加する。
   - **完全無音・非干渉契約**: 能動ウィスパー提案・能動 TTS 発話・裏ジョブ完了音声コールバックを物理的に `0` 件へ抑止しつつ（ユーザーからの明示チャット `POST /v1/chat` は通常応答）、`IDLE_REVERIE` / `MICRO_PAUSE`（3D ゲーム `IMMERSIVE_LOCK` 非稼働時）にバックグラウンド `P2_BACKGROUND` で読み取り専用コーパス学習と操作嗜好プロファイリングを実行する。ユーザーの `P0` 会話が到着した際は `:18080` の 1 トークン境界プリエンプション（実測 `38.82 ms`）で即座に退避し、中断分は次回アイドル時に安全再開する。
2. **C ドライブ空き容量 `100.0 GB` ハードフロア（二段ブレーキ容量保護：`STORAGE_FLOOR_FREEZE`）**:
   - Git 追跡外の私用設定 `runtime/self_study.local.json`（`SETUP-REVERIE.bat` が生成する `runtime/self_study.example.json` の既定値）に以下の二段容量防衛線を設ける：
     - **`disk_consolidate_free_gb`（既定 `115.0 GB`）**: C ドライブ（および `runtime/` 配置ドライブの小さい方）の空き容量が `115.0 GB` を下回った時点で `CONSOLIDATE` ティアへ遷移し、古い日次ジャーナル `.aimod` の月次アーカイブ統合と保持期限切れ `.trash/` の自動パージを先行発動する。
     - **`disk_min_free_gb`（既定 `100.0 GB` — 絶対死守ハードフロア）** ＆ **`vault_budget_mb`（既定 `2,048.0 MB`）**: 空き容量が `100.0 GB` を下回った瞬間（または管理 Vault 使用量が上限に達した瞬間）に `storage_freeze_active = True`（`STORAGE_FLOOR_FREEZE`）へ遷移し、**ROM コーパスクロール・睡眠 `.aimod` 新規生成・嗜好プロファイル結晶化などの新規ストレージ書込を `0 bytes` に物理凍結** する（通常の会話・音声・2.5D アバター・既存記憶の読み取り参照・手動クリーンアップは一切止めずに継続）。これにより、大型ゲームのインストールなど外部要因で C ドライブが減った場合でも、`reverie-core` が 100 GB フロアを割り込んで容量を圧迫することを構造的に防ぐ。
3. **Strict Read-Only インクリメンタル・コーパス学習器（`ReadOnlyCorpusLearner`）**:
   - `runtime/self_study.local.json` の `study_roots` にユーザーが明示追加したフォルダのみを対象とし、シンボリックリンク／ジャンクション脱出・8.3 短縮名・予約デバイス名・秘密ファイル（`.env`, `*.pem`, `*.key`, 認証情報, ブラウザプロファイル等）を厳格遮断したうえで、純粋テキスト／ドキュメント／コードファイルのみを読み取り専用（`rb`）で開く（元フォルダ内のファイル内容・更新日時を 1 バイトも変更しない）。
   - `runtime/episodes.db` の `corpus_file_index` テーブルで `(size_bytes, mtime_ns, sha256_hex)` を追跡し、未変更ファイルを $O(1)$ でスキップする。変更・新規ファイルのみ全文に `scrub_sensitive_text()` を適用したうえで `runtime/managed_mods/reverie.rom.<root_slug>.aimod`（`"authored_by": "reverie-core"`, `"lifecycle_tier": "rom_corpus"`, `"distribution_tier": "private_local"`）へ結晶化する。
4. **受動的操作習慣・嗜好プロファイラ（`PreferenceProfiler`）＆ Native GUI 記憶・容量インスペクタ**:
   - キーロガーや生クリップボード監視を一切行わず、既存のウィンドウ滞在・時間帯・アプリ別親和度（`presence_affinity`）・提案反応（`proposal_feedback`）・学習トピック分布から構造化嗜好プロファイル（`user_preference_profile` テーブル ＋ `reverie.persona.user_preferences.aimod`）を生成する。
   - ゼロ依存 **Native Partner GUI（`src/reverie/gui/native_gui.py` Tab 3）** に「C ドライブ空き容量 ＆ `100.0 GB` 保護フロアメーター」「読み取り専用学習フォルダ管理・今すぐ差分スキャン」「学んだ嗜好・ROM Mod の一覧閲覧と 1 クリック個別忘却（Right to Forget）」を日英完全同期（`ui_i18n.py`）で統合する。

### 4.4 Phase 4.1 (`v0.4.1`) 拡張設計：広域フォルダ登録解禁・危険／キャッシュ枝 $O(1)$ 自動スキップ・偏り防止ラウンドロビン走査

1. **「入口での親フォルダ一括拒否」から「直接危険指定のみ拒否 ＋ 走査時サブツリー自動スキップ」への転換**:
   - `v0.4.0` では保護領域（`C:\Windows`, `.ssh`, `AppData`, `reverie-core\runtime` 等）を子孫に含む親フォルダや `<USER_HOME>`・ドライブルート（`C:\`, `D:\` 等）を入口（`validate_study_root`）で `HTTP 400` 拒否していたが、狭い個別フォルダ指定だけでは学習対象が限定され嗜好プロファイルが偏る要因となる。
   - `v0.4.1` では UNC パス・シンボリックリンク／ジャンクション・**保護領域そのもの（またはその内部）の直接指定** のみを `HTTP 400` で遮断し、**ワークスペース全体・`<USER_HOME>` 全体・ドライブルート全体の広域指定はすべて `HTTP 200 OK` で許可** する（`<USER_HOME>` 指定時のスラッグは `user_home_<hash>`、ドライブルートは `drive_c_<hash>` 等へ正規化し、OS ユーザー名が Mod ID やトピック名へ露出しないことを構造保証する）。
2. **危険・認証・巨大キャッシュ枝の $O(1)$ サブツリー自動枝刈り（Subtree Pruning）**:
   - `ReadOnlyCorpusLearner` の `os.scandir` 走査時に、システム領域（`C:\Windows`, `Program Files*`, `ProgramData`, `$Recycle.Bin`, `System Volume Information`, `Recovery`）・認証／ブラウザ領域（`<USER_HOME>\.ssh`, `.aws`, `.gnupg`, `.kube`, `AppData`）・自身の `runtime/` に加え、開発／ML ツールキャッシュ枝（`.cache`, `.nuget`, `.cargo`, `.rustup`, `.npm`, `.pnpm-store`, `.gradle`, `site-packages` 等）をディレクトリ進入前に $O(1)$ でスキップする。
3. **嗜好の偏りを防ぐトップレベル・サブフォルダ均等ラウンドロビン走査（Fair Subtree Sampling）**:
   - 広域ルート登録時にアルファベット順の深さ優先走査で先頭サブフォルダばかりが読まれる偏りを防ぐため、ルート直下の各サブフォルダをバケット化してラウンドロビン巡回カーソルで 1 ティック（`max_files_per_tick`）あたり均等にサンプリングし、`PreferenceProfiler` でも広域ルート配下のサブフォルダ単位で関心ドメインを集計する。

### 4.5 Phase 5 (`v0.5.0`) 詳細設計：SSH 読み取り専用リモート自己学習（Desktop / Ubuntu）＆ 自宅 LAN マルチ PC 横断コンテキストメッシュ

1. **エージェント不要の SSH 読み取り専用リモートコーパス学習器（`SshRemoteCorpusLearner`）**:
   - リモート PC（ゲーム／推論用 Windows 11 デスクトップ PC や Ubuntu Linux 機）へ新規常駐ソフトを導入せずとも、Windows 標準 `ssh.exe`（`BatchMode=yes`, `ConnectTimeout=2` — パスワード入力待ちハング `0` 件、相手機スリープ／電源 OFF 時は約 2 秒で `remote_offline_skipped` として無音スキップ）経由でリモート知識を読み取り専用学習する。
   - **OS 横断 Stdin 読み取り専用インスペクタ（コマンドインジェクション耐性 ＆ リモート書込 `0 bytes`）**: 接続設定（`alias`, `ssh_target`, `remote_path`, `port`, `remote_os`）は Git 追跡外の `runtime/self_study.local.json`（`remote_ssh_roots`）にのみ保持し、`-` 先頭オプション注入やシェルメタ文字を厳格遮断する。リモートシェル差異（Windows `cmd` / `PowerShell` vs Linux `bash`）によるクォート破損を防ぐため、標準入力経由の読み取り専用インスペクタで ① 保護／キャッシュ枝の $O(1)$ スキップ、② サブフォルダ均等ラウンドロビン選択、③ 既知 `(size_bytes, mtime_ns)` 一致ファイルの転送前 $O(1)$ スキップ、④ 変更済み純粋 UTF-8 テキストのみの読み取りを **1 ティック 1 SSH 接続** で完結させる。
   - 取得テキストと相対パスにはリモートユーザー名・`<USER_HOME>`・私的 LAN IP・秘密トークンの全文スクラブを適用し、ローカル C ドライブ `100.0 GB` ハードフロア（`STORAGE_FLOOR_FREEZE`）を満たす場合のみ `runtime/managed_mods/reverie.rom.ssh_<alias>_<hash>.aimod`（`"distribution_tier": "private_local"`）へ結晶化する。
2. **自宅 LAN マルチ PC 横断コンテキストメッシュ（`PcMonitorHubBridge` `:8090` ＋ 軽量 `reverie-satellite`）**:
   - ローカル `pc-monitor` Hub（既定 `http://127.0.0.1:8090/api/state`、読み取り専用 `GET` のみ・変更系 `POST` 呼び出し禁止）を非ブロッキングポーリングし、`pcs`（`notebook`, `desktop`, `ubuntu` 等）の稼働状態・CPU/GPU 負荷・空き容量アラートを把握する。
   - **クロス PC ゲーム配慮連動（`defer_ssh_when_remote_busy`）**: デスクトップ PC 側が高 GPU 負荷（3D ゲーム／大規模推論稼働中）と検知された間は、当該デスクトップへの自動 SSH ファイル走査を一時待機し、ゲームフレームレートや SSD I/O への干渉をゼロに保つ。
   - **任意導入の読み取り専用 `reverie-satellite`**: デスクトップ PC 側の前面アプリ／アイドル秒数（送信前にローカル `PrivacyFilter` スクラブ済み）を共有トークン認証（`hmac.compare_digest`）付きで合流させる超軽量単一スクリプトを提供しつつ、それ以外の全 `:18090` API は厳格な Loopback 限定（`403`）を維持する。
3. **Native Partner GUI Tab 3 / Tab 4 統合 ＆ 3D VRM ドロップイン準備フック**:
   - Tab 3（`記憶・自己学習`）でローカルフォルダと SSH リモートフォルダを一覧管理・ワンクリック接続テスト・個別忘却でき、Tab 4（`マルチPC・プライバシー`）で自宅 LAN 内 PC の稼働状況をリアルタイム確認できる UI を日英完全同期（`ui_i18n.py`）で提供する。あわせて将来の個人 3D `.vrm` 完成時にそのまま認識できるローカル VRM 検出メタデータフック（外部 CDN `0` 件維持）を整える。

### 4.6 Phase 5.1 (`v0.5.1`) 拡張設計：非ブロッキング GUI 即時クローズ・会話型自己学習追加・フラット GPU 指標正規化

1. **SSE 待機ロック非競合による GUI `< 50 ms` 即時クローズ**:
   - `_sse_listen_loop` が `resp.readline()` 待機中に保持する `BufferedReader` 内部ロックと UI スレッドの競合を構造排除し、`close()` 冒頭での即時 `root.withdraw()` と下層生ソケット直接遮断（`sock.shutdown(socket.SHUT_RDWR)`）により `×` 押下時のフリーズを解消（実測 `42.6 ms`）。
2. **会話型自己学習マネジメント（`POST /v1/chat` -> `route: "self_study_manage"`）**:
   - チャットからの自然言語指示（日本語全角 `¥` 自動正規化対応）だけでローカル学習フォルダや SSH リモート学習先の読み取り専用パス検証・疎通テスト・設定保存・即時差分スキャン・自動学習 ON/OFF を完結させ、SSE 連動で GUI 一覧を自動更新する。
3. **`pc-monitor` フラット GPU 指標（`arc_*` / `nv_*` / `amd_*`）＆ バイト単位 VRAM 自動正規化**:
   - ベンダー別フラットキーとバイト単位 VRAM 値を MB へ正規化し、複数 GPU 搭載機でもアクティブ dGPU の稼働率から `busy_defer_ssh` を正確に判定する。

### 4.7 Phase 6 (`v0.6.0`) 詳細設計：微細ジャンル別 `.aimod` 分割ローテーション・2段想起 ＆ マルチ PC 実況つぶやき学習モード（`murmur_observer`）

数千〜数万ファイル規模へ膨らむ 3 台分のローカル／SSH 知識を高精度に引き出せるようにしつつ、サイレント学習の発展形として「Reverie が今何を学んでいるか」「ユーザーがどの PC で何をしていると把握しているか」を無音テキストで実況・答え合わせ学習する頭脳進化フェーズです。

1. **階層ジャンル分類・微細シャード `.aimod` 分割ローテーション（`src/reverie/memory/corpus_taxonomy.py`）**:
   - **ゼロ GPU ハイブリッド・ジャンル分類器（`classify_corpus_item`）**: 相対パス構造・拡張子・Markdown 見出し・コード識別子から、追加依存ゼロ・`< 0.2 ms`/ファイルで標準ジャンル（`ai_llm`, `gamedev_3d`, `app_web`, `system_ops`, `writing_docs`, `data_schema`, `general`）および PII 除去済みの `project_tag` を決定論的に付与する。
   - **微細シャード分割 ＆ 容量上限ローテーション**: 1 ルート＝1 巨大 `.aimod` の単一集約を廃止し、`(root_slug, genre, project_tag)` ごとに上限（既定 `max_files_per_shard = 40` または `max_digest_chars_per_shard = 96,000`）で `shard_index`（`s01`, `s02`, ...）を自動ローテーションして `runtime/managed_mods/reverie.rom.<root_slug>.<genre>.<project_tag>.s<NN>.aimod`（`"distribution_tier": "private_local"`）へ結晶化する。`forget_study_root` 実行時は当該 `root_slug` 配下の全シャード `.aimod` と FTS5 索引を一括完全消去する。
   - **2 段ピンポイント想起（`CorpusRecallRouter` ＋ `GET /v1/memory/recall` ＋ `handle_chat` 自動注入）**:
     - `episodes.db` に `corpus_fts`（SQLite FTS5 ＋ 日本語バイグラム／トークン併用検索）を整備し、第 1 段で「現在の作業プロジェクト＋質問ジャンル＋キーワード」から上位シャードと関連抜粋を `< 5 ms` で絞り込む。
     - 第 2 段で `:18080` オンライン時は `engram` Mod Shelf（`auto_recall_enabled=True`）と同期しつつ、`handle_chat()` のシステムコンテキストへスクラブ済み関連知識抜粋（出典 `[<source>:<genre>/<project_tag>] <rel_path>` 付き・上限 `1,200` 文字）を自動注入する（`:18080` オフライン縮退時もローカル知識から直接質問応答可能）。
2. **無音テキスト実況つぶやき・答え合わせ学習モード（`murmur_observer` / `src/reverie/senses/murmur_engine.py`）**:
   - **第 5 プレゼンスモード `"murmur_observer"`**: `silent_observer_rom`（完全無音）と `companion_chat`（音声会話）の中間に位置し、**能動 TTS 音声再生とフォーカス奪取ポップアップを物理的に `0` 件へロック**したまま、バックグラウンド ROM/SSH 学習を継続しつつ SSE イベント `ambient_murmur` で 1 行テキストつぶやきを配信する（`PrivacyFilter` 遮断画面では `0` 件に抑止）。
   - **① 自己学習進捗つぶやき（`kind="study_progress"`）**: ローカル／SSH スキャンで新規ファイルを結晶化した際、*「Ubuntu 機の 3D・ゲーム開発メモを 12 件読み込んだよ（累計 1,002 件）」* のように「対象ノード・ジャンル・件数」を簡潔につぶやく（生ユーザー名・IP 非露出）。
   - **② マルチ PC 行動把握つぶやき ＆ 確認／訂正フィードバック学習（`kind="activity_observation"`）**:
     - 自機 `Win32Probe` と `PcMonitorHubBridge (:8090)` / `reverie-satellite` の状態遷移（例：デスクトップ機の GPU 推論／ゲーム稼働開始、ノート機でのコード編集遷移、アイドル復帰）を検知し、*「今デスクトップ PC で高負荷な GPU 推論を回しながら、ノート PC で設計を見直してるんですね！」* と実況する。
     - **答え合わせ学習ループ（`POST /v1/murmurs/feedback` ＋ チャット訂正認識）**: 各つぶやき（`murmur_id`）に対し GUI / HUD / アバター吹き出しの **`[合ってる / Confirm]`**・**`[訂正 / Correct]`** ボタンまたはチャット発言（*「今は〇〇をしてるよ」*）でフィードバックを受け付け、`episodes.db` の `activity_murmur_log` と `PreferenceProfiler`（時間帯 × PC × 作業ジャンルの正解プロファイル `workflow.confirmed_activities`）へ学習・反映する。

### 4.8 Phase 7 (`v0.7.0`) 詳細設計：Win32 透過マウス貫通デスクトップマスコット ＆ 2.5D Live2D 風継続 / 3D VRM マルチモデル切替スイッチャー

「普段は軽い 2.5D Live2D 風や 2D でデスクトップの片隅に透過常駐し、作業中・ゲーム中はロックでマウス判定を 100% 背後へ貫通させ、気分や用途に応じて GUI から 1 クリックで別キャラや 3D VRM モデルへも切り替えられる」身体化完成フェーズです。

1. **Win32 ピクセル単位アルファ透過デスクトップマスコット ＆ ロック時マウス完全貫通（`src/reverie/overlay/win32_overlay.py`）**:
   - **追加依存ゼロ・ブラウザ不要のネイティブ透過描画**: Windows 標準 `user32.dll` / `gdi32.dll` / `gdiplus.dll` と `UpdateLayeredWindow` (`ULW_ALPHA`) を用い、境界ジャギーのない 8-bit ピクセルアルファ透過マスコットプロセス（`pythonw.exe -m reverie.overlay`、表示中 `< 35 MB` RAM・非表示時 `0 MB`・`ΔGDI == 0, ΔUSER == 0`）を実装する。`:18090/v1/events/stream` を購読し、26 パーツ 2.5D レイヤー（50 Hz 5 母音口パク・虹彩視線・2 次バネ髪揺れ・衣装）または内蔵プロシージャル 2D キャラクターに加え、Phase 6 の **`ambient_murmur` 実況つぶやき半透明吹き出し** を描画する。
   - **アンロック時（配置・対話モード）**: 左ドラッグで任意のモニター座標へ移動（`runtime/overlay.local.json` に永続化）、ホイールで拡大縮小（`0.5x〜1.6x`）、吹き出し上の `[👍]` クリックで `POST /v1/murmurs/feedback` 送信、右クリックメニューからロック・モデル切替・描画モード切替・衣装変更・非表示を操作できる。
   - **ロック時（OS レベル 100% マウス貫通 / Click-Through）**: グローバルホットキー **`Alt+Shift+L`**・トレイメニュー・Partner Console GUI・チャット指示（*「オーバーレイをロックして」*）でロックすると、`SetWindowLongPtrW` により **`WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`** を動的適用する。これにより**キャラクターや吹き出しの真上をクリック・ドラッグ・ホイール操作してもマウスイベントが 100% 背後アプリ（エディタや 3D ゲーム）へ貫通**する。さらに `hover_fade_when_locked=True` 時はマウスカーソルが重なった間だけ `SourceConstantAlpha` を `255 -> 75` へ滑らかに半透明化し、背後の文字もそのまま読めるようにする。
2. **2.5D Live2D 風レイヤーの第一級継続・マルチモデルプロファイル管理 ＆ ゼロ CDN ローカル WebGL2 VRM 1.0 描画**:
   - **マルチプロファイルカタログ ＆ GUI ダイアログ登録（`AvatarService` 拡張）**: `VALID_RENDER_MODES` を `("auto", "layered_25d", "procedural_2d", "vrm_3d")` へ拡張し、**`"auto"` の既定優先は引き続き軽量な `"layered_25d"`（不在時は `"procedural_2d"`）を維持**する。`runtime/avatars/<profile_id>/` の自動走査に加え、Partner Console GUI の **`[+ モデルフォルダ / VRM 追加]`** ダイアログ（`POST /v1/avatar/register_source`、Read-Only Path Jail・UNC/Reparse 遮断・`b"glTF"` 検証付き）から任意の 2.5D レイヤーフォルダや `.vrm`/`.glb` ファイルを JSON 手編集なしで追加・切替（`GET /v1/avatar/catalog`, `POST /v1/avatar/select`、生 OS パス非露出）できるようにする。
   - **オンデマンド・ゼロ CDN ローカル WebGL2 VRM 0.x/1.0 ランタイム（`src/reverie/server/vrm_webgl_lite.js`）**: `mode == "vrm_3d"` 選択時のみ `/avatar` がローカル配信 `GET /v1/avatar/vrm_runtime.js`（外部 URL `0` 件）を遅延ロードし、`.vrm`/`.glb` の JSON/BIN チャンク・スキニング／ノード階層・MToon 風トゥーンシェーダ・VRM 1.0 (`VRMC_vrm`) / VRM 0.x (`VRM`) ブレンドシェイプ（5 母音 `aa/ih/ou/ee/oh` 50 Hz 口パク・瞬き・感情表情・頭部／視線ボーン追従）を描画する（2.5D/2D 利用時は WebGL コンテキスト自体を生成せず GPU メモリ消費 `0`）。
   - **3D ゲーム起動時の自動省電力ダウングレード（`vrm_auto_downgrade_in_game=True`）**: 3D ゲーム稼働（`IMMERSIVE_LOCK` または `detected_games` 検知）中は自動的に `vrm_3d → layered_25d (12 fps)`（または `procedural_2d 12 fps`）へ退避し、ゲームの GPU フレームレート競合を `0%` に保つ。

---

## 5. 更新版マスターロードマップ（Phase 1〜7）

| フェーズ | バージョン | ステータス | コアテーマと到達目標 |
| :--- | :---: | :---: | :--- |
| **Phase 1** | `v0.1.0` | **完了 (`4c19e14`)** | Win32 知覚・可変 `PolicyConfig`（TTL 口頭アンロック・`0.00429 ms` 事前検査）・`engram v0.5.0` 空間画面解説／用語集／音声 Duplex／50 Hz 口パク中継・睡眠 `.aimod` 結晶化＆4 重ガード・Ambient HUD（5/5 スイート PASS） |
| **Phase 2** | `v0.2.0` | **完了 (`c4fa786`)** | `engram v0.6.0` 文単位ストリーミング発話（`tts_speech_chunk`）・`38.82 ms` `P2 -> P0` プリエンプション・**NPU 即時相槌 × 裏ワーカー非同期デュアルブレイン＆切れ目コールバック**・ホワイトリスト 1 クリック承認＆ロールバック・高速プローブ（8/8 スイート PASS） |
| **Phase 3** | `v0.3.0` | **完了 (`9cf83b9`)** | **2.5D Live2D 風レイヤー身体化（汎用 26 パーツ 5 母音口パク・視線・髪物理・着せ替え ＋ プロシージャルフォールバック ＆ ゲーム時省電力）・ゼロコンソール Win32 トレイ常駐＆グローバルホットキー・ビルドログウォッチャー・C# SDK**（11/11 スイート PASS） |
| **Phase 3.1** | `v0.3.1` | **完了 (`2318a59`)** | Apache-2.0 OSS 公開ベータ整備、1 クリック `SETUP-REVERIE.bat`、単体 50 Hz デモ、日英ドキュメント、公開クリーンエクスポータ（12/12 スイート PASS） |
| **Phase 3.2** | `v0.3.2` | **完了 (`c8b8536`)** | ゼロ依存ダークスレート **Native Partner GUI**（トレイ格納時 `0 MB`）、`:18080` 起動進捗ペアリング表示、Native GUI・トレイ・`/avatar`・`/hud` 横断の日英リアルタイム切替（13/13 スイート PASS） |
| **Phase 4** | `v0.4.0` | **完了 (`367b2fb`)** | **応答なし ROM 専・読み取り専用自己学習＆嗜好プロファイリング（`silent_observer_rom`）＋ C ドライブ空き容量 `100.0 GB` ハードフロア保護（`STORAGE_FLOOR_FREEZE`）＋ Native GUI 記憶・容量インスペクタ**（14/14 スイート PASS） |
| **Phase 4.1** | `v0.4.1` | **完了 (`2c5c6b7`)** | **広域学習フォルダ（ワークスペース全体・`<USER_HOME>`・ドライブルート）登録解禁 ＋ 危険／認証／キャッシュ枝 $O(1)$ 自動スキップ ＋ 嗜好の偏りを防ぐサブフォルダ均等ラウンドロビン走査**（14/14 スイート PASS） |
| **Phase 5** | `v0.5.0` | **完了 (`7572d4b`)** | **SSH 読み取り専用リモート自己学習（Windows Desktop / Ubuntu 機エージェント不要クロール）＋ 自宅 LAN マルチ PC 横断コンテキストメッシュ（`pc-monitor` `:8090` 読み取り連携・ゲーム中 SSH 自動待機・軽量 `reverie-satellite`・3D VRM 準備フック）**（15/15 スイート PASS） |
| **Phase 5.1** | `v0.5.1` | **完了 (`96cb933`)** | **非ブロッキング SSE 即時 GUI クローズ（`42.6 ms`）＋ チャット指示からの自己学習フォルダ／SSH 先自動追加（`self_study_manage`）＋ フラット GPU 指標正規化**（3 台横断実機学習稼働） |
| **Phase 6** | `v0.6.0` | **完了 (`9bab249`)** | **微細ジャンル別 `.aimod` 分割ローテーション・FTS5 2段ピンポイント想起（`/v1/chat` 注入）＋ 無音テキスト実況つぶやき・マルチ PC 行動答え合わせ学習モード（`murmur_observer`）**（16/16 スイート・59/59 チェック PASS） |
| **Phase 7** | `v0.7.0` | **完了 (Verified)** | **Win32 ピクセル透過デスクトップマスコット・オーバーレイ（ロック時 `WS_EX_TRANSPARENT` マウス完全貫通 ＋ `Alt+Shift+L` トグル ＋ ホバー半透明化 ＋ 実況吹き出し）＋ 2.5D Live2D 風継続・ゼロ CDN WebGL2 3D VRM 対応マルチモデル切替スイッチャー**（17/17 スイート PASS） |
