# reverie-core v0.12.0 設計仕様書 — Horizon 1 第 3 弾：朝の作戦会議＆再開ブリーフィング（`MorningBriefingEngine`）・明示トリガー限定クリップボード補助（`ClipboardAssist`）・画面質問 v2 エラー診断直結

- **対象バージョン**: `reverie-core v0.12.0`（Phase 12 / Horizon 1 第 3 マイルストーン）
- **前提ベースライン**: `v0.11.0`（ローカル `commit 89856f3` / 公開リリース `v0.11.0` `commit 92ef661`）
- **上位参照規約**: `GEMINI.md` §1〜§4、`docs/00_MASTER_ARCHITECTURE.md`、`docs/01_V010_HORIZON1_ASSISTANT_INTELLIGENCE_SPEC.md`、`docs/02_V011_STUCK_ASSIST_AND_WORKING_MEMORY_SPEC.md`

---

## 1. 目的と解決する日常 UX ギャップ

`v0.10.0`〜`v0.11.0` により、`reverie-core` は「根拠付き Web/URL・実コード横断リサーチ」「秘書の約束・リマインド帳」「`embodied_state` 行動意図ステートバス」「`< 25 ms` エラー 3 点突合＆解決策自己学習」「5 スロット構造化ワーキングメモリ」を獲得した。

この強力な頭脳を、毎日の PC 作業のなかで**「チャット欄を開いて手入力しなくても、自然な流れで手元に寄り添ってくれる秘書」**へ昇華させるため、`v0.12.0` では以下の 3 つの入り口ギャップを解消する。

1. **過去集計（ふりかえり）はあるが「朝・再開時の作戦会議（未来の段取り）」がない**:
   - `DailyDigestEngine` は過去 24 時間の集計には優れるが、朝一番に PC へ座った時や長時間離席から戻った時に、昨日の続き・持ち越しタスク（`morning_digest` トリガー含む）・未解決エラーを束ねて「おはよう！今日はまずどれから進める？」と段取りを整え、その日の目標をピン留めする機構がない。
2. **コピーしたエラー・URL・英文をワンタッチで渡せない**:
   - ユーザーが相棒の助けを借りたい瞬間の大半は `Ctrl+C` の直後に発生する。バックグラウンド常時監視ゼロ（`0` raw clipboard polling）のプライバシー大原則を 100% 厳守したまま、**ユーザーの明示トリガー（`Alt+Shift+C` ホットキー／GUI・HUD ボタン／「コピーしたやつ見て」発話）の瞬間だけ `PrivacyFilter` と秘密鍵遮断ガード越しに読み取って自動トリアージする仕組み** を導入する。
3. **画面質問（`ScreenQueryBridge` / `Alt+Shift+Q`）が初期の字幕翻訳特化のまま孤立している**:
   - Phase 1 実装の `sensory/screen_query_bridge.py` が発話者セリフ翻訳中心の意図判定にとどまっており、「今の画面のエラー見て」「表示中のダイアログどう直す？」で得た画面 OCR テキストが `v0.11.0` の `StuckDiagnosisEngine` や `WorkingMemoryScratchpad` に接続されていない。

---

## 2. アーキテクチャ不変条件とリソース・プライバシー境界

| 項目 | 契約上限 / 不変条件 | `v0.12.0` での担保設計 |
| :--- | :--- | :--- |
| **追加パッケージ依存** | **ゼロ**（Python `stdlib` + `psutil` のみ） | Win32 クリップボード読取は `ctypes`（`user32` / `kernel32` `CF_UNICODETEXT`）のみで実装 |
| **背景クリップボード盗み見** | **物理ゼロ（`0` polling / `0` hook）** | `AddClipboardFormatListener` や周期ポーリングは一切実装せず、明示操作時の単発読取のみ。単体パスワード／秘密鍵は記憶・ログへ `0 bytes` 保存で即時破棄 |
| **`ReverieDaemon` RAM** | **`< 60 MB`**（`v0.11.0` 実測 `37.85 MB`） | 単発テキスト上限 `32 KB`・リング保持なしで常駐メモリ増加 `< 1 MB` |
| **`Win32MascotOverlay` RAM** | **`< 35 MB`**（`v0.11.0` 実測 `21.39 MB`） | 既存の吹き出し・50 Hz リップシンク・`embodied_state` ミニピルをそのまま利用（追加 GDI リソース `0`） |
| **トレイメニュー後方互換** | `MENU_COMMANDS` 既存 10 項目契約維持 | `Alt+Shift+C` は `DEFAULT_HOTKEYS["clipboard_assist"]`（`id: 106`）に追加し、`MENU_COMMANDS` の 10 項目配列不変条件を保護 |
| **単一 UI ファイルサイズ上限** | `ui_avatar.html < 68 KB` (`66.7 KB`) / `ui_hud.html < 62 KB` (`54.9 KB`) / `vrm_webgl_lite.js <= 36 KB` (`36,598 B`) | `vrm_webgl_lite.js` と `ui_avatar.html` は機能追加 **`+0 B`**。残り約 `8.6 KB` ある `ui_hud.html` に `2.5 KB` 以内で作戦会議＆クリップボードボタンを統合 |
| **`:18080` NPU 注入バジェット** | 合計 **`<= 1,600 文字`** 厳守 | 今日のフォーカス目標（`focus_goal`）も `Working Context (<= 260 文字)` 枠内に収め、4 ブロック合計 `<= 1,600 文字` を維持 |
| **C ドライブ `100.0 GB` 床保護** | `STORAGE_FLOOR_FREEZE` 時は背景書込 **`0 bytes`** | `daily_focus_plans` 記録も `< 100.0 GB` 凍結時はインメモリ保持のみに退避 |

---

## 3. Pillar 1: 朝の作戦会議 ＆ 作業再開ブリーフィング（`agency/morning_briefing.py`）

### 3.1 SQLite 非破壊スキーマ（`EpisodesDB.daily_focus_plans`）

`src/reverie/memory/episodes_db.py` に日次フォーカス目標とブリーフィング実施記録を保持する軽量テーブルを追加する。

```sql
CREATE TABLE IF NOT EXISTS daily_focus_plans (
    plan_date    TEXT PRIMARY KEY,               -- ローカル日付 'YYYY-MM-DD'
    focus_goal   TEXT NOT NULL DEFAULT '',       -- 今日決めた最優先目標（スクラブ済）
    project_tag  TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'active', -- 'active' | 'achieved' | 'carried_over'
    briefed_at   REAL NOT NULL DEFAULT 0.0,      -- 当日初回作戦会議を実施した epoch sec
    last_kind    TEXT NOT NULL DEFAULT 'morning',-- 'morning' | 'resume' | 'manual'
    updated_at   REAL NOT NULL
);
```

### 3.2 `< 15 ms` 作戦会議パッケージ構築（`MorningBriefingEngine.build_briefing`）

LLM オフライン時でもそのまま温かい秘書の言葉として発話・表示でき、オンライン時は `:18080` NPU で自然な会話調に整えられる構造化ブリーフィングを `< 15 ms` で組み立てる。

1. **`pending_commitments`（今日の約束・持ち越しタスク）**:
   - `CommitmentLedger` から `status == "open"` のタスクを取得し、とくに `trigger_mode == "morning_digest"` または期限が当日／期限超過の項目を最優先で抽出（上位 5 件）。
2. **`last_session_continuity`（前回のしおり・やりかけ文脈）**:
   - 直近セッションで触っていた主要 `project_tag`（`episodes` / `activity_murmur_log`）、`WorkingMemory` に残っている未解決 `last_error_context` や `last_finding`、および前回以降に裏で成長した自己学習シャード件数を 1〜2 行で要約。
3. **`today_focus_plan`（今日のフォーカス目標）**:
   - 当日すでに目標が登録されていればその進捗確認、未登録であれば **「今日はまず何から進める？」**（EN: *"What would you like to focus on first today?"*）という問いかけを添える。
4. **1 ターン目標ピン留め連携 & 夕方 `DailyDigest` 接続**:
   - ユーザーが「今日の目標は〇〇」「今日はまず〇〇から進める」「today's focus is ...」（または作戦会議直後の返答で「〇〇からやるよ」）と答えると、`daily_focus_plans.focus_goal` に保存すると同時に `WorkingMemory.set_focus_topic(...)` へピン留めする。
   - `DailyDigestEngine.build_daily_digest()` にも `daily_focus_plan` を統合し、1 日の終わりのふりかえりで「朝決めた『…』も進んだね！」と達成感を共有できるようにする。

### 3.3 邪魔をしない自動声かけ条件（`maybe_emit_auto_briefing`）

- `PolicyConfig.auto_morning_briefing: bool = True`（既定有効、設定からいつでも ON/OFF 可能）。
- **朝初回トリガー（`kind="morning"`）**: ローカル時刻 `05:00〜13:59` の間にユーザーがアイドル状態から操作を開始（`idle_sec < 15s`）し、当日 `daily_focus_plans.briefed_at == 0` の場合に **1 日 1 回だけ** 発火。
- **長時間離席復帰トリガー（`kind="resume"`）**: `3.0 時間` 以上の無操作（`idle_sec >= 10800` → `< 15s` への復帰遷移）かつ前回ブリーフィングから `4 時間` 以上経過しており、未完了タスクまたは未解決エラーがある場合に控えめに発火。
- **距離感ガード**: `IMMERSIVE_LOCK`（3D ゲーム中）・`PRIVACY_SHIELD`・`strict_silence`・`silent_observer_rom` では自動発火 **`0`**。`murmur_observer` では **音声 `0`** の 1 行テキストつぶやきのみ、`companion_chat` / `adaptive_learned` では `embodied_state="eureka" -> "speaking"` と 2.5D 吹き出し＋50 Hz リップシンクで案内する。

---

## 4. Pillar 2: 明示トリガー限定・安全クリップボード連携（`senses/clipboard_assist.py` & `Alt+Shift+C`）

### 4.1 ゼロ常時監視＆3 重プライバシー防衛ゲート（`SafeClipboardReader`）

1. **オンデマンド単発読取のみ**:
   - Win32 `user32.OpenClipboard(None)` → `IsClipboardFormatAvailable(CF_UNICODETEXT=13)` → `GetClipboardData(13)` → `kernel32.GlobalLock` → `ctypes.wstring_at`（最大 `8,000 文字` 切り詰め）→ `finally` で `GlobalUnlock` ＆ `CloseClipboard` を確実に実行し、ハンドルリーク `0` を保証する。
   - テストおよび非 Windows 環境向けに `clipboard_fn: Callable[[], str] | None` のモック注入をサポートする。
2. **3 重プライバシー・シークレット遮断**:
   - **Gate 1（ポリシー設定）**: `PolicyConfig.clipboard_assist_enabled == False` 時は読取を行わず案内を返す。
   - **Gate 2（前面ウィンドウ保護）**: `PrivacyFilter.check_probe()` がブロック中（1Password / Bitwarden / KeePass / 認証画面等、一時アンロックなし）の場合はクリップボードを開かず `status="blocked_privacy"` で保護する。
   - **Gate 3（生パスワード・秘密鍵単体検出）**: 読み取ったテキストが `-----BEGIN ... PRIVATE KEY-----`、単一トークンの API キー／Bearer トークン、または空白を含まない高エントロピー秘密文字列単体であると判定された場合、**DB・`chat_turns`・`WorkingMemory` に 1 バイトも記録せずメモリ上で即破棄** し、`status="blocked_secret"`（「パスワードや秘密鍵のような文字列だったため、読み取らず保護しました」）を返す。通常テキスト内の部分的なトークンは `scrub_sensitive_text` で `[REDACTED]` にマスクする。

### 4.2 クリップボード内容の自動トリアージ（`ClipboardAssistEngine`）

明示トリガー（`Alt+Shift+C` ホットキー、`POST /v1/assist/clipboard`、またはチャット「コピーしたやつ調べて／要約して／翻訳して／エラー見て／タスクにして」）に対し、内容とユーザー指示から最適エンジンへ自動ルーティングする。

| 判定カテゴリ | 判定条件 | 接続先エンジンと動作 | `WorkingMemory` 連携 |
| :--- | :--- | :--- | :--- |
| **`error_diagnose`** | スタックトレース・コンパイル／実行エラーが含まれる、または「エラー見て／直して」指示 | `StuckDiagnosisEngine.diagnose()` で `< 25 ms` 3 点突合（過去解決メモ＋該当コード前後行＋17k シャード） | `last_error_context` ＋ `last_finding(origin="stuck_diagnosis")` を更新 |
| **`url_research`** | 公開 `http(s)://` URL（記事・ドキュメント・公開 X ポスト）単体または「URL 調べて」指示 | `ResearchEngine`（SSRF 完全防御＋3 段 X ポスト読解）で本文抽出・要約 | `last_finding(origin="research")` ＋ `recent_entities` を更新 |
| **`commitment_add`** | 「コピーしたやつをタスク／やることリストに入れて」「あとでやるって覚えて」指示 | `CommitmentLedger` へ先頭要約タイトル＋詳細付きでタスク登録 | `recent_entities` を更新 |
| **`text_explain_or_translate`** | コード断片・英語／外国語段落・設計メモ・JSON 等 | `:18080` NPU（オフライン時は決定論的要点・行数／構造サマリー）で要約または日英翻訳 | `last_finding(origin="clipboard_assist")` を更新（「それをノート保存／タスク化」が次ターンで即動作） |

---

## 5. Pillar 3: `ScreenQueryBridge` v2（画面質問 `Alt+Shift+Q` × エラー診断・ワーキングメモリ直結）

### 5.1 後方互換を保った開発・デスクトップ画面意図の拡張

`src/reverie/sensory/screen_query_bridge.py` の既存返却キーとセリフ翻訳テスト（`test_sensory_v05_bridge.py`）を 100% 維持したまま、`parse_screen_query_intent` に `query_mode`（`"dialogue_translate" | "error_diagnose" | "screen_summarize"`）を追加する。
- **新規対応発話例**:
  - エラー診断（`error_diagnose`）: 「今の画面のエラー見て」「画面に出てるエラーどう直す？」「このダイアログの原因教えて」「check the error on my screen」「diagnose this screen」
  - 画面要約・整理（`screen_summarize`）: 「今見ている画面の要点をまとめて」「この画面の内容を教えて」「画面の内容からやること整理して」「summarize my screen」

### 5.2 OCR 抽出テキストからの `StuckDiagnosisEngine` ＆ `WorkingMemory` 自動接続

1. `daemon.py` の `screen_query` ルート（およびトレイ `Alt+Shift+Q` `screen_ask`）において、`:18080/v1/perception/screen` から返却された画面テキスト（`ocr_text` / `detected_text` / `speech_text`）を検査する。
2. `query_mode == "error_diagnose"` または画面テキスト内に明確なエラー署名（`Traceback`, `Error`, `Exception`, `FAILED`, `error CS/TS/C/E\d+` 等）が含まれる場合：
   - 自動的に `StuckDiagnosisEngine` で過去解決メモ（`error_resolutions`）・該当ソース前後行・17k コーパスシャードを突き合わせ、返答に具体的な解決ヒントを付加するとともに `screen_result["stuck_diagnosis"]` を同梱する。
   - `WorkingMemory.set_last_error(...)` および `WorkingMemory.set_last_finding(origin="screen_query", ...)` を自動更新する。
3. エラー以外の画面翻訳・画面要約でも常に `WorkingMemory.set_last_finding(origin="screen_query", ...)`（PII スクラブ済）を更新し、直後の **「それをあとで直すって覚えといて」「今の画面メモをノートに保存して」** が 1 ターンで繋がるようにする。
4. `WorkingMemoryScratchpad` の `VALID_FINDING_ORIGINS` に `"clipboard_assist"` と `"morning_briefing"` を正式追加する。

---

## 6. REST API・ホットキー・UI 仕様とテスト受入基準（Suite #20）

### 6.1 新規・拡張エンドポイント＆ホットキー
- `GET /v1/briefing/morning`：現在の作戦会議パッケージ（持ち越しタスク・前回の続き・今日のフォーカス目標）を `< 15 ms` で取得。
- `POST /v1/briefing/morning`：`{"kind": "morning"|"resume"|"manual", "narrate": true, "play_audio": ...}` で作戦会議を実行・発話。
- `POST /v1/briefing/focus`：`{"focus_goal": "...", "status": "active"|"achieved"}` で今日のフォーカス目標を登録・達成更新。
- `POST /v1/assist/clipboard`：`{"instruction": "...", "mode": "auto"|"diagnose"|"summarize"|"translate"|"todo", "text_override": null, "play_audio": ...}` でオンデマンド安全クリップボード補助を実行。
- グローバルホットキー追加：`DEFAULT_HOTKEYS["clipboard_assist"]` = **`Alt+Shift+C`**（`id: 106, vk: 0x43`、押下時にクリップボード内容を自動トリアージして 2.5D 吹き出し＋TTS／HUD で即答）。

### 6.2 Native Partner GUI（`native_gui.py`）＆ Web HUD（`ui_hud.html` `< 62 KB`）
- **Native Partner GUI（`< 45 MB`・縦あふれ `0`・日英即時切替）**: `今日のふりかえり` の並びにコンパクトな **`作戦会議`（`Briefing`）** ボタンと **`クリップボード補助`（`Clipboard`）** ボタンを追加。
- **Web HUD（`ui_hud.html` 現在 `54.9 KB / 62 KB`、`+2.5 KB` 以内）**: 作戦会議＆今日の目標ピン留めミニ操作とワンクリック `Clipboard Assist` ボタンを追加（外部 URL `0` 件）。`ui_avatar.html` と `vrm_webgl_lite.js` は機能追加 `+0 B`。

### 6.3 テスト受入基準（Suite #20 追加・全 20 スイート `cp932` `100% PASS`）
新規 `tests/test_phase12_morning_briefing_clipboard_and_screen_assist.py`（Suite #20）にて以下をオフライン検証する：
1. **Check 1（`MorningBriefingEngine` & 1 ターン目標ピン留め & `DailyDigest` 連動）**: 持ち越し／`morning_digest` タスク・未解決エラー・学習進捗の `< 15 ms` 統合、朝初回 1 日 1 回発火と `IMMERSIVE_LOCK` / `strict_silence` 割り込み `0`・`murmur_observer` 音声 `0`、「今日は〇〇から進める」での `daily_focus_plans` ＆ `WorkingMemory` ピン留めと `DailyDigest` への反映、`< 100.0 GB` 床凍結時 `0 bytes`。
2. **Check 2（ゼロ常時監視 `ClipboardAssist` & 3 重プライバシー遮断 & 自動トリアージ）**: 背景ポーリングスレッド `0`、`PrivacyFilter` ブロック画面および生秘密鍵／単体トークン時の `0 bytes` 即時遮断、モッククリップボードでの ①トレースバック→`StuckDiagnosisEngine` 3 点突合、②公開 URL→`ResearchEngine` SSRF 防御読解、③タスク登録、④テキスト要約→次ターン「それをノートに保存して」連携、およびトレイ `Alt+Shift+C` ホットキー登録＆既存 10 メニュー不変確認。
3. **Check 3（`ScreenQueryBridge` v2 × エラー診断 × `WorkingMemory` 連携）**: 既存セリフ翻訳の後方互換維持、「今の画面のエラー見て」での画面 OCR からの `StuckDiagnosisEngine` 自動突合（過去解決メモ提示）と、直後の「それをあとで直すって覚えといて」による具体名タスク化。
