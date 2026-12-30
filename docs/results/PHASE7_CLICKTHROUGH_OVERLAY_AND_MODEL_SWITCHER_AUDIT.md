# Phase 7 (`v0.7.0`) 監査レポート — Win32 ピクセル透過マウス貫通デスクトップマスコット ＆ 2.5D 第一級継続・ゼロ CDN WebGL2 3D VRM マルチモデル切替スイッチャー

## 1. 実装サマリ

`reverie-core v0.7.0` において、ブラウザ枠なし・追加依存ゼロで Windows 11 デスクトップ上に直接常駐し、ロック時に OS レベルで 100% マウスイベントを背後アプリ／3D ゲームへ貫通させる **Win32 ピクセル透過デスクトップマスコット・オーバーレイ（`WS_EX_TRANSPARENT` ＋ `Alt+Shift+L` ＋ ホバー半透明化）** と、軽量な **2.5D Live2D 風レイヤーを第一級既定のまま継続** しつつ複数の 2.5D フォルダ・2D プロシージャル・ローカル `.vrm`/`.glb` を 1 クリック登録・切替できる **マルチプロファイル・スイッチャー ＆ オンデマンド・ゼロ CDN WebGL2 VRM 0.x/1.0 ランタイム** を実装した。追加 pip 依存は **`0` 件**（Python 標準ライブラリ ＋ `psutil` のみ維持）。

### Track 7-A: マルチプロファイル・カタログ、1 クリック切替 ＆ ゼロ CDN WebGL2 VRM ランタイム
- **マルチプロファイル管理 ＆ 厳格な Read-Only Path Jail** (`src/reverie/avatar/avatar_service.py`, `src/reverie/avatar/__init__.py`):
  - `VALID_RENDER_MODES` を `("auto", "layered_25d", "procedural_2d", "vrm_3d")` へ拡張し、`AvatarConfig` へ `active_profile="auto"`・`vrm_auto_downgrade_in_game=True` を後方互換追加。
  - 常時利用可能な `"builtin_procedural"`、既存資産互換の `"default_local"`、`runtime/avatars/<slug>/` の自動検出、および GUI ダイアログ経由で `runtime/avatar.local.json` へ原子的永続化する外部登録プロファイル（`register_source` / `unregister_profile`、`0 bytes` ソース改変）を統合。
  - `"auto"` は軽量な **`"layered_25d"` を最優先** し、`vrm_3d` 選択時でも `IMMERSIVE_LOCK` または `detected_games` 検知時は `vrm_auto_downgrade_in_game=True` により自動で `layered_25d (12 fps)`（または `procedural_2d 12 fps`、`power_state.downgraded_from == "vrm_3d"`）へ省電力退避。
  - `GET /v1/avatar/catalog`・`GET /v1/avatar/state`・`GET /v1/avatar/vrm_meta`・`POST /v1/avatar/register_source` の全レスポンスで生 OS パスおよび OS ユーザー名露出 **`0` 件**。
- **オンデマンド・ゼロ CDN WebGL2 VRM 0.x/1.0 ランタイム** (`src/reverie/server/vrm_webgl_lite.js` = **`35,333 B`** / `34.5 KB` `<= 36 KB`, 外部 URL **`0` 件**):
  - `parseGlb()` / `readAccessor()` による厳格な境界検査付きバイナリ GLB パース（64 MiB 割当上限・sparse 境界検査・反復ノード走査・スキンジョイント数上限）。
  - VRM 1.0（`VRMC_vrm` `expressions.preset` ＋ `VRMC_node_constraint`）および VRM 0.x（`VRM` `blendShapeMaster.blendShapeGroups`）双方の 5 母音 50 Hz リップシンク・瞬き・感情プリセット・頭部／視線ボーン追従・ソフト MToon 風シェーディング、`UNPACK_FLIP_Y_WEBGL = false` テクスチャ読込、`dispose()` による完全 GPU 解放＋`WEBGL_lose_context` を実装。
  - `src/reverie/server/ui_avatar.html`（**`56,232 B`** / `54.9 KB` `< 68 KB`, 外部 URL **`0` 件**）: プロファイル (`#selProfile`)・描画モード (`#selMode`) スイッチャー、`?overlay=1` 透過ミニマル表示、SSE `avatar_config_updated` 同期、`mode === "vrm_3d"` 時のみ `/v1/avatar/vrm_runtime.js` を遅延ロード（2.5D/2D 利用時は WebGL コンテキスト生成 `0`）。

### Track 7-B: Win32 ピクセル単位アルファ透過デスクトップマスコット・オーバーレイ
- **新規パッケージ**: `src/reverie/overlay/__init__.py`, `src/reverie/overlay/__main__.py`, `src/reverie/overlay/win32_overlay.py`
  - 64-bit 安全な `ctypes` バインディング（全 Win32 / GDI+ 関数に `argtypes` / `restype` 明示、`GetWindowLongPtrW` / `SetWindowLongPtrW` 使用）＋ `UpdateLayeredWindow` (`ULW_ALPHA`, `AC_SRC_OVER`, `AC_SRC_ALPHA`) によるフレームレス 8-bit 透過マスコット。
  - 単一再利用 32-bit BGRA DIB ＋ GDI+ により 2.5D レイヤー（50 Hz 5 母音口パク・虹彩視線・2 次バネ髪揺れ・衣装）または内蔵プロシージャル 2D ＋ Phase 6 `ambient_murmur` 半透明吹き出し（アンロック時は `[OK]` クリック確認対応）を描画。
  - ロック時（`set_locked(True)`）は `WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE` を動的適用し、OS レベルの 100% マウス貫通とホバー半透明退避（`alpha 245 -> 72`）を実現。
  - 生ソケット `shutdown(SHUT_RDWR)` による非ブロッキング SSE クローズと厳格なハンドル解放を実装し、`--headless-self-check` で **Private RAM `19.19 MB`（`< 35 MB`）、クローズ `1.35 ms`（`< 100 ms`）、`ΔGDI == 0`、`ΔUSER == 0`** を実測確認。

### Track 7-C / 7-D: デーモン監督・`Alt+Shift+L` トレイ・会話切替・Native GUI・`v0.7.0` リリース衛生
- **デーモン API ＆ 会話切替** (`src/reverie/server/daemon.py`, `src/reverie/gui/__init__.py`):
  - `GET /v1/avatar/catalog`, `GET /v1/avatar/vrm_model`, `GET /v1/avatar/vrm_runtime.js`, `POST /v1/avatar/select`, `POST /v1/avatar/register_source`, `POST /v1/avatar/unregister_profile`, `GET /v1/overlay/status`, `POST /v1/overlay/config`, `POST /v1/overlay/action` を Loopback 限定で実装。
  - `POST /v1/chat` に自然言語のアバター／オーバーレイ制御（`route="avatar_overlay_manage"`）を追加。`daemon.stop()` 時に子オーバーレイプロセスを安全終了。
- **グローバルホットキー ＆ トレイ** (`src/reverie/tray/win32_tray.py`): `Alt+Shift+L`（`toggle_overlay_lock`）を衝突安全登録へ追加し、日英トレイメニューへ透過マスコット表示切替・貫通ロック切替を統合。
- **Native Partner GUI ＆ 起動ランチャー** (`src/reverie/gui/native_gui.py`, `src/reverie/ui_i18n.py`, `OPEN-REVERIE-OVERLAY.bat`):
  - Tab 1 にモデル選択・`[+ フォルダ追加]`・`[+ VRM追加]`・描画方式・ゲーム時自動 2.5D 退避・透過マスコット表示／貫通ロック／ホバー半透明化制御を追加。さらに独立実機監査で `close()` を単一 Tcl ルート `destroy .` 一括破棄（160 ウィジェットのボトムアップ破棄カスケード回避、`ΔGDI == 0 / ΔUSER == 0`）へ、`apply_language()` を直接 `tk.call(..., "configure", "-text", ...)` 呼び出し＋GC 一時抑制へ最適化し、高負荷並列推論中も安定して Private RAM **`30.6〜32.1 MB`** `< 45 MB`、クローズ **`14.80 ms`** `< 100 ms`、日英切替 `28.52 ms` / `17.63 ms` `< 50 ms` を維持。
  - 純 ASCII + CRLF の `OPEN-REVERIE-OVERLAY.bat` を追加し、`scripts/export_public_repo.py`・`SETUP-REVERIE.bat`・`README.md`・`README.ja.md`・`docs/00_MASTER_ARCHITECTURE.md`・`docs/assets/reverie_core_architecture_overview.svg`・`ui_hud.html`（`45.0 KB` `< 62 KB`）を `v0.7.0` へ統一。

---

## 2. Tier-4 セキュリティ・並行性・Win32 ハンドル安全性監査

独立読み取り監査＋直接最終精査により検出された **全 13 件（HIGH 3・MEDIUM 5・LOW 5）** をすべて修正・再検証済み（残存 CRITICAL / HIGH / MEDIUM = **`0` 件**）：

| 監査観点 | 結果 | 実施した強化・検証内容 |
| :--- | :---: | :--- |
| 64-bit Win32 / GDI+ ハンドル安全性 ＆ スレッド終了 | **PASS** | 全 Win32 / GDI+ 関数に 64-bit 安全 `argtypes`/`restype` 明示。クロススレッド `close()` 時も `run()` の `finally` 側でオーナースレッド上の `HWND`/DIB/GDI+ 解放・Mutex 解放を必ず実行するよう強化。`acquire_single_instance_mutex()` の API 保持と `init_window()` 部分失敗時ロールバックを追加。実測 **`ΔGDI == 0, ΔUSER == 0`**。 |
| 外部モデル登録 Read-Only Path Jail ＆ PII 遮断 | **PASS** | 文字列段階での UNC／デバイスパス・Windows ADS (`:`) 遮断、親ディレクトリ階層を含むシンボリックリンク／NTFS ジャンクション（`FILE_ATTRIBUTE_REPARSE_POINT`）拒否、保護領域遮断、`os.fstat` 単一オープン＋`b"glTF"` マジック＋`<= 64 MiB` 検証を実装。`404` / `403` 例外経路を含む全 HTTP レスポンスへ `scrub_text_and_home()` を適用し、生パス・OS ユーザー名・ブラウザ実行ファイルパス露出 **`0` 件** を確認。 |
| WebGL2 GLB 境界検査・DoS 耐性 ＆ GPU 解放 | **PASS** | `readAccessor()` に `Number.isSafeInteger`・最大 1,677 万要素 / 64 MiB 割当上限・`count === 0` 時オフセット検査を追加。`_loadNodes()` をスタック反復走査＋ノード上限 65,536 へ置換し、`_loadSkins()` ジョイント数上限、`loadFromUrl()` のプロトコル相対 `//` 拒否、`dispose()` 完全解放＋`WEBGL_lose_context` を確認。 |
| デーモン・オーバーレイ子プロセス並行性管理 | **PASS** | `open` 競合・`stop()` 同時実行時の孤児プロセス防止チェック、SSE `overlay_shutdown` 後の `0.25s` 猶予待機、`kill()` 後 `wait()` による確実な回収、`overlay/config` での `bool` 座標拒否を実装。 |
| ゼロ PII・ゼロ CDN・簡体字 0 件・隣接リポジトリ非汚染 | **PASS** | `scripts/export_public_repo.py` クリーン公開エクスポート違反 **`0` 件**、全 `.bat` 純 ASCII + CRLF、全 HTML/JS 外部 URL **`0` 件**、簡体字リーク **`0` 件**、`engram-kernel-ai` 変更 **`0 bytes`**。 |

---

## 3. 全 17 スイート検証結果（`PYTHONIOENCODING=cp932`、`PYTHONUTF8` 未設定）

- **合計**: **17 / 17 スイート PASS（65 / 65 チェック PASS）**
- **新規 Suite #17** (`tests/test_clickthrough_overlay_and_model_switcher.py`): **6 / 6 PASS**
  - Check 1: マルチプロファイルカタログ・Path Jail（UNC / NTFS ジャンクション / `C:\Windows` / 破損 VRM 拒否）・OS ユーザー名除去・`"auto"` 2.5D 最優先・`IMMERSIVE_LOCK` 時 `vrm_3d -> layered_25d (12 fps)` 自動退避・`unregister_profile` 非破壊確認
  - Check 2: ゼロ CDN VRM ランタイム（`34.5 KB` `<= 36 KB`）・`/v1/avatar/vrm_model` バイト完全一致・HTML サイズ＆外部 URL `0` 件確認（`ui_avatar.html` `54.9 KB`, `ui_hud.html` `45.0 KB`）
  - Check 3: `python -m reverie.overlay --headless-self-check` ＋ インプロセス 40 フレーム（2D / 2.5D PNG / 実況吹き出し）描画（Private RAM **`19.19 MB`**、クローズ **`1.35 ms`**、**`ΔGDI == 0, ΔUSER == 0`**）
  - Check 4: `set_locked(True/False)` による `WS_EX_TRANSPARENT | WS_EX_NOACTIVATE` ビット検証 ＆ ホバー半透明化（`<= 80` → 離脱時 `>= 200` 復帰）
  - Check 5: デーモンオーバーレイ API・`Alt+Shift+L` トレイホットキー・`/v1/chat`（`route="avatar_overlay_manage"`）＆ SSE 双方向同期
  - Check 6: Native GUI Phase 7 ウィジェット構築・日英 `ui_i18n` キー一致・`OPEN-REVERIE-OVERLAY.bat` 純 ASCII + CRLF・簡体字 `0` 件・Suite #12 クリーン公開エクスポート（`4/4 PASS`）
