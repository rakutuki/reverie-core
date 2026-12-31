# reverie-core v0.11.0 設計仕様書 — Horizon 1 第 2 弾：エラー・ログ詰まり検知からの解決策アシスト（`StuckDiagnosisEngine`）＆ 構造化ワーキングメモリ（`WorkingMemoryScratchpad`）

- **対象バージョン**: `reverie-core v0.11.0`（Phase 11 / Horizon 1 第 2 マイルストーン）
- **前提ベースライン**: `v0.10.0`（ローカル `commit 905ace7` / 公開リリース `v0.10.0`）
- **上位参照規約**: `GEMINI.md` §1〜§4、`docs/00_MASTER_ARCHITECTURE.md` §5.4・§6、`docs/01_V010_HORIZON1_ASSISTANT_INTELLIGENCE_SPEC.md`

---

## 1. 背景と解決する課題

`v0.10.0` により、`reverie-core` は「根拠付き Web/URL・実コード横断リサーチ」「秘書の約束・リマインド帳」「`embodied_state` 行動意図ステートバス」を獲得した。一方で、日々の開発や作業の隣に常駐する実用アシスタントとしてさらに一段賢く成長させるには、現行 `v0.10.0` のコード上にある以下の **2 つの断絶** を解消する必要がある。

### 課題 A：エラー検知が「定型文の通知」で止まり、具体的な解決策や過去の経験に繋がらない
1. **末尾例外行の取りこぼしと対応言語の不足**: 現行 `senses/log_watcher.py` は `Traceback (most recent call last):` 等のマッチ行から **直後 4 行しか切り出さない** ため、8〜20 行続く Python トレースバックの末尾にある肝心の例外型・メッセージ（`KeyError: ...` 等）や最終発生行を取りこぼす。また TypeScript/Node、C++/CMake、Go、シェーダ／スクリプトエラー等の主要パターンが未網羅で、手動 API 登録したログしか監視されない。
2. **根拠突合と再発学習の不在**: 現行 `daemon.py` の `scan_watched_logs_now()` はエラーを見つけても「ログにエラーが出ているみたい。裏ワーカーで洗っておこうか？」という固定文を返すだけで、**該当ソースコードの前後行・17,000+ 件の自己学習シャード・過去に同じエラーを直した解決メモ** を即座に突き合わせていない。さらに `murmur_observer`（無音実況モード）時は早期 `return` で完全に黙り込んでしまい、せっかく検知した詰まりをテキストでそっと助けることもできない。

### 課題 B：機能ルート間で「今話している対象（それ・さっきの）」が共有されない
1. **ルート横断の文脈断絶（Cross-Route Amnesia）**: 現行 `handle_chat` の `Layer C`（`chat_turns` 450 文字履歴）は通常雑談の文字列しか渡しておらず、`BuildLogWatcher` のエラー検知、`DualBrain` の非同期調査完了コールバック、`ScreenQuery` の画面読み取り結果、`ResearchEngine` の調査結果が単一の「作業机（ワーキングメモリ）」に載っていない。
2. **指示語連携の失敗**: エラー通知や裏調査完了の直後にユーザーが **「それ詳しく教えて」「それをあとで直すってタスクに入れといて」「今の解決策をノートに保存して」** と言った際、`CommitmentLedger` に「それをあとで直す」と文字通り登録されたり、`is_save_last_research_intent` が `ResearchEngine` 以外の結果を拾えず空振りしたりする。また「今日は標準ライブラリ縛りで答えて」「結論から 3 行で」といった会話中の短期前提条件もターンを跨ぐと薄れやすい。

`v0.11.0` では、コア不変条件（**`stdlib + psutil` のみ・デーモン `< 60 MB`・2.5D オーバーレイ `< 35 MB`・NPU 注入総量 `<= 1,600 文字`・C ドライブ `100.0 GB` 床保護**）を完全維持したまま、**① エラー・ログ詰まり検知からの解決策アシスト（`StuckDiagnosisEngine`）** と **② ルート横断の構造化ワーキングメモリ（`WorkingMemoryScratchpad`）** を統合設計する。

---

## 2. アーキテクチャ不変条件とリソース・文字数予算

| 項目 | 契約上限 / 不変条件 | `v0.11.0` での担保設計 |
| :--- | :--- | :--- |
| **追加パッケージ依存** | **ゼロ**（Python `stdlib` + `psutil` のみ） | スタックトレース解析・指紋化・コード前後抽出・SQLite 解決履歴すべて標準ライブラリのみで実装 |
| **`ReverieDaemon` RAM** | **`< 60 MB`**（`v0.10.0` 実測 `40.56 MB`） | ワーキングメモリは上限付き構造化スロット（合計 `<= 32 KB`）、エラー履歴リングは最大 24 件に制限 |
| **`Win32MascotOverlay` RAM** | **`< 35 MB`**（`v0.10.0` 実測 `21.38 MB`） | 既存の吹き出し＆ `embodied_state` ミニ状態ピル（`searching -> thinking -> eureka`）を再利用し追加ビットマップ `0` |
| **UI 単一ファイルサイズ上限** | `ui_avatar.html < 68 KB` (`66.7 KB`) / `ui_hud.html < 62 KB` (`51.3 KB`) / `vrm_webgl_lite.js <= 36 KB` (`36,598 B`) | `vrm_webgl_lite.js` と `ui_avatar.html` はバージョン表記更新のみ（機能肥大 `0 B`）。約 `12 KB` 余裕のある `ui_hud.html` と `native_gui.py` に詰まり診断＆文脈スロット UI をコンパクトに配置 |
| **`:18080` NPU 注入バジェット** | 合計 **`<= 1,600 文字`**（TTFT `< 450 ms` 維持） | `Layer A (<= 820)` + `Layer B (<= 260)` + `WorkingMemory (<= 260)` + `Layer C (<= 260)` の動的配分で **上限 `1,600 文字` を絶対超過しない** |
| **C ドライブ `100.0 GB` 床保護** | `STORAGE_FLOOR_FREEZE` 時は背景書込 **`0 bytes`** | 解決策メモ自動学習やワーキングメモリ DB スナップショットも `< 100.0 GB` 時はメモリ内のみに留めディスク書込 `0 bytes` |

---

## 3. Pillar 1: エラー・ログ詰まり検知からの解決策アシスト（`senses/log_watcher.py` v2 + `agency/stuck_assist.py`）

### 3.1 `BuildLogWatcher` v2：末尾例外抽出・多言語対応・安全なログ自動発見

`src/reverie/senses/log_watcher.py` を後方互換を保って拡張する。

1. **多言語・主要ツールチェーンのエラーパターン拡充**:
   - 既存の `python_traceback`, `csharp_error`, `rust_error`, `build_failed`, `failed` に加え、以下を標準サポートする：
     - `python_exception_line`: `^(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)|SyntaxError|IndentationError|AssertionError):`
     - `ts_js_error`: `error TS\d+:|(?:TypeError|ReferenceError|SyntaxError|RangeError):|ERR_MODULE_NOT_FOUND`
     - `cpp_cmake_error`: `\berror C\d+:|\bfatal error:|\bCMake Error\b|undefined reference to`
     - `go_panic`: `^panic:|\bcompiler error:`
     - `engine_script_error`: `\bSCRIPT ERROR:|\bPARSE ERROR:|\bShader error\b|\bCL_BUILD_PROGRAM_FAILURE\b`
2. **トレースバック完全捕捉（Head + Tail Frame Extraction）**:
   - `Traceback (most recent call last):` 等のマルチラインスタック開始を検出した場合、単なる先頭 5 行ではなく最大 `40` 行先まで走査して **① ワークスペース内の発生ファイル・行番号フレーム（`File "...", line N, in func` または `path(line,col): error`）** と **② 最終例外メッセージ行** の両方を確実に抽出し、コンパクトな構造化レコードにまとめる。
3. **正規化エラー指紋（`error_fingerprint`）と反復カウント**:
   - タイムスタンプ・メモリアドレス（`0x[0-9a-fA-F]+`）・一時パス番号を正規化したうえで `sha1` 先頭 12 文字の `error_fingerprint` を算出する。
   - 同一指紋の連続発生回数をカウントし、**「単発の軽微なミス」と「同じエラーで 2 回以上連続失敗している詰まり状態（`is_repeated_stuck: True`）」** を区別できるようにする。
4. **Path Jail 厳守のアクティブプロジェクト・ログ自動発見（オプトイン `auto_discover_project_logs`）**:
   - `PolicyConfig.auto_discover_project_logs: bool = True` 時、`workspace_roots` 直下の安全な既知ログ配置先（例: `logs/*.log`, `build/*.log`, `test_output.log`, `pytest.log` 等、深さ `<= 2`、`.env` や秘密名・隠しフォルダは既存の `validate_log_path` で 100% 遮断）から直近更新された `.log` / `.txt` を最大 `8` 件まで自動登録（`start_at_end=True` で過去ログの誤爆を防止）できるようにする。

### 3.2 `StuckDiagnosisEngine`（`src/reverie/agency/stuck_assist.py`）の `< 25 ms` 即時根拠突合

エラーイベント（またはユーザーからの「今のエラーどう直せばいい？」「なんで失敗した？」という質問）に対し、LLM を呼ぶ前に **`< 25 ms` のローカル決定論的突合** で以下の 3 種の解決根拠を束ねる。

```text
Detected Error (fingerprint, error_kind, exception_msg, rel_file, line_no)
   ├─ [1. Past Resolution Memory] EpisodesDB.error_resolutions から同一/類似指紋の「過去自分が直した解決策」を照会 (< 2 ms)
   ├─ [2. Pinpoint Source Context] workspace_roots 内の該当 rel_file:line_no 前後 ±10 行を読み取り専用・秘密除外で抽出 (< 5 ms)
   └─ [3. 17k Corpus Recall] CorpusRecallRouter に (exception_msg + symbol + rel_file) を投げて関連設計書・過去ログシャードを抽出 (< 15 ms)
          ↓
   StuckDiagnosisReport (ゼロ PII・出典 [E1]..[En] 付き診断カード + 1〜2 文の具体的対処ヒント)
```

1. **過去の解決経験テーブル（`EpisodesDB.error_resolutions`）と自己成長ループ**:
   - `EpisodesDB` に非破壊マイグレーションで `error_resolutions` テーブルを追加する：
     ```sql
     CREATE TABLE IF NOT EXISTS error_resolutions (
         fingerprint     TEXT PRIMARY KEY,
         error_kind      TEXT NOT NULL,
         error_summary   TEXT NOT NULL,
         file_hint       TEXT NOT NULL DEFAULT '',
         resolution_note TEXT NOT NULL,
         project_tag     TEXT NOT NULL DEFAULT '',
         hit_count       INTEGER NOT NULL DEFAULT 1,
         created_at      REAL NOT NULL,
         updated_at      REAL NOT NULL
     );
     CREATE INDEX IF NOT EXISTS idx_error_resolutions_kind_updated
         ON error_resolutions(error_kind, updated_at DESC);
     ```
   - **解決策の学習経路**:
     - チャットで「直った！原因は〇〇だった」「さっきのエラー、〇〇したら解決したよ」と報告されたとき、または GUI／HUD の **`[解決策として記憶]`** ボタンを押したとき、直近 `last_error_context` の `fingerprint` と紐付けて `error_resolutions` に保存する（`scrub_sensitive_text` ＋ OS ユーザー名除去済、`STORAGE_FLOOR_FREEZE` 時はスキップ）。
     - 次回以降、同じ指紋（または同一 `error_kind + exception_msg`）のエラーが発生した瞬間、**「前にも『…』で同じエラーが出たね！あの時は『…』で解決したよ」** と自分だけの経験に基づいた助言を即答できる。

### 3.3 `presence_mode` 別の邪魔しないアシスト挙動

| `presence_mode` / 状態 | エラー・詰まり検知時の振る舞い |
| :--- | :--- |
| `strict_silence` / `silent_observer_rom` | 音声・吹き出し割り込み **`0`**（バックグラウンドで `WorkingMemory.last_error_context` のみ静かに更新し、質問された時だけ即答） |
| `IMMERSIVE_LOCK`（3D ゲーム中） | 割り込み **`0`**（ゲーム終了後の `MICRO_PAUSE` まで保留、または質問時のみ応答） |
| `murmur_observer`（無音実況モード） | **音声 `0` 厳守** のまま、同一指紋クールダウン（`300 秒`）付きで **1 行テキストのみの助け舟つぶやき**（例: `💡 build.log で KeyError (dual_brain.py:142) を検知 — 過去の類似解決メモ 1 件あり`）を配信 |
| `companion_chat` / `adaptive_learned` | `embodied_state` を `searching -> eureka` へ遷移させ、重複クールダウン（同一指紋 `300 秒`）を守って原因箇所と過去解決ヒントを添えたコンパクトなアシスト提案を配信（ワンクリックで深掘り裏調査・タスク追加も可能） |

---

## 4. Pillar 2: ルート横断の構造化ワーキングメモリ（`src/reverie/memory/working_memory.py`）

### 4.1 5 スロット構造化スクラッチパッド設計

新規モジュール `src/reverie/memory/working_memory.py`（純標準ライブラリのみ）を作成し、全ルート（通常チャット・横断リサーチ・DualBrain 裏ジョブ・詰まり診断・画面質問・秘書タスク帳・日次ダイジェスト）が共通で読み書きする「作業机」を提供する。

| スロット名 | 保持内容（すべて PII / OS パススクラブ済） | 既定 TTL | 主な書き込み元 |
| :--- | :--- | :---: | :--- |
| `focus_topic` | 現在の話題タイトル、`active_project`、直近検索キーワード群 | `45 分`（発話毎延長） | `/v1/chat`, `CorpusRecallRouter` |
| `last_error_context` | `{fingerprint, error_kind, summary, file_hint, line_no, candidate_fix, repeat_count, ts}` | `60 分` | `BuildLogWatcher` v2, `StuckDiagnosisEngine` |
| `last_finding` | `{origin: "research"\|"dual_brain"\|"stuck_diagnosis"\|"screen_query"\|"daily_digest", title, summary, sources, ts}` | `60 分` | `ResearchEngine`, `DualBrainCoordinator`, `StuckDiagnosisEngine`, `ScreenQueryBridge`, `DailyDigestEngine` |
| `recent_entities` | 直近触れたファイル名（相対名）・URL・タスク ID（`commitment_id`）・シャード ID・シンボル名の順序付き上限デック（最大 `12` 件） | `45 分` | 全ルート共通 |
| `session_constraints` | ユーザーが会話中に指定した短期ルール（例: 「標準ライブラリのみで」「3 行以内で」「英語で」等、最大 `4` 件） | `90 分`（明示解除可） | `/v1/chat` 短期制約パーサ |

- **軽量永続化（再起動耐性）**: `EpisodesDB` の軽量 KV テーブル `working_memory_state(slot_key TEXT PRIMARY KEY, payload_json TEXT, expires_at REAL, updated_at REAL)` に非同期スナップショットを保持し、デーモン再起動直後でも TTL 内の作業文脈を自動復元する（`STORAGE_FLOOR_FREEZE` 時はインメモリ動作のみ）。
- **ワンクリック／一言リセット**: `POST /v1/memory/working_context/clear` またはチャット（「会話の文脈をリセットして」「今の話題はクリアして」「reset working context」）で全スロットまたは指定スロットを即座にクリアできる。

### 4.2 決定論的指示語・ルート横断ハンドオフ解決（`resolve_working_reference`）

`handle_chat` の各専門ルート判定の**手前**で `WorkingMemoryScratchpad` を参照し、以下のルート横断連携を `< 1 ms` で成立させる。

1. **「それをタスク／リマインドにして」連携（`WorkingMemory` → `CommitmentLedger`）**:
   - 「それをあとで直すって覚えといて」「このエラー確認を明日の朝リマインドして」「さっきの調査の続きを 30 分後に声かけて」のように目的語が指示語（`それ / これ / さっきの / 今のエラー / that / this issue`）の場合、`last_error_context` または `last_finding` の具体的タイトル（例: `build.log の KeyError (dual_brain.py:142) 修正`）でタスク名を自動補完して `CommitmentLedger` に登録する。
2. **「さっきの結果をノートに保存して」全ルート統一連携（`WorkingMemory` → `ApprovedActionRunner`）**:
   - `ResearchEngine` だけでなく、**`DualBrain` の裏調査完了レポート**、**`StuckDiagnosisEngine` のエラー診断レポート**、**`DailyDigest` のふりかえり結果** のどれが直前に出ていても、`last_finding` スロットから一様に `save_research_note` 承認提案を生成できるようにする。
3. **「今のエラー詳しく」「どう直せばいい？」即時診断ルート（`WorkingMemory` → `StuckDiagnosisEngine`）**:
   - 「今のエラーの原因教えて」「さっきのビルド失敗どう直す？」「エラーログ見せて」「how do I fix that error?」で `StuckDiagnosisEngine.diagnose()` を呼び出し、該当コード行＋過去解決策＋17k コーパス根拠を束ねて即答する（深い横断調査が必要な場合はそのまま `DualBrain` の `log_analysis` ジョブへ `last_error_context` ごと引き継ぐ）。
4. **短期セッション制約（`session_constraints`）の継続適用**:
   - 「ここからは結論だけ短く答えて」「今は標準ライブラリ縛りで考えて」等のメタ指示を検出して `session_constraints` に保持し、「普通の長さに戻して」「制約解除」と言われるか TTL が切れるまで LLM システムプロンプト先頭へ自動付与する。

### 4.3 `1,600 文字` NPU プロンプト予算の厳格維持（4 ブロック動的配分）

`:18080`（1.7B NPU）の高速応答（TTFT `< 450 ms`）を絶対に損なわないよう、既存の `total_mem_budget = 1600` 文字上限を維持したまま以下の優先配分に再構成する。

1. **`Working Context Block`（`<= 260 文字`）**: `focus_topic`、`session_constraints`、および関連がある場合のみ `last_error_context` / `last_finding` の 1〜2 行要約。
2. **`Layer C: Multi-Turn Sliding Window`（`<= 260〜360 文字`）**: 直近往復メッセージ。
3. **`Layer B: Multi-PC Activity & Commitments Snapshot`（`<= 260 文字`）**: 直近マルチ PC 行動＋未完了約束サマリー。
4. **`Layer A: Pinpoint 17k Corpus Recall`（残り枠 `<= 820〜950 文字`、空き枠があれば自動拡張）**: `WorkingMemory.focus_topic` と `recent_entities` もクエリ補完に利用して想起精度を向上。
   - **ハードキャップ不変条件**: `len(Working) + len(LayerA) + len(LayerB) + len(LayerC) <= 1600` を常に保証する。

---

## 5. REST API・SSE・UI 拡張仕様

### 5.1 新規・拡張ループバック API（すべて `_enforce_loopback()` 保護）

- `GET /v1/diagnostics/stuck`：現在保持中の最新エラー診断（`last_error_context`、監視中ログ一覧、一致した過去解決策・該当コードスニペット概要）を返す（ゼロ PII・生 OS パス露出 `0`）。
- `POST /v1/diagnostics/stuck/diagnose`：`{"snippet": "...", "log_name": "..."}` または最新の監視ログエラーに対してオンデマンド診断を実行する。
- `POST /v1/diagnostics/resolutions`：`{"fingerprint": "...", "resolution_note": "..."}` で解決策メモを `error_resolutions` に学習登録する（一覧は `GET /v1/diagnostics/resolutions`）。
- `GET /v1/memory/working_context`：現在の 5 スロット構造化ワーキングメモリのサニタイズ済み状態を返す。
- `POST /v1/memory/working_context/clear`：`{"slot": "all" | "session_constraints" | "last_error_context" | ...}` で作業文脈をリセットする。
- SSE イベント追加：`stuck_diagnosis_ready`（エラー指紋・要約・過去解決ヒット有無・推奨アクションを通知し、`embodied_state` と連動）。

### 5.2 Native Partner GUI（`native_gui.py`）＆ Web HUD（`ui_hud.html` `< 62 KB`）

1. **Native Partner GUI（`< 45 MB`・縦あふれ `0`・日英即時切替 `< 50 ms`）**:
   - クイック対話／ステータス周辺にコンパクトな **`現在の文脈 / エラー診断` 1 行インジケータ** と **`文脈リセット`（`Reset Context`）ボタン**、エラー検知時のワンクリック **`[診断・解決策]` / `[Diagnose]`** ボタンを追加する。
2. **Web HUD（`ui_hud.html` 現在 `51.3 KB / 62 KB`、残り約 `12 KB` 枠内で `~2.5 KB` 以内追加）**:
   - 現在のワーキングメモリスロット（話題・短期制約・直近エラー有無）を確認・ワンクリッククリアできる軽量ピルと、エラー検知時に `[診断]` / `[タスクに追加]` / `[解決済メモ]` を実行できるミニカードを追加する（外部 URL `0` 件厳守）。
   - `vrm_webgl_lite.js`（`36,598 / 36,864 B`）および `ui_avatar.html`（`66,658 / 69,632 B`）は既存の `embodied_state`（`searching / thinking / eureka`）をそのまま駆動するためコード追加を行わず、サイズ予算を安全に保護する。

---

## 6. テスト・受入基準（Suite #19 追加・全 19 スイート PASS）

新規テストスイート `tests/test_phase11_stuck_assist_and_working_memory.py`（Suite #19）を追加し、以下をすべてオフライン・`port=0`・`play_audio=False` で検証する。

1. **`BuildLogWatcher` v2 & `StuckDiagnosisEngine` 検証**:
   - 15 行超の Python トレースバックおよび TypeScript / Rust / C++ エラーログから、先頭フレーム（`file:line`）と末尾例外メッセージ・正規化 `error_fingerprint`・連続発生回数が正確に抽出されること。
   - 該当ソースファイル前後行（秘密ファイル除外保証）＋ `17k` コーパスシャード ＋ `error_resolutions` 過去解決メモが `< 25 ms` でゼロ PII 統合されること。
   - 「直った！〇〇が原因だった」または API 登録で `error_resolutions` に解決策が記憶され、同一指紋の再発時に過去の解決策が最優先提示されること。
   - `murmur_observer` での音声 `0`・テキスト 1 行助け舟、`IMMERSIVE_LOCK` / `strict_silence` での割り込み `0`、同一指紋クールダウン抑制、C ドライブ `< 100.0 GB` 凍結時の `0 bytes` 保護がすべて機能すること。
2. **`WorkingMemoryScratchpad` & ルート横断ハンドオフ検証**:
   - エラー検知直後の「それをあとで直すってタスクに入れといて」で具体的なエラー名付きタスクが `CommitmentLedger` に登録されること。
   - `DualBrain` 裏ジョブ完了後および `StuckDiagnosis` 完了後の「さっきの結果をノートに保存して」で `save_research_note` 提案が正しく生成されること。
   - 短期制約（「3 行以内で答えて」等）の保持・プロンプト注入・リセット、および 4 ブロック合計注入文字数 `<= 1,600 文字` ハードキャップ不変条件が守られること。
3. **既存 18 スイート ＋ 新規 Suite #19 の全 19 スイートが `PYTHONIOENCODING=cp932` で `100% PASS`**（`test_oss_release_readiness.py` 公開エクスポート違反 `0` 件を含む）すること。
