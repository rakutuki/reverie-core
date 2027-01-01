[English](./README.md) | [日本語](./README.ja.md)

# reverie-core

![version](https://img.shields.io/badge/version-v0.13.0%20Public%20Beta-blue) ![license](https://img.shields.io/badge/license-Apache--2.0-green) ![deps](https://img.shields.io/badge/deps-stdlib%20%2B%20psutil-lightgrey)

**あなただけの本当の秘書、アシスタント、そして相棒を作ろう！** — 開発・調べ物・日常作業の傍らで負荷ゼロで寄り添い、50 Hz 2.5D 口パク会話と裏調査を同時進行しながら記憶をローカルで育てる 27 MB 常駐パートナー AI（`engram-kernel-ai` 連携）。

![reverie-core Architecture Overview](./docs/assets/reverie_core_architecture_overview.svg)

`reverie-core`（CLI: `reverie`）は、Copilot+ PC（48 TOPS NPU、16〜32 GB RAM）および標準 Windows 環境向けの常駐パートナー基盤です。IDE での開発・Web 会議・制作作業・ゲームと同居しても、CPU/GPU・メモリ帯域・集中力を奪いません。集中時は静かに見守り、話しかければ自然な 50 Hz 口パクで応答し、重いログ解析や調査は裏ワーカーに任せ、アイドル時にはあなたとの記憶を `.aimod` に結晶化します。

`reverie-core` 自身は LLM 重み・NPU 推論グラフ・OCR・音声エンジンを内包しません。「頭脳と感覚器」はループバック HTTP / SSE（`http://127.0.0.1:18080`）経由で `engram-kernel-ai` から利用します。

---

## 3 ステップ・クイックスタート

1. **セットアップ** — `SETUP-REVERIE.bat` を実行します。ワンクリックで何度実行しても安全（冪等）で、`.venv` の作成または再利用、`psutil` と `reverie-core` のインストール、Git 追跡外の `runtime/` と `runtime/avatar.example.json` の準備まで行います。
2. **プレビュー** — `PREVIEW-REVERIE-DEMO.bat` を実行すると、単体のブラウザプレビュー（`/avatar` と `/ui`）が即座に開きます。内蔵プロシージャル 2D アバターと、1 クリックの **Test 50Hz Lip-Sync Demo** を試せます。`engram-kernel-ai` の `:18080` が未導入でも動作し、`:18080` が起動すると自動で接続します。
3. **ペアリングと常駐** — `engram-kernel-ai`（`:18080` 上の `v0.6.0` / `v0.9.0`、48 TOPS NPU）を導入し、`START-REVERIE-TRAY.bat` を起動します。ゼロコンソールの Win32 トレイ常駐と、ブラウザ不要で `< 0.2秒` 起動する **ネイティブ常駐パートナー GUI**（開いている間 `~20〜30 MB`、閉じてトレイに戻すと **`0 MB` 解放**、`:18080` NPU 起動進捗のライブ表示、日英リアルタイム同期切替）が利用できます。管理画面はいつでも `OPEN-REVERIE-GUI.bat` から再表示できます。

```powershell
cd <WORKSPACE_ROOT>\reverie-core
.\SETUP-REVERIE.bat            # 1. ワンクリックセットアップ
.\PREVIEW-REVERIE-DEMO.bat     # 2. 単体 2.5D アバタープレビュー (:18090)
.\START-REVERIE-TRAY.bat       # 3. トレイ常駐＋ネイティブ GUI（無表示起動は --minimized）
.\OPEN-REVERIE-GUI.bat         # 4. ネイティブ管理画面をいつでも開く（閉じると UI RAM 0 MB）
.\OPEN-REVERIE-OVERLAY.bat     # 5. Win32 ピクセル透過・マウス貫通デスクトップマスコット（Alt+Shift+L ロック）
```

> ポート規約: `:18080` = `engram-kernel-ai`、`:18090` = `reverie-core`。`:8080` は上位デスクトップ LLM（`<LAN_UPSTREAM_HOST>:8080`）用の予約で、ローカルにはバインドしません。

---

## 公開メカニズム × 非公開ペルソナのアーキテクチャ

学習の**仕組み**は公開 OSS です。ユーザーが**学ばせたもの・所有するもの・描いたもの**は、すべて非公開のローカル Vault に置き、ユーザー自身のディスク上で 100% Git 追跡対象から外します。

| | 公開 OSS（Git 追跡） | 非公開ローカル Vault（gitignore・公開されない） |
| :--- | :--- | :--- |
| コード | `src/`、`sdk/` | — |
| アバター | `ui_avatar.html` プロシージャル 2D フォールバック | `runtime/avatar.local.json`、独自の 26 レイヤー PNG リグ |
| セットアップ | `SETUP-REVERIE.bat`、`*.example.json` テンプレート | — |
| 記憶 | スキーマと学習アルゴリズム | `runtime/episodes.db`、`presence_affinity`、ユーザー嗜好プロファイル |
| Mod | Mod ライフサイクル／ガバナンスのコード | `runtime/managed_mods/*.aimod`（`"distribution_tier": "private_local"`） |
| 公開 | `scripts/export_public_repo.py`（エクスポート検査） | 明示的なサニタイズ検査を通らない限り、エクスポートしません |

自律生成された `.aimod` の既定は `"distribution_tier": "private_local"` です。共有できるのは、エクスポート検査を通過した `"sanitized_shareable"` の Mod のみです。

---

## アーキテクチャのハイライト

- **ゼロ・ブロート**: `stdlib + psutil` のみ。LangChain、Vector DB デーモン、Electron、Web フレームワークは使いません。常駐 Private RAM は **`26.65 MB`**、アイドル CPU は **`0.00%`** です。
- **Horizon 2 / Step 3D-1 追加依存ゼロ `d3d11.dll` + DirectComposition 透過・クリック貫通 3D VRM デスクトップオーバーレイ（`v0.13.0`）**: WebView2 や追加 pip パッケージを一切導入せず、Windows 10/11 標準システム DLL（`d3d11.dll`, `dxgi.dll`, `d3dcompiler_47.dll`, `dcomp.dll`, `gdiplus.dll`）のみで駆動する隔離オプトイン 3D VRM 透過サイドカー（`reverie.overlay_3d`・`OPEN-REVERIE-OVERLAY-3D.bat`）を追加しました。`WS_EX_NOREDIRECTIONBITMAP`＋`DXGI_ALPHA_MODE_PREMULTIPLIED` による縁黒ずみゼロの透過 MToon 描画、`Alt+Shift+L` 100% クリック貫通＆ホバー半透明化、毎フレーム Python 頂点ループゼロの GPU モーフ＋4ボーンスキニング、2 パス `VRMC_node_constraint-1.0`、Zero-GC NatuPy バスト物理、`:18090` SSE 50 Hz 口パク／22 感情／`embodied_state` 立体連動、既定 2.5D 維持（`backend: "25d" | "3d_vrm"`）と GUI／HUD／チャットからのワンクリック切替、さらに 3D ゲーム稼働時（`IMMERSIVE_LOCK`）の `0 MB` 自動 2.5D 退避＆終了後自動復帰を備えます。
- **Horizon 1 朝の作戦会議＆安全クリップボード連携＆画面質問 v2（`v0.12.0`）**: `< 15 ms` の `MorningBriefingEngine`（`GET/POST /v1/briefing/morning`・`POST /v1/briefing/focus`・`daily_focus_plans`・1 ターン目標ピン留め＆夕方 `DailyDigest` 連動・ゲーム／プライバシー／沈黙時割り込みゼロの朝初回＆3 時間離席復帰自動案内）、背景常時監視ゼロの明示トリガー限定 `ClipboardAssist`（`POST /v1/assist/clipboard`・`Alt+Shift+C` ホットキー・64-bit 安全 Win32 `CF_UNICODETEXT` 単発読取・生秘密鍵／単体 API キー `0 bytes` 即破棄の 3 重防衛・エラー診断／URL 調査／タスク化／要約の 4 種自動トリアージ）、および画面 OCR を `StuckDiagnosisEngine` と `WorkingMemory` へ直結する `ScreenQueryBridge` v2（`Alt+Shift+Q`／「今の画面のエラー見て」）を追加しました。
- **Horizon 1 エラー詰まり解決アシスト ＆ ルート横断ワーキングメモリ（`v0.11.0`）**: `BuildLogWatcher` v2（10 言語・ツールチェーン対応、最大 40 行 Head+Tail トレースバック捕捉、正規化 `error_fingerprint` 反復検知、Path Jail 厳守のプロジェクトログ自動発見）と `< 25 ms` 決定論的 3 点根拠突合 `StuckDiagnosisEngine`（過去の自己解決メモ `error_resolutions` `[E1]` ＋ ワークスペース実ソース前後 ±10 行 `[E2]` ＋ 17k コーパス想起 `[E3]`、自然言語解決メモ学習、`murmur_observer` 音声ゼロ 1 行助け舟）、および 5 スロット構造化ワーキングメモリ `WorkingMemoryScratchpad`（`focus_topic` / `last_error_context` / `last_finding` / `recent_entities` / `session_constraints` の TTL 管理＆再起動復元、指示語付きタスク自動補完、全ルート統一ノート保存提案、4 ブロック合計 `<= 1,600 文字` NPU 予算厳守、新規 REST API・Native GUI／Web HUD 統合）を実装しました。
- **Horizon 1 アシスタント知能育成 ＆ `embodied_state` 行動意図ステートバス（`v0.10.0`）**: 追加パッケージ依存ゼロ（Python 標準ライブラリ＋`psutil` のみ）のまま、SSRF 完全防御付き URL／公開ポスト 3 段読解・オプトイン軽量 Web 検索・多拡張子ローカルコード＋17k シャード横断の `ResearchEngine`（`POST /v1/research/query`・`DualBrain` 根拠注入・ワンターンノート保存連携）、日英自然言語対応の秘書の約束・タスク＆リマインド帳 `CommitmentLedger`（`GET/POST /v1/commitments`・`ActionRunner` ロールバック・`FocusFSM` 配慮型声かけ・`DailyDigest` 統合・C ドライブ `100.0 GB` 床凍結時 `0 bytes` 保護）、および 8 標準ステート（`listening` / `searching` / `thinking` / `eureka` / `speaking` / `consolidating` / `idle_wander` / `idle_relax`）の `embodied_state` SSE 実配線（2.5D 透過マスコットの視線・ミニ状態ピル・バウンス、Web Avatar Stage、Web HUD、Native GUI 同時連動）を実装しました。
- **ゼロ CDN WebGL2 VRM 1.0 ランタイム品質向上（`v0.9.1`）**: `<= 36 KB` のゼロ CDN WebGL2 VRM レンダラ（`vrm_webgl_lite.js`）および `/avatar` ステージを刷新し、自然な A ポーズ腕下げ待機、リロード不要の WebGL2 コンテキスト再利用（3D ⇄ 2.5D・衣装切替・省電力復帰＋GPU ロスト時自動 `<canvas>` 復旧）、2 パス多段カスケード `VRMC_node_constraint-1.0` 収束、標準＋カスタム表情（`shy`, `serious`, `jitome`, `sparkle`, `smug`, `teary`・一般 VRM 自動フォールバック付き）、および VRM 1.0 `overrideBlink` / `overrideMouth` / `overrideLookAt` 準拠を実現しました。
- **3層統合記憶想起・多ターン対話連続性 ＆ 日次ふりかえり（Daily Digest）＆ ワンクリック行動忘却（`v0.9.0`）**: 1.7万件超の自己学習シャード・マルチ PC 行動ログ（確認／訂正済み活動ラベルを最優先反映）・学習済み習慣を、合計 `<= 1,600` 文字の厳格バジェットで `/v1/chat` へ統合注入（`Layer A` 鮮度・直近活動プロジェクト連動・多様性キャップ＆追い質問補完付きシャード想起、`Layer B` 直近マルチ PC・習慣スナップショット、`Layer C` 直近 30 分の多ターン `chat_turns` スライディング履歴）。`< 15 ms`・ゼロ PII の `GET/POST /v1/memory/daily_digest`（C ドライブ `100.0 GB` 床保護付き `.aimod` 任意結晶化および TTS・50Hz 口パク吹き出し連動）、時間軸チャット質問ルート、時間窓／PC 指定の `POST /v1/memory/forget_activity`、Native GUI・Web HUD のワンクリック「今日のふりかえり」／記憶参照バッジ／直近24h行動ログ忘却 UI を備えます。
- **Engram TTS 音声発話 × 透過マスコット / Stage 50Hz 5母音口パク・吹き出し完全連動 ＆ マスコット座標・スケール・ロック永続化（`v0.8.0`）**: `engram-kernel-ai`（`:18080`）の WinRT TTS 音声読み上げ、`< 1 ms` 決定論的 50 Hz 5母音（`aa/ii/uu/ee/oo/sil`）フォールバック口パク生成器、およびリアルタイム返信吹き出しを透過デスクトップマスコット・`/avatar` ステージ・`/hud` 間で完全同期。永続音声設定（`tts_voice_enabled` / `auto_mute_tts_in_game`）と `POST /v1/voice/stop`（`Alt+Shift+X`）即時閉口に対応します。透過マスコットは負座標サブモニタ対応のマルチモニタ安全クランプ付きで保存座標・足元基準スケール（`50%〜150%`）・不透明度・ロック状態を自動復元し、右クリックメニューおよび Native GUI からサイズ変更・位置リセット・TTS 切替を行えます。
- **Win32 ピクセル透過マウス貫通デスクトップマスコット ＆ 2.5D 第一級継続／ゼロ CDN WebGL2 3D VRM マルチモデル切替（`v0.7.4`）**: 追加依存ゼロのフレームレス 8-bit 透過マスコット（`OPEN-REVERIE-OVERLAY.bat`、表示中 `< 35 MB`・非表示時 `0 MB`・`ΔGDI == 0, ΔUSER == 0`）が 2.5D レイヤーまたは 2D プロシージャル＋Phase 6 `ambient_murmur` 実況吹き出しをデスクトップ上へ直接描画。**`Alt+Shift+L`**（または GUI／トレイ／チャット）で `WS_EX_TRANSPARENT | WS_EX_NOACTIVATE` を適用すると、**キャラクター上のクリック・ドラッグ・ホイールが 100% 背後アプリや 3D ゲームへ貫通**し、マウス接近時は自動で半透明退避（`alpha 255 -> 72`）します。さらに GUI ダイアログから複数の 2.5D フォルダや `.vrm`/`.glb` ファイルをワンクリック登録・切替でき（生 OS パス非露出）、軽量な `layered_25d` を `"auto"` 既定優先に保ちつつ `vrm_3d` 選択時のみゼロ CDN ローカル WebGL2 VRM 0.x/1.0 ランタイム（`/v1/avatar/vrm_runtime.js`）を遅延起動、3D ゲーム稼働時は自動で `layered_25d (12 fps)` へ省電力退避します。
- **微細ジャンル分類・マイクロシャード `.aimod` 分割ローテーション ＆ 2段ピンポイント想起（`v0.6.0`）**: GPU 負荷ゼロの決定論的分類器（`ai_llm` / `gamedev_3d` / `app_web` / `system_ops` / `writing_docs` / `data_schema` / `general`）でローカル＋SSH の大規模コーパスをマイクロシャード（`reverie.rom.<root_slug>.<genre>.<project_tag>.s<NN>.aimod`、上限 40 ファイル / 96K 文字）へ自動分割し、SQLite FTS5＋CJK バイグラム索引による 10 ms 未満の高速想起（`GET /v1/memory/recall`, `GET /v1/memory/taxonomy`）を `/v1/chat` へスクラブ注入します。
- **無音テキスト実況つぶやき学習モード（`murmur_observer`）＆ 行動答え合わせ学習（`v0.6.0`）**: 第 5 プレゼンスモード `"murmur_observer"` では能動 TTS 音声とフォーカス奪取ポップアップを物理的に `0` 件へロックしたまま、自己学習進捗とマルチ PC 行動変化を 1 行テキストつぶやき（`ambient_murmur`）として Native GUI・`/avatar`・`/hud` へ配信。`[合ってる]` / `[訂正する]` ボタンや自然なチャット返答から `workflow.confirmed_activities` を継続学習します。
- **エージェント不要 SSH 読み取り専用リモート自己学習 ＆ 自宅 LAN マルチ PC 横断メッシュ（`v0.5.0`）**: リモート PC（Windows 11 デスクトップ PC や Ubuntu 機）へ新規常駐ソフトを入れずに、標準 OpenSSH（`ssh.exe`, `BatchMode=yes`, `ConnectTimeout=2`）＋ Stdin 読み取り専用インスペクタで相手機変更 `0 bytes` のまま差分学習します（相手機スリープ時は約 `2 秒` で無音スキップ・ローカル C ドライブ `100.0 GB` ハードフロア厳守）。さらに `pc-monitor`（`127.0.0.1:8090`, `GET` 専用）と任意導入の Bearer 認証付き `reverie-satellite` を統合し、デスクトップ PC が 3D ゲーム／高 GPU 負荷（`gpu_util >= 75%`）の間は SSH 走査を自動待機します。将来のローカル `.vrm`/`.glb` 接続に備えた検証メタデータ（`GET /v1/avatar/vrm_meta`）も備えます。
- **応答なし読み取り専用 ROM 自己学習 ＆ C ドライブ `100.0 GB` ハードフロア保護（`v0.4.1`）**: `silent_observer_rom`（`ROM自己学習`）を選ぶと能動通知・声かけを物理的に `0` 件へ抑止したまま、ワークスペース全体・`<USER_HOME>`・ドライブ全体を含む広域フォルダを厳格な読み取り専用（`open(..., "rb")`・Windows／認証情報／`AppData`／キャッシュ／`runtime` の $O(1)$ 自動スキップ・サブフォルダ均等ラウンドロビン巡回・秘密情報および `<USER_HOME>` 全文スクラブ）で差分学習し、キーロガー／生クリップボード監視なしで作業習慣・嗜好プロファイルを非公開 `.aimod` に蓄積します。二段ディスク保護（`115.0 GB` `CONSOLIDATE` → `100.0 GB` `STORAGE_FLOOR_FREEZE`）により C ドライブ空き容量 `100.0 GB` 未満では新規書込を `0 bytes` に物理凍結し、Native GUI Tab 3（`記憶・自己学習`）から 1 クリックで個別忘却（Right to Forget）できます。
- **ブラウザ不要ネイティブ常駐 GUI（`v0.5.0`）**: `tkinter/ttk` 製のダークスレート管理画面（表示中 `~20〜30 MB`、閉じると **`0 MB` へ完全解放**してトレイ常駐を継続）。`:18080` NPU ロード進捗の 3 状態ライブ表示（`engram_loading` / `paired_online` / `standalone_demo`）、C ドライブ `100.0 GB` 保護フロアメーター＆ローカル／SSH 統合記憶インスペクタ（Tab 3）、自宅 LAN マルチ PC メッシュ表示（Tab 4）、2.5D `/avatar` の 1 クリック起動、およびネイティブ GUI・トレイ・`/avatar`・`/hud` 間でリアルタイム同期する **`日本語 ⇄ English`** 切替を備えます。
- **三層脳 ＋ 非同期デュアルブレイン（System-1 / System-2）**: Layer 0 は知覚とプライバシー、Layer 1 は常駐海馬・文単位ストリーミング TTS・`P0/P1/P2` プリエンプション（`P2 -> P0` 実測 **`38.82 ms`**）、Layer 2 は `TurnTakingCallbackGate` を備えた非同期裏ワーカーです。重い依頼には NPU が即座に相槌を返し、調査は裏ワーカーが進めます。
- **可変プライバシー**: `cached_fast` 事前検査は **`0.004 ms`**。口頭／チャットでの TTL 付き一時アンロック `grant_temporary_unlock(scope, ttl_sec)` に対応し、長期 `.aimod` への書き込み前に機密情報をスクラブします。
- **2.5D アバターステージ**（`/avatar`）: 50 Hz の `tts_speech_chunk`（`rms_envelope_50hz` ＋ `viseme_peaks`）によるリップシンク、5 母音、独立した虹彩視線、2 次バネ髪物理、衣装切替、内蔵プロシージャル 2D フォールバック、3D ゲーム前面時の **12 fps 省電力モード**を備えます。
- **インクリメンタル `BuildLogWatcher`**: 再スキャンせずビルドログを追尾し、停滞とエラーを検知します。
- **`ModGovernor` 4 重安全ガード**: 自律的な Mod 編集は `runtime/managed_mods/` 配下かつ `"authored_by": "reverie-core"` のものに限定します。整理した Mod は `.trash/` に移動し、ワンクリックで復元できます。
- **3 段階の安全なエージェンシー**: Level 0 は自動・非破壊の学習、Level 1 はフォーカスを奪わないささやき、Level 2 は承認済みアクション（ワンタイムトークン＋監査ログ＋`rollback`）です。

---

## グローバルホットキー

| ホットキー | 動作 |
| :--- | :--- |
| `Alt+Shift+R` | クイックチャット |
| `Alt+Shift+Q` | 画面に質問 |
| `Alt+Shift+X` | Barge-In／TTS 停止 |
| `Alt+Shift+A` | 透過デスクトップマスコット表示 / 非表示（または `/avatar` ステージ） |
| `Alt+Shift+L` | マスコット貫通ロック切替（`WS_EX_TRANSPARENT`） |
| `Alt+Shift+C` | 明示トリガー限定・安全クリップボード補助（エラー診断／URL／タスク／要約） |

---

## HTTP / SSE API と C# ゲーム・アプリ連携 SDK

```powershell
# 内蔵 50 Hz リップシンクのデモ発話を起動
curl -X POST http://127.0.0.1:18090/v1/avatar/demo_utterance

# イベントストリームを購読（tts_speech_chunk、gaze_target_xy、感情タグなど）
curl -N http://127.0.0.1:18090/v1/events/stream
```

ゲームやデスクトップアプリ組み込み（.NET 8 / C# 12）向けに、単一ファイル・ゼロ依存の SDK（`ReveriePartnerClient.cs`、`LipSync50HzPlayer` 同梱）を提供しています：

```csharp
using Reverie.Client;

using var client = new ReveriePartnerClient("http://127.0.0.1:18090");
var lipSync = new LipSync50HzPlayer();

await foreach (ReverieSseEvent evt in client.SubscribeEventsAsync(replay: 0, ct: ct).ConfigureAwait(false))
{
    lipSync.IngestEvent(evt); // tts_speech_chunk / barge_in / gaze / emotion
}
// フレーム更新ループ内で lipSync.Update(delta) を呼び、MouthOpen / CurrentVowel を参照
```

詳細: [C# ゲーム・アプリ連携 SDK ガイド](./sdk/godot_csharp/README.md)

---

## ロードマップ

| フェーズ | バージョン | ステータス | スコープ |
| :--- | :--- | :---: | :--- |
| Phase 1 | `v0.1.0` | 完了 | Win32 知覚、可変 `PolicyConfig`、口頭 TTL アンロック、`cached_fast` 事前検査、睡眠 `.aimod` 結晶化、Ambient HUD |
| Phase 2 | `v0.2.0` | 完了 | 文単位ストリーミング TTS、`P2 -> P0` プリエンプション、非同期デュアルブレイン、1 クリック承認アクション＋ロールバック |
| Phase 3 | `v0.3.0` | 完了 | 2.5D アバターステージ、ゼロコンソール Win32 トレイ＋ホットキー、インクリメンタル `BuildLogWatcher`、C# ゲーム・アプリ連携 SDK |
| Phase 3.1 | `v0.3.1` | 完了 | Apache-2.0 公開、ワンクリックセットアップ、単体デモプレビュー、日英ドキュメント、公開用エクスポート検査 |
| Phase 3.2 | `v0.3.2` | 完了 | ブラウザ不要ダークスレート・ネイティブ GUI（閉じると `0 MB` 解放）、`:18080` NPU 起動進捗、日英リアルタイム同期 UI |
| Phase 4 | `v0.4.0` | 完了 | `silent_observer_rom` 読み取り専用 ROM 自己学習＆嗜好プロファイリング、C ドライブ `100.0 GB` `STORAGE_FLOOR_FREEZE` 保護、Native GUI 記憶インスペクタ（1 クリック忘却） |
| Phase 4.1 | `v0.4.1` | 完了 | 広域学習フォルダ登録（ワークスペース・`<USER_HOME>`・ドライブ全体）、保護／キャッシュ枝 $O(1)$ 自動スキップ、偏り防止サブフォルダ均等ラウンドロビン巡回＆ドメイン抽出 |
| Phase 5 | `v0.5.0` | 完了 | エージェント不要 SSH 読み取り専用リモート自己学習（Windows Desktop / Ubuntu）、自宅 LAN マルチ PC 横断メッシュ（`pc-monitor` `:8090`＋ゲーム時 SSH 自動待機＋`reverie-satellite`）、Tab 3/4 GUI＆3D VRM 準備フック |
| Phase 6 | `v0.6.0` | 完了 | 微細ジャンル分類・マイクロシャード `.aimod` 分割ローテーション・FTS5＋CJK バイグラム 2段ピンポイント想起（`/v1/chat` 注入）＆無音テキスト実況つぶやき学習モード（`murmur_observer`）・行動答え合わせ学習 |
| Phase 7 | `v0.7.4` | 完了 | Win32 ピクセル透過マウス貫通デスクトップマスコット（`WS_EX_TRANSPARENT`＋`Alt+Shift+L`＋ホバー半透明化＋実況吹き出し）、2.5D/3D VRM マルチモデル切替＆ステージパン／ズーム、高コントラスト暗色コンボボックス、細粒度ブラウザ行動つぶやき、Engram 高速スキップ遮断器 |
| Phase 8 | `v0.8.0` | 完了 | Engram TTS 音声発話 × 透過マスコット / Stage 50Hz 5母音口パク・返信吹き出し完全連動、永続音声＆ゲーム自動消音ポリシー、`POST /v1/voice/stop`（`Alt+Shift+X`）即時閉口、マルチモニタ安全復元付きマスコット座標・足元基準スケール・ロック永続化＆右クリック／GUI 操作 |
| Phase 9 | `v0.9.0` | 完了 | 3層統合記憶注入（`<= 1,600` 文字）・鮮度／活動連動／多様性キャップ想起・楕円的追い質問補完・30分多ターン対話連続性、`< 15 ms` ゼロ PII マルチ PC `DailyDigestEngine`（`GET/POST /v1/memory/daily_digest`・C ドライブ `100.0 GB` 床保護付き `.aimod` 結晶化）、`POST /v1/memory/forget_activity`、Native GUI／Web HUD ふりかえり＆記憶参照バッジ＆24h忘却 UI |
| Phase 9.1 | `v0.9.1` | 完了 | ゼロ CDN WebGL2 VRM 1.0 ランタイム4課題一括修正（`<= 36 KB`）：自然な A ポーズ腕下げ待機、リロードなしの WebGL2 コンテキスト再利用＆ロスト復旧（3D/2.5D・衣装・省電力復帰）、2パス多段カスケード `VRMC_node_constraint-1.0` 収束、標準＋カスタム表情拡張（一般 VRM フォールバック付き）、VRM 1.0 `overrideBlink` / `overrideMouth` / `overrideLookAt` 準拠 |
| Phase 10 | `v0.10.0` | **公開済** | Horizon 1 アシスタント知能育成：SSRF 防御付き `ResearchEngine`（URL／公開ポスト 3 段読解・オプトイン Web・多拡張子ローカルコード＋17k シャード・`DualBrain` 根拠注入）、日英自然言語 `CommitmentLedger`（約束・リマインド・`FocusFSM` 配慮声かけ・`ActionRunner` ロールバック・`DailyDigest` 統合）、`embodied_state` 行動意図ステートバス実配線（2.5D オーバーレイ・Web Avatar・Web HUD・Native GUI 連動） |
| Phase 11 | `v0.11.0` | **公開済** | Horizon 1 エラー詰まり解決アシスト＆ルート横断ワーキングメモリ：`BuildLogWatcher` v2（10 パターン・40 行 Head+Tail・正規化指紋・安全ログ自動発見）、`< 25 ms` 3 点突合 `StuckDiagnosisEngine`・自己学習 `error_resolutions`・`murmur_observer` 助け舟、5 スロット `WorkingMemoryScratchpad`（指示語タスク展開・全ルート統一ノート保存・短期制約・`<= 1,600 文字` 4 ブロック予算・REST API／GUI／HUD 統合） |
| Phase 12 | `v0.12.0` | **公開済** | Horizon 1 朝の作戦会議＆安全クリップボード連携＆画面質問 v2：`< 15 ms` `MorningBriefingEngine`（`daily_focus_plans`・1 ターン目標ピン留め・`DailyDigest` 連動・距離感厳守の自動開始）、ゼロ常時監視 `ClipboardAssist`（`Alt+Shift+C`・3 重秘密鍵遮断・4 種自動トリアージ）、`ScreenQueryBridge` v2（画面 OCR → `StuckDiagnosis`＋`WorkingMemory` 直結） |
| Phase 13 | `v0.13.0` | **現行版** | Horizon 2 / Step 3D-1 追加依存ゼロ `d3d11.dll` + DirectComposition 透過 3D VRM デスクトップオーバーレイ（`reverie.overlay_3d`・`OPEN-REVERIE-OVERLAY-3D.bat`）：`WS_EX_NOREDIRECTIONBITMAP` Premultiplied MToon HLSL `vs_5_0`/`ps_5_0`、GPU モーフ＋スキニング、2 パス `VRMC_node_constraint-1.0`、Zero-GC NatuPy バスト物理、`:18090` SSE 同期、GUI／HUD／チャット `2.5D ⇄ 3D` 切替＆3D ゲーム時 `0 MB` 2.5D 自動退避 |

---

## ドキュメント

- [`GEMINI.md`](./GEMINI.md): プロジェクト憲法、可変ポリシー、Mod 安全境界
- [`docs/00_MASTER_ARCHITECTURE.md`](./docs/00_MASTER_ARCHITECTURE.md): 全体アーキテクチャ設計書（Phase 1〜7）
- [`docs/results/PHASE1_V05_SENSORY_MVP_AUDIT.md`](./docs/results/PHASE1_V05_SENSORY_MVP_AUDIT.md): Phase 1 監査レポート
- [`docs/results/PHASE2_V06_DUAL_BRAIN_AUDIT.md`](./docs/results/PHASE2_V06_DUAL_BRAIN_AUDIT.md): Phase 2 監査レポート
- [`docs/results/PHASE3_AVATAR_TRAY_AND_SDK_AUDIT.md`](./docs/results/PHASE3_AVATAR_TRAY_AND_SDK_AUDIT.md): Phase 3 監査レポート
- [C# ゲーム・アプリ連携 SDK ガイド](./sdk/godot_csharp/README.md): 単一ファイル `.NET 8` クライアント＆50 Hz 口パク連携ガイド

---

## ライセンス

[Apache License, Version 2.0](./LICENSE) の下で公開されています。
