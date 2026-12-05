---
name: pc-optimizer
description: Low-level gaming resource allocator, hardware power management, and benchmarking suite for Command Core.
version: 1.5.5
---

# PC Optimizer & Gaming Resource Allocator Skill

This skill grants AI agents in Command Core direct programmatic control over local hardware power budgets, low-level process memory eviction into `pagefile.sys`, game resolution adaptation between landscape and portrait monitors, anti-cheat system integrity diagnostics, and multi-monitor side screen routing.

## 1. Quick CLI Commands for Agents

All operations return structured JSON when invoked from the command line:

```powershell
# 1. Query real-time system status and telemetry
python -m pc_optimizer crew status

# 2. Query game resolutions (GMod, CS2, VRChat, Halo)
python -m pc_optimizer crew res-status

# 3. Configure game resolution to portrait or landscape
python -m pc_optimizer crew res-set gmod portrait
python -m pc_optimizer crew res-set gmod landscape
python -m pc_optimizer crew res-set cs2 portrait
python -m pc_optimizer crew res-set vrchat portrait

# 4. Enable automatic resolution adaptation sentinel
python -m pc_optimizer crew res-auto on

# 5. Flush all non-game apps to pagefile immediately
python -m pc_optimizer crew flush-non-game

# 6. Query system power draw and PSU safe cap status
python -m pc_optimizer crew power-status

# 7. Set PSU wattage rating (e.g. 300W PSU -> 270W cap)
python -m pc_optimizer crew set-psu 300

# 8. Check anti-cheat diagnostics (UEFI, TPM 2.0, Secure Boot, HVCI)
python -m pc_optimizer crew check-uefi

# 9. Retrieve 100% offline hardware specs (CPU, RAM sticks, SSDs, GPU)
python -m pc_optimizer crew hardware-specs

# 10. Query real hardware temperature sensors
python -m pc_optimizer crew hardware-temps

# 11. Start / Stop benchmark recording session
python -m pc_optimizer crew bench-start --name "Raid Run"
python -m pc_optimizer crew bench-stop

# 12. Run automated RCA diagnostics on a benchmark session
python -m pc_optimizer crew bench-diag

# 13. Restore CPU Turbo Boost (fix 99% throttle clamp)
python -m pc_optimizer crew fix-turbo

# 14. Apply competitive video config optimizations
python -m pc_optimizer crew fix-cs2

# 15. Query display topology and sweep windows off gaming monitor
python -m pc_optimizer crew side-display-status
python -m pc_optimizer crew side-display-sweep
```

## 2. Safety Guidelines for Autonomous Execution
- Always verify the system power draw stays under 275W when on a 300W power supply.
- Never terminate or page out `KERNEL_CRITICAL` processes (`csrss.exe`, `lsass.exe`, `audiodg.exe`).
- Treat BSG Launcher, Steam, Riot, and Epic as launch triggers that demand proactive RAM clearance.
