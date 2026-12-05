"""Command Core Automation & Headless Command Interface for PC Optimizer.

Enables autonomous agents, headless workers, and Command Core members to:
- Inspect hardware telemetry (VRAM, RAM, Pagefile, CPU, I/O) via structured JSON
- Trigger pre-game memory clearance before launching heavy tasks or games
- Prioritize processes in Real Physical RAM (Memory Priority 5 + High CPU)
- Reassign background hogs to Paging File / Swap (Memory Priority 2 + EmptyWorkingSet)
- Configure autostart and persistent background paging rules programmatically
"""

import argparse
import json
import logging
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

import psutil

from . import __version__, autostart, benchmark, diagnostics, display_manager, game_booster, game_orientation, game_presets, hardware, logging_config, low_level, power, store, telemetry

log = logging.getLogger(__name__)


class CrewEngine:
    """Headless driver for Command Core programmatic control."""

    def __init__(self):
        self.settings = store.load_settings()
        self.booster = game_booster.GameBooster()
        self.power_mgr = power.PowerManager()
        self.diagnostics = diagnostics.SystemDiagnostics()
        self.bench = benchmark.BenchmarkEngine(booster=self.booster)
        self.game_presets = game_presets.GameOptimizerPresets()
        self.display_router = display_manager.SideDisplayRouter(
            booster=self.booster,
            preference=self.settings.get("side_display_preference", "auto"),
            enabled=self.settings.get("side_display_routing", True),
            only_when_gaming=self.settings.get("side_display_only_when_gaming", True),
        )
        self.orientation_mgr = game_orientation.GameOrientationManager()
        self.orientation_sentinel = game_orientation.AutoOrientationSentinel(self.orientation_mgr)

    def status(self) -> Dict[str, Any]:
        """Return full machine telemetry and gaming readiness status in JSON format."""
        collector = telemetry.TelemetryCollector()
        metrics = collector._sample_all()

        active_games = []
        for p in psutil.process_iter(["pid", "name", "exe"]):
            try:
                name = p.info["name"] or ""
                exe = p.info.get("exe") or ""
                if game_booster.is_game_process(name, exe):
                    if name.lower() in game_booster.GMOD_IMAGES:
                        try:
                            cmdline = p.cmdline()
                        except Exception:
                            cmdline = ()
                        if game_booster.is_game_browser_helper(name, cmdline):
                            continue
                    active_games.append({"pid": p.info["pid"], "name": name})
            except Exception:
                continue

        if self.booster.last_enforcement.get("status") == "inactive" and store.GAME_STATE_FILE.is_file():
            self.booster.external_controller = True

        ram = metrics.get("ram", {})
        vram = metrics.get("vram", {})
        cpu = metrics.get("cpu", {})
        avail_gb = round(ram.get("available_mb", 0) / 1024, 2)
        vram_pct = vram.get("percent", 0.0)
        cpu_pct = cpu.get("percent", 0.0)

        summary = (
            f"PC Optimizer Status: {avail_gb} GB Physical RAM Available | "
            f"VRAM: {vram_pct}% ({vram.get('used_mb', 0)} MB used) | "
            f"CPU: {cpu_pct}% | Games Active: {len(active_games)}"
        )

        return {
            "app": "PC Optimizer",
            "version": __version__,
            "platform": sys.platform,
            "summary": summary,
            "autostart_enabled": autostart.is_autostart_enabled(),
            "aggressive_paging_enabled": self.settings.get("aggressive_paging", True),
            "launcher_pre_flush_enabled": self.settings.get("launcher_pre_flush", True),
            "target_free_ram_gb": self.settings.get("target_free_ram_gb", 6.5),
            "active_games": active_games,
            "turbo_mode_active": len(active_games) > 0,
            "priority_enforcement": self.booster.get_enforcement_status(),
            "diagnostic_log": str(store.DATA_DIR / "logs" / "optimizer.log"),
            "telemetry": metrics,
        }

    def pre_game_flush(self) -> Dict[str, Any]:
        """Execute an immediate pre-game memory clearance.
        
        Demotes all background apps to Memory Priority 2 and flushes their
        working sets to pagefile.sys so RAM is 100% ready for game launch.
        """
        count, freed = self.booster.flush_non_game_processes_to_pagefile(min_rss_mb=0.5)
        vm = psutil.virtual_memory()
        freed_mb = round(freed / (1024 * 1024))
        avail_mb = round(vm.available / (1024 * 1024))
        avail_gb = round(vm.available / (1024**3), 2)

        return {
            "action": "pre_game_flush",
            "status": "success",
            "processes_flushed": count,
            "freed_mb": freed_mb,
            "available_ram_mb": avail_mb,
            "available_ram_gb": avail_gb,
            "summary": f"Pre-game flush complete: {count} processes flushed to paging file (+{freed_mb:,} MB freed, {avail_gb} GB available for games)",
        }

    def flush_non_game(self) -> Dict[str, Any]:
        """Flush ALL non-game processes out of Real RAM into the Paging File."""
        return self.pre_game_flush()

    def prioritize(self, target: str) -> Dict[str, Any]:
        """Grant Real RAM priority (5) and High CPU to a target PID or Process Name."""
        results = []
        if target.isdigit():
            pids = [int(target)]
        else:
            pids = [
                p.info["pid"]
                for p in psutil.process_iter(["pid", "name"])
                if (p.info["name"] or "").lower() == target.lower()
            ]

        if not pids:
            return {"action": "prioritize", "status": "error", "message": f"Process not found: {target}"}

        for pid in pids:
            res = low_level.prioritize_in_real_ram(pid)
            results.append(res)

        return {
            "action": "prioritize",
            "target": target,
            "status": "success",
            "results": results,
            "summary": f"Prioritized {len(results)} process(es) matching '{target}' in Real RAM with High CPU",
        }

    def demote(self, target: str) -> Dict[str, Any]:
        """Reassign target process to Paging File (Memory Priority 2, Flush Working Set, BelowNormal CPU)."""
        results = []
        if target.isdigit():
            pids = [int(target)]
        else:
            pids = [
                p.info["pid"]
                for p in psutil.process_iter(["pid", "name"])
                if (p.info["name"] or "").lower() == target.lower()
            ]

        if not pids:
            return {"action": "demote", "status": "error", "message": f"Process not found: {target}"}

        for pid in pids:
            res = low_level.reassign_to_paging_file(pid)
            results.append(res)

        return {
            "action": "demote",
            "target": target,
            "status": "success",
            "results": results,
            "summary": f"Reassigned {len(results)} process(es) matching '{target}' to Paging File",
        }

    def pin(self, target_name: str, unpin: bool = False) -> Dict[str, Any]:
        """Add or remove an application from the permanent pinned paging list."""
        name_lower = target_name.lower().strip()
        pinned = set(self.settings.get("pinned_paging_names", []))
        if unpin:
            pinned.discard(name_lower)
            msg = f"Removed '{name_lower}' from pinned paging list."
        else:
            pinned.add(name_lower)
            msg = f"Pinned '{name_lower}' to always use Paging File."

        self.settings["pinned_paging_names"] = sorted(list(pinned))
        store.save_settings(self.settings)

        return {
            "action": "unpin" if unpin else "pin",
            "target": name_lower,
            "status": "success",
            "summary": msg,
            "pinned_count": len(pinned),
        }

    def autostart(self, mode: str) -> Dict[str, Any]:
        """Query or update autostart status."""
        if mode == "enable":
            success = autostart.enable_autostart()
            return {"action": "autostart", "status": "enabled", "success": success}
        elif mode == "disable":
            success = autostart.disable_autostart()
            return {"action": "autostart", "status": "disabled", "success": success}
        else:
            return {"action": "autostart", "enabled": autostart.is_autostart_enabled()}

    def launcher_pre_flush(self, mode: str) -> Dict[str, Any]:
        """Query or update launcher interaction pre-flush setting."""
        if mode == "on":
            self.booster.set_launcher_pre_flush(True)
            return {"action": "launcher_pre_flush", "status": "enabled", "success": True}
        elif mode == "off":
            self.booster.set_launcher_pre_flush(False)
            return {"action": "launcher_pre_flush", "status": "disabled", "success": True}
        else:
            return {"action": "launcher_pre_flush", "enabled": self.booster.launcher_pre_flush}

    def power_status(self) -> Dict[str, Any]:
        """Query real-time GPU/CPU/system wattage and PSU safety margins."""
        return self.power_mgr.get_power_telemetry()

    def set_psu(self, watts: int) -> Dict[str, Any]:
        """Configure PSU wattage capacity and calculate safe power targets."""
        budget = self.power_mgr.set_psu_wattage(watts)
        return {
            "action": "set_psu",
            "status": "success",
            "budget": budget,
            "summary": f"PSU configured to {watts}W. Safe system ceiling: {budget['safe_system_ceiling']}W (GPU target: {budget['gpu_recommended_limit']}W).",
        }

    def apply_power_cap(self, gpu_watts: Optional[int] = None) -> Dict[str, Any]:
        """Apply hardware GPU power caps to protect low-wattage PSU."""
        success, message = self.power_mgr.apply_safe_caps(gpu_watts)
        return {
            "action": "apply_power_cap",
            "success": success,
            "message": message,
            "telemetry": self.power_mgr.get_power_telemetry(),
        }

    def check_uefi(self) -> Dict[str, Any]:
        """Diagnose system readiness for competitive anti-cheat engines (Secure Boot / TPM)."""
        return self.diagnostics.check_anti_cheat_and_uefi()

    def diagnose_loading(self, target_pid: Optional[int] = None) -> Dict[str, Any]:
        """Diagnose asset loading bottlenecks for heavy extraction games."""
        return self.diagnostics.diagnose_map_loading_bottlenecks(target_pid)

    def accelerate_loading(self, target_pid: Optional[int] = None) -> Dict[str, Any]:
        """Accelerate loading pipeline by freeing >= 6GB RAM and tuning core affinity."""
        return self.diagnostics.accelerate_loading_pipeline(target_pid)

    def hardware_specs(self) -> Dict[str, Any]:
        """Return complete offline hardware specifications (CPU, RAM sticks, SSDs, GPU, Motherboard)."""
        return hardware.get_full_hardware_report()

    def hardware_temps(self) -> List[Dict[str, Any]]:
        """Return all hardware temperature sensors with safety thresholds."""
        return hardware.get_all_temperatures()

    def game_guide(self, profile_id: Optional[str] = None) -> Any:
        """Inspect in-game graphics settings & loading checklists for heavy games."""
        if profile_id:
            return self.game_presets.get_profile(profile_id)
        return self.game_presets.get_all_profiles()

    def apply_game_profile(self, profile_id: str, target_pid: Optional[int] = None) -> Dict[str, Any]:
        """Apply 1-click low-level system tuning (GPU power cap, RAM clearance, P-cores) for a profile."""
        return self.game_presets.apply_system_tuning_for_profile(profile_id, target_pid=target_pid)

    def apply_profile(self, profile_id: str, target_pid: Optional[int] = None) -> Dict[str, Any]:
        """Alias for apply_game_profile."""
        return self.apply_game_profile(profile_id, target_pid=target_pid)

    # --- Benchmarking API ---

    def benchmark_status(self) -> Dict[str, Any]:
        """Query active benchmark recording status and overhead disclosure."""
        return self.bench.get_status()

    def benchmark_start(self, session_name: Optional[str] = None, target_pid: Optional[int] = None, benchmark_context: str = "", elevated: bool = False) -> Dict[str, Any]:
        """Start a new gaming performance & hardware power benchmark recording."""
        return self.bench.start_benchmark(session_name, target_pid, benchmark_context, elevated=elevated)

    def benchmark_run(self, duration_seconds: float = 30.0, repeats: int = 3,
                      session_name: Optional[str] = None, target_pid: Optional[int] = None,
                      benchmark_context: str = "", elevated: bool = False) -> Dict[str, Any]:
        """Capture complete controlled runs without losing state between CLI calls."""
        return self.bench.run_benchmark(duration_seconds, repeats, session_name, target_pid, benchmark_context, elevated=elevated)

    def benchmark_stop(self) -> Dict[str, Any]:
        """Stop current benchmark and return aggregated stats."""
        summary = self.bench.stop_benchmark()
        if summary:
            return {"action": "benchmark_stop", "status": "completed", "summary": summary}
        return {"action": "benchmark_stop", "status": "idle", "message": "No active benchmark recording to stop."}

    def benchmark_list(self, sort_by: str = "date", reverse: bool = True, game_filter: str = "") -> List[Dict[str, Any]]:
        """List past benchmark sessions sorted and filtered."""
        return self.bench.list_sessions(sort_by=sort_by, reverse=reverse, game_filter=game_filter)

    def benchmark_export(self, session_id: str, dest_path: str, fmt: str = "json") -> Dict[str, Any]:
        """Export session data to JSON or CSV."""
        if fmt.lower() == "csv":
            ok = self.bench.export_csv(session_id, dest_path)
        else:
            ok = self.bench.export_json(session_id, dest_path)
        return {"action": "benchmark_export", "session_id": session_id, "success": ok, "file_path": dest_path}

    def benchmark_diagnose(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        """Run automated RCA diagnostics on a benchmark session."""
        if not session_id:
            sessions = self.bench.list_sessions(sort_by="date", reverse=True)
            if sessions:
                session_id = sessions[0]["session_id"]
        if session_id:
            sess = self.bench.get_session_details(session_id)
            if sess:
                return {
                    "action": "benchmark_diagnose",
                    "session_id": session_id,
                    "diagnostics": sess.get("diagnostics", {}),
                    "summary": sess.get("summary", {}),
                }
        return {"action": "benchmark_diagnose", "error": "No benchmark session found to diagnose."}

    def fix_turbo(self) -> Dict[str, Any]:
        """Restore Intel Turbo Boost by setting Maximum Processor State to 100%."""
        ok, msg = game_presets.restore_cpu_turbo_boost()
        return {"action": "fix_turbo", "success": ok, "message": msg}

    def fix_cs2(self) -> Dict[str, Any]:
        """Apply competitive high-FPS optimizations to CS2 video config."""
        ok, msg, changes = game_presets.optimize_cs2_video_config()
        return {"action": "fix_cs2", "success": ok, "message": msg, "changes": changes}

    # --- Side Display Routing API ---

    def side_display_status(self) -> Dict[str, Any]:
        """Query multi-monitor topology and side display window routing status."""
        return self.display_router.get_status()

    def side_display_set_routing(self, mode: str) -> Dict[str, Any]:
        """Enable or disable automatic routing of new apps to side display."""
        if mode == "on":
            self.display_router.set_enabled(True)
            self.settings["side_display_routing"] = True
            store.save_settings(self.settings)
            return {"action": "side_display_routing", "status": "enabled", "success": True}
        elif mode == "off":
            self.display_router.set_enabled(False)
            self.settings["side_display_routing"] = False
            store.save_settings(self.settings)
            return {"action": "side_display_routing", "status": "disabled", "success": True}
        else:
            return {"action": "side_display_routing", "enabled": self.display_router.enabled}

    def side_display_set_pref(self, preference: str) -> Dict[str, Any]:
        """Configure preferred side display: 'auto', 'right', or 'left'."""
        self.display_router.set_preference(preference)
        self.settings["side_display_preference"] = preference
        store.save_settings(self.settings)
        side = display_manager.get_preferred_side_display(preference)
        return {
            "action": "side_display_set_pref",
            "preference": preference,
            "resolved_monitor": side.to_dict() if side else None,
            "success": True,
        }

    def side_display_move_window(self, target: str) -> Dict[str, Any]:
        """Move an active application window to the preferred side display by PID or window title."""
        windows = display_manager.get_desktop_windows()
        target_w = None
        for w in windows:
            if target.isdigit() and w["pid"] == int(target):
                target_w = w
                break
            elif target.lower() in w["title"].lower() or target.lower() in w["process"].lower():
                target_w = w
                break

        if not target_w:
            return {"status": "error", "message": f"Window matching '{target}' not found on desktop."}

        ok, msg = display_manager.move_hwnd_to_side_display(target_w["hwnd"], preference=self.display_router.preference)
        return {
            "status": "success" if ok else "error",
            "window": target_w,
            "message": msg,
        }

    def side_display_sweep_all(self) -> Dict[str, Any]:
        """Move all non-game application windows currently on the main gaming display to the side display."""
        primary = display_manager.get_primary_monitor()
        windows = display_manager.get_desktop_windows()
        moved = []
        for w in windows:
            proc = w["process"]
            if proc in display_manager.PROTECTED_WINDOW_PROCESSES or game_booster.is_game_process(proc, ""):
                continue
            left, top, right, bottom = w["rect"]
            is_on_primary = (
                right > primary.work_left + 100
                and left < primary.work_right - 100
                and bottom > primary.work_top + 100
                and top < primary.work_bottom - 100
            )
            if is_on_primary:
                ok, msg = display_manager.move_hwnd_to_side_display(w["hwnd"], preference=self.display_router.preference)
                if ok:
                    moved.append({"title": w["title"], "pid": w["pid"], "process": proc})
        return {
            "status": "success",
            "moved_windows_count": len(moved),
            "moved_windows": moved,
        }

    # --- Game Resolution & Orientation API ---

    def game_resolution_status(self) -> List[Dict[str, Any]]:
        """Query resolutions and orientations for GMod, CS2, VRChat, and Halo."""
        return self.orientation_mgr.get_all_game_resolutions()

    def set_game_resolution(self, game: str, orientation: str, width: Optional[int] = None, height: Optional[int] = None) -> Dict[str, Any]:
        """Configure resolution for a game (gmod, cs2, vrchat, halo, or process name)."""
        game = game.lower()
        if game in ("gmod", "garrysmod"):
            ok, msg = self.orientation_mgr.set_gmod_resolution(orientation, width, height)
        elif game in ("cs2", "counterstrike"):
            ok, msg = self.orientation_mgr.set_cs2_resolution(orientation, width, height)
        elif game in ("vrchat", "vrc"):
            ok, msg = self.orientation_mgr.set_vrchat_resolution(orientation, width, height)
        elif game in ("halo", "mcc", "infinite"):
            ok, msg = self.orientation_mgr.set_halo_resolution(orientation, width, height)
        else:
            ok, msg = self.orientation_mgr.set_generic_game_resolution(game, orientation, width, height)
        return {"action": "set_game_resolution", "game": game, "orientation": orientation, "success": ok, "message": msg}

    def set_auto_game_resolution(self, mode: str) -> Dict[str, Any]:
        """Enable or disable the automatic background resolution adaptation sentinel."""
        if mode == "on":
            self.orientation_sentinel.set_enabled(True)
            self.settings["auto_adapt_game_resolution"] = True
            store.save_settings(self.settings)
            return {"action": "auto_game_resolution", "status": "enabled", "success": True}
        elif mode == "off":
            self.orientation_sentinel.set_enabled(False)
            self.settings["auto_adapt_game_resolution"] = False
            store.save_settings(self.settings)
            return {"action": "auto_game_resolution", "status": "disabled", "success": True}
        return {"action": "auto_game_resolution", "enabled": self.orientation_sentinel.enabled}

    def game_resolution_swap(self) -> Dict[str, Any]:
        """Toggle resolution between portrait and landscape for the active running game."""
        ok, msg = self.orientation_mgr.swap_active_game_resolution()
        return {"action": "game_resolution_swap", "success": ok, "message": msg}


def main() -> None:
    logging_config.configure_logging()
    parser = argparse.ArgumentParser(description="Command Core Engine for PC Optimizer")
    sub = parser.add_subparsers(dest="crew_cmd", help="Crew action to execute")

    sub.add_parser("status", help="Query real-time hardware telemetry and gaming readiness")
    sub.add_parser("monitor-status", help="Read monitor models, supported refresh modes and VRR uncertainty")
    sub.add_parser("pre-game-flush", help="Flush background memory to paging file before game launch")
    sub.add_parser("flush-non-game", help="Flush all non-game processes to paging file immediately")

    p_p = sub.add_parser("prioritize", help="Prioritize a process in Real RAM")
    p_p.add_argument("target", help="PID or Process Name (e.g. 1234 or RustClient.exe)")

    d_p = sub.add_parser("demote", help="Demote a process to Paging File")
    d_p.add_argument("target", help="PID or Process Name (e.g. 1234 or chrome.exe)")

    pin_p = sub.add_parser("pin", help="Pin process to always use Paging File")
    pin_p.add_argument("name", help="Process Name (e.g. ollama.exe)")
    pin_p.add_argument("--unpin", action="store_true", help="Remove from pin list")

    a_p = sub.add_parser("autostart", help="Configure launch on system startup")
    a_p.add_argument("action", choices=["status", "enable", "disable"], help="Autostart action")

    l_p = sub.add_parser("launcher-pre-flush", help="Configure Steam/Riot launcher pre-flush")
    l_p.add_argument("action", choices=["status", "on", "off"], help="Launcher pre-flush action")

    # Power management
    sub.add_parser("power-status", help="Get GPU/CPU/system wattage telemetry")
    set_psu_p = sub.add_parser("set-psu", help="Set PSU capacity and calculate safe ceiling")
    set_psu_p.add_argument("watts", type=int, help="PSU wattage rating (e.g. 300)")
    cap_p = sub.add_parser("apply-cap", help="Apply GPU power cap")
    cap_p.add_argument("--watts", type=int, default=None, help="Target GPU wattage cap")

    # Hardware & Temperatures (100% Offline)
    sub.add_parser("hardware", help="Get complete offline hardware specifications (CPU, RAM sticks, SSDs, GPU, Board)")
    sub.add_parser("hardware-specs", help="Alias for hardware")
    sub.add_parser("hw", help="Alias for hardware")
    sub.add_parser("temps", help="Get real-time temperatures for GPU, CPU, and storage sensors")
    sub.add_parser("hardware-temps", help="Alias for temps")

    # Game Guides & Optimization Profiles
    gg_p = sub.add_parser("game-guide", help="Inspect in-game graphics settings & loading checklists for heavy games")
    gg_p.add_argument("--profile", default=None, help="Profile ID (e.g. extraction_tactical)")
    ap_p = sub.add_parser("apply-profile", help="Apply 1-click low-level system tuning for a profile")
    ap_p.add_argument("profile_id", help="Profile ID (e.g. extraction_tactical)")
    ap_p.add_argument("--pid", type=int, default=None, help="Target game process PID")

    # Diagnostics
    sub.add_parser("diag-uefi", help="Diagnose UEFI Secure Boot, TPM, and anti-cheat readiness")
    sub.add_parser("check-uefi", help="Alias for diag-uefi")
    diag_load_p = sub.add_parser("diag-loading", help="Diagnose map loading bottlenecks")
    diag_load_p.add_argument("--pid", type=int, default=None, help="Target game process PID")
    accel_p = sub.add_parser("accelerate-loading", help="Flush background memory and optimize CPU affinity")
    accel_p.add_argument("--pid", type=int, default=None, help="Target game process PID")

    # Benchmarks
    sub.add_parser("bench-status", help="Get current benchmark recording status and overhead disclosure")
    b_start = sub.add_parser("bench-start", help="Start recording a gaming performance benchmark")
    b_start.add_argument("--name", default=None, help="Optional session name")
    b_start.add_argument("--pid", type=int, default=None, help="Target game process PID")
    b_start.add_argument("--context", default="", help="Scene, settings, and map notes for reproducible comparison")
    b_start.add_argument("--elevated", action="store_true", help="Use the labeled elevated PresentMon worker")
    sub.add_parser("bench-stop", help="Stop benchmark and return aggregated stats")
    b_run = sub.add_parser("bench-run", help="Record complete controlled runs in one process (recommended)")
    b_run.add_argument("--seconds", type=float, default=30.0, help="Seconds per run; minimum 30")
    b_run.add_argument("--repeats", type=int, default=3, help="Matching runs; use 3 for comparisons")
    b_run.add_argument("--name", default=None, help="Optional session name")
    b_run.add_argument("--pid", type=int, default=None, help="Target game process PID")
    b_run.add_argument("--context", required=True, help="Map, scene, settings and focus/streaming state")
    b_run.add_argument("--elevated", action="store_true", help="Use the labeled elevated PresentMon worker")
    b_list = sub.add_parser("bench-list", help="List benchmark sessions")
    b_list.add_argument("--sort", default="date", choices=["date", "game", "avg_fps", "system_watts", "duration", "ping"], help="Sort field")
    b_list.add_argument("--asc", action="store_true", help="Sort in ascending order (default: descending)")
    b_list.add_argument("--filter", default="", help="Filter by game name")
    b_exp = sub.add_parser("bench-export", help="Export session data to JSON or CSV")
    b_exp.add_argument("session_id", help="Session ID to export")
    b_exp.add_argument("dest", help="Destination file path")
    b_exp.add_argument("--format", choices=["json", "csv"], default="json", help="Export format")
    b_diag = sub.add_parser("bench-diag", help="Run automated RCA diagnostics on benchmark session")
    b_diag.add_argument("--session-id", default=None, help="Benchmark session ID (defaults to latest)")
    sub.add_parser("fix-turbo", help="Restore the configured CPU boost policy")
    sub.add_parser("fix-cs2", help="Apply competitive high-FPS optimizations to CS2 video config")

    # Side Display & Monitor Protection
    sub.add_parser("side-display-status", help="Get multi-monitor topology and side display routing status")
    sd_r = sub.add_parser("side-display-route", help="Enable or disable auto-routing of new apps to side display")
    sd_r.add_argument("action", choices=["status", "on", "off"], help="Routing action")
    sd_p = sub.add_parser("side-display-pref", help="Set preferred side display monitor")
    sd_p.add_argument("preference", choices=["auto", "right", "left"], help="Preferred side display")
    sd_m = sub.add_parser("side-display-move", help="Move a window to side display by PID or window title")
    sd_m.add_argument("target", help="PID or Title substring")
    sub.add_parser("side-display-sweep", help="Move all non-game windows currently on main display to side display")

    # Game Resolution & Orientation Adaptation (Landscape <-> Portrait)
    sub.add_parser("res-status", help="Query resolution and orientation status for GMod, CS2, VRChat, and Halo")
    res_set_p = sub.add_parser("res-set", help="Configure game resolution to portrait or landscape")
    res_set_p.add_argument("game", choices=["gmod", "cs2", "vrchat", "halo", "generic"], help="Target game")
    res_set_p.add_argument("orientation", choices=["portrait", "landscape"], help="Target orientation")
    res_set_p.add_argument("--width", type=int, default=None, help="Custom width")
    res_set_p.add_argument("--height", type=int, default=None, help="Custom height")
    res_auto_p = sub.add_parser("res-auto", help="Configure auto-adaptation sentinel for games")
    res_auto_p.add_argument("action", choices=["status", "on", "off"], help="Action: on, off, or status")
    sub.add_parser("res-swap", help="Toggle active game resolution between portrait and landscape")

    args = parser.parse_args()
    if args.crew_cmd == "monitor-status":
        from .monitor_info import collect_monitors
        print(json.dumps(collect_monitors(), indent=2))
        return
    engine = CrewEngine()

    if args.crew_cmd == "status" or not args.crew_cmd:
        print(json.dumps(engine.status(), indent=2))
    elif args.crew_cmd in ("pre-game-flush", "flush-non-game"):
        print(json.dumps(engine.flush_non_game(), indent=2))
    elif args.crew_cmd == "prioritize":
        print(json.dumps(engine.prioritize(args.target), indent=2))
    elif args.crew_cmd == "demote":
        print(json.dumps(engine.demote(args.target), indent=2))
    elif args.crew_cmd == "pin":
        print(json.dumps(engine.pin(args.name, unpin=args.unpin), indent=2))
    elif args.crew_cmd == "autostart":
        print(json.dumps(engine.autostart(args.action), indent=2))
    elif args.crew_cmd == "launcher-pre-flush":
        print(json.dumps(engine.launcher_pre_flush(args.action), indent=2))
    elif args.crew_cmd == "game-guide":
        print(json.dumps(engine.game_guide(args.profile), indent=2))
    elif args.crew_cmd == "apply-profile":
        print(json.dumps(engine.apply_game_profile(args.profile_id, target_pid=args.pid), indent=2))
    elif args.crew_cmd in ("hardware", "hardware-specs", "hw"):
        print(json.dumps(engine.hardware_specs(), indent=2))
    elif args.crew_cmd in ("temps", "hardware-temps"):
        print(json.dumps(engine.hardware_temps(), indent=2))
    elif args.crew_cmd == "power-status":
        print(json.dumps(engine.power_status(), indent=2))
    elif args.crew_cmd == "set-psu":
        print(json.dumps(engine.set_psu(args.watts), indent=2))
    elif args.crew_cmd == "apply-cap":
        print(json.dumps(engine.apply_power_cap(args.watts), indent=2))
    elif args.crew_cmd in ("diag-uefi", "check-uefi"):
        print(json.dumps(engine.check_uefi(), indent=2))
    elif args.crew_cmd == "diag-loading":
        print(json.dumps(engine.diagnose_loading(args.pid), indent=2))
    elif args.crew_cmd == "accelerate-loading":
        print(json.dumps(engine.accelerate_loading(args.pid), indent=2))
    elif args.crew_cmd == "bench-status":
        print(json.dumps(engine.benchmark_status(), indent=2))
    elif args.crew_cmd == "bench-start":
        print(json.dumps(engine.benchmark_start(args.name, args.pid, args.context, elevated=args.elevated), indent=2))
    elif args.crew_cmd == "bench-stop":
        print(json.dumps(engine.benchmark_stop(), indent=2))
    elif args.crew_cmd == "bench-run":
        print(json.dumps(engine.benchmark_run(args.seconds, args.repeats, args.name, args.pid, args.context, elevated=args.elevated), indent=2))
    elif args.crew_cmd == "bench-list":
        print(json.dumps(engine.benchmark_list(sort_by=args.sort, reverse=not args.asc, game_filter=args.filter), indent=2))
    elif args.crew_cmd == "bench-export":
        print(json.dumps(engine.benchmark_export(args.session_id, args.dest, fmt=args.format), indent=2))
    elif args.crew_cmd == "bench-diag":
        print(json.dumps(engine.benchmark_diagnose(args.session_id), indent=2))
    elif args.crew_cmd == "fix-turbo":
        print(json.dumps(engine.fix_turbo(), indent=2))
    elif args.crew_cmd == "fix-cs2":
        print(json.dumps(engine.fix_cs2(), indent=2))
    elif args.crew_cmd == "side-display-status":
        print(json.dumps(engine.side_display_status(), indent=2))
    elif args.crew_cmd == "side-display-route":
        print(json.dumps(engine.side_display_set_routing(args.action), indent=2))
    elif args.crew_cmd == "side-display-pref":
        print(json.dumps(engine.side_display_set_pref(args.preference), indent=2))
    elif args.crew_cmd == "side-display-move":
        print(json.dumps(engine.side_display_move_window(args.target), indent=2))
    elif args.crew_cmd == "side-display-sweep":
        print(json.dumps(engine.side_display_sweep_all(), indent=2))
    elif args.crew_cmd == "res-status":
        print(json.dumps(engine.game_resolution_status(), indent=2))
    elif args.crew_cmd == "res-set":
        print(json.dumps(engine.set_game_resolution(args.game, args.orientation, args.width, args.height), indent=2))
    elif args.crew_cmd == "res-auto":
        print(json.dumps(engine.set_auto_game_resolution(args.action), indent=2))
    elif args.crew_cmd == "res-swap":
        print(json.dumps(engine.game_resolution_swap(), indent=2))


if __name__ == "__main__":
    main()
