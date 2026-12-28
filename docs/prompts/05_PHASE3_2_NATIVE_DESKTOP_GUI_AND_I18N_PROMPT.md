# Phase 3.2 (`v0.3.2`): Zero-Dependency Native Desktop Partner GUI (`tkinter/ttk`), Live Brain-Pairing & Boot Progress, `0 MB` Closed-to-Tray RAM Release & Cross-Synced `日本語 ⇄ English` UI (Native GUI + Tray + 2.5D `/avatar` Stage)

## 0. Background & Mission

Its paired microkernel runtime **`engram-kernel-ai v0.7.1`** (`Stage-23`, `35/35` suites PASS) now ships a zero-dependency dark-slate **Native Desktop Cockpit GUI** (`tkinter/ttk`, `~29 MB` while open, `0 MB` when closed to tray), `< 0.2 s` live NPU boot progress, client-disconnect log silencing, and 1-click **`日本語 ⇄ English`** switching.

**Phase 3.2 (`reverie-core v0.3.2`)** brings the exact same zero-bloat desktop experience and visual harmony to **`reverie-core`** (`:18090`), while preserving `reverie-core`'s signature **50 Hz 2.5D `/avatar` Stage** for smooth 26-layer spring-physics character rendering:

1. **Zero-Browser Default Startup & `0 MB` Closed UI Overhead**: Previously, `START-REVERIE-TRAY.bat` passed `--open-avatar` unconditionally, spawning a `150–300 MB` web browser on every tray launch and giving no native status window while `engram-kernel-ai (:18080)` was mid-boot (`~27 s` NPU load). Phase 3.2 introduces a sleek dark-slate **Native Desktop Partner GUI (`src/reverie/gui/native_gui.py`)** launched on demand in **`< 0.2 s`** (`~20–30 MB` Private RAM while open; **`0 MB` / process exits cleanly** when closed `[×]` back to system tray residency).
2. **Live 3-State Brain Pairing & Boot Progress Banner**: Immediately shows whether `:18090` is starting, waiting on `engram-kernel-ai (:18080)`'s NPU boot (`[起動中] Brain (:18080) NPU ロード中... 12.4秒`), paired online (`[連携稼働中] Brain: Intel(R) AI Boost · balanced`), or running in zero-NPU `[単体プレビュー / STANDALONE DEMO]` mode.
3. **Cross-Synced Live `日本語 ⇄ English` Switching Across Native GUI, System Tray & 2.5D `/avatar` Stage**: Auto-detects Windows OS locale on first launch (`ja` on Japanese Windows, `en` otherwise), persists `"lang"` in gitignored `runtime/ui_prefs.json`, and broadcasts language changes over `/v1/events/stream` SSE (`ui_prefs_updated`) so toggling `[日本語 | EN]` in either the Native GUI, the Tray menu, or the 2.5D `/avatar` Stage updates all open surfaces simultaneously in real time.

---

## 1. Non-Negotiable Hard Invariants

1. **Zero Extra Dependencies (`stdlib + psutil` Only)**:
   - Add **`0` extra pip packages** to `.venv` or `pyproject.toml` (`tkinter`, `tkinter.ttk`, `tkinter.filedialog`, `ctypes`, `locale`, `urllib.request`, `threading`, `queue`, `json` are 100% Python 3.13 stdlib, verified `TclVersion == 8.6`).
   - Resident daemon (`ReverieDaemon`) memory overhead when the Native GUI window is closed MUST remain at the ~27 MB zero-bloat baseline (`0` resident Tk objects inside the daemon process!).
2. **Zero-PII, Forbidden-Literal Hygiene & Standing README/SVG Rules**:
   - **Zero PII**: `0` OS usernames (`C:\Users\<USER>\...`), `0` personal folder/character literals (`_forbidden_personal_literals()` in `tests/test_oss_release_readiness.py` and `scripts/export_public_repo.py`), `0` unannotated private LAN IPs, and `0` Simplified-Chinese leak characters (`载`, `换`, `设`, `诊`, `运`, `关`, `语`, `态`). Use `<WORKSPACE_ROOT>` / `<REPO_ROOT>` in docs/prompts.
   - **Preserve Standing Front-Door Decisions**:
     - Keep official catchcopy: **「あなただけの本当の秘書、アシスタント、そして相棒を作ろう！」** / ***"Build a secretary, an assistant, and a partner truly your own."***
     - Keep pure-English `docs/assets/reverie_core_architecture_overview.svg` (update version pill to `v0.3.2 · Apache-2.0`), and keep **zero `Godot` front-door prose mentions** in `README.md`, `README.ja.md`, and the SVG (use general `C# Game / App SDK` / `C# ゲーム・アプリ連携 SDK` wording while keeping `./sdk/godot_csharp/` paths intact).
   - **HTML Size & Offline Caps (Suite #12 Check 2)**:
     - `src/reverie/server/ui_avatar.html` MUST remain **`< 68 KB`** with **`0` external `http(s)://` URLs**.
     - `src/reverie/server/ui_hud.html` MUST remain **`< 62 KB`** with **`0` external `http(s)://` URLs**.
   - **Do NOT push to GitHub during this run**: Leave local working tree uncommitted at completion for independent audit.
3. **100% Backward Compatibility With Existing Suites `#01`–`#12` & Zero-Popup CI**:
   - In `src/reverie/tray/win32_tray.py`, keep `MENU_COMMANDS` at its canonical 10 base items and preserve `Win32TraySupervisor(..., enable_native_gui_menu: bool = False)` default behavior so `tests/test_tray_hotkeys_and_log_watcher.py` (`assert len(menu_items) == 10` and `open_url_cb` receiving `/hud` and `/avatar`) passes 100% untouched; enable `enable_native_gui_menu=True` when launched by `reverie.cli tray`.
   - All automated tests MUST run with `root.withdraw()` (zero visible GUI flashes), `play_audio=False`, `0` browser spawns, `0` Windows registry writes, and `sys.stdout.reconfigure(encoding="utf-8", errors="replace")`.

---

## 2. Step-by-Step Implementation Plan

### Track 3.2-1: Brain-Pairing Boot State, Disconnect Log Hygiene & Shared Bilingual i18n (`src/reverie/ui_i18n.py`, `src/reverie/server/daemon.py`)

1. **Pure-Stdlib Bilingual Catalog & Preferences (`src/reverie/ui_i18n.py`)**:
   - Provide `STRINGS = {"ja": {...}, "en": {...}}` with strict key parity (`assert set(STRINGS["ja"]) == set(STRINGS["en"])`) and **`0` Simplified-CN characters**.
   - **`detect_default_ui_lang()`**: Inspect `ctypes.windll.kernel32.GetUserDefaultUILanguage()` on Windows (`(lang_id & 0x3FF) == 0x11` -> `"ja"`), falling back to `locale.getlocale()` -> `"ja"` if Japanese, else `"en"`.
   - **`load_ui_prefs(runtime_dir)` / `save_ui_prefs(runtime_dir, prefs)`**: Atomically read/write UTF-8 `{ "lang": "ja" | "en" }` in gitignored `runtime/ui_prefs.json` (never touching `runtime/avatar.local.json`).
2. **Live Brain-Pairing Readiness & `/v1/ui/prefs` SSE Sync (`src/reverie/server/daemon.py`)**:
   - Enhance `GET /health` and `GET /v1/status` (preserving every existing field!) with a non-blocking `brain_link` summary cached/probed from `engram_client` (`:18080/v1/status`, short timeout `<= 0.4 s` on background/cached status, never blocking `:18090` startup):
     - `brain_link_state`:
       - `"engram_loading"` when `:18080/v1/status` responds with `status == "starting"` or `ready is False` (forwarding `engram_startup_phase`, `engram_startup_elapsed_ms`),
       - `"paired_online"` when `:18080/v1/status` responds with `ready is True` (or `status == "ok"` without `ready=False`, forwarding `engram_device`, `engram_core_profile`),
       - `"standalone_demo"` when `:18080` is unreachable (`reverie-core` remains `status="ok"`, fully operable in offline demo/local policy mode).
   - Add loopback-guarded `GET /v1/ui/prefs` and `POST /v1/ui/prefs` (`{"lang": "ja" | "en"}`):
     - Validates `lang in ("ja", "en")`, saves `runtime/ui_prefs.json`, and publishes SSE event `ui_prefs_updated` (`{"lang": lang}`) to `/v1/events/stream` subscribers so Native GUI, Tray, `/avatar`, and `/hud` stay in sync!
   - **Client-Disconnect Log Hygiene**:
     - Override `handle_error` on `ReverieDaemon`'s `ThreadingHTTPServer` and guard response writers against `(BrokenPipeError, ConnectionResetError, ConnectionAbortedError)` (and `OSError` `winerror in (10053, 10054)`) so aborted polls or closed SSE streams produce **`0` traceback lines**.

---

### Track 3.2-2: Zero-Dependency Dark-Slate Native Desktop Partner GUI (`src/reverie/gui/__init__.py`, `src/reverie/gui/__main__.py`, `src/reverie/gui/native_gui.py`)

1. **Isolated On-Demand UI Process (`~20–30 MB` Open, `0 MB` Closed)**:
   - Implement `src/reverie/gui/native_gui.py` (runnable via `pythonw.exe -m reverie.gui` and `reverie gui` CLI subcommand).
   - **Lightweight Import Isolation**: Load `ui_i18n.py` directly without importing server/agency/SQLite modules into the GUI process, keeping GUI Private Working Set **`< 35 MB`** (target `~20–30 MB`).
   - Use `urllib.request.build_opener(urllib.request.ProxyHandler({}))` for all `http://127.0.0.1:18090` calls so proxy settings never interfere.
   - Enable Per-Monitor v2 High-DPI awareness via `ctypes`, and enforce a single open GUI window via Win32 Named Mutex (`Local\ReverieCoreNativeGui_v032`) + `FindWindowW` / `SetForegroundWindow` foreground activation on duplicate launch.
   - **Close-to-Tray (`0 MB` Release)**: Closing `[×]` (`WM_DELETE_WINDOW`) stops the background worker thread, destroys Tk, releases the mutex, and exits the GUI process (`sys.exit(0)`), leaving `ReverieDaemon` resident in the tray. Show footer note:
     - JA: `ウィンドウを閉じてもタスクトレイ常駐は継続します（UIメモリ 0 MB へ完全解放）`
     - EN: `Closing this window keeps Reverie resident in the system tray (frees 100% UI RAM)`
2. **Dark-Slate Visual Harmony (`engram-kernel-ai` Sibling Palette) & Non-Blocking Worker Queue**:
   - Match `engram-kernel-ai` `ek_gui.pyw` palette (`ttk.Style("clam")`): bg `#0B1120`, card `#162033`, field `#0F172A`, border `#334155`, text `#F8FAFC`, muted `#94A3B8`, Sky `#38BDF8`, Emerald `#34D399`, Amber `#FBBF24`, Violet `#C084FC`, Red `#F87171`.
   - Perform all HTTP calls on a background worker thread + `queue.Queue` + `root.after(150, ...)` so UI interactions and `[日本語 | EN]` switching never block (`< 16 ms` frame responsiveness).
3. **Top Status Header, 2.5D Avatar Launcher & `[日本語 | EN]` Live Switch**:
   - Opens in **`< 0.2 s`**.
   - **Live Status Pill & Boot Progress Bar**:
     - While `:18090` is booting OR `brain_link_state == "engram_loading"`: Amber badge **`起動中 / LOADING`** + animated progress bar (`Reverie 準備完了 · engram NPU ロード待ち... 11.8秒` / `Reverie Ready · Waiting for engram NPU boot... 11.8s`).
     - When `brain_link_state == "paired_online"`: Emerald badge **`連携稼働中 / PAIRED ONLINE`** (`:18090 · Brain: Intel(R) AI Boost · balanced`).
     - When `brain_link_state == "standalone_demo"`: Sky/Violet badge **`単体モード / STANDALONE`** (`:18090 · engram 未起動でも 50Hz 口パクデモ利用可`).
   - **Header Action Buttons**:
     - **`[🎭 2.5D アバターを開く / Open 2.5D Avatar]`**: Launches `http://127.0.0.1:18090/avatar` in frameless Edge `--app` window (with default browser fallback) on demand.
     - **`[日本語 | EN]`**: Switches all GUI tabs, labels, buttons, and status text in `< 50 ms`, saves `runtime/ui_prefs.json`, and calls `POST /v1/ui/prefs` so any open `/avatar` window switches languages live!
4. **4 Native Tabs Covering Partner Operations**:
   - **Tab 1 — `相棒・プレゼンス` / `Partner & Presence`**:
     - Presence Mode selector (`自動寄り添い (Adaptive)` / `対話モード (Companion)` / `集中サイレント (Strict Silence)`) -> `POST /v1/policy`,
     - Quick Chat box (`POST /v1/chat`) with async reply display,
     - Quick voice/avatar actions: `[50Hz 口パクデモ発話 / Test 50Hz Lip-Sync]` (`POST /v1/avatar/demo_utterance`), `[画面に質問 (Alt+Shift+Q) / Screen Ask]` (`POST /v1/sensory/screen_ask`), `[発話停止 (Alt+Shift+X) / Stop Speech]` (`POST /v1/sensory/stop_tts`),
     - 2.5D Avatar quick controls (`GET /v1/avatar/state`, `POST /v1/avatar/config` for emotion/outfit preview & 12 fps game power-saver status).
   - **Tab 2 — `裏調査・安全アクション` / `Async Jobs & Agency`**:
     - System-2 Dual-Brain background jobs list (`GET /v1/jobs`), enqueue research/log task (`POST /v1/jobs/enqueue`), cancel (`POST /v1/jobs/cancel`),
     - Proposals & Level-2 Approved Actions list (`GET /v1/proposals`, `GET /v1/actions`) with Approve / Rollback buttons (`POST /v1/actions/approve`, `POST /v1/actions/rollback`),
     - `BuildLogWatcher` watched logs (`GET /v1/senses/watched_logs`, `[ログを追加 / Add Log File]` picker -> `POST /v1/senses/watch_log`).
   - **Tab 3 — `記憶・Mod管理` / `Memory & Mods`**:
     - `ModGovernor` managed `.aimod` table (`GET /v1/mods/managed`, showing `private_local` tier), `[ゴミ箱へ移動 / Move to Trash]` (`POST /v1/mods/managed/trash`) & `[復元 / Restore]` (`POST /v1/mods/managed/restore`),
     - `[睡眠記憶結晶化を実行 / Run Sleep Consolidation]` (`POST /v1/sleep/trigger`) + Glossary quick add (`GET /v1/sensory/glossary`, `POST /v1/sensory/glossary/upsert`).
   - **Tab 4 — `プライバシー・診断` / `Privacy & Status`**:
     - Tunable Privacy status & TTL Temporary Unlock buttons (`15分 / 15m`, `60分 / 60m` -> `POST /v1/policy/privacy_unlock`, plus `[一時解錠を取消 / Revoke Unlocks]`),
     - Live resource & hotkey readout (`Resident RAM MB`, `:18080` Brain link, `Alt+Shift+R/Q/X/A` hotkey registration status) + optional `[Web HUD (/hud) を開く / Open Web HUD]` button.
5. **Headless Verification Flag (`python -m reverie.gui --headless-self-check`)**:
   - Runs withdrawn (`root.withdraw()`) against an ephemeral loopback mock/daemon simulating `engram_loading -> paired_online` and `standalone_demo`, tests `ja -> en -> ja` live toggle (`< 50 ms`), verifies Private RAM `< 45 MB`, and exits `0` with `0` popups.

---

### Track 3.2-3: 2.5D `/avatar` Stage & `/hud` Bilingual Sync + Smart Tray & Batch Launchers (`ui_avatar.html`, `ui_hud.html`, `win32_tray.py`, `cli.py`, `START-REVERIE-TRAY.bat`, `OPEN-REVERIE-GUI.bat`)

1. **2.5D Avatar Stage (`src/reverie/server/ui_avatar.html` — keep `< 68 KB`, `0` external URLs)**:
   - Add a compact `[日本語 | EN]` toggle pill in the stage overlay header:
     - Initializes language from `GET /v1/ui/prefs` (with `navigator.language` fallback),
     - Localizes all visible UI controls, emotion/outfit controls, `50Hz 口パクデモ発話 / Test 50Hz Lip-Sync Demo` button, 12 fps power-saver badge, and Brain link pill (`連携中 :18080` / `NPU起動中...` / `単体デモ`),
     - Clicking `[日本語 | EN]` calls `POST /v1/ui/prefs`, and listening to `/v1/events/stream` `ui_prefs_updated` updates `/avatar` live whenever the language is toggled from the Native GUI or System Tray!
   - Provide `launch_avatar_window(avatar_url)` helper (preferring frameless `msedge.exe --app=<avatar_url>` when available, falling back to `webbrowser.open`).
2. **Web Ambient HUD (`src/reverie/server/ui_hud.html` — keep `< 62 KB`, `0` external URLs)**:
   - Add matching `[日本語 | EN]` toggle + live `brain_link_state` loading/standalone banner, synced with `/v1/ui/prefs` & SSE `ui_prefs_updated`.
3. **Localized Tray Supervisor & Smart Startup (`src/reverie/tray/win32_tray.py`, `src/reverie/cli.py`)**:
   - Keep `Win32TraySupervisor(..., enable_native_gui_menu: bool = False)` default 100% compatible with Suite #10 (`10` items).
   - When `reverie.cli tray` runs (`enable_native_gui_menu=True`):
     - Localize all tray menu items & tray tooltip (`ja` / `en` from `ui_i18n.py`),
     - Tray double-click and top menu item (`Reverie 管理画面を開く` / `Open Reverie Control Panel`) spawn the **Native Desktop GUI (`pythonw.exe -m reverie.gui`)** (`0` browser RAM!),
     - Second menu item (`2.5D アバターステージを開く (/avatar)` / `Open 2.5D Avatar Stage (/avatar)`) opens `/avatar` via `launch_avatar_window`,
     - Include `表示言語: 日本語 ⇄ English` / `Language: English ⇄ 日本語` menu item broadcasting `/v1/ui/prefs`!
   - **Startup Flags on `reverie.cli tray` & `START-REVERIE-TRAY.bat`**:
     - Support `--open-gui` (new default for interactive `START-REVERIE-TRAY.bat`!), `--open-avatar` (optional flag when user also wants `/avatar` popped open at start), and `--minimized` (silent tray-only boot for Windows login autostart or background scripts; suppresses both GUI and browser popups).
     - Update `START-REVERIE-TRAY.bat` (pure ASCII + CRLF `\r\n`) to launch `-m reverie.cli tray --open-gui !REST!` by default (honoring `--minimized` if passed in `!REST!`) so double-clicking `START-REVERIE-TRAY.bat` opens the `< 0.2 s` Native GUI with `0` browser RAM!
     - Create `OPEN-REVERIE-GUI.bat` (pure ASCII + CRLF `\r\n`) to open the Native Partner GUI in 1 click anytime (auto-starting tray in background if `:18090` is not running).
     - Keep `PREVIEW-REVERIE-DEMO.bat` working unchanged for 1-click standalone 2.5D `/avatar` + 50 Hz lip-sync showcase!

---

### Track 3.2-4: Public Exporter, Docs (`v0.3.2`) & Suite #13 (`13/13` Suites PASS)

1. **Exporter & Documentation Updates**:
   - In `scripts/export_public_repo.py`, include `OPEN-REVERIE-GUI.bat` in `REQUIRED_RELEASE_FILES` and confirm `runtime/ui_prefs.json` remains excluded under `EXCLUDED_DIR_NAMES` (`"runtime"`).
   - Update `README.md`, `README.ja.md`, and `docs/assets/reverie_core_architecture_overview.svg` to `v0.3.2`, highlighting the **Zero-Browser Native Partner GUI (`~20–30 MB` open / `0 MB` closed to tray, live `:18080` NPU boot progress, and cross-synced `日本語 ⇄ English` UI across Native GUI, Tray & 2.5D `/avatar` Stage)**.
2. **Create Suite #13 (`tests/test_native_gui_and_i18n.py`, 5 deterministic zero-popup checks)**:
   - **Check 1**: `< 0.2 s` `:18090` status readiness, 3-state `brain_link_state` transition (`standalone_demo` -> `engram_loading` -> `paired_online` against an ephemeral mock `:18080`), and **`0` traceback lines** on intentionally aborted client sockets.
   - **Check 2**: `ui_i18n.py` key parity (`ja` == `en`), locale detection (`0x0411` / `0x0409`), `runtime/ui_prefs.json` atomic persistence, `POST /v1/ui/prefs` -> `/v1/events/stream` SSE `ui_prefs_updated` live delivery, **`0` Simplified-CN characters**, and pure ASCII+CRLF batch validation (`START-REVERIE-TRAY.bat`, `OPEN-REVERIE-GUI.bat`, `SETUP-REVERIE.bat`, `PREVIEW-REVERIE-DEMO.bat`).
   - **Check 3**: Headless Native GUI (`python -m reverie.gui --headless-self-check`) withdrawn lifecycle: `engram_loading -> paired_online` header transition, `< 50 ms` `ja -> en -> ja` live widget re-render, Private RAM **`< 45 MB`** while open, and clean exit (`exit_code == 0`, `0` lingering UI processes = `0 MB` closed RAM).
   - **Check 4**: `Win32TraySupervisor(enable_native_gui_menu=True, offscreen_window_only=True)` bilingual (`ja` / `en`) menu construction & `0` GDI/USER handle leaks + `ui_avatar.html < 68 KB` & `ui_hud.html < 62 KB` (`0` external URLs, `[日本語 | EN]` & `ui_prefs_updated` SSE hook present).
   - **Check 5**: Execute `tests/test_oss_release_readiness.py` (`4/4 PASS`, including temporary `export_public_repo.py` clean 1-commit export & `git log -p --all` zero-PII audit).
3. **Full `13/13` Regression Verification & Audit Report**:
   - Run all **`13/13` test suites** in `tests/` confirming `100% PASS` (including `.NET 8` C# SDK live build & 50 Hz lip-sync test and Suite #10 tray backwards compatibility), verify `runtime/avatar.local.json` and `.venv` package list are untouched, and write **`docs/results/PHASE3_2_NATIVE_GUI_AND_I18N_AUDIT.md`** in Japanese (leave local working tree uncommitted for independent review).
