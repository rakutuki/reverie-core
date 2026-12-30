# Phase 4.1 (`v0.4.1`): Broad Study-Root Registration (Workspace / `<USER_HOME>` / Drive Roots), $O(1)$ Protected & Cache Subtree Auto-Skip, and Anti-Bias Subfolder Round-Robin Fair Sampling

## 0. Background & Mission

`reverie-core` **`v0.4.0`** (`367b2fb`, `14/14` suites / `46/46` checks PASS) introduced `silent_observer_rom`, the two-stage C: drive `100.0 GB` hard-floor guard (`STORAGE_FLOOR_FREEZE`), `ReadOnlyCorpusLearner` (`"rb"` strict read-only crawl), `PreferenceProfiler`, and Native Partner GUI Tab 3.

However, in live daily use, selecting a **broad parent folder** (such as an entire multi-project `<WORKSPACE_ROOT>` containing `reverie-core\runtime`, `<USER_HOME>`, or an entire drive `C:\` / `D:\`) so that preference learning covers the user's full spectrum of work and interests currently fails with **`HTTP 400`** in `validate_study_root()` (`src/reverie/memory/self_study_config.py`):
1. `validate_study_root()` currently performs **ancestor rejection** (`_is_same_or_under(prefix_norm, target_norm)` and `_is_same_or_under(rt_norm, target_norm)`), plus blanket blocks on `Path.home()` and drive roots (`C:\`). As a result, any wide parent directory that *contains* `reverie-core\runtime`, `.ssh`, `AppData`, or `C:\Windows` somewhere beneath it is rejected upfront with `HTTP 400` instead of being accepted and having those protected child branches skipped automatically during traversal.
2. In addition, `ReadOnlyCorpusLearner._iter_candidates()` currently walks directories in **alphabetical depth-first order** capped at `max_files_per_tick = 12`. When a wide folder with 15–30 subfolders is registered, alphabetical DFS spends dozens of ticks reading only `a*` / `b*` folders first, temporarily biasing both ROM knowledge and `PreferenceProfiler` `topic.active_domains`.

**Phase 4.1 (`reverie-core v0.4.1`)** upgrades self-study from *"narrow folder only (ancestor block)"* to **"broad parent / `<USER_HOME>` / drive-root welcome (`HTTP 200 OK`) + $O(1)$ protected/cache subtree auto-skip + fair round-robin subfolder sampling"**, while preserving 100% of the `"rb"` read-only, secret-scrubbing, and C: `100.0 GB` hard-floor guarantees:

1. **Broad Parent, `<USER_HOME>`, and Drive-Root Registration (`HTTP 200 OK`)**:
   - Reject (`HTTP 400`) **only direct targeting** of a forbidden/protected directory itself or a path *inside* it (`_is_same_or_under(target_norm, forbidden_norm)`), UNC/device paths, and symlinks/junctions/reparse points.
   - Allow (`HTTP 200 OK`) broad parent directories (`<WORKSPACE_ROOT>` containing `reverie-core\runtime`), `<USER_HOME>`, `C:\Users`, and drive roots (`C:\`, `D:\`, etc.), while sanitizing `make_root_slug()` so `<USER_HOME>` produces `user_home_<8hex>` (**`0` raw OS username characters in slug/mod_id!**) and drive roots produce `drive_c_<8hex>`, etc.
2. **$O(1)$ Subtree Auto-Skip for System, Credential, `AppData`, `runtime/`, and Dev/ML Cache Trees**:
   - During `os.scandir` traversal in `ReadOnlyCorpusLearner`, prune protected system/credential/browser/runtime directories and heavy cache directories (`AppData`, `.cache`, `.nuget`, `.cargo`, `.rustup`, `.npm`, `.pnpm-store`, `.gradle`, `site-packages`, etc.) **before descending into them** ($O(1)$ directory skip, `0` wasted I/O on hundreds of thousands of cache files, `0` credential exposure), recording `pruned_protected_dirs` in scan telemetry.
3. **Anti-Bias Top-Level Subfolder Round-Robin Sampler & Subfolder Domain Profiling**:
   - Partition each `study_root` into its root-files bucket + top-level eligible subdirectory buckets and sample **round-robin across buckets** (`1` changed/new file per bucket per pass, advancing a rotating cursor across ticks) so registering a broad workspace or `<USER_HOME>` immediately learns evenly across all projects/folders from Tick 1.
   - Enhance `PreferenceProfiler` so wide roots contribute meaningful **top-level subfolder domain names** (excluding generic container labels like `documents`, `desktop`, `downloads`) to `topic.active_domains` rather than a single coarse `user_home` / `drive_c` label.

---

## 1. Non-Negotiable Hard Invariants & Subagent Quota Routing

1. **Zero Extra Dependencies (`stdlib + psutil` Only) & Featherweight Footprint**:
   - **`0` extra pip packages** in `.venv` or `pyproject.toml`.
   - `ReverieDaemon` resident Private RAM **`< 60 MB`**, idle CPU **`< 0.5%`**; Native Partner GUI (`native_gui.py`) Private RAM **`< 45 MB`** while open and **`0 MB`** when closed to tray.
2. **Strict Source Read-Only Guarantee, `100.0 GB` Hard Floor & Zero-PII Public Hygiene (`GEMINI.md` §2.7)**:
   - `0 bytes` mutation (content, size, or `mtime_ns`) inside any `study_root`.
   - Non-bypassable two-stage C: drive hard-floor freeze (`115.0 GB` `CONSOLIDATE` -> `100.0 GB` `STORAGE_FLOOR_FREEZE` writing `0 bytes`).
   - **`0` OS usernames** (including inside `root_slug`, `mod_id`, `topic.active_domains`, and all tracked files!), **`0` personal folder/character literals** (`_forbidden_literals()` in `scripts/export_public_repo.py`), **`0` unannotated RFC1918 LAN IPs**, and **`0` Simplified-Chinese leak characters**.
   - Preserve standing front-door rules in `README.md`, `README.ja.md`, and pure-English `docs/assets/reverie_core_architecture_overview.svg`: keep official catchcopy, bump version to `v0.4.1`, keep general `C# Game / App SDK` wording (`0` front-door prose mentions of a specific game engine while keeping `./sdk/godot_csharp/` links intact), and keep `ui_avatar.html < 68 KB` & `ui_hud.html < 62 KB` (`0` external URLs).
   - Leave `<WORKSPACE_ROOT>\engram-kernel-ai` untouched (`0 bytes` diff), and **do NOT commit or push to GitHub during execution** (leave local working tree uncommitted for independent audit).
3. **4-Tier Subagent Delegation (`GEMINI.md` §4)**:
   - Follow `GEMINI.md` §4: use `claude-dispatcher` (`claude-sonnet-5-5-high` with Dual Quota Guard fallback) only on disjoint file sets when parallelizing, and run a focused Tier-4 security/concurrency review (`claude-opus-5-5-high` in `plan` mode, with direct `Gemini Neon` verification if fallback occurs) on broad-root subtree pruning, junction/reparse-point handling on `C:\` root entries, and username-free slugging.

---

## 2. Step-by-Step Implementation Plan

### Track 4.1-A: Broad Parent / `<USER_HOME>` / Drive-Root Validation & PII-Safe Root Slugs (`src/reverie/memory/self_study_config.py`)

1. **Refine Forbidden Prefix Table (`_build_forbidden_prefixes`)**:
   - Build normalized Windows/cross-platform direct-block prefixes (all lowercased backslash-normalized via `_win_norm`):
     - **System directories**: `C:\Windows`, `C:\Program Files`, `C:\Program Files (x86)`, `C:\ProgramData`, `C:\Recovery`, `C:\PerfLogs`, plus environment overrides (`SystemRoot`, `ProgramFiles`, `ProgramFiles(x86)`, `ProgramW6432`, `ProgramData`), and per-drive system metadata folders (`<DRIVE>:\$Recycle.Bin`, `<DRIVE>:\System Volume Information`, `<DRIVE>:\Recovery`, `<DRIVE>:\MSOCache`).
     - **Credential & key directories under `<USER_HOME>`**: `.ssh`, `.aws`, `.gnupg`, `.kube`, `.azure`, `.docker`, `.pki`.
     - **Protected `AppData` & Browser/Password-Manager trees**:
       - Block `<USER_HOME>\AppData` (and `%APPDATA%`, `%LOCALAPPDATA%`, `AppData\LocalLow`) **when directly targeted (`_is_same_or_under(target_norm, appdata_norm)`)**, **WITH ONE EXPLICIT ALLOW CARVE-OUT**: paths strictly underneath the OS temp directory (`tempfile.gettempdir()`, e.g., `%LOCALAPPDATA%\Temp\<test_subdir>`, NOT `%LOCALAPPDATA%\Temp` root itself!) MUST remain allowed so Python `tempfile.mkdtemp()` directories in automated test suites work cleanly on Windows! (Still reject any `.ssh` / browser profile name even under temp if ever constructed.)
2. **Switch `validate_study_root(raw_path, runtime_dir=None)` from Ancestor-Block to Direct-Target-Block**:
   - Keep strict rejections (`SelfStudyConfigError` -> `HTTP 400`) for:
     - Empty/whitespace/NUL paths, UNC/device paths (`\\...`, `//...`), non-existent paths, non-directories,
     - Symlinks, junctions, or reparse points on the root path itself (note: on Windows drive roots like `C:\`, verify `os.lstat("C:\\")` attributes carefully — some mounted volumes or drives may set volume flags, so check `candidate != Path(candidate.anchor)` or check `stat.S_ISLNK` / `os.path.isjunction` accurately so real physical fixed drive roots like `C:\` are **not** falsely flagged as reparse points!),
     - **Direct selection of a forbidden prefix or anything inside it**: `_is_same_or_under(target_norm, prefix_norm)` (unless exempted by the `tempfile.gettempdir()` child carve-out above),
     - **Direct selection of `runtime_dir` (or `managed_mods_dir`) or anything inside it**: `_is_same_or_under(target_norm, rt_norm)`.
   - **REMOVE**:
     - The filesystem drive-root block (`resolved == Path(resolved.anchor)` is now **ALLOWED**!),
     - The `<USER_HOME>` equality block (`target_norm == _win_norm(home_resolved)` is now **ALLOWED**!),
     - The reverse ancestor checks `_is_same_or_under(prefix_norm, target_norm)` and `_is_same_or_under(rt_norm, target_norm)` (parents containing `runtime_dir`, `.ssh`, `AppData`, or `C:\Windows` are now **ALLOWED** because `ReadOnlyCorpusLearner` prunes those child subtrees during scan!).
3. **Username-Safe & Drive-Safe `make_root_slug(root_path)`**:
   - Update `make_root_slug(root_path)`:
     - Resolve `resolved = Path(root_path).resolve(strict=False)`.
     - Compute `digest = hashlib.sha256(_win_norm(resolved).encode("utf-8")).hexdigest()[:8]`.
     - Determine `stem`:
       - If `resolved == Path(resolved.anchor)` (e.g. `C:\`, `D:\`, `/`): `drive_letter = resolved.drive.rstrip(":").lower()` -> `stem = f"drive_{drive_letter}" if drive_letter else "drive_root"`.
       - Else if `home_resolved` exists and `_win_norm(resolved) == _win_norm(home_resolved)`: `stem = "user_home"` (**never** emit the raw OS username into `root_slug`!).
       - Else if `home_resolved` exists and `_win_norm(resolved) == _win_norm(home_resolved.parent)` (e.g., `C:\Users`): `stem = "users_root"`.
       - Else: sanitize `resolved.name.lower()` as before (and if `resolved.name.lower()` equals the OS username `getpass.getuser().lower()`, replace `stem` with `"user_dir"` so raw OS usernames never leak into `.aimod` IDs!).
     - Return `f"{stem}_{digest}"`.
4. **Export Reusable Subtree Check Helper**:
   - Provide `is_protected_skip_dir(dir_path: Path, runtime_dir: Path | None = None, study_root: Path | None = None) -> bool` in `self_study_config.py` so `ReadOnlyCorpusLearner` uses the exact same source of truth during `os.scandir` pruning!
   - Specifically, when `dir_path` is a child encountered inside `study_root`, return `True` (skip!) if `_win_norm(dir_path)` matches or is under any forbidden system/credential/`AppData` prefix (including `<USER_HOME>\AppData` whenever `study_root` itself is not inside `tempfile.gettempdir()`), or matches/is under `runtime_dir`.

---

### Track 4.1-B: $O(1)$ Protected/Cache Subtree Auto-Skip & Anti-Bias Round-Robin Fair Sampler (`src/reverie/memory/rom_corpus_learner.py`)

1. **$O(1)$ Subtree Auto-Skip (`EXCLUDED_DIR_NAMES` + `is_protected_skip_dir`)**:
   - Expand `EXCLUDED_DIR_NAMES` (checked case-insensitively on child directory `entry.name.lower()`, never on `resolved_root` itself) to skip heavy cache/system noise directories before descending:
     - Existing: `.git`, `.hg`, `.svn`, `node_modules`, `.venv`, `venv`, `__pycache__`, `target`, `bin`, `obj`, `build`, `dist`, `runtime`, `.trash`
     - Add: `appdata`, `$recycle.bin`, `system volume information`, `recovery`, `perflogs`, `msocache`, `.ssh`, `.aws`, `.gnupg`, `.kube`, `.azure`, `.docker`, `.vs`, `.idea`, `.vscode-test`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.nox`, `.cache`, `.npm`, `.pnpm-store`, `.yarn`, `.nuget`, `.cargo`, `.rustup`, `.gradle`, `.m2`, `site-packages`, `bower_components`, `.next`, `.nuxt`, `.turbo`, `coverage`, `htmlcov`
   - On every child directory in `os.scandir`:
     - Reject unsafe names (`8.3` shortnames, reserved device names) and symlinks/junctions/reparse points (`_is_reparse_entry` — increment `stats["pruned_dirs"]` cleanly without failing the scan!).
     - If `name.lower() in EXCLUDED_DIR_NAMES` or `is_protected_skip_dir(resolved_dir, self.runtime_dir, study_root=resolved_root)`: increment `stats["pruned_dirs"] += 1` and **do not descend** ($O(1)$ prune!).
2. **Anti-Bias Top-Level Subfolder Round-Robin Fair Sampler**:
   - Replace pure alphabetical DFS starvation with **Top-Level Bucket Round-Robin Sampling**:
     - For a given `resolved_root`:
       1. Perform one `os.scandir(resolved_root)` pass:
          - Collect eligible direct regular files in `resolved_root` into Bucket `"."` (root-level files).
          - Collect each eligible, non-excluded, non-protected top-level subdirectory `sub_dir` into its own lazy iterator bucket `(sub_dir.name.lower(), self._iter_subtree_files(resolved_root, sub_dir, allowed_exts, max_bytes, stats))`.
       2. Maintain a per-root rotating bucket index `self._bucket_cursor: dict[str, int]` (persisted across ticks in memory and optionally in `runtime/rom_staging/cursors.json` so daemon restarts also continue rotating!). Start each tick at `start_idx = self._bucket_cursor.get(root_slug, 0) % max(1, len(buckets))`.
       3. Loop round-robin across active buckets:
          - Pull from bucket `b` until either **1 new/changed eligible file** (not skipped as unchanged and not rejected as binary/oversize) is yielded for this batch, OR bucket `b` is exhausted (remove exhausted bucket from active ring).
          - Advance `self._bucket_cursor[root_slug]` to the next bucket index after each yielded new/changed file, stopping once `processed` reaches the per-root / per-tick budget (`max_files_per_tick`).
     - Also rotate across multiple `study_roots` if more than one `study_root` is configured so no single root starves subsequent roots!
     - Expose `"pruned_dirs": stats["pruned_dirs"]` and `"buckets_sampled": len(sampled_buckets)` in `scan_once()` return dict and `last_scan_result`.

---

### Track 4.1-C: Broad-Root Subfolder Domain Extraction & GUI Hint Polish (`src/reverie/memory/preference_profiler.py`, `src/reverie/gui/native_gui.py`, `src/reverie/ui_i18n.py`, `src/reverie/server/daemon.py`)

1. **Subfolder-Aware `topic.active_domains` in `PreferenceProfiler` (`src/reverie/memory/preference_profiler.py`)**:
   - Currently, `PreferenceProfiler._synthesize()` derives `topic.active_domains` from `corpus_file_index` using only `root_slug` (`_ROOT_HASH_SUFFIX_RE.sub("", slug)`). When a user registers `<WORKSPACE_ROOT>`, `<USER_HOME>`, or `C:\`, `root_slug` is just `hermes_workspace` / `user_home` / `drive_c`.
   - Enhance `_synthesize()`:
     - Define `_GENERIC_CONTAINER_NAMES = frozenset({"user_home", "users_root", "drive_root", "root", "user_dir", "users", "desktop", "documents", "downloads", "workspace", "workspaces", "projects", "repos", "repositories", "src", "docs", "notes", "archive", "archives"} | {f"drive_{c}" for c in "abcdefghijklmnopqrstuvwxyz"})`.
     - Inspect indexed rows from `self.db.list_corpus_files(slug, limit=500)` (filtering `ingested_at > cutoff_ts`):
       - If `rel_path` contains `"/"` (e.g. `"my_project/docs/arch.md"` or `"Documents/game_design/spec.md"`), extract the first meaningful non-generic path segment (if segment 0 is in `_GENERIC_CONTAINER_NAMES` like `"Documents"` and there is a segment 1 directory before the filename, use segment 1; otherwise use segment 0 if not in `_GENERIC_CONTAINER_NAMES` and not matching `getpass.getuser().lower()`).
       - Fall back to the stripped `root_slug` stem only when files sit directly at the root of a specific non-generic folder!
     - Result: Registering `<USER_HOME>` or `<WORKSPACE_ROOT>` automatically surfaces the user's real diverse project/topic folders in `topic.active_domains` with zero OS username leakage!
2. **Native Partner GUI Tab 3 Clarity & Helpful Error Surfacing (`src/reverie/gui/native_gui.py`, `src/reverie/ui_i18n.py`, `src/reverie/server/daemon.py`)**:
   - In `src/reverie/server/daemon.py`: confirm `SelfStudyConfigError` (a `ValueError` subclass) returns clean `HTTP 400` JSON `{"error": "bad_request", "message": scrub_text_and_home(str(exc))}` (never leaking raw OS home paths in error messages).
   - In `src/reverie/ui_i18n.py` (preserving strict `set(STRINGS["ja"]) == set(STRINGS["en"])` parity and **`0` Simplified-CN characters**) & `src/reverie/gui/native_gui.py` Tab 3:
     - Add a concise muted helper caption on the Read-Only Study Folders card:
       - JA: `ワークスペース全体・ユーザーフォルダ・ドライブ全体も登録可（Windows/認証情報/AppData/キャッシュ/runtime は自動スキップ＆均等巡回）`
       - EN: `Broad workspaces, User Home, or entire drives allowed (Windows, credentials, AppData, caches & runtime auto-skipped with fair sampling)`
     - When an HTTP `400`/`403` error occurs in Native GUI background requests, parse the JSON `"message"` field from `HTTPError.read()` so the status bar shows the human-readable reason (e.g., `HTTP 400: Study root overlaps protected credential directory (.ssh)`) instead of a bare `HTTP Error 400: Bad Request`.

---

### Track 4.1-D: Version Bump (`v0.4.1`), Docs, Expanded Suite #14 (`6/6` Checks) & Full `14/14` Audit

1. **Version & Documentation Updates (`v0.4.1`)**:
   - Bump version to `0.4.1` in `pyproject.toml`, `src/reverie/__init__.py`, `scripts/export_public_repo.py` (`DEFAULT_COMMIT_MESSAGE`), `README.md`, `README.ja.md`, `docs/00_MASTER_ARCHITECTURE.md` (Phase 4.1 status -> `完了 (v0.4.1)`), and `docs/assets/reverie_core_architecture_overview.svg` (`v0.4.1 · Apache-2.0`).
2. **Update & Expand `tests/test_rom_study_and_disk_floor.py` (`6/6` Deterministic Zero-Popup Checks)**:
   - Update **Check 2** `bad_roots` assertions to reflect the `v0.4.1` direct-target policy:
     - Direct dangerous targets MUST still raise `SelfStudyConfigError` (`HTTP 400`): `Path("C:\\Windows")`, `rt_dir` itself, `rt_dir / "managed_mods"`, `r"\\localhost\C$\Windows"`, `Path.home() / "AppData"`, `Path.home() / ".ssh"` (if present, plus a synthetic symlink/reparse root).
     - Broad roots MUST now SUCCEED: `tmp_dir` (parent containing `rt_dir`!), `Path.home()` (`make_root_slug(Path.home())` starts with `"user_home_"` and contains **`0`** occurrences of `getpass.getuser().lower()`!), and `Path("C:\\")` (`make_root_slug(Path("C:\\"))` starts with `"drive_c_"`).
   - Add **Check 6 — Broad Workspace / Home Simulation: Protected/Cache Subtree Auto-Skip & Round-Robin Anti-Bias Sampling**:
     - Build a temporary wide root `wide_workspace/` containing:
       - `runtime/` (the daemon's own `rt_dir` inside `wide_workspace/reverie-core/runtime`!),
       - `.ssh/id_rsa` (`PRIVATE_SSH_MARKER`), `AppData/Local/Google/Chrome/Login Data` (`CHROME_SECRET_MARKER`), `.cache/pip/wheel.txt` (`CACHE_NOISE_MARKER`), `node_modules/pkg/index.js` (`NODE_NOISE_MARKER`),
       - 4 sibling project directories where `alpha_heavy/` has **10** `.md` files (`a01.md`..`a10.md`) while `beta_notes/`, `gamma_code/`, and `delta_design/` each have **2** `.md`/`.py` files.
     - Register `wide_workspace` via `POST /v1/self_study/config` with `max_files_per_tick=4` -> assert `HTTP 200 OK`!
     - Run **Tick 1** (`POST /v1/self_study/scan_once`):
       - Assert `processed_files == 4` and `pruned_dirs >= 4`.
       - Inspect `daemon.db.list_corpus_files()` -> assert the 4 files ingested on Tick 1 come from **all 4 distinct top-level project folders** (`alpha_heavy`, `beta_notes`, `gamma_code`, `delta_design` — 1 each! Zero alphabetical starvation of `beta`/`gamma`/`delta` by `alpha_heavy`'s 10 files!).
       - Assert **`0`** occurrences of `PRIVATE_SSH_MARKER`, `CHROME_SECRET_MARKER`, `CACHE_NOISE_MARKER`, or `NODE_NOISE_MARKER` in `episodes.db`, `rom_staging`, or `managed_mods`!
     - Run `PreferenceProfiler.refresh_profile()` -> assert `topic.active_domains` includes `alpha_heavy`, `beta_notes`, `gamma_code`, `delta_design` (meaningful subproject domains extracted from the wide root!).
3. **Full `14/14` Regression Gate & Audit Report**:
   - Run all **`14/14` test suites** (`47/47` checks) under `PYTHONIOENCODING=cp932` (`PYTHONUTF8` unset) confirming `100% PASS`, verify `tests/test_oss_release_readiness.py` (`4/4 PASS`, clean public export with `0` PII and `0` Simplified-CN hits), verify `<WORKSPACE_ROOT>\engram-kernel-ai` has `0 B` diff, and write **`docs/results/PHASE4_1_WIDE_STUDY_ROOTS_AND_FAIR_SAMPLING_AUDIT.md`** in Japanese (leave working tree uncommitted for independent audit).
