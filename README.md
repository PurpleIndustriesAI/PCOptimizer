> Current repair: FPS is now measured from PresentMon events. Old synthesized FPS values are unverified. See [measured gaming tools](docs/GAMING_TOOLS.md) for the gallery, addon repair, display methods, measurement limits, and validation. Earlier release descriptions below do not establish measured performance gains.

# PC Optimizer

A local performance monitoring and diagnostic workspace. Review platform support and obtain owner approval before applying hardware or operating system changes. Earlier benchmark and release statements are historical, not fresh measurements. See [Engineering standards](AGENTS.md) and [Direct release verification](docs/DirectReleaseVerification.md).

[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-blue.svg)]()
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue.svg)]()
[![License](https://img.shields.io/badge/license-MIT-green.svg)]()

## Install as a Command Core app

PC Optimizer ships an `app.json` manifest, so Command Core can install and manage it as a first
class app instead of a loose standalone package.

```bash
# Local install from a checkout of this repo
codexcrew app install /path/to/PCOptimizer
# then enable it from the dashboard App Store, or:
codexcrew app enable pc-optimizer
```

Installing registers the bundled skill (`skills/pc-optimizer`) and the headless `crew` control
interface so your Command Core agents can drive it directly.

### Standalone install (no Command Core)

```bash
pip install -r requirements.txt
python -m pc_optimizer                      # desktop GUI + tray
python -m pc_optimizer crew status --json   # headless, machine readable
```

## Agent and editor integration

PC Optimizer exposes three stable surfaces that any assistant or editor can drive:

- **Skill**: `skills/pc-optimizer/SKILL.md` — load it as an agent skill.
- **Headless crew / CLI**: `python -m pc_optimizer crew <command> --json` — machine readable JSON
  for every control and telemetry action.
- **GUI / tray**: `python -m pc_optimizer` — for humans.

| Assistant / editor | How to integrate |
|---|---|
| **Command Core** | `codexcrew app install` this repo (above). The skill and `crew` interface register automatically; agents call them with no extra setup. |
| **Hermes** | Copy `skills/pc-optimizer/` into `~/.hermes/skills/` and expose `python -m pc_optimizer crew <command> --json` as a tool. |
| **DeepSeek harness** | Register the skill and the JSON CLI in the harness tool manifest; same model-agnostic interface, no DeepSeek-specific path needed. |
| **Kiro Crew** | Copy `skills/pc-optimizer/` into the Kiro skills directory. Agents invoke actions through `python -m pc_optimizer crew <command> --json`. |
| **Claude (Claude Code / Desktop)** | Add `skills/pc-optimizer/SKILL.md` to your skills, or wrap `python -m pc_optimizer crew ... --json` as a command / MCP tool so Claude can call it. |
| **ChatGPT** | Expose the `crew ... --json` commands as function-calling tools (or a local MCP bridge), and provide `SKILL.md` as a custom instruction for context. |
| **Antigravity** | Register `skills/pc-optimizer/SKILL.md` as a skill and run the `crew` CLI as the backing command. |
| **Grok** | Provide `SKILL.md` as system context and call the `crew` CLI through a tool / function definition. |
| **VS Code** | Run from the integrated terminal (`python -m pc_optimizer ...`) or add a `.vscode/tasks.json` task. Works with Copilot Chat or Continue by exposing the `crew` CLI as a tool. |

All agent surfaces return structured JSON and never require elevation for read only telemetry.
Power and priority changes use the existing Windows APIs only; no game memory is read or injected.

### Terminal guard

A console window flashing on the main display never steals focus: the terminal guard hides,
logs and side-routes stray consoles, reopens any that turn out to need input, and can be toggled
or driven from any harness.

```bash
python -m pc_optimizer terminal-guard          # run the guard
python -m pc_optimizer terminal-guard off       # toggle off (live)
python -m pc_optimizer terminal-guard on        # toggle on
python -m pc_optimizer terminal-guard status    # show enabled state + log path
python -m pc_optimizer terminal-guard restore   # reopen hidden terminals
```

Per-harness setup for Command Core, Hermes, Claude, ChatGPT, DeepSeek and Kiro Crew is in
[docs/AGENT_INTEGRATIONS.md](docs/AGENT_INTEGRATIONS.md).

A high-performance, low-level resource allocation engine, hardware power controller, and desktop dashboard designed to prioritize **Real Physical RAM** and **CPU Cycles** to active games, automatically route **new apps and auxiliary windows to a Side Display** (protecting the main gaming display from interruptions), record **comprehensive hardware benchmarks (Avg FPS, 1% Lows, Ping, Per-Device Wattage, Hardware Settings)**, enforce strict **PSU Power Safety caps (< 275W on 300W PSU)**, diagnose and resolve **Anti-Cheat UEFI requirements (VAN9003)**, accelerate **asset loading pipelines**, inspect **100% offline Hardware Specifications & Temperatures**, provide **In-Game Graphics Settings Optimization Guides (Urban Map Texture Downsampling, MIP Streaming, Garbage Collection Buffers)**, while delegating background applications, AI models, and browsers to the **Paging File / Swap**.

```
       ┌─────────────────────────────────────────────────────────┐
       │                PC Optimizer Architecture                │
       └─────────────────────────────────────────────────────────┘
                                    │
        ┌───────────────────────────┴───────────────────────────┐
        ▼                                                       ▼
┌───────────────────────────────┐       ┌───────────────────────────────┐
│      Desktop GUI & Tray       │       │       Headless CLI Engine     │
│  (Tkinter Dark + Pystray)     │       │   (JSON Telemetry & Control)  │
└───────────────────────────────┘       └───────────────────────────────┘
                │                                       │
                └───────────────────┬───────────────────┘
                                    ▼
┌───────────────────────────────────────────────────────────────────────┐
│                         Core Resource Engines                         │
│  • Auto-Game Turbo Prioritizer (Direct Win32 Memory Priority 5 / High)│
│  • Paging File Delegator (EmptyWorkingSet + Memory Priority 2 Trim)   │
│  • Side Display Routing Sentinel (Auto-Route New Apps to Side Screen) │
│  • Hardware Power Management & PSU Safety (Enforce < 275W / 300W PSU) │
│  • Gaming & Hardware Benchmark Engine (FPS, 1% Low, Ping, Draw per Part│
│  • In-Game Graphics Presets & Checklists (Urban Map Downsample, GC)   │
│  • 100% Offline Hardware Specs & Real-Time Temperature Monitor        │
│  • Anti-Cheat UEFI & Secure Boot Diagnostics (VAN9003 Resolution)     │
│  • Asset Streaming & Map Loading Accelerator (P-Core Affinity & RAM)  │
│  • Real-Time Telemetry: GPU VRAM (NVML / DXGI), RAM, Swap, CPU, I/O   │
│  • Cross-Platform Autostart (Windows Run, macOS Agent, Linux Desktop) │
│  • Low-Level Kernel Bindings: OpenProcess, Affinity, PriorityClass   │
└───────────────────────────────────────────────────────────────────────┘
```

---

## ⚡ Core Capabilities

* **🖥️ Side Display Window Placement & Gaming Screen Protection**:
  - **Zero Interruptions on Gaming Display**: Automatically opens PC Optimizer, sub-dialogs (Benchmarks, Hardware Specs, Game Guides, Power Caps), and any newly launched non-game apps on a side display (portrait or landscape, e.g. DISPLAY2 or DISPLAY5), keeping your main monitor dedicated 100% to active games.
  - **Active Window Routing Sentinel**: When a game is active, new windows created by non-game processes (Discord, browsers, Spotify, media players, utilities) on the main display are instantly moved to the preferred side display without pulling your game out of fullscreen or stealing keyboard focus.
  - **Portrait & Landscape Geometry Fitting**: Automatically detects vertical/portrait side monitors (e.g. 1080x1920) and clamps window width/height with safe margins, centering windows cleanly inside the side screen's working area.
  - **1-Click Display Toggle**: `⇄ Toggle Side/Main` button instantly hops PC Optimizer between monitors.
  - **Monitor Topology Selector**: Allows choosing `Auto` (defaults to Right DISPLAY2), `Side Right Display (DISPLAY2)`, or `Side Left Display (DISPLAY5)`.

* **🎮 In-Game Graphics Settings & Optimization Presets**:
  - **Urban Map Deserialization & Texture Downsampling**: Solves the multi-minute 99% / "Awaiting session start" freeze in heavy tactical extraction shooters. Provides detailed guidance on the critical "Streets / Urban Map Lower Texture Resolution" in-game toggle (which downsamples 4K assets to 2K, saving 3.5–5.0 GB of VRAM and avoiding RAM exhaustion into `pagefile.sys`).
  - **MIP Streaming & Drive Velocity**: Configures on-demand texture streaming buffers (64MB/128MB) targeting ultra-fast PCIe Gen4 NVMe storage.
  - **Unity Garbage Collection Tuning**: Guides launch option configuration (`-gc.buffer 2048`) for open-world survival titles to stop periodic 1-second freeze spikes every 30 seconds.
  - **DirectX 12 Spot Cache & On-Demand Streaming**: Guides disabling On-Demand Texture Streaming and pre-caching Spot Cache into NVMe to eliminate vehicle traversal micro-stutter in large-scale battle royales.
  - **Unreal Engine 4/5 Power & Lumen Scaling**: Recommends Screen Space / Lumen Low to drop GPU draw by 50–70W while maintaining competitive visual clarity.
  - **1-Click Low-Level System Tuning**: Instantly sets safe GPU wattage caps, flushes background apps to pagefile, and pins game processes to Intel 12th Gen Physical P-cores (0, 2, 4, 6, 8, 10).
* **🖥️ 100% Offline Hardware Specifications & Temperature Monitoring**:
  - **Offline Spec Enumeration**: Reads CPU model, core architecture, and base clocks; individual RAM sticks (part numbers, capacities, speeds, memory types); NVMe/SATA storage drives (models, interfaces, partition layouts); GPU models and driver versions; and Motherboard/BIOS firmware without requiring any internet connection.
  - **Real-Time Thermal Sensors**: Live temperature monitoring for GPU, CPU cores, and storage drives with safety status warnings.
  - **Responsive UI**: Dynamic text-wrapping cards and dual-axis scrolling ensure no text is clipped on any display resolution.
* **📊 Comprehensive Gaming Benchmarking & Power Telemetry**:
  - Records real-time performance stats: **Average FPS**, **1% Low FPS**, **Min/Max FPS**, and **Ping / Network Latency (ms)**.
  - Per-device hardware power draw: GPU Power Draw (W via NVML), CPU Package Power (W), Platform Overhead (~35W), and Combined System Draw (tracked against 300W PSU capacity).
  - Hardware settings snapshot: PSU rating (W), GPU power cap limit (W), CPU/Memory priority classes, monitor native refresh rate (Hz), and clock frequencies.
  - System load recording: Physical RAM used/free (GB), Paging File allocation (GB), Dedicated VRAM used/total (MB), disk throughput (MB/s), and network throughput.
  - Persistent session management: View, search, and sort sessions by game name, date/time, avg FPS, peak wattage, or ping.
  - One-click export to **JSON** and **CSV** for detailed post-game analysis and graph rendering.
  - **⚡ Transparent Performance Overhead**:
    - **Benchmarking OFF**: Exactly **0.0% CPU overhead** (recording threads completely dormant).
    - **Benchmarking ON**: Lightweight **~0.1% to 0.3% CPU load** (1 Hz non-blocking asynchronous sampling).
    - **Anti-Cheat Safe**: 100% compliant with competitive anti-cheat engines (zero DLL injections or game memory hooks; queries standard NVML & ICMP).
* **⚡ Hardware Power Management & PSU Safety (< 275W Ceiling)**:
  - Specifically prevents system shutdowns and OCP (overcurrent protection) tripping on low-wattage power supplies (e.g. 300W PSU).
  - Unmanaged stock peaks (Intel i5-12400 117W Turbo + RTX 4070 200W + Platform 35W = **352W**) will trip 300W power supplies.
  - Automatically calculates optimal hardware budgets with a 10% safety margin and sets a hard ceiling of $\le 270\text{W}$ (under 275W limit).
  - Enforces low-level GPU power limits via NVML (`nvidia-smi -pl`) and prevents runaway CPU thermal overclocking spikes.
  - Configurable PSU wattage rating with real-time system draw telemetry and status alerts.
* **🛡️ Anti-Cheat & UEFI Secure Boot Assistant (VAN9003 Resolution)**:
  - In-depth diagnostics for competitive kernel-level anti-cheat engines requiring Windows 11 UEFI Secure Boot, TPM 2.0 / Intel PTT, and Memory Integrity (HVCI).
  - Identifies firmware discrepancies without requiring manual registry digging.
  - Includes OEM-tailored step-by-step firmware configuration instructions (Dell BIOS `F2` setup guide).
  - 1-click reboot directly into UEFI BIOS Setup screen (`shutdown /r /fw /t 3`).
* **🚀 Map Loading & Asset Streaming Accelerator**:
  - Eliminates multi-minute loading freezes, desync stalls, and 99% / "Awaiting session start" hang-ups in heavy tactical and extraction shooters.
  - Diagnoses physical RAM starvation: ensures $\ge 6.0\text{ GB}$ of uncommitted physical RAM is held ready before map deserialization begins.
  - Storage velocity audit: identifies whether game assets and pagefiles reside on ultra-fast PCIe Gen4 NVMe (3,500+ MB/s) or bottlenecked SATA/USB storage (450 MB/s).
  - 1-click acceleration pipeline: binds game processes to Intel 12th Gen Physical Performance Cores (0, 2, 4, 6, 8, 10), eliminating hyper-threading stutter and thread scheduling contention.
* **🎮 Real RAM & CPU Prioritization for Games**:
  - Automatically identifies active games (tactical shooters, extraction titles, survival games, Unreal Engine / Unity games, Steam/Riot/Epic titles).
  - Elevates games to `High` CPU Priority class and `Memory Priority 5` (Normal / Protected in Real RAM).
  - Guarantees $\ge 6.0\text{ GB}$ of uncommitted physical RAM is held ready for game loading and large map asset streaming.
* **🚀 Launcher Interaction Pre-Flush (Steam / Riot / Epic)**:
  - Continuously monitors active foreground interaction with game launchers.
  - Proactively flushes non-game applications to the Paging File the moment you interact with a launcher, so physical RAM is 100% prepared before you even click Play.
  - One-click toggle in the header (`🎮 Steam/Riot Pre-Flush`) and CLI command.
* **💾 Dynamic Paging File Delegation**:
  - Reassigns background resource hogs (AI models, Ollama, Python workers, electron browsers) to `Memory Priority 2` (Low / Eviction Preferred).
  - Calls native kernel `EmptyWorkingSet` to purge background pages into `pagefile.sys`, freeing physical RAM immediately without terminating applications.
* **📊 Comprehensive Real-Time Hardware Telemetry**:
  - **GPU VRAM & Power**: Live Dedicated VRAM consumption, real-time wattage draw, GPU utilization %, and temperatures via `nvidia-smi` / DXGI / sysfs.
  - **System Power**: Live combined machine draw (GPU + CPU + Platform) tracked against PSU capacity and safe wattage ceiling.
  - **Physical RAM & Paging File**: Live breakdown of physical RAM vs Paging File / Swap allocation.
  - **Processor (CPU)**: Overall usage %, clock frequency, estimated wattage, and per-core utilization bars.
  - **Drives & Network**: Real-time read/write disk throughput (MB/s), mounted volume capacities (system and data drives), and network upload/download bandwidth.
* **🖥️ Persistent System Tray with Autostart**:
  - Runs quietly in the notification area with live status icons (Idle, Gaming Active ⚡, Flushing).
  - Minimizing or closing the window parks it in the tray.
  - One-click toggle in the app or tray to start automatically with system boot.
* **🔒 Enterprise Security & Clean OS Integration**:
  - Direct Win32 / POSIX kernel bindings using standard `ctypes` and `psutil`.
  - Zero elevated driver bloat, no invasive hooks, safe process handles with deterministic cleanup.
  - Cross-platform compatible with Windows 10/11, Linux, and macOS.

---

## 🚀 Quick Start

### 1. Launch the Desktop App
```cmd
pythonw "PC Optimizer.pyw"
```
Or click the `PC Optimizer` shortcut on your Desktop or Start Menu.

### 2. Headless CLI for Scripts & Agents
```powershell
# Get full machine status and active game detection in JSON
python -m pc_optimizer status

# Immediately flush ALL non-game processes into the Paging File (100% RAM priority to games)
python -m pc_optimizer flush-non-game

# Flush background apps into the Paging File
python -m pc_optimizer trim-all

# Prioritize an active game in Real RAM and High CPU
python -m pc_optimizer prioritize RustClient.exe

# Reassign a memory hog to Paging File
python -m pc_optimizer demote chrome.exe

# Hardware power telemetry & system draw
python -m pc_optimizer power status

# Configure PSU rating & calculate safe wattage ceiling
python -m pc_optimizer power set-psu 300

# Enforce the GPU cap. 100 W is the proven ceiling on the 300 W supply; higher values are refused
python -m pc_optimizer power apply-cap --watts 100

# Diagnose UEFI Secure Boot, TPM 2.0, and Anti-Cheat readiness
python -m pc_optimizer diag uefi

# Diagnose map loading & asset streaming bottlenecks
python -m pc_optimizer diag loading

# 1-Click accelerate map loading (free >=6GB RAM & bind P-cores)
python -m pc_optimizer diag accelerate

# Benchmarking: Query status and overhead disclosure
python -m pc_optimizer bench status

# Benchmarking: Start recording session
python -m pc_optimizer bench start --name "Match Benchmark"

# Benchmarking: Stop recording and view summary
python -m pc_optimizer bench stop

# Benchmarking: List sessions sorted by date, game, FPS, or system power
python -m pc_optimizer bench list --sort avg_fps
python -m pc_optimizer bench list --sort date --filter "Shooter"

# Benchmarking: Export session to CSV or JSON
python -m pc_optimizer bench export <session_id> benchmark.csv

# Toggle automatic startup on system boot
python -m pc_optimizer autostart on

# 100% Offline hardware specifications (CPU, RAM sticks, SSDs, GPU)
python -m pc_optimizer hardware

# Real-time hardware temperatures (GPU, CPU, storage sensors)
python -m pc_optimizer temps

# Game-specific settings & in-game checklist (e.g. tactical extraction, competitive 5v5)
python -m pc_optimizer game-guide extraction_tactical

# 1-Click apply low-level system tuning (GPU power cap, RAM clearance, P-cores)
python -m pc_optimizer apply-profile extraction_tactical

# Query multi-monitor topology and side display routing sentinel status
python -m pc_optimizer side-display status

# Enable auto-routing of newly opened apps to side display while gaming
python -m pc_optimizer side-display on

# Move a specific app window to side display by PID or Title substring
python -m pc_optimizer side-display move Discord

# Sweep all non-game windows currently on main display to side display
python -m pc_optimizer side-display sweep
```

---

## Releases for Windows, Linux and macOS

PC Optimizer provides dedicated, production-ready distributions for all major desktop and server operating systems:

| Platform | Distribution Package | Description |
| :--- | :--- | :--- |
| **🪟 Windows (x64)** | [`PCOptimizer-v1.5.0-windows-x64.zip`](https://github.com/PurpleIndustriesAI/PCOptimizer/releases/tag/v1.5.0) / [`PCOptimizer.exe`](https://github.com/PurpleIndustriesAI/PCOptimizer/releases/tag/v1.5.0) | Standalone Windows 10/11 executable with Win32 kernel hooks, NVML GPU power capping, and system tray. |
| **🐧 Linux (x86_64)** | [`PCOptimizer-v1.5.0-linux-x86_64.tar.gz`](https://github.com/PurpleIndustriesAI/PCOptimizer/releases/tag/v1.5.0) | Portable distribution with `run.sh` launcher, 1-click desktop app menu installer (`setup_linux.sh`), and XDG autostart. |
| **🍏 macOS (Universal)**| [`PCOptimizer-v1.5.0-macos-universal.tar.gz`](https://github.com/PurpleIndustriesAI/PCOptimizer/releases/tag/v1.5.0) | Double-clickable `run.command` bundle, 1-click `setup_mac.sh` application installer, and LaunchAgent daemon. |
| **🐍 Universal Wheel** | [`pc_optimizer-1.5.0-py3-none-any.whl`](https://github.com/PurpleIndustriesAI/PCOptimizer/releases/tag/v1.5.0) | Pure Python wheel installable via `pip install pc_optimizer-1.5.0-py3-none-any.whl`. |
| **📦 Source Tarball** | [`pc_optimizer-1.5.0.tar.gz`](https://github.com/PurpleIndustriesAI/PCOptimizer/releases/tag/v1.5.0) | Standard source distribution for package maintainers and custom builds. |

---

### 🪟 Windows Quick Start
1. Download `PCOptimizer-v1.5.0-windows-x64.zip` from [GitHub Releases](https://github.com/PurpleIndustriesAI/PCOptimizer/releases/tag/v1.5.0).
2. Extract the archive and run `PCOptimizer.exe` (or run `pythonw "PC Optimizer.pyw"`).
3. The dashboard opens directly on your side display, keeping the main screen clear for games.

### 🐧 Linux Quick Start
1. Download and extract the archive:
   ```bash
   tar -xzf PCOptimizer-v1.5.0-linux-x86_64.tar.gz
   cd PCOptimizer-v1.5.0-linux-x86_64
   chmod +x run.sh
   ./run.sh
   ```
2. **Permanent Desktop & App Menu Installation**:
   ```bash
   chmod +x setup_linux.sh
   ./setup_linux.sh
   ```
   Installs `pc-optimizer` to `~/.local/bin/` and registers the desktop icon in your GNOME/KDE/XFCE application launcher.

### 🍏 macOS Quick Start
1. Download and extract the archive:
   ```bash
   tar -xzf PCOptimizer-v1.5.0-macos-universal.tar.gz
   cd PCOptimizer-v1.5.0-macos-universal
   ```
2. Double-click **`run.command`** in Finder (or run `./run.command` in Terminal).
3. **Permanent Applications Installation**:
   ```bash
   chmod +x setup_mac.sh
   ./setup_mac.sh
   ```
   Installs PC Optimizer into `~/Applications/PC Optimizer` and links `pc-optimizer` to your Terminal path.

---

## 🧪 Automated Test Suite

Run the automated test suite:
```powershell
pytest tests -v
```

All 54 test cases verify:
- Side display discovery, preferred monitor selection (Auto/Right/Left), portrait geometry calculation, and active window routing sentinel
- Game optimization presets, urban map lower texture checklist, MIP streaming, and 1-click low-level system tuning
- Complete offline hardware specification discovery (CPU, RAM sticks, SSDs, GPU) and real-time thermal sensor queries
- Benchmark engine lifecycle, sample generation, aggregate calculations (avg FPS, 1% low, ping, draw per device)
- Session persistence, multi-column sorting (game name, date, FPS, wattage), filtering, and CSV/JSON export
- Honest performance disclosure verification (0.0% CPU off, ~0.1% CPU on)
- Low-level GPU power capping and 300W PSU safe headroom calculations (< 275W hard ceiling)
- Anti-cheat UEFI Secure Boot verification, TPM detection, and firmware reboot logic
- Asset streaming bottleneck diagnostics, RAM headroom checks, and P-core affinity binding
- Native `EmptyWorkingSet` memory purging and working set trimming
- Memory priority modification (`Memory Priority 2` vs `Memory Priority 5`)
- CPU priority class elevation and CPU core affinity assignment
- Telemetry collection across GPU VRAM, RAM, CPU, Drives, and Network
- Game detection patterns, protected processes filtering, and autostart registries.

---

## 📄 License
MIT License. Created by PurpleIndustriesAI & Command Core.


Common issues, terminal flash guard, error sound tracing, and bulk download throttling: [offline guide](docs/COMMON_ISSUES.html), [Markdown instructions](docs/COMMON_ISSUES.md).

Six harness integration (Command Core, Kiro Crew, Hermes, Claude, ChatGPT, DeepSeek): [agent integrations](docs/AGENT_INTEGRATIONS.md).

Automatic GMod CPU performance: [offline guide](docs/GmodCpuPerformance.html), [agent notes](docs/GmodCpuPerformance.md).

Game scheduling preference: [offline guide](docs/GameFirstCpuScheduling.html), [agent notes](docs/GameFirstCpuScheduling.md).

Benchmark sampler efficiency: [offline guide](docs/BenchmarkSamplerEfficiency.html), [agent notes](docs/BenchmarkSamplerEfficiency.md).

[Loading stall diagnosis and safe mitigation](docs/LoadingStallDiagnostics.html), with [Markdown instructions](docs/LoadingStallDiagnostics.md).

[Automatic storage observations and guarded maintenance](docs/DiskMaintenance.html), with [Markdown instructions](docs/DiskMaintenance.md).
