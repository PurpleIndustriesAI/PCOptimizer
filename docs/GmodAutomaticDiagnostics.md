# GMod automatic diagnostics and material fallback repair

Updated: 10 November 2026 (prior 2 November 2026 revision archived in `docs/archive/GmodAutomaticDiagnostics-20261102.md` and `.html`).

The Optimizer watches Garry's Mod console freshness, Steam addon download results, and missing material fallback shims automatically. It records problems locally, provisions safe client side material fallbacks for standard Half Life 2 citizen subgroups (`group01`, `group02`, `group03`, `group03m`), bounds active benchmark and incident history by archiving older records, and can queue bounded Steam verification.

## Installation and use

The package entry point starts `pc_optimizer.gmod_watch` when the GUI launches, while the persistent controller runs under the Windows Scheduled Task `\PC Optimizer Game Priority` (`pythonw.exe -m pc_optimizer.cli monitor`). A temporary companion can attach to an existing Optimizer process with `pythonw -m pc_optimizer.gmod_watch --parent-pid PID`. One Windows file lock prevents duplicate observers.

Open `%LOCALAPPDATA%/PCOptimizer/gmod-watch/latest.html` for the offline report. Matching Markdown and JSON files contain the same evidence. Up to 40 active incident snapshots and 40 active benchmark sessions are retained in the primary files, while older superseded sessions are automatically moved to `%LOCALAPPDATA%/PCOptimizer/archive/`.

In Steam, open Garry's Mod properties and keep `-condebug` in launch options. Start a new game process when the current session is finished. Optimizer records fixed error categories and counts rather than copying private player chat.

## Automatic Half Life 2 citizen VMT fallback provisioning (10 November 2026)

On 10 November 2026, root cause analysis of a 5.6 to 7.0 FPS stall during multiplayer sessions ("Jerma's Glee : Hunting...") revealed **752,456** synchronous `CMaterial::PrecacheVars: error loading vmt file` errors in `D:\SteamLibrary\steamapps\common\GarrysMod\garrysmod\console.log` (80.99 MB), of which **742,142** (98.6%) were for four missing material paths:
* `materials/models/humans/male/group01/eyeball_l.vmt` (262,394 errors)
* `materials/models/humans/male/group01/eyeball_r.vmt` (262,394 errors)
* `materials/models/humans/male/group01/mouth.vmt` (217,198 errors)
* `materials/models/humans/male/group01/glint.vmt` (156 errors)

In Source Engine's `hl2_misc_dir.vpk`, those `.vmt` definitions and their `.vtf` textures live at the parent `materials/models/humans/male/` and `materials/models/humans/female/` level rather than inside `group01/`, `group02/`, `group03/`, or `group03m/`. When Workshop NPCs or playermodels are compiled with `$cdmaterials "models/humans/male/group01/"` alone, Source searches all 84 mounted Workshop `.gma` archives and 9 `.vpk` archives on every frame and synchronously appends to `console.log`.

To prevent this permanently:
1. `gmod_repair.ensure_citizen_vmt_fallbacks()` automatically provisions lightweight `.vmt` shims in `garrysmod/materials/models/humans/male/{group01,group02,group03,group03m}/` (`mouth.vmt`, `eyeball_l.vmt`, `eyeball_r.vmt`, `dark_eyeball_l.vmt`, `dark_eyeball_r.vmt`, `glint.vmt`, `pupil_l.vmt`, `pupil_r.vmt`, `grn_pupil_l.vmt`, `grn_pupil_r.vmt`) and `female/{group01,group02,group03,group03m}/` (`fmouth.vmt`, `mouth.vmt`, `eyeball_l.vmt`, `eyeball_r.vmt`, `dark_eyeball_l.vmt`, `dark_eyeball_r.vmt`, `glint.vmt`, `pupil_l.vmt`, `pupil_r.vmt`), plus `materials/glass/glasswindow_frosted.vmt`, pointing `$basetexture` and `$iris` to the valid base textures inside `hl2_misc_dir.vpk`.
2. `GameBooster._gmod_fixes()` calls `ensure_citizen_vmt_fallbacks()` automatically every 10 minutes alongside `gmod_multicore.apply()` and `gmod_voice_permission.apply()`.
3. `gmod_doctor.check(fix=True)` also invokes `ensure_citizen_vmt_fallbacks()` whenever missing `models/humans/` assets appear in `console.log`.

## Diagnosis and repair limits

| Evidence | Meaning | Action |
| :--- | :--- | :--- |
| Missing `models/humans/{male,female}/group01..03m/*.vmt` | Model compiled with subgroup `$cdmaterials` only | Healed automatically by `ensure_citizen_vmt_fallbacks()` |
| Dynamic Workshop Nextbot material race (`jerma985/*`) | Server spawns NPC before client `steamworks.DownloadUGC` finishes | Extract critical `.vmt`/`.vtf`/`.mdl` assets from local Workshop `.gma` into `garrysmod/` |
| Missing Lua include | Required script is absent or empty | Identify addon ownership and dependencies |
| Invalid callback argument | Addon supplied text where an API expects a function | Correct the addon source through its author |
| Steam Locking Failed | Steam could not replace an open addon archive | Leave the game normally, let Steam finish, then rejoin |

## Automatic console asset self healing and 70% opacity lower right warning overlay

* **`gmod_repair.heal_console_missing_assets()`:** Automatically scans `garrysmod/console.log` for any `CMaterial::PrecacheVars: error loading vmt file`, `KeyValues Error: RecursiveLoadFromBuffer: got NULL key in file`, and `Failed to load sound "...wav", file probably missing from disk/repository` messages, and provisions lightweight valid `.vmt` and 204-byte RIFF PCM silent `.wav` fallbacks (`275` total files provisioned on 10 November 2026) so `CMaterial::PrecacheVars` and `S_LoadSound` never stall the main thread walking 84 `.gma` and 9 `.vpk` archives.
* **`perf_overlay.py` (70% Opacity Red Warning Overlay & Logger):** Whenever FPS drops, P99/max frame times spike, the window stops responding, or server UDP ping/packet loss spikes, `PerfWarningEvaluator` and `PerfWarningOverlay` render a click-through, non-activating (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE`) `70%` opacity red text warning in the lower right corner of the gaming display stating the live metrics and exact `WHY:` root cause, and log every warning episode to `%LOCALAPPDATA%\PCOptimizer\perf-warnings.jsonl` and `%LOCALAPPDATA%\PCOptimizer\perf-warnings.log` (with automatic 5 MB archive rotation).
* **Automatic Source Server Discovery & UDP `A2S_INFO` Ping (`incidents.py`):** `GameSampler` discovers the connected server IP:port (`203.0.113.10:27019`) from `console.log` and measures live UDP `A2S_INFO` latency when `latency.json` is unavailable on public servers (`sv_allowcslua 0`).

## Bounded storage and automatic archiving

Whenever `store.append_benchmark()` records an automatic GMod incident or benchmark session and the total count exceeds `MAX_ACTIVE_BENCHMARKS` (40), older superseded entries are automatically moved to `%LOCALAPPDATA%\PCOptimizer\archive\benchmarks-archive-YYYYMM.json`. On 10 November 2026 this reduced `benchmarks.json` from 264 sessions (36.35 MB) to 40 active sessions (6.20 MB), eliminating a 36 MB synchronous disk write every 45 seconds during gameplay.
