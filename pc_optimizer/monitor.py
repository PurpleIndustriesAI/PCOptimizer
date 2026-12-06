"""Persistent headless game-priority controller.

Runs the same verified GameBooster as the desktop app, with a single-instance
mutex and a local heartbeat consumed by backup applications. No game injection.
"""
import ctypes
import logging
import sys
import threading
import time
from types import SimpleNamespace
from .auto_incidents import AutoGmodIncidents

from . import display_manager, game_booster, game_orientation, logging_config, perf_journal, reach_health, store

log = logging.getLogger(__name__)


def main() -> int:
    logging_config.configure_logging()
    booster = game_booster.GameBooster()
    booster.start()
    if booster.external_controller or not booster._running:
        log.error("Another game controller is already active; headless monitor exiting")
        return 2

    def _startup_maintenance():
        # A controller update during play must not start storage or policy maintenance.
        try:
            if any(game_booster.is_game_process(p.info.get("name") or "", p.info.get("exe") or "")
                   for p in game_booster.psutil.process_iter(["name", "exe"])):
                log.info("Startup maintenance deferred while a game is running")
                return
        except (OSError, game_booster.psutil.Error):
            log.info("Startup maintenance deferred because game activity is unavailable")
            return
        try:
            store.run_boot_storage_maintenance()
        except Exception as exc:
            log.warning("Boot storage maintenance skipped: %s", exc)
        try:
            if sys.platform == "win32" and ctypes.windll.shell32.IsUserAnAdmin():
                game_booster.ensure_defender_game_exclusions()
        except Exception as exc:
            log.debug("Defender exclusions check skipped: %s", exc)

    threading.Thread(target=_startup_maintenance, daemon=True, name="BootMaintenance").start()

    settings = store.load_settings()
    journal_stop = perf_journal.start_supervised()
    side_router = display_manager.SideDisplayRouter(
        booster=booster,
        preference=settings.get("side_display_preference", "auto"),
        enabled=settings.get("side_display_routing", True),
        only_when_gaming=settings.get("side_display_only_when_gaming", True),
    )
    side_router.start()
    # Prefer the native pcopt-watch sidecar for the terminal guard and sound
    # logging; only fall back to the Python watcher threads when it is absent.
    from .native_watch import start_native_watch
    if start_native_watch():
        terminal_guard = None
        sound_events = None
    else:
        from .terminal_guard import TerminalGuardWatch
        terminal_guard = TerminalGuardWatch(
            preference=settings.get("side_display_preference", "auto"),
        ).start()
        from .sound_events import SoundEventWatch
        sound_events = SoundEventWatch().start()
    from .app_hang_watch import AppHangWatch
    app_hang = AppHangWatch().start()
    from .latency_monitor import LatencyMonitor
    latency_mon = LatencyMonitor().start()
    orientation = game_orientation.AutoOrientationSentinel()
    if orientation.enabled:
        orientation.start()
    from .game_health import GameHealthMonitor
    health = GameHealthMonitor(lambda: next(iter(booster.active_games), {}).get('pid'), lambda: {})
    health.start()
    from .perf_overlay import StandaloneOverlayDaemon
    overlay_daemon = StandaloneOverlayDaemon().start()
    log.info("Persistent game-priority, display, overlay, journal, and Reach recovery monitor started")
    incident_controller = AutoGmodIncidents()
    incident_host = SimpleNamespace(lite_monitor=None, bench_engine=SimpleNamespace(is_recording=False))
    stopped = threading.Event()
    last_maint_at = time.monotonic()
    maint_thread = None
    try:
        while not stopped.wait(5):
            incident_controller.tick(incident_host)
            if not orientation._running:
                orientation.enabled = store.load_settings().get("auto_adapt_game_resolution", True)
                if orientation.enabled:
                    orientation.start()
            now_mono = time.monotonic()
            if (
                now_mono - last_maint_at >= 6 * 3600
                and not booster.active_games
                and not (maint_thread and maint_thread.is_alive())
            ):
                last_maint_at = now_mono
                maint_thread = threading.Thread(
                    target=store.run_boot_storage_maintenance,
                    daemon=True,
                    name="PeriodicMaintenance",
                )
                maint_thread.start()
    except KeyboardInterrupt:
        pass
    finally:
        overlay_daemon.stop()
        if incident_host.lite_monitor:
            incident_host.lite_monitor.stop()
        health.stop()
        app_hang.stop()
        latency_mon.stop()
        side_router.stop()
        if journal_stop:
            journal_stop.set()
        orientation.stop(restore=False)
        booster.stop()
        log.info("Persistent game-priority, display, and Reach recovery monitor stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
