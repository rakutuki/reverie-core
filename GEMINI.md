# reverie-core — Project Charter, Configurable Policies & Subagent Quota Rules

日本語で簡潔・技術的に正確な応答とドキュメント作成を行ってください（コード識別子・ログ・コミットメッセージ・サブエージェントへの内部委譲プロンプトは明快さとトークン効率を優先）。

## 1. コア思想（Resident, Conversational & Adaptive Partner Assistant）
- **プロジェクト目的**: Copilot+ PC（48 TOPS `Intel(R) AI Boost` NPU / 16〜32 GB RAM）上で重い 3D ゲームや開発作業のフレームレート・メモリを奪わず常駐し、**ユーザーの好みに応じて「静かな見守り」から「ゲーム・作業中の自然な雑談・AI からのさりげない声かけ（『今何やってるの？』）・詰まり検知アドバイス」まで距離感を可変調整でき、ユーザーの癖を自律学習し、アイドル時に記憶と用語集を `.aimod` に結晶化する常駐パートナー AI**（CLI 名: `reverie`）。
- **Mechanism（仕組み）と Policy（方針）の分離**:
  - 初期既定値（Out-of-the-Box Default）は安全・低ノイズ側に置きつつ、**沈黙度・バックグラウンド画面/入力学習・プライバシー保護対象・事前検査モードをハードコード禁止で塞がず、すべて `PolicyConfig`（HUD / API / 口頭委任）から動的・段階的に切り替えられる可変設計** とする。
- **頭脳・感覚器バックエンドの明確な分離**:
  - `reverie-core` 自身は LLM 重み・NPU 推論グラフ・OCR/音声エンジンを内包せず、別リポジトリ **`engram-kernel-ai v0.5.0`**（既定 `http://127.0.0.1:18080`、48 TOPS NPU 常駐・GPU 負荷 `0%`、28L `balanced` ⇄ 24L `ultra-slim` 2 コア＋ゼロ再コンパイル 2-Slot LoRA＋高速翻訳／動的用語集／空間画面 OCR／ローカル音声 STT・TTS／50 Hz リップシンク SSE バス搭載）を HTTP / SSE API 経由で利用する。
  - 深い計画・睡眠時の記憶要約・複雑な背景調査は 1 ホップ先の Deep Cortex（別 PC ローカル LLM `<LAN_UPSTREAM_HOST>:8080` または設定された上位エンドポイント、あるいは `:18080` ゲートウェイ委任）を使用する。

## 2. アーキテクチャ不変条件 ＆ 可変ポリシー設計（Invariants & Tunable Policies）

1. **肥大化防止（Zero-Bloat Dependency Discipline — 固定不変条件）**:
   - `langchain`, `llamaindex`, `chromadb`, Electron, 巨大な Web フレームワーク（FastAPI/Uvicorn 等）、常駐 Vector DB デーモンは一切導入しない。
   - コア実装は **Python 標準ライブラリ**（`sqlite3` WAL + FTS5, `ctypes` Win32 API, `http.server.ThreadingHTTPServer`, `urllib.request`, `threading`, `shutil`, `json`）＋ **`psutil`** のみで完結させ、`reverie-core` 単体の常駐 Private RAM を **`< 60 MB`**、アイドル CPU 使用率を **`< 0.5%`** に抑える。
   - フロントエンド UI（Ambient Companion HUD）は外部 CDN・npm ビルド不要の単一オフライン HTML/CSS/JS とし、将来の Live2D / 3D VRM アバター身体層とローカルイベントバス（既定 `127.0.0.1:18090`）で疎結合に保つ。

2. **可変観測・自律学習ポリシー（Configurable Observation & Autonomous Learning Policy）**:
   - 画面や入力からの自律学習をハードコードで禁止せず、`observation_mode` により実行時に切り替え可能とする：
     - **`metadata_only`（既定・最軽量）**: Win32 前面アプリ／タイトル推移と `GetLastInputInfo` アイドル経過秒数のみを取得（CPU/GPU 負荷ほぼゼロ）。
     - **`ambient_screen_learn`（自律画面学習モード・オプトイン）**: 3D ゲームの FPS を奪わない `0%`-GPU の低頻度サンプリングまたは画面変化トリガーで `:18080/v1/perception/screen` を呼び出し、「今どんな画面・ゲーム・作業をしているか」「どこでエラーや停滞が起きているか」「どんな未知用語が出ているか」を自律学習して、さりげない声かけ・アドバイス・自律用語集登録に活用する。
     - **`input_habit_and_assist`（操作リズム・入力補助学習フック・オプトイン）**: 普段の操作テンポ・休憩周期・ショートカット傾向の統計学習に加え、ユーザーが許可したアプリ／スコープでは入力・操作文脈からの自律学習プラグインを接続可能な拡張インターフェースを保持する。

3. **可変プライバシー境界・口頭代替委任アンロック・超高速事前検査（Tunable Privacy & Delegated Unlock）**:
   - **可変ルール＆口頭委任アンロック**: パスワードマネージャー（1Password, Bitwarden, KeePass 等）、シークレット窓、認証・決済画面、`.env` 等は既定（`default_shield=True`）では保護対象として自動マスク／Drop するが、**カテゴリ別の有効／無効設定** および **ユーザーからの口頭・チャットによる一時委任アンロック（`grant_temporary_unlock(scope, ttl_sec)`：パスワード管理やログイン代行を口頭で任せた際に TTL 付きで対象窓の認識・支援を解禁する機構）** を最初からサポートする。ただし一時アンロック中も、生の認証情報や秘密鍵文字列を長期 `.aimod` や外部クラウドへ平文保存しないスクラブ安全弁は維持する。
   - **速度劣化ゼロの事前検査モード（`precheck_mode`）**: 画面認識前のウィンドウ検査で遅い外部 HTTP 往復を挟まないこと。
     - **`cached_fast`（既定・`< 0.05 ms`）**: 常駐プローブがメモリ上に保持している最新フォアグラウンド窓キャッシュを $O(1)$ で辞書参照する（OCR `~55 ms` に対しオーバーヘッド `0.1%` 未満）。
     - **`strict_live`（`< 0.2 ms`）**: インプロセス Win32 `GetForegroundWindow` + `GetWindowTextW` を直接 1 回呼んで確認する。
     - **`off`（`0.00 ms`）**: 事前検査自体をバイパスする最高速モード。

4. **可変プレゼンス・ゲーム中雑談・癖学習プロアクティブ原則（Adaptive Presence & Social Flow）**:
   - 「集中時・ゲーム中は一律完全沈黙」に固定せず、`presence_mode` とユーザーの反応履歴学習によって距離感を動的に変える：
     - **`strict_silence`**: フルスクリーン・3D ゲーム・高速入力中は能動通知・能動発声を 100% 抑止する集中優先モード。
     - **`companion_chat`（ゲーム・作業しながら会話＆声かけモード）**: 3D ゲームプレイ中や作業中でも音声・チャット対話を常時受け付け、さらに戦闘の合間や入力の小休止などの自然なタイミングで AI 側から *「今何やってるの？」「いいペースだね、どこまで進んだ？」* とさりげなく話しかけたり（フォーカス非奪取 HUD ＋ 控えめな音声）、画面状況に応じた一言コメントを返せる相棒同席モード。
     - **`adaptive_learned`（ユーザーの癖・空気読み自律学習モード）**: アプリ／ゲーム種別・時間帯・入力密度ごとの「声かけに対するユーザーの反応（返答・会話継続 ＝ 歓迎 ／ 無視・Dismiss・Barge-In 停止 ＝ 今は集中したい）」を `presence_affinity` テーブルで継続学習し、**ユーザー固有の集中リズムや癖を自律的に察して「今は黙って見守る」「手が止まって困っていそうだからさりげなくアドバイスを出す」「このゲーム中は雑談相手になる」を自動判断** する。
   - **エージェンシー境界（3-Tier Safe Agency）**:
     - **Level 0（自動・非破壊）**: エピソード／癖学習記録、`ModShelf` 先回りマウント、自律用語集追記、睡眠 `.aimod` 結晶化。
     - **Level 1（Ambient Whisper / Casual Check-in）**: フォーカスを奪わない HUD・さりげない声かけ・ワンポイントアドバイス。
     - **Level 2（Approved Action）**: ファイル変更・シェル実行・外部操作委任（パスワード管理操作を含む）は、ユーザーの承認（1 クリックまたは口頭承認トークン）を経て実行する。

5. **PC 空き容量連動・隔離 Vault 限定の自律 Mod ライフサイクル（Sandboxed Mod Governance — 固定安全境界）**:
   - `reverie-core` が自律的に新規作成・圧縮統合（Compaction）・不要整理（Safe Pruning）できる `.aimod` は、**`runtime/managed_mods/` 配下かつ `reverie_meta.json` に `"authored_by": "reverie-core"` を持つ純粋データ `.aimod` のみ**に厳格限定する（ユーザー作成・`Pinned` Mod や外部ファイルは 1 バイトも削除・上書きしない）。
   - 不要となった旧 `.aimod` は `:18080` からアンマウント後に `runtime/managed_mods/.trash/` へ移動し、ワンクリック復元可能とする。実行可能バイナリ／スクリプトの `.aimod` 混入は禁止する。

6. **`engram-kernel-ai v0.5.0+` 非改変・疎結合契約**:
   - `<WORKSPACE_ROOT>\engram-kernel-ai` 側のコード（特に Layer-0 `poc/ek_core/`）を `reverie-core` の都合で改変しない。連携は `:18080` のループバック HTTP / SSE API を通じて行う。

7. **OSS 公開を前提とした「学習メカニズム（公開）」と「個人学習データ・キャラクター資産（完全分離・非公開）」の絶対切り離し（Public Mechanism vs. Private Persona/Memory Isolation）**:
   - 将来 GitHub 等へそのまま OSS 公開できるよう、**Git 追跡対象には「学習アルゴリズム・スキーマ・オーケストレーション手順・汎用プロシージャル 2D 描画・クリーンな設定テンプレート（`*.example.json`）」のみを含め、ユーザー固有の学習結果・操作習慣・嗜好データ・個人キャラクター画像／VRM・実機ディレクトリ名／固有名詞は 1 バイトもコードやドキュメントに焼き込まない**。
   - すべての学習済みデータ（`episodes.db`, `presence_affinity`, `user_preference_profile`, ROM 専クロール生成 `.aimod`, 用語集 `.aimod`, 調査ノート, マルチ PC 構成設定, 個人アバター素材）は `.gitignore` で完全遮断された `runtime/`（またはリポジトリ外の外部 Vault パス `REVERIE_PRIVATE_VAULT_DIR` / `REVERIE_AVATAR_ASSETS_DIR`）のみに格納する。
   - 自律生成 `.aimod` の `reverie_meta.json` には公開可否フラグ `"distribution_tier": "private_local" | "sanitized_shareable"`（既定は厳格に `"private_local"`）を持たせ、将来特定の専門知識 `.aimod` だけを外部共有したい場合も PII・個人パス・嗜好ログが一切混ざらない明示エクスポート検査を通過したものだけを切り出せる設計とする。

## 3. ローカル開発・検証・Git 衛生ルール
- **仮想環境**: 本リポジトリ配下の `.venv`（`uv venv` 管理: `.venv\Scripts\python.exe`）を使用する。
- **ポート規約**: `:8080` はデスクトップ上位 LLM 予約ポートのためローカルバインド禁止。`:18080` は `engram-kernel-ai` 既定、`:18090` を `reverie-core` 既定とする（自動テストはすべて `port=0` ＆ `play_audio=False` 静音モック対応とする）。
- **Git 衛生**: `runtime/`, `managed_mods/`, `*.db`, `*.aimod`, ローカル設定、プライベート LAN IP（`<LAN_UPSTREAM_HOST>:8080` にマスク）や OS ユーザーパス（`<USER_HOME>` にマスク）を Git に含めない。既存の `%LOCALAPPDATA%\hermes` プロファイルを勝手に書き換えない。

## 4. クォータ節約・タスク難易度別サブエージェント委譲ポリシー（Quota-Saving Subagent Routing）

メインエージェント（`Gemini Neon` / 上位オーケストレータ）のクォータ消費とメイン会話コンテキストの肥大化を抑えるため、タスクの難易度・並列性・コンテキスト寿命に応じて以下の 4 段階で実行先を使い分けること。

1. **Tier-1：単発・密結合な小規模編集（メインエージェント直実行 — サブエージェント起動なし）**
   - 既知の 1〜2 ファイルに対する短時間の修正、設定調整、前の行の編集結果に次ステップが密結合する逐次作業は、起動オーバーヘッドを避けてメインエージェントで直接完結させる。
2. **Tier-2：読み取り調査・ログ要約・API スキーマ照合（軽量サブエージェント / Flash 系へ委譲）**
   - 外部リポジトリ（`engram-kernel-ai` 側の `ek_daemon.py` スキーマ確認等）の読み取り調査、長いテスト失敗ログの原因抽出など「要点だけ得られれば生ログを捨てられる作業」は軽量サブエージェントへ委譲し、メイン会話に生ファイル全文や大量ログを持ち込まない。
3. **Tier-3：独立モジュールの並列実装・単体テスト作成・差分確認（`claude-fleet` / `claude-dispatcher` → `claude-sonnet-5-5-high`）**
   - 編集対象ファイルが重複しない 2〜6 個の独立サブタスク（各モジュール実装・単体テスト作成・差分チェック）は、`claude-fleet` スキルに従い **`claude-dispatcher`（Flash 中継サブエージェント）経由で `claude-sonnet-5-5-high` 並列ワーカー** へ委譲する。
   - **自動フォールバック**: 3P クォータ残量低下・上限到達時はプラグインの Dual Quota Guard により自動で **`gemini-helium-high` → `gemini-4-hydrogen-high`** へフォールバックして停止せず完走する。
   - `accept-edits` で書き込みを委譲する場合は**各ワーカーの担当ファイル集合が厳密に非重複（Disjoint）**であることを事前に確定させ、共有ファイルに触れる可能性がある場合は `plan`（読み取り専用・パッチ提案返却）モードを使う。
4. **Tier-4：高難度アーキテクチャ統合・セキュリティ／並行性監査（`claude-dispatcher` → `claude-opus-5-5-high` ＋ フォールバック時メイン引き取り監査）**
   - 全体設計・最終結合・実機 48 TOPS NPU E2E 統括はメインエージェントが担い、プライバシー委任アンロック境界・`ModGovernor` 4 重ガード・Win32/SSE スレッド終了デッドロック等の深いクロスモデル監査に絞って `claude-dispatcher` 経由の `claude-opus-5-5-high`（`plan` モード）を投入する。
   - **Tier-4 フォールバック規約**: 3P クォータ枯渇時にワーカー実行自体は自動で `gemini-helium-high` → `gemini-4-hydrogen-high` へフォールバックして一次監査結果を返すが、**Tier-4 の高難度セキュリティ／並行性判定については、フォールバック発生が報告された場合に軽量モデル任せで確定させず、返却された一次レポートを基にメインエージェント（`Gemini Neon`）自身が該当箇所を直接最終精査して品質を担保すること**。

### 委譲時のトークン効率ルール
- **意味のある粒度へのバッチ化（2〜6 ワーカー目安）**: 1 関数ごとの極小マイクロタスク乱発を避け、モジュール単位・テストスイート単位の自己完結した作業パッケージにまとめて委譲する。
- **簡潔・自己完結な内部指示**: サブエージェントおよび `claude-dispatcher` への内部指示はトークン効率の高い**簡潔な英語**で記述し、対象ファイルのフルパス・インターフェース契約・禁止事項（`stdlib + psutil` 限定等）を明示する（ユーザーへの最終報告は日本語で行う）。
