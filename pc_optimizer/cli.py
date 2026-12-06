"""CLI & Automation Engine for PC Optimizer.

Provides headless execution with structured JSON output for autonomous agents,
cron tasks, and shell scripting.
"""

import argparse
import json
import os
import sys
from typing import Any, Dict

import psutil

from . import __version__, autostart, benchmark, diagnostics, display_manager, game_booster, game_orientation, game_presets, hardware, logging_config, low_level, power, store, telemetry


def cmd_status() -> Dict[str, Any]:
    """Return full machine telemetry and optimizer status in JSON format."""
    collector = telemetry.TelemetryCollector()
    metrics = collector._sample_all()

    # Find any active games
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

    from .perf_overlay import read_warning_state
    return {
        "app": "PC Optimizer",
        "version": __version__,
        "platform": sys.platform,
        "autostart_enabled": autostart.is_autostart_enabled(),
        "active_games": active_games,
        "turbo_mode_active": len(active_games) > 0,
        "perf_warning": read_warning_state(),
        "metrics": metrics,
    }


def cmd_trim_all() -> Dict[str, Any]:
    """Flush all background processes to the Paging File."""
    booster = game_booster.GameBooster()
    count, freed = booster.flush_all_background_to_pagefile()
    vm = psutil.virtual_memory()
    return {
        "status": "success",
        "processes_flushed": count,
        "freed_mb": round(freed / (1024 * 1024)),
        "available_ram_mb": round(vm.available / (1024 * 1024)),
        "available_ram_gb": round(vm.available / (1024**3), 2),
    }


def cmd_flush_non_game() -> Dict[str, Any]:
    """Flush all non-game processes to the Paging File."""
    booster = game_booster.GameBooster()
    count, freed = booster.flush_non_game_processes_to_pagefile(min_rss_mb=0.5)
    vm = psutil.virtual_memory()
    return {
        "status": "success",
        "action": "flush_non_game",
        "processes_flushed": count,
        "freed_mb": round(freed / (1024 * 1024)),
        "available_ram_mb": round(vm.available / (1024 * 1024)),
        "available_ram_gb": round(vm.available / (1024**3), 2),
    }


def cmd_prioritize(target: str) -> Dict[str, Any]:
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
        return {"status": "error", "message": f"Process not found: {target}"}

    for pid in pids:
        res = low_level.prioritize_in_real_ram(pid)
        results.append(res)

    return {"status": "success", "prioritized": results}


def cmd_demote(target: str) -> Dict[str, Any]:
    """Reassign process to Paging File (Memory Priority 2, Flush Working Set, BelowNormal CPU)."""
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
        return {"status": "error", "message": f"Process not found: {target}"}

    for pid in pids:
        res = low_level.reassign_to_paging_file(pid)
        results.append(res)

    return {"status": "success", "demoted_to_pagefile": results}


def main() -> None:
    logging_config.configure_logging()
    parser = argparse.ArgumentParser(description="PC Optimizer Headless CLI")
    subparsers = parser.add_subparsers(dest="subcommand", help="Action to execute")

    # status and persistent game-priority controller
    subparsers.add_parser("status", help="Get JSON system telemetry and gaming status")
    subparsers.add_parser("monitor", help="Run the persistent game-priority controller")
    tg_parser = subparsers.add_parser("terminal-guard", help="Console/terminal window guard: run, on, off, status, restore")
    tg_parser.add_argument("tg_action", nargs="?", default="run",
                           choices=["run", "on", "off", "status", "restore"],
                           help="run the guard, toggle it on/off, show status, or reopen hidden terminals")
    tw_parser = subparsers.add_parser("threat-scan", help="Scan for resource-hog and spyware/evasion processes (read-only)")
    tw_parser.add_argument("--seconds", type=float, default=5.0, help="sampling window (1-20s)")
    sl_parser = subparsers.add_parser("sound-log", help="Show logged Windows device/error-sound events")
    sl_parser.add_argument("--limit", type=int, default=30, help="how many recent events to show")
    subparsers.add_parser("sound-watch", help="Run the device/error-sound event logger")
    hl_parser = subparsers.add_parser("hang-log", help="Show logged application freeze and stutter events")
    hl_parser.add_argument("--limit", type=int, default=30, help="how many recent events to show")
    subparsers.add_parser("hang-watch", help="Run the application freeze/stutter watcher")
    ll_parser = subparsers.add_parser("latency-log", help="Show logged internet latency samples")
    ll_parser.add_argument("--limit", type=int, default=30, help="how many recent samples to show")
    subparsers.add_parser("latency-watch", help="Run the always-on internet latency monitor")
    subparsers.add_parser("latency-now", help="Run one latency burst and print the result")
    lc_parser = subparsers.add_parser("latency-config", help="View or adjust the latency monitor: toggle and thresholds")
    lc_parser.add_argument("--on", action="store_true", help="enable the monitor")
    lc_parser.add_argument("--off", action="store_true", help="disable the monitor")
    lc_parser.add_argument("--target", help="IP to probe (e.g. 1.1.1.1)")
    lc_parser.add_argument("--warn-ms", type=float, dest="warn_ms", help="adjustable warn threshold (ms)")
    lc_parser.add_argument("--bad-ms", type=float, dest="bad_ms", help="adjustable bad threshold (ms)")
    lc_parser.add_argument("--interval", type=float, dest="interval_s", help="seconds between bursts")
    lc_parser.add_argument("--samples", type=int, help="pings per burst")
    dt_parser = subparsers.add_parser("download-throttle", help="Throttle bulk downloads while gaming (never pauses)")
    dt_parser.add_argument("dt_action", nargs="?", default="status",
                           choices=["status", "on", "off", "apply", "restore", "rate"],
                           help="show status, toggle on/off, apply immediately, restore priorities, or set KB/s rate")
    dt_parser.add_argument("--kbps", type=int, default=None, help="positive throttle rate in KB/s (minimum 250, never pauses)")
    responsive = subparsers.add_parser("responsive-apps", help="Inspect or apply selected app responsiveness")
    responsive.add_argument("action", choices=("status", "apply"))

    # trim-all & flush-non-game
    subparsers.add_parser("trim-all", help="Flush all background apps out of RAM into Pagefile")
    subparsers.add_parser("flush-non-game", help="Flush all non-game apps out of RAM into Pagefile")

    # prioritize
    p_parser = subparsers.add_parser("prioritize", help="Prioritize a process in Real RAM and High CPU")
    p_parser.add_argument("target", help="PID or Process name (e.g. 1234 or RustClient.exe)")

    # demote
    d_parser = subparsers.add_parser("demote", help="Reassign a process to Paging File and BelowNormal CPU")
    d_parser.add_argument("target", help="PID or Process name (e.g. 1234 or chrome.exe)")

    # autostart
    a_parser = subparsers.add_parser("autostart", help="Configure autostart on system boot")
    a_parser.add_argument("action", choices=["status", "on", "off"], help="Action")

    # power
    pow_parser = subparsers.add_parser("power", help="Hardware power management and PSU safety")
    pow_sub = pow_parser.add_subparsers(dest="pow_action", help="Power action")
    pow_sub.add_parser("status", help="Get GPU/CPU/system wattage")
    pow_set = pow_sub.add_parser("set-psu", help="Set PSU wattage rating and safe ceiling")
    pow_set.add_argument("watts", type=int, help="PSU wattage")
    pow_cap = pow_sub.add_parser("apply-cap", help="Apply GPU power cap")
    pow_cap.add_argument("--watts", type=int, default=None, help="GPU wattage cap")

    # diag
    diag_parser = subparsers.add_parser("diag", help="Gaming diagnostics and hardware bottleneck checks")
    diag_sub = diag_parser.add_subparsers(dest="diag_action", help="Diagnostic action")
    diag_sub.add_parser("uefi", help="Diagnose UEFI Secure Boot / TPM anti-cheat readiness")
    d_reboot = diag_sub.add_parser("reboot-uefi", help="Reboot computer directly into UEFI BIOS Firmware Setup")
    d_reboot.add_argument("--delay", type=int, default=3, help="Seconds delay before reboot")
    d_load = diag_sub.add_parser("loading", help="Diagnose map loading bottlenecks")
    d_load.add_argument("--pid", type=int, default=None, help="Target game process PID")
    d_accel = diag_sub.add_parser("accelerate", help="Flush memory and tune core affinity for loading")
    d_accel.add_argument("--pid", type=int, default=None, help="Target game process PID")

    # bench
    bench_parser = subparsers.add_parser("bench", help="Gaming performance & hardware power benchmarks")
    bench_sub = bench_parser.add_subparsers(dest="bench_action", help="Benchmark action")
    bench_sub.add_parser("status", help="Get current benchmark status and overhead disclosure")
    b_st = bench_sub.add_parser("start", help="Start recording benchmark session")
    b_st.add_argument("--name", default=None, help="Session name")
    b_st.add_argument("--pid", type=int, default=None, help="Target game PID")
    b_st.add_argument("--context", required=True,
                      help="Representative scene, settings and gameplay notes (required for valid comparisons)")
    b_st.add_argument("--elevated", action="store_true",
                      help="Declare that this terminal is elevated for anti-cheat-protected frame capture")
    b_run = bench_sub.add_parser("run", help="Run and save a complete capture in one process")
    b_run.add_argument("--name", default=None, help="Session name")
    b_run.add_argument("--pid", type=int, default=None, help="Target game PID")
    b_run.add_argument("--duration", type=float, default=60.0, help="Minimum captured seconds per run")
    b_run.add_argument("--repeats", type=int, default=1, help="Number of matched scene runs")
    b_run.add_argument("--context", required=True,
                       help="Representative scene, settings and gameplay notes")
    b_run.add_argument("--elevated", action="store_true",
                       help="Declare that this terminal is elevated for protected frame capture")
    bench_sub.add_parser("stop", help="Stop recording benchmark session")
    b_ls = bench_sub.add_parser("list", help="List recorded benchmark sessions")
    b_ls.add_argument("--sort", default="date", choices=["date", "game", "avg_fps", "system_watts", "duration", "ping"], help="Sort field")
    b_ls.add_argument("--asc", action="store_true", help="Sort ascending")
    b_ls.add_argument("--filter", default="", help="Filter by game name")
    bench_sub.add_parser("clear", help="Clear all stored benchmark sessions")
    b_xp = bench_sub.add_parser("export", help="Export benchmark session")
    b_xp.add_argument("session_id", help="Session ID")
    b_xp.add_argument("dest", help="Destination file path (.json or .csv)")
    b_dg = bench_sub.add_parser("diag", help="Diagnose session hardware bottlenecks & root-cause analysis")
    b_dg.add_argument("--id", default=None, help="Benchmark session ID")
    bench_sub.add_parser("fix-turbo", help="Restore Intel Turbo Boost (Set Maximum Processor State to 100%)")
    bench_sub.add_parser("fix-cs2", help="Apply competitive high-FPS optimizations to CS2 video config")

    # hardware & temps (100% offline)
    subparsers.add_parser("hardware", help="Get complete offline hardware specifications (CPU, RAM sticks, SSDs, GPU, Board)")
    subparsers.add_parser("hw", help="Alias for hardware")
    subparsers.add_parser("temps", help="Get real-time temperatures for GPU, CPU, and storage sensors")

    # game settings & profile guide
    gg_p = subparsers.add_parser("game-guide", help="Inspect in-game graphics settings & loading checklists for heavy games")
    gg_p.add_argument("profile", nargs="?", default=None, help="Optional Profile ID (e.g. extraction_tactical, competitive_tactical, large_scale_br, open_world_survival, unreal_engine_extraction)")
    gg_p.add_argument("--profile", dest="profile_flag", default=None, help="Profile ID flag")

    ap_p = subparsers.add_parser("apply-profile", help="Apply 1-click low-level system tuning (GPU power cap, RAM clearance, P-cores) for a profile")
    ap_p.add_argument("profile_id", help="Profile ID (e.g. extraction_tactical)")
    ap_p.add_argument("--pid", type=int, default=None, help="Target game process PID")

    # side-display
    sd_p = subparsers.add_parser("side-display", help="Side display window placement & gaming monitor protection")
    sd_sub = sd_p.add_subparsers(dest="sd_action", help="Side display action")
    sd_sub.add_parser("status", help="Query multi-monitor topology and routing sentinel status")
    sd_sub.add_parser("sweep", help="Sweep all non-game windows from main gaming display to side display")
    sd_on = sd_sub.add_parser("on", help="Enable auto-routing of new apps to side display")
    sd_off = sd_sub.add_parser("off", help="Disable auto-routing of new apps to side display")
    sd_pref = sd_sub.add_parser("set-pref", help="Set preferred side display (auto, right, left)")
    sd_pref.add_argument("preference", choices=["auto", "right", "left"])
    sd_mov = sd_sub.add_parser("move", help="Move a window to side display by PID or Title")
    sd_mov.add_argument("target", help="PID or Title substring")

    # resolution
    res_p = subparsers.add_parser("resolution", help="Game resolution & display orientation adaptation (Landscape <-> Portrait)")
    res_sub = res_p.add_subparsers(dest="res_action", help="Resolution action")
    res_sub.add_parser("status", help="Query resolution for GMod, CS2, VRChat, and Halo")
    res_set_p = res_sub.add_parser("set", help="Configure game resolution for portrait or landscape")
    res_set_p.add_argument("game", choices=["gmod", "cs2", "vrchat", "halo", "generic"], help="Target game")
    res_set_p.add_argument("orientation", choices=["portrait", "landscape"], help="Orientation")
    res_set_p.add_argument("--width", type=int, default=None, help="Custom width")
    res_set_p.add_argument("--height", type=int, default=None, help="Custom height")
    res_auto_p = res_sub.add_parser("auto", help="Configure auto-adaptation sentinel for games")
    res_auto_p.add_argument("action", choices=["status", "on", "off"], help="Action: on, off, or status")
    res_sub.add_parser("swap", help="Toggle active running game between portrait and landscape")

    # perf-warnings
    pw_p = subparsers.add_parser("perf-warnings", help="Inspect or test the 70% opacity lower-right performance warning overlay and logs")
    pw_sub = pw_p.add_subparsers(dest="pw_action", help="Warning overlay action")
    pw_sub.add_parser("status", help="Show active performance warning overlay state")
    pw_tail_p = pw_sub.add_parser("tail", help="Show most recent logged performance warnings")
    pw_tail_p.add_argument("--limit", type=int, default=20, help="Number of recent warning events")
    pw_test_p = pw_sub.add_parser("test", help="Trigger a synthetic warning in the lower-right overlay for verification")
    pw_test_p.add_argument("--seconds", type=float, default=6.0, help="Seconds to display the test warning")

    # Optimal targets command
    opt_p = subparsers.add_parser("optimal-targets", help="Compare live telemetry against third-party optimal reference values")
    opt_p.add_argument("--game", type=str, default=None, help="Game profile (gmod, cs2, mcc, haloinfinite, vrchat)")

    args = parser.parse_args()

    if args.subcommand == "responsive-apps":
        from .interactive_apps import run
        print(json.dumps(run(args.action), indent=2))
        return

    if args.subcommand == "side-display":
        router = display_manager.SideDisplayRouter()
        if args.sd_action == "status" or not args.sd_action:
            print(json.dumps(router.get_status(), indent=2))
        elif args.sd_action == "on":
            settings = store.load_settings()
            settings["side_display_routing"] = True
            store.save_settings(settings)
            print(json.dumps({"action": "side_display", "status": "enabled", "success": True}, indent=2))
        elif args.sd_action == "off":
            settings = store.load_settings()
            settings["side_display_routing"] = False
            store.save_settings(settings)
            print(json.dumps({"action": "side_display", "status": "disabled", "success": True}, indent=2))
        elif args.sd_action == "set-pref":
            settings = store.load_settings()
            settings["side_display_preference"] = args.preference
            store.save_settings(settings)
            side = display_manager.get_preferred_side_display(args.preference)
            print(json.dumps({"action": "set-pref", "preference": args.preference, "resolved": side.to_dict() if side else None, "success": True}, indent=2))
        elif args.sd_action == "move":
            windows = display_manager.get_desktop_windows()
            target_w = None
            for w in windows:
                if args.target.isdigit() and w["pid"] == int(args.target):
                    target_w = w
                    break
                elif args.target.lower() in w["title"].lower() or args.target.lower() in w["process"].lower():
                    target_w = w
                    break
            if not target_w:
                print(json.dumps({"status": "error", "message": f"Window '{args.target}' not found."}, indent=2))
            else:
                ok, msg = display_manager.move_hwnd_to_side_display(target_w["hwnd"])
                print(json.dumps({"status": "success" if ok else "error", "window": target_w, "message": msg}, indent=2))
        elif args.sd_action == "sweep":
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
                    ok, msg = display_manager.move_hwnd_to_side_display(w["hwnd"])
                    if ok:
                        moved.append({"title": w["title"], "pid": w["pid"], "process": proc})
            print(json.dumps({"status": "success", "moved_count": len(moved), "moved_windows": moved}, indent=2))
    elif args.subcommand == "game-guide":
        gp = game_presets.GameOptimizerPresets()
        target_prof = args.profile or args.profile_flag
        if target_prof:
            prof = gp.get_profile(target_prof)
            print(json.dumps(prof or {"error": f"Profile '{target_prof}' not found."}, indent=2))
        else:
            print(json.dumps(gp.get_all_profiles(), indent=2))
    elif args.subcommand == "apply-profile":
        gp = game_presets.GameOptimizerPresets()
        res = gp.apply_system_tuning_for_profile(args.profile_id, target_pid=args.pid)
        print(json.dumps(res, indent=2))
    elif args.subcommand in ("hardware", "hw"):
        print(json.dumps(hardware.get_full_hardware_report(), indent=2))
    elif args.subcommand == "temps":
        print(json.dumps(hardware.get_all_temperatures(), indent=2))
    elif args.subcommand == "status":
        print(json.dumps(cmd_status(), indent=2))
    elif args.subcommand == "monitor":
        from . import monitor
        raise SystemExit(monitor.main())
    elif args.subcommand == "terminal-guard":
        from . import terminal_guard as tg
        action = getattr(args, "tg_action", "run")
        if action == "on":
            print(json.dumps({"terminal_guard_enabled": tg.set_enabled(True)}))
        elif action == "off":
            print(json.dumps({"terminal_guard_enabled": False, "saved": tg.set_enabled(False)}))
        elif action == "status":
            print(json.dumps({"enabled": tg.is_enabled(), "log": str(tg.LOG_PATH)}))
        elif action == "restore":
            print(json.dumps({"reopened_hidden_terminals": tg.restore_hidden_consoles()}))
        else:  # run
            import time as _time
            guard = tg.TerminalGuardWatch().start()
            print(json.dumps({"terminal_guard": "active" if guard.is_alive() else (guard._status or "inactive")}))
            try:
                while guard.is_alive():  # exits immediately if another guard already owns the hook
                    _time.sleep(3600)
            except KeyboardInterrupt:
                guard.stop()
    elif args.subcommand == "threat-scan":
        from . import threat_watch
        print(json.dumps(threat_watch.scan(seconds=getattr(args, "seconds", 5.0)), indent=2))
    elif args.subcommand == "sound-log":
        from . import sound_events
        print(json.dumps(sound_events.recent_events(getattr(args, "limit", 30)), indent=2))
    elif args.subcommand == "sound-watch":
        import time as _time
        from .sound_events import SoundEventWatch
        w = SoundEventWatch().start()
        print(json.dumps({"sound_watch": "active" if w.is_alive() else "inactive"}))
        try:
            while w.is_alive():
                _time.sleep(3600)
        except KeyboardInterrupt:
            w.stop()
    elif args.subcommand == "hang-log":
        from . import app_hang_watch
        print(json.dumps(app_hang_watch.recent_hangs(getattr(args, "limit", 30)), indent=2))
    elif args.subcommand == "hang-watch":
        import time as _time
        from .app_hang_watch import AppHangWatch
        w = AppHangWatch().start()
        print(json.dumps({"app_hang_watch": "active" if w.is_alive() else "inactive"}))
        try:
            while w.is_alive():
                _time.sleep(3600)
        except KeyboardInterrupt:
            w.stop()
    elif args.subcommand == "latency-log":
        from . import latency_monitor
        print(json.dumps(latency_monitor.recent(getattr(args, "limit", 30)), indent=2))
    elif args.subcommand == "latency-now":
        from . import latency_monitor
        cfg = latency_monitor.get_config()
        print(json.dumps(latency_monitor.measure(cfg["target"], cfg["samples"], cfg["warn_ms"], cfg["bad_ms"]), indent=2))
    elif args.subcommand == "latency-watch":
        import time as _time
        from .latency_monitor import LatencyMonitor
        w = LatencyMonitor().start()
        print(json.dumps({"latency_monitor": "active" if w.is_alive() else "inactive"}))
        try:
            while w.is_alive():
                _time.sleep(3600)
        except KeyboardInterrupt:
            w.stop()
    elif args.subcommand == "latency-config":
        from . import latency_monitor
        enabled = True if getattr(args, "on", False) else (False if getattr(args, "off", False) else None)
        latency_monitor.set_config(
            enabled=enabled, target=getattr(args, "target", None),
            warn_ms=getattr(args, "warn_ms", None), bad_ms=getattr(args, "bad_ms", None),
            interval_s=getattr(args, "interval_s", None), samples=getattr(args, "samples", None))
        print(json.dumps(latency_monitor.get_config(), indent=2))
    elif args.subcommand == "download-throttle":
        from . import download_throttle as _dt
        act = getattr(args, "dt_action", "status")
        if act == "on":
            _dt.set_config(enabled=True, throttle_kbps=getattr(args, "kbps", None))
            print(json.dumps(_dt.apply_policy(), indent=2))
        elif act == "off":
            _dt.set_config(enabled=False)
            print(json.dumps(_dt.apply_policy(), indent=2))
        elif act == "rate":
            cfg = _dt.set_config(throttle_kbps=getattr(args, "kbps", None))
            print(json.dumps({"config": cfg, "applied": _dt.apply_policy()}, indent=2))
        elif act == "apply":
            if getattr(args, "kbps", None) is not None:
                _dt.set_config(throttle_kbps=args.kbps)
            print(json.dumps(_dt.apply_policy(), indent=2))
        elif act == "restore":
            print(json.dumps(_dt.restore_bulk_processes(), indent=2))
        else:
            print(json.dumps(_dt.status(), indent=2))
    elif args.subcommand in ("trim-all", "flush-non-game"):
        print(json.dumps(cmd_flush_non_game(), indent=2))
    elif args.subcommand == "prioritize":
        print(json.dumps(cmd_prioritize(args.target), indent=2))
    elif args.subcommand == "demote":
        print(json.dumps(cmd_demote(args.target), indent=2))
    elif args.subcommand == "autostart":
        if args.action == "status":
            print(json.dumps({"autostart_enabled": autostart.is_autostart_enabled()}))
        elif args.action == "on":
            success = autostart.enable_autostart()
            print(json.dumps({"autostart_enabled": autostart.is_autostart_enabled(), "success": success}))
        elif args.action == "off":
            success = autostart.disable_autostart()
            print(json.dumps({"autostart_enabled": autostart.is_autostart_enabled(), "success": success}))
    elif args.subcommand == "power":
        pm = power.PowerManager()
        if args.pow_action == "set-psu":
            print(json.dumps(pm.set_psu_wattage(args.watts), indent=2))
        elif args.pow_action == "apply-cap":
            ok, msg = pm.apply_safe_caps(args.watts)
            print(json.dumps({"success": ok, "message": msg, "telemetry": pm.get_power_telemetry()}, indent=2))
        else:
            print(json.dumps(pm.get_power_telemetry(), indent=2))
    elif args.subcommand == "diag":
        diag = diagnostics.SystemDiagnostics()
        if args.diag_action == "uefi":
            print(json.dumps(diag.check_anti_cheat_and_uefi(), indent=2))
        elif args.diag_action == "reboot-uefi":
            ok, msg = diag.reboot_to_uefi_firmware(delay_seconds=args.delay)
            print(json.dumps({"success": ok, "message": msg}, indent=2))
        elif args.diag_action == "loading":
            print(json.dumps(diag.diagnose_map_loading_bottlenecks(args.pid), indent=2))
        elif args.diag_action == "accelerate":
            print(json.dumps(diag.accelerate_loading_pipeline(args.pid), indent=2))
        else:
            print(json.dumps({"anti_cheat": diag.check_anti_cheat_and_uefi(), "map_loading": diag.diagnose_map_loading_bottlenecks()}, indent=2))
    elif args.subcommand == "bench":
        be = benchmark.BenchmarkEngine()
        if args.bench_action == "start":
            print(json.dumps({
                "status": "error",
                "message": "Use bench run for a complete capture in one process, or start recording in the desktop app. Separate CLI processes cannot control the same recorder.",
            }, indent=2))
        elif args.bench_action == "run":
            print(json.dumps(be.run_benchmark(
                args.duration, args.repeats, args.name, args.pid, args.context,
                elevated=args.elevated,
            ), indent=2))
        elif args.bench_action == "stop":
            print(json.dumps({
                "status": "error",
                "message": "A separate CLI process cannot stop the desktop recorder. Use the desktop app, or let bench run finish its bounded capture.",
            }, indent=2))
        elif args.bench_action == "list":
            print(json.dumps(be.list_sessions(sort_by=args.sort, reverse=not args.asc, game_filter=args.filter), indent=2))
        elif args.bench_action == "clear":
            count = be.clear_all()
            print(json.dumps({"status": "cleared", "deleted_sessions": count}, indent=2))
        elif args.bench_action == "diag":
            sid = args.id
            if not sid:
                sessions = be.list_sessions()
                sid = sessions[0].get("session_id") if sessions else None
            if sid:
                sess = be.get_session_details(sid)
                print(json.dumps(sess.get("diagnostics", {}), indent=2))
            else:
                print(json.dumps({"error": "No benchmark sessions found"}, indent=2))
        elif args.bench_action == "fix-turbo":
            ok, msg = game_presets.restore_cpu_turbo_boost()
            print(json.dumps({"success": ok, "message": msg}, indent=2))
        elif args.bench_action == "fix-cs2":
            ok, msg, changes = game_presets.optimize_cs2_video_config()
            print(json.dumps({"success": ok, "message": msg, "changes": changes}, indent=2))
        elif args.bench_action == "export":
            fmt = "csv" if args.dest.endswith(".csv") else "json"
            if fmt == "csv":
                ok = be.export_csv(args.session_id, args.dest)
            else:
                ok = be.export_json(args.session_id, args.dest)
            print(json.dumps({"success": ok, "dest": args.dest}, indent=2))
        else:
            print(json.dumps(be.get_status(), indent=2))
    elif args.subcommand == "resolution":
        mgr = game_orientation.GameOrientationManager()
        if args.res_action == "status" or not args.res_action:
            print(json.dumps(mgr.get_all_game_resolutions(), indent=2))
        elif args.res_action == "set":
            game = args.game.lower()
            if game == "gmod":
                ok, msg = mgr.set_gmod_resolution(args.orientation, args.width, args.height)
            elif game == "cs2":
                ok, msg = mgr.set_cs2_resolution(args.orientation, args.width, args.height)
            elif game == "vrchat":
                ok, msg = mgr.set_vrchat_resolution(args.orientation, args.width, args.height)
            elif game == "halo":
                ok, msg = mgr.set_halo_resolution(args.orientation, args.width, args.height)
            else:
                ok, msg = mgr.set_generic_game_resolution(game, args.orientation, args.width, args.height)
            print(json.dumps({"action": "set_game_resolution", "game": game, "orientation": args.orientation, "success": ok, "message": msg}, indent=2))
        elif args.res_action == "auto":
            sentinel = game_orientation.AutoOrientationSentinel(mgr)
            if args.action == "on":
                sentinel.set_enabled(True)
                print(json.dumps({"action": "auto_resolution", "status": "enabled", "success": True}, indent=2))
            elif args.action == "off":
                sentinel.set_enabled(False)
                print(json.dumps({"action": "auto_resolution", "status": "disabled", "success": True}, indent=2))
            else:
                print(json.dumps({"action": "auto_resolution", "enabled": sentinel.enabled}, indent=2))
        elif args.res_action == "swap":
            ok, msg = mgr.swap_active_game_resolution()
            print(json.dumps({"action": "swap_active_game_resolution", "success": ok, "message": msg}, indent=2))
    elif args.subcommand == "perf-warnings":
        from . import perf_overlay
        if args.pw_action == "tail":
            rows = []
            if perf_overlay.JSONL_LOG_FILE.is_file():
                lines = perf_overlay.JSONL_LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
                for ln in lines[-max(1, args.limit):]:
                    try:
                        rows.append(json.loads(ln))
                    except ValueError:
                        pass
            print(json.dumps({"log_file": str(perf_overlay.JSONL_LOG_FILE), "text_log_file": str(perf_overlay.TEXT_LOG_FILE), "count": len(rows), "warnings": rows}, indent=2))
        elif args.pw_action == "test":
            import time
            ev = perf_overlay.PerfWarningEvaluator(target_fps=60)
            state = ev.evaluate({
                "monotonic": time.monotonic(),
                "foreground": True,
                "not_responding": False,
                "avg_fps": 14.0,
                "one_percent_low_fps": 6.0,
                "frame_time_p99_ms": 165.0,
                "max_frame_time_ms": 225.0,
                "game_ping_ms": 127.0,
                "game_ping_source": "Source UDP A2S (203.0.113.10:27019)",
                "server_endpoint": "203.0.113.10:27019",
                "game_cpu_percent_one_core": 99.2,
                "ram_free_mb": 5120,
                "system_context": {"top_cpu": [{"name": "gmod", "cpu_pct_one_core": 99}]},
            }, game_name="gmod.exe", game_pid=0)
            state["manual_test"] = True
            state["expires_epoch"] = time.time() + max(2.0, float(args.seconds))
            perf_overlay.PerfWarningEvaluator._persist_state(state)
            print(json.dumps({"status": "triggered", "state": state}, indent=2))
        else:
            print(json.dumps({
                "active_state": perf_overlay.read_warning_state(),
                "state_file": str(perf_overlay.STATE_FILE),
                "jsonl_log": str(perf_overlay.JSONL_LOG_FILE),
                "text_log": str(perf_overlay.TEXT_LOG_FILE),
            }, indent=2))
    elif args.subcommand == "optimal-targets":
        from . import optimal_targets
        tc = telemetry.TelemetryCollector(interval=2.0)
        metrics = tc._sample_all()
        combined = optimal_targets.build_live_combined_snapshot(metrics=metrics)
        rows = optimal_targets.evaluate_metrics_against_third_party(combined, game_name=args.game)
        print(json.dumps({
            "game_profile": optimal_targets.resolve_game_profile(args.game or combined.get("game_name")),
            "live_snapshot": combined,
            "third_party_comparisons": rows,
        }, indent=2))
    else:
        # Default: show status
        print(json.dumps(cmd_status(), indent=2))


if __name__ == "__main__":
    main()
