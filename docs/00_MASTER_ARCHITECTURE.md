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

---

## 5. 更新版マスターロードマップ（Phase 1〜5）

| フェーズ | バージョン | ステータス | コアテーマと到達目標 |
| :--- | :---: | :---: | :--- |
| **Phase 1** | `v0.1.0` | **完了 (`4c19e14`)** | Win32 知覚・可変 `PolicyConfig`（TTL 口頭アンロック・`0.00429 ms` 事前検査）・`engram v0.5.0` 空間画面解説／用語集／音声 Duplex／50 Hz 口パク中継・睡眠 `.aimod` 結晶化＆4 重ガード・Ambient HUD（5/5 スイート PASS） |
| **Phase 2** | `v0.2.0` | **完了 (`c4fa786`)** | `engram v0.6.0` 文単位ストリーミング発話（`tts_speech_chunk`）・`38.82 ms` `P2 -> P0` プリエンプション・**NPU 即時相槌 × 裏ワーカー非同期デュアルブレイン＆切れ目コールバック**・ホワイトリスト 1 クリック承認＆ロールバック・高速プローブ（8/8 スイート PASS） |
| **Phase 3** | `v0.3.0` | **完了 (`v0.3.0`)** | **2.5D Live2D 風レイヤー身体化（汎用 26 パーツ 5 母音口パク・視線・髪物理・着せ替え ＋ プロシージャルフォールバック ＆ ゲーム時省電力）・ゼロコンソール Win32 トレイ常駐＆グローバルホットキー・ビルドログウォッチャー・Godot 4 C# SDK** |
| **Phase 4** | `v0.4.0` | 次期計画 | **応答なし ROM 専・知識蓄積＆嗜好プロファイリングモード（`silent_observer_rom`）**：許可フォルダ（`個人アーカイブ`・設計書・コード等）の読み取り専用インクリメンタル `.aimod` 学習、操作習慣・技術／創作嗜好の長期プロファイル結晶化、記憶インスペクタ（学んだ知識の可視化・編集・忘却 UI） |
| **Phase 5** | `v0.5.0` | 中期計画 | **自宅 LAN マルチ PC 横断コンテキストメッシュ（Multi-PC Context Mesh）**：`pc-monitor` Hub (`:8090`) 読み取り連携による Desktop (B70) / Ubuntu (4070S) 稼働・温度・空き容量横断把握、ゲーム用デスクトップ PC 向け超軽量 `reverie-satellite` によるシームレスな作業／ゲーム文脈引き継ぎ（＋3D VRM 完成時のドロップイン統合） |
