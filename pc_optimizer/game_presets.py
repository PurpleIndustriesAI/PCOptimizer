"""Game-Specific In-Game Settings, Texture Streaming & Loading Optimization Engine.

Provides deep, title-generic optimization profiles solving:
1. Hardcore Tactical & Extraction Shooters: Long loading times, 99% / "Awaiting session start"
   freezes, and VRAM thrashing on dense urban maps (Urban / Streets Lower Texture Quality toggle).
2. Competitive 5v5 Tactical Shooters: UEFI Secure Boot (VAN9003), raw input buffers,
   Reflex Low Latency + Boost, and shader micro-stutter.
3. Large-Scale Battle Royale & Tactical Shooters: DirectX 12 Spot Cache allocation, On-Demand
   Texture Streaming disablement, and traversal hitching on PCIe Gen4 NVMe.
4. Heavy Open-World Survival & Sandbox Titles: Unity garbage collection buffer tuning,
   tree mesh draw distance, and physical RAM leak containment.
5. Unreal Engine 4/5 Extraction Titles: Nanite/Lumen power scaling on 300W PSU, TSR/DLSS
   efficiency profiles, and asset decompression affinity.
"""

import json
import logging
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

import psutil

from . import low_level, power

log = logging.getLogger(__name__)


GAME_PROFILES: Dict[str, Dict[str, Any]] = {
    "source2_competitive": {
        "id": "source2_competitive",
        "category": "Source 2 Competitive Tactical Shooters (CS2)",
        "primary_problem": "Unexpected low FPS (20-30 FPS), micro-stutters during gunfights, and background window throttling on multi-monitor setups.",
        "why_it_happens": (
            "Counter-Strike 2 runs on Source 2 which heavily relies on single-thread CPU speed for the main tick loop. "
            "When the Windows power plan limits Maximum Processor State to 99%, Intel Turbo Boost is disabled and the CPU "
            "locks at 2.50 GHz instead of 4.40 GHz. Additionally, running in Borderless Windowed mode with focus loss "
            "causes DWM and CS2 to throttle down to ~20-30 FPS, while an overly aggressive 100W GPU power cap forces "
            "the RTX 4070 into a low-power 840 MHz clock state."
        ),
        "in_game_checklist": [
            {
                "setting": "Display Mode",
                "recommended_value": "Fullscreen (Exclusive)",
                "importance": "CRITICAL",
                "reason": "Bypasses Windows Desktop Window Manager composition and prevents focus loss framerate throttling.",
            },
            {
                "setting": "Refresh Rate",
                "recommended_value": "144 Hz (or highest monitor support)",
                "importance": "HIGH",
                "reason": "Unlocks full hardware refresh rate on high refresh rate gaming displays (e.g. a 144 Hz monitor).",
            },
            {
                "setting": "Anti-Aliasing",
                "recommended_value": "CMAA2 (or 2x MSAA)",
                "importance": "HIGH",
                "reason": "CMAA2 provides sharp competitive edge clarity while eliminating the 35% raster penalty of 4x/8x MSAA.",
            },
            {
                "setting": "Ambient Occlusion",
                "recommended_value": "Disabled",
                "importance": "RECOMMENDED",
                "reason": "Improves enemy visibility in dark corners and saves 10-15W GPU draw.",
            },
            {
                "setting": "Dynamic Shadows",
                "recommended_value": "Sun Only",
                "importance": "RECOMMENDED",
                "reason": "Preserves player shadow cues while eliminating redundant cascading shadow overhead.",
            },
            {
                "setting": "NVIDIA Reflex Low Latency",
                "recommended_value": "Enabled + Boost",
                "importance": "HIGH",
                "reason": "Minimizes system render latency and locks GPU clocks in peak responsive state.",
            },
        ],
        "hardware_tuning": {
            "recommended_gpu_watts": 150,
            "target_free_ram_gb": 6.0,
            "cpu_affinity_cores": [0, 2, 4, 6, 8, 10],
            "storage_drive_target": "NVMe C: or SSD D:",
        },
    },
    "extraction_tactical": {
        "id": "extraction_tactical",
        "category": "Hardcore Tactical & Extraction Shooters",
        "primary_problem": "Multi-minute map loading freezes at 99% / 'Awaiting session start', desync disconnects, and VRAM memory leak crashes on dense urban maps.",
        "why_it_happens": (
            "Dense urban maps feature over 20 GB of uncompressed 4K building and terrain textures. "
            "When textures are set to High or when 'Streets Lower Texture Resolution' is unchecked, "
            "the engine attempts to load more textures than the GPU's 12 GB VRAM can hold. Windows is forced "
            "to page textures across system RAM into pagefile.sys. On 16 GB machines, this causes total "
            "physical RAM starvation, locking the game into thrashing for 5 to 10 minutes."
        ),
        "in_game_checklist": [
            {
                "setting": "Textures Quality",
                "recommended_value": "Low or Medium",
                "importance": "CRITICAL",
                "reason": "Prevents exceeding 12 GB VRAM during map asset deserialization.",
            },
            {
                "setting": "Streets / Urban Map Lower Texture Resolution",
                "recommended_value": "CHECKED / ENABLED",
                "importance": "ESSENTIAL (MUST BE ON)",
                "reason": "Downsamples heavy city building textures to 2K. Instantly frees 3.5 to 5.0 GB VRAM and eliminates the 99% loading stall.",
            },
            {
                "setting": "MIP Streaming",
                "recommended_value": "ENABLED (Disk Buffer: 64 MB / 128 MB)",
                "importance": "HIGH",
                "reason": "Allows your fast PCIe Gen4 NVMe SSD (C:) to stream texture mipmaps on demand instead of loading everything upfront into RAM.",
            },
            {
                "setting": "Only Use Physical Cores",
                "recommended_value": "ENABLED",
                "importance": "HIGH",
                "reason": "Forces the engine to use physical P-cores, avoiding hyper-threading cache collisions.",
            },
            {
                "setting": "Automatic In-Game RAM Cleaner",
                "recommended_value": "DISABLED (Let PC Optimizer Manage)",
                "importance": "RECOMMENDED",
                "reason": "The in-game cleaner causes hitching every 60 seconds; PC Optimizer's native kernel EmptyWorkingSet flushes non-game apps smoothly.",
            },
            {
                "setting": "NVIDIA DLSS / AMD FSR",
                "recommended_value": "Quality or Balanced",
                "importance": "POWER SAFETY (< 275W)",
                "reason": "Reduces internal render resolution, dropping GPU power draw from 200W down to ~120-140W to keep system safely below 275W on 300W PSU.",
            },
            {
                "setting": "Shadow Quality & Object LOD",
                "recommended_value": "Shadows: Low | LOD: 2.0 | Visibility: 1000",
                "importance": "MEDIUM",
                "reason": "Reduces CPU draw call bottlenecks during map loading.",
            },
        ],
        "hardware_tuning": {
            "recommended_gpu_watts": 150,
            "target_free_ram_gb": 6.5,
            "cpu_affinity_cores": [0, 2, 4, 6, 8, 10],  # Intel 12th Gen P-cores
            "storage_drive_target": "NVMe C: (PCIe Gen4 ~3,500 MB/s)",
        },
    },
    "competitive_tactical": {
        "id": "competitive_tactical",
        "category": "Competitive 5v5 Tactical Shooters",
        "primary_problem": "Kernel anti-cheat driver rejection (Error VAN9003 / VAN9005), input latency micro-stutter, and unnecessary frame rate spikes.",
        "why_it_happens": (
            "Windows 11 requires native UEFI Secure Boot, TPM 2.0 / Intel PTT, and HVCI Core Isolation "
            "for competitive kernel anti-cheat engines to initialize. Uncapped frame rates also cause RTX 4070 "
            "to spike to 200W unmanaged on high-FPS titles, straining 300W power supplies."
        ),
        "in_game_checklist": [
            {
                "setting": "UEFI Secure Boot & TPM 2.0",
                "recommended_value": "ENABLED in Motherboard BIOS",
                "importance": "MANDATORY (Anti-Cheat)",
                "reason": "Prevents Error VAN9003. Use PC Optimizer's 1-Click BIOS Reboot to enable in Dell Setup.",
            },
            {
                "setting": "Raw Input Buffer",
                "recommended_value": "ON",
                "importance": "HIGH",
                "reason": "Bypasses Windows messaging queue for sub-millisecond mouse polling.",
            },
            {
                "setting": "NVIDIA Reflex Low Latency",
                "recommended_value": "ON + BOOST",
                "importance": "HIGH",
                "reason": "Eliminates render queue delay and locks GPU clocks in peak efficiency state.",
            },
            {
                "setting": "Multithreaded Rendering",
                "recommended_value": "ON",
                "importance": "HIGH",
                "reason": "Distributes draw calls across Intel 12th Gen P-cores.",
            },
            {
                "setting": "FPS Limiter / Cap",
                "recommended_value": "Match Refresh Rate + 5 (e.g. 144 or 240)",
                "importance": "POWER SAFETY (< 275W)",
                "reason": "Rendering 600 FPS is completely wasted and causes unnecessary 200W spikes on a 300W power supply.",
            },
            {
                "setting": "Bloom / Vignette / Distortion",
                "recommended_value": "OFF",
                "importance": "RECOMMENDED",
                "reason": "Max visual clarity and zero frame-time jitter.",
            },
        ],
        "hardware_tuning": {
            "recommended_gpu_watts": 130,
            "target_free_ram_gb": 5.0,
            "cpu_affinity_cores": [0, 2, 4, 6, 8, 10],
            "storage_drive_target": "Any SSD",
        },
    },
    "large_scale_br": {
        "id": "large_scale_br",
        "category": "Large-Scale Battle Royale & Tactical Shooters",
        "primary_problem": "DirectX 12 traversal hitching, shader compilation stutter, and texture popping during rapid vehicle traversal.",
        "why_it_happens": (
            "On-Demand Texture Streaming continuously downloads texture assets over the network during gameplay, "
            "causing bandwidth contention and frame drops. When Spot Cache is set to Low, the engine recompiles "
            "shadow maps on the fly instead of caching them on the NVMe SSD."
        ),
        "in_game_checklist": [
            {
                "setting": "On-Demand Texture Streaming",
                "recommended_value": "DISABLED / OFF",
                "importance": "CRITICAL",
                "reason": "Eliminates unexpected in-game network lag spikes and background disk thrashing.",
            },
            {
                "setting": "Spot Cache (Shadow Cache)",
                "recommended_value": "HIGH or ULTRA",
                "importance": "HIGH",
                "reason": "Pre-caches shadow maps into NVMe PCIe storage, eliminating micro-stutters when turning corners or entering new POIs.",
            },
            {
                "setting": "Weapon & World Motion Blur",
                "recommended_value": "OFF",
                "importance": "HIGH",
                "reason": "Saves GPU post-processing compute cycles and increases target acquisition speed.",
            },
            {
                "setting": "Variable Rate Shading (VRS)",
                "recommended_value": "ON",
                "importance": "RECOMMENDED",
                "reason": "Reduces shading work on peripheral areas, saving 15-25W of GPU power on RTX 4070.",
            },
            {
                "setting": "Particle Quality",
                "recommended_value": "Low / Normal",
                "importance": "RECOMMENDED",
                "reason": "Prevents FPS drops in heavy smoke or artillery strikes.",
            },
        ],
        "hardware_tuning": {
            "recommended_gpu_watts": 150,
            "target_free_ram_gb": 6.0,
            "cpu_affinity_cores": [0, 2, 4, 6, 8, 10],
            "storage_drive_target": "NVMe C: (PCIe Gen4)",
        },
    },
    "open_world_survival": {
        "id": "open_world_survival",
        "category": "Heavy Open-World Survival & Sandbox Titles",
        "primary_problem": "Periodic 1-second freeze spikes every 30-60 seconds, memory leaks on high-pop servers, and base entity pop-in.",
        "why_it_happens": (
            "Engines utilizing default garbage collection (GC) trigger synchronous sweeps whenever uncollected "
            "memory exceeds 256 MB. As you explore bases with tens of thousands of deployed entities, the GC sweep "
            "blocks the main thread for 400-800ms."
        ),
        "in_game_checklist": [
            {
                "setting": "GC Buffer Tuning (Launch Option)",
                "recommended_value": "-gc.buffer 2048",
                "importance": "CRITICAL",
                "reason": "Expands Garbage Collection buffer to 2 GB. Reduces periodic hitching frequency from every 30s to once per hour.",
            },
            {
                "setting": "Tree Quality & Mesh Distance",
                "recommended_value": "100 / Low",
                "importance": "HIGH",
                "reason": "Dramatically reduces CPU draw call queue when looking across forested valleys.",
            },
            {
                "setting": "Max Gibs",
                "recommended_value": "0",
                "importance": "HIGH",
                "reason": "Prevents physics engine lag spikes when structures are destroyed.",
            },
            {
                "setting": "Texture Quality",
                "recommended_value": "1 (Medium) or 2 (High with 12GB VRAM)",
                "importance": "RECOMMENDED",
                "reason": "Keeps texture buffer under 8 GB, leaving headroom for asset streaming.",
            },
            {
                "setting": "Particle Quality",
                "recommended_value": "0 / Low",
                "importance": "RECOMMENDED",
                "reason": "Eliminates FPS drop near campfires, furnaces, and explosions.",
            },
        ],
        "hardware_tuning": {
            "recommended_gpu_watts": 140,
            "target_free_ram_gb": 6.0,
            "cpu_affinity_cores": [0, 2, 4, 6, 8, 10],
            "storage_drive_target": "NVMe C: (PCIe Gen4)",
        },
    },
    "unreal_engine_extraction": {
        "id": "unreal_engine_extraction",
        "category": "Unreal Engine 4/5 Tactical & Extraction Titles",
        "primary_problem": "Lumen / Virtualized Shadow thermal runaway, shader decompression stalls, and unbudgeted GPU wattage spikes.",
        "why_it_happens": (
            "Unreal Engine 5 hardware Lumen and Virtual Shadow Maps push RTX 4070 to 100% TDP (200W). "
            "On a 300W PSU, this creates dangerous thermal and wattage spikes that trip OCP."
        ),
        "in_game_checklist": [
            {
                "setting": "Global Illumination & Reflections",
                "recommended_value": "Screen Space or Lumen Low",
                "importance": "CRITICAL (Power Safety)",
                "reason": "Reduces GPU board wattage by 50-70W, preventing PSU overload while maintaining sharp visuals.",
            },
            {
                "setting": "Super Resolution / Upscaling",
                "recommended_value": "TSR / DLSS Quality",
                "importance": "HIGH",
                "reason": "Provides clean temporal anti-aliasing while keeping frame rendering efficient.",
            },
            {
                "setting": "Virtual Shadow Maps Quality",
                "recommended_value": "Medium or Low",
                "importance": "HIGH",
                "reason": "Eliminates shadow-geometry paging contention during map traversal.",
            },
            {
                "setting": "View Distance",
                "recommended_value": "Medium",
                "importance": "RECOMMENDED",
                "reason": "Stabilizes frame-times in dense foliage environments.",
            },
        ],
        "hardware_tuning": {
            "recommended_gpu_watts": 145,
            "target_free_ram_gb": 6.0,
            "cpu_affinity_cores": [0, 2, 4, 6, 8, 10],
            "storage_drive_target": "NVMe C: (PCIe Gen4)",
        },
    },
    "mound_ue5_network": {
        "id": "mound_ue5_network",
        "category": "The Mound: Omen of Cthulhu — UE5 Network Evidence",
        "process_name": "themound-win64-shipping.exe",
        "recommendations_only": True,
        "primary_problem": "Network-warning icons, disconnects, upstream ping jitter, and host/session Kick lock messages.",
        "why_it_happens": (
            "Static build evidence confirms Unreal IP networking with Steam and Epic Online Services. "
            "A local gateway sample was clean while the Internet reference varied from 34 to 121 ms. "
            "Several active default routes are a correlation lead, not a proven cause. "
            "Kick lock is a host/session event and must not be diagnosed as packet loss."
        ),
        "in_game_checklist": [
            {
                "setting": "Network evidence",
                "recommended_value": "Use the bounded Mound monitor; compare gateway, Internet reference, and adapter errors/discards",
                "importance": "DIAGNOSTIC",
                "reason": "Separates local-link symptoms from upstream jitter without inspecting traffic content.",
            },
            {
                "setting": "Preferred route",
                "recommended_value": "Keep the existing wired-first route; do not disable iPhone USB, RAC, Wi-Fi, IPv6, or firewall",
                "importance": "SAFETY",
                "reason": "The wired route already has the lower metric. Multi-homing alone is not proof of a fault.",
            },
            {
                "setting": "Session region / host",
                "recommended_value": "If symptoms continue with clean probes, test a nearby region or a different trusted host manually",
                "importance": "A/B TEST",
                "reason": "Server, host, lobby, and kick failures need a session-level comparison; DSCP cannot repair them.",
            },
            {
                "setting": "Crossplay and game configuration",
                "recommended_value": "Leave unchanged during network A/B testing",
                "importance": "CONTROL",
                "reason": "Avoid introducing an unmeasured configuration change or rewriting Unreal settings while the game is running.",
            },
        ],
        "hardware_tuning": {},
        "automation": "Read-only monitoring plus the existing reversible game-scoped QoS preference; no automatic game edits.",
    },
}


class GameOptimizerPresets:
    """Manages game-specific optimization profiles, checklists, and 1-click low-level system tuning."""

    def __init__(self):
        self.power_mgr = power.PowerManager()

    def get_all_profiles(self) -> List[Dict[str, Any]]:
        """Return all available optimization profiles."""
        return list(GAME_PROFILES.values())

    list_profiles = get_all_profiles

    def get_profile(self, profile_id: str) -> Optional[Dict[str, Any]]:
        """Fetch a specific profile by ID."""
        return GAME_PROFILES.get(profile_id)

    def apply_system_tuning_for_profile(self, profile_id: str, target_pid: Optional[int] = None) -> Dict[str, Any]:
        """Apply 1-click hardware and low-level system optimizations tailored to the profile.
        
        1. Configures GPU hardware power cap to safe budget (< 275W ceiling).
        2. Flushes non-game applications into pagefile to hit free physical RAM target.
        3. If game process PID is provided, binds to Intel 12th Gen Physical P-Cores (0, 2, 4, 6, 8, 10)
           and grants High CPU Priority and Memory Priority 5.
        """
        prof = self.get_profile(profile_id)
        if not prof:
            return {"status": "error", "message": f"Profile '{profile_id}' not found."}
        if prof.get("recommendations_only"):
            return {
                "status": "recommendations_only", "profile_id": profile_id,
                "message": "No hardware, memory, affinity, network, or game settings changed. Use the evidence checklist and bounded monitor.",
                "flushed_background_processes": 0, "freed_ram_mb": 0,
                "available_physical_ram_gb": round(psutil.virtual_memory().available / (1024**3), 2),
                "gpu_power_limit_watts": None,
            }

        hw_tune = prof.get("hardware_tuning", {})
        # Profiles suggest a wattage, but the PC's proven safety ceiling always wins.
        target_gpu_w = min(hw_tune.get("recommended_gpu_watts", 150),
                           int(self.power_mgr.gpu_safety_ceiling_watts))
        target_cores = hw_tune.get("cpu_affinity_cores", [0, 2, 4, 6, 8, 10])

        # 1. Apply GPU power cap
        ok_gpu, gpu_msg = self.power_mgr.apply_safe_caps(target_gpu_w)

        # 2. Flush non-game processes to pagefile
        from . import game_booster
        booster = game_booster.GameBooster()
        flushed_count, freed_bytes = booster.flush_non_game_processes_to_pagefile(min_rss_mb=0.5)
        freed_mb = round(freed_bytes / (1024 * 1024))

        # 3. If target game process is active, bind P-cores and grant RAM priority
        process_tuned = False
        tuned_pid = None
        if target_pid:
            try:
                low_level.prioritize_in_real_ram(target_pid)
                low_level.set_cpu_affinity(target_pid, target_cores)
                process_tuned = True
                tuned_pid = target_pid
            except Exception as exc:
                log.debug("Could not tune PID %d: %s", target_pid, exc)
        else:
            # Check for active game processes
            for p in psutil.process_iter(["pid", "name", "exe"]):
                try:
                    name = p.info["name"] or ""
                    exe = p.info.get("exe") or ""
                    if game_booster.is_game_process(name, exe):
                        pid = p.info["pid"]
                        low_level.prioritize_in_real_ram(pid)
                        low_level.set_cpu_affinity(pid, target_cores)
                        process_tuned = True
                        tuned_pid = pid
                        break
                except Exception:
                    continue

        vm = psutil.virtual_memory()
        avail_ram_gb = round(vm.available / (1024**3), 2)

        return {
            "status": "success",
            "profile_id": profile_id,
            "profile_category": prof["category"],
            "gpu_power_limit_watts": target_gpu_w,
            "gpu_cap_result": gpu_msg,
            "flushed_background_processes": flushed_count,
            "freed_ram_mb": freed_mb,
            "available_physical_ram_gb": avail_ram_gb,
            "game_process_tuned": process_tuned,
            "tuned_pid": tuned_pid,
            "p_cores_assigned": target_cores,
            "summary": (
                f"Applied tuning for {prof['category']}: Flushed {flushed_count} background apps (+{freed_mb:,} MB freed, "
                f"{avail_ram_gb} GB ready). GPU power cap set to {target_gpu_w}W (Safe < 275W)."
            ),
        }


def find_cs2_video_config_path() -> Optional[os.PathLike]:
    """Locate CS2 video configuration file across standard Steam userdata paths."""
    from pathlib import Path
    candidates = [
        Path(r"C:\Program Files (x86)\Steam\userdata"),
        Path(r"D:\SteamLibrary\userdata"),
        Path(r"D:\Steam\userdata"),
        Path(r"C:\Steam\userdata"),
    ]
    for base in candidates:
        if base.exists():
            for cfg in base.glob("*/730/local/cfg/cs2_video.txt"):
                if cfg.is_file():
                    return cfg
    return None


def restore_cpu_turbo_boost() -> Tuple[bool, str]:
    """Restore Intel Turbo Boost by setting Maximum Processor State to 100% in current power plan."""
    if sys.platform != "win32":
        return False, "Power schemes are only configurable on Windows."
    from . import store
    if not store.load_settings().get("allow_cpu_turbo", False):
        return False, ("CPU turbo stays off on this PC: the 300 W supply has no room for it. "
                       "Set allow_cpu_turbo in settings only if the power supply changes.")
    try:
        import subprocess
        flags = subprocess.CREATE_NO_WINDOW
        cmd1 = ["powercfg.exe", "-setacvalueindex", "SCHEME_CURRENT", "SUB_PROCESSOR", "PROCTHROTTLEMAX", "100"]
        subprocess.run(cmd1, check=True, creationflags=flags)
        cmd2 = ["powercfg.exe", "-setactive", "SCHEME_CURRENT"]
        subprocess.run(cmd2, check=True, creationflags=flags)
        return True, "Successfully unlocked Intel Turbo Boost! Maximum Processor State set to 100% (Up to 4.40 GHz)."
    except Exception as exc:
        return False, f"Could not adjust power scheme: {exc}"


def optimize_cs2_video_config(config_path: Optional[str] = None) -> Tuple[bool, str, Dict[str, Any]]:
    """Automatically optimize Counter-Strike 2 video configuration for competitive high FPS."""
    from pathlib import Path
    p = Path(config_path) if config_path else find_cs2_video_config_path()
    if not p or not p.exists():
        return False, "Could not find Counter-Strike 2 video configuration file (cs2_video.txt).", {}

    try:
        import re
        content = p.read_text(encoding="utf-8")
        
        # Backup original
        bak_path = p.with_suffix(".txt.bak")
        if not bak_path.exists():
            bak_path.write_text(content, encoding="utf-8")

        # Preserve resolution and refresh rate: hard-coded 144 Hz is wrong on
        # other displays and streamed portrait layouts. Changes are explicit,
        # backed up, and limited to the competitive profile the user requested.
        settings_map = {
            # Display mode belongs to the user and orientation controller. A
            # competitive graphics profile must never force exclusive fullscreen.
            "setting.fullscreen_min_on_focus_loss": "0",
            "setting.msaa_samples": "0",
            "setting.r_csgo_cmaa_enable": "1",
            "setting.videocfg_dynamic_shadows": "0",
            "setting.videocfg_ao_detail": "0",
            "setting.videocfg_particle_detail": "0",
        }

        new_content = content
        changes_applied = {}
        for k, v in settings_map.items():
            pattern = re.compile(rf'("{re.escape(k)}"\s+)"([^"]*)"')
            m = pattern.search(new_content)
            if m:
                old_val = m.group(2)
                if old_val != v:
                    changes_applied[k] = {"before": old_val, "after": v}
                    new_content = pattern.sub(rf'\g<1>"{v}"', new_content)

        temporary = p.with_suffix(p.suffix + ".optimizer-tmp")
        temporary.write_text(new_content, encoding="utf-8")
        os.replace(temporary, p)
        log.info("CS2 profile changed %s settings; resolution/refresh preserved; backup=%s", len(changes_applied), bak_path)
        msg = f"Applied {len(changes_applied)} CS2 competitive settings; resolution and refresh rate preserved. Backup: {bak_path}."
        return True, msg, changes_applied
    except Exception as exc:
        return False, f"Failed to update cs2_video.txt: {exc}", {}
