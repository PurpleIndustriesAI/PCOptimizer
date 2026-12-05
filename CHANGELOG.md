# PC Optimizer Changelog

All notable changes to PC Optimizer are documented here. Entries describe what changed in the
software. Machine specific tuning notes and per incident forensics are kept in the maintainer's
private operations log and are deliberately excluded from this public history.

## 1.7.0

### Command Core app conversion and public release
* Added an `app.json` manifest so PC Optimizer installs and is managed as a Command Core app rather
  than only as a standalone package. The headless `crew` interface, CLI and bundled skill are
  declared through the manifest.
* Rebranded the agent integration surface and skill to Command Core.
* Removed hardcoded user and machine specific paths from source and tests in favour of environment
  variable resolution (`%LOCALAPPDATA%`, `%USERPROFILE%`, `%APPDATA%`).
* Sanitized the repository for public release: no usernames, no local hardware identifiers, no
  secrets. Published under a single contributor identity with clean history.

## 1.6.x

### Game first CPU scheduling
* While Auto Game Turbo is active and a real game runs, game processes retain AboveNormal CPU
  priority while agent applications and recognized browser helpers are capped at Normal. Existing
  Idle and BelowNormal classes are respected. This is a scheduling preference, not a CPU
  reservation or a measured FPS guarantee.
* Reserved a dedicated logical CPU for the voice and chat client during gameplay and stopped the
  guard from throttling or re-demoting pinned communication apps.

### Measured gaming telemetry
* FPS, 1% lows and frame pacing are read from PresentMon events and native counters. Synthesized
  FPS values were removed; unavailable measurements are reported as unavailable rather than guessed.
* Added adaptive performance monitoring, network link sensing and a diagnostic suite for loading
  stalls, with storage and latency evidence.

### Overlay and display routing
* Added configurable size, opacity and alignment for the performance warning overlay and made it
  click through, so it never intercepts input.
* Side display routing sweeps new and auxiliary windows off the primary gaming display while
  excluding owned popups and context menus from routing.

### Monitor and hardware inspection
* Monitor scanning reads only public model identity and connection type. Serial numbers are not
  queried or transmitted. Physical capability and active VRR are reported as separate, unverified
  facts when they cannot be measured.

## Earlier releases
* Core resource engines: Auto Game Turbo prioritizer, paging file delegator, PSU power safety caps,
  anti-cheat UEFI and Secure Boot diagnostics, asset streaming accelerator, and offline hardware and
  temperature inspection. See the in app release notes under `pc_optimizer/docs/` for feature detail.
