"""Automatic game incident capture for all games, without automatic elevation or game input."""
import logging
import json
import os
from datetime import datetime
from pathlib import Path
import time
from typing import Any, Dict, Optional

import psutil

from . import store
from .incidents import LiteMonitor

log = logging.getLogger(__name__)


def active_any_game(preferred_pid=None) -> Optional[Dict[str, Any]]:
    """Detect the currently active game process across all supported game titles."""
    from . import game_booster
    from .gmod_watch import active_game as gmod_active_game

    gmod = None
    try:
        gmod = gmod_active_game()
        if gmod:
            gmod.setdefault("name", "gmod.exe")
    except Exception:
        pass

    # 2. Query foreground process name to prioritize whichever game the user is actively playing
    fg_name = game_booster.get_foreground_process_name()

    candidates = []
    for proc in psutil.process_iter(["pid", "name", "cmdline", "exe", "create_time"]):
        try:
            info = proc.info
            name = (info.get("name") or "").lower()
            exe = info.get("exe") or ""
            if not game_booster.is_game_process(name, exe):
                continue
            if name in game_booster.GMOD_IMAGES and game_booster.is_game_browser_helper(name, info.get("cmdline") or []):
                continue
            is_fg = bool(fg_name and name == fg_name)
            candidates.append({
                "pid": proc.pid,
                "name": info.get("name"),
                "started": info.get("create_time"),
                "exe": exe,
                "root": gmod['root'] if gmod and gmod['pid'] == proc.pid else Path(exe).parent if exe else None,
                "foreground": is_fg,
            })
        except (psutil.Error, OSError, ValueError):
            continue

    if gmod and not any(c.get("pid") == gmod.get("pid") for c in candidates):
        return {**gmod, "foreground": bool(gmod.get("foreground", False))}

    if not candidates:
        return None

    # Prefer foreground game, else most recently started game
    candidates.sort(key=lambda x: (1 if x["foreground"] else 0,
                                   1 if x['pid'] == preferred_pid else 0,
                                   x["started"] or 0), reverse=True)
    return candidates[0]


def _is_python_controller_process(pid: int) -> bool:
    """Return True when pid belongs to pc_optimizer monitor, tolerating elevation boundaries."""
    try:
        owner = psutil.Process(pid)
        try:
            return owner.cmdline()[1:] == ['-m', 'pc_optimizer.cli', 'monitor']
        except psutil.AccessDenied:
            # Unelevated tray cannot query cmdline of elevated monitor; limited name query succeeds.
            return (owner.name() or '').lower() in ('python.exe', 'pythonw.exe')
    except (OSError, ValueError, KeyError, TypeError, psutil.Error):
        return False


class AutoGmodIncidents:
    def __init__(self):
        self.next_check = 0.0
        self.paused_identity = None
        self.external_state = None
        self.last_game_pid = None

    def external_recorder(self):
        try:
            row = json.loads((store.DATA_DIR / 'gmod-incident-recorder.json').read_text())
            age = time.time() - datetime.fromisoformat(row['time']).timestamp()
            pid = row['controller_pid']
            if (pid != os.getpid() and row.get('active', False) and 0 <= age < 35
                    and psutil.pid_exists(pid) and _is_python_controller_process(pid)):
                return row
        except (OSError, ValueError, KeyError, TypeError, psutil.Error):
            pass
        return None

    def external_controller_active(self, app) -> bool:
        """Return True when the separate elevated monitor process owns GameBooster."""
        if not getattr(getattr(app, "booster", None), "external_controller", False):
            return False
        try:
            row = json.loads(store.GAME_STATE_FILE.read_text(encoding="utf-8"))
            age = time.time() - float(row["heartbeat_epoch"])
            pid = int(row["controller_pid"])
            if (pid != os.getpid() and 0 <= age < 35
                    and psutil.pid_exists(pid) and _is_python_controller_process(pid)):
                return True
        except (OSError, ValueError, KeyError, TypeError, psutil.Error):
            pass
        return False

    def pause(self, monitor):
        sampler = getattr(monitor, "sampler", None)
        proc = getattr(sampler, "process", None)
        self.paused_identity = (
            (proc.pid, sampler.created)
            if proc is not None and hasattr(sampler, "created")
            else None
        )

    def resume(self):
        self.paused_identity = None
        self.next_check = 0.0

    def tick(self, app):
        if time.monotonic() < self.next_check:
            return
        self.next_check = time.monotonic() + 15
        try:
            settings = store.load_settings()
            enabled = settings.get('auto_game_incidents', settings.get('auto_gmod_incidents', True))
            current = app.lite_monitor
            if not enabled:
                if current and current.thread and current.thread.is_alive():
                    current.stop_event.set()
                return
            self.external_state = self.external_recorder()
            if self.external_state or self.external_controller_active(app):
                if current and current.thread and current.thread.is_alive():
                    current.stop_event.set()
                return
            if app.bench_engine.is_recording or getattr(app.bench_engine, 'is_waiting', False):
                return

            game = active_any_game(preferred_pid=self.last_game_pid)

            if not game or (game['pid'], game['started']) == self.paused_identity:
                if current and current.thread and current.thread.is_alive():
                    current.stop_event.set()
                return

            if current and current.thread and current.thread.is_alive():
                self.last_game_pid = game['pid']
                if current.sampler.process.is_running() and current.sampler.process.pid == game['pid']:
                    return
                current.stop_event.set()

            target_fps = settings.get('target_fps', 60)
            self.last_game_pid = game['pid']
            game_root = Path(game['root']) if game.get('root') else None
            monitor = LiteMonitor(game['pid'], game_path=game_root,
                                  elevated=False, target_fps=target_fps,
                                  allow_without_frames=True)
            monitor.start()
            app.lite_monitor = monitor
            app._lite_saved_count = 0
            log.info('Automatic game incident capture armed: %s (PID=%s, target=%s FPS, no elevation)',
                     game.get('name'), game['pid'], target_fps)
        except (OSError, RuntimeError, ValueError, psutil.Error):
            self.next_check = time.monotonic() + 60
            log.exception('Automatic game incident recorder unavailable; retry in 60 seconds')

