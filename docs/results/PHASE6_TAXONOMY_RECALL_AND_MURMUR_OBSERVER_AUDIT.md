# Phase 6 (`v0.6.0`) 監査レポート — 微細ジャンル分類・マイクロシャード `.aimod` ローテーション・2段想起 ＆ 無音実況つぶやき学習モード（`murmur_observer`）

## 1. 実装サマリ

`reverie-core v0.6.0` において、3 台横断読み取り専用コーパス（ノートPC・デスクトップPC SSH・Ubuntu 機 SSH）の 10,000〜50,000+ ファイル規模へのスケール対応と、音声・フォーカス奪取ゼロのまま学習進捗とマルチ PC 行動観察を可視化・答え合わせ学習できる **`murmur_observer`** モードを実装した。追加 pip 依存は **`0` 件**（Python 標準ライブラリ + `psutil` のみ維持）。

### Track 6-A: 階層ジャンル分類・マイクロシャード `.aimod` 分割 ＆ 2段ピンポイント想起
- **新規モジュール**: `src/reverie/memory/corpus_taxonomy.py`
  - 7 種正規ジャンル（`ai_llm`, `gamedev_3d`, `app_web`, `system_ops`, `writing_docs`, `data_schema`, `general`）および日英ラベル（`GENRE_LABELS`）。
  - `classify_corpus_item(rel_path, text_excerpt, os_usernames=...)`: 事前コンパイル済みトークン集合と拡張子／パス重みによる決定論的ハイブリッド分類（実測 **`0.061 ms/file`**、OS ユーザー名を 100% 除外した `project_tag` 生成）。
  - `CorpusRecallRouter`: SQLite FTS5 ＋ CJK バイグラム検索（`GET /v1/memory/recall`, `GET /v1/memory/taxonomy`）と、PC ヒント（`ubuntu` / `desktop` / `notebook`）・アクティブプロジェクト・推定ジャンルによる 2 段再ランキング、スクラブ済みプロンプト注入および `:18080` オフライン時の根拠付き応答合成。
- **SQLite 冪等マイグレーション＆FTS5 索引** (`src/reverie/memory/episodes_db.py`):
  - `corpus_file_index` へ `genre`, `project_tag`, `shard_index` 列と複合インデックス `idx_corpus_shard_group` を追加（既存 DB は起動時に自動バックフィル）。
  - `corpus_fts`（FTS5）に ASCII 識別子トークン＋CJK バイグラムを格納し、特殊演算子（`NEAR`, `*`, `:`, `"`, `-`, `()` 等）を含むクエリも安全にリテラル引用して `sqlite3.OperationalError` を完全防止。
- **マイクロシャード `.aimod` 自動ローテーション＆統一忘却** (`rom_corpus_learner.py`, `ssh_remote_learner.py`, `preference_profiler.py`, `self_study_config.py`):
  - `max_files_per_shard`（既定 `40`、範囲 `5..500`）および `96,000` 文字上限に基づき `reverie.rom.<root_slug>.<genre>.<project_tag>.s<NN>.aimod` へ自動分割。再索引時は既存ファイルの `shard_index` を安定維持。
  - `:18080` オフライン時は同一ティック内での重複 TCP 拒否待機を短絡し、純粋データフォールバック `.aimod`（`"distribution_tier": "private_local"`, `genre`, `project_tag`, `shard_index` 付与）を高速生成。
  - `PreferenceProfiler.forget_study_root()` が旧モノリシック・全マイクロシャード `.aimod`・全ステージング `.md`・`corpus_file_index`・`corpus_fts` を一括忘却。

### Track 6-B: 無音テキスト実況つぶやきモード（`murmur_observer`）＆ 答え合わせ学習
- **第 5 プレゼンスモード `"murmur_observer"`** (`config.py`, `proactive_gate.py`, `voice_hud_relay.py`, `dual_brain.py`, `cli.py`, `win32_tray.py`, `daemon.py`):
  - 能動提案・能動 TTS（`speak` / `speak_stream`）・音声コールバック・ビルドログ提案を物理的に **`0` 件** へ抑止しつつ、バックグラウンド読み取り専用自己学習とテキスト専用 `ambient_murmur` SSE 配信を有効化。
- **新規モジュール**: `src/reverie/senses/murmur_engine.py`
  - `AmbientMurmurEngine`: 学習進捗つぶやき（`kind="study_progress"`）とマルチ PC 状態遷移つぶやき（`kind="activity_observation"`）をクールダウン・重複排除・プライバシーシールド遮断（パスワード管理／認証窓では `0` 件）・C ドライブ `100.0 GB` `STORAGE_FLOOR_FREEZE` 時の DB 書込 `0 B` 厳守付きで配信。
  - `POST /v1/murmurs/feedback`・`GET /v1/murmurs/recent`・`POST /v1/murmurs/evaluate_once` およびチャット自然応答（`route="murmur_feedback"`）により、`activity_murmur_log` 更新と `PreferenceProfiler` への `workflow.confirmed_activities` 蒸留を即時実行。

### Track 6-C: Native Partner GUI・日英 `ui_i18n.py`・`/avatar` 吹き出し・`/hud` 統合
- `src/reverie/ui_i18n.py`: `ja` / `en` 完全キー一致（簡体字混入 `0` 件）。
- `src/reverie/gui/native_gui.py`: Tab 1 に第 5 ラジオボタン `rb_murmur_study` とライブ実況つぶやきカード（`[今すぐ状況つぶやき]` / `[合ってる]` / `[訂正する]`）、Tab 3 に `lbl_taxonomy_breakdown` を追加。非ブロッキング SSE 即時クローズ（実測 **`30.28 ms`** `< 100 ms`）と省メモリ（実測 **`39.9 MB`** `< 45 MB`）を維持。
- `src/reverie/server/ui_avatar.html`（**`47,575 B`** `< 68 KB`, 外部 URL `0` 件）: グラスモーフィズム吹き出し `#murmurBubble`（1 クリック `👍` 確認・12 秒自動フェード・音声再生 `0`）。
- `src/reverie/server/ui_hud.html`（**`44,843 B`** `< 62 KB`, 外部 URL `0` 件）: `v0.6.0` バッジ、第 5 ピル `Murmur`、`ambient_murmur` テキスト表示対応。

---

## 2. セキュリティ・並行性・不変条件監査（Tier-4）

| 監査観点 | 結果 | 詳細 |
| :--- | :---: | :--- |
| FTS5 クエリインジェクション耐性 | **PASS** | `_extract_corpus_tokens` で英数字・CJK のみ抽出して全トークンを二重引用符リテラル化し、パラメータ化 `?` で `MATCH` 実行＋`OperationalError` フォールバック保護。悪意ある演算子入力でも HTTP 200 / 例外 0 件を確認。 |
| マイクロシャード境界・C: 100 GB 凍結・忘却 | **PASS** | `scan_once` 開始時・結晶化直前・シャード生成ループ内の 3 段階で `storage_freeze_active` を検証（凍結時書込 `0 B`）。`P2 -> P0` プリエンプション時の部分確定件数集計および `_MAX_DIGEST_CHARS_PER_SHARD = 96_000` 上限を強化済み。`forget_root` は全シャード＋ステージング＋FTS5 を完全除去。 |
| `murmur_observer` 無音・プライバシー遮断 | **PASS** | 能動 TTS / 提案 / コールバック 100% 抑止、`ambient_murmur` は `play_audio: False, text_only: True` 固定、`1Password.exe` 等の保護対象窓では `emitted=False` を確認。 |
| ゼロ PII・ゼロ LAN 漏洩・ゼロ簡体字 | **PASS** | `project_tag`・想起スニペット・実況つぶやき・公開リポジトリエクスポート（`scripts/export_public_repo.py`）で OS ユーザー名・生ホスト名・未注釈 RFC1918/CGNAT IP・簡体字リークすべて **`0` 件**。 |
| 隣接リポジトリ非汚染 | **PASS** | `engram-kernel-ai` は変更 `0 bytes`。`SETUP-REVERIE.bat` は純 ASCII + CRLF 維持。 |

---

## 3. 全 16 スイート検証結果（`PYTHONIOENCODING=cp932`、`PYTHONUTF8` 未設定）

- **合計**: **16 / 16 スイート PASS（59 / 59 チェック PASS）**
- **新規 Suite #16** (`tests/test_taxonomy_recall_and_murmur_observer.py`): **6 / 6 PASS**
  - Check 1: 6 ジャンル決定論分類（`0.061 ms/file`）＆ OS ユーザー名 `project_tag` 除外
  - Check 2: `max_files_per_shard=5` ローカル＋SSH マイクロシャード回転・再索引安定・100 GB 凍結 `0 B`・統一忘却
  - Check 3: 無空白日本語 CJK バイグラム想起・FTS5 演算子インジェクション耐性・オフライン `/v1/chat` 根拠合成
  - Check 4: `murmur_observer` 無音ロック・進捗＆マルチ PC GPU 遷移つぶやき・プライバシー遮断・PII 0 件
  - Check 5: ボタン確認（`confirm`）＆自然チャット訂正（`route="murmur_feedback"`）→ `workflow.confirmed_activities` 蒸留
  - Check 6: Native GUI ヘッドレス検証（クローズ `30.28 ms`、RAM `39.9 MB`）・日英キー一致・HTML/BAT 予算・公開エクスポート違反 `0` 件
