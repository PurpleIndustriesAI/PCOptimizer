"""Observe game focus without changing pointer, keyboard, windows or desktops."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import logging
from pathlib import Path
import sys
import threading

from . import store

log = logging.getLogger(__name__)
FOCUS_LOG_FILE = "game-cursor-focus.json"
MAX_HISTORY_ENTRIES = 120


def _attach_thread_to_default_desktop() -> bool:
    """Compatibility probe only. Never change the caller's desktop or input state."""
    return sys.platform == "win32"


class GameCursorGuard:
    """Record focus transitions. Intentional task switching is not an input failure."""

    def __init__(self, ledger=None, poll_interval=1.0, data_dir=None):
        self.ledger = ledger
        self.poll_interval = max(0.5, float(poll_interval))
        self.data_dir = Path(data_dir) if data_dir else store.DATA_DIR
        self.focus_log_path = self.data_dir / FOCUS_LOG_FILE
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._running = False
        self._active_game_pids = set()
        self._active_game_names = set()
        self._last_foreground_game = None
        self._history = []
        self._user32 = None
        if sys.platform == "win32":
            # Dedicated DLL instance avoids modifying another module's signatures.
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._user32.GetForegroundWindow.restype = wintypes.HWND
            self._user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            self._user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    def sync_active_games(self, games):
        with self._lock:
            self._active_game_pids = {int(g['pid']) for g in games if g.get('pid')}
            self._active_game_names = {str(g.get('name', '')) for g in games if g.get('pid')}
            if self._last_foreground_game not in self._active_game_pids:
                self._last_foreground_game = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._running = True
        self._thread = threading.Thread(target=self._run, name='GameFocusObserver', daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        self._stop_event.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)

    def _run(self):
        while not self._stop_event.is_set():
            try:
                self._check_and_enforce()
            except Exception:
                log.debug('Game focus observation unavailable', exc_info=True)
            self._stop_event.wait(self.poll_interval)

    def _check_and_enforce(self):
        """Legacy entry point, now observation only. Unknown data is not focus loss."""
        if not self._user32:
            return
        hwnd = self._user32.GetForegroundWindow()
        if not hwnd:
            return
        pid = wintypes.DWORD()
        if not self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or not pid.value:
            return
        with self._lock:
            game_pid = pid.value if pid.value in self._active_game_pids else None
            previous = self._last_foreground_game
            if previous == game_pid:
                return
            self._last_foreground_game = game_pid
            self._history.append({
                'timestamp': datetime.now(timezone.utc).isoformat(),
                'event': 'game_foreground' if game_pid else 'game_background',
                'game_pid': game_pid or previous,
                'action': 'observed_only',
            })
            self._history = self._history[-MAX_HISTORY_ENTRIES:]
            document = {
                'mode': 'observation_only',
                'input_changes': False,
                'events': list(self._history),
                'limits': 'Focus changes can be intentional. No cursor or keyboard repair is inferred or attempted.',
            }
        store._atomic_write(self.focus_log_path, document)
