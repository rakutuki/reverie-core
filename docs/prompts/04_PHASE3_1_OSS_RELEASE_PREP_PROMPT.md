# Phase 3.1 (`v0.3.1` Public Beta): One-Click `SETUP-REVERIE.bat`, Standalone Avatar Demo Mode, Bilingual README & Zero-PII Clean Public Git Export

## 0. Background & Mission

`reverie-core` has completed **Phase 3 (`v0.3.0`, `9cf83b9`, annotated tag `v0.3.0`)** with **11/11 deterministic suites (32 checks) PASS**, `26.65 MB` Private RAM, `0.00%` idle CPU, Generic 2.5D Live2D-style Avatar Stage (`/avatar`), Zero-Console Win32 Tray (`START-REVERIE-TRAY.bat`), Incremental `BuildLogWatcher`, and single-file Godot 4 C# SDK (`ReveriePartnerClient.cs`), paired with upstream **`engram-kernel-ai v0.6.0` (`1da0390`) / `v0.7.0`**.

An independent pre-release audit of `reverie-core v0.3.0` confirmed that runtime code (`src/`, `sdk/`, `tests/`, `START-REVERIE-TRAY.bat`) is 100% free of personal paths and personal character names, while identifying the remaining tasks needed before pushing to public GitHub:

1. Scrubbing the remaining `50` occurrences of the developer's Windows OS username (`C:\Users\<USER>\hermes_workspace\...`) from tracked documentation files (`GEMINI.md` and `docs/prompts/01..03_*.md`) and providing a non-destructive clean public Git exporter whose `git log -p --all` contains **0** historical OS username leaks.

2. Adding a one-click **`SETUP-REVERIE.bat`** + **`PREVIEW-REVERIE-DEMO.bat`** (allowing a brand-new GitHub visitor to launch `/avatar` and `/ui` with procedural 2D avatar + deterministic demo lip-sync/chat **even before `engram-kernel-ai :18080` is installed**, while automatically connecting to `:18080` as soon as it comes online!).

3. Adding **`LICENSE` (`Apache-2.0`)** and refreshing **`README.md` (English)** + **`README.ja.md` (Japanese)** for global + Japanese OSS release.

Follow **`GEMINI.md` §4 (4-Tier Quota-Saving Subagent Routing Policy)** throughout execution.

## 1. Non-Negotiable Hard Invariants

1. **Zero Upstream Mutation & Zero Extra Dependencies**:

   * Modify **0 bytes** in `engram-kernel-ai`.

   * Keep runtime dependencies strictly **`stdlib + psutil` ONLY** (`0` extra pip/npm/NuGet packages).

   * Never delete or overwrite an existing `.venv` when `SETUP-REVERIE.bat` runs in default or `--verify-only` mode.

2. **Non-Destructive Local Git History**:

   * **NEVER rewrite history on local `main`** (`git filter-repo` / `git filter-branch` / `git reset` on `main` are forbidden) — preserve `v0.1.0`, `v0.2.0`, and `v0.3.0` tags untouched.

   * Use `scripts/export_public_repo.py` to export a clean single-commit public staging Git repository and audit `git log -p --all` on the exported repository.

3. **OSS Public/Private Isolation & Silent Zero-Popup Testing**:

   * Maintain `0` hardcoded personal archive folder names, `0` personal character names, `0` OS usernames, and `0` real private LAN IPs across ALL tracked files (`git ls-files`), including `GEMINI.md` and `docs/prompts/*.md`!

   * All tests execute with `port=0`, `play_audio=False`, `0` browser/UI popups, `0` `CeVIO-*` references, `0` `HKCU\...\Run` writes, `ui_hud.html < 62 KB` (`0` external URLs), and `ui_avatar.html < 68 KB` (`0` external URLs).

## 2. Step-by-Step Implementation Plan

### Track 3.1-A: One-Click `SETUP-REVERIE.bat` & Zero-Barrier Standalone Preview (`SETUP-REVERIE.bat`, `PREVIEW-REVERIE-DEMO.bat`, `src/reverie/cli.py`, `src/reverie/server/daemon.py`)

1. **`SETUP-REVERIE.bat` (Idempotent One-Click Installer)**:

   * Supports interactive run and headless CLI flags: `--verify-only`, `--non-interactive`.

   * Locates Python `3.11–3.13`, creates `.venv` if absent (or reuses existing `.venv` non-destructively), installs `psutil` + editable/local package (`pip install -e . --no-deps` or `requirements.txt` with `psutil>=6.0`), creates gitignored `runtime/` directories and `runtime/avatar.example.json` guide (never overwriting existing `runtime/avatar.local.json`!), probes whether `engram-kernel-ai` (`http://127.0.0.1:18080/health`) is online, and prints clear next steps (`START-REVERIE-TRAY.bat` or `PREVIEW-REVERIE-DEMO.bat`).

2. **Instant First-5-Minutes Showcase (`reverie demo-speech` / `POST /v1/avatar/demo_utterance` + `PREVIEW-REVERIE-DEMO.bat`)**:

   * Even if a GitHub visitor clones `reverie-core` first before setting up `engram-kernel-ai`, they should be able to see the 2.5D/procedural avatar breathe, track gaze, and perform 50 Hz 5-vowel lip-sync in their browser immediately!

   * Add loopback-only `POST /v1/avatar/demo_utterance` (default `play_audio=False` in API/tests; generates a deterministic synthetic 50 Hz `tts_speech_chunk` envelope + `viseme_peaks` + `gaze_target_xy` + bilingual greeting caption over `:18090/v1/events/stream` without requiring `:18080` online!) and wire a 1-click **"Test 50Hz Lip-Sync Demo"** button in `ui_avatar.html` (`< 68 KB`, `0` external URLs) + `PREVIEW-REVERIE-DEMO.bat` launcher.

### Track 3.1-B: Full Tracked-File Path Sanitization & Non-Destructive Public Exporter (`GEMINI.md`, `docs/prompts/*.md`, `scripts/export_public_repo.py`)

1. **Scrub All Remaining OS Usernames from Tracked Docs**:

   * Replace all `C:\Users\<USER>\hermes_workspace` / `C:/Users/<USER>/hermes_workspace` occurrences in `GEMINI.md` and `docs/prompts/01..03_*.md` (and any other tracked file) with `<WORKSPACE_ROOT>`, ensuring **0** matches for `getpass.getuser()` (case-insensitive) across every file in `git ls-files`!

   * Keep `tests/` synthetic RFC1918/RFC5737 dummy IPs (`192.168.10.55`, `192.168.50.10`, or `192.0.2.55`) clearly marked with `# synthetic-test-ip` comments so the public-repo auditor distinguishes intentional scrubber test vectors from real LAN config leaks. <!-- # synthetic-test-ip -->

2. **`scripts/export_public_repo.py` (Clean Public Git Staging & `git log -p` Gate)**:

   * Exports all clean `git ls-files` (excluding `.venv`, `runtime/*` personal data, `__pycache__`, `.pytest_cache`) into `--out-dir <TARGET>`, initializes a clean `main` branch (`feat: initial public release of reverie-core v0.3.1`), and runs `audit_public_git_repo(target_dir)` over `git log -p --all` asserting:

     * `0` OS username matches (`getpass.getuser()`, case-insensitive),

     * `0` personal folder/character literals (`<PERSONAL_ARCHIVE_DIR>`, personal character names),

     * `0` unannotated private LAN IPs,

     * `0` files `> 5 MiB`,

     * `LICENSE`, `README.md`, `README.ja.md`, `SETUP-REVERIE.bat`, `START-REVERIE-TRAY.bat`, and `sdk/godot_csharp/ReveriePartnerClient.cs` present.

### Track 3.1-C: `LICENSE` (`Apache-2.0`) & Bilingual `README.md` / `README.ja.md`

1. **Add Root `LICENSE`** (standard Apache License 2.0).

2. **Bilingual `README.md` (English) & `README.ja.md` (Japanese)** cross-linked at line 1 (`[English](./README.md) | [日本語](./README.ja.md)`):

   * Clear positioning: *"A 27 MB Zero-GPU Resident Companion AI Orchestrator with 50 Hz 2.5D Lip-Sync, Async System-1/System-2 Dual-Brain Execution, Tunable Privacy Delegation, and Godot 4 C# SDK — powered by `engram-kernel-ai`."*

   * **3-Step Quickstart** (`SETUP-REVERIE.bat` -> `PREVIEW-REVERIE-DEMO.bat` for instant standalone preview, or `START-REVERIE-TRAY.bat` paired with `engram-kernel-ai :18080`).

   * **Public Mechanism vs. Private Persona Architecture** table explaining how custom 26-layer PNG rigs (`runtime/avatar.local.json`) and learned memories (`runtime/episodes.db`, `distribution_tier: "private_local"`) stay 100% private and gitignored on the user's disk.

   * Architecture highlights, Hotkey table (`Alt+Shift+R/Q/X/A`), HTTP/SSE API & Godot 4 C# SDK quick example, and Apache-2.0 license notice.

### Track 3.1-D: Suite #12 (`tests/test_oss_release_readiness.py`) & Full 12/12 Regression Audit

1. **`tests/test_oss_release_readiness.py` (4 deterministic checks)**:

   * **Check 1**: Every tracked file in `git ls-files` (including `GEMINI.md` and `docs/prompts/*.md`!) has `0` matches for `getpass.getuser()`, `0` personal folder/character names, valid `LICENSE`, and valid cross-linked `README.md` + `README.ja.md`.

   * **Check 2**: Offline standalone `POST /v1/avatar/demo_utterance` (`port=0`, `:18080` offline, `play_audio=False`) streams valid 50 Hz `tts_speech_chunk` (`rms_envelope_50hz`, `viseme_peaks`, `is_final_chunk=True`) over `/v1/events/stream` and `ui_avatar.html` / `ui_hud.html` remain within `< 68 KB` / `< 62 KB` with `0` external URLs.

   * **Check 3**: `SETUP-REVERIE.bat --verify-only --non-interactive` succeeds (`exit_code == 0`) without modifying `.venv` or `runtime/avatar.local.json`.

   * **Check 4**: `scripts/export_public_repo.py` exports to a temporary directory and passes full `git log -p --all` zero-PII / zero-binary verification (`100%` clean cleanup on exit).

2. **Full 12/12 Suite Regression Pass & Audit Report**:

   * Execute all 12 test suites (`port=0`, `play_audio=False`, `cp932`-safe) and write `docs/results/PHASE3_1_OSS_RELEASE_READINESS_AUDIT.md` in Japanese (leave working tree uncommitted for review unless instructed to commit).
