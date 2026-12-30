# Phase 5 (`v0.5.0`): Agentless SSH Read-Only Remote Self-Study (Windows Desktop / Ubuntu), Home LAN Multi-PC Context Mesh (`pc-monitor` `:8090` + Lightweight `reverie-satellite`) & Drop-In 3D VRM Hook

## 0. Background & Mission

`reverie-core` **`v0.4.1`** (`2c5c6b7`, `14/14` suites / `47/47` checks PASS) provides silent read-only local self-study (`silent_observer_rom`), broad workspace/`<USER_HOME>`/drive-root registration with $O(1)$ protected/cache subtree auto-skip, anti-bias round-robin subfolder sampling, a non-bypassable two-stage C: drive `100.0 GB` hard-floor guard (`STORAGE_FLOOR_FREEZE`), `PreferenceProfiler` with tombstone Right-to-Forget, and a zero-browser dark-slate **Native Partner GUI** (`~30 MB` open -> `0 MB` closed to tray).

In daily multi-machine workflows, however, the user operates across **both a Copilot+ Laptop (48 TOPS NPU) and SSH/LAN-connected companion machines** (such as a gaming/inference **Windows 11 Desktop PC** and an **Ubuntu Linux workstation**). Today:
1. `ReadOnlyCorpusLearner` only inspects drives mounted locally on the laptop; it cannot reach over SSH to read projects, notes, or design docs residing on the Desktop PC or Ubuntu machine.
2. When the user moves to the gaming Desktop PC, the laptop-resident partner has no awareness of whether the Desktop PC is asleep, idle, or running a heavy 3D game / GPU workload (unless bridged to the existing local `pc-monitor` Hub on `127.0.0.1:8090` or an optional lightweight desktop satellite).

**Phase 5 (`reverie-core v0.5.0`)** completes the Phase 1–5 master roadmap by uniting **Agentless SSH Read-Only Remote Self-Study** with the **Home LAN Multi-PC Context Mesh**, while keeping 100% of hostnames, SSH targets, LAN tokens, and learned `.aimod` data isolated inside gitignored `runtime/`:

1. **Agentless Cross-OS SSH Read-Only Remote Corpus Learner (`src/reverie/memory/ssh_remote_learner.py`)**:
   - Requires **zero new daemons** on the remote Windows 11 Desktop or Ubuntu PC: uses Windows built-in OpenSSH (`ssh.exe` with `BatchMode=yes`, `ConnectTimeout=2`) and a **stdin-fed pure read-only inspector** (zero shell-quoting bugs across Windows `cmd`/`PowerShell` and Linux `bash`, zero remote temp files, **`0 bytes` remote mutation**).
   - Performs $O(1)$ protected/cache subtree skipping, anti-bias top-level subfolder round-robin sampling, and $O(1)$ unchanged `(size_bytes, mtime_ns)` skipping **before** transferring file text over SSH (`1` SSH connection per tick!).
   - Gracefully skips in **`~2 s`** (`remote_offline_skipped` + `60 s` cooldown, `0` UI freeze) whenever the Desktop/Ubuntu PC is powered off or asleep, enforces the local C: drive **`100.0 GB` `STORAGE_FLOOR_FREEZE`** before writing, scrubs all secrets/usernames/LAN IPs, and compiles `runtime/managed_mods/reverie.rom.ssh_<alias>_<hash8>.aimod` (`"distribution_tier": "private_local"`).
2. **Home LAN Multi-PC Context Mesh (`src/reverie/senses/multi_pc_mesh.py` + `src/reverie/satellite/reverie_satellite.py`)**:
   - **Read-Only `pc-monitor` Hub Bridge (`127.0.0.1:8090`)**: Polls `GET http://127.0.0.1:8090/api/state` (`GET` only; **never** invokes mutating `POST /api/start|stop|profile/switch`), normalizing `pcs` (`notebook`, `desktop`, `ubuntu`, etc.), CPU/GPU utilization, VRAM, and disk headroom into sanitized multi-PC context.
   - **Game-Aware Cross-PC SSH Deferral (`defer_ssh_when_remote_busy=True`)**: When `pc-monitor` (or satellite heartbeat) shows the target remote PC running a heavy GPU workload / 3D game (`gpu_util >= 75%`), automatically defers background SSH study scans on that host so gaming frame pacing is untouched.
   - **Optional Lightweight Read-Only `reverie-satellite`**: Single-file pure-stdlib script (`python -m reverie.satellite`, `< 15 MB` RAM) for a secondary PC that scrubs foreground app/title + idle seconds locally via `PrivacyFilter` and posts to `POST /v1/mesh/satellite_heartbeat` authenticated via constant-time `hmac.compare_digest` Bearer token (all other `:18090` endpoints remain strictly `127.0.0.1` loopback-only `403`).
3. **Native Partner GUI Tab 3 SSH Manager, Tab 4 Multi-PC Mesh View & Drop-In 3D VRM Hook (`v0.5.0`)**:
   - Tab 3 manages both `[Local]` and `[SSH]` read-only study sources with a 1-click **`[接続テスト / Test SSH]`** button and unified Right-to-Forget; Tab 4 displays live Multi-PC Mesh cards; `AvatarService` exposes a zero-CDN local `.vrm` readiness metadata endpoint (`GET /v1/avatar/vrm_meta`) ready for future custom 3D `.vrm` drop-in.

---

## 1. Non-Negotiable Hard Invariants & Subagent Quota Routing

1. **Zero Extra Python Dependencies (`stdlib + psutil` Only)**:
   - Add **`0` extra pip packages** to `.venv` or `pyproject.toml` (no `paramiko`, no `fabric`, no `asyncssh`; use Python `subprocess` with Windows built-in `ssh.exe` + a pluggable `SshTransport` protocol for deterministic offline tests).
   - Keep `ReverieDaemon` resident Private RAM **`< 60 MB`**, idle CPU **`< 0.5%`**, and Native Partner GUI Private RAM **`< 45 MB`** while open / **`0 MB`** when closed to tray.
2. **Strict Remote & Local Read-Only Safety, `100.0 GB` Hard Floor & Zero-PII Public Hygiene (`GEMINI.md` §2.7)**:
   - **`0 bytes` remote mutation**: SSH inspector MUST never write, touch, chmod, delete, or create temp files on the remote machine, and `PcMonitorHubBridge` MUST issue **only** `GET` requests to `:8090`.
   - **Non-bypassable C: `100.0 GB` hard floor**: `STORAGE_FLOOR_FREEZE` halts SSH crawls before spawning `ssh.exe` and before writing any local staging / `.aimod` bytes.
   - **Zero PII / Zero LAN Leak**: Git-tracked files MUST contain **`0` OS usernames**, **`0` real SSH hostnames/aliases**, **`0` personal folder/character literals** (`_forbidden_literals()` in `scripts/export_public_repo.py`), **`0` unannotated RFC1918 LAN IPs**, and **`0` Simplified-Chinese leak characters**. Store all SSH targets, mesh URLs, and satellite tokens exclusively in gitignored `runtime/self_study.local.json` and `runtime/multi_pc_mesh.local.json`.
   - Preserve standing front-door rules in `README.md`, `README.ja.md`, and pure-English `docs/assets/reverie_core_architecture_overview.svg`: keep official catchcopy, bump version to `v0.5.0`, keep general `C# Game / App SDK` wording (`0` front-door prose mentions of a specific game engine while keeping `./sdk/godot_csharp/` links intact), and keep `ui_avatar.html < 68 KB` & `ui_hud.html < 62 KB` (`0` external URLs).
   - Leave `<WORKSPACE_ROOT>\engram-kernel-ai` and `<WORKSPACE_ROOT>\pc-monitor` **`0 bytes` untouched**, and **do NOT commit or push to GitHub during execution** (leave working tree uncommitted for independent audit).
3. **4-Tier Subagent Delegation (`GEMINI.md` §4)**:
   - Delegate disjoint module implementations / unit tests (Tier-3) via `claude-dispatcher` (`claude-sonnet-5-5-high` with Dual Quota Guard fallback) with strictly non-overlapping file ownership, and perform a Tier-4 security/concurrency review (`claude-opus-5-5-high` in `plan` mode, with direct `Gemini Neon` verification if fallback occurs) covering SSH option-injection prevention, stdin payload safety, Bearer token constant-time comparison, and non-loopback endpoint isolation.

---

## 2. Step-by-Step Implementation Plan

### Track 5-A: `remote_ssh_roots` Validation & Agentless Cross-OS SSH Read-Only Learner (`src/reverie/memory/self_study_config.py`, `src/reverie/memory/ssh_remote_learner.py`)

1. **Extend `SelfStudyConfig` with `remote_ssh_roots` (`src/reverie/memory/self_study_config.py`)**:
   - Add `"remote_ssh_roots"` to `_VALID_CONFIG_KEYS` (default `[]`) and `"add_ssh_root"`, `"remove_ssh_root"` to `_VALID_UPDATE_KEYS`, keeping 100% backward compatibility with existing `v0.4.x` `self_study.local.json` files.
   - Each normalized entry in `remote_ssh_roots`:
     ```json
     {
       "alias": "desktop_main",
       "ssh_target": "dev@desktop-host",
       "remote_path": "D:/Projects",
       "port": 22,
       "remote_os": "auto",
       "linked_mesh_node": "desktop",
       "enabled": true
     }
     ```
   - **`validate_remote_ssh_root(entry)`**:
     - `alias`: required string matching `^[a-z0-9][a-z0-9_-]{0,31}$` (lowercased; if it matches `_get_os_usernames_lower()`, auto-replace or reject with `SelfStudyConfigError` so raw OS usernames never appear in `root_slug`!).
     - `ssh_target`: required string (`1..128` chars), **must NOT start with `"-"` or `"."`**, must match strict regex `^(?![-.])[A-Za-z0-9._-]+(?:@[A-Za-z0-9._-]+)?$` (blocks `-oProxyCommand=...`, spaces, quotes, `;`, `|`, `&`, `$`, backticks, slashes, NUL).
     - `port`: integer in `[1, 65535]` (default `22`, reject booleans).
     - `remote_path`: required string (`1..512` chars), reject NUL / `\r` / `\n` / control chars and UNC `\\...`; reject direct targeting of sensitive remote directories (`/etc`, `/proc`, `/sys`, `/dev`, `/root/.ssh`, `~/.ssh`, `C:/Windows`, `C:/Program Files`, `C:/Program Files (x86)`, `C:/ProgramData`, or any path segment matching `.ssh`, `.aws`, `.gnupg`, `.kube`, `AppData`), while allowing broad remote paths (`/home/<user>`, `/home/<user>/workspace`, `~`, `C:/`, `D:/`, `D:/Workspace`) because the remote inspector prunes protected/cache subtrees automatically!
     - `remote_os`: `"auto" | "windows" | "posix"` (default `"auto"`).
     - `linked_mesh_node`: optional `[a-z0-9_-]{0,32}` (default `""`).
   - **`make_ssh_root_slug(alias, ssh_target, remote_path)`**:
     - Compute `digest = hashlib.sha256(f"{ssh_target.lower()}:{remote_path}".encode("utf-8")).hexdigest()[:8]` and return `f"ssh_{alias}_{digest}"` (`0` raw hostnames, `0` raw usernames, `0` IPs in `root_slug` or `mod_id`!).
2. **Pluggable Zero-Hang SSH Transport & Cross-OS Stdin Read-Only Inspector (`src/reverie/memory/ssh_remote_learner.py`)**:
   - Define `SshTransport` interface with default `SubprocessOpenSshTransport`:
     - Resolves `ssh.exe` via `shutil.which("ssh")` or `C:\Windows\System32\OpenSSH\ssh.exe`.
     - Invokes `subprocess.run` with `stdin=payload_bytes`, `capture_output=True`, `timeout=timeout_sec` (default `12.0 s` for scan, `4.0 s` for `test_connection`), `creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)` on Windows (**`0` console window flashes!**), and exact args:
       `[ssh_bin, "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=2", "-o", "ServerAliveInterval=3", "-o", "ServerAliveCountMax=1", "-o", "StrictHostKeyChecking=accept-new", "-p", str(port), ssh_target, remote_cmd]`
     - **Runner auto-selection (`remote_cmd`)**:
       - `"posix"` -> `"python3 -"`
       - `"windows"` -> `"python -"` (if exit code indicates `python` not found on Windows, transparently fall back once to `"py -3 -"` or `"powershell -NoProfile -NonInteractive -Command -"` read-only JSON listing/reader, caching the working runner per `alias`!).
       - `"auto"` -> try `"python3 -"` first, falling back to `"python -"` if exit code `127`/`9009`, and cache the winner per `alias`.
   - **Self-Contained Stdin Read-Only Python Inspector Script (`_REMOTE_READONLY_INSPECTOR_PY`)**:
     - Reads a single JSON config object from `sys.stdin` containing `{mode: "test" | "scan", remote_path, allowed_extensions, excluded_dirs, secret_patterns, max_file_kb, max_files_per_tick, bucket_cursor, known_files: {rel_path: [size_bytes, mtime_ns]}}`.
     - Uses **only** `os.path.expanduser`, `os.lstat`, `os.scandir`, `stat`, `hashlib`, and `open(..., "rb")` — **zero** `open(..., "w")`, `os.remove`, `shutil`, or mutating calls anywhere in the script!
     - Auto-skips symlinks/junctions/reparse points, Windows/Linux system directories (`/etc`, `/proc`, `/sys`, `/dev`, `/var`, `/run`, `Windows`, `Program Files*`, `ProgramData`, `$Recycle.Bin`, `System Volume Information`), credential/browser/cache directories (`AppData`, `.ssh`, `.aws`, `.gnupg`, `.kube`, `.cache`, `node_modules`, `.git`, `.venv`, `target`, `build`, `dist`, `runtime`, `.trash`, `.cargo`, `.nuget`, `.npm`, `site-packages`), secret filenames (`.env*`, `*secret*`, `*token*`, `*password*`, `*.pem`, `*.key`, `id_rsa*`, `id_ed25519*`), and binary files containing `\x00`.
     - Performs **top-level subfolder bucket round-robin** starting at `bucket_cursor`, skips files matching `known_files[rel_path] == [size_bytes, mtime_ns]` in $O(1)$ without transmitting file text, reads up to `max_files_per_tick` new/changed UTF-8 files, and writes a single JSON line to `sys.stdout`.
   - **Offline Resilience, Scrubbing, Hard-Floor Freeze & Crystallization (`SshRemoteCorpusLearner`)**:
     - If `telemetry.sample().storage_freeze_active` is `True`, return `frozen_disk_floor` immediately **before** spawning `ssh.exe` (`0` network calls, `0 B` written).
     - If the linked `MultiPcMesh` node reports `busy_defer_ssh == True` (e.g., Desktop GPU `>= 75%` during a 3D game) and `force=False`, return `{"status": "deferred_remote_busy", "alias": alias}`.
     - If SSH connection times out or fails (`returncode == 255` or ` subprocess.TimeoutExpired`), record `{"status": "remote_offline_skipped", "alias": alias}` with a `60 s` cooldown (unless `force=True` / `test_connection`), never raising unhandled tracebacks.
     - Scrub remote username (`ssh_target.split("@")[0]` if present), `/home/<user>` & `C:\Users\<user>` -> `<REMOTE_USER_HOME>`, private RFC1918 / Tailscale CGNAT IPs (`100.64.0.0/10`) -> `<LAN_HOST>`, and all secrets (`scrub_text_and_home()`), store index rows in `EpisodesDB.corpus_file_index` under `root_slug = make_ssh_root_slug(...)`, and crystallize `runtime/managed_mods/reverie.rom.<root_slug>.aimod` (`lifecycle_tier="rom_corpus"`, `distribution_tier="private_local"`, `priority="p2"` with offline pure-data fallback & `P2 -> P0` preemption safety).

---

### Track 5-B: Home LAN Multi-PC Context Mesh & Lightweight `reverie-satellite` (`src/reverie/senses/multi_pc_mesh.py`, `src/reverie/satellite/__init__.py`, `src/reverie/satellite/__main__.py`, `src/reverie/satellite/reverie_satellite.py`)

1. **Gitignored Mesh Configuration (`runtime/multi_pc_mesh.local.json`)**:
   - Thread-safe `MultiPcMeshConfig`:
     ```json
     {
       "enabled": true,
       "pc_monitor_url": "http://127.0.0.1:8090",
       "poll_interval_sec": 15.0,
       "defer_ssh_when_remote_busy": true,
       "remote_busy_gpu_pct": 75.0,
       "remote_busy_cpu_pct": 85.0,
       "allow_authenticated_lan_satellite": false,
       "satellite_shared_token": ""
     }
     ```
   - Validate `pc_monitor_url`: by default must be a loopback `http://127.0.0.1:<port>` or `http://localhost:<port>` URL (or explicit user-configured HTTP URL in `multi_pc_mesh.local.json`; reject `file://`, `ftp://`, credentials in URL).
2. **Read-Only `PcMonitorHubBridge` (`src/reverie/senses/multi_pc_mesh.py`)**:
   - Uses `_NO_PROXY_OPENER` (`ProxyHandler({})`) to issue **strictly read-only `GET <pc_monitor_url>/api/state`** (`timeout=1.2 s`).
   - Parses `pcs` dict from `pc-monitor` (`notebook`, `desktop`, `ubuntu`, or any configured node key):
     - Normalizes each node into a PII-scrubbed snapshot (**strip/replace raw `"host"` OS machine hostname with the clean node alias!**):
       `{node_id, online, source: "pc_monitor" | "satellite" | "merged", cpu_pct, gpu_util_pct, vram_used_mb, vram_total_mb, gpu_temp_c, disk_c_free_gb, activity_state: "offline" | "idle" | "active" | "heavy_game_or_compute", busy_defer_ssh: bool, foreground_app: str, foreground_summary: str, idle_sec: float | None, alerts: list[str], updated_at: float}`.
     - Gracefully returns `hub_online=False` (`0` tracebacks) when `:8090` is not running!
   - Integrates with `PreferenceProfiler` & `ReverieDaemon.handle_chat`:
     - Records sanitized cross-PC active node summaries (`[mesh:<node_id>]`) into `PreferenceProfiler` (`workflow.multi_pc_nodes` when multiple online nodes are observed) and exposes a concise 1-line `mesh_summary()` so asking *"デスクトップPC今どんな状態？"* / *"How is the desktop PC doing?"* in `/v1/chat` can report live node health & GPU/Disk status even in standalone/offline mode!
3. **Optional Single-File Read-Only `reverie-satellite` (`src/reverie/satellite/reverie_satellite.py`)**:
   - Pure-stdlib standalone script (`python -m reverie.satellite --hub http://<HUB_HOST>:18090 --node desktop --token-file ... --once`):
     - Reads foreground window executable/title + idle seconds (`Win32Probe` on Windows; `/proc/loadavg` + safe stub on Linux), runs `PrivacyFilter` + `scrub_sensitive_text()` **locally before transmission** (dropping/masking password managers, private browsing, auth/payment windows, and home paths!), and sends `POST /v1/mesh/satellite_heartbeat` with header `Authorization: Bearer <token>`.
   - **Strict Endpoint Isolation on `ReverieDaemon`**:
     - Keep `is_loopback_client` `403` enforcement untouched on **every** endpoint EXCEPT `POST /v1/mesh/satellite_heartbeat` when `mesh_config.allow_authenticated_lan_satellite is True` AND `len(mesh_config.satellite_shared_token) >= 24` AND `hmac.compare_digest(provided_bearer, expected_token)` succeeds (still enforcing `_prepare_early_reject()`, `Content-Type: application/json`, `<= 16 KB` body cap, and RFC1918 / Tailscale CGNAT `100.64.0.0/10` / loopback peer IP check — rejecting public WAN IPs with `403`!).

---

### Track 5-C: Daemon Endpoints, Native Partner GUI (Tab 3 SSH & Tab 4 Mesh) & 3D VRM Hook (`src/reverie/server/daemon.py`, `src/reverie/gui/native_gui.py`, `src/reverie/ui_i18n.py`, `src/reverie/avatar/avatar_service.py`)

1. **Loopback REST Endpoints (`src/reverie/server/daemon.py`)**:
   - `POST /v1/self_study/ssh_test`: dry-runs `SshRemoteCorpusLearner.test_connection(ssh_target, remote_path, port, remote_os)` (`<= 4 s` timeout) returning `{status: "ok" | "unreachable" | "invalid_path", remote_os_detected, top_entries_count, message}` (all strings scrubbed via `scrub_text_and_home`).
   - Extend `GET /v1/self_study/status`, `GET/POST /v1/self_study/config`, `POST /v1/self_study/scan_once`, and `POST /v1/self_study/forget_root`:
     - `scan_once` interleaves local `study_roots` and enabled `remote_ssh_roots` seamlessly (sharing `max_files_per_tick` or running 1 local + 1 remote slice when eligible, respecting `STORAGE_FLOOR_FREEZE` and `defer_ssh_when_remote_busy`).
     - `forget_root` accepts either a local path/slug OR an SSH alias / `ssh_<alias>_<hash8>` slug (`remove_config=True` removes from `remote_ssh_roots`, purges `corpus_file_index`, clears SSH cursor, and moves `reverie.rom.ssh_*.aimod` to `.trash/`!).
   - `GET /v1/mesh/status` & `GET/POST /v1/mesh/config`: returns live `MultiPcMesh` snapshot & updates `runtime/multi_pc_mesh.local.json` (never returning raw `satellite_shared_token` in `GET` responses — return `"token_configured": bool` instead!).
   - `POST /v1/mesh/satellite_heartbeat`: token-guarded satellite ingestion endpoint.
   - `GET /v1/avatar/vrm_meta`: in `AvatarService`, check optional `vrm_model_path` in `runtime/avatar.local.json` (or `runtime/avatar.vrm` inside Read-Only Asset Path Jail, `.vrm`/`.glb` extension + magic-byte `"glTF"` header check, `0` external URLs) and report `{vrm_available: bool, file_size_bytes: int, format: "glb_vrm" | None}` alongside `GET /v1/avatar/state`.
2. **Native Partner GUI Tab 3 & Tab 4 (`src/reverie/gui/native_gui.py`, `src/reverie/ui_i18n.py`)**:
   - Maintain 100% `set(STRINGS["ja"]) == set(STRINGS["en"])` key parity (`0` Simplified-CN characters, `< 45 MB` open RAM -> `0 MB` closed).
   - **Tab 3 (`記憶・自己学習` / `Memory & Self-Study`)**:
     - Study folders table shows both `[Local]` and `[SSH]` rows (`ssh://<alias> (<remote_path>)`, slug, indexed count / status).
     - Add compact SSH addition bar or modal dialog **`[+ SSHリモート追加 / + Add SSH Remote]`** with fields `Alias` (e.g. `desktop`), `SSH (user@host / alias)`, `Remote Path` (e.g. `D:/Workspace` or `/home/user/work`), `Port` (`22`), **`[接続テスト / Test SSH]`**, and **`[追加 / Add]`**!
   - **Tab 4 (`マルチPC・プライバシー` / `Multi-PC & Privacy`)**:
     - Add **Home LAN Multi-PC Mesh (`pc-monitor :8090`)** section at top of Tab 4 showing `Hub (:8090): 連携中 / Connected` (or `未起動 (自動待機) / Offline (Standby)`), a compact treeview/table of nodes (`Node`, `State`, `CPU / GPU`, `Disk Free`, `Activity`), and `[今すぐ更新 / Refresh Mesh]`.

---

### Track 5-D: `SETUP-REVERIE.bat`, Docs (`v0.5.0`), Suite #15 (`6/6` Checks) & Full `15/15` Audit

1. **Templates, Version Bump & Documentation (`v0.5.0`)**:
   - Bump version to `0.5.0` in `pyproject.toml`, `src/reverie/__init__.py`, `scripts/export_public_repo.py` (`DEFAULT_COMMIT_MESSAGE`), `README.md`, `README.ja.md`, `docs/00_MASTER_ARCHITECTURE.md` (Phase 5 status -> `完了 (v0.5.0)`), and `docs/assets/reverie_core_architecture_overview.svg` (`v0.5.0 · Apache-2.0`).
   - Update `SETUP-REVERIE.bat` (pure ASCII + CRLF `\r\n`) to include `"remote_ssh_roots": []` in `runtime/self_study.example.json` and seed `runtime/multi_pc_mesh.example.json` if absent.
2. **Create Suite #15 (`tests/test_ssh_remote_study_and_multi_pc_mesh.py`, 6 deterministic zero-popup checks)**:
   - **Check 1 — SSH Config Validation & Option-Injection Block**:
     - Verify `-oProxyCommand=calc`, `-V`, `user@host;rm -rf /`, `user@host with space`, `remote_path="/etc"`, `remote_path="~/.ssh"`, `remote_path="C:/Windows"`, and raw OS username as `alias` are all rejected (`HTTP 400`); verify clean Windows (`D:/Workspace`) and Ubuntu (`/home/dev/projects`) SSH entries succeed (`HTTP 200`) and `make_ssh_root_slug` contains **`0`** raw usernames/hosts.
   - **Check 2 — Cross-OS SSH Read-Only Crawl, Fair Round-Robin, Scrubbing & `100.0 GB` Freeze**:
     - Execute `_REMOTE_READONLY_INSPECTOR_PY` directly via a local Python subprocess mock `SshTransport` against a temporary simulated remote tree containing 3 sibling remote projects (`proj_alpha` with 8 files, `proj_beta` with 2, `proj_gamma` with 2), `.ssh/id_rsa`, `.env`, `.cache/`, embedded `AKIA...` / `password` / remote username / synthetic LAN IP `192.168.50.25` `# synthetic-test-ip`.
     - Verify: **`0` bytes mutated** in simulated remote tree; Tick 1 (`max_files_per_tick=3`) samples **1 file from each of the 3 remote projects**; `.ssh`/`.env`/`.cache` are skipped; compiled `reverie.rom.ssh_<alias>_<hash>.aimod` (`private_local`) contains **`0`** raw secrets/usernames/LAN IPs; Tick 2 skips unchanged remote files in $O(1)$; and setting `disk_free_gb_override = 99.2` (`< 100.0 GB`) freezes SSH scan with **`0` transport invocations and `0 B` written**!
   - **Check 3 — Sleeping/Offline Desktop Fast Skip (`ssh.exe` Real Timeout) & Right-to-Forget**:
     - Test against a closed local TCP port (`127.0.0.1:<closed_port>`) using real `SubprocessOpenSshTransport` (if `ssh.exe` is present): verify `BatchMode=yes` + `ConnectTimeout=2` finishes in **`< 5.0 s`** with `status == "remote_offline_skipped"` and **`0` popups / `0` tracebacks**.
     - Verify `POST /v1/self_study/forget_root` on `ssh_<alias>_<hash>` moves `reverie.rom.ssh_*.aimod` to `.trash/`, purges `corpus_file_index`, and removes config cleanly.
   - **Check 4 — `PcMonitorHubBridge` (`:8090/api/state`) & Game-Aware SSH Deferral**:
     - Stand up an ephemeral mock `:8090/api/state` HTTP server returning `pcs` (`notebook`, `desktop` with `gpu.util=84%`, `ubuntu` with `online=False`) + a raw `"host": "RAW-DESKTOP-HOSTNAME"` field.
     - Verify `GET /v1/mesh/status` classifies `desktop` as `heavy_game_or_compute` (`busy_defer_ssh=True`), scrubs `"RAW-DESKTOP-HOSTNAME"` (`0` leak!), and `scan_once` automatically defers SSH crawl on `desktop` (`deferred_remote_busy`) until `desktop` GPU drops to `10%`, after which `scan_once` proceeds!
   - **Check 5 — Authenticated `reverie-satellite` Security & Non-Loopback Isolation**:
     - Verify `POST /v1/mesh/satellite_heartbeat` rejects requests when `allow_authenticated_lan_satellite=False` (`403`), rejects missing/wrong Bearer tokens (`403`), rejects public WAN `X-Forwarded-For: 198.51.100.7` (`403`), accepts valid 32-char Bearer token from LAN peer updating sanitized foreground context (while scrubbing password-manager titles!), and confirm `POST /v1/policy` with `X-Forwarded-For` STILL returns `403`!
   - **Check 6 — Headless Native GUI (Tab 3 SSH & Tab 4 Mesh), VRM Hook, i18n Parity & OSS Clean Export**:
     - Verify `GET /v1/avatar/vrm_meta` with a synthetic 12-byte `"glTF"` header stub in temp runtime, verify `ui_i18n.py` `JA == EN` parity (`0` Simplified-CN chars), run `python -m reverie.gui --headless-self-check` (`< 45 MB` open -> `0 MB` closed), and run `tests/test_oss_release_readiness.py` (`4/4 PASS`).
3. **Full `15/15` Regression Gate & Audit Report**:
   - Run all **`15/15` test suites** (`53/53` checks) under `PYTHONIOENCODING=cp932` (`PYTHONUTF8` unset) confirming `100% PASS`, verify `<WORKSPACE_ROOT>\engram-kernel-ai` and `<WORKSPACE_ROOT>\pc-monitor` have `0 B` diff, and write **`docs/results/PHASE5_SSH_REMOTE_STUDY_AND_MULTI_PC_MESH_AUDIT.md`** in Japanese (leave working tree uncommitted for independent review).
