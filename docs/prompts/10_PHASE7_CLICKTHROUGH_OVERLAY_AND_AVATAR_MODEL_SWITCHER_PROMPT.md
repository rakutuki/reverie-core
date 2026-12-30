# Phase 7 (`v0.7.0`): Win32 Per-Pixel Alpha Click-Through Desktop Mascot Overlay (`WS_EX_TRANSPARENT` + `Alt+Shift+L`) & First-Class 2.5D / Zero-CDN 3D VRM Multi-Model Switcher

## 0. Background & Mission

`reverie-core` **`v0.6.0`** (`9bab249`, `16/16` suites / `59/59` checks PASS) provides a 23 MB resident companion daemon (`:18090`) paired with `engram-kernel-ai` (`:18080`, 48 TOPS NPU) and `pc-monitor` (`:8090`), actively classifying and sharding thousands of files across three machines, answering with 2-stage FTS5+CJK recall, and emitting silent text-only study/activity murmurs (`murmur_observer`).

On the embodiment & daily desktop UX side, three practical user pain points remain:
1. **Windowed Browser Avatar vs. True Click-Through Desktop Mascot**:
   - Currently, the companion appears inside a browser/Edge `--app` window (`/avatar`). A standard browser window has window borders/background rect and **cannot pass OS mouse clicks through opaque character pixels** when locked, getting in the way of coding editors or 3D games.
2. **Opaque Model Switching ("How do I switch models?")**:
   - Switching character assets currently requires manually editing `runtime/avatar.local.json` (`assets_dir`) by hand; there is no multi-character catalog or 1-click GUI / tray switcher.
3. **Lightweight 2.5D Continuity Alongside Optional 3D VRM 1.0**:
   - Continuous 3D rendering can be heavy on laptop battery/iGPU, so **lightweight `2.5D Live2D-style layered rendering` (`layered_25d`) MUST remain a permanent first-class default**, while users can freely add and switch between multiple `2.5D` rigs, `2D procedural`, and local `3D VRM` (`.vrm` / `.glb`) models — with automatic fallback from `3D VRM` down to `2.5D (12 fps)` whenever a 3D game launches!

**Phase 7 (`reverie-core v0.7.0`)** completes the Phase 1–7 master architecture by delivering:

1. **Multi-Profile Avatar Catalog, 1-Click Model/Mode Switcher & On-Demand Zero-CDN WebGL2 VRM Runtime (`src/reverie/avatar/avatar_service.py`, `src/reverie/server/vrm_webgl_lite.js`, `ui_avatar.html`)**:
   - Supports multiple character profiles (`builtin_procedural`, `runtime/avatars/<profile_id>/`, plus user-registered external 2.5D layer folders or `.vrm`/`.glb` files via GUI file/folder picker -> gitignored `runtime/avatar.local.json`) with **`0` raw OS absolute paths exposed over HTTP**.
   - Extends `VALID_RENDER_MODES` to `("auto", "layered_25d", "procedural_2d", "vrm_3d")` where **`"auto"` continues to prioritize lightweight `"layered_25d"` first**, and `vrm_auto_downgrade_in_game=True` automatically steps `vrm_3d` down to `layered_25d (12 fps)` (or `procedural_2d 12 fps`) during 3D games (`IMMERSIVE_LOCK` / `detected_games`).
   - Serves a self-contained, zero-CDN vanilla WebGL2 VRM 0.x/1.0 renderer (`src/reverie/server/vrm_webgl_lite.js` via loopback `GET /v1/avatar/vrm_runtime.js`, **`0` external `http(s)://` URLs**) loaded **only** when `effective_mode === "vrm_3d"` (`0` WebGL context allocated in 2.5D/2D modes), driving 50 Hz 5-vowel (`aa/ih/ou/ee/oh`) morph-target lip-sync, blinking, emotion presets, and humanoid head/eye gaze!
2. **Win32 Per-Pixel Alpha Transparent Desktop Mascot Overlay & 100% OS Click-Through Lock (`src/reverie/overlay/win32_overlay.py`, `pythonw.exe -m reverie.overlay`)**:
   - Zero extra pip packages (`ctypes` `user32.dll` + `gdi32.dll` + `gdiplus.dll` + `UpdateLayeredWindow` `ULW_ALPHA`): true frameless 8-bit per-pixel alpha transparent desktop mascot (`< 35 MB` Private RAM visible -> **`0 MB`** when closed, **`ΔGDI == 0, ΔUSER == 0`**) compositing 2.5D Live2D-style PNG layers (50 Hz 5-vowel lip-sync, iris gaze, 2nd-order spring hair physics, outfits) or smooth GDI+ 2D procedural avatar + **Phase 6 `ambient_murmur` translucent speech bubble** directly on the Windows 11 desktop!
   - **Unlocked (`locked=False`)**: Left-drag anywhere on the mascot to reposition (persisted in `runtime/overlay.local.json`), mouse-wheel scale (`0.5x..1.6x`), click `[OK]` badge on murmur bubble to confirm (`POST /v1/murmurs/feedback`), right-click native menu for model/mode/outfit/lock controls.
   - **Locked (`locked=True`, toggled anywhere via `Alt+Shift+L`, GUI, tray, or chat)**: Applies Win32 **`WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`** via `SetWindowLongPtrW`, guaranteeing **100% OS-level mouse click/drag/wheel pass-through directly to underlying editors and games**, plus optional **hover ghost-fade** (`hover_fade_when_locked=True`, smoothly lowering `SourceConstantAlpha` `255 -> 72` when the cursor overlaps the locked mascot so code underneath stays readable!).

---

## 1. Non-Negotiable Hard Invariants & Subagent Quota Routing

1. **Zero Extra Python Dependencies (`stdlib + psutil` Only) & Handle/Memory Discipline**:
   - Add **`0` extra pip packages** to `.venv` or `pyproject.toml` (use Windows built-in `user32`, `gdi32`, `gdiplus` via 64-bit safe `ctypes`, and pure vanilla JS WebGL2 for `vrm_webgl_lite.js`).
   - Keep `ReverieDaemon` Private RAM **`< 60 MB`**, idle CPU **`< 0.5%`**, Native Partner GUI Private RAM **`< 45 MB`** open / **`0 MB`** closed (`close_ms < 100 ms` preserved), and `Win32MascotOverlay` Private RAM **`< 35 MB`** open / **`0 MB`** closed with **`ΔGDI == 0` and `ΔUSER == 0`** across repeated frame renders and window teardown!
2. **Strict Read-Only Asset Path Jail, Zero CDN & Zero-PII Public Hygiene (`GEMINI.md` §2.7)**:
   - Every registered model directory or `.vrm`/`.glb` path MUST block UNC/device paths (`\\...`, `//...`) at the string stage before any OS filesystem call (preventing SMB/NTLM leaks), block symlinks/junctions/reparse points (`os.lstat` + `FILE_ATTRIBUTE_REPARSE_POINT`), verify regular files via `os.fstat`, enforce `<= 64 MiB` cap and `b"glTF"` magic on `.vrm`/`.glb`, and **never** expose raw OS absolute paths or OS usernames in any HTTP JSON response (`GET /v1/avatar/catalog`, `GET /v1/avatar/state`, `GET /v1/overlay/status`).
   - Git-tracked files MUST contain **`0` OS usernames**, **`0` personal folder/character literals** (`_forbidden_literals()` in `scripts/export_public_repo.py`), **`0` unannotated RFC1918/CGNAT IPs**, **`0` external `http(s)://` URLs** inside `ui_avatar.html` / `ui_hud.html` / `vrm_webgl_lite.js`, and **`0` Simplified-Chinese leak characters** (`U+8F7D, U+6362, U+8BBE, U+8BCA, U+8FD0, U+5173, U+8BED, U+6001`).
   - Preserve standing front-door rules in `README.md`, `README.ja.md`, and pure-English `docs/assets/reverie_core_architecture_overview.svg`: keep official catchcopy verbatim, bump version to `v0.7.0`, keep general `C# Game / App SDK` wording (`0` front-door prose mentions of a specific game engine while keeping `./sdk/godot_csharp/` links intact), keep all `.bat` launchers (`SETUP-REVERIE.bat`, `OPEN-REVERIE-OVERLAY.bat`, etc.) pure ASCII + CRLF, and keep `ui_avatar.html < 68 KB` & `ui_hud.html < 62 KB`.
   - Leave `<WORKSPACE_ROOT>\engram-kernel-ai` and `<WORKSPACE_ROOT>\pc-monitor` **`0 bytes` untouched**, and **do NOT commit or push to GitHub during execution** (leave working tree uncommitted for independent audit).
3. **4-Tier Subagent Delegation (`GEMINI.md` §4)**:
   - Delegate disjoint module implementations / unit tests (Tier-3) via `claude-dispatcher` (`claude-sonnet-5-5-high` with Dual Quota Guard fallback) with strictly non-overlapping file ownership, and perform a Tier-4 security & Win32 handle-safety review (`claude-opus-5-5-high` in `plan` mode, with direct verification if fallback occurs) covering 64-bit `ctypes` pointer/handle types (`SetWindowLongPtrW`/`GetWindowLongPtrW` on x64), GDI/GDI+ object release (`DeleteObject`, `DeleteDC`, `GdipDeleteGraphics`, `GdipDisposeImage`), UNC/symlink Path Jail on external model registration, and GLB binary bounds checking in `vrm_webgl_lite.js`.

---

## 2. Step-by-Step Implementation Plan

### Track 7-A: Multi-Profile Avatar Catalog, 1-Click Switcher & Zero-CDN WebGL2 VRM Runtime (`src/reverie/avatar/avatar_service.py`, `src/reverie/server/vrm_webgl_lite.js`, `src/reverie/server/ui_avatar.html`, `src/reverie/server/daemon.py`)

1. **Multi-Profile Catalog & First-Class 2.5D Continuity (`src/reverie/avatar/avatar_service.py`)**:
   - Extend `VALID_RENDER_MODES = ("auto", "layered_25d", "procedural_2d", "vrm_3d")`.
   - Extend `AvatarConfig` (backward-compatible with existing `runtime/avatar.local.json`) with:
     - `active_profile: str = "auto"`
     - `vrm_auto_downgrade_in_game: bool = True`
   - **Profile Discovery & Registration (`runtime/avatar.local.json`)**:
     - Always expose `"builtin_procedural"` (`label="Built-in 2D Procedural"` / `"内蔵 2D プロシージャル"`, `has_layered_25d=False`, `has_vrm_3d=False`, `source_kind="builtin"`).
     - Legacy compatibility: if `assets_dir` or `vrm_model_path` or `runtime/avatars/layers` or `runtime/avatar.vrm` exists, expose it as profile `"default_local"`.
     - Auto-discover subdirectories under `runtime/avatars/<slug>/` (excluding `layers` if already mapped to `default_local`, or mapping `layers` cleanly) where each subdirectory may contain 2.5D layer PNGs (`02b_head_face.png`, etc. + optional `avatar_rig.json`) and/or a `.vrm`/`.glb` file.
     - Support user-registered external profiles persisted in gitignored `runtime/avatar.local.json` under `"profiles": { "<profile_id>": {"label": "...", "dir_path": "...", "vrm_file": "..."} }`:
       - `register_source(path: str | Path, *, label: str = "", profile_id: str = "", activate: bool = True) -> dict[str, Any]`:
         - Accepts either a **directory** (containing 2.5D layer PNGs and/or `.vrm`/`.glb` files) or a **direct `.vrm`/`.glb` file**!
         - Rejects UNC/device paths (`\\...`, `//...`), NUL/control chars, symlinks/junctions/reparse points, and protected system/credential directories (`C:\Windows`, `Program Files*`, `ProgramData`, `AppData`, `.ssh`, `.aws`, `.gnupg`).
         - Generates a clean PII-free `profile_id` (`^[a-z0-9][a-z0-9_-]{0,31}$`; strip/replace any segment matching OS usernames via `_os_username_set()` so OS usernames NEVER appear in `profile_id` or `label`!).
         - Verifies at least one valid 2.5D `head_face` PNG or valid `b"glTF"` `.vrm`/`.glb` (`<= 64 MiB`) exists inside the source, saves atomically to `runtime/avatar.local.json`, refreshes catalog, and optionally activates it!
       - `unregister_profile(profile_id: str) -> dict[str, Any]`: removes a user-registered entry from `avatar.local.json` without touching the user's source files on disk (`0 bytes` source mutation!).
   - **Smart Mode Resolution (`get_state`)**:
     - `"auto"` mode priority: **`"layered_25d"` first** (if active profile has 2.5D layers) -> `"vrm_3d"` second (if active profile is VRM-only and not in game power-saver) -> `"procedural_2d"` fallback!
     - Explicit `"vrm_3d"` mode: if active profile has `has_vrm_3d=True`, resolves to `"vrm_3d"` **unless** `power_saver_active and vrm_auto_downgrade_in_game`, in which case it steps down to `"layered_25d"` (if `has_layered_25d`) or `"procedural_2d"` with `"downgraded_from": "vrm_3d"` in `power_state`!
     - `resolve_active_vrm_bytes() -> tuple[bytes, str]`: reads the active profile's verified `.vrm`/`.glb` via `O_RDONLY` + `os.fstat` + `b"glTF"` magic check (`<= 64 MiB`), raising `FileNotFoundError` / `AvatarAssetSecurityError` otherwise.
2. **Daemon Avatar Catalog & VRM Endpoints (`src/reverie/server/daemon.py`, Loopback-Only)**:
   - `GET /v1/avatar/catalog`: returns `{status: "ok", active_profile, render_mode, effective_mode, vrm_auto_downgrade_in_game, profiles: [{profile_id, label, source_kind, has_layered_25d, has_vrm_3d, vrm_size_bytes, available_outfits}]}` (**zero raw filesystem paths**!).
   - `POST /v1/avatar/select`: updates `active_profile`, `render_mode`, `outfit`, `headdress`, `choker`, `vrm_auto_downgrade_in_game`, persists to `runtime/avatar.local.json`, broadcasts `"avatar_config_updated"` on SSE `event_bus`, and returns updated catalog + state.
   - `POST /v1/avatar/register_source` & `POST /v1/avatar/unregister_profile`: validates & updates registered profiles, broadcasts `"avatar_config_updated"`.
   - `GET /v1/avatar/vrm_model`: streams active profile's `.vrm`/`.glb` bytes (`model/gltf-binary`, `Cache-Control: no-store`).
   - `GET /v1/avatar/vrm_runtime.js`: serves `src/reverie/server/vrm_webgl_lite.js` (`application/javascript; charset=utf-8`, `0` external URLs).
3. **Zero-CDN On-Demand WebGL2 VRM 0.x/1.0 Renderer (`src/reverie/server/vrm_webgl_lite.js` + `src/reverie/server/ui_avatar.html < 68 KB`)**:
   - Author `src/reverie/server/vrm_webgl_lite.js` (pure standalone browser JS, `0` external URLs, `<= 36 KB`):
     - Parses binary GLB (`magic === 0x46546C67`, version `2`, JSON + BIN chunks) with strict typed-array bounds checks.
     - Builds node scene graph (TRS `translation`/`rotation` quaternion/`scale` or `matrix`), evaluates VRM 1.0 `VRMC_node_constraint` (`roll` / `aim` / `rotation` constraints if present), computes world & skin joint matrices (`skins`, `JOINTS_0`, `WEIGHTS_0`), applies morph `targets` (`POSITION`/`NORMAL` sparse or dense accessors), loads embedded textures (`bufferViews` -> `Blob` -> `createImageBitmap` with `UNPACK_FLIP_Y_WEBGL = false` per glTF 2.0 spec!), and renders with WebGL2 soft MToon-style directional + rim lighting on an alpha-transparent canvas (`gl.clearColor(0, 0, 0, 0)`).
     - Maps **VRM 1.0 (`extensions.VRMC_vrm`)** `expressions.preset` (`aa`, `ih`, `ou`, `ee`, `oh`, `blink`, `happy`, `relaxed`, `surprised`, `neutral`) and **VRM 0.x (`extensions.VRM`)** `blendShapeMaster.blendShapeGroups` (`a`, `i`, `u`, `e`, `o`, `blink`, `joy`, `fun`, `sorrow`) to morph target weights, driving real-time 50 Hz lip-sync from `tts_speech_chunk`, periodic natural blink, idle breathing + `humanoid` `head`/`neck`/`leftEye`/`rightEye` gaze tracking (`gaze_target_xy`), and cleanly disposes GPU buffers/textures/`WEBGL_lose_context` whenever switching back to `layered_25d` or `procedural_2d`!
   - Update `src/reverie/server/ui_avatar.html` (`< 68 KB`, `0` external URLs):
     - Add a compact **Profile & Render Mode (`Auto / 2.5D / 2D / 3D VRM`)** selector in the `/avatar` control drawer synced via `/v1/avatar/catalog`, `/v1/avatar/select`, and SSE `avatar_config_updated`, plus `?overlay=1` minimal chrome query support.

---

### Track 7-B: Win32 Per-Pixel Alpha Click-Through Desktop Mascot Overlay (`src/reverie/overlay/__init__.py`, `src/reverie/overlay/__main__.py`, `src/reverie/overlay/win32_overlay.py`)

1. **64-Bit Safe Win32 + GDI+ Layered Mascot Process (`python -m reverie.overlay`)**:
   - Strictly isolated on-demand process (`< 35 MB` Private RAM while open; **`0 MB`** when closed; single-instance Named Mutex `Local\ReverieMascotOverlayMutex`).
   - 64-bit safe `ctypes` bindings (`argtypes` and `restype` explicitly declared on **every** Win32 & GDI+ call — use `c_void_p` / `c_ssize_t` for `HWND`, `HDC`, `HBITMAP`, `HGDIOBJ`, `ULONG_PTR`, `LONG_PTR`, and `SetWindowLongPtrW`/`GetWindowLongPtrW` on 64-bit Windows!).
   - Creates a frameless top-most tool window:
     - `dwStyle = WS_POPUP | WS_VISIBLE` (or hidden when `offscreen_test_mode=True`)
     - `dwExStyle = WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW` (+ `WS_EX_TRANSPARENT | WS_EX_NOACTIVATE` whenever `locked == True`!)
   - **Per-Pixel Alpha Compositor (`UpdateLayeredWindow` with `ULW_ALPHA = 0x00000002`, `AC_SRC_OVER`, `AC_SRC_ALPHA`)**:
     - Allocates one reusable 32-bit top-down BGRA DIB section (`CreateDIBSection`, e.g. scaled canvas `base_w=300, base_h=440` * `scale`) and clears/draws via GDI+ `GdipCreateFromHDC`:
       - **2.5D Live2D-Style Layer Mode (`layered_25d`)**: Loads active profile's PNG layers via `GdipCreateBitmapFromStream` / `GdipCreateBitmapFromFile` (cached in memory per profile and disposed via `GdipDisposeImage` on profile switch/exit!), updates 2nd-order spring-damper hair angles (`side_l`, `side_r`, `back`), composites body/outfit/head/sclera/gaze-offset iris/blink lashes/50 Hz 5-vowel mouth (`06_mouth_{smile,open,i,u,e,o}.png` + jaw scale)/rotated hair/accessories smoothly!
       - **Procedural 2D Fallback Mode (`procedural_2d`)**: Draws a crisp anti-aliased GDI+ companion silhouette/face with animated 5-vowel mouth, blinking eyes, gaze tracking, and emotion accent badge so the overlay works out-of-the-box with `0` external image files!
       - **Phase 6 Murmur Speech Bubble (`ambient_murmur`)**: When an `ambient_murmur` SSE event arrives (TTL 12 s), renders a rounded semi-transparent dark-slate speech pill at the top of the overlay canvas with word-wrapped UTF-16 text (`GdipDrawString`) and, when `locked == False`, a clickable `[OK]` confirm chip!
     - Adaptive frame pacing: `30–50 fps` while actively speaking (`tts_speech_chunk` envelope active) or dragging, `15 fps` gentle idle breathing, and **`6–12 fps` / static idle** when `power_saver_active` (3D game running) so CPU usage stays `< 0.3%`!
2. **True OS-Level Click-Through Lock & Hover Ghost-Fade (`set_locked(locked: bool)`)**:
   - **`locked = True`**:
     - Reads `cur = GetWindowLongPtrW(hwnd, GWL_EXSTYLE)` and applies `SetWindowLongPtrW(hwnd, GWL_EXSTYLE, cur | WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE)` followed by `SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)`.
     - **Hover Ghost-Fade (`hover_fade_when_locked=True`)**: On a 100 ms timer, checks `GetCursorPos` against the mascot's non-empty character bounding box; if the cursor is inside while `locked=True`, smoothly lowers `SourceConstantAlpha` to `72` (`~28%` alpha) via `UpdateLayeredWindow` and restores `int(opacity * 255)` once the cursor moves away!
   - **`locked = False`**:
     - Strips `WS_EX_TRANSPARENT` from `GWL_EXSTYLE` + `SWP_FRAMECHANGED` so left-button drag (`WM_LBUTTONDOWN` / `WM_MOUSEMOVE` / `WM_LBUTTONUP`), mouse-wheel scaling (`WM_MOUSEWHEEL`, `0.5x..1.6x`), `[OK]` murmur confirmation click, and right-click context menu (`WM_CONTEXTMENU`: Lock Click-Through `Alt+Shift+L`, Profile submenu, Mode `2.5D / 2D / Open 3D VRM Window`, Outfit submenu, Hide Overlay) work immediately!
   - Subscribes to `:18090/v1/events/stream` on a daemon thread (using the **non-blocking raw socket `shutdown(SHUT_RDWR)` teardown pattern** from Phase 5.1 so closing/hiding the overlay completes in **`< 50 ms`** with zero freeze!) to react live to `tts_speech_chunk`, `ambient_murmur`, `overlay_state_updated`, `avatar_config_updated`, and `ui_prefs_updated`.
   - Implement `--headless-self-check` CLI flag on `python -m reverie.overlay --headless-self-check`: runs an offscreen `SourceConstantAlpha=0` verification (creating real Win32 `HWND`, rendering procedural + synthetic 2.5D PNG frames + murmur bubble, toggling `locked=False -> True -> False` and asserting `GWL_EXSTYLE & WS_EX_TRANSPARENT` bit state, measuring Private RAM `< 35 MB`, destroying window/GDI+ resources, and asserting `ΔGDI == 0` and `ΔUSER == 0`), printing a JSON summary and exiting `0`!

---

### Track 7-C: Global Hotkey `Alt+Shift+L`, Daemon Overlay Supervisor, Chat Commands & Native Partner GUI (`src/reverie/tray/win32_tray.py`, `src/reverie/server/daemon.py`, `src/reverie/gui/native_gui.py`, `src/reverie/ui_i18n.py`, `OPEN-REVERIE-OVERLAY.bat`)

1. **Daemon Overlay Config & Process Coordinator (`src/reverie/server/daemon.py`, `runtime/overlay.local.json`)**:
   - Thread-safe `OverlayConfig` persisted to gitignored `runtime/overlay.local.json`:
     `{enabled: false, locked: false, x: null, y: null, scale: 1.0, opacity: 0.96, hover_fade_when_locked: true}`.
   - Loopback-only endpoints:
     - `GET /v1/overlay/status`: returns `{status: "ok", running: bool, pid: int | null, config: OverlayConfig, effective_avatar_mode: str}` (`0` raw paths).
     - `POST /v1/overlay/config`: updates & persists `OverlayConfig`, broadcasts `"overlay_state_updated"` on SSE `event_bus`.
     - `POST /v1/overlay/action`: `{action: "open" | "close" | "toggle" | "lock" | "unlock" | "toggle_lock"}` — spawns `pythonw.exe -m reverie.overlay` (via helper `spawn_mascot_overlay` in `src/reverie/gui/__init__.py`) on `"open"`/`"toggle"` (or launches `/avatar?overlay=1` when `effective_mode == "vrm_3d"`), signals graceful shutdown on `"close"`, toggles `locked` and broadcasts `"overlay_state_updated"` on `"lock"`/`"unlock"`/`"toggle_lock"`!
     - Ensure `daemon.stop()` cleanly terminates any child overlay process it spawned.
2. **Global Hotkey `Alt+Shift+L` & Tray Menu (`src/reverie/tray/win32_tray.py`)**:
   - Add `Alt+Shift+L` (`toggle_overlay_lock`: `MOD_ALT | MOD_SHIFT`, `vk = ord('L')`) to `DEFAULT_HOTKEYS` (collision-safe: if already registered by another app, log & continue without crashing, identical to `Alt+Shift+R/Q/X/A`).
   - Update `Alt+Shift+A` / tray menu with localized commands:
     - `toggle_overlay`: JA `"透過マスコット表示 / 非表示 (Alt+Shift+A)"` / EN `"Show / Hide Desktop Mascot (Alt+Shift+A)"`
     - `toggle_overlay_lock`: JA `"マスコット貫通ロック切替 (Alt+Shift+L)"` / EN `"Toggle Mascot Click-Through Lock (Alt+Shift+L)"`
     - Keep `"2.5D / 3D アバターステージを開く"` (`open_avatar`) available for full WebGL2 VRM / OBS stage view!
3. **Conversational Avatar & Overlay Commands (`POST /v1/chat` -> `route="avatar_overlay_manage"`)**:
   - Allow natural JA/EN chat commands in `daemon.handle_chat()`:
     - *"透過オーバーレイを表示して"* / *"マスコットを出して"* -> opens overlay
     - *"オーバーレイを隠して"* / *"マスコットを閉じて"* -> closes overlay
     - *"オーバーレイをロックして"* / *"マウス貫通にして"* -> sets `locked=True`
     - *"オーバーレイのロックを解除して"* -> sets `locked=False`
     - *"2.5Dモードに切り替えて"* / *"3D VRMに切り替えて"* / *"2Dモードにして"* -> updates `render_mode` via `AvatarService` and broadcasts `avatar_config_updated`!
4. **Native Partner GUI Model Switcher & Overlay Controls (`src/reverie/gui/native_gui.py` + `src/reverie/ui_i18n.py`)**:
   - Maintain 100% `JA == EN` key parity (`0` Simplified-CN chars), `< 45 MB` RAM, and `< 100 ms` non-blocking SSE close!
   - Add a clear **「アバターモデル切替 ＆ 透過デスクトップマスコット」** section on Tab 1 (`相棒・プレゼンス`):
     - **モデル選択 (`Combobox`)** populated from `GET /v1/avatar/catalog` + **`[+ フォルダ追加]`** (`filedialog.askdirectory`) & **`[+ VRM追加]`** (`filedialog.askopenfilename(filetypes=[("VRM / glTF", "*.vrm *.glb")])`) buttons calling `POST /v1/avatar/register_source`!
     - **描画方式 (`Combobox` / Radio)**: `自動 (2.5D優先)` / `2.5D Live2D風` / `2D プロシージャル` / `3D VRM` + `[✓] ゲーム中は自動で 2.5D 省電力へ退避` checkbox!
     - **透過オーバーレイ制御**: **`[透過マスコット表示 / 非表示]`** button, **`[マウス貫通ロック (Alt+Shift+L)]`** toggle button/checkbox showing live `[LOCKED: マウス貫通中]` / `[UNLOCKED: 移動可]` badge, and `[✓] ロック中マウス接近で半透明化` checkbox!
   - Add pure-ASCII + CRLF launcher **`OPEN-REVERIE-OVERLAY.bat`** at repository root (`start "" "%PYW_EXE%" -m reverie.overlay %*`).

---

### Track 7-D: `v0.7.0` Release Hygiene, `export_public_repo.py` & Suite #17 (`17/17` Gate)

1. **Version & Public Export Sync (`0.7.0`)**:
   - Bump version to `0.7.0` in `pyproject.toml`, `src/reverie/__init__.py`, `SETUP-REVERIE.bat`, `src/reverie/server/ui_hud.html`, `README.md`, `README.ja.md`, `docs/00_MASTER_ARCHITECTURE.md` (mark Phase 7 `v0.7.0` complete once verified), and `docs/assets/reverie_core_architecture_overview.svg` (pure English).
   - Ensure `scripts/export_public_repo.py` exports `src/reverie/overlay/__init__.py`, `src/reverie/overlay/__main__.py`, `src/reverie/overlay/win32_overlay.py`, `src/reverie/server/vrm_webgl_lite.js`, `OPEN-REVERIE-OVERLAY.bat`, and `tests/test_clickthrough_overlay_and_model_switcher.py` with `0` violations, and verify `OPEN-REVERIE-OVERLAY.bat` is included in Suite #13's pure-ASCII + CRLF batch check.
2. **New Deterministic Test Suite #17 (`tests/test_clickthrough_overlay_and_model_switcher.py` — `6/6` Checks)**:
   - All tests silent & popup-free (`port=0`, `play_audio=False`, `withdraw=True`, `offscreen_test_mode=True` with `SourceConstantAlpha=0` so **zero** windows flash on the user's desktop!):
     1. **Check 1 — Multi-Profile Avatar Catalog, Path Jail & First-Class 2.5D Priority**: Create synthetic temp 2.5D layer profile (valid minimal PNG `02b_head_face.png`), synthetic VRM 1.0 profile (minimal valid binary GLB `b"glTF"` header + JSON `VRMC_vrm` expressions + BIN chunk), and mixed profile; verify `POST /v1/avatar/register_source` rejects UNC `\\server\share\a.vrm`, symlinks, `C:\Windows`, and corrupt non-`glTF` `.vrm` files while accepting valid folders/VRMs with OS-username-free `profile_id` and `0` raw paths in `GET /v1/avatar/catalog`; verify `"auto"` prioritizes `layered_25d` first and `vrm_auto_downgrade_in_game=True` downgrades `vrm_3d -> layered_25d (12 fps)` under `IMMERSIVE_LOCK`!
     2. **Check 2 — Zero-CDN WebGL2 VRM Runtime & `/v1/avatar/vrm_model` Streaming**: Verify `GET /v1/avatar/vrm_runtime.js` (`200 OK`, `0` external `http(s)://` URLs, valid JS syntax/exports for GLB `0x46546C67` & `VRMC_vrm` / `VRM` expressions) and `GET /v1/avatar/vrm_model` (`model/gltf-binary`, exact byte match with active profile's `.vrm`), plus `ui_avatar.html < 68 KB` & `ui_hud.html < 62 KB`.
     3. **Check 3 — Win32 Per-Pixel Alpha Mascot Overlay Offscreen Render & Zero Handle Leak**: Run `python -m reverie.overlay --headless-self-check` (and direct `Win32MascotOverlay(offscreen_test_mode=True)` over 40 render frames across `procedural_2d` + synthetic `layered_25d` PNGs + `ambient_murmur` speech bubble); assert Private RAM `< 35 MB`, non-blocking close `< 100 ms`, and **`ΔGDI == 0` & `ΔUSER == 0`**!
     4. **Check 4 — OS-Level Click-Through Lock (`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`) & Hover Ghost-Fade**: Verify `set_locked(True)` sets `(GetWindowLongPtrW(hwnd, GWL_EXSTYLE) & WS_EX_TRANSPARENT) != 0` and `(ex_style & WS_EX_NOACTIVATE) != 0`, hover overlap reduces `current_alpha` to `<= 80` and restores on cursor exit, and `set_locked(False)` clears `WS_EX_TRANSPARENT` immediately!
     5. **Check 5 — Daemon Overlay API, `Alt+Shift+L` Tray Dispatch & Conversational `/v1/chat` Switching**: Verify `POST /v1/overlay/action` (`lock` / `unlock` / `toggle_lock`), `Win32TraySupervisor(headless_dry_run=True)` `toggle_overlay_lock` (`Alt+Shift+L` spec), and `POST /v1/chat` (*"オーバーレイをロックして"*, *"3D VRMに切り替えて"*, *"2.5Dモードに戻して"* -> `route="avatar_overlay_manage"`) synchronize SSE events end-to-end!
     6. **Check 6 — Native GUI Switcher Widgets, Bilingual `ui_i18n` Parity, Pure-ASCII+CRLF `OPEN-REVERIE-OVERLAY.bat` & Suite #12 Clean Public Export (`4/4` PASS)**.
3. **Full 17/17 Regression Gate (`PYTHONIOENCODING=cp932`) & Audit Report**:
   - Refresh `.venv` editable install (`uv pip install -e . --no-deps`), run **all 17 test suites** under `PYTHONIOENCODING=cp932` (without `PYTHONUTF8`), verify `17/17` PASS (`65/65` checks), and write `docs/results/PHASE7_CLICKTHROUGH_OVERLAY_AND_MODEL_SWITCHER_AUDIT.md`.
