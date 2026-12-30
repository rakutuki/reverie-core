# Phase 4.1 (`v0.4.1`) 監査・検証レポート：広域学習フォルダ登録解禁・危険／キャッシュ枝 $O(1)$ 自動スキップ・偏り防止ラウンドロビン均等走査

- **対象リポジトリ**: `reverie-core` (`v0.4.1`)
- **検証日**: 2026-12-29
- **依存関係**: Python 標準ライブラリ ＋ `psutil` のみ（追加 pip パッケージ **`0` 件**）
- **ペアリング先 `engram-kernel-ai` への変更**: **`0 bytes`**（本タスク中一切未変更）
- **Git 作業ツリー状態**: 独立監査レビュー用に未コミット・未プッシュのまま保持

---

## 1. 実装サマリ（Track 4.1-A 〜 4.1-D）

| トラック | 主な更新ファイル | 実装内容 |
| :--- | :--- | :--- |
| **4.1-A: 広域ルート登録解禁 ＆ PII 非露出スラッグ** | `src/reverie/memory/self_study_config.py` | ・`validate_study_root()` を「祖先包含の一括拒否」から「直接危険指定のみ拒否（`HTTP 400`）」へ転換し、ワークスペース親フォルダ（`runtime/` 内包）・`<USER_HOME>`・`C:\Users`・ドライブルート（`C:\`, `D:\` 等）の広域登録を **`HTTP 200 OK`** で許可。<br>・Windows システム（`C:\Windows`, `Program Files*`, `ProgramData`, `Recovery`, `PerfLogs`, 環境変数オーバーライド、ドライブ毎の `$Recycle.Bin`/`System Volume Information`/`Recovery`/`MSOCache`）、認証ディレクトリ（`.ssh`, `.aws`, `.gnupg`, `.kube`, `.azure`, `.docker`, `.pki`）、`AppData` ＆ ブラウザ／パスワード管理プロファイル、`runtime_dir` の直接指定、UNC／混合スラッシュ（`\\`, `//`, `\/`, `/\`）・ドライブ相対パス（`C:`）・シンボリックリンク／ジャンクションは引き続き厳格遮断。<br>・`AppData` 内の OS 一時ディレクトリ直下サブフォルダのみテスト用に安全許容（`TEMP` 自体が広域親に設定されていても迂回不可、かつ `.ssh` やブラウザプロファイル経路は Temp 配下でも拒否）。<br>・`make_root_slug()` を `<USER_HOME>` → `user_home_<8hex>`、`C:\Users` → `users_root_<8hex>`、ドライブルート → `drive_<letter>_<8hex>`、OS ユーザー名一致フォルダ → `user_dir_<8hex>` へ正規化し、OS ユーザー名露出 **`0` 文字**を構造保証。<br>・`os.scandir` から共通参照する `is_protected_skip_dir()`（`lru_cache` 付き）をエクスポート。 |
| **4.1-B: 保護／キャッシュ枝 $O(1)$ 自動スキップ ＆ 均等ラウンドロビン走査** | `src/reverie/memory/rom_corpus_learner.py` | ・`EXCLUDED_DIR_NAMES` を拡張（`appdata`, `$recycle.bin`, `system volume information`, `recovery`, `perflogs`, `msocache`, `.ssh`, `.aws`, `.gnupg`, `.kube`, `.azure`, `.docker`, `.pki`, `.cache`, `.npm`, `.pnpm-store`, `.yarn`, `.nuget`, `.cargo`, `.rustup`, `.gradle`, `.m2`, `site-packages`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache` 等）し、`is_protected_skip_dir()` と組み合わせてディレクトリ進入前に $O(1)$ で枝刈り（`pruned_dirs` をテレメトリ計上）。<br>・アルファベット順 DFS による先頭フォルダ偏りを解消する**トップレベル・サブフォルダバケット均等ラウンドロビン走査**（直下ファイル `"."` ＋ 各対象サブフォルダを遅延バケット化し、1 ティックあたり各バケットから新規／更新 1 件ずつ巡回、`runtime/rom_staging/cursors.json` へ凍結時書込ゼロ保証付きでカーソル永続化）および複数 `study_roots` 間の均等ローテーションを実装。<br>・`C:\` / `C:\Users` 広域走査時に相対パス中の OS ユーザー名セグメントを `<USER_HOME>` / `<USER_DIR>` へ置換する `_scrub_rel_path()` を追加し、DB・ステージング・`.aimod` への OS ユーザー名混入を完全防止。 |
| **4.1-C: 広域ルート向けサブフォルダドメイン抽出 ＆ GUI エラー視認性向上** | `src/reverie/memory/preference_profiler.py`<br>`src/reverie/server/daemon.py`<br>`src/reverie/ui_i18n.py`<br>`src/reverie/gui/native_gui.py` | ・`PreferenceProfiler._synthesize()` に `_GENERIC_CONTAINER_NAMES` および OS ユーザー名除外ロジック（`_extract_corpus_domain`）を追加し、広域ルート登録時も `user_home` / `drive_c` / `documents` 等の汎用名ではなく実プロジェクト／トピック別サブフォルダ名を `topic.active_domains` へ自動集計。<br>・`daemon.py` の `HTTP 400/403/404/500` エラー応答すべてに `scrub_text_and_home()` を統一適用し、OS ホームパス非露出を保証。<br>・`ui_i18n.py`（日英完全一致・簡体字 `0` 件）と `native_gui.py` Tab 3 に広域登録・自動スキップ案内キャプション（`lbl_self_study_hint`）を追加し、`_DirectLoopbackHttp` / `_set_feedback()` で `HTTP 400/403` の JSON `"message"` をステータス欄へ明瞭表示。 |
| **4.1-D: `v0.4.1` バージョン更新・ドキュメント・Suite #14 拡充** | `pyproject.toml`, `src/reverie/__init__.py`<br>`scripts/export_public_repo.py`<br>`src/reverie/server/ui_hud.html`<br>`README.md`, `README.ja.md`<br>`docs/00_MASTER_ARCHITECTURE.md`<br>`docs/assets/reverie_core_architecture_overview.svg`<br>`tests/test_native_gui_and_i18n.py`<br>`tests/test_rom_study_and_disk_floor.py` | ・全バージョン表記を `v0.4.1` へ更新（公式キャッチコピー・一般 `C# Game / App SDK` 表記・SVG 純英語・HTML サイズ上限をすべて維持）。<br>・Suite #14 を `6/6` 項目へ拡充（Check 2 の直接危険指定拒否 vs 広域ルート受理＆OS ユーザー名非露出検証、Check 6 の広域ワークスペース自動スキップ・Tick 1 の 4 プロジェクト完全均等巡回・サブフォルダドメイン抽出検証）。 |

---

## 2. Tier-4 セキュリティ・並行性監査（`GEMINI.md` §4 フォールバック規約に基づく親エージェント直接最終精査）

`claude-dispatcher` 経由で `claude-opus-5-5-high` 監査を起動したところ、ディスパッチャ側ツール制約により Flash による一次読み取りトリアージが返却されたため、**`GEMINI.md` §4 の Tier-4 フォールバック規約に従い、親オーケストレータ（`Gemini Neon`）自身が対象 4 ファイルを直接精査**し、以下の 8 件のハードニング修正を全件適用・テスト検証しました：

1. **`TEMP`/`TMP` 広域設定時の `AppData` 保護迂回防止（High）**: `Temp` 許容カーブアウトの条件を「`tempfile.gettempdir()` 自身が `AppData` 配下にある場合のみ」に厳格限定（`_is_strictly_under_appdata_temp`）。
2. **広域ルート走査時の相対パス内 OS ユーザー名露出防止（High）**: `C:\` や `C:\Users` 配下走査時の `Users/<username>/...` および `<username>/...` を `<USER_HOME>/...` へ置換する `_scrub_rel_path()` を `rom_corpus_learner.py` に導入し、回帰テストを追加。
3. **`scan_once` と `forget_study_root` 間のカーソル・キャッシュ排他（Medium）**: `_rejected_cache`・`_bucket_cursor`・`_root_cursor`・`_save_cursors()` を `corpus_lock` で保護し、コミット後のカーソル更新時にアクティブ対象ルートを再検証、`forget_root_state()` を追加。
4. **混合スラッシュ UNC ＆ ドライブ相対パスの遮断（Medium）**: `stripped_raw.replace("/", "\\").startswith("\\\\")` および `candidate.drive and not candidate.root`（例: `"C:"`）を即時拒否し、Suite #14 Check 2 で回帰検証。
5. **ドット・空白入り OS ユーザー名正規化後の非露出（Medium）**: `make_root_slug` および `PreferenceProfiler._os_user_tokens()` に正規化済みユーザー名トークンも登録し、`app_presence` キーも `Path(scrub_text_and_home(exe)).name` ベースへ安全化。
6. **全 HTTP エラー応答のホームパススクラブ統一（Medium）**: `daemon.py` の `400 / 403 / 404 / 500` 応答すべてで `scrub_text_and_home()` を適用。
7. **複数ルート部分コミット後のプリエンプション整合性（Medium）**: 1 番目ルート確定後に 2 番目ルートが `preempted_deferred` を返した場合でも、確定済みルートのカーソル保存と `configure_mods_shelf(rescan=True)` を確実に完了するよう統合。
8. **`is_protected_skip_dir` のプレフィックス構築キャッシュ（Low）**: `_cached_forbidden_prefixes` に `@functools.lru_cache(maxsize=32)`（環境変数シグネチャ付き）を導入し、走査中の反復 `resolve()` コストを削減。

---

## 3. 全 14/14 回帰ゲート検証結果（`PYTHONIOENCODING=cp932`・`PYTHONUTF8` 未設定）

### 3.1 リソース・アセット不変条件
- **Native Partner GUI (`--headless-self-check`)**: 表示中 Private RAM **`30.8〜31.0 MB`**（上限 `< 45 MB`・トレイ格納時 **`0 MB` 解放**）、日英リアルタイム切替 **`JA -> EN 13.75〜19.74 ms` / `EN -> JA 8.46〜9.60 ms`**（上限 `< 50 ms`）
- **単一ファイル HTML 上限**: `src/reverie/server/ui_avatar.html` = **`44.71 KB`**（上限 `< 68 KB`）、`src/reverie/server/ui_hud.html` = **`43.38 KB`**（上限 `< 62 KB`）、外部 URL **`0` 件**、簡体字混入 **`0` 件**
- **公開エクスポート衛生（Suite #12）**: **`4/4 PASS`**（OS ユーザー名・個人固有名詞・未マスク LAN IP・簡体字混入すべて **`0` 件**）

### 3.2 全 14/14 テストスイート実行結果（計 `47/47` 検証項目）

| # | テストスイート | 所要時間 | 結果 |
| :-: | :--- | :-: | :---: |
| 01 | `tests/test_adaptive_presence_and_habits.py` | 1.21s | **PASS (3/3)** |
| 02 | `tests/test_approved_actions_and_cleanup_plan.py` | 2.18s | **PASS (3/3)** |
| 03 | `tests/test_avatar_stage_and_power_saver.py` | 2.48s | **PASS (5/5)** |
| 04 | `tests/test_daemon_and_sleep_e2e.py` | 9.30s | **PASS (2/2)** |
| 05 | `tests/test_dual_brain_async_and_callbacks.py` | 2.96s | **PASS (3/3)** |
| 06 | `tests/test_godot_csharp_sdk.py` (`.NET 8` 実ビルド) | 6.52s | **PASS (2/2)** |
| 07 | `tests/test_mod_governor_safety.py` | 0.92s | **PASS (2/2)** |
| 08 | `tests/test_native_gui_and_i18n.py` (Suite #13) | 32.74s | **PASS (5/5)** |
| 09 | `tests/test_oss_release_readiness.py` (Suite #12) | 15.24s | **PASS (4/4)** |
| 10 | `tests/test_privacy_and_policy.py` | 1.77s | **PASS (3/3)** |
| 11 | `tests/test_rom_study_and_disk_floor.py` (Suite #14) | 62.36s | **PASS (6/6)** |
| 12 | `tests/test_sensory_v05_bridge.py` | 1.80s | **PASS (3/3)** |
| 13 | `tests/test_tray_hotkeys_and_log_watcher.py` | 1.51s | **PASS (3/3)** |
| 14 | `tests/test_v06_streaming_and_preemption.py` | 3.40s | **PASS (3/3)** |
| **計** | **14 / 14 スイート（47 / 47 検証項目）** | **144.39s** | **100% PASS** |
