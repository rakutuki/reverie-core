[English](./README.md) | [日本語](./README.ja.md)

# reverie-core

![version](https://img.shields.io/badge/version-v0.3.2%20Public%20Beta-blue) ![license](https://img.shields.io/badge/license-Apache--2.0-green) ![deps](https://img.shields.io/badge/deps-stdlib%20%2B%20psutil-lightgrey)

**あなただけの本当の秘書、アシスタント、そして相棒を作ろう！** — 開発・調べ物・日常作業の傍らで負荷ゼロで寄り添い、50 Hz 2.5D 口パク会話と裏調査を同時進行しながら記憶をローカルで育てる 27 MB 常駐パートナー AI（`engram-kernel-ai` 連携）。

![reverie-core Architecture Overview](./docs/assets/reverie_core_architecture_overview.svg)

`reverie-core`（CLI: `reverie`）は、Copilot+ PC（48 TOPS NPU、16〜32 GB RAM）および標準 Windows 環境向けの常駐パートナー基盤です。IDE での開発・Web 会議・制作作業・ゲームと同居しても、CPU/GPU・メモリ帯域・集中力を奪いません。集中時は静かに見守り、話しかければ自然な 50 Hz 口パクで応答し、重いログ解析や調査は裏ワーカーに任せ、アイドル時にはあなたとの記憶を `.aimod` に結晶化します。

`reverie-core` 自身は LLM 重み・NPU 推論グラフ・OCR・音声エンジンを内包しません。「頭脳と感覚器」はループバック HTTP / SSE（`http://127.0.0.1:18080`）経由で `engram-kernel-ai` から利用します。

---

## 3 ステップ・クイックスタート

1. **セットアップ** — `SETUP-REVERIE.bat` を実行します。ワンクリックで何度実行しても安全（冪等）で、`.venv` の作成または再利用、`psutil` と `reverie-core` のインストール、Git 追跡外の `runtime/` と `runtime/avatar.example.json` の準備まで行います。
2. **プレビュー** — `PREVIEW-REVERIE-DEMO.bat` を実行すると、単体のブラウザプレビュー（`/avatar` と `/ui`）が即座に開きます。内蔵プロシージャル 2D アバターと、1 クリックの **Test 50Hz Lip-Sync Demo** を試せます。`engram-kernel-ai` の `:18080` が未導入でも動作し、`:18080` が起動すると自動で接続します。
3. **ペアリングと常駐** — `engram-kernel-ai`（`:18080` 上の `v0.6.0` / `v0.7.1`、48 TOPS NPU）を導入し、`START-REVERIE-TRAY.bat` を起動します。ゼロコンソールの Win32 トレイ常駐と、ブラウザ不要で `< 0.2秒` 起動する **ネイティブ常駐パートナー GUI**（開いている間 `~20〜30 MB`、閉じてトレイに戻すと **`0 MB` 解放**、`:18080` NPU 起動進捗のライブ表示、日英リアルタイム同期切替）が利用できます。管理画面はいつでも `OPEN-REVERIE-GUI.bat` から再表示できます。

```powershell
cd <WORKSPACE_ROOT>\reverie-core
.\SETUP-REVERIE.bat            # 1. ワンクリックセットアップ
.\PREVIEW-REVERIE-DEMO.bat     # 2. 単体 2.5D アバタープレビュー (:18090)
.\START-REVERIE-TRAY.bat       # 3. トレイ常駐＋ネイティブ GUI（無表示起動は --minimized）
.\OPEN-REVERIE-GUI.bat         # 4. ネイティブ管理画面をいつでも開く（閉じると UI RAM 0 MB）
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
- **ブラウザ不要ネイティブ常駐 GUI（`v0.3.2`）**: `tkinter/ttk` 製のダークスレート管理画面（表示中 `~20〜30 MB`、閉じると **`0 MB` へ完全解放**してトレイ常駐を継続）。`:18080` NPU ロード進捗の 3 状態ライブ表示（`engram_loading` / `paired_online` / `standalone_demo`）、2.5D `/avatar` の 1 クリック起動、およびネイティブ GUI・トレイ・`/avatar`・`/hud` 間でリアルタイム同期する **`日本語 ⇄ English`** 切替を備えます。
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
| `Alt+Shift+A` | `/avatar` ステージを開く |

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
| Phase 3.2 | `v0.3.2` | **現行版** | ブラウザ不要ダークスレート・ネイティブ GUI（閉じると `0 MB` 解放）、`:18080` NPU 起動進捗、日英リアルタイム同期 UI |
| Phase 4 | `v0.4.0` | 計画中 | `silent_observer_rom`: 読み取り専用のインクリメンタルな知識・嗜好学習を `.aimod` に蓄積、記憶インスペクタ UI |
| Phase 5 | `v0.5.0` | 計画中 | 自宅 LAN のマルチ PC コンテキストメッシュ、3D VRM 身体のドロップイン接続 |

---

## ドキュメント

- [`GEMINI.md`](./GEMINI.md): プロジェクト憲法、可変ポリシー、Mod 安全境界
- [`docs/00_MASTER_ARCHITECTURE.md`](./docs/00_MASTER_ARCHITECTURE.md): 全体アーキテクチャ設計書（Phase 1〜5）
- [`docs/results/PHASE1_V05_SENSORY_MVP_AUDIT.md`](./docs/results/PHASE1_V05_SENSORY_MVP_AUDIT.md): Phase 1 監査レポート
- [`docs/results/PHASE2_V06_DUAL_BRAIN_AUDIT.md`](./docs/results/PHASE2_V06_DUAL_BRAIN_AUDIT.md): Phase 2 監査レポート
- [`docs/results/PHASE3_AVATAR_TRAY_AND_SDK_AUDIT.md`](./docs/results/PHASE3_AVATAR_TRAY_AND_SDK_AUDIT.md): Phase 3 監査レポート
- [C# ゲーム・アプリ連携 SDK ガイド](./sdk/godot_csharp/README.md): 単一ファイル `.NET 8` クライアント＆50 Hz 口パク連携ガイド

---

## ライセンス

[Apache License, Version 2.0](./LICENSE) の下で公開されています。
