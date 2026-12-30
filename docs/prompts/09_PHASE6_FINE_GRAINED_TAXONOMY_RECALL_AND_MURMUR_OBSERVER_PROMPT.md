# Phase 6 (`v0.6.0`): Hierarchical Genre Taxonomy, Micro-Shard `.aimod` Rotation, 2-Stage Pinpoint Corpus Recall & Silent Multi-PC Murmur Observer Mode (`murmur_observer`)

## 0. Background & Mission

`reverie-core` **`v0.5.1`** (`96cb933`, `15/15` suites / `53/53` checks PASS) is actively indexing files in read-only mode across **three machines simultaneously** (local Copilot+ Laptop drives + Windows 11 Desktop PC over SSH + Ubuntu workstation over SSH, linked to `pc-monitor` `:8090` GPU-busy deferral and `engram-kernel-ai` `:18080` 48 TOPS NPU), with `< 50 ms` non-blocking GUI close (`42.6 ms`) and conversational `/v1/chat` self-study setup (`route="self_study_manage"`).

As the multi-PC read-only corpus scales from ~1,000 files toward **10,000–50,000+ files**, and as background learning runs silently across machines, two high-leverage capabilities become essential:

1. **Fine-Grained Genre Taxonomy, Micro-Shard `.aimod` Rotation & 2-Stage Pinpoint Recall (`src/reverie/memory/corpus_taxonomy.py`)**:
   - Today, `ReadOnlyCorpusLearner` and `SshRemoteCorpusLearner` aggregate every file under a study root into **one monolithic `.aimod` per root** (`reverie.rom.<root_slug>.aimod`), mixing AI/LLM code, 3D/game scripts, infrastructure scripts, and prose notes together, while `daemon.handle_chat()` does not yet inject pinpoint local/SSH corpus recall into daily partner conversations.
   - Phase 6 introduces a **zero-GPU deterministic hybrid genre & project classifier**, **automatic micro-shard `.aimod` splitting/rotation** (`reverie.rom.<root_slug>.<genre>.<project_tag>.s<NN>.aimod`, capped at `max_files_per_shard = 40` and `max_digest_chars_per_shard = 96_000`), an **SQLite FTS5 + CJK bigram/token hybrid search index (`corpus_fts`)**, and a **2-Stage `CorpusRecallRouter`** (`GET /v1/memory/recall`, `GET /v1/memory/taxonomy`, `engram` Mod Shelf auto-recall sync, and automatic scrubbed grounding injection into `daemon.handle_chat()`).
2. **Silent Text-Only Murmur Observer Mode (`murmur_observer`) — Study Progress Commentary, Multi-PC Activity Awareness & Confirmation/Correction Learning (`src/reverie/senses/murmur_engine.py`)**:
   - Pure `silent_observer_rom` emits zero output, making it hard to see what Reverie is currently studying or whether Reverie accurately understands what the user is doing across the Notebook, Desktop PC, and Ubuntu workstation.
   - Phase 6 adds a 5th `presence_mode`, **`"murmur_observer"`** (positioned cleanly between `"silent_observer_rom"` and `"companion_chat"`): **proactive TTS audio and focus-stealing popups remain physically locked to `0`**, while Reverie emits gentle 1-line **text-only murmurs** (`event_type="ambient_murmur"`) to the `/avatar` speech bubble, Native Partner GUI, and `/hud`:
     - **Self-Study Progress Murmurs (`kind="study_progress"`)**: Summarizes which node (`ノートPC` / `デスクトップPC` / `Ubuntu機`), genre, and file count were just indexed.
     - **Multi-PC Activity Observation Murmurs (`kind="activity_observation"`)**: Detects meaningful state transitions across local `Win32Probe` and `PcMonitorHubBridge (:8090)` / `reverie-satellite` (e.g., *"今デスクトップPCで高負荷なGPU推論を回しながら、ノートPCでコード編集してるんですね！"*).
     - **Confirmation & Correction Learning Loop (`POST /v1/murmurs/feedback` + `/v1/chat` route `"murmur_feedback"`)**: When the user clicks **`[合ってる / Confirm]`** or **`[訂正 / Correct]`** (or replies in chat *"違うよ、今はシェーダ調整中だよ"*), the labeled `(time_slot, pc_target, inferred_or_corrected_genre, activity_label)` episode is persisted to `episodes.db` and distilled into `PreferenceProfiler` (`workflow.confirmed_activities`), steadily improving future multi-PC activity recognition!

---

## 1. Non-Negotiable Hard Invariants & Subagent Quota Routing

1. **Zero Extra Python Dependencies (`stdlib + psutil` Only) & Resident Budget**:
   - Add **`0` extra pip packages** to `.venv` or `pyproject.toml` (`sqlite3` FTS5 is built into Python stdlib on Windows/Linux).
   - Keep `ReverieDaemon` Private RAM **`< 60 MB`**, idle CPU **`< 0.5%`**, Native Partner GUI Private RAM **`< 45 MB`** open / **`0 MB`** closed, and preserve the **`< 100 ms` non-blocking SSE GUI close** (`_abort_sse_socket_nonblocking()` in `native_gui.py`).
2. **Strict Read-Only Safety, C: `100.0 GB` Hard Floor & Zero-PII Public Hygiene (`GEMINI.md` §2.7)**:
   - **`0 bytes` source mutation** on all local and remote SSH paths; **`STORAGE_FLOOR_FREEZE` (`disk_min_free_gb = 100.0`)** halts all shard crystallization, FTS writes during freeze-guarded scans, and murmur DB writes when C: free space `< 100.0 GB` (in-memory SSE murmur notification may still report freeze status without writing disk bytes).
   - **Zero PII / Zero LAN Leak**: Git-tracked files MUST contain **`0` OS usernames**, **`0` real SSH hostnames/aliases**, **`0` personal folder/character literals** (`_forbidden_literals()` in `scripts/export_public_repo.py`), **`0` unannotated RFC1918 / CGNAT IPs**, and **`0` Simplified-Chinese leak characters** (`\u8f7d\u6362\u8bbe\u8bca\u8fd0\u5173\u8bed\u6001`).
   - Every generated `.aimod` shard, `project_tag`, recall snippet, and `ambient_murmur` text MUST pass through `scrub_text_and_home()` / `scrub_remote_text()` and strip OS usernames (`_get_os_usernames_lower()`).
   - Preserve standing front-door rules in `README.md`, `README.ja.md`, and pure-English `docs/assets/reverie_core_architecture_overview.svg`: keep official catchcopy verbatim, bump version to `v0.6.0`, keep general `C# Game / App SDK` wording (`0` front-door prose mentions of a specific game engine while keeping `./sdk/godot_csharp/` links intact), keep `SETUP-REVERIE.bat` pure ASCII + CRLF, and keep `ui_avatar.html < 68 KB` & `ui_hud.html < 62 KB` (`0` external URLs).
   - Leave `<WORKSPACE_ROOT>\engram-kernel-ai` and `<WORKSPACE_ROOT>\pc-monitor` **`0 bytes` untouched**, and **do NOT commit or push to GitHub during execution** (leave working tree uncommitted for independent audit).
3. **4-Tier Subagent Delegation (`GEMINI.md` §4)**:
   - Delegate disjoint module implementations / unit tests (Tier-3) via `claude-dispatcher` (`claude-sonnet-5-5-high` with Dual Quota Guard fallback) with strictly non-overlapping file ownership, and run a Tier-4 review (`claude-opus-5-5-high` in `plan` mode, with direct verification if fallback occurs) covering FTS5 query-injection safety, shard rotation & Right-to-Forget completeness, zero-audio murmur guarantees under `murmur_observer`, and PII scrubbing across recall/murmurs.

---

## 2. Step-by-Step Implementation Plan

### Track 6-A: Genre Taxonomy, Micro-Shard `.aimod` Rotation & 2-Stage Corpus Recall (`src/reverie/memory/corpus_taxonomy.py`, `episodes_db.py`, `rom_corpus_learner.py`, `ssh_remote_learner.py`, `preference_profiler.py`)

1. **Deterministic Hybrid Genre & Project Classifier (`src/reverie/memory/corpus_taxonomy.py`)**:
   - Define `CANONICAL_GENRES: tuple[str, ...] = ("ai_llm", "gamedev_3d", "app_web", "system_ops", "writing_docs", "data_schema", "general")` with bilingual labels (`GENRE_LABELS = {"ja": {...}, "en": {...}}`).
   - Implement `classify_corpus_item(rel_path: str, text_excerpt: str, *, os_usernames: set[str] | None = None) -> tuple[str, str]` returning `(genre, project_tag)` in `< 0.2 ms`:
     - **`genre` scoring**: Weighted deterministic signal scoring across file extension, normalized path tokens, Markdown headings, and technical keywords:
       - `ai_llm`: `llm`, `npu`, `openvino`, `onnx`, `gguf`, `lora`, `cvec`, `engram`, `aimod`, `tokenizer`, `embedding`, `transformer`, `qwen`, `inference`, `prompt`, `benchmark`, `rag`, `fts5`
       - `gamedev_3d`: `.gd`, `.shader`, `.hlsl`, `.glsl`, `vrm`, `gltf`, `humanoid`, `blendshape`, `bone`, `rig`, `mesh`, `collider`, `raycast`, `rigidbody`, `csharp` game patterns, `fps`, `sprite`, `live2d`
       - `app_web`: `.tsx`, `.jsx`, `.css`, `.html`, `tkinter`, `ttk`, `httpserver`, `sse`, `websocket`, `endpoint`, `component`, `frontend`, `ui_i18n`, `dialog`
       - `system_ops`: `.bat`, `.ps1`, `.sh`, `dockerfile`, `systemd`, `openssh`, `sshd`, `tailscale`, `powershell`, `icacls`, `psutil`, `telemetry`, `watchdog`, `setup`, `deploy`, `.toml`, `.yaml`, `.yml`
       - `data_schema`: `.sql`, `sqlite`, `schema`, `migration`, `create table`, `json schema`, `parquet`
       - `writing_docs`: `.md`, `.txt`, `.rst` prose/notes/articles where natural-language text dominates over code symbols
       - Fallback `"general"` when no domain reaches threshold.
     - **`project_tag` extraction**: Pick the first meaningful directory segment from `rel_path` (skipping generic container names like `workspace`, `hermes_workspace`, `projects`, `repos`, `src`, `docs`, `desktop`, `documents`, `downloads`, `<user_home>`, `<remote_user_home>`, `users`, `home`, or any token matching `os_usernames`), sanitize via `^[a-z0-9][a-z0-9_-]{0,23}$` (`_`-normalized, max 24 chars), fallback `"general"`. Guarantee **`0` OS usernames or PII** in `project_tag`!
2. **Idempotent Schema Migration & Safe FTS5 + CJK Hybrid Index (`src/reverie/memory/episodes_db.py`)**:
   - Migrate `corpus_file_index` via `PRAGMA table_info(corpus_file_index)` to add:
     - `genre TEXT NOT NULL DEFAULT 'general'`
     - `project_tag TEXT NOT NULL DEFAULT 'general'`
     - `shard_index INTEGER NOT NULL DEFAULT 1`
   - Add composite index `idx_corpus_shard_group ON corpus_file_index(root_slug, genre, project_tag, shard_index)`.
   - Create `VIRTUAL TABLE IF NOT EXISTS corpus_fts USING fts5(path_key UNINDEXED, root_slug, genre, project_tag, rel_path, search_tokens)` (or synchronize `corpus_fts` inside `upsert_corpus_file` and `delete_corpus_by_root`), where `search_tokens` includes both whitespace/identifier tokens AND CJK character bigrams extracted from `rel_path` + `excerpt_summary` so Japanese queries without spaces (e.g. `"シェーダ設計"`, `"推論ベンチマーク"`, `"容量保護"`) match deterministically with zero external tokenizer dependencies!
   - Sanitize all FTS5 query inputs into quoted literal tokens (`"tok1" OR "tok2"`) so special FTS5 operators (`NEAR`, `*`, `:`, `"`, `-`, parentheses) in user chat **never** raise `sqlite3.OperationalError`!
   - Add helper methods on `EpisodesDB`:
     - `get_corpus_taxonomy_summary() -> dict[str, Any]` (counts by `genre`, top `project_tag`s, distinct `mod_id` shard count, counts by `root_slug`).
     - `list_corpus_shard_files(root_slug: str, genre: str, project_tag: str, shard_index: int) -> list[dict[str, Any]]` and `resolve_target_shard_index(root_slug: str, genre: str, project_tag: str, path_key: str, *, max_files_per_shard: int = 40, max_chars_per_shard: int = 96000) -> int` (reuses a file's existing `shard_index` on re-ingest; assigns the latest non-full shard or `max_shard + 1` for new files!).
     - `search_corpus_fts(query_text: str, *, genre: str | None = None, project_tag: str | None = None, root_slug: str | None = None, limit: int = 6) -> list[dict[str, Any]]`.
3. **Micro-Shard `.aimod` Rotation & Unified Right-to-Forget (`rom_corpus_learner.py`, `ssh_remote_learner.py`, `preference_profiler.py`, `self_study_config.py`)**:
   - Add configurable `max_files_per_shard: int = 40` (bounded `5..500`) to `SelfStudyConfig` (default `40`, backward-compatible with existing `self_study.local.json`).
   - In both `ReadOnlyCorpusLearner` and `SshRemoteCorpusLearner`:
     - Classify each ingested file via `classify_corpus_item(rel_path, scrubbed_text)` -> `(genre, project_tag)`.
     - Assign `shard_index` via `db.resolve_target_shard_index(...)` (`max_files_per_shard=cfg.max_files_per_shard`, `max_chars_per_shard=96_000`).
     - Target micro-shard Mod ID: `f"reverie.rom.{root_slug}.{genre}.{project_tag}.s{shard_index:02d}"` (`out_dir = managed_mods_dir / f"{mod_id}.aimod"`).
     - Build the shard digest strictly from the files belonging to `(root_slug, genre, project_tag, shard_index)` (bounded and fast even when total indexed files exceed `50,000`!), compile via `engram.compile_mod(..., priority="p2")` with pure-data offline fallback and `P2 -> P0` preemption safety, and write `reverie_meta.json` including `genre`, `project_tag`, `shard_index`, and `"distribution_tier": "private_local"`.
     - Include `genres_touched: dict[str, int]` and `shards_updated: list[str]` in `scan_once()` results so `AmbientMurmurEngine` can report rich genre-level progress!
   - Update `PreferenceProfiler.forget_study_root(...)` (and `refresh_profile()` topic domain aggregation) so forgetting `root_slug` removes **all** matching legacy (`reverie.rom.<root_slug>.aimod`) and sharded (`reverie.rom.<root_slug>.*.aimod`) directories, staging `.md` files (`<root_slug>*.md`), `corpus_file_index` rows, and `corpus_fts` rows cleanly!
4. **2-Stage Pinpoint `CorpusRecallRouter` (`src/reverie/memory/corpus_taxonomy.py` + `daemon.py`)**:
   - Implement `CorpusRecallRouter(db, engram, managed_mods_dir)`:
     - `recall(query: str, *, active_project: str | None = None, genre: str | None = None, limit: int = 4) -> dict[str, Any]`:
       1. Infers optional genre/root hints from `query` (e.g. `"ubuntu"` -> prioritizes `ssh_*ubuntu*` roots; `"デスクトップ"` / `"desktop"` -> prioritizes `ssh_*desktop*` roots; technical terms boost matching `genre`).
       2. Runs `db.search_corpus_fts(...)` + lightweight score re-ranking (boosting `active_project` / inferred `genre` / inferred PC root), returning top `limit` hits (`mod_id`, `root_slug`, `source_label`, `genre`, `project_tag`, `rel_path`, `excerpt_summary`, `score`) in `< 10 ms`.
       3. Builds a compact, scrubbed prompt snippet (`format_recall_context(hits, max_chars=1200)`) with zero OS usernames/IPs.
   - Add `GET /v1/memory/taxonomy` and `GET /v1/memory/recall?q=...&genre=...&limit=4` (loopback-only) to `ReverieDaemon`.
   - In `ReverieDaemon.handle_chat()`:
     - For normal partner chat / corpus questions, invoke `corpus_recall.recall(text, active_project=self.active_project, limit=4)`. When hits exceed relevance threshold, append `[想起されたローカル/SSH学習知識]` to `system_content`, include `"recalled_shards": [...]` in the `/v1/chat` response metadata, and when `:18080` is offline (`offline_degraded`), synthesize a helpful grounded Japanese/English answer summarizing the recalled shards + multi-PC state instead of a generic placeholder!

---

### Track 6-B: Silent Text-Only Murmur Observer Mode (`murmur_observer`) & Activity Feedback Learning (`src/reverie/config.py`, `src/reverie/senses/murmur_engine.py`, `episodes_db.py`, `preference_profiler.py`, `daemon.py`)

1. **Add 5th Presence Mode `"murmur_observer"` (`src/reverie/config.py` & `presence_controller.py`)**:
   - Update `VALID_PRESENCE_MODES` to:
     `("strict_silence", "silent_observer_rom", "murmur_observer", "companion_chat", "adaptive_learned")`.
   - Under `"murmur_observer"`:
     - **Audio & Focus-Steal Lock**: Proactive `voice_speak_stream` / `voice_tts_speak` / spoken background-job callbacks MUST remain **100% suppressed (`0` audio calls)**, identical to `silent_observer_rom`.
     - **Background Study Active**: Automatic idle ROM & SSH self-study ticks run continuously (respecting `IMMERSIVE_LOCK`, remote GPU `busy_defer_ssh`, and C: `100.0 GB` `STORAGE_FLOOR_FREEZE`).
     - **Text-Only Murmurs Enabled**: `AmbientMurmurEngine` emits sanitized 1-line text events (`event_type="ambient_murmur"`) onto `daemon.event_bus`.
2. **Persistence & Feedback Schema (`src/reverie/memory/episodes_db.py`)**:
   - Add table `activity_murmur_log`:
     ```sql
     CREATE TABLE IF NOT EXISTS activity_murmur_log (
         murmur_id TEXT PRIMARY KEY,
         created_at REAL NOT NULL,
         kind TEXT NOT NULL,
         pc_target TEXT NOT NULL DEFAULT 'notebook',
         inferred_genre TEXT NOT NULL DEFAULT 'general',
         inferred_activity TEXT NOT NULL DEFAULT '',
         murmur_text TEXT NOT NULL,
         feedback_verdict TEXT NOT NULL DEFAULT '',
         corrected_activity TEXT NOT NULL DEFAULT '',
         feedback_at REAL
     );
     ```
   - Skip DB `INSERT` when `telemetry.sample().storage_freeze_active` is `True` (strict `0 bytes` disk write during `100.0 GB` hard-floor freeze!).
3. **`AmbientMurmurEngine` (`src/reverie/senses/murmur_engine.py`)**:
   - Pure-stdlib thread-safe engine managing cooldowns, deduplication, privacy suppression, bilingual phrasing (`ja` / `en`), and feedback recording:
   - **Privacy Gate**: Before emitting any `activity_observation` murmur, verify `privacy_filter.check_probe(probe)` is NOT blocked (`0` murmurs while password managers, private browsing, or auth/payment windows are active!).
   - **Stream 1 — Self-Study Progress Murmurs (`on_study_scan_completed`)**:
     - Emits when `processed_files > 0` (when `presence_mode == "murmur_observer"` or on explicit `emit_murmur=True`), summarizing node label (`ノートPC` / `デスクトップPC` / `Ubuntu機` derived safely from `local` vs `linked_mesh_node`/`alias`), top `genre` localized label, `processed_files`, and `total_indexed_files` (e.g., JA: *"Ubuntu機の 3D・ゲーム開発に関するファイルを 12 件学習したよ（累計 1,002 件・シャード s01）"* / EN: *"Studied 12 3D & Game Dev files on ubuntu (1,002 total, shard s01)."*).
   - **Stream 2 — Multi-PC Activity Observation Murmurs (`evaluate_activity_transition`)**:
     - Inspects sanitized local snapshot (`foreground_exe`, `active_project`, `focus_state`) + sanitized `MultiPcMesh.get_status()` (`notebook`, `desktop`, `ubuntu` online/activity_state/GPU/CPU/foreground_app) + learned `confirmed_activities` hints from `EpisodesDB`:
     - Emits **only on meaningful state transitions or cooldown expiry** (default `min_activity_interval_sec = 90.0`, configurable for deterministic tests; deduplicated by `(pc_target, inferred_activity)` signature so it never spams identical lines!):
       - Examples:
         - Desktop GPU `>= 75%` while user edits code on Notebook: *"今デスクトップPCで高負荷なGPU処理（推論/ゲーム）を回しながら、ノートPCで開発作業をしているんですね！"*
         - Local coding/writing session detected with active project/genre: *"今ノートPCで AI・推論まわりのコード実装を進めているんですね！"*
         - Remote node transitions `heavy_game_or_compute -> idle`: *"デスクトップPCのGPU負荷が落ち着いたみたい。読み取り専用のSSH学習をそっと再開するね。"*
   - **Confirmation & Correction Learning (`record_feedback` + `/v1/chat` conversational correction)**:
     - `record_feedback(murmur_id: str | None, verdict: str, corrected_activity: str = "", corrected_genre: str = "") -> dict[str, Any]` (`verdict in ("confirm", "correct", "dismiss")`; if `murmur_id` is omitted, targets the latest `activity_observation` murmur).
     - Updates `activity_murmur_log`, records a `confirmed_activity` episode (`source_kind="murmur_confirmed"`), and triggers `PreferenceProfiler.refresh_profile(crystallize_mod=False)` so `workflow.confirmed_activities` (e.g., `"14:00-18:00 [desktop+notebook]: GPU推論 & コード開発"`) immediately reflects the user's confirmed ground truth!
     - Also support natural chat feedback in `daemon.handle_chat()` (`parse_murmur_feedback_instruction(text)` -> `route="murmur_feedback"`): when a recent `activity_observation` murmur exists (within 10 minutes) and the user says *"合ってるよ"* / *"そう、その通り"* (`confirm`) or *"違うよ、今はシェーダ調整をしてるよ"* / *"実況訂正: 今は記事執筆中"* (`correct`), record the feedback automatically and reply warmly!
   - Expose daemon endpoints (loopback-only):
     - `GET /v1/murmurs/recent?limit=20`
     - `POST /v1/murmurs/feedback` (`{murmur_id?, verdict: "confirm"|"correct"|"dismiss", corrected_activity?, corrected_genre?}`)
     - `POST /v1/murmurs/evaluate_once` (evaluates current local + multi-PC state once for GUI `[今すぐ実況チェック]` button & deterministic E2E tests).

---

### Track 6-C: Native Partner GUI, Bilingual `ui_i18n.py`, `/avatar` Speech Bubble & `/hud` Integration (`src/reverie/ui_i18n.py`, `src/reverie/gui/native_gui.py`, `src/reverie/server/ui_avatar.html`, `src/reverie/server/ui_hud.html`)

1. **`src/reverie/ui_i18n.py` (100% `JA == EN` Key Parity, `0` Simplified-CN Characters)**:
   - Add keys for:
     - 5th presence mode radio (`mode_murmur`: JA `"実況つぶやき学習 (文字のみ・音声なし)"` / EN `"Murmur Study (Text-Only, No Audio)"`)
     - Live Murmur & Activity Check card on Tab 1 (`murmur_section_title`, `btn_murmur_now`: `"今すぐ状況つぶやき"` / `"Check Activity Now"`, `btn_murmur_confirm`: `"合ってる"` / `"Confirm"`, `btn_murmur_correct`: `"訂正する"` / `"Correct"`, `dlg_murmur_correct_title`, `lbl_murmur_correct_prompt`)
     - Tab 3 Genre & Shard summary strip (`lbl_taxonomy_summary`: e.g. `"ジャンル内訳 & シャード数"` / `"Genre Breakdown & Shards"`).
2. **`src/reverie/gui/native_gui.py` (`< 45 MB` RAM, `< 100 ms` Non-Blocking Close Preserved)**:
   - Tab 1 (`相棒・プレゼンス`):
     - Add the 5th radio button `rb_murmur_study` (`value="murmur_observer"`).
     - Add a compact **「リアルタイム実況つぶやき（進捗・マルチPC行動確認）」** card displaying the latest murmur (`[時刻 · 対象PC] つぶやき本文`) plus **`[今すぐ状況つぶやき]`**, **`[合ってる]`**, and **`[訂正する]`** (opens a lightweight `Toplevel` entry dialog with `winfo_exists()` safety guard) buttons, auto-updating live whenever `_sse_listen_loop` receives `ambient_murmur`!
   - Tab 3 (`記憶・自己学習`):
     - Display a 1-line **ジャンル別知識＆シャード内訳ラベル** (`lbl_taxonomy_breakdown`, populated from `/v1/self_study/status` or `/v1/memory/taxonomy`, e.g. `シャード: 14個 · AI/LLM: 310 · 3D/Game: 220 · Docs: 460`).
   - Update `run_headless_self_check()` to assert `rb_murmur_study`, `lbl_murmur_latest`, `lbl_taxonomy_breakdown`, and `close_ms < 100.0`!
3. **`/avatar` Floating Murmur Bubble & `/hud` Feed (`ui_avatar.html < 68 KB`, `ui_hud.html < 62 KB`, `0` External URLs)**:
   - In `ui_avatar.html`, subscribe to `ambient_murmur` SSE events and show a soft glassmorphic speech bubble (`#murmurBubble`) with optional 1-click `👍` confirm button that auto-fades after 12 seconds (`0` audio playback!).
   - In `ui_hud.html`, render `ambient_murmur` items in the companion activity stream and bump displayed version to `v0.6.0`.

---

### Track 6-D: `v0.6.0` Release Hygiene, Docs, `export_public_repo.py` & Suite #16 (`16/16` Gate)

1. **Version & Public Export Sync (`0.6.0`)**:
   - Bump version to `0.6.0` in `pyproject.toml`, `src/reverie/__init__.py`, `SETUP-REVERIE.bat`, `src/reverie/server/ui_hud.html`, `README.md`, `README.ja.md`, `docs/00_MASTER_ARCHITECTURE.md` (mark Phase 6 `v0.6.0` complete once verified), and `docs/assets/reverie_core_architecture_overview.svg` (pure English, `< 60 MB RAM`).
   - Ensure `scripts/export_public_repo.py` includes `src/reverie/memory/corpus_taxonomy.py`, `src/reverie/senses/murmur_engine.py`, and `tests/test_taxonomy_recall_and_murmur_observer.py` with `0` violations.
2. **New Deterministic Test Suite #16 (`tests/test_taxonomy_recall_and_murmur_observer.py` — `6/6` Checks)**:
   - All tests silent & popup-free (`port=0`, `play_audio=False`, `withdraw=True`, synthetic temp directories only, `# synthetic-test-ip` on any synthetic RFC1918/CGNAT test literal):
     1. **Check 1 — Hybrid Genre & Project Classifier + Zero-PII Tagging**: Verify files across `ai_llm` (OpenVINO/GGUF notes), `gamedev_3d` (C#/VRM shader code), `app_web` (TSX/HTML UI), `system_ops` (PowerShell/SSH setup), `data_schema` (SQL), and `writing_docs` (Markdown essay) classify accurately in `< 1 ms`/file, and OS username segments in paths are 100% stripped from `project_tag`.
     2. **Check 2 — Micro-Shard `.aimod` Rotation & Unified Right-to-Forget**: Configure `max_files_per_shard=5`, ingest `13` files across 2 genres (`ai_llm` 8 files -> `s01` [5] + `s02` [3]; `gamedev_3d` 5 files -> `s01` [5]) on both local and simulated SSH roots; verify exact micro-shard `.aimod` directories (`reverie.rom.<slug>.<genre>.<proj>.s01.aimod`, `s02.aimod`) with `private_local` metadata, verify $O(1)$ rescan stability (existing files keep their `shard_index`), verify C: `100.0 GB` `STORAGE_FLOOR_FREEZE` writes `0 B`, and verify `POST /v1/self_study/forget_root` removes **all** shards + FTS5 rows!
     3. **Check 3 — 2-Stage FTS5 + CJK Bigram Recall & Grounded `/v1/chat` Integration**: Query `GET /v1/memory/recall` with unspaced Japanese queries (e.g. `"VRMシェーダのボーン制御"`, `"NPUプリエンプション設計"`) and malicious FTS5 operator strings (`'NEAR("a" * ) OR : --'`, confirming `HTTP 200` and `0` SQLite errors); verify `POST /v1/chat` injects recalled shard knowledge (`recalled_shards` non-empty) and answers accurately even when `:18080` is offline!
     4. **Check 4 — `murmur_observer` Zero-Audio Study Progress & Multi-PC Observation Murmurs**: Switch policy to `presence_mode="murmur_observer"`, run local + SSH scan and mock `pc-monitor` transition (`desktop` GPU `12% -> 89%` while `notebook` edits project); verify `ambient_murmur` SSE events fire for both `study_progress` and `activity_observation`, verify **`0` TTS/audio calls**, verify privacy shield blocks murmurs when active window is a password manager, and verify `0` raw hostnames/usernames/IPs in murmur text.
     5. **Check 5 — Confirmation & Correction Feedback Learning (`POST /v1/murmurs/feedback` & `/v1/chat` Correction)**: Submit both button feedback (`verdict="confirm"`) and natural chat correction (`"違うよ、今はVRMリグ調整をしてるよ"` -> `route="murmur_feedback"`); verify `activity_murmur_log` updates and `GET /v1/memory/preferences` contains the learned `workflow.confirmed_activities` profile!
     6. **Check 6 — Native GUI Headless Check (`< 100 ms` Close, `< 45 MB` RAM), Bilingual `ui_i18n` Parity, HTML Budgets & Suite #12 Clean Public Export (`4/4` PASS)**.
3. **Full 16/16 Regression Gate (`PYTHONIOENCODING=cp932`) & Audit Report**:
   - Refresh `.venv` editable install (`uv pip install -e . --no-deps`), run **all 16 test suites** under `PYTHONIOENCODING=cp932` (without `PYTHONUTF8`), verify `16/16` PASS (`59/59` checks), and write `docs/results/PHASE6_TAXONOMY_RECALL_AND_MURMUR_OBSERVER_AUDIT.md`.
