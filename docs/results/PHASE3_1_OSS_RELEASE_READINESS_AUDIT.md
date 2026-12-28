# Phase 3.1 (`v0.3.1` Public Beta) OSS 公開準備・スタンドアロンデモ・Zero-PII クリーンエクスポート監査レポート

- **対象リポジトリ**: `reverie-core` (`v0.3.1` Public Beta / CLI: `reverie`)
- **連携バックエンド**: `engram-kernel-ai v0.6.0` / `v0.7.0`（`http://127.0.0.1:18080`、非改変 `0 B`・疎結合 HTTP/SSE 連携）
- **監査実施日**: 2026-12-28
- **ランタイム依存**: Python 3.13 標準ライブラリ ＋ `psutil==7.2.2` のみ（追加 `pip` / NuGet / npm パッケージ `0` 個・外部 CDN `0` 件）
- **ローカル Git 履歴保全**: `main`（`6f5c58d`）および既存注釈付きタグ（`v0.1.0`, `v0.2.0`, `v0.3.0`）を完全非破壊で維持（未コミット作業ツリーのまま提出）

---

## 1. 合格ゲート総括（Quantitative Acceptance Gates）

| 検証項目 | 合格基準 | 実測値 | 判定 |
| :--- | :--- | :--- | :--- |
| 全追跡ファイル Zero-PII 検査（`GEMINI.md`・`docs/prompts/*.md`・`docs/00_MASTER_ARCHITECTURE.md` 含む） | OS ユーザー名 `0` 件・個人アーカイブ／キャラ名 `0` 件・未注釈私的 LAN IP `0` 件 | **全項目 `0` 件**（全 67 公開対象ファイル走査） | **PASS** |
| 非破壊クリーン公開 Git エクスポート（`scripts/export_public_repo.py`） | 一時ディレクトリへ 1 コミット `main` 出力、`git log -p --all` 違反 `0` 件、全ファイル `< 5 MiB`、終了時 100% 削除 | **違反 `0` 件**（`67` ファイル、`commit_count=1`、最大ファイル `90,147 B`、必須 7 ファイル完備、一時ディレクトリ完全削除） | **PASS** |
| スタンドアロン 50 Hz デモ発話（`:18080` オフライン・`port=0`・`play_audio=False`） | `POST /v1/avatar/demo_utterance` および `reverie demo-speech` が 50 Hz 5 母音 `tts_speech_chunk`（`is_final_chunk=True`）を `/v1/events/stream` へ配信 | **`rms_envelope_50hz` 75 点（1,500 ms）・5 母音（`aa/ii/uu/ee/oo`＋`sil`）・`gaze_target_xy=[0.5, 0.38]`・`is_final_chunk=True`** 受信確認 | **PASS** |
| ワンクリック冪等セットアップ（`SETUP-REVERIE.bat --verify-only --non-interactive`） | 終了コード `0`、既存 `.venv` および `runtime/avatar.local.json` 無改変 | **終了コード `0`**、`.venv/pyvenv.cfg` mtime 不変・`runtime/avatar.local.json` 非作成／不変 | **PASS** |
| `ui_hud.html` 単一ファイル制約（`/`, `/hud`, `/ui`） | `< 62 KB`・外部 `http(s)://` / CDN `0` 件・`v0.3.1` 表示 | **`39,811 B`（38.88 KB）**・外部 URL **`0` 件**・`/ui` エイリアス追加 | **PASS** |
| `ui_avatar.html` 単一ファイル制約（`/avatar`） | `< 68 KB`・外部 `http(s)://` / CDN `0` 件・1 クリックデモボタン搭載 | **`42,623 B`（41.62 KB）**・外部 URL **`0` 件**・`Test 50Hz Lip-Sync Demo` ボタン搭載 | **PASS** |
| ライセンス ＆ バイリンガル `README` | ルート `LICENSE`（Apache-2.0）、`README.md`（英）＋ `README.ja.md`（日）1 行目相互リンク | **`LICENSE`（11,358 B, Apache-2.0 全文）**・日英 `README` 1 行目相互リンク検証済み | **PASS** |
| オフライン決定論テスト全 12 スイート（`port=0`・`play_audio=False`・`cp932` 耐性） | 12/12 スイート PASS（ポップアップ `0` 回・`CeVIO-*` `0` 件・`HKCU\...\Run` 書込 `0` 件） | **12/12 スイート（計 36 チェック）PASS**（合計 `48.67 秒`） | **PASS** |
| 上流不変 ＆ ローカル履歴保護 | `engram-kernel-ai` 変更 `0 B`・ローカル `main` / タグ不変 | `engram-kernel-ai` **`0 B`**・`v0.1.0` / `v0.2.0` / `v0.3.0` タグ不変 | **PASS** |

---

## 2. 実装サマリー（Tracks 3.1-A 〜 3.1-D）

### Track 3.1-A: ワンクリック導入 ＆ ゼロ障壁スタンドアロンデモ
- **`SETUP-REVERIE.bat`（新規）**: Python 3.11〜3.13 検出、既存 `.venv` の非破壊再利用（未作成時は `uv venv` / `python -m venv` で生成）、`psutil>=6.0` ＋ `pip install -e . --no-deps`、Git 非追跡 `runtime/`・`runtime/managed_mods/`・`runtime/avatar.example.json` の安全な初期化（既存 `runtime/avatar.local.json` は絶対に上書きしない）、`:18080/health` 非致命プローブ、`--verify-only` / `--non-interactive` 対応を実装。
- **`PREVIEW-REVERIE-DEMO.bat`（新規）**: `engram-kernel-ai :18080` 未起動でも即座に `/avatar` および `/ui`（`/hud`）を起動し、ヘルスチェック応答後に `reverie demo-speech --wait-ready-sec 15` で初回 50 Hz 5 母音リップシンク挨拶を自動送信するプレビューランチャー（`--no-browser`・`--port` 数値検証・`:8080` 予約ポート拒否ガード付き）。
- **`src/reverie/server/daemon.py` / `src/reverie/cli.py` / `src/reverie/server/ui_avatar.html` / `src/reverie/server/ui_hud.html`**:
  - ループバック限定 `POST /v1/avatar/demo_utterance` と `ReverieDaemon.emit_demo_utterance()` を実装（`play_audio=False` 固定無音・`scrub_sensitive_text()`＋500 文字上限サニタイズ・50 Hz 75 サンプル `rms_envelope_50hz`・5 母音 `viseme_peaks`・`gaze_target_xy`・`is_final_chunk=True` を `/v1/events/stream` へ配信）。
  - `GET /ui` を `ui_hud.html` 配信エイリアスとして追加。`ui_avatar.html` のツールバーに 1 クリック **`Test 50Hz Lip-Sync Demo`** ボタンを配置し、オフライン時のチャット送信にも `demo_lip_sync: true` を連動。
  - CLI サブコマンド `reverie demo-speech`（`--wait-ready-sec` 対応）を追加。バージョンを `0.3.1` へ更新（`pyproject.toml`, `src/reverie/__init__.py`, `daemon.py`, `ui_hud.html`）。

### Track 3.1-B: 全ドキュメント PII 浄化 ＆ 非破壊クリーン公開 Git エクスポーター
- **`GEMINI.md`・`docs/prompts/01..04_*.md`・`docs/00_MASTER_ARCHITECTURE.md`**: 残存していた OS ユーザー名付きワークスペースパスを `<WORKSPACE_ROOT>` に統一し、個人アーカイブフォルダ名・個人キャラクター固有名詞を汎用表記（`個人アーカイブ` / `<PERSONAL_ARCHIVE_DIR>` / 汎用 26 レイヤー仕様）へ完全置換。
- **テスト内ダミー IP の明示注釈化 ＆ バージョン参照の動的化**: `tests/test_approved_actions_and_cleanup_plan.py`、`tests/test_daemon_and_sleep_e2e.py`、`tests/test_privacy_and_policy.py` の合成 RFC1918 テストベクタ行に `# synthetic-test-ip` 注釈を付与。`tests/test_avatar_stage_and_power_saver.py` および `tests/test_godot_csharp_sdk.py` のバージョン検査を `reverie.__version__` 動的参照へ更新。
- **`scripts/export_public_repo.py`（新規）**: ローカル履歴に一切触れず、`git ls-files --cached --others --exclude-standard` から個人データ・大容量バイナリを除外して `--out-dir` へクリーンな単一コミット `main` リポジトリ（リリース専用署名 `reverie-core-release <release@reverie-core.local>`）を出力。`audit_public_git_repo()` が `git log -p --all` と作業ツリー全体を走査し、OS ユーザー名・動的組立した個人リテラル・未注釈 RFC1918 IP・5 MiB 超ファイル・必須リリースファイル欠落を厳格検証。

### Track 3.1-C: Apache-2.0 `LICENSE` ＆ 日英バイリンガル `README`
- **`LICENSE`（新規）**: Apache License, Version 2.0（January 2004）全文をルートに配置。
- **`README.md`（英語・更新） / `README.ja.md`（日本語・新規）**: 1 行目に `[English](./README.md) | [日本語](./README.ja.md)` の相互リンクを配置し、3 ステップクイックスタート（`SETUP-REVERIE.bat` → `PREVIEW-REVERIE-DEMO.bat` → `START-REVERIE-TRAY.bat`）、Public Mechanism vs. Private Persona 分離表、アーキテクチャ要点、ホットキー表（`Alt+Shift+R/Q/X/A`）、実 API 準拠の HTTP/SSE ＆ Godot 4 C# SDK（`SubscribeEventsAsync` + `LipSync50HzPlayer`）スニペット、Phase 1〜5 ロードマップを整備。

### Track 3.1-D: Suite #12（`tests/test_oss_release_readiness.py`）＆ 全 12 スイート回帰検証
- 既存 11 スイート（32 チェック）に加え、Suite #12（4 チェック）を追加し **12/12 スイート（計 36 チェック）PASS** を確認。

---

## 3. オフライン決定論テスト全 12 スイート結果

すべて `port=0`・`play_audio=False`・ブラウザ/ポップアップ `0` 回・`cp932` パイプ耐性条件で実行しました。

| # | スイート | 実行時間 | 結果 |
| :---: | :--- | :---: | :---: |
| 1 | `tests/test_adaptive_presence_and_habits.py` | 1.00s | **PASS** |
| 2 | `tests/test_approved_actions_and_cleanup_plan.py` | 1.66s | **PASS** |
| 3 | `tests/test_avatar_stage_and_power_saver.py` | 2.02s | **PASS** |
| 4 | `tests/test_daemon_and_sleep_e2e.py` | 9.75s | **PASS** |
| 5 | `tests/test_dual_brain_async_and_callbacks.py` | 2.81s | **PASS** |
| 6 | `tests/test_godot_csharp_sdk.py`（`.NET 8` 実ビルド＋ライブ E2E 含む） | 6.24s | **PASS** |
| 7 | `tests/test_mod_governor_safety.py` | 0.88s | **PASS** |
| 8 | `tests/test_oss_release_readiness.py`（Check 1〜4 新規） | 15.96s | **PASS (4/4)** |
| 9 | `tests/test_privacy_and_policy.py` | 1.68s | **PASS** |
| 10 | `tests/test_sensory_v05_bridge.py` | 1.66s | **PASS** |
| 11 | `tests/test_tray_hotkeys_and_log_watcher.py` | 1.47s | **PASS** |
| 12 | `tests/test_v06_streaming_and_preemption.py` | 3.55s | **PASS** |
| — | **合計** | **48.67s** | **12/12 PASS** |

---

## 4. 公開 GitHub プッシュ手順（非破壊エクスポート利用）

ローカル開発リポジトリの履歴（`v0.1.0`〜`v0.3.0`）を改変せず、クリーンな単一コミット履歴で公開リポジトリへプッシュする手順は以下の通りです。

```powershell
cd <WORKSPACE_ROOT>\reverie-core

# 1. 作業ツリーの変更をローカル main にコミット（レビュー後）
# 2. クリーンな公開用ステージング Git リポジトリを生成＆自動 Zero-PII 監査
.venv\Scripts\python.exe scripts\export_public_repo.py --out-dir <EXPORT_DIR>\reverie-core-public --overwrite

# 3. 監査 PASS を確認した出力先ディレクトリから GitHub へプッシュ
cd <EXPORT_DIR>\reverie-core-public
git remote add origin https://github.com/<ORG_OR_USER>/reverie-core.git
git push -u origin main
```
