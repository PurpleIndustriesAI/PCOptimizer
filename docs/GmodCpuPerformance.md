# Automatic GMod CPU and background performance

Updated: 10 November 2026 (prior 2 November 2026 revision archived in `docs/archive/GmodCpuPerformance-20261102.md` and `.html`).

A verified Windows CPU performance preference, multicore rendering config healer, unfocused frame rate sustainer, and background burst hog isolator with live game thread evidence and automatic restoration.

## What Optimizer now does

1. **Main Client HighQoS and AboveNormal Priority:** Every five seconds, `GmodCpuWatch` and `GameBooster` identify the main GMod client (`gmod.exe` in `D:\SteamLibrary\steamapps\common\GarrysMod\bin\win64\gmod.exe`), exclude Chromium (`--type=renderer`, `--type=gpu-process`, `--type=utility`) helpers from `active_games`, request Windows HighQoS, and apply `AboveNormal` CPU priority and Memory Priority `5`.
2. **Multicore Rendering and Unfocused Sleep Prevention (`gmod_multicore.py` and `background_performance.py`):**
   * Writes both `fps_max_nofocus 0` and `engine_no_focus_sleep 0` alongside `gmod_mcore_test 1` and `mat_queue_mode 2` in `garrysmod/cfg/autoexec.cfg`.
   * Automatically heals `garrysmod/cfg/config.cfg` whenever `mat_queue_mode "-2"` or `engine_no_focus_sleep "50"` would otherwise override `autoexec.cfg` and cap GMod to 20 FPS (or 7 FPS under Lua load) when the user clicks a browser or editor on a side monitor.
3. **Immediate Confinement of Multi Core Background Burst Hogs (`game_core_guard.py`):**
   * Confines sustained background CPU hogs (`>= 25%` of one core for 2 samples, or `>= 15%` in wide mode) to background CPU sets (`SetProcessDefaultCpuSets`), turns on `EcoQoS`, and drops I/O priority to `IO_PRIORITY_VERY_LOW`.
   * **10 November 2026 upgrade:** Any non-protected background process spiking to `>= 200%` of one core (`EXTREME_HOG_CPU_PCT = 200.0`, 2+ full cores in a single 5 second sample) is confined **immediately on the first sample** rather than waiting for 2 consecutive samples. This catches periodic 1 sample burst hogs such as the 60 second `D:\odysseus` `discover_models()` port scan (`PID 17596`, which previously spiked to `368%` CPU for 5 seconds every minute and escaped a 2 sample streak threshold).
4. **Odysseus Model Discovery Caching and Shared HTTP Client (`D:\odysseus\src\model_discovery.py`):**
   * Replaced 50 thread per-port `httpx.get()` calls (which created 72+ fresh SSL contexts and enumerated the Windows CryptoAPI certificate store every 60 seconds, burning 101,277.9 CPU seconds) with a shared `httpx.Client`, `CREATE_NO_WINDOW` on `tailscale status --json`, and a 300 second discovery cache (`use_cache=True` in `warmup_ping_urls()`).

## Validation (10 November 2026)

* 34 focused unit tests in `test_game_core_guard.py`, `test_gmod_multicore.py`, `test_gmod_repair.py`, and `test_gmod_doctor.py` passed in 0.93s.
* Live PresentMon capture (`gmod-incident-recorder.json`, `PID 34980`) verified that average FPS rose from **5.6 FPS** (`frame_time_p99_ms: 265.25 ms`) to **118.16 FPS** (`frame_time_p99_ms: 13.67 ms`) and sustained **115.44 FPS** (`p99: 17.39 ms`), while main thread saturation dropped from **99.6%** (`sustained_samples: 8`) to **91.7%** (`status: verified`, `cpu_performance_pct: 159.3%`).
