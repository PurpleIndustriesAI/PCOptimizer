"""Windows device / error-sound event logger.

Logs the device arrival and removal events that play Windows' connect and
disconnect sounds, so an unexplained "I heard a ding but nothing showed" moment
can be traced. The most common cause on this kind of machine is a flaky USB
device resetting (disconnect + reconnect), which dings twice with no window.

Events are written to %LOCALAPPDATA%/PCOptimizer/sound-events.jsonl with the
foreground app at the time, so you can correlate a ding with what you were doing.

Limitation: this captures device-change sounds. Pure in-app beeps (MessageBeep
from another process) have no system event and are not captured without audio
session monitoring.
"""
from __future__ import annotations

import json
import threading
import time

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None
try:
    import win32gui
    import win32api
    import win32process
except Exception:  # pragma: no cover - pywin32 only on Windows
    win32gui = None

from . import store

LOG_PATH = store.DATA_DIR / "sound-events.jsonl"
LOG_MAX_BYTES = 512 * 1024

WM_DEVICECHANGE = 0x0219
WM_QUIT = 0x0012
DBT_DEVICEARRIVAL = 0x8000
DBT_DEVICEREMOVECOMPLETE = 0x8004
DBT_DEVNODES_CHANGED = 0x0007

_EVENT_NAMES = {
    DBT_DEVICEARRIVAL: "device_arrived",
    DBT_DEVICEREMOVECOMPLETE: "device_removed",
    DBT_DEVNODES_CHANGED: "device_nodes_changed",
}


def classify_device_event(wparam):
    """Map a WM_DEVICECHANGE wParam to a readable event name, or None."""
    return _EVENT_NAMES.get(int(wparam) & 0xFFFFFFFF)


class SoundEventWatch:
    """Background watcher that logs device-change sounds. Same start/stop
    lifecycle as the other PC Optimizer watches; a named mutex keeps it single."""

    def __init__(self):
        self._running = False
        self._thread = None
        self._thread_id = None
        self._hwnd = None
        self._mutex = None
        self.stats = {"logged": 0}

    def start(self):
        if self._running or win32gui is None:
            return self
        import ctypes
        from ctypes import wintypes as wt
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
        k.CreateMutexW.restype = wt.HANDLE
        h = k.CreateMutexW(None, False, "Local\\PCOptimizerSoundEvents")
        if not h or ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return self
        self._mutex = (k, h)
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="SoundEventWatch")
        self._thread.start()
        return self

    def _run(self):
        self._thread_id = win32api.GetCurrentThreadId()
        wc = win32gui.WNDCLASS()
        wc.lpszClassName = "PCOptSoundEventWatch"
        wc.lpfnWndProc = {WM_DEVICECHANGE: self._on_device_change}
        try:
            atom = win32gui.RegisterClass(wc)
        except Exception:
            atom = wc.lpszClassName  # already registered
        self._hwnd = win32gui.CreateWindow(atom, "PCOptSoundEventWatch", 0,
                                           0, 0, 0, 0, 0, 0, 0, None)
        win32gui.PumpMessages()

    def _on_device_change(self, hwnd, msg, wparam, lparam):
        name = classify_device_event(wparam)
        if name:
            self._log(name)
        return True

    def _foreground(self):
        try:
            fh = win32gui.GetForegroundWindow()
            title = win32gui.GetWindowText(fh) if fh else ""
            proc = ""
            if psutil is not None and fh:
                _, pid = win32process.GetWindowThreadProcessId(fh)
                try:
                    proc = psutil.Process(pid).name()
                except Exception:
                    pass
            return title, proc
        except Exception:
            return "", ""

    def _log(self, event):
        title, proc = self._foreground()
        rec = {"epoch": time.time(), "event": event,
               "foreground_title": title, "foreground_process": proc}
        try:
            store.DATA_DIR.mkdir(parents=True, exist_ok=True)
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
                tail = LOG_PATH.read_text(encoding="utf-8").splitlines()[-2000:]
                LOG_PATH.write_text("\n".join(tail) + "\n", encoding="utf-8")
            with LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self.stats["logged"] += 1
        except OSError:
            pass

    def is_alive(self):
        return bool(self._running and self._thread and self._thread.is_alive())

    def stop(self):
        self._running = False
        if self._thread_id:
            try:
                win32api.PostThreadMessage(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(2)
        if self._mutex:
            try:
                self._mutex[0].CloseHandle(self._mutex[1])
            except Exception:
                pass
            self._mutex = None


def recent_events(limit: int = 30):
    """Return the most recent logged device/sound events."""
    try:
        lines = LOG_PATH.read_text(encoding="utf-8").splitlines()[-int(limit):]
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
        return out
    except OSError:
        return []
