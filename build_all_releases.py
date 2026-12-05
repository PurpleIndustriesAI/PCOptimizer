#!/usr/bin/env python3
"""Build and package all official releases for PC Optimizer v1.5.4:
- Windows x64 portable zip
- Linux x86_64 tar.gz
- macOS universal tar.gz
- Python wheel & sdist
- Kiro Crew App Release (PCOptimizer-v1.5.4-kiro-crew.zip)
- Hermes App Release (PCOptimizer-v1.5.4-hermes.zip)
"""
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RELEASES = ROOT / "releases"
VERSION = "1.5.5"
STAGING = ROOT / "build_staging"

def clean_dir(d: Path):
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True, exist_ok=True)

def zip_directory(src_dir: Path, out_zip: Path, arc_prefix: str = ""):
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for file in src_dir.rglob("*"):
            if file.is_file():
                rel = file.relative_to(src_dir)
                arcname = f"{arc_prefix}/{rel}".lstrip("/") if arc_prefix else str(rel)
                zf.write(file, arcname)
    print(f"[OK] Created {out_zip.name} ({out_zip.stat().st_size:,} bytes)")

def build_kiro_crew_app():
    print(f"\n--- Building Kiro Crew App Release v{VERSION} ---")
    kiro_stage = STAGING / f"PCOptimizer-v{VERSION}-kiro-crew"
    clean_dir(kiro_stage)

    # 1. Plugin Manifest adhering to Agent Plugins Schema
    plugin_json = {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name": "pc-optimizer-kiro",
        "displayName": "PC Optimizer - Kiro Crew Autonomous System Sentinel",
        "version": VERSION,
        "description": "Autonomous hardware power safety (<275W safe cap on 300W PSU), low-level NT memory compaction, multi-monitor side display routing, and gaming telemetry for Kiro Crew.",
        "author": "BarnsL",
        "homepage": "https://github.com/BarnsL/pc-optimizer",
        "repository": "https://github.com/BarnsL/pc-optimizer",
        "entryPoints": {
            "cli": "run_kiro.py",
            "crew": "run_kiro.py"
        },
        "suggestedPrompts": [
            "Flush all non-game background apps to pagefile before loading map",
            "Check current system wattage and enforce 270W safe power cap",
            "Diagnose UEFI Secure Boot, TPM 2.0, and Memory Integrity for Anti-Cheat",
            "Start a performance benchmark recording session",
            "Sweep clutter windows off the main gaming display to the side screen",
            "Run automated RCA diagnosis on low FPS in recent benchmark session",
            "Configure game resolution between landscape and portrait for GMod, CS2, VRChat, or Halo"
        ],
        "skills": [
            {
                "name": "pc-optimizer",
                "path": "skills/pc-optimizer/SKILL.md",
                "description": "Mission-critical hardware power capping, low-level process memory compaction, and gaming telemetry."
            }
        ]
    }
    import json
    (kiro_stage / "plugin.json").write_text(json.dumps(plugin_json, indent=2), encoding="utf-8")

    # 2. Kiro App Manifest
    kiro_manifest = {
        "name": "pc-optimizer-kiro",
        "displayName": "PC Optimizer - Kiro Crew Autonomous System Sentinel",
        "version": VERSION,
        "publisher": "BarnsL",
        "description": "Autonomous hardware power safety and memory optimization engine for Kiro Crew agents.",
        "main": "run_kiro.py",
        "categories": ["System", "Gaming", "Performance", "Hardware Safety"],
        "capabilities": [
            "low-level-nt-memory-flush",
            "nvml-hardware-power-capping",
            "multi-monitor-side-display-routing",
            "uefi-anti-cheat-diagnostics",
            "benchmark-rca-profiling"
        ]
    }
    (kiro_stage / "manifest.json").write_text(json.dumps(kiro_manifest, indent=2), encoding="utf-8")

    # 3. Skills documentation
    skills_dir = kiro_stage / "skills" / "pc-optimizer"
    skills_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "skills" / "pc-optimizer" / "SKILL.md", skills_dir / "SKILL.md")

    # 4. run_kiro.py
    run_kiro_content = '''#!/usr/bin/env python3
"""Kiro Crew Autonomous Agent CLI Bridge for PC Optimizer."""
import sys
import os

try:
    from pc_optimizer.crew import main
except ImportError:
    # If not installed globally, try adding parent project path
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
    from pc_optimizer.crew import main

if __name__ == "__main__":
    main()
'''
    (kiro_stage / "run_kiro.py").write_text(run_kiro_content, encoding="utf-8")

    # 5. install.ps1
    install_ps1 = f'''# PC Optimizer - Kiro Crew 1-Click Installer (Windows PowerShell)
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

$KiroDir = Join-Path $HOME ".kiro"
$KiroSkills = Join-Path $KiroDir "skills\\pc-optimizer"
$KiroPowers = Join-Path $KiroDir "powers\\pc-optimizer"
$PluginDir = Join-Path $HOME ".gemini\\config\\plugins\\pc-optimizer"

Write-Host "[+] Installing PC Optimizer v{VERSION} into Kiro Crew environment..." -ForegroundColor Cyan

# 1. Install Skill
New-Item -ItemType Directory -Force -Path $KiroSkills | Out-Null
Copy-Item -Path "$ScriptDir\\skills\\pc-optimizer\\*" -Destination $KiroSkills -Recurse -Force
Write-Host "[OK] Installed Kiro Skill: $KiroSkills" -ForegroundColor Green

# 2. Install Power
New-Item -ItemType Directory -Force -Path $KiroPowers | Out-Null
Copy-Item -Path "$ScriptDir\\manifest.json" -Destination (Join-Path $KiroPowers "manifest.json") -Force
Copy-Item -Path "$ScriptDir\\plugin.json" -Destination (Join-Path $KiroPowers "plugin.json") -Force
Copy-Item -Path "$ScriptDir\\run_kiro.py" -Destination (Join-Path $KiroPowers "run_kiro.py") -Force
Write-Host "[OK] Installed Kiro Power: $KiroPowers" -ForegroundColor Green

# 3. Install Plugin
New-Item -ItemType Directory -Force -Path $PluginDir | Out-Null
Copy-Item -Path "$ScriptDir\\plugin.json" -Destination (Join-Path $PluginDir "plugin.json") -Force
$PluginSkills = Join-Path $PluginDir "skills"
New-Item -ItemType Directory -Force -Path $PluginSkills | Out-Null
Copy-Item -Path "$ScriptDir\\skills\\*" -Destination $PluginSkills -Recurse -Force
Write-Host "[OK] Installed Plugin: $PluginDir" -ForegroundColor Green

Write-Host ""
Write-Host "[SUCCESS] PC Optimizer Kiro Crew App v{VERSION} successfully installed!" -ForegroundColor Cyan
Write-Host "Test via: python -m pc_optimizer crew status"
'''
    (kiro_stage / "install.ps1").write_text(install_ps1, encoding="utf-8")

    # 6. install.sh
    install_sh = f'''#!/usr/bin/env bash
# PC Optimizer - Kiro Crew 1-Click Installer (Linux / macOS)
set -e
DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" >/dev/null 2>&1 && pwd)"

KIRO_DIR="$HOME/.kiro"
KIRO_SKILLS="$KIRO_DIR/skills/pc-optimizer"
KIRO_POWERS="$KIRO_DIR/powers/pc-optimizer"
PLUGIN_DIR="$HOME/.gemini/config/plugins/pc-optimizer"

echo "⚡ Installing PC Optimizer v{VERSION} into Kiro Crew environment..."
mkdir -p "$KIRO_SKILLS" "$KIRO_POWERS" "$PLUGIN_DIR/skills"

cp -r "$DIR/skills/pc-optimizer/"* "$KIRO_SKILLS/"
cp "$DIR/manifest.json" "$KIRO_POWERS/manifest.json"
cp "$DIR/plugin.json" "$KIRO_POWERS/plugin.json"
cp "$DIR/run_kiro.py" "$KIRO_POWERS/run_kiro.py"
chmod +x "$KIRO_POWERS/run_kiro.py"

cp "$DIR/plugin.json" "$PLUGIN_DIR/plugin.json"
cp -r "$DIR/skills/"* "$PLUGIN_DIR/skills/"

echo "✓ PC Optimizer Kiro Crew App v{VERSION} successfully installed!"
'''
    (kiro_stage / "install.sh").write_text(install_sh, encoding="utf-8")

    # 7. uninstall.ps1
    uninstall_ps1 = '''# PC Optimizer - Kiro Crew Uninstaller
$ErrorActionPreference = "SilentlyContinue"
Remove-Item -Recurse -Force "$HOME\\.kiro\\skills\\pc-optimizer"
Remove-Item -Recurse -Force "$HOME\\.kiro\\powers\\pc-optimizer"
Remove-Item -Recurse -Force "$HOME\\.gemini\\config\\plugins\\pc-optimizer"
Write-Host "✓ PC Optimizer removed from Kiro Crew environment." -ForegroundColor Yellow
'''
    (kiro_stage / "uninstall.ps1").write_text(uninstall_ps1, encoding="utf-8")

    # 8. README.md
    readme_md = f'''# PC Optimizer - Kiro Crew App Release v{VERSION} ⚡

Autonomous hardware power management, kernel memory compaction, anti-cheat readiness, and side-display routing for **Kiro Crew** multi-agent swarms.

### 🚀 1-Click Installation:
* **Windows**: Run `powershell -ExecutionPolicy Bypass -File .\\install.ps1`
* **Linux / macOS**: Run `bash ./install.sh`

### 🛠️ Agent Commands:
```bash
python -m pc_optimizer crew status
python -m pc_optimizer crew flush-non-game
python -m pc_optimizer crew power-status
python -m pc_optimizer crew set-psu 300
python -m pc_optimizer crew check-uefi
python -m pc_optimizer crew hardware-specs
python -m pc_optimizer crew bench-start --name "Raid Benchmark"
python -m pc_optimizer crew bench-stop
python -m pc_optimizer crew bench-diag
python -m pc_optimizer crew fix-turbo
python -m pc_optimizer crew fix-cs2
python -m pc_optimizer crew side-display-sweep
```
'''
    (kiro_stage / "README.md").write_text(readme_md, encoding="utf-8")

    # 9. Copy codebase
    shutil.copytree(ROOT / "pc_optimizer", kiro_stage / "pc_optimizer", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(ROOT / "assets", kiro_stage / "assets", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(ROOT / "PC Optimizer.pyw", kiro_stage / "PC Optimizer.pyw")
    shutil.copy2(ROOT / "requirements.txt", kiro_stage / "requirements.txt")
    shutil.copy2(ROOT / "setup.py", kiro_stage / "setup.py")

    out_zip = RELEASES / f"PCOptimizer-v{VERSION}-kiro-crew.zip"
    zip_directory(kiro_stage, out_zip, arc_prefix=f"PCOptimizer-v{VERSION}-kiro-crew")


def build_hermes_app():
    print(f"\n--- Building Hermes App Release v{VERSION} ---")
    hermes_stage = STAGING / f"PCOptimizer-v{VERSION}-hermes"
    clean_dir(hermes_stage)

    import json
    # 1. Hermes Manifest
    hermes_manifest = {
        "name": "pc-optimizer-hermes",
        "displayName": "PC Optimizer - Hermes Operator Sentinel",
        "version": VERSION,
        "publisher": "BarnsL",
        "description": "Hermes autonomous operator tool for hardware power capping, low-level process memory management, and side display protection.",
        "entrypoint": "run_hermes.py",
        "hermesVersion": ">=1.0.0",
        "safetyBounds": {
            "maxPsuRatingWatts": 300,
            "maxSafeSystemWatts": 270,
            "maxSafeGpuWatts": 160,
            "kernelCriticalProcesses": [
                "csrss.exe", "lsass.exe", "audiodg.exe", "smss.exe", "services.exe"
            ]
        },
        "workflows": [
            "workflows/pre_raid_flush.json",
            "workflows/hardware_safety_audit.json",
            "workflows/side_screen_sentinel.json"
        ]
    }
    (hermes_stage / "manifest.json").write_text(json.dumps(hermes_manifest, indent=2), encoding="utf-8")

    # 2. Hermes / ECC Skill Documentation
    skills_dir = hermes_stage / "skills" / "pc-optimizer"
    skills_dir.mkdir(parents=True, exist_ok=True)
    hermes_skill_md = f'''---
name: pc-optimizer
description: Hermes operator skill for hardware power capping (<275W on 300W PSU), low-level process memory compaction, anti-cheat diagnostics, and side monitor protection.
version: {VERSION}
metadata:
  origin: Hermes-Operator
---

# PC Optimizer Hermes Operator Skill

Use this skill when managing PC gaming system resources, diagnosing competitive anti-cheat readiness, or preventing power overdraw on low-wattage OEM power supplies (e.g. Dell 300W PSU).

## Operational Guidelines

1. **Power Safety Ceilings**:
   - Total System Wattage must never exceed **270W** on 300W hardware.
   - Set GPU power limit to **150W-160W** (`crew apply-cap --watts 150`) to avoid tripping 12V rail over-current protection.
2. **Process Compaction**:
   - Prior to map loading in tactical extraction games, trigger `crew flush-non-game`.
   - Never terminate or page out `KERNEL_CRITICAL` processes (`csrss.exe`, `lsass.exe`, `audiodg.exe`).
3. **Screen Clutter Management**:
   - Route non-game popups (Discord, browsers, media players) to side screens automatically via `crew side-display-sweep`.

## Operator CLI Commands

```powershell
# Query full system health and power status
python -m pc_optimizer crew status

# Flush non-game processes to pagefile
python -m pc_optimizer crew flush-non-game

# Enforce hardware PSU budget
python -m pc_optimizer crew set-psu 300

# Diagnose UEFI Secure Boot, TPM 2.0, and Memory Integrity
python -m pc_optimizer crew check-uefi

# Run automated RCA diagnostics on a benchmark session
python -m pc_optimizer crew bench-diag

# Unlock CPU Turbo Boost
python -m pc_optimizer crew fix-turbo

# Apply competitive CS2 video config optimizations
python -m pc_optimizer crew fix-cs2

# Sweep windows from gaming display to secondary display
python -m pc_optimizer crew side-display-sweep
```
'''
    (skills_dir / "SKILL.md").write_text(hermes_skill_md, encoding="utf-8")

    # 3. Workflows
    wf_dir = hermes_stage / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)

    wf_pre_raid = {
        "workflowId": "pre_raid_flush",
        "displayName": "Pre-Raid Memory Compaction & Standby Purge",
        "description": "Flushes modified list to pagefile.sys and purges low-priority standby list pages before raid load.",
        "steps": [
            {"action": "crew.status"},
            {"action": "crew.flush_non_game"},
            {"action": "crew.side_display_sweep"}
        ]
    }
    (wf_dir / "pre_raid_flush.json").write_text(json.dumps(wf_pre_raid, indent=2), encoding="utf-8")

    wf_power_audit = {
        "workflowId": "hardware_safety_audit",
        "displayName": "Hardware Power Safety & PSU Thermal Audit",
        "description": "Verifies total system power is capped under 270W on the 300W PSU.",
        "steps": [
            {"action": "crew.power_status"},
            {"action": "crew.set_psu", "args": {"watts": 300}},
            {"action": "crew.apply_power_cap", "args": {"gpu_watts": 150}}
        ]
    }
    (wf_dir / "hardware_safety_audit.json").write_text(json.dumps(wf_power_audit, indent=2), encoding="utf-8")

    wf_side_sentinel = {
        "workflowId": "side_screen_sentinel",
        "displayName": "Side Screen Clutter Sentinel",
        "description": "Ensures primary gaming display is completely free of non-game popups.",
        "steps": [
            {"action": "crew.side_display_status"},
            {"action": "crew.side_display_set_routing", "args": {"mode": "on"}},
            {"action": "crew.side_display_sweep_all"}
        ]
    }
    (wf_dir / "side_screen_sentinel.json").write_text(json.dumps(wf_side_sentinel, indent=2), encoding="utf-8")

    # 4. run_hermes.py
    run_hermes_content = '''#!/usr/bin/env python3
"""Hermes Operator Autonomous CLI Bridge for PC Optimizer."""
import sys
import os

try:
    from pc_optimizer.crew import main
except ImportError:
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
    from pc_optimizer.crew import main

if __name__ == "__main__":
    main()
'''
    (hermes_stage / "run_hermes.py").write_text(run_hermes_content, encoding="utf-8")

    # 5. install.ps1
    install_ps1 = f'''# PC Optimizer - Hermes Operator 1-Click Installer (Windows PowerShell)
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

$HermesSkills = Join-Path $HOME ".hermes\\skills\\pc-optimizer"
$ClaudeSkills = Join-Path $HOME ".claude\\skills\\pc-optimizer"
$PluginDir = Join-Path $HOME ".gemini\\config\\plugins\\pc-optimizer"

Write-Host "[+] Installing PC Optimizer v{VERSION} into Hermes Operator environment..." -ForegroundColor Cyan

# 1. Install Hermes Skills
New-Item -ItemType Directory -Force -Path $HermesSkills | Out-Null
Copy-Item -Path "$ScriptDir\\skills\\pc-optimizer\\*" -Destination $HermesSkills -Recurse -Force
Copy-Item -Path "$ScriptDir\\manifest.json" -Destination (Join-Path $HermesSkills "manifest.json") -Force
Copy-Item -Path "$ScriptDir\\run_hermes.py" -Destination (Join-Path $HermesSkills "run_hermes.py") -Force
Write-Host "[OK] Installed Hermes Skill: $HermesSkills" -ForegroundColor Green

# 2. Install Claude/ECC Skills
New-Item -ItemType Directory -Force -Path $ClaudeSkills | Out-Null
Copy-Item -Path "$ScriptDir\\skills\\pc-optimizer\\*" -Destination $ClaudeSkills -Recurse -Force
Write-Host "[OK] Installed Claude/ECC Skill: $ClaudeSkills" -ForegroundColor Green

# 3. Install Plugin
New-Item -ItemType Directory -Force -Path $PluginDir | Out-Null
Copy-Item -Path "$ScriptDir\\manifest.json" -Destination (Join-Path $PluginDir "manifest.json") -Force

Write-Host ""
Write-Host "[SUCCESS] PC Optimizer Hermes App v{VERSION} successfully installed!" -ForegroundColor Cyan
Write-Host "Test via: python -m pc_optimizer crew status"
'''
    (hermes_stage / "install.ps1").write_text(install_ps1, encoding="utf-8")

    # 6. install.sh
    install_sh = f'''#!/usr/bin/env bash
# PC Optimizer - Hermes Operator 1-Click Installer (Linux / macOS)
set -e
DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" >/dev/null 2>&1 && pwd)"

HERMES_SKILLS="$HOME/.hermes/skills/pc-optimizer"
CLAUDE_SKILLS="$HOME/.claude/skills/pc-optimizer"

echo "⚡ Installing PC Optimizer v{VERSION} into Hermes Operator environment..."
mkdir -p "$HERMES_SKILLS" "$CLAUDE_SKILLS"

cp -r "$DIR/skills/pc-optimizer/"* "$HERMES_SKILLS/"
cp "$DIR/manifest.json" "$HERMES_SKILLS/manifest.json"
cp "$DIR/run_hermes.py" "$HERMES_SKILLS/run_hermes.py"
chmod +x "$HERMES_SKILLS/run_hermes.py"

cp -r "$DIR/skills/pc-optimizer/"* "$CLAUDE_SKILLS/"

echo "✓ PC Optimizer Hermes App v{VERSION} successfully installed!"
'''
    (hermes_stage / "install.sh").write_text(install_sh, encoding="utf-8")

    # 7. uninstall.ps1
    uninstall_ps1 = '''# PC Optimizer - Hermes Operator Uninstaller
$ErrorActionPreference = "SilentlyContinue"
Remove-Item -Recurse -Force "$HOME\\.hermes\\skills\\pc-optimizer"
Remove-Item -Recurse -Force "$HOME\\.claude\\skills\\pc-optimizer"
Write-Host "✓ PC Optimizer removed from Hermes environment." -ForegroundColor Yellow
'''
    (hermes_stage / "uninstall.ps1").write_text(uninstall_ps1, encoding="utf-8")

    # 8. README.md
    readme_md = f'''# PC Optimizer - Hermes Operator App Release v{VERSION} ⚡

Autonomous hardware power management, kernel memory compaction, anti-cheat readiness, and side-display routing for **Hermes** operator agents.

### 🚀 1-Click Installation:
* **Windows**: Run `powershell -ExecutionPolicy Bypass -File .\\install.ps1`
* **Linux / macOS**: Run `bash ./install.sh`

### 🛠️ Operator CLI Commands:
```bash
python -m pc_optimizer crew status
python -m pc_optimizer crew flush-non-game
python -m pc_optimizer crew power-status
python -m pc_optimizer crew set-psu 300
python -m pc_optimizer crew check-uefi
python -m pc_optimizer crew bench-diag
python -m pc_optimizer crew fix-turbo
python -m pc_optimizer crew fix-cs2
python -m pc_optimizer crew side-display-sweep
```
'''
    (hermes_stage / "README.md").write_text(readme_md, encoding="utf-8")

    # 9. Copy codebase
    shutil.copytree(ROOT / "pc_optimizer", hermes_stage / "pc_optimizer", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(ROOT / "assets", hermes_stage / "assets", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(ROOT / "PC Optimizer.pyw", hermes_stage / "PC Optimizer.pyw")
    shutil.copy2(ROOT / "requirements.txt", hermes_stage / "requirements.txt")
    shutil.copy2(ROOT / "setup.py", hermes_stage / "setup.py")

    out_zip = RELEASES / f"PCOptimizer-v{VERSION}-hermes.zip"
    zip_directory(hermes_stage, out_zip, arc_prefix=f"PCOptimizer-v{VERSION}-hermes")


def build_all_crossplatform():
    # Update build_multiplatform.py version and execute
    from build_multiplatform import build_package, LINUX_RUN_SH, LINUX_SETUP_SH, LINUX_INSTALL_MD, MAC_RUN_COMMAND, MAC_SETUP_SH, MAC_INSTALL_MD
    print(f"\n--- Building Linux & macOS Releases v{VERSION} ---")
    linux_pkg = f"PCOptimizer-v{VERSION}-linux-x86_64"
    linux_tar = RELEASES / f"{linux_pkg}.tar.gz"
    build_package(linux_pkg, linux_tar, LINUX_RUN_SH, "run.sh", LINUX_SETUP_SH, LINUX_INSTALL_MD, is_linux=True)

    mac_pkg = f"PCOptimizer-v{VERSION}-macos-universal"
    mac_tar = RELEASES / f"{mac_pkg}.tar.gz"
    build_package(mac_pkg, mac_tar, MAC_RUN_COMMAND, "run.command", MAC_SETUP_SH, MAC_INSTALL_MD, is_linux=False)


def build_windows_zip():
    print(f"\n--- Building Windows x64 Release v{VERSION} ---")
    win_dir = RELEASES / "PCOptimizer"
    if win_dir.exists():
        out_zip = RELEASES / f"PCOptimizer-v{VERSION}-windows-x64.zip"
        zip_directory(win_dir, out_zip)


def build_python_packages():
    print(f"\n--- Building Python Wheel & Source Tarball v{VERSION} ---")
    subprocess.run([sys.executable, "setup.py", "sdist", "bdist_wheel"], cwd=str(ROOT), check=True)
    # Move from dist to releases
    dist = ROOT / "dist"
    for f in dist.glob(f"*{VERSION}*"):
        dest = RELEASES / f.name
        shutil.copy2(f, dest)
        print(f"[OK] Copied {f.name} -> {dest.name}")


def main():
    RELEASES.mkdir(parents=True, exist_ok=True)
    STAGING.mkdir(parents=True, exist_ok=True)

    build_kiro_crew_app()
    build_hermes_app()
    build_all_crossplatform()
    build_windows_zip()
    build_python_packages()

    print(f"\n==========================================")
    print(f"[SUCCESS] ALL RELEASES FOR v{VERSION} BUILT CLEANLY!")
    print(f"==========================================")

if __name__ == "__main__":
    main()
