# reverie-core v0.10.0 設計仕様書 — Horizon 1: アシスタント知能育成（根拠付き横断リサーチ・秘書の約束／リマインド帳・`embodied_state` 行動意図ステートバス）

- **対象バージョン**: `reverie-core v0.10.0`（Phase 10 / Horizon 1 第 1 マイルストーン）
- **前提ベースライン**: `v0.9.1`（`commit 85e104c`）および二段階ロードマップ改定設計書（`commit c9af60a`）
- **上位参照規約**: `GEMINI.md` §1〜§3、`docs/00_MASTER_ARCHITECTURE.md` §5.4・§6

---

## 1. 目的と設計ゴール

`v0.9.1` までの `reverie-core` は、ROM/SSH 読み取り専用自己学習（17,000+ シャード）、マルチ PC 行動観測、日次ダイジェスト（`< 15 ms`）、50 Hz リップシンク連動の 2.5D 透過マスコット（Private RAM `~21 MB`）、およびゼロ CDN WebGL2 VRM 1.0 ランタイムを確立した。

しかし第 1 目標である **「2D（2.5D）＋ 実用アシスタント知能の育成」** の観点では、現行 `v0.9.1` には以下の 3 つの構造的ギャップが存在する。

1. **調査が「空手推論」にとどまる**: `DualBrainCoordinator`（`agency/dual_brain.py`）のワークスペース走査が `.md` ファイル（最大 80 件）に限定され、外部 Web 検索や URL 記事読解を持たず、Deep Cortex 上位推論へも取得根拠（Evidence）を注入していない。
2. **「未来の約束・タスク」を預かれない**: 過去のエピソードや習慣は記憶できるが、「あとで PR を確認する」「17 時に声をかけて」「明日の朝リマインドして」といった秘書本来のタスク・リマインド管理機構が存在しない。
3. **思考・検索の気配が身体から見えない**: 裏で記憶検索や推論が動いていてもアバターの視覚状態が待機と区別されず、「今ちゃんと調べてくれている」という生きている実感が伝わりにくい。

`v0.10.0` では、コア不変条件（**`stdlib + psutil` のみ・デーモン Private RAM `< 60 MB`・2.5D オーバーレイ `< 35 MB`・C ドライブ空き容量 `100.0 GB` ハードフロア保護**）を 1 ミリも崩さず、以下の **3 本柱** を統合実装する。

1. **Pillar 1（根拠付き横断リサーチ知能）**: SSRF 防御付き URL／公開ポスト／ドキュメント読解 ＋ オプトイン軽量 Web 検索 ＋ ローカル実コード／ログ／17k 学習シャードを束ねて回答する `ResearchEngine` と `DualBrainCoordinator` 統合。
2. **Pillar 2（秘書の約束・タスク＆先回りリマインド帳）**: 自然言語と GUI／HUD からタスク・期限・リマインドを預かり、`FocusFSM`（`MICRO_PAUSE` 等）と `DailyDigest` に連動して邪魔せずフォローする `CommitmentLedger`。
3. **Pillar 3（`embodied_state` 行動意図ステートバス実配線）**: `docs/00_MASTER_ARCHITECTURE.md` §5.4 で定義した 8 標準ステートを `:18090` SSE でリアルタイム配信し、現行 2.5D 透過オーバーレイ・Web Avatar Stage・Web HUD・Native GUI を即時連動させつつ、将来の Horizon 2（3D 透過オーバーレイ）への無改変ブリッジを完成させる。

---

## 2. アーキテクチャ不変条件とリソース予算（厳守境界）

| 項目 | 契約上限 / 不変条件 | `v0.10.0` 設計上の担保策 |
| :--- | :--- | :--- |
| **追加パッケージ依存** | **ゼロ**（Python `stdlib` + `psutil` のみ） | HTTP 取得は `urllib.request`、HTML 抽出は `html.parser`、DB は `sqlite3` WAL + FTS5 で完結 |
| **`ReverieDaemon` RAM** | **`< 60 MB`**（現行実測 `~41 MB`） | 調査キャッシュは上限付きリングバッファ（最大 16 件・各 `<= 8 KB`）で保持し肥大化ゼロ |
| **`Win32MascotOverlay` RAM** | **`< 35 MB`**（現行実測 `~21 MB`、非表示時 `0 MB`） | 既存の GDI+ DIB フレーム描画パイプライン上に軽量状態ピルと視線オフセットのみ追加（`ΔGDI == 0 / ΔUSER == 0`） |
| **`NativePartnerGUI` RAM** | **`< 45 MB`**（クローズ後 `0 MB`、`< 100 ms`） | 既存カード内にコンパクトな秘書タスク枠と状態表示を統合し、JA/EN 切替 `< 50 ms` を維持 |
| **単一 UI ファイル上限** | `ui_avatar.html < 68 KB`、`ui_hud.html < 62 KB`、`vrm_webgl_lite.js <= 36 KB` | `vrm_webgl_lite.js`（現在 `36,596 B`）には機能追加せずバージョン文字列のみ更新。3D 側の `embodied_state` 連動は余裕のある `ui_avatar.html`（現在 `65.3 KB`）側ブリッジで駆動 |
| **記憶想起＋タスク照会速度** | 20,000+ シャード時でもローカル照会 **`< 15 ms`** | `secretary_commitments(status, remind_at, created_at)` 複合インデックスにより `< 1 ms` 照会 |
| **C ドライブ `100.0 GB` 床保護** | `STORAGE_FLOOR_FREEZE` 時は背景新規書込 **`0 bytes`** | 背景リマインド自動更新や調査ノート自動保存も `check_disk_floor` を通過した場合のみ書込 |

---

## 3. Pillar 1: 根拠付き Web / URL / ローカルコード・17k 記憶横断リサーチ（`agency/research_engine.py`）

### 3.1 モジュール責務とデータフロー

新規モジュール `src/reverie/agency/research_engine.py`（純標準ライブラリのみ）を導入し、**「外部 URL／Web 根拠」** と **「ローカル実コード・ログ・17k 学習シャード根拠」** を統一フォーマットの `EvidenceItem` として収集・PII スクラブ・トークン予算圧縮する。

```text
User Chat / Research Request
   ├─ [URL 検出] ──> SafeUrlReader (SSRF 防御 + HTML 本文抽出 / 公開短文ポスト JSON 3段抽出)
   ├─ [Web 調査意図] ─> PublicWebSearcher (PolicyConfig.web_research_enabled 時のみ / オフライン自動退避)
   └─ [ローカル横断] ─> LocalWorkspaceScanner (コード/設定/ログ多拡張子) + CorpusRecallRouter (17k シャード) + EpisodesDB
          ↓
   EvidenceBundle (PII/OSユーザー名スクラブ済・出典番号 [S1]..[Sn] 付き構造化ブロック)
          ├─ 即時チャット経路 (`<= 1,400 chars`): `:18080` NPU または Deep Cortex で根拠付き即答
          └─ 非同期 DualBrain 経路 (`<= 2,800 chars`): System-1 即時引き受け → System-2 裏調査 → 切れ目コールバック
```

### 3.2 SSRF・プライバシー完全防御付き URL / Web 取得仕様

外部 URL を扱うにあたり、ローカルデーモンが悪用されないよう以下のネットワーク安全境界を強制する。

1. **スキーム・ホスト・IP 事前検証（DNS Rebinding / リダイレクト対策込み）**:
   - `http://` および `https://` のみ許可（`file://`, `ftp://`, `javascript:`, `data:` 等は即時拒否）。
   - `socket.getaddrinfo` で解決した全 IP アドレスについて、`ipaddress.ip_address`（標準ライブラリ）を用い、`is_loopback`、`is_private`（RFC1918 私的範囲）、`is_link_local`（クラウドメタデータ範囲を含む）、`is_multicast`、`is_reserved`、`is_unspecified`、および RFC6598 CGNAT 範囲（`100.64.0.0/10`）をすべて **接続前にブロック** する。
   - カスタム `urllib.request.HTTPRedirectHandler`（最大 3 ホップ）でもリダイレクト先 URL に対し同一の IP 検証を再実行する。
2. **タイムアウト・サイズ・Content-Type 制限**:
   - 接続／読取タイムアウト `6.0 秒`、最大読取バイト数 `512 KB`（超過分は安全に切り捨て）。
   - 許可 Content-Type は `text/html`, `text/plain`, `application/json`, `application/xml`, `text/markdown` 等のテキスト系に限定し、バイナリ応答は本文解析せず破棄する。
3. **公開 X / Twitter ポスト URL の API キー不要 3 段フォールバック読解**:
   - `x.com/<user>/status/<id>` または `twitter.com/<user>/status/<id>` を検出した場合、JS 必須の本家 HTML ではなく、`api.fxtwitter.com` → `api.vxtwitter.com` → `publish.twitter.com/oembed` の順で読み取り専用 JSON メタデータ（投稿者・本文・引用ポスト概要）を抽出する。
4. **軽量 Web 検索プロバイダと可変ポリシー（`web_research_enabled`）**:
   - `PolicyConfig` に `web_research_enabled: bool = True`（既定有効、GUI／API からいつでも `False`＝完全ローカル限定モードへ切替可能）および任意設定 `searxng_url: str = ""`（`REVERIE_SEARXNG_URL` 環境変数対応）を追加する。
   - `searxng_url` 未設定時は DuckDuckGo HTML Lite / Wikipedia OpenSearch / GitHub Public Search API 等の API キー不要エンドポイントから上位最大 `4` 件のタイトル・URL・スニペットを抽出する。ネットワーク未接続や取得失敗時は例外で落とさず `mode="local_fallback"` に自動退避する。
   - すべての自動テストでは `transport_fn` モック注入または `allow_network=False` により外部通信ゼロ・決定論的に検証可能とする。

### 3.3 ローカル実コード・設定・ログ横断スキャナの強化

現行 `dual_brain.py` の `.md` 限定スキャンを拡張し、安全なテキスト拡張子集合（`.md`, `.txt`, `.py`, `.js`, `.ts`, `.html`, `.css`, `.json`, `.toml`, `.yaml`, `.yml`, `.ini`, `.cfg`, `.bat`, `.sh`, `.cs`, `.rs`, `.cpp`, `.h`, `.log`）を走査対象に含める。
- **絶対除外ルール**: `.git`, `.venv`, `node_modules`, `__pycache__`, `runtime`, `managed_mods` ディレクトリ、および `.env*`, `*secret*`, `*token*`, `*credential*`, `*password*`, `*.pem`, `*.key` に一致するファイル名は $O(1)$ でスキップする。
- 1 回の調査スキャンはデッドライン `1.5 秒`・最大 `120` ファイル・1 ファイル最大 `32 KB` に制限し、メインイベントループをブロックしない。

### 3.4 チャット統合と調査結果のワンターン引き継ぎ

1. **URL 即時読解＆クイック調査ルート（`POST /v1/chat` Step 3.2 & `POST /v1/research/query`）**:
   - ユーザー発話内に公開 URL が含まれる場合（「この URL 要約して」「このポスト何て言ってる？」）、または短時間の調査要求（「Web で〇〇の概要調べて」）では、`ResearchEngine` で根拠ブロック（`<= 1,400 文字`）を構築して LLM プロンプトに注入し、レスポンスの `research_context` に参照ソース一覧（`sources: [{"id": "S1", "kind": "url|web|corpus|workspace", "title": "...", "ref": "..."}]`）を返す。
2. **`DualBrainCoordinator` 統合と直近調査メモリ引き継ぎ**:
   - 重い横断比較・原因調査（「裏で Web とワークスペース両方洗って比較レポート作って」等）は `DualBrainCoordinator` が引き受け、`ResearchEngine` が収集した根拠（`<= 2,800 文字`）を `_run_tier1`（`max_tokens: 700`）へ注入する。
   - 完了した最新調査レポートはメモリ上のリングバッファ（`last_research_result`）にも保持し、直後の会話で **「さっきの調査結果をノートに保存して」** や **「今の調査からやることリストに追加して」** と言われた際に内容を失わず即座に連携できるようにする。

---

## 4. Pillar 2: 秘書の「約束・タスク・リマインド帳」（`agency/commitment_ledger.py`）

### 4.1 SQLite 非破壊スキーマ（`EpisodesDB`）

`src/reverie/memory/episodes_db.py` の初期化マイグレーションに以下のテーブルを追加する。

```sql
CREATE TABLE IF NOT EXISTS secretary_commitments (
    commitment_id    TEXT PRIMARY KEY,
    title            TEXT NOT NULL,
    detail           TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'open',      -- 'open' | 'done' | 'snoozed' | 'cancelled'
    priority         TEXT NOT NULL DEFAULT 'normal',    -- 'high' | 'normal' | 'low'
    due_at           REAL,                              -- 任意期限 (epoch sec)
    remind_at        REAL,                              -- 次回リマインド予定時刻 (epoch sec)
    trigger_mode     TEXT NOT NULL DEFAULT 'any_pause', -- 'time_due' | 'micro_pause' | 'morning_digest' | 'manual_only'
    project_tag      TEXT NOT NULL DEFAULT '',
    source           TEXT NOT NULL DEFAULT 'chat',      -- 'chat' | 'gui' | 'hud' | 'action_runner'
    remind_count     INTEGER NOT NULL DEFAULT 0,
    last_reminded_at REAL NOT NULL DEFAULT 0.0,
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL,
    completed_at     REAL
);
CREATE INDEX IF NOT EXISTS idx_commitments_status_remind
    ON secretary_commitments(status, remind_at, created_at DESC);
```

全テキスト列（`title`, `detail`, `project_tag`）は保存前に必ず `scrub_sensitive_text` と OS ユーザー名マスクを通過させる。

### 4.2 自然言語インテント解析（日英対応）と API / ActionRunner 連携

新規モジュール `src/reverie/agency/commitment_ledger.py` にて、日常の自然な頼み方を決定論的パーサ（正規表現＋相対時刻計算、LLM 不要で `< 1 ms`）で解釈する。

1. **登録（Create / Remember）**:
   - 例: 「あとで PR レビューするって覚えといて」「30 分後にビルド確認って声かけて」「17:30 にデプロイ確認リマインドして」「明日の朝、設計書見直すのを教えて」「やること追加: テスト整理」「remind me in 20 minutes to check the build」「add todo: update release notes」
   - 時刻解釈: `N分後` / `N時間後` / `HH:MM` / `HH時(MM分)` / `明日の朝`（翌 `09:00` ローカル時刻）→ `trigger_mode="time_due"`, `remind_at` 設定。時刻指定なしの「あとで〇〇やる」→ `trigger_mode="micro_pause"`（作業の一息タイミングで優しく声かけ）。
2. **一覧照会（List / Check）**:
   - 例: 「やることリスト見せて」「今日のリマインド何があったっけ？」「残ってるタスク教えて」「what is on my todo list?」
   - 未完了（`open` / `snoozed`）の約束を優先度・期限順に整理して返答する。
3. **完了・スヌーズ・取消（Complete / Snooze / Cancel）**:
   - 例: 「PR レビュー終わったよ」「一番上のタスク完了にして」「さっきのリマインド 30 分スヌーズして」「タスク『…』はキャンセルして」
   - タイトル部分一致または直近提示したタスク ID で対象を特定しステータスを更新する。
4. **REST API ＆ `ApprovedActionRunner` ロールバック統合**:
   - `GET /v1/commitments`（`status=open|all`, `limit`）
   - `POST /v1/commitments`（新規追加）
   - `POST /v1/commitments/update`（`commitment_id`, `action: "complete" | "snooze" | "reopen" | "cancel" | "delete"`, `snooze_minutes`）
   - `ALLOWED_ACTION_KINDS` に `"commitment_upsert"` と `"commitment_complete"` を追加し、`action_audit_log` 経由のロールバック復元にも対応させる。

### 4.3 `FocusFSM` 配慮型プロアクティブ声かけ ＆ `DailyDigest` 統合

1. **邪魔をしない秘書リマインドループ（`_proactive_commitment_tick`）**:
   - `strict_silence` 中は一切割り込まない（次回解除または HUD バッジのみ）。
   - `IMMERSIVE_LOCK`（3D ゲーム没入中）では、`trigger_mode == "micro_pause"` のタスクは絶対に割り込まず、明示時刻指定（`time_due`）かつ `priority == "high"` のみ控えめな吹き出しで通知する（既定はゲーム終了後の `MICRO_PAUSE` まで待機）。
   - `MICRO_PAUSE` / `IDLE_DRIFT` 遷移時に期限到来または一息リマインド対象があれば、同一タスクにつき最低 `30 分`（全体で最低 `180 秒`）のクールダウンを守って、`embodied_state="eureka"` とともに 2.5D 吹き出し＋TTS で温かく声をかける。
2. **`DailyDigestEngine` 統合**:
   - `build_daily_digest()` の返却 JSON に `secretary_commitments`（`open_count`, `completed_window_count`, `items` 上位 5 件）を含め、「今日のふりかえり」の中で **完了したタスクの労いと、残っている約束の確認** を自然に語れるようにする。

---

## 5. Pillar 3: 頭脳と身体を直結する `embodied_state` 実配線（`avatar/embodied_state.py`）

### 5.1 ステートマシン契約と SSE ペイロード

新規モジュール `src/reverie/avatar/embodied_state.py` にスレッドセーフな `EmbodiedStateController` を実装し、`docs/00_MASTER_ARCHITECTURE.md` §5.4 の 8 標準ステートを一元管理する。

| `state` | 優先度 | 既定 TTL | 既定 `emotion_hint` | `gaze_mode` | バッジ（JA / EN） | 主な発火トリガー |
| :--- | :---: | :---: | :--- | :--- | :--- | :--- |
| `speaking` | 70 | 発話長連動 | 発話感情を維持 | `user_lock` | `発話中` / `Speaking` | `_dispatch_partner_reply_speech`, `tts_speech_chunk` |
| `eureka` | 60 | `3.5 s` | `sparkle` | `perk_center` | `発見！` / `Eureka!` | 調査ヒット完了、裏ジョブ完了コールバック、リマインド発火、タスク完了 |
| `thinking` | 50 | `20.0 s` | `curious` | `think_up_diagonal` | `思考中...` / `Thinking...` | `:18080` NPU / Deep Cortex 推論待機中、`DualBrain` 要約生成中 |
| `searching` | 45 | `15.0 s` | `serious` | `scan_horizontal` | `調査中...` / `Searching...` | `CorpusRecallRouter`、`ResearchEngine` URL/Web/コード走査中 |
| `listening` | 40 | `6.0 s` | `gentle` | `user_lock` | `聞き取り中` / `Listening` | 音声 VAD 入力開始、チャット受信直後 |
| `consolidating` | 30 | `12.0 s` | `sleepy` | `down_calm` | `記憶整理中` / `Consolidating` | `SleepConsolidator` / `.aimod` 結晶化実行中 |
| `idle_wander` | 10 | `8.0 s` | `relaxed` | `wander_side` | 非表示（`""`） | 無操作・無発話が `180 秒` 以上続いた際の周期的息抜き |
| `idle_relax` | 0 | 常時基底 | `neutral` | `natural_idle` | 非表示（`""`） | TTL 満了後・全処理完了後の標準基底状態 |

SSE イベント名: `embodied_state`（`/v1/events/stream`）
```json
{
  "state": "searching",
  "emotion_hint": "serious",
  "gaze_mode": "scan_horizontal",
  "badge_ja": "調査中...",
  "badge_en": "Searching...",
  "detail": "web+corpus",
  "ttl_sec": 15.0,
  "seq": 42,
  "ts": 1767139200.0
}
```
※ `detail` には生 URL クエリ文字列やローカルファイル生パスを絶対に含めず、`web+corpus`, `url_reader`, `deep_cortex`, `commitment_check` のような抽象タグのみを載せる（ゼロ PII 保証）。

### 5.2 各身体サーフェスでの視覚表現

1. **2.5D 透過デスクトップオーバーレイ（`overlay/win32_overlay.py`）**:
   - `_handle_sse_event` で `ev == "embodied_state"` を受信し、TTL タイマー付きで保持する。
   - **視線・頭部プロシージャル連動**:
     - `scan_horizontal`（`searching`）: 瞳と頭部ヨー角を穏やかな正弦波で左右にスキャンさせ、資料や画面を探している仕草を表現する。
     - `think_up_diagonal`（`thinking`）: 視線を斜め上へ向け、わずかに小首をかしげる（ロール角オフセット）。
     - `perk_center`（`eureka`）: 正面へ視線を戻しつつ軽いイーズアウト縦バウンス（`~4 px`）と `sparkle` / `cheerful` 表情を発火する。
     - `wander_side`（`idle_wander`）: 横方向へのリラックスした視線移動と緩やかな呼吸揺れ。
   - **透過ミニ状態ピル描画**: `badge_ja` / `badge_en` が非空の間のみ、キャラクター肩口付近に半透明角丸ピル（GDI+ 描画、マウス 100% 貫通維持）を描画し、`idle_relax` 復帰時にフェード消去する。
2. **Web Avatar Stage（`server/ui_avatar.html` `< 68 KB`）**:
   - SSE `embodied_state` を購読し、画面左上の軽量ステータスバッジを更新するとともに、2.5D Canvas と 3D `VrmWebglLite` の双方へ表情（`setEmotion(emotion_hint)`）および視線／頭部オフセットを反映する。
   - `vrm_webgl_lite.js`（`36,596 / 36,864 B`）のサイズ上限を守るため、状態→感情・視線変換ロジックは `ui_avatar.html` 側に配置する。
3. **Web HUD（`server/ui_hud.html` `< 62 KB`）＆ Native Partner GUI（`gui/native_gui.py` `< 45 MB`）**:
   - 現在の `embodied_state` をリアルタイム表示するコンパクトな状態インジケータと、**秘書タスク・リマインド枠（一覧・クイック追加・ワンクリック完了 `[✓]`）**、およびチャット返答時の調査ソース参照バッジ（例: `[調査根拠: URL 1件 + 記憶 2シャード]`）を日英対応で追加する。

---

## 6. テスト・品質ゲート（`v0.10.0` 受入基準）

1. **新規テストスイート `tests/test_phase10_assistant_intelligence_and_embodied_state.py`（Suite #18）**:
   - **SSRF & URL Reader 検証**: ループバック・RFC1918 私的 IP・リンクローカル・CGNAT・`file://`・リダイレクト先私的 IP が 100% ブロックされること。モック HTTP トランスポートで HTML 本文抽出・公開 X ポスト JSON 抽出・ローカル多拡張子コード＋17k シャード統合根拠生成がゼロ PII で動作すること。
   - **CommitmentLedger 検証**: 日英の自然言語からのタスク／相対時刻リマインド登録・一覧・完了・スヌーズ・取消、`ActionRunner` ロールバック、`IMMERSIVE_LOCK` 中の非割り込み保護と `MICRO_PAUSE` でのリマインド発火、`DailyDigest` への統合、C ドライブ `< 100.0 GB` 床凍結時の背景書込 `0 bytes` 保護。
   - **EmbodiedState 検証**: チャット調査・推論・発話ライフサイクルで `listening -> searching -> thinking -> eureka -> speaking -> idle_relax` が順序通り SSE 配信され、TTL 満了で確実に `idle_relax` へ自動復帰すること、および `Win32MascotOverlay` オフスクリーン描画で `ΔGDI == 0 / ΔUSER == 0` を維持すること。
2. **既存 17 スイート＋新規 Suite #18 の全 18 スイート `100% PASS`（`PYTHONIOENCODING=cp932`）**:
   - `tests/test_oss_release_readiness.py`（ゼロ PII・簡体字混入 `0`・フロントドア `Godot` 散文 `0`・Push Protection パターン `0`）完全通過。
