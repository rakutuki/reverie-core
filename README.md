[English](./README.md) | [日本語](./README.ja.md)

# reverie-core

![version](https://img.shields.io/badge/version-v0.13.0%20Public%20Beta-blue) ![license](https://img.shields.io/badge/license-Apache--2.0-green) ![deps](https://img.shields.io/badge/deps-stdlib%20%2B%20psutil-lightgrey)

**Build a secretary, an assistant, and a partner truly your own.** — *A 27 MB zero-overhead resident companion AI that works quietly beside your coding, research, and daily workflows—combining 50 Hz 2.5D lip-sync conversation, async System-1/System-2 background execution, tunable privacy delegation, and private local memory growth (`engram-kernel-ai` powered).*

![reverie-core Architecture Overview](./docs/assets/reverie_core_architecture_overview.svg)

`reverie-core` (CLI: `reverie`) is a resident partner layer for Copilot+ PCs (48 TOPS NPU, 16-32 GB RAM) and standard Windows workstations. It lives quietly alongside IDEs, meetings, creative work, and games without stealing CPU/GPU resources, memory bandwidth, or focus. It can stay silent while you concentrate, chat naturally with 50 Hz lip-sync, delegate heavy log/research tasks to a background worker, and crystallize your private memories into `.aimod` files while you are idle.

`reverie-core` embeds no LLM weights, NPU graphs, OCR, or speech engines. The "brain and senses" come from `engram-kernel-ai` over loopback HTTP / SSE (`http://127.0.0.1:18080`).

---

## 3-Step Quickstart

1. **Setup** — run `SETUP-REVERIE.bat`. It is one-click and idempotent: it creates or reuses `.venv`, installs `psutil` + `reverie-core`, and prepares the gitignored `runtime/` directory and `runtime/avatar.example.json`.
2. **Preview** — run `PREVIEW-REVERIE-DEMO.bat` for an instant standalone browser preview (`/avatar` and `/ui`) with the built-in procedural 2D avatar and a 1-click **Test 50Hz Lip-Sync Demo**. It works even before `engram-kernel-ai` `:18080` is installed, and connects automatically once `:18080` comes online.
3. **Pair & reside** — install `engram-kernel-ai` (`v0.6.0` / `v0.9.0` on `:18080`, 48 TOPS NPU), then launch `START-REVERIE-TRAY.bat` for zero-console Win32 tray residency and the `< 0.2 s` zero-browser **Native Partner GUI** (`~20-30 MB` open / `0 MB` released on close to tray, live `:18080` NPU boot progress, and cross-synced `日本語 ⇄ English` UI). Reopen the native console anytime with `OPEN-REVERIE-GUI.bat`.

```powershell
cd <WORKSPACE_ROOT>\reverie-core
.\SETUP-REVERIE.bat            # 1. one-click setup
.\PREVIEW-REVERIE-DEMO.bat     # 2. standalone 2.5D avatar demo (:18090)
.\START-REVERIE-TRAY.bat       # 3. tray residency + Native GUI (pass --minimized for silent start)
.\OPEN-REVERIE-GUI.bat         # 4. reopen Native Partner GUI anytime (0 MB when closed)
.\OPEN-REVERIE-OVERLAY.bat     # 5. frameless Win32 click-through desktop mascot (Alt+Shift+L lock)
```

> Port conventions: `:18080` = `engram-kernel-ai`, `:18090` = `reverie-core`. `:8080` is reserved for an upstream desktop LLM (`<LAN_UPSTREAM_HOST>:8080`) and is never bound locally.

---

## Public Mechanism vs. Private Persona Architecture

The learning **mechanism** is public OSS. Everything the user **learns, owns, or draws** stays in a private local vault, 100% gitignored on the user's own disk.

| | Public OSS (Git-tracked) | Private Local Vault (gitignored, never published) |
| :--- | :--- | :--- |
| Code | `src/`, `sdk/` | — |
| Avatar | `ui_avatar.html` procedural 2D fallback | `runtime/avatar.local.json`, custom 26-layer PNG rigs |
| Setup | `SETUP-REVERIE.bat`, `*.example.json` templates | — |
| Memory | Schemas and learning algorithms | `runtime/episodes.db`, `presence_affinity`, user preference profile |
| Mods | Mod lifecycle / governance code | `runtime/managed_mods/*.aimod` (`"distribution_tier": "private_local"`) |
| Release | `scripts/export_public_repo.py` (export sanitizer) | Never exported unless it passes an explicit sanitization check |

Autonomously generated `.aimod` files default to `"distribution_tier": "private_local"`. Only `"sanitized_shareable"` mods that pass the export check can be shared.

---

## Architecture Highlights

- **Zero-bloat**: `stdlib + psutil` only. No LangChain, no vector DB daemon, no Electron, no web framework. Resident Private RAM **`26.65 MB`**, idle CPU **`0.00%`**.
- **Horizon 2 / Step 3D-1 Zero-Dependency D3D11 + DirectComposition Transparent 3D VRM Desktop Overlay (`v0.13.0`)**: Adds an isolated, opt-in native 3D desktop overlay (`reverie.overlay_3d`, `OPEN-REVERIE-OVERLAY-3D.bat`) built purely on Python `stdlib` + `psutil` and Windows 10/11 system DLLs (`d3d11.dll`, `dxgi.dll`, `d3dcompiler_47.dll`, `dcomp.dll`, `gdiplus.dll`) — zero WebView2 and zero extra pip packages. Supports `WS_EX_NOREDIRECTIONBITMAP` + `DXGI_ALPHA_MODE_PREMULTIPLIED` zero-fringe alpha compositing, `Alt+Shift+L` 100% click-through lock & hover ghost-fade, GPU `vs_5_0`/`ps_5_0` MToon morph+skinning (0 per-frame Python vertex loops), 2-pass `VRMC_node_constraint-1.0`, Zero-GC NatuPy bust physics, `:18090` SSE lip-sync/`embodied_state` sync, 2.5D default preservation (`backend: "25d" | "3d_vrm"`), and automatic `0 MB` fallback to lightweight 2.5D during `IMMERSIVE_LOCK` 3D games.
- **Horizon 1 Morning Briefing, Safe Clipboard Assist & Screen Assist v2 (`v0.12.0`)**: Adds `< 15 ms` `MorningBriefingEngine` (`GET/POST /v1/briefing/morning`, `POST /v1/briefing/focus`, SQLite `daily_focus_plans`, 1-turn focus-goal pinning synced into `WorkingMemory` & evening `DailyDigest`, plus non-intrusive 1x/day morning & 3h-return auto kickoff with `0` interruptions during games/privacy/silence), explicit-trigger-only zero-surveillance `ClipboardAssist` (`POST /v1/assist/clipboard`, `Alt+Shift+C` global hotkey, 64-bit safe Win32 `CF_UNICODETEXT` single read, 3-layer privacy/secret shield that discards raw private keys/API tokens with `0` bytes stored, and 4-way auto-triage into `StuckDiagnosis` / `ResearchEngine` / `CommitmentLedger` / summary+note handoff), and `ScreenQueryBridge` v2 (`Alt+Shift+Q` / "check the error on my screen" auto-joining screen OCR into `StuckDiagnosisEngine` & `WorkingMemory`).
- **Horizon 1 Stuck-Error Assist & Cross-Route Working Memory (`v0.11.0`)**: Upgrades `BuildLogWatcher` v2 (10 language/toolchain error patterns, 40-line Head+Tail traceback capture, normalized `error_fingerprint` repeat detection, and Path-Jail-safe project log auto-discovery) paired with deterministic `< 25 ms` `StuckDiagnosisEngine` (3-point local join across past self-learned `error_resolutions` `[E1]`, pinpoint ±10-line read-only workspace source context `[E2]`, and 17k corpus recall `[E3]`, plus natural-language fix learning and silent 1-line `murmur_observer` hints) and 5-slot `WorkingMemoryScratchpad` (`focus_topic`, `last_error_context`, `last_finding`, `recent_entities`, `session_constraints` with TTL, SQLite restart recovery, `< 1 ms` deictic commitment expansion, unified save-to-note across Research/DualBrain/StuckDiagnosis/DailyDigest, and strict `<= 1,600`-char 4-block NPU prompt budget).
- **Horizon 1 Assistant Intelligence & Action-Intent State Bus (`v0.10.0`)**: Upgrades `reverie-core` from passive recall into an active evidence-backed resident secretary using pure stdlib (`0` extra deps): SSRF-hardened `ResearchEngine` (`POST /v1/research/query` + `/v1/chat` URL/X-post 3-tier read + opt-in lightweight public Web search + multi-extension workspace code scanner + 17k corpus fusion + 1-turn save-to-note handoff), bilingual natural-language `CommitmentLedger` (`GET/POST /v1/commitments`, `POST /v1/commitments/update`, `ActionRunner` rollback, `FocusFSM`-aware non-intrusive reminders, `DailyDigest` integration, and `0`-byte C: `100.0 GB` freeze protection), and live `embodied_state` SSE wiring (`listening` / `searching` / `thinking` / `eureka` / `speaking` / `consolidating` / `idle_wander` / `idle_relax`) driving procedural gaze, status pills, and expressions across the 2.5D overlay, Web Avatar Stage, Web HUD, and Native GUI.
- **Zero-CDN WebGL2 VRM 1.0 Runtime Polish (`v0.9.1`)**: Upgrades the `<= 36 KB` zero-CDN WebGL2 VRM renderer (`vrm_webgl_lite.js`) and `/avatar` stage with natural A-pose arm lowering, reload-free WebGL2 context reuse across `vrm_3d ⇄ layered_25d` / outfit / power-saver transitions (with automatic canvas recovery on GPU context loss), 2-pass cascaded `VRMC_node_constraint-1.0` convergence, full standard + custom expression mapping (`shy`, `serious`, `jitome`, `sparkle`, `smug`, `teary` with generic preset fallbacks), and VRM 1.0 `overrideBlink` / `overrideMouth` / `overrideLookAt` compliance.
- **3-Layer Conversational Recall, Multi-Turn Continuity, Daily Digest & 1-Click Activity Forgetting (`v0.9.0`)**: Unifies `17,000+` self-study corpus shards, multi-PC activity logs (`notebook` / `desktop` / `ubuntu` with user-confirmed/corrected labels prioritized), and learned habits directly into `/v1/chat` under a strict `<= 1,600`-char prompt budget (`Layer A` recency/active-project/diversity-capped shard recall + elliptical follow-up expansion, `Layer B` compact multi-PC & habit snapshot, `Layer C` 30-min multi-turn `chat_turns` sliding window). Includes `< 15 ms` zero-PII `GET/POST /v1/memory/daily_digest` (with optional C: `100.0 GB` floor-guarded `.aimod` crystallization and TTS/50 Hz lip-sync narration), natural temporal recap chat routing, `POST /v1/memory/forget_activity` (window/PC scoped Right-to-Forget), and 1-click Daily Digest / memory-source badges / 24h Forget controls in Native GUI & Web HUD.
- **End-to-End TTS Speech × 50 Hz 5-Vowel Lip-Sync & Persistent Multi-Monitor Desktop Mascot (`v0.8.0`)**: Connect `engram-kernel-ai` (`:18080`) WinRT TTS speech, deterministic `< 1 ms` 50 Hz 5-vowel (`aa/ii/uu/ee/oo/sil`) fallback lip-sync, and real-time reply speech bubbles seamlessly across the transparent Win32 mascot, `/avatar` Stage, and `/hud`, with persistent `tts_voice_enabled` / `auto_mute_tts_in_game` preferences and instant `POST /v1/voice/stop` (`Alt+Shift+X`) mouth closure. The transparent mascot faithfully restores its saved coordinates (with negative-coordinate multi-monitor safe clamping), bottom-center anchored scaling (`50%–150%`), opacity, and click-through lock state across restarts, with right-click & Native GUI scale/reset/TTS controls.
- **Win32 Per-Pixel Alpha Click-Through Desktop Mascot & First-Class 2.5D / Zero-CDN 3D VRM Multi-Model Switcher (`v0.7.4`)**: Launch a native frameless transparent desktop mascot (`OPEN-REVERIE-OVERLAY.bat`, `< 35 MB` open / `0 MB` closed, `ΔGDI == 0, ΔUSER == 0`) compositing 2.5D Live2D-style PNG layers or procedural 2D + Phase 6 `ambient_murmur` speech bubbles directly on Windows 11. Press **`Alt+Shift+L`** (or click Lock in GUI/tray/chat) to apply OS-level `WS_EX_TRANSPARENT | WS_EX_NOACTIVATE` for **100% mouse click/drag/wheel pass-through** to editors and 3D games, with automatic hover ghost-fade (`alpha 255 -> 72`). Manage multiple character profiles (2.5D folders or local `.vrm`/`.glb` files) via 1-click GUI dialogs (`GET /v1/avatar/catalog`, `POST /v1/avatar/register_source`, `0` raw OS paths exposed), keeping lightweight `layered_25d` as the `"auto"` first-class default while loading the self-contained zero-CDN WebGL2 VRM 0.x/1.0 runtime (`/v1/avatar/vrm_runtime.js`) strictly on demand and auto-downgrading `vrm_3d -> layered_25d (12 fps)` during 3D games!
- **Hierarchical Genre Taxonomy, Micro-Shard `.aimod` Rotation & 2-Stage Pinpoint Corpus Recall (`v0.6.0`)**: Zero-GPU deterministic classifier (`ai_llm`, `gamedev_3d`, `app_web`, `system_ops`, `writing_docs`, `data_schema`, `general`) automatically splits large local + SSH corpora into compact micro-shards (`reverie.rom.<root_slug>.<genre>.<project_tag>.s<NN>.aimod`, capped at 40 files / 96K chars per shard), indexes them into SQLite FTS5 with CJK bigrams for sub-10 ms unspaced Japanese/English recall (`GET /v1/memory/recall`, `GET /v1/memory/taxonomy`), and injects scrubbed grounding directly into `/v1/chat`.
- **Silent Text-Only Murmur Observer Mode & Activity Feedback Learning (`v0.6.0`)**: The 5th presence mode (`"murmur_observer"`) keeps proactive TTS audio and focus-stealing popups physically locked to `0` while emitting gentle 1-line text-only murmurs (`ambient_murmur`) for self-study progress and multi-PC activity transitions to Native GUI, `/avatar`, and `/hud`, learning from 1-click `[Confirm]` / `[Correct]` buttons or natural chat replies (`workflow.confirmed_activities`).
- **Agentless SSH Read-Only Remote Self-Study & Home LAN Multi-PC Context Mesh (`v0.5.0`)**: Crawl projects on SSH-connected Windows 11 Desktop or Ubuntu machines with **zero extra remote daemons** (`ssh.exe` with `BatchMode=yes`, `ConnectTimeout=2`, stdin-fed read-only inspector, `0 bytes` remote mutation, $O(1)$ protected/cache skip, fair round-robin sampling, and C: drive `100.0 GB` hard-floor protection). Bridge read-only to `pc-monitor` (`127.0.0.1:8090`, `GET` only) and optional Bearer-authenticated `reverie-satellite` to automatically defer SSH scans whenever a remote PC is running a heavy 3D game/GPU workload (`gpu_util >= 75%`), plus drop-in local `.vrm`/`.glb` readiness metadata (`GET /v1/avatar/vrm_meta`).
- **Silent Read-Only Self-Study & `100.0 GB` C: Drive Hard-Floor Guard (`v0.4.1`)**: Select `"silent_observer_rom"` (`Silent ROM Study`) for `0` unsolicited interruptions while `ReadOnlyCorpusLearner` incrementally crawls broad whitelisted folders (multi-project workspaces, `<USER_HOME>`, or entire drives) strictly read-only (`open(..., "rb")`, $O(1)$ auto-skip for system/credential/`AppData`/cache/`runtime` trees, fair round-robin subfolder sampling, and full secret & `<USER_HOME>` scrubbing) and `PreferenceProfiler` synthesizes non-invasive workflow habits (`0` keylogging / `0` raw clipboard) into private `.aimod` cartridges. A two-stage disk guard (`115.0 GB` `CONSOLIDATE` -> `100.0 GB` `STORAGE_FLOOR_FREEZE`) physically halts all new background writes (`0 bytes`) before C: drive free space can dip below `100.0 GB`, with 1-click Right-to-Forget controls in Native GUI Tab 3 (`Memory & Self-Study`).
- **Zero-Browser Native Partner GUI (`v0.5.0`)**: Dark-slate `tkinter/ttk` console (`~20–30 MB` while open, **`0 MB` released immediately** when closed to system tray) with live 3-state `:18080` NPU boot progress (`engram_loading` / `paired_online` / `standalone_demo`), C: drive `100.0 GB` headroom meter, unified Local + SSH Memory Inspector (Tab 3), live Home LAN Multi-PC Mesh view (Tab 4), 1-click 2.5D `/avatar` launch, and real-time cross-synced **`日本語 ⇄ English`** switching across Native GUI, Win32 Tray, 2.5D `/avatar` Stage, and Web `/hud` via `/v1/ui/prefs` + SSE.
- **3-Tier Brain + Async Dual-Brain (System-1 / System-2)**: Layer 0 perception & privacy, Layer 1 resident hippocampus with sentence-level streaming TTS and `P0/P1/P2` preemption (measured **`38.82 ms`** `P2 -> P0`), Layer 2 async background workers with a `TurnTakingCallbackGate`. Heavy requests get an instant NPU acknowledgement while a background worker does the research.
- **Tunable privacy**: `cached_fast` precheck in **`0.004 ms`**, plus verbal / chat TTL unlock via `grant_temporary_unlock(scope, ttl_sec)`. Secrets are scrubbed before any long-term `.aimod` write.
- **2.5D Avatar Stage** (`/avatar`): 50 Hz `tts_speech_chunk` (`rms_envelope_50hz` + `viseme_peaks`) lip-sync, 5 vowels, independent iris gaze, 2nd-order spring hair physics, outfit switching, built-in procedural 2D fallback, and a **12 fps power-saver** while a 3D game is in the foreground.
- **Incremental `BuildLogWatcher`**: tails build logs and reports stalls and errors without rescanning.
- **`ModGovernor` 4-layer safety**: autonomous mod edits are limited to `runtime/managed_mods/` with `"authored_by": "reverie-core"`; pruned mods go to `.trash/` and are one-click restorable.
- **3-Tier Safe Agency**: Level 0 automatic non-destructive learning, Level 1 ambient whisper (no focus steal), Level 2 approved actions (one-time token + audit log + `rollback`).

---

## Global Hotkeys

| Hotkey | Action |
| :--- | :--- |
| `Alt+Shift+R` | Quick Chat |
| `Alt+Shift+Q` | Screen Ask |
| `Alt+Shift+X` | Barge-In / Stop TTS |
| `Alt+Shift+A` | Show / Hide Desktop Mascot Overlay (or `/avatar` Stage) |
| `Alt+Shift+L` | Toggle Mascot Click-Through Lock (`WS_EX_TRANSPARENT`) |
| `Alt+Shift+C` | Safe On-Demand Clipboard Assist (Error / URL / Todo / Summary) |

---

## HTTP / SSE API & C# Game / App SDK

```powershell
# Trigger the built-in 50 Hz lip-sync demo utterance
curl -X POST http://127.0.0.1:18090/v1/avatar/demo_utterance

# Subscribe to the event stream (tts_speech_chunk, gaze_target_xy, emotion tags, ...)
curl -N http://127.0.0.1:18090/v1/events/stream
```

For games and desktop apps (.NET 8 / C# 12), a single-file, zero-dependency SDK (`ReveriePartnerClient.cs`) bundles `LipSync50HzPlayer`:

```csharp
using Reverie.Client;

using var client = new ReveriePartnerClient("http://127.0.0.1:18090");
var lipSync = new LipSync50HzPlayer();

await foreach (ReverieSseEvent evt in client.SubscribeEventsAsync(replay: 0, ct: ct).ConfigureAwait(false))
{
    lipSync.IngestEvent(evt); // tts_speech_chunk / barge_in / gaze / emotion
}
// In your per-frame update loop: call lipSync.Update(delta) and read lipSync.MouthOpen / lipSync.CurrentVowel
```

Details: [C# Game / App SDK Guide](./sdk/godot_csharp/README.md)

---

## Roadmap

| Phase | Version | Status | Scope |
| :--- | :--- | :---: | :--- |
| Phase 1 | `v0.1.0` | Done | Win32 perception, tunable `PolicyConfig`, verbal TTL unlock, `cached_fast` precheck, sleep `.aimod` crystallization, Ambient HUD |
| Phase 2 | `v0.2.0` | Done | Sentence-level streaming TTS, `P2 -> P0` preemption, async Dual-Brain, 1-click approved actions + rollback |
| Phase 3 | `v0.3.0` | Done | 2.5D Avatar Stage, zero-console Win32 tray + hotkeys, incremental `BuildLogWatcher`, C# Game / App SDK |
| Phase 3.1 | `v0.3.1` | Done | Apache-2.0 release, one-click setup, standalone demo preview, bilingual docs, public export sanitizer |
| Phase 3.2 | `v0.3.2` | Done | Zero-browser dark-slate Native Partner GUI (`0 MB` closed to tray), live `:18080` NPU boot progress, cross-synced `日本語 ⇄ English` UI |
| Phase 4 | `v0.4.0` | Done | `silent_observer_rom` read-only incremental corpus & preference learning, C: drive `100.0 GB` `STORAGE_FLOOR_FREEZE` guard, Native GUI Memory & Self-Study Inspector with Right-to-Forget |
| Phase 4.1 | `v0.4.1` | Done | Broad study-root registration (workspaces / `<USER_HOME>` / drive roots), $O(1)$ protected & cache subtree auto-skip, anti-bias round-robin subfolder sampling & domain profiling |
| Phase 5 | `v0.5.0` | Done | Agentless SSH read-only remote self-study (Windows Desktop / Ubuntu), Home LAN Multi-PC Context Mesh (`pc-monitor` `:8090` + game-aware SSH deferral + `reverie-satellite`), Tab 3/4 GUI & drop-in 3D VRM readiness hook |
| Phase 6 | `v0.6.0` | Done | Hierarchical genre taxonomy, micro-shard `.aimod` rotation, 2-stage FTS5 + CJK bigram corpus recall in `/v1/chat`, and silent text-only `murmur_observer` mode with confirmation/correction learning across Native GUI, `/avatar`, and `/hud` |
| Phase 7 | `v0.7.4` | Done | Win32 per-pixel alpha click-through desktop mascot overlay (`WS_EX_TRANSPARENT` + `Alt+Shift+L` + hover ghost-fade + murmur bubble), multi-profile 2.5D/3D VRM switcher with stage pan/zoom/reset, dark high-contrast GUI comboboxes, fine-grained browser activity murmurs, and Engram offline fast-skip circuit breaker |
| Phase 8 | `v0.8.0` | Done | End-to-end Engram TTS speech × 50 Hz 5-vowel lip-sync & reply speech bubbles across mascot/Stage/HUD, persistent TTS & game auto-mute preferences, `POST /v1/voice/stop` (`Alt+Shift+X`) instant closure, and multi-monitor safe mascot coordinate/scale/opacity/lock persistence with bottom-center scaling & GUI/context-menu controls |
| Phase 9 | `v0.9.0` | Done | 3-layer conversational memory injection (`<= 1,600` chars) with recency/activity/diversity shard recall, elliptical follow-up expansion, 30-min multi-turn continuity, `< 15 ms` zero-PII Multi-PC `DailyDigestEngine` (`GET/POST /v1/memory/daily_digest` + C: `100.0 GB` floor-guarded `.aimod` crystallization), `POST /v1/memory/forget_activity`, and 1-click Daily Digest / memory-badge / 24h Forget UI in Native GUI & Web HUD |
| Phase 9.1 | `v0.9.1` | Done | Zero-CDN WebGL2 VRM 1.0 runtime hotfix (`<= 36 KB`): natural A-pose arm lowering, reload-free WebGL2 context reuse & lost-context canvas recovery across 3D/2.5D/outfit/power-saver transitions, 2-pass cascaded `VRMC_node_constraint-1.0` convergence, expanded standard + custom expressions with generic fallbacks, and VRM 1.0 `overrideBlink` / `overrideMouth` / `overrideLookAt` compliance |
| Phase 10 | `v0.10.0` | **Released** | Horizon 1 Assistant Intelligence: SSRF-hardened `ResearchEngine` (URL / X-post 3-tier / opt-in Web / multi-extension local code + 17k shards + `DualBrain` evidence injection), bilingual `CommitmentLedger` (natural-language tasks & reminders, `FocusFSM` non-intrusive proactivity, `ActionRunner` rollback, `DailyDigest` integration), and live `embodied_state` SSE action-intent bus wired to 2.5D overlay, Web Avatar Stage, Web HUD, and Native GUI |
| Phase 11 | `v0.11.0` | **Released** | Horizon 1 Stuck-Error Assist & Cross-Route Working Memory: `BuildLogWatcher` v2 (10 patterns, 40-line Head+Tail capture, normalized `error_fingerprint`, safe log auto-discovery), `< 25 ms` 3-point `StuckDiagnosisEngine` + self-learned `error_resolutions` + `murmur_observer` text hints, and 5-slot `WorkingMemoryScratchpad` (deictic task handoff, unified save-to-note, session constraints, `<= 1,600`-char 4-block budget, REST API & GUI/HUD controls) |
| Phase 12 | `v0.12.0` | **Published** | Horizon 1 Morning Briefing, Safe Clipboard Assist & Screen Assist v2: `< 15 ms` `MorningBriefingEngine` (`daily_focus_plans`, 1-turn focus pinning, `DailyDigest` continuity, non-intrusive auto kickoff), zero-background-polling `ClipboardAssist` (`Alt+Shift+C`, 3-layer secret/privacy shield, 4-way auto-triage), and `ScreenQueryBridge` v2 OCR -> `StuckDiagnosis` + `WorkingMemory` integration |
| Phase 13 | `v0.13.0` | **Current** | Horizon 2 / Step 3D-1 Zero-Dependency D3D11 + DirectComposition Transparent 3D VRM Desktop Overlay (`reverie.overlay_3d`, `OPEN-REVERIE-OVERLAY-3D.bat`): `WS_EX_NOREDIRECTIONBITMAP` Premultiplied MToon HLSL `vs_5_0`/`ps_5_0`, GPU morph+skinning, 2-pass `VRMC_node_constraint-1.0`, Zero-GC NatuPy bust physics, `:18090` SSE sync, `2.5D <-> 3D` hot-switch in GUI/HUD/chat, and automatic 3D-game `0 MB` fallback to 2.5D |

---

## Documentation

- [`GEMINI.md`](./GEMINI.md): project charter, tunable policies, mod safety boundaries
- [`docs/00_MASTER_ARCHITECTURE.md`](./docs/00_MASTER_ARCHITECTURE.md): master architecture (Phase 1-7)
- [`docs/results/PHASE1_V05_SENSORY_MVP_AUDIT.md`](./docs/results/PHASE1_V05_SENSORY_MVP_AUDIT.md): Phase 1 audit report
- [`docs/results/PHASE2_V06_DUAL_BRAIN_AUDIT.md`](./docs/results/PHASE2_V06_DUAL_BRAIN_AUDIT.md): Phase 2 audit report
- [`docs/results/PHASE3_AVATAR_TRAY_AND_SDK_AUDIT.md`](./docs/results/PHASE3_AVATAR_TRAY_AND_SDK_AUDIT.md): Phase 3 audit report
- [C# Game / App SDK Guide](./sdk/godot_csharp/README.md): single-file `.NET 8` client & 50 Hz lip-sync integration

---

## License

Licensed under the [Apache License, Version 2.0](./LICENSE).
