[English](./README.md) | [日本語](./README.ja.md)

# reverie-core

![version](https://img.shields.io/badge/version-v0.3.2%20Public%20Beta-blue) ![license](https://img.shields.io/badge/license-Apache--2.0-green) ![deps](https://img.shields.io/badge/deps-stdlib%20%2B%20psutil-lightgrey)

**Build a secretary, an assistant, and a partner truly your own.** — *A 27 MB zero-overhead resident companion AI that works quietly beside your coding, research, and daily workflows—combining 50 Hz 2.5D lip-sync conversation, async System-1/System-2 background execution, tunable privacy delegation, and private local memory growth (`engram-kernel-ai` powered).*

![reverie-core Architecture Overview](./docs/assets/reverie_core_architecture_overview.svg)

`reverie-core` (CLI: `reverie`) is a resident partner layer for Copilot+ PCs (48 TOPS NPU, 16-32 GB RAM) and standard Windows workstations. It lives quietly alongside IDEs, meetings, creative work, and games without stealing CPU/GPU resources, memory bandwidth, or focus. It can stay silent while you concentrate, chat naturally with 50 Hz lip-sync, delegate heavy log/research tasks to a background worker, and crystallize your private memories into `.aimod` files while you are idle.

`reverie-core` embeds no LLM weights, NPU graphs, OCR, or speech engines. The "brain and senses" come from `engram-kernel-ai` over loopback HTTP / SSE (`http://127.0.0.1:18080`).

---

## 3-Step Quickstart

1. **Setup** — run `SETUP-REVERIE.bat`. It is one-click and idempotent: it creates or reuses `.venv`, installs `psutil` + `reverie-core`, and prepares the gitignored `runtime/` directory and `runtime/avatar.example.json`.
2. **Preview** — run `PREVIEW-REVERIE-DEMO.bat` for an instant standalone browser preview (`/avatar` and `/ui`) with the built-in procedural 2D avatar and a 1-click **Test 50Hz Lip-Sync Demo**. It works even before `engram-kernel-ai` `:18080` is installed, and connects automatically once `:18080` comes online.
3. **Pair & reside** — install `engram-kernel-ai` (`v0.6.0` / `v0.7.1` on `:18080`, 48 TOPS NPU), then launch `START-REVERIE-TRAY.bat` for zero-console Win32 tray residency and the `< 0.2 s` zero-browser **Native Partner GUI** (`~20-30 MB` open / `0 MB` released on close to tray, live `:18080` NPU boot progress, and cross-synced `日本語 ⇄ English` UI). Reopen the native console anytime with `OPEN-REVERIE-GUI.bat`.

```powershell
cd <WORKSPACE_ROOT>\reverie-core
.\SETUP-REVERIE.bat            # 1. one-click setup
.\PREVIEW-REVERIE-DEMO.bat     # 2. standalone 2.5D avatar demo (:18090)
.\START-REVERIE-TRAY.bat       # 3. tray residency + Native GUI (pass --minimized for silent start)
.\OPEN-REVERIE-GUI.bat         # 4. reopen Native Partner GUI anytime (0 MB when closed)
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
- **Zero-Browser Native Partner GUI (`v0.3.2`)**: Dark-slate `tkinter/ttk` console (`~20–30 MB` while open, **`0 MB` released immediately** when closed to system tray) with live 3-state `:18080` NPU boot progress (`engram_loading` / `paired_online` / `standalone_demo`), 1-click 2.5D `/avatar` launch, and real-time cross-synced **`日本語 ⇄ English`** switching across Native GUI, Win32 Tray, 2.5D `/avatar` Stage, and Web `/hud` via `/v1/ui/prefs` + SSE.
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
| `Alt+Shift+A` | Open the `/avatar` Stage |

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
| Phase 3.2 | `v0.3.2` | **Current** | Zero-browser dark-slate Native Partner GUI (`0 MB` closed to tray), live `:18080` NPU boot progress, cross-synced `日本語 ⇄ English` UI |
| Phase 4 | `v0.4.0` | Planned | `silent_observer_rom`: read-only incremental knowledge / preference learning into `.aimod`, memory inspector UI |
| Phase 5 | `v0.5.0` | Planned | Multi-PC Context Mesh over a home LAN, drop-in 3D VRM body |

---

## Documentation

- [`GEMINI.md`](./GEMINI.md): project charter, tunable policies, mod safety boundaries
- [`docs/00_MASTER_ARCHITECTURE.md`](./docs/00_MASTER_ARCHITECTURE.md): master architecture (Phase 1-5)
- [`docs/results/PHASE1_V05_SENSORY_MVP_AUDIT.md`](./docs/results/PHASE1_V05_SENSORY_MVP_AUDIT.md): Phase 1 audit report
- [`docs/results/PHASE2_V06_DUAL_BRAIN_AUDIT.md`](./docs/results/PHASE2_V06_DUAL_BRAIN_AUDIT.md): Phase 2 audit report
- [`docs/results/PHASE3_AVATAR_TRAY_AND_SDK_AUDIT.md`](./docs/results/PHASE3_AVATAR_TRAY_AND_SDK_AUDIT.md): Phase 3 audit report
- [C# Game / App SDK Guide](./sdk/godot_csharp/README.md): single-file `.NET 8` client & 50 Hz lip-sync integration

---

## License

Licensed under the [Apache License, Version 2.0](./LICENSE).
