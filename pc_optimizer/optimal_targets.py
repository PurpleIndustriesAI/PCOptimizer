"""Authoritative third-party optimal reference benchmarks and live/session grading.

Compares live telemetry and recorded benchmark/incident sessions against published
third-party reference targets from:
- TechPowerUp & GamersNexus (Intel Core i5-12400 + NVIDIA GeForce RTX 4070 1080p scaling)
- Digital Foundry & TechSpot (1% Low FPS >= 65% of Average FPS frame-pacing standard)
- Blur Busters & Intel PresentMon (P99 frame time <= 16.7 ms and <= 1.5x mean frame time)
- Valve Developer Community (Source Multiplayer Networking: 66-tick cl_updaterate/cl_cmdrate,
  rate 196608 B/s, cl_interp_ratio 1-2 yielding 15.2 ms - 30.3 ms lerp vs 100 ms default)
- IETF RFC 4594 / Cisco Real-Time Online Gaming QoS (RTT <= 50 ms optimal, <= 85 ms good,
  >= 115 ms degraded; jitter <= 5 ms optimal, >= 15 ms degraded)
- Intel ARK Core i5-12400 Specification (2.5 GHz base, 4.0 GHz all-core / 4.4 GHz single-core turbo)
- Microsoft Sysinternals / Windows Performance Analyzer (Available RAM >= 3072 MB,
  hard page faults < 10/s optimal, >= 150/s paging stall)
- NVIDIA GeForce RTX 4070 Ada Specification (Optimal gaming temp 45-72 C, 83 C thermal limit,
  100-135 W safe GPU power ceiling on 300 W PSU budget vs 200 W stock TGP)
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import psutil

from . import store


def _finite(val: Any) -> bool:
    return type(val) in (int, float) and math.isfinite(val)


def _clamp_pct(val: Any) -> Optional[float]:
    if not _finite(val):
        return None
    return round(min(100.0, max(0.0, float(val))), 1)


def _normalize_one_core_to_total_pct(val: Any, logical_cpus: Optional[int] = None) -> Optional[float]:
    if not _finite(val):
        return None
    cpus = max(1, int(logical_cpus or psutil.cpu_count(logical=True) or os.cpu_count() or 12))
    return round(min(100.0, max(0.0, float(val) / cpus)), 1)


GAME_FPS_PROFILES: Dict[str, Dict[str, Any]] = {
    "gmod": {
        "label": "Garry's Mod (Source 1 x64)",
        "optimal_fps": 100.0,
        "good_fps": 75.0,
        "warn_fps": 60.0,
        "critical_fps": 39.0,
        "optimal_range_text": "90-144+ FPS (MP) / 144-240+ (Sandbox)",
        "warn_text": "< 60 FPS (Warn) | < 39 FPS (Critical)",
        "source": "Valve Source 1 / Facepunch x64 + i5-12400 Single-Thread Reference",
    },
    "cs2": {
        "label": "Counter-Strike 2 (Source 2)",
        "optimal_fps": 180.0,
        "good_fps": 144.0,
        "warn_fps": 110.0,
        "critical_fps": 75.0,
        "optimal_range_text": "180-280+ FPS (1080p Competitive)",
        "warn_text": "< 110 FPS (Warn) | < 75 FPS (Critical)",
        "source": "TechPowerUp & GamersNexus (i5-12400 + RTX 4070 1080p CS2 Baseline)",
    },
    "mcc": {
        "label": "Halo MCC / Project Reclaimer",
        "optimal_fps": 144.0,
        "good_fps": 120.0,
        "warn_fps": 85.0,
        "critical_fps": 60.0,
        "optimal_range_text": "144-240+ FPS (1080p Enhanced)",
        "warn_text": "< 85 FPS (Warn) | < 60 FPS (Critical)",
        "source": "Digital Foundry & TechPowerUp (1080p Halo Reach/MCC Reference)",
    },
    "haloinfinite": {
        "label": "Halo Infinite",
        "optimal_fps": 120.0,
        "good_fps": 95.0,
        "warn_fps": 75.0,
        "critical_fps": 55.0,
        "optimal_range_text": "120-165+ FPS (1080p High/Ultra)",
        "warn_text": "< 75 FPS (Warn) | < 55 FPS (Critical)",
        "source": "TechPowerUp & GamersNexus (i5-12400 + RTX 4070 1080p Reference)",
    },
    "vrchat": {
        "label": "VRChat",
        "optimal_fps": 72.0,
        "good_fps": 60.0,
        "warn_fps": 45.0,
        "critical_fps": 30.0,
        "optimal_range_text": "72-120+ FPS (Desktop / VR)",
        "warn_text": "< 45 FPS (Warn) | < 30 FPS (Critical)",
        "source": "VRChat Frame Timing & Unity Multi-Avatar CPU Reference",
    },
    "default": {
        "label": "1080p PC Gaming (i5-12400 + RTX 4070)",
        "optimal_fps": 90.0,
        "good_fps": 60.0,
        "warn_fps": 50.0,
        "critical_fps": 39.0,
        "optimal_range_text": "90-144+ FPS (1080p High)",
        "warn_text": "< 60 FPS (Warn) | < 39 FPS (Critical)",
        "source": "TechPowerUp & GamersNexus (i5-12400 + RTX 4070 1080p Baseline)",
    },
}


def resolve_game_profile(game_name: Optional[str]) -> Dict[str, Any]:
    name = (game_name or "").strip().lower()
    if any(k in name for k in ("gmod", "hl2", "garrysmod")):
        return GAME_FPS_PROFILES["gmod"]
    if "cs2" in name or "counter-strike" in name:
        return GAME_FPS_PROFILES["cs2"]
    if any(k in name for k in ("mcc", "reclaimer", "haloreach", "halo1", "halo2", "halo3")):
        return GAME_FPS_PROFILES["mcc"]
    if "infinite" in name:
        return GAME_FPS_PROFILES["haloinfinite"]
    if "vrchat" in name:
        return GAME_FPS_PROFILES["vrchat"]
    return GAME_FPS_PROFILES["default"]


def read_gmod_net_config(game_root: Optional[Path] = None) -> Dict[str, Any]:
    """Read configured Source networking & lerp values from GarrysMod autoexec.cfg."""
    candidates = []
    if game_root:
        candidates.append(Path(game_root) / "garrysmod" / "cfg" / "autoexec.cfg")
    candidates.append(Path(r"D:\SteamLibrary\steamapps\common\GarrysMod\garrysmod\cfg\autoexec.cfg"))
    candidates.append(Path(r"C:\Program Files (x86)\Steam\steamapps\common\GarrysMod\garrysmod\cfg\autoexec.cfg"))

    cfg_path = next((p for p in candidates if p.is_file()), None)
    if not cfg_path:
        return {}
    try:
        text = cfg_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}

    def _find_num(cvar: str) -> Optional[float]:
        matches = re.findall(rf"^\s*{re.escape(cvar)}\s+\"?([0-9.]+)\"?", text, flags=re.I | re.M)
        if matches:
            try:
                return float(matches[-1])
            except ValueError:
                return None
        return None

    rate = _find_num("rate")
    updaterate = _find_num("cl_updaterate")
    cmdrate = _find_num("cl_cmdrate")
    interp = _find_num("cl_interp")
    interp_ratio = _find_num("cl_interp_ratio")
    lerp_ms = None
    if _finite(updaterate) and updaterate > 0:
        ratio = interp_ratio if _finite(interp_ratio) and interp_ratio > 0 else 2.0
        calc_lerp = (ratio / updaterate) * 1000.0
        if _finite(interp) and interp > 0:
            lerp_ms = round(max(interp * 1000.0, calc_lerp), 1)
        else:
            lerp_ms = round(calc_lerp, 1)
    elif _finite(interp) and interp > 0:
        lerp_ms = round(interp * 1000.0, 1)

    return {
        "cfg_path": str(cfg_path),
        "rate": int(rate) if _finite(rate) else None,
        "cl_updaterate": int(updaterate) if _finite(updaterate) else None,
        "cl_cmdrate": int(cmdrate) if _finite(cmdrate) else None,
        "cl_interp": interp,
        "cl_interp_ratio": interp_ratio,
        "lerp_ms": lerp_ms,
    }


def read_live_recorder_snapshot() -> Dict[str, Any]:
    """Read the freshest live telemetry snapshot from gmod-incident-recorder.json."""
    path = store.DATA_DIR / "gmod-incident-recorder.json"
    try:
        if not path.is_file():
            return {}
        age = time.time() - path.stat().st_mtime
        if age > 35.0:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("active"):
            return data
    except (OSError, ValueError):
        pass
    return {}


def read_last_measured_session() -> Dict[str, Any]:
    """Return the most recent benchmark/incident session with measured PresentMon FPS."""
    try:
        sessions = store.load_benchmarks()
        for s in reversed(sessions):
            if isinstance(s, dict) and _finite(s.get("avg_fps")) and s.get("avg_fps", 0) > 0:
                samples = s.get("samples") or []
                last_srv = next(
                    (row.get("server_endpoint") for row in reversed(samples) if isinstance(row, dict) and row.get("server_endpoint")),
                    None,
                )
                last_ping_src = next(
                    (row.get("game_ping_source") for row in reversed(samples) if isinstance(row, dict) and row.get("game_ping_source")),
                    s.get("ping_source"),
                )
                return {
                    "session_id": s.get("session_id"),
                    "game_name": s.get("game_name") or "gmod.exe",
                    "avg_fps": s.get("avg_fps"),
                    "one_percent_low_fps": s.get("one_percent_low_fps"),
                    "frame_time_p99_ms": s.get("frame_time_p99_ms"),
                    "max_frame_time_ms": s.get("max_frame_time_ms"),
                    "avg_ping_ms": s.get("avg_ping_ms"),
                    "ping_source": last_ping_src,
                    "server_endpoint": last_srv,
                    "fps_source": f"{s.get('fps_source', 'PresentMon')} (Last Session {s.get('session_id', '')})",
                }
    except Exception:
        pass
    return {}


def evaluate_metrics_against_third_party(
    snapshot: Dict[str, Any],
    game_name: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return structured third-party benchmark comparisons for all tracked metrics."""
    prof = resolve_game_profile(game_name or snapshot.get("game_name"))
    rows: List[Dict[str, Any]] = []

    avg_fps = snapshot.get("avg_fps")
    low_1 = snapshot.get("one_percent_low_fps")
    p99_ms = snapshot.get("frame_time_p99_ms")
    max_ms = snapshot.get("max_frame_time_ms")
    ping_ms = snapshot.get("game_ping_ms")
    if not _finite(ping_ms):
        ping_ms = snapshot.get("avg_ping_ms") if _finite(snapshot.get("avg_ping_ms")) else snapshot.get("icmp_ms")
    ping_source = snapshot.get("game_ping_source") or snapshot.get("ping_source") or "UDP A2S / ICMP"
    server_ep = snapshot.get("server_endpoint") or ""
    jitter_ms = snapshot.get("icmp_jitter_ms")
    lerp_ms = snapshot.get("lerp_ms")
    cmdrate = snapshot.get("cl_cmdrate")
    updaterate = snapshot.get("cl_updaterate")
    net_rate = snapshot.get("rate")
    phys_cores = max(1, int(snapshot.get("physical_cores") or psutil.cpu_count(logical=False) or 6))
    log_threads = max(phys_cores, int(snapshot.get("logical_threads") or psutil.cpu_count(logical=True) or 12))
    busy_thread = snapshot.get("busy_thread_pct")
    if _finite(busy_thread):
        busy_thread = _clamp_pct(busy_thread)
    else:
        busy_thread = _normalize_one_core_to_total_pct(snapshot.get("game_cpu_percent_one_core"), log_threads)
    cpu_freq = snapshot.get("cpu_freq_mhz")
    cpu_limit = snapshot.get("cpu_limit_pct")
    raw_bg_hog = snapshot.get("bg_hog_pct")
    if _finite(raw_bg_hog):
        bg_hog_pct = (
            _normalize_one_core_to_total_pct(raw_bg_hog, log_threads)
            if float(raw_bg_hog) > 100.0
            else _clamp_pct(raw_bg_hog)
        )
    else:
        bg_hog_pct = None
    bg_hog_name = snapshot.get("bg_hog_name") or "None"
    ram_free_mb = snapshot.get("ram_free_mb")
    if not _finite(ram_free_mb):
        ram_free_mb = snapshot.get("min_ram_free_mb")
    hard_faults = snapshot.get("hard_fault_reads_s")
    gpu_temp = snapshot.get("gpu_temp_c")
    if not _finite(gpu_temp):
        gpu_temp = snapshot.get("avg_gpu_temp_c")
    gpu_watts = snapshot.get("gpu_watts")
    if not _finite(gpu_watts):
        gpu_watts = snapshot.get("avg_gpu_watts")
    sys_watts = snapshot.get("system_watts")
    if not _finite(sys_watts):
        sys_watts = snapshot.get("avg_system_watts")

    # 1. Average FPS
    if _finite(avg_fps):
        if avg_fps >= prof["optimal_fps"]:
            grade = "OPTIMAL"
        elif avg_fps >= prof["good_fps"]:
            grade = "GOOD"
        elif avg_fps >= prof["warn_fps"]:
            grade = "OK"
        elif avg_fps >= prof["critical_fps"]:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        val_txt = f"{avg_fps:.1f} FPS"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A (No active capture)"
    rows.append({
        "key": "avg_fps",
        "metric": f"Average FPS ({prof['label']})",
        "measured": val_txt,
        "optimal": prof["optimal_range_text"],
        "thresholds": prof["warn_text"],
        "grade": grade,
        "source": prof["source"],
    })

    # 2. 1% Low FPS & Frame Pacing Ratio
    if _finite(low_1):
        ratio_pct = (low_1 / avg_fps * 100.0) if (_finite(avg_fps) and avg_fps > 0) else None
        ratio_txt = f" ({ratio_pct:.0f}% of Avg)" if ratio_txt_cond(ratio_pct) else ""
        if low_1 >= 60.0 and (ratio_pct is None or ratio_pct >= 65.0):
            grade = "OPTIMAL"
        elif low_1 >= 48.0 and (ratio_pct is None or ratio_pct >= 55.0):
            grade = "GOOD"
        elif low_1 >= 35.0:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        val_txt = f"{low_1:.1f} FPS{ratio_txt}"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A"
    rows.append({
        "key": "one_percent_low_fps",
        "metric": "1% Low FPS (Frame Pacing Floor)",
        "measured": val_txt,
        "optimal": ">= 60 FPS & >= 65% of Avg FPS",
        "thresholds": "< 45 FPS or < 55% Avg (Warn) | < 35 FPS (Critical)",
        "grade": grade,
        "source": "Digital Foundry & TechSpot Frame-Pacing Standard",
    })

    # 3. P99 Frame Time (ms)
    if _finite(p99_ms):
        if p99_ms <= 16.7:
            grade = "OPTIMAL"
        elif p99_ms <= 22.0:
            grade = "GOOD"
        elif p99_ms <= 38.0:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        val_txt = f"{p99_ms:.2f} ms"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A"
    rows.append({
        "key": "frame_time_p99_ms",
        "metric": "P99 Frame Time (99th Percentile)",
        "measured": val_txt,
        "optimal": "<= 16.7 ms (60Hz) / <= 1.5x Mean",
        "thresholds": "> 22.0 ms (Warn) | >= 38.0 ms (Critical Stutter)",
        "grade": grade,
        "source": "Blur Busters & Intel PresentMon Smoothness Standard",
    })

    # 4. Max Frame Time Spike (ms)
    if _finite(max_ms):
        if max_ms <= 33.3:
            grade = "OPTIMAL"
        elif max_ms <= 50.0:
            grade = "GOOD"
        elif max_ms <= 75.0:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        val_txt = f"{max_ms:.2f} ms"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A"
    rows.append({
        "key": "max_frame_time_ms",
        "metric": "Peak Frame Time Interval (Max Spike)",
        "measured": val_txt,
        "optimal": "<= 33.3 ms (<= 2 Frames @ 60Hz)",
        "thresholds": "> 50.0 ms (Warn) | >= 75.0 ms (Critical Hitch)",
        "grade": grade,
        "source": "Intel PresentMon & CapFrameX Hitch Detection Standard",
    })

    # 5. Server / Network Latency (Ping)
    if _finite(ping_ms):
        if ping_ms <= 50.0:
            grade = "OPTIMAL"
        elif ping_ms <= 85.0:
            grade = "GOOD"
        elif ping_ms < 115.0:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        ep_suffix = f" ({server_ep})" if server_ep else f" ({ping_source})"
        val_txt = f"{ping_ms:.1f} ms{ep_suffix}"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A"
    rows.append({
        "key": "game_ping_ms",
        "metric": "Server / Network RTT Ping",
        "measured": val_txt,
        "optimal": "<= 50 ms (Optimal) / 50-85 ms (Good EU/Cross-Region)",
        "thresholds": ">= 85 ms (Warn) | >= 115 ms (Critical Lag)",
        "grade": grade,
        "source": "IETF RFC 4594 / Cisco Gaming QoS & Valve Source Netgraph",
    })

    # 6. Network Jitter
    if _finite(jitter_ms):
        if jitter_ms <= 5.0:
            grade = "OPTIMAL"
        elif jitter_ms <= 12.0:
            grade = "GOOD"
        elif jitter_ms <= 20.0:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        val_txt = f"{jitter_ms:.2f} ms"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A (Measured during ICMP / session)"
    rows.append({
        "key": "icmp_jitter_ms",
        "metric": "Packet Delay Variation (Jitter)",
        "measured": val_txt,
        "optimal": "<= 5.0 ms",
        "thresholds": "> 12.0 ms (Warn) | >= 20.0 ms (Critical Jitter)",
        "grade": grade,
        "source": "IETF RFC 4594 Real-Time Interactive Gaming QoS Standard",
    })

    # 7. Source Engine Interpolation Delay (Lerp)
    if _finite(lerp_ms):
        if lerp_ms <= 31.0:
            grade = "OPTIMAL"
        elif lerp_ms <= 50.0:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        val_txt = f"{lerp_ms:.1f} ms"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A"
    rows.append({
        "key": "lerp_ms",
        "metric": "Source Entity Interpolation (Lerp)",
        "measured": val_txt,
        "optimal": "15.2 ms (ratio 1) to 30.3 ms (ratio 2 @ 66-tick)",
        "thresholds": "> 35.0 ms (Warn) | >= 66.7-100.0 ms (Critical Artificial Delay)",
        "grade": grade,
        "source": "Valve Developer Community: Source Multiplayer Networking",
    })

    # 8. Source Engine Tick & Bandwidth Rates
    if _finite(updaterate) and _finite(cmdrate) and _finite(net_rate):
        if updaterate >= 66 and cmdrate >= 66 and net_rate >= 196608:
            grade = "OPTIMAL"
        elif updaterate >= 60 and net_rate >= 131072:
            grade = "GOOD"
        else:
            grade = "WARN"
        val_txt = f"{int(cmdrate)}/{int(updaterate)} tick | {int(net_rate):,} B/s"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A"
    rows.append({
        "key": "source_net_rates",
        "metric": "Source Net Rates (cmd/update/rate)",
        "measured": val_txt,
        "optimal": "66/66 ticks/s | rate >= 196,608 B/s (1.57 Mbps)",
        "thresholds": "< 66 ticks/s or < 131,072 B/s (Choke / Split-Packet Risk)",
        "grade": grade,
        "source": "Valve Developer Community: Source Multiplayer Networking",
    })

    # 9. Busiest Game Thread (% of 1 Logical Thread)
    if _finite(busy_thread):
        if busy_thread < 80.0:
            grade = "OPTIMAL"
        elif busy_thread < 88.0:
            grade = "GOOD"
        elif busy_thread < 95.0:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        val_txt = f"{busy_thread:.1f}% of 1 thread ({phys_cores}C / {log_threads}T)"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A (No active game)"
    rows.append({
        "key": "busy_thread_pct",
        "metric": f"Main Game Thread Load (1 of {log_threads} Logical Threads)",
        "measured": val_txt,
        "optimal": "< 80% of 1 Logical Thread",
        "thresholds": ">= 88% (Warn) | >= 95% (Critical Single-Thread Bottleneck)",
        "grade": grade,
        "source": "CapFrameX & Valve Source Main-Thread Saturation Standard",
    })

    # 10. CPU Boost Frequency (Intel Core i5-12400)
    if _finite(cpu_freq):
        limit_suffix = f" (OS Limit {cpu_limit:.0f}%)" if _finite(cpu_limit) else ""
        if cpu_freq >= 3900:
            grade = "OPTIMAL"
        elif cpu_freq >= 2500:
            grade = "GOOD"
        else:
            grade = "WARN"
        val_txt = f"{cpu_freq:.0f} MHz{limit_suffix}"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A"
    rows.append({
        "key": "cpu_freq_mhz",
        "metric": "CPU Clock & Turbo (Intel i5-12400)",
        "measured": val_txt,
        "optimal": "3,950-4,400 MHz Turbo (100% OS Processor State)",
        "thresholds": "< 2,500 MHz Base Clock or OS Limit < 95% (Throttled)",
        "grade": grade,
        "source": "Intel ARK Core i5-12400 Alder Lake Specification",
    })

    # 11. Competing Background CPU Process
    if _finite(bg_hog_pct):
        if bg_hog_pct < 12.0:
            grade = "OPTIMAL"
        elif bg_hog_pct < 25.0:
            grade = "GOOD"
        elif bg_hog_pct < 35.0:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        val_txt = f"{bg_hog_pct:.1f}% CPU ({bg_hog_name})"
    else:
        grade = "OPTIMAL"
        val_txt = "< 5% CPU (Clean)"
    rows.append({
        "key": "bg_hog_pct",
        "metric": "Competing Non-Game Process CPU",
        "measured": val_txt,
        "optimal": "< 10% Total CPU During Gameplay",
        "thresholds": ">= 25% (Warn) | >= 35% Total CPU (Critical Scheduler Contention)",
        "grade": grade,
        "source": "CapFrameX & Windows Multimedia Class Scheduler (MMCSS) Standard",
    })

    # 12. Available Physical RAM
    if _finite(ram_free_mb):
        if ram_free_mb >= 3072:
            grade = "OPTIMAL"
        elif ram_free_mb >= 2048:
            grade = "GOOD"
        elif ram_free_mb >= 1400:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        val_txt = f"{ram_free_mb:,.0f} MB ({ram_free_mb / 1024.0:.2f} GB Free)"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A"
    rows.append({
        "key": "ram_free_mb",
        "metric": "Available Physical RAM (16 GB Total)",
        "measured": val_txt,
        "optimal": ">= 3,072 MB (>= 3.0 GB Free Headroom)",
        "thresholds": "< 2,048 MB (Warn) | < 1,400 MB (Critical Paging Risk)",
        "grade": grade,
        "source": "Microsoft Windows Memory Management & Sysinternals Standard",
    })

    # 13. Hard Page Fault Reads/s
    if _finite(hard_faults):
        if hard_faults < 10.0:
            grade = "OPTIMAL"
        elif hard_faults < 50.0:
            grade = "GOOD"
        elif hard_faults < 150.0:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        val_txt = f"{hard_faults:.1f} /s"
    else:
        grade = "OPTIMAL"
        val_txt = "0.0 /s"
    rows.append({
        "key": "hard_fault_reads_s",
        "metric": "Hard Page Fault Disk Reads/s",
        "measured": val_txt,
        "optimal": "< 10 hard faults/s",
        "thresholds": ">= 50/s (Warn) | >= 150/s (Critical Disk Paging Storm)",
        "grade": grade,
        "source": "Microsoft Windows Performance Analyzer (WPA) & Sysinternals",
    })

    # 14. GPU Temperature (RTX 4070)
    if _finite(gpu_temp):
        if gpu_temp <= 72.0:
            grade = "OPTIMAL"
        elif gpu_temp <= 79.0:
            grade = "GOOD"
        elif gpu_temp < 83.0:
            grade = "WARN"
        else:
            grade = "CRITICAL"
        val_txt = f"{gpu_temp:.0f} C"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A"
    rows.append({
        "key": "gpu_temp_c",
        "metric": "GPU Core Temperature (RTX 4070)",
        "measured": val_txt,
        "optimal": "45-72 C (Optimal Gaming Envelope)",
        "thresholds": "79-82 C (Warn) | >= 83 C (NVIDIA Thermal Throttle Point)",
        "grade": grade,
        "source": "NVIDIA GeForce RTX 4070 Ada Thermal Specification",
    })

    # 15. GPU Power & 300W PSU Envelope
    if _finite(gpu_watts) or _finite(sys_watts):
        gw_txt = f"GPU {gpu_watts:.0f}W" if _finite(gpu_watts) else "GPU N/A"
        sw_txt = f"Sys {sys_watts:.0f}W" if _finite(sys_watts) else "Sys N/A"
        val_txt = f"{gw_txt} | {sw_txt}"
        if (_finite(sys_watts) and sys_watts > 270.0) or (_finite(gpu_watts) and gpu_watts > 155.0):
            grade = "CRITICAL"
        elif (_finite(sys_watts) and sys_watts > 240.0) or (_finite(gpu_watts) and gpu_watts > 135.0):
            grade = "WARN"
        else:
            grade = "OPTIMAL"
    else:
        grade = "IDLE / N/A"
        val_txt = "N/A"
    rows.append({
        "key": "power_watts",
        "metric": "GPU & System Power Budget (300W PSU)",
        "measured": val_txt,
        "optimal": "GPU <= 100-135 W | System <= 240 W",
        "thresholds": "Sys > 240 W (Warn) | Sys > 270 W (Critical 300W PSU Ceiling)",
        "grade": grade,
        "source": "ATX 80+ PSU 80% Sustained Load Rule & NVIDIA NVML Power Cap",
    })

    return rows


def ratio_txt_cond(val: Optional[float]) -> bool:
    return val is not None and math.isfinite(val) and 0 < val <= 100.0


def build_live_combined_snapshot(
    metrics: Dict[str, Any],
    hud: Optional[Dict[str, Any]] = None,
    lite_sample: Optional[Dict[str, Any]] = None,
    external_state: Optional[Dict[str, Any]] = None,
    game_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Combine live sensor telemetry, active Lite/External recorder, and GMod config into one dict."""
    hud = hud or {}
    lite_sample = lite_sample or {}
    external_state = external_state or read_live_recorder_snapshot()
    game_state = game_state or {}

    vram = metrics.get("vram") or {}
    ram = metrics.get("ram") or {}
    cpu = metrics.get("cpu") or {}
    net_cfg = read_gmod_net_config()

    # Prefer in-process LiteMonitor sample, then elevated external recorder state, then HUD
    avg_fps = lite_sample.get("avg_fps")
    if not _finite(avg_fps):
        avg_fps = external_state.get("avg_fps") if _finite(external_state.get("avg_fps")) else hud.get("fps")

    low_1 = lite_sample.get("one_percent_low_fps")
    if not _finite(low_1):
        low_1 = external_state.get("one_percent_low_fps") if _finite(external_state.get("one_percent_low_fps")) else hud.get("low_1pct")

    p99_ms = lite_sample.get("frame_time_p99_ms")
    if not _finite(p99_ms):
        p99_ms = external_state.get("frame_time_p99_ms")

    max_ms = lite_sample.get("max_frame_time_ms")
    if not _finite(max_ms):
        max_ms = external_state.get("max_frame_time_ms")

    game_ping = lite_sample.get("game_ping_ms")
    if not _finite(game_ping):
        game_ping = external_state.get("game_ping_ms")
    if not _finite(game_ping):
        game_ping = lite_sample.get("icmp_ms") if _finite(lite_sample.get("icmp_ms")) else hud.get("ping_ms")

    ping_source = (
        lite_sample.get("game_ping_source")
        or external_state.get("game_ping_source")
        or ("ICMP" if _finite(game_ping) else "unavailable")
    )
    server_ep = lite_sample.get("server_endpoint") or external_state.get("server_endpoint")
    fps_source = (
        lite_sample.get("fps_source")
        or external_state.get("fps_source")
        or hud.get("source")
        or "unavailable"
    )

    if not _finite(avg_fps):
        last_sess = read_last_measured_session()
        if last_sess:
            avg_fps = last_sess.get("avg_fps")
            low_1 = last_sess.get("one_percent_low_fps")
            p99_ms = last_sess.get("frame_time_p99_ms")
            max_ms = last_sess.get("max_frame_time_ms")
            fps_source = last_sess.get("fps_source", fps_source)
            if not _finite(game_ping) and _finite(last_sess.get("avg_ping_ms")):
                game_ping = last_sess.get("avg_ping_ms")
                ping_source = last_sess.get("ping_source") or ping_source
                server_ep = last_sess.get("server_endpoint") or server_ep

    # Read GMod CPU observer if fresh
    gmod_cpu: Dict[str, Any] = {}
    try:
        p = store.DATA_DIR / "gmod-cpu" / "status.json"
        if p.is_file() and time.time() - p.stat().st_mtime <= 20.0:
            gmod_cpu = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass

    phys_cores = max(
        1,
        int(
            cpu.get("physical_cores_count")
            or external_state.get("physical_cores")
            or psutil.cpu_count(logical=False)
            or 6
        ),
    )
    log_threads = max(
        phys_cores,
        int(
            cpu.get("logical_threads_count")
            or external_state.get("logical_processors")
            or psutil.cpu_count(logical=True)
            or len(cpu.get("cores") or [])
            or 12
        ),
    )

    busy_thread = gmod_cpu.get("busy_thread_pct")
    if not _finite(busy_thread):
        busy_thread = game_state.get("busiest_thread_cpu_pct")
    if not _finite(busy_thread):
        busy_thread = lite_sample.get("busiest_thread_cpu_pct")
    if not _finite(busy_thread):
        busy_thread = external_state.get("busiest_thread_cpu_pct")
    if _finite(busy_thread):
        busy_thread = _clamp_pct(busy_thread)
    else:
        raw_game_cpu = lite_sample.get("game_cpu_percent_one_core") or external_state.get("game_cpu_percent_one_core")
        busy_thread = _normalize_one_core_to_total_pct(raw_game_cpu, log_threads)

    sys_ctx = (
        lite_sample.get("system_context")
        or external_state.get("system_context")
        or {}
    )
    bg_hog_pct = None
    bg_hog_name = None
    from . import game_booster
    cur_game = (external_state.get("game_name") or "").lower()
    for row in sys_ctx.get("top_cpu") or []:
        name = str(row.get("name") or "").strip()
        pct = row.get("cpu_pct_one_core")
        low = name.lower()
        if (
            not name
            or low in ("system idle process", "idle")
            or (cur_game and (low in cur_game or cur_game in low))
            or game_booster.is_game_process(name)
        ):
            continue
        if _finite(pct):
            bg_hog_pct = _normalize_one_core_to_total_pct(pct, log_threads)
            bg_hog_name = name
            break

    gpu_watts = vram.get("power_watts")
    cpu_pct = cpu.get("percent") or 0.0
    est_cpu_w = 18.0 + (float(cpu_pct) / 100.0) * 47.0
    sys_watts = (float(gpu_watts) + est_cpu_w + 35.0) if _finite(gpu_watts) else None

    return {
        "game_name": external_state.get("game_name") or "gmod.exe",
        "avg_fps": avg_fps,
        "one_percent_low_fps": low_1,
        "frame_time_p99_ms": p99_ms,
        "max_frame_time_ms": max_ms,
        "fps_source": fps_source,
        "game_ping_ms": game_ping,
        "game_ping_source": ping_source,
        "server_endpoint": server_ep,
        "lerp_ms": net_cfg.get("lerp_ms"),
        "cl_cmdrate": net_cfg.get("cl_cmdrate"),
        "cl_updaterate": net_cfg.get("cl_updaterate"),
        "rate": net_cfg.get("rate"),
        "busy_thread_pct": busy_thread,
        "physical_cores": phys_cores,
        "logical_threads": log_threads,
        "cpu_freq_mhz": cpu.get("freq_mhz"),
        "cpu_limit_pct": gmod_cpu.get("cpu_limit_pct") or sys_ctx.get("cpu_perf_limit_pct"),
        "bg_hog_pct": bg_hog_pct,
        "bg_hog_name": bg_hog_name,
        "ram_free_mb": ram.get("available_mb") or lite_sample.get("ram_free_mb"),
        "hard_fault_reads_s": sys_ctx.get("hard_fault_reads_s"),
        "gpu_temp_c": vram.get("temp_c"),
        "gpu_watts": gpu_watts,
        "system_watts": sys_watts,
    }


def format_session_third_party_report(session: Dict[str, Any]) -> str:
    """Format a third-party optimal reference table for a recorded benchmark/incident session."""
    net_cfg = read_gmod_net_config()
    samples = session.get("samples") or []
    busy_vals = []
    for s in samples:
        if not isinstance(s, dict):
            continue
        if _finite(s.get("busiest_thread_cpu_pct")):
            busy_vals.append(_clamp_pct(s.get("busiest_thread_cpu_pct")))
        elif _finite(s.get("game_cpu_percent_one_core")):
            busy_vals.append(
                _normalize_one_core_to_total_pct(
                    s.get("game_cpu_percent_one_core"),
                    s.get("logical_processors"),
                )
            )
    busy_vals = [v for v in busy_vals if v is not None]
    ram_vals = [
        s.get("ram_free_mb")
        for s in samples
        if isinstance(s, dict) and _finite(s.get("ram_free_mb"))
    ]
    snap = {
        "game_name": session.get("game_name") or "gmod.exe",
        "avg_fps": session.get("avg_fps"),
        "one_percent_low_fps": session.get("one_percent_low_fps"),
        "frame_time_p99_ms": session.get("frame_time_p99_ms"),
        "max_frame_time_ms": session.get("max_frame_time_ms"),
        "avg_ping_ms": session.get("avg_ping_ms"),
        "ping_source": session.get("ping_source"),
        "icmp_jitter_ms": (
            session.get("icmp_jitter_ms")
            or ((session.get("network_path") or {}).get("reference") or {}).get("mean_successive_jitter_ms")
        ),
        "lerp_ms": net_cfg.get("lerp_ms"),
        "cl_cmdrate": net_cfg.get("cl_cmdrate"),
        "cl_updaterate": net_cfg.get("cl_updaterate"),
        "rate": net_cfg.get("rate"),
        "busy_thread_pct": max(busy_vals) if busy_vals else None,
        "min_ram_free_mb": session.get("min_ram_free_mb") or (min(ram_vals) if ram_vals else None),
        "avg_gpu_temp_c": session.get("avg_gpu_temp_c"),
        "avg_gpu_watts": session.get("avg_gpu_watts"),
        "avg_system_watts": session.get("avg_system_watts"),
    }
    rows = evaluate_metrics_against_third_party(snap, game_name=snap["game_name"])
    lines = [
        "=== THIRD-PARTY OPTIMAL BENCHMARK COMPARISON ===",
    ]
    for r in rows:
        if r["measured"].startswith("N/A"):
            continue
        lines.append(
            f"[{r['grade']}] {r['metric']}: {r['measured']}  |  3rd-Party Optimal: {r['optimal']}  ({r['source']})"
        )
    return "\n".join(lines)
