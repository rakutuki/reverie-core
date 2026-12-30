# Phase 4 (`v0.4.0`): Silent Read-Only Self-Study (`silent_observer_rom`), C: Drive `100.0 GB` Hard-Floor Memory Budget Guard (`STORAGE_FLOOR_FREEZE`), Passive Preference Profiler & Native GUI Memory Inspector

## 0. Background & Mission

`reverie-core` has reached **`v0.3.2`** (`13/13` suites PASS, zero-bloat `stdlib + psutil`, `~21–27 MB` resident Private RAM, `0.00%` idle CPU, 50 Hz 2.5D `/avatar` Stage, Win32 Tray residency, and zero-browser dark-slate **Native Partner GUI** with live `:18080` NPU boot progress and cross-synced `日本語 ⇄ English` UI). Its paired hippocampus microkernel **`engram-kernel-ai v0.7.1`** (`:18080`) provides 48 TOPS NPU `P0/P1/P2` 1-token preemption (`38.82 ms` `P2 -> P0` yield) and pure-data `.aimod` compilation.

**Phase 4 (`reverie-core v0.4.0`)** turns `reverie-core` into a **self-growing personal partner** that quietly studies user-whitelisted local folders in **strictly read-only mode** and learns user workflow habits/preferences during idle or silent observation windows — while **structurally guaranteeing that C: drive free space never drops below a configurable hard floor (default `100.0 GB`)** and keeping 100% of learned data isolated inside gitignored `runtime/`:

1. **`silent_observer_rom` Presence Mode (Zero-Interruption Silent Self-Study)**:
   - Adds `"silent_observer_rom"` to `VALID_PRESENCE_MODES`. Suppresses 100% of unsolicited proactive whispers, proposals, ambient TTS utterances, and turn-taking voice callbacks (`0` interruptions, while explicit user `POST /v1/chat` remains responsive), dedicating `IDLE_REVERIE` / `MICRO_PAUSE` slices (outside 3D game `IMMERSIVE_LOCK`) to `P2_BACKGROUND` read-only knowledge & preference accumulation.
2. **Two-Stage C: Drive Free-Space Hard-Floor Guard (`115.0 GB` Consolidate -> `100.0 GB` `STORAGE_FLOOR_FREEZE`)**:
   - Protects the user's Windows system/game drive (`C:\` plus the `runtime/` volume, taking the minimum free GB when `enforce_c_drive_floor=True`).
   - At `< disk_consolidate_free_gb` (default **`115.0 GB`**): transitions to `CONSOLIDATE`, compacting old `daily_journal` mods into monthly archives and purging expired `.trash/` entries.
   - At `< disk_min_free_gb` (default **`100.0 GB`**) OR when `vault_used_mb >= vault_budget_mb` (default **`2048.0 MB`**): activates **`storage_freeze_active = True` (`STORAGE_FLOOR_FREEZE`)**, physically halting **all** new ROM corpus crawls, sleep `.aimod` writes, and preference `.aimod` crystallizations (`0 bytes` newly written!) while keeping `P0` chat, voice, 2.5D avatar, and existing memory recall 100% online.
3. **Strict Read-Only Incremental Corpus Learner (`src/reverie/memory/rom_corpus_learner.py`)**:
   - Crawls **only** user-whitelisted directories in gitignored `runtime/self_study.local.json`, opening pure text/markdown/code files strictly read-only (`"rb"`), tracking `(size_bytes, mtime_ns, sha256_hex)` in `EpisodesDB` (`corpus_file_index`) for $O(1)$ unchanged-file skipping, scrubbing secrets via `scrub_sensitive_text()` across full chunks, and compiling `runtime/managed_mods/reverie.rom.<root_slug>.aimod` (`"authored_by": "reverie-core"`, `"lifecycle_tier": "rom_corpus"`, `"distribution_tier": "private_local"`) at `priority="p2"`.
4. **Passive User Habit & Preference Profiler + Right-to-Forget Memory Inspector (`src/reverie/memory/preference_profiler.py`, `src/reverie/gui/native_gui.py`)**:
   - Synthesizes non-invasive metadata (`episodes`, `presence_affinity`, `proposal_feedback`, active hours, recurring project/study topics — **zero keylogging, zero raw clipboard capture**) into `user_preference_profile` + `reverie.persona.user_preferences.aimod`, and upgrades **Native Partner GUI Tab 3 (`記憶・自己学習` / `Memory & Self-Study`)** with a live **C: `100.0 GB` Floor Headroom Meter**, Read-Only Study Folder Manager, `[今すぐ差分学習 / Scan Now]`, and 1-click **Selective Forget** controls.

---

## 1. Non-Negotiable Hard Invariants & Subagent Quota Routing

1. **Zero Extra Dependencies (`stdlib + psutil` Only)**:
   - Add **`0` extra pip packages** to `.venv` or `pyproject.toml`.
   - Keep `ReverieDaemon` resident Private RAM **`< 60 MB`** (target `~22–30 MB`) and idle CPU **`< 0.5%`**. Keep `native_gui.py` lightweight import isolation (`~20–35 MB` while open; **`0 MB` / process exits cleanly** when closed to tray).
2. **Strict Source Read-Only Guarantee & Public OSS vs. Private Vault Isolation (`GEMINI.md` §2.7)**:
   - `ReadOnlyCorpusLearner` MUST **never** create, modify, rename, lock, or touch timestamps of any file or directory inside `study_roots` (`0 bytes` source mutation).
   - Git-tracked files (`src/`, `sdk/`, `tests/`, `docs/`, `README*.md`, `*.bat`) MUST contain **`0` OS usernames**, **`0` personal folder/character literals** (`_forbidden_literals()` in `scripts/export_public_repo.py`), **`0` unannotated RFC1918 LAN IPs**, and **`0` Simplified-Chinese leak characters**. Use `<WORKSPACE_ROOT>` / `<REPO_ROOT>` / `<USER_HOME>` placeholders in docs and prompts.
   - Preserve standing front-door rules in `README.md`, `README.ja.md`, and pure-English `docs/assets/reverie_core_architecture_overview.svg`: keep official catchcopy (**「あなただけの本当の秘書、アシスタント、そして相棒を作ろう！」** / ***"Build a secretary, an assistant, and a partner truly your own."***), update version badge/pill to `v0.4.0`, and keep general `C# Game / App SDK` front-door wording (`0` front-door prose mentions of a specific game engine while keeping `./sdk/godot_csharp/` paths intact).
   - Keep `ui_avatar.html < 68 KB` and `ui_hud.html < 62 KB` with **`0` external `http(s)://` URLs**.
   - Leave `<WORKSPACE_ROOT>\engram-kernel-ai` untouched (`0 bytes` diff), and **do NOT commit or push to GitHub during execution** (leave local working tree uncommitted for independent audit).
3. **100% Backward Compatibility With Existing Suites `#01`–`#13` & Zero-Popup CI**:
   - **Critical `SystemTelemetry` Compatibility**: Keep `SystemTelemetry.__init__(self, managed_mods_dir, vault_budget_mb=512.0, disk_green_gb=30.0, disk_yellow_gb=15.0, disk_hard_floor_gb=0.0, enforce_c_drive_floor=False)` default constructor values so existing direct unit tests in `tests/test_mod_governor_safety.py` (`disk_free_gb_override=50.0 -> ABUNDANT`, `20.0 -> CONSOLIDATE`, `8.0 -> PRESSURE`) pass 100% untouched! Wire `SelfStudyConfig` (`disk_min_free_gb=100.0`, `disk_consolidate_free_gb=115.0`, `vault_budget_mb=2048.0`, `enforce_c_drive_floor=True`) through `ReverieDaemon`!
   - Keep `Win32TraySupervisor(..., enable_native_gui_menu=False)` canonical 10-item `MENU_COMMANDS` default untouched so Suite #10 passes 100% untouched.
   - All automated tests MUST run silently (`port=0`, `play_audio=False`, `root.withdraw()`, `0` browser spawns, `0` `CeVIO-*` voices) and survive Windows `cp932` pipes without `PYTHONUTF8=1`.
4. **4-Tier Subagent Delegation (`GEMINI.md` §4)**:
   - Follow `GEMINI.md` §4 strictly: delegate disjoint module implementations / unit tests (Tier-3) via `claude-dispatcher` (`claude-sonnet-5-5-high` with Dual Quota Guard automatic fallback) using **strictly non-overlapping file ownership**, and run a Tier-4 cross-model security/concurrency audit (`claude-opus-5-5-high` in `plan` mode, with direct `Gemini Neon` verification if fallback occurs) covering Read-Only Path Jail, symlink/device escapes, secret scrubbing, and `100.0 GB` hard-floor race conditions.

---

## 2. Step-by-Step Implementation Plan

### Track 4-A: `silent_observer_rom` Policy, `SelfStudyConfig` & C: Drive `100.0 GB` Hard-Floor Freeze (`src/reverie/config.py`, `src/reverie/memory/self_study_config.py`, `src/reverie/senses/system_telemetry.py`, `src/reverie/agency/proactive_gate.py`, `src/reverie/agency/dual_brain.py`)

1. **`silent_observer_rom` Presence Mode (`src/reverie/config.py`, `proactive_gate.py`, `dual_brain.py`)**:
   - Extend `VALID_PRESENCE_MODES` to `("strict_silence", "silent_observer_rom", "companion_chat", "adaptive_learned")`.
   - In `AdaptivePresenceEngine` (`proactive_gate.py`), `VoiceHudRelay`, and `TurnTakingCallbackGate` (`dual_brain.py`): treat `"silent_observer_rom"` identically to `"strict_silence"` for **outbound proactive output** (`0` proactive proposals/whispers, `0` proactive TTS, `0` background callback auto-speech; completed jobs stay queued/inspectable silently), while keeping explicit user-initiated `POST /v1/chat`, `screen_ask`, and manual actions 100% functional.
2. **Gitignored Local Self-Study & Disk-Floor Config (`src/reverie/memory/self_study_config.py`)**:
   - Create thread-safe `SelfStudyConfig` persisted atomically in `runtime/self_study.local.json` (falling back to defaults if absent; never tracked in Git):
     ```json
     {
       "enabled": false,
       "study_roots": [],
       "disk_min_free_gb": 100.0,
       "disk_consolidate_free_gb": 115.0,
       "vault_budget_mb": 2048.0,
       "enforce_c_drive_floor": true,
       "auto_study_on_idle": true,
       "max_file_kb": 512,
       "max_files_per_tick": 12,
       "allowed_extensions": [
         ".md", ".txt", ".rst", ".py", ".cs", ".ts", ".tsx", ".js",
         ".json", ".toml", ".yaml", ".yml", ".html", ".css", ".sql", ".gd"
       ]
     }
     ```
   - Validate all updates strictly: `0.0 <= disk_min_free_gb <= 10000.0`, `disk_consolidate_free_gb >= disk_min_free_gb` (auto-bumping `disk_consolidate_free_gb = max(disk_consolidate_free_gb, disk_min_free_gb)` if user lowers/raises floor), `16.0 <= vault_budget_mb <= 65536.0`, `1 <= max_file_kb <= 4096`, `1 <= max_files_per_tick <= 100`.
   - Validate every path added to `study_roots`: must exist as a directory, resolve realpath, reject filesystem root (`C:\` itself), Windows system directories (`C:\Windows`, `C:\Program Files*`, `%APPDATA%` browser credential dirs), and `reverie-core`'s own `runtime/` directory (preventing self-feedback loops!).
3. **Two-Stage Disk Hard-Floor Telemetry (`src/reverie/senses/system_telemetry.py`)**:
   - Extend `TelemetrySnapshot` with backward-compatible fields (with defaults):
     - `c_drive_free_gb: float = 0.0`
     - `effective_free_gb: float = 0.0`
     - `disk_hard_floor_gb: float = 0.0`
     - `disk_headroom_gb: float = 0.0`
     - `storage_freeze_active: bool = False`
     - `storage_freeze_reason: str = ""`
   - When `enforce_c_drive_floor` is `True` on Windows and `C:\` exists (and `disk_free_gb_override` is not explicitly injected), measure `shutil.disk_usage("C:\\").free / _GB` as `c_drive_free_gb` and set `effective_free_gb = min(disk_free_gb, c_drive_free_gb)` (when `disk_free_gb_override` IS passed in tests, set `effective_free_gb = float(disk_free_gb_override)` so deterministic unit tests control it cleanly!).
   - Tier & Freeze Evaluation:
     - If `(self.disk_hard_floor_gb > 0.0 and effective_free_gb < self.disk_hard_floor_gb)` or `vault_usage_ratio >= 1.0`:
       - `storage_freeze_active = True`
       - `storage_freeze_reason = "disk_below_hard_floor"` (or `"vault_budget_reached"`)
       - `storage_tier = "STORAGE_FLOOR_FREEZE"`
     - Else check `disk_yellow_gb` (`PRESSURE`) and `disk_green_gb` (`CONSOLIDATE` — wired to `disk_consolidate_free_gb`, e.g. `115.0 GB` when `SelfStudyConfig` is active!), else `ABUNDANT`.
   - Update `ModGovernor.evaluate_storage_and_govern()` and `plan_storage_cleanup()` so `"STORAGE_FLOOR_FREEZE"` triggers safe expired-trash cleanup / candidate planning (without creating new archive files that consume extra disk if `effective_free_gb < disk_hard_floor_gb`!), and update `SleepConsolidator.run_sleep_cycle()` to check `telemetry.sample()` before writing any staging/mod files when a telemetry provider or floor guard is attached, returning `{"status": "frozen_disk_floor", "storage_freeze_active": True, ...}` (`0 bytes` written) whenever `storage_freeze_active` is `True`.

---

### Track 4-B: Strictly Read-Only Incremental Corpus Learner (`src/reverie/memory/rom_corpus_learner.py`, `src/reverie/memory/episodes_db.py`)

1. **`EpisodesDB` Schema Additions (`src/reverie/memory/episodes_db.py`)**:
   - Add `corpus_file_index` table (idempotent `CREATE TABLE IF NOT EXISTS`):
     - `path_key TEXT PRIMARY KEY` (SHA-256 of normalized resolved path — avoids storing raw OS username paths in plain index keys!),
     - `root_slug TEXT NOT NULL`,
     - `rel_path TEXT NOT NULL` (relative to `study_root`, scrubbed),
     - `size_bytes INTEGER NOT NULL`,
     - `mtime_ns INTEGER NOT NULL`,
     - `content_sha256 TEXT NOT NULL`,
     - `mod_id TEXT NOT NULL`,
     - `excerpt_summary TEXT NOT NULL DEFAULT ''`,
     - `ingested_at REAL NOT NULL`.
   - Add `user_preference_profile` table:
     - `pref_key TEXT PRIMARY KEY` (e.g., `tool.primary_editor`, `schedule.peak_focus_window`, `topic.<slug>`, `presence.<app_exe>`),
     - `category TEXT NOT NULL` (`workflow`, `schedule`, `topic`, `interaction`),
     - `display_label TEXT NOT NULL`,
     - `pref_value TEXT NOT NULL`,
     - `confidence REAL NOT NULL DEFAULT 0.5`,
     - `evidence_count INTEGER NOT NULL DEFAULT 1`,
     - `pinned INTEGER NOT NULL DEFAULT 0`,
     - `updated_at REAL NOT NULL`.
   - Provide CRUD helpers: `upsert_corpus_file(...)`, `get_corpus_file(path_key)`, `list_corpus_files(root_slug=None, limit=200)`, `delete_corpus_root(root_slug)`, `upsert_preference(...)` (respecting `pinned == 1` so user-edited/pinned preferences are not overwritten!), `list_preferences(category=None)`, `delete_preference(pref_key)`, `clear_unpinned_preferences()`.
2. **Read-Only Security & Hygiene Guards (`ReadOnlyCorpusLearner`)**:
   - **Guard 1 (Path & Symlink Jail)**: Every candidate file's `resolve(strict=True)` path MUST satisfy `resolved.is_relative_to(resolved_study_root)`. Reject symlinks/junctions escaping `study_root`, Windows 8.3 shortname segments (`~1`), and reserved Windows device basenames (`CON`, `PRN`, `AUX`, `NUL`, `COM1..9`, `LPT1..9`).
   - **Guard 2 (Excluded Directories & Secret Filenames)**: Skip `.git`, `.hg`, `.svn`, `node_modules`, `.venv`, `venv`, `__pycache__`, `target`, `bin`, `obj`, `build`, `dist`, `runtime`, `.trash`, and any filename matching `.env*`, `*secret*`, `*credential*`, `*password*`, `*token*`, `id_rsa*`, `id_ed25519*`, `*.pem`, `*.key`, `*.pfx`, `*.kdbx`, `*.sqlite*`, `*.db*`.
   - **Guard 3 (Pure UTF-8 Text & Size Cap)**: Open strictly via `open(resolved, "rb")` (read-only!), cap read at `max_file_kb * 1024`, reject binary files containing NUL bytes (`b"\x00"` in first `8192 B`), decode UTF-8 safely.
   - **Guard 4 (Pre-Write Disk Hard-Floor Check & Full-Chunk Secret Scrubbing)**:
     - Re-sample `SystemTelemetry` immediately before processing a tick AND immediately before writing staging / `.aimod` output. If `storage_freeze_active` is `True`, abort immediately with `status="frozen_disk_floor"` and **`0` bytes written**.
     - Pass all extracted headings/text excerpts through `scrub_sensitive_text()` AND mask any occurrence of the local user home path (`Path.home()`) to `<USER_HOME>` before storing in `episodes.db` or staging Markdown!
3. **$O(1)$ Incremental Crawl & `P2_BACKGROUND` `.aimod` Crystallization**:
   - For each configured `study_root`:
     - Walk eligible files in deterministic order; if `(size_bytes, mtime_ns)` matches `corpus_file_index`, skip in $O(1)$ without hashing (`skipped_unchanged += 1`).
     - Process up to `max_files_per_tick` changed/new files per tick so background I/O stays feather-light.
     - Build a clean, secret-scrubbed Markdown knowledge digest (`runtime/rom_staging/<root_slug>.md`) summarizing each indexed document's relative path, headings, key technical symbols/terms, and scrubbed excerpt, then compile into `runtime/managed_mods/reverie.rom.<root_slug>.aimod` via `engram.compile_mod(..., priority="p2")` (with clean offline pure-data `.aimod` fallback when `:18080` is offline, and clean yield without index commit if `:18080` returns `preempted=True`!).
     - Stamp `ModGovernor.write_reverie_meta(..., mod_id=f"reverie.rom.{root_slug}", lifecycle_tier="rom_corpus", distribution_tier="private_local")`.

---

### Track 4-C: Passive User Habit & Preference Profiler (`src/reverie/memory/preference_profiler.py`)

1. **Zero-Invasion Behavioral Synthesis**:
   - Implement `PreferenceProfiler(db, engram, governor, telemetry, runtime_dir, managed_mods_dir)`.
   - `refresh_profile(crystallize_mod: bool = False) -> dict[str, Any]`:
     - Reads existing `episodes`, `presence_affinity`, `proposal_feedback`, `chat_turns`, and `corpus_file_index` from `EpisodesDB` (zero raw keystroke/clipboard capture).
     - Computes & upserts scrubbed preference facts into `user_preference_profile`:
       1. `workflow.top_apps`: Top foreground creative/dev applications by total dwell time (excluding privacy-shielded apps).
       2. `schedule.focus_peak_hours`: Top 2 active focus hour buckets (`HH:00-HH:59`).
       3. `interaction.app_presence_<app>`: Learned silence vs. companion preference from `presence_affinity` (`affinity_score >= 0.65` -> welcomes chat; `<= 0.35` -> prefers quiet focus).
       4. `topic.active_domains`: Top recurring `active_project` and `corpus_file_index` `root_slug` / glossary scopes.
     - When `crystallize_mod=True` and `telemetry.sample().storage_freeze_active is False`:
       - Compiles `runtime/managed_mods/reverie.persona.user_preferences.aimod` (`lifecycle_tier="preference_profile"`, `distribution_tier="private_local"`, `priority="p2"` with offline pure-data fallback).
2. **Right-to-Forget Operations**:
   - `forget_preference(pref_key)` deletes the row from `user_preference_profile` and refreshes/updates `reverie.persona.user_preferences.aimod` (or moves it to `.trash/` if `0` preferences remain).
   - `forget_study_root(root_path_or_slug)` removes the root from `SelfStudyConfig` (optional flag `remove_config=True`), deletes matching `corpus_file_index` rows, and safely moves `reverie.rom.<root_slug>.aimod` to `runtime/managed_mods/.trash/` via `ModGovernor.safe_trash_mod()`!

---

### Track 4-D: Daemon Background Hook, Loopback REST API & Native Partner GUI Inspector (`src/reverie/server/daemon.py`, `src/reverie/gui/native_gui.py`, `src/reverie/ui_i18n.py`, `src/reverie/server/ui_hud.html`)

1. **Daemon Integration & Loopback REST Endpoints (`src/reverie/server/daemon.py`)**:
   - Load `SelfStudyConfig` (`runtime/self_study.local.json`) in `ReverieDaemon.__init__`, synchronize `SystemTelemetry` thresholds (`disk_hard_floor_gb = self_study_cfg.disk_min_free_gb`, `disk_green_gb = max(config.disk_green_gb, self_study_cfg.disk_consolidate_free_gb)`, `vault_budget_mb = self_study_cfg.vault_budget_mb`, `enforce_c_drive_floor = self_study_cfg.enforce_c_drive_floor` when `self_study.local.json` exists or via live config),while ensuring default `ReverieConfig` in isolated temp-dir unit tests (`port=0` with no `self_study.local.json` override unless configured) never breaks Suites `#01`–`#13`!
     - **Important nuance**: On machines where actual `C:\` free space > `100.0 GB` (or when `SelfStudyConfig` defaults `disk_min_free_gb = 100.0`), verify whether any existing test in Suites `#01`–`#13` runs `SleepConsolidator` on a machine or mock with `< 100 GB`. To make Suites `#01`–`#13` 100% deterministic on **any** CI runner regardless of the runner's physical disk size, have `ReverieConfig` carry `enable_c_drive_floor_by_default: bool = False` in programmatic `ReverieConfig.from_runtime_dir(...)` test helpers UNLESS `self_study.local.json` exists or `reverie.cli` (`serve` / `tray`) starts the production daemon (where `disk_min_free_gb=100.0` and `enforce_c_drive_floor=True` are active out-of-the-box!), OR allow `POST /v1/self_study/config` to toggle/set `disk_min_free_gb` live! Document and test both paths cleanly.
   - During background loop ticks: when `(policy.presence_mode == "silent_observer_rom" or (self_study.enabled and self_study.auto_study_on_idle and fsm.current_state == "IDLE_REVERIE"))` and `fsm.current_state != "IMMERSIVE_LOCK"` and not `engram_game_active` and not `telemetry.sample().storage_freeze_active`: run at most 1 throttled `rom_corpus_learner.scan_once()` + `preference_profiler.refresh_profile()` slice every `>= 60 s`.
   - Expose loopback-only (`is_loopback_client` + `_prepare_early_reject` guarded) endpoints:
     - `GET /v1/self_study/status`: returns `config`, live `telemetry` (`c_drive_free_gb`, `effective_free_gb`, `disk_hard_floor_gb`, `disk_headroom_gb`, `storage_tier`, `storage_freeze_active`, `storage_freeze_reason`), per-root indexed file counts, `total_indexed_files`, and `last_scan_result`.
     - `GET /v1/self_study/config` & `POST /v1/self_study/config`: patch `enabled`, `disk_min_free_gb`, `disk_consolidate_free_gb`, `vault_budget_mb`, `enforce_c_drive_floor`, `add_root`, `remove_root`, `study_roots` -> persists `runtime/self_study.local.json`, updates `daemon.telemetry` live, publishes SSE `self_study_updated`.
     - `POST /v1/self_study/scan_once`: triggers one bounded read-only crawl + preference refresh (`force` optional, but **never** bypasses `storage_freeze_active` — hard floor `disk_min_free_gb` is non-bypassable!).
     - `POST /v1/self_study/forget_root`: forgets a `study_root` (`corpus_file_index` cleanup + moves `reverie.rom.<slug>.aimod` to `.trash/`).
     - `GET /v1/memory/preferences` & `POST /v1/memory/preferences/forget` (`{"pref_key": ...}` or `{"clear_all": true}`) & `POST /v1/memory/preferences/upsert` (allows user to pin/edit a preference).
2. **Native Partner GUI Upgrade (`src/reverie/gui/native_gui.py`, `src/reverie/ui_i18n.py`)**:
   - Maintain 100% `ja` / `en` key parity in `src/reverie/ui_i18n.py` (`0` Simplified-CN characters).
   - **Tab 1 (`相棒・プレゼンス` / `Partner & Presence`)**: Add 4th radio/option **`ROM自己学習 (応答なし)` / `Silent ROM Study`** (`silent_observer_rom`) to the Presence Mode selector (and localize in Win32 Tray menu when `enable_native_gui_menu=True`, keeping `enable_native_gui_menu=False` at 10 items!).
   - **Tab 3 (`記憶・自己学習` / `Memory & Self-Study`)**:
     - **C: Drive Hard-Floor Budget Card**: Shows live `C: 空き XXX.X GB / 保護下限 100.0 GB (余裕 +YYY.Y GB)` (`C: Free XXX.X GB / Hard Floor 100.0 GB (+YYY.Y GB headroom)`), color-coded status badge (`学習可能 / READY`, `整理推奨 / CONSOLIDATE`, `容量保護停止 / FLOOR FREEZE`), and inline spin/entry for `C: 空き下限 (GB) / Min Free (GB)` (default `100.0`) + `Vault上限 (MB) / Vault Cap (MB)` + `[設定保存 / Save Limits]`.
     - **Read-Only Self-Study Folders Card**: `[自動ROM学習を有効化 / Enable Auto ROM Study]` toggle, `study_roots` table, `[+ 学習フォルダ追加 (読み取り専用) / + Add Read-Only Folder]` (`filedialog.askdirectory`), `[忘却・除外 / Forget Root]`, and `[今すぐ差分学習 / Scan Now]`.
     - **Learned Preferences & Managed `.aimod` Inspector**: Compact list/sub-panel showing `user_preference_profile` items (`[選択項目を忘却 / Forget Selected]`) alongside `ModGovernor` managed `.aimod` entries (`rom_corpus`, `preference_profile`, `topic_memory`, `trash`/`restore`).
   - Update `ui_hud.html` (`< 62 KB`, `0` external URLs) Presence Mode dropdown to also include `silent_observer_rom` (`ROM自己学習 / Silent ROM`) so switching to `silent_observer_rom` from Native GUI or Tray renders accurately in `/hud`.

---

### Track 4-E: `SETUP-REVERIE.bat`, Docs (`v0.4.0`), Suite #14 & Full `14/14` Audit (`SETUP-REVERIE.bat`, `pyproject.toml`, `src/reverie/__init__.py`, `README.md`, `README.ja.md`, `tests/test_rom_study_and_disk_floor.py`)

1. **Setup Template & Version Bump (`v0.4.0`)**:
   - Bump version to `0.4.0` in `pyproject.toml` and `src/reverie/__init__.py`.
   - Update `SETUP-REVERIE.bat` (pure ASCII + CRLF `\r\n`) to generate `runtime/self_study.example.json` (with `"disk_min_free_gb": 100.0`, `"disk_consolidate_free_gb": 115.0`, `"vault_budget_mb": 2048.0`, `"enabled": false`, `"study_roots": []`) if not present.
   - Update `README.md`, `README.ja.md`, `docs/00_MASTER_ARCHITECTURE.md` (status column -> `完了 (v0.4.0)` upon completion), and `docs/assets/reverie_core_architecture_overview.svg` (`v0.4.0 · Apache-2.0`), preserving all front-door rules.
2. **Create Suite #14 (`tests/test_rom_study_and_disk_floor.py`, 5 deterministic zero-popup checks)**:
   - **Check 1 — Two-Stage C: Drive `100.0 GB` Hard-Floor Freeze**:
     - Configure `disk_min_free_gb=100.0`, `disk_consolidate_free_gb=115.0`.
     - Verify `disk_free_gb_override=150.0` -> `ABUNDANT` (`storage_freeze_active=False`, ROM `scan_once` & `run_sleep_cycle` succeed).
     - Verify `disk_free_gb_override=108.0` -> `CONSOLIDATE` (compacts old `daily_journal` mods while still above `100.0 GB`).
     - Verify `disk_free_gb_override=99.4` -> `STORAGE_FLOOR_FREEZE` (`storage_freeze_active=True`, `POST /v1/self_study/scan_once` and `POST /v1/sleep/trigger` both return `frozen_disk_floor` and write **`0` new files / `0` new bytes**, while `POST /v1/chat` still returns `200 OK`!).
   - **Check 2 — Strict Read-Only Source Invariance, Path Jail & Secret Scrubbing**:
     - Create an external temp study directory containing: (a) clean `.md` and `.py` files, (b) a `.md` file embedding `DB_PASSWORD=supersecret` and `AKIAIOSFODNN7EXAMPLE` and the current user home path, (c) a `.env` file, (d) a binary file with `\x00`, and (e) a symlink/path traversal attempt outside the root.
     - Record exact `(size, mtime_ns, sha256)` of every file in the source directory before scanning.
     - Run `POST /v1/self_study/scan_once` -> verify `.env`, binary file, and escaping link are rejected; compiled `reverie.rom.<slug>.aimod` exists in `runtime/managed_mods/` with `"distribution_tier": "private_local"` and contains **`0` raw secrets / `0` raw OS home paths**; **every single source file's `(size, mtime_ns, sha256)` is 100% bit-identical after scan**; and a second `scan_once` skips unchanged files in $O(1)$ (`processed_files == 0`, `skipped_unchanged >= 2`).
   - **Check 3 — `silent_observer_rom` Zero-Interruption & `P2 -> P0` Preemption Safety**:
     - Set `presence_mode="silent_observer_rom"` via `POST /v1/policy`. Verify proactive whispers and background audio callbacks are 100% suppressed while explicit `POST /v1/chat` works.
     - Simulate `:18080` returning `{"status": "preempted", "preempted": true}` during `compile_mod(priority="p2")` -> verify `ReadOnlyCorpusLearner` yields cleanly without exception and does NOT prematurely mark uncompiled files as ingested, succeeding cleanly on the next non-preempted tick.
   - **Check 4 — Passive Preference Profiler & Right-to-Forget (`forget_preference` & `forget_root`)**:
     - Populate synthetic episodes & `presence_affinity`, run `PreferenceProfiler.refresh_profile(crystallize_mod=True)`, verify `GET /v1/memory/preferences` returns structured habits and `reverie.persona.user_preferences.aimod` is created (`private_local`).
     - Test `POST /v1/memory/preferences/upsert` (`pinned=True`) survives refresh, `POST /v1/memory/preferences/forget` deletes the target preference, and `POST /v1/self_study/forget_root` moves `reverie.rom.<slug>.aimod` to `.trash/` and purges `corpus_file_index` entries.
   - **Check 5 — Headless Native GUI Tab 3, Bilingual Parity & OSS Clean Export**:
     - Verify `ui_i18n.py` `ja == en` key parity (`0` Simplified-CN chars), run `python -m reverie.gui --headless-self-check` verifying new Tab 3 Disk Floor & Self-Study controls (`< 45 MB` open, `0` popups), and run `tests/test_oss_release_readiness.py` (`4/4 PASS`).
3. **Full `14/14` Regression Gate & Audit Report**:
   - Execute all **`14/14` test suites** in `tests/` (`100% PASS`, including `PYTHONIOENCODING=cp932` pipe resilience and live `.NET 8` C# SDK build), verify live C: drive telemetry readout (`c_drive_free_gb`, `disk_min_free_gb=100.0`, `disk_headroom_gb`), confirm `.venv` has `0` extra packages and `<WORKSPACE_ROOT>\engram-kernel-ai` has `0 B` diff, and write **`docs/results/PHASE4_SILENT_ROM_STUDY_AND_DISK_FLOOR_AUDIT.md`** in Japanese (leave working tree uncommitted for independent review).
