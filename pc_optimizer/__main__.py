"""Package entry point for PC Optimizer."""
import sys

if len(sys.argv) > 1 and sys.argv[1] == "crew":
    sys.argv.pop(1)
    from .crew import main
    main()
elif len(sys.argv) > 1 and sys.argv[1] not in ("--gui", "gui", "--tray"):
    from .cli import main
    main()
else:
    # A taskbar relaunch should signal the desktop before importing GUI engines
    # or starting another set of monitoring threads.
    from . import store
    from .desktop_ipc import forward_to_existing
    if forward_to_existing(store.DATA_DIR / "pc_optimizer_ipc.json", quiet="--tray" in sys.argv):
        sys.exit(0)
    from .electron_affinity import ElectronAffinityWatch
    _electron_affinity = ElectronAffinityWatch().start()
    from .launch_resolution import LaunchResolutionWatch
    _launch_resolution = LaunchResolutionWatch().start()
    from .gmod_watch import GmodWatch
    _gmod_watch = GmodWatch().start()
    from .gmod_cpu import GmodCpuWatch
    _gmod_cpu = GmodCpuWatch().start()
    # Prefer the native pcopt-watch sidecar; fall back to Python watchers.
    from .native_watch import start_native_watch
    if start_native_watch():
        _terminal_guard = None
        _sound_events = None
    else:
        from .terminal_guard import TerminalGuardWatch
        _terminal_guard = TerminalGuardWatch().start()
        from .sound_events import SoundEventWatch
        _sound_events = SoundEventWatch().start()
    from .app_hang_watch import AppHangWatch
    _app_hang = AppHangWatch().start()
    from .latency_monitor import LatencyMonitor
    _latency = LatencyMonitor().start()
    from .app import main
    try:
        main()
    finally:
        _electron_affinity.stop()
        _launch_resolution.stop()
        _gmod_cpu.stop()
        if _terminal_guard is not None:
            _terminal_guard.stop()
        if _sound_events is not None:
            _sound_events.stop()
        _app_hang.stop()
        _latency.stop()
