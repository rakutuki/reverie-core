# Phase 5 (`v0.5.0`) 監査・検証レポート：エージェント不要 SSH 読み取り専用リモート自己学習・自宅 LAN マルチ PC 横断コンテキストメッシュ・3D VRM 準備フック

- **対象リポジトリ**: `reverie-core` (`v0.5.0`)
- **検証日**: 2026-12-29
- **依存関係**: Python 標準ライブラリ ＋ `psutil` のみ（追加 pip パッケージ **`0` 件**、`paramiko` / `fabric` / `asyncssh` 不使用）
- **隣接リポジトリ（`engram-kernel-ai` / `pc-monitor`）への変更**: **`0 bytes`**（本タスク中一切未変更）
- **Git 作業ツリー状態**: 独立監査レビュー用に未コミット・未プッシュのまま保持

---

## 1. 実装サマリ（Track 5-A 〜 5-D）

| トラック | 主な追加・更新ファイル | 実装内容 |
| :--- | :--- | :--- |
| **5-A: `remote_ssh_roots` 検証 ＆ エージェント不要 OS 横断 SSH 読み取り専用学習器** | `src/reverie/memory/self_study_config.py`<br>`src/reverie/memory/ssh_remote_learner.py` | ・`SelfStudyConfig` に `remote_ssh_roots`（既定 `[]`）・`add_ssh_root`・`remove_ssh_root` を追加（既存 `v0.4.x` `self_study.local.json` と 100% 後方互換）。<br>・`validate_remote_ssh_root()` で `-` 先頭オプション注入（`-oProxyCommand=...`, `-V`）・シェルメタ文字・OS ユーザー名一致エイリアス・UNC パス・機密ディレクトリ直接指定（`/etc`, `/proc`, `/sys`, `/dev`, `/var`, `/run`, `~/.ssh`, `C:/Windows`, `Program Files*`, `ProgramData`, `AppData` 等）を厳格拒否しつつ、広域ルート（`/home/<user>`, `~`, `D:/Workspace` 等）を許可。<br>・`make_ssh_root_slug()` で `ssh_<alias>_<hash8>` を生成し、生ホスト名・ユーザー名・IP の露出 **`0` 文字**を構造保証。<br>・`SubprocessOpenSshTransport` は Windows 標準 `ssh.exe`（`BatchMode=yes`, `ConnectTimeout=2`, `ServerAliveInterval=3`, `ServerAliveCountMax=1`, `StrictHostKeyChecking=accept-new`, `CREATE_NO_WINDOW`）を使用し、コンソール窓フラッシュ **`0` 件**・相手機スリープ時は約 2 秒で `remote_offline_skipped`（`60 s` クールダウン）。<br>・OS 横断 Stdin 読み取り専用インスペクタ（`_REMOTE_READONLY_INSPECTOR_PY` ＋ Python 不在 Windows 向け PowerShell 読み取り専用フォールバック）でリモート側変更 **`0 bytes`**・一時ファイル **`0` 件** のまま、保護／キャッシュ枝 $O(1)$ スキップ・サブフォルダ均等ラウンドロビン・既知 `(size_bytes, mtime_ns)` 転送前 $O(1)$ スキップを 1 ティック 1 SSH 接続で完結。<br>・ローカル C ドライブ `100.0 GB` ハードフロア（`STORAGE_FLOOR_FREEZE`）を `ssh.exe` 起動前および書込直前で二重検査し、リモートユーザー名・ホームパス・私的 LAN / Tailscale CGNAT IP・秘密トークンを全文スクラブのうえ `runtime/managed_mods/reverie.rom.ssh_<alias>_<hash8>.aimod`（`"distribution_tier": "private_local"`）へ結晶化。 |
| **5-B: 自宅 LAN マルチ PC コンテキストメッシュ ＆ 軽量 `reverie-satellite`** | `src/reverie/senses/multi_pc_mesh.py`<br>`src/reverie/satellite/__init__.py`<br>`src/reverie/satellite/__main__.py`<br>`src/reverie/satellite/reverie_satellite.py` | ・`MultiPcMeshConfig`（`runtime/multi_pc_mesh.local.json`, Git 追跡外）を実装。`snapshot(include_secret=False)` で生 `satellite_shared_token` を絶対に API 露出せず `"token_configured": bool` のみ返却。<br>・`PcMonitorHubBridge` は厳格に読み取り専用の **`GET <pc_monitor_url>/api/state`**（No-Proxy ＆ No-Redirect）のみを発行し、OS マシンホスト名（`"host"`）を完全除去してクリーンなノード状態（`online`, `cpu_pct`, `gpu_util_pct`, `vram_*`, `disk_c_free_gb`, `activity_state`, `busy_defer_ssh`）へ正規化。<br>・ゲーム／高 GPU 負荷配慮連動（`defer_ssh_when_remote_busy=True`, `gpu_util >= 75%`）により、デスクトップ PC で 3D ゲーム・大規模推論中は当該ノードへの自動 SSH 走査を `deferred_remote_busy` で待機。<br>・純標準ライブラリ単一スクリプト `python -m reverie.satellite`（`< 15 MB` RAM）を実装。送信前にローカル `PrivacyFilter` ＆ `scrub_sensitive_text()` でパスワード管理・シークレット窓等をマスクしてから `POST /v1/mesh/satellite_heartbeat` へ Bearer 認証付き送信。 |
| **5-C: デーモン API 統合・Native GUI Tab 3/4・3D VRM 準備フック** | `src/reverie/server/daemon.py`<br>`src/reverie/memory/preference_profiler.py`<br>`src/reverie/avatar/avatar_service.py`<br>`src/reverie/ui_i18n.py`<br>`src/reverie/gui/native_gui.py` | ・`POST /v1/self_study/ssh_test`、`GET /v1/mesh/status`、`GET/POST /v1/mesh/config`、`POST /v1/mesh/satellite_heartbeat`、`GET /v1/avatar/vrm_meta` を追加し、`/v1/self_study/scan_once` と `/v1/self_study/forget_root` をローカル＋SSH 統合対応へ拡張。<br>・非ループバック隔離：全エンドポイントの厳格 Loopback `403` を無改変のまま、`POST /v1/mesh/satellite_heartbeat` のみを LAN/Loopback ピア限定・SHA-256 固定長定数時間 `hmac.compare_digest` Bearer 認証・`16 KiB` 上限・`Content-Type: application/json` 必須で独立処理。<br>・`handle_chat()` にマルチ PC メッシュ文脈を統合し、オフライン縮退時でも *"デスクトップPC今どんな状態？"* へ生ホスト名非露出のまま最新ノード状態を応答。<br>・`AvatarService.get_vrm_meta()` で Read-Only Path Jail 内の `.vrm`/`.glb` 存在確認＋`b"glTF"` マジックバイト検証を実装（外部 URL `0` 件・OS 絶対パス非露出）。<br>・`ui_i18n.py`（日英完全一致・簡体字 `0` 件）と `native_gui.py` を拡張し、Tab 3 に `[Local]`/`[SSH]` 統合一覧と **`[+ SSHリモート追加]`**（接続テスト付き）モーダル、Tab 4（`マルチPC・プライバシー`）に `pc-monitor :8090` ノード稼働テーブルを追加。 |
| **5-D: `v0.5.0` 更新・ドキュメント・`SETUP-REVERIE.bat`・Suite #15** | `pyproject.toml`, `src/reverie/__init__.py`<br>`scripts/export_public_repo.py`<br>`SETUP-REVERIE.bat`<br>`src/reverie/server/ui_hud.html`<br>`README.md`, `README.ja.md`<br>`docs/00_MASTER_ARCHITECTURE.md`<br>`docs/assets/reverie_core_architecture_overview.svg`<br>`tests/test_native_gui_and_i18n.py`<br>`tests/test_ssh_remote_study_and_multi_pc_mesh.py` | ・全バージョン表記を `v0.5.0` へ更新（公式キャッチコピー・一般 `C# Game / App SDK` 表記・SVG 純英語・HTML サイズ上限・純 ASCII＋CRLF `.bat` をすべて維持）。<br>・`SETUP-REVERIE.bat` の `self_study.example.json` テンプレートに `"remote_ssh_roots": []` を追加し、`runtime/multi_pc_mesh.example.json` 自動生成を追加。<br>・Suite #15（`tests/test_ssh_remote_study_and_multi_pc_mesh.py`、`6/6` 検証項目）を新規作成。 |

---

## 2. Tier-4 クロスモデル セキュリティ・並行性監査（`claude-opus-5-5-high` `plan` モード、`fallback=False`）

`claude-fleet`（`invoke_workers.py`）経由で **`claude-opus-5-5-high`（フォールバックなし・2/2 ワーカー完走）** による独立クロスモデル監査を実施し、指摘された P0/P1/P2 セキュリティ項目を全件ハードニング・回帰検証しました：

1. **PowerShell フォールバックの秘密ファイル・システム枝・ReparsePoint・プロバイダ検証強化（P0-1 / P1-3）**: `_build_powershell_readonly_payload` に `PSProvider.Name -eq 'FileSystem'` 必須化、ルートの `ReparsePoint` 拒否、`ProviderPath` 境界検査、`secret_patterns`（`-like` 照合）・`forbidden_extensions`・Windows システムプレフィックス除外を追加。
2. **Python リモートインスペクタの TOCTOU 低減 ＆ 相対パス内リモートユーザー名除去（P1-2 / P1-5）**: `_read_utf8` を `os.open(..., O_RDONLY | O_BINARY | O_NOFOLLOW)`＋`os.fstat` 検証へ強化し、`_scrub_remote_rel_path()` で `Users/<name>` / `home/<name>` セグメントを `<REMOTE_USER_HOME>` へ自動置換。
3. **`X-Forwarded-For` / `Forwarded` 複数同名ヘッダ全行検証（P1-1）**: `multi_pc_mesh.py:is_allowed_satellite_peer()` および `daemon.py:is_loopback_client()` の両方を `headers.get_all(...)` ベースへ改修し、複数行ヘッダによる迂回を構造的に遮断。
4. **Windows UNC / デバイスパスによる NTLM 漏えい事前防止 ＆ VRM Path Jail 強化（P1-3 / P2-9）**: `AvatarService._inspect_vrm_candidate()` において `is_symlink()` / `resolve()` 呼び出し前の文字列段階で `\\`・`//`・NUL・論理パス境界を即時拒否し、さらに `os.lstat` の `ReparsePoint`・`st_ino`/`st_dev` 一致・`st_nlink <= 1` を検証。
5. **No-Redirect オープナ・URL 検証・Bearer 認証オラクル防止・SSE 改行サニタイズ（C3 / P2-1 / P2-3 / P2-4 / P2-6 / P2-8）**:
   - `PcMonitorHubBridge` に `_NoRedirectHandler` を追加して 3xx リダイレクト経由の外部ホスト誘導を遮断し、`_validate_mesh_url()` で `0x7f`/空白/不正ポートを拒否。
   - `_handle_satellite_heartbeat()` で接続元 LAN 検証を先頭に配置し、`get_satellite_auth_state()` の単一ロック原子的取得・SHA-256 固定長ダイジェストによる定数時間 `hmac.compare_digest`・均一 `403`（`forbidden_satellite_auth`）応答へ統一。
   - `_handle_sse_stream()` の `evt_id` / `evt_name` から `\r`/`\n` を除去。

---

## 3. 全 15/15 回帰ゲート検証結果（`PYTHONIOENCODING=cp932`・`PYTHONUTF8` 未設定）

### 3.1 リソース・アセット・衛生不変条件
- **Native Partner GUI (`--headless-self-check`)**: 表示中 Private RAM **`30.3 MB`**（上限 `< 45 MB`・トレイ格納時 **`0 MB` 解放**）、Tab 3 `[Local]`/`[SSH]` 統合一覧および Tab 4 Multi-PC Mesh テーブル正常描画、日英リアルタイム切替 `< 50 ms`
- **単一ファイル HTML 上限**: `src/reverie/server/ui_avatar.html` = **`45,785 B` (`44.71 KB`)**（上限 `< 68 KB`）、`src/reverie/server/ui_hud.html` = **`44,417 B` (`43.38 KB`)**（上限 `< 62 KB`）、外部 URL **`0` 件**、簡体字混入 **`0` 件**
- **公開エクスポート衛生（Suite #12）**: **`4/4 PASS`**（OS ユーザー名・個人固有名詞・未注釈 RFC1918 LAN IP・簡体字混入すべて **`0` 件**、`SETUP-REVERIE.bat` 純 ASCII＋CRLF 確認済み）

### 3.2 全 15/15 テストスイート実行結果（計 `53/53` 検証項目）

| # | テストスイート | 所要時間 | 結果 |
| :-: | :--- | :-: | :---: |
| 01 | `tests/test_adaptive_presence_and_habits.py` | 1.28s | **PASS (3/3)** |
| 02 | `tests/test_approved_actions_and_cleanup_plan.py` | 2.00s | **PASS (3/3)** |
| 03 | `tests/test_avatar_stage_and_power_saver.py` | 2.28s | **PASS (5/5)** |
| 04 | `tests/test_daemon_and_sleep_e2e.py` | 9.34s | **PASS (2/2)** |
| 05 | `tests/test_dual_brain_async_and_callbacks.py` | 2.98s | **PASS (3/3)** |
| 06 | `tests/test_godot_csharp_sdk.py` (`.NET 8` 実ビルド) | 8.11s | **PASS (2/2)** |
| 07 | `tests/test_mod_governor_safety.py` | 0.96s | **PASS (2/2)** |
| 08 | `tests/test_native_gui_and_i18n.py` (Suite #13) | 28.61s | **PASS (5/5)** |
| 09 | `tests/test_oss_release_readiness.py` (Suite #12) | 14.24s | **PASS (4/4)** |
| 10 | `tests/test_privacy_and_policy.py` | 1.77s | **PASS (3/3)** |
| 11 | `tests/test_rom_study_and_disk_floor.py` (Suite #14) | 64.69s | **PASS (6/6)** |
| 12 | `tests/test_sensory_v05_bridge.py` | 1.78s | **PASS (3/3)** |
| 13 | `tests/test_ssh_remote_study_and_multi_pc_mesh.py` (Suite #15) | 46.90s | **PASS (6/6)** |
| 14 | `tests/test_tray_hotkeys_and_log_watcher.py` | 2.46s | **PASS (3/3)** |
| 15 | `tests/test_v06_streaming_and_preemption.py` | 4.58s | **PASS (3/3)** |
| — | **合計 (`15/15` スイート・`53/53` 検証項目)** | **192.0s** | **100% PASS** |
