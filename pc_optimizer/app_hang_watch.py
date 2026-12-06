"""Always-on application freeze and stutter watcher.

Everyday applications (browsers, editors, Electron apps, launchers) freeze or
micro-stutter in ways the game-centric recorder never sees. This watcher logs
those events across all visible application windows so they can be root-caused
later, and leaves the running game to ``spike_recorder`` (it never probes a game
window, so it cannot disturb play).

Two signals, both native and read-mostly:

* **freeze** -- ``IsHungAppWindow`` reports a window whose thread has stopped
  pumping messages (Windows' ~5 s "Not Responding" threshold). Onset, recovery
  and duration are recorded.
* **stutter** -- the foreground app window is probed once per tick with
  ``SendMessageTimeout(WM_NULL, SMTO_ABORTIFHUNG)`` at a short timeout; a run of
  timed-out samples is a sub-hang hitch (0.5 s..5 s) that ``IsHungAppWindow``
  misses. The probe is skipped for game windows.

Events are written to ``%LOCALAPPDATA%/PCOptimizer/app-hangs.jsonl``. The pure
episode logic (``EpisodeTracker``) is importable and testable on any platform;
the Win32 plumbing only runs on Windows.

Finer-grained per-frame stutter (present/compose latency) still comes from the
PresentMon path in ``spike_recorder``; extending that to every app needs an ETW
session and is a deliberate follow-up, not covered here.
"""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from ctypes import wintypes as wt

try:
    import psutil
except Exception:  # pragma: no cover - runtime dependency
    psutil = None

from . import store

LOG_PATH = store.DATA_DIR / "app-hangs.jsonl"
LOG_MAX_BYTES = 512 * 1024
KEEP_LINES = 2000

SETTING_ENABLED = "app_hang_watch_enabled"
POLL_SECONDS = 1.0
STUTTER_TIMEOUT_MS = 250          # foreground probe: no reply within this = hitching
MIN_STUTTER_SECONDS = 0.5         # only log a stutter episode this long or longer
MIN_FREEZE_SECONDS = 0.0          # IsHungAppWindow is already the ~5 s signal

WM_NULL = 0x0000
SMTO_ABORTIFHUNG = 0x0002


# --------------------------------------------------------------------------- #
# Pure episode logic (platform independent, unit tested).
# --------------------------------------------------------------------------- #
class EpisodeTracker:
    """Track per-key bad-state episodes and emit each one when it ends.

    ``update`` is given the set of keys currently in the bad state (hung, or
    hitching) with metadata; it opens an episode on first sight and closes it,
    returning ``(onset, end, duration, meta)``, when the key clears. Episodes
    shorter than ``min_seconds`` are dropped so noise is never logged.
    """

    def __init__(self, min_seconds: float = 0.0):
        self.min_seconds = float(min_seconds)
        self._open: dict = {}

    def update(self, now: float, active: dict):
        completed = []
        for key, meta in active.items():
            if key not in self._open:
                self._open[key] = (now, meta)
        for key in list(self._open):
            if key not in active:
                onset, meta = self._open.pop(key)
                duration = now - onset
                if duration >= self.min_seconds:
                    completed.append((onset, now, duration, meta))
        return completed

    def flush(self, now: float):
        out = []
        for _key, (onset, meta) in list(self._open.items()):
            duration = now - onset
            if duration >= self.min_seconds:
                out.append((onset, now, duration, meta))
        self._open.clear()
        return out


# --------------------------------------------------------------------------- #
# Win32 plumbing.
# --------------------------------------------------------------------------- #
if os.name == "nt":
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
else:  # pragma: no cover
    _WNDENUMPROC = None


def _user32():
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.IsWindowVisible.argtypes = [wt.HWND]
    u.IsWindowVisible.restype = wt.BOOL
    u.IsHungAppWindow.argtypes = [wt.HWND]
    u.IsHungAppWindow.restype = wt.BOOL
    u.GetWindowTextLengthW.argtypes = [wt.HWND]
    u.GetWindowTextLengthW.restype = ctypes.c_int
    u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    u.GetWindowThreadProcessId.restype = wt.DWORD
    u.GetForegroundWindow.restype = wt.HWND
    u.GetForegroundWindow.argtypes = []
    u.EnumWindows.argtypes = [_WNDENUMPROC, wt.LPARAM]
    u.EnumWindows.restype = wt.BOOL
    u.SendMessageTimeoutW.argtypes = [
        wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    u.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    return u


class AppHangWatch:
    """Background watcher. Mirrors the start/stop lifecycle of the other
    PC Optimizer watches, with a named mutex so only one runs machine-wide."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._running = False
        self._thread = None
        self._mutex = None
        self._u = None
        self._own_pid = os.getpid()
        self._freezes = EpisodeTracker(MIN_FREEZE_SECONDS)
        self._stutters = EpisodeTracker(MIN_STUTTER_SECONDS)
        self._log_lock = threading.Lock()
        self.stats = {"freezes": 0, "stutters": 0}

    def start(self):
        if self._running or os.name != "nt":
            return self
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
        k.CreateMutexW.restype = wt.HANDLE
        handle = k.CreateMutexW(None, False, "Local\\PCOptimizerAppHangWatch")
        if not handle or ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return self
        self._mutex = (k, handle)
        self._load_settings()
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="AppHangWatch")
        self._thread.start()
        return self

    def stop(self):
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(POLL_SECONDS + 1)
        if self._mutex:
            try:
                self._mutex[0].CloseHandle(self._mutex[1])
            except Exception:
                pass
            self._mutex = None

    def is_alive(self):
        return bool(self._running and self._thread and self._thread.is_alive())

    def _load_settings(self):
        try:
            self.enabled = bool(store.load_settings().get(SETTING_ENABLED, self.enabled))
        except (OSError, ValueError):
            pass

    # -- sampling --------------------------------------------------------- #
    def _run(self):
        self._u = _user32()
        try:
            import ctypes as _c
            # Background priority so the watcher never competes with foreground work.
            _c.windll.kernel32.SetThreadPriority(_c.windll.kernel32.GetCurrentThread(), -1)
        except Exception:
            pass
        while self._running:
            if self.enabled:
                try:
                    self._tick()
                except Exception:
                    pass
            # periodic settings refresh is cheap; fold into the poll
            time.sleep(POLL_SECONDS)
            self._load_settings()
        now = time.time()
        for ep in self._freezes.flush(now):
            self._emit("freeze", ep)
        for ep in self._stutters.flush(now):
            self._emit("stutter", ep)

    def _tick(self):
        now = time.time()
        hung = self._enum_hung_app_windows()
        for ep in self._freezes.update(now, hung):
            self._emit("freeze", ep)
            self.stats["freezes"] += 1

        stuttering = self._foreground_hitch()
        for ep in self._stutters.update(now, stuttering):
            self._emit("stutter", ep)
            self.stats["stutters"] += 1

    def _enum_hung_app_windows(self) -> dict:
        """Return {hwnd: meta} for every visible, titled, non-game app window
        that is currently reported Not Responding."""
        u = self._u
        active: dict = {}

        def _cb(hwnd, _lparam):
            try:
                if not u.IsWindowVisible(hwnd) or u.GetWindowTextLengthW(hwnd) <= 0:
                    return True
                pid = self._pid(hwnd)
                if not pid or pid == self._own_pid:
                    return True
                if not u.IsHungAppWindow(hwnd):
                    return True
                proc = self._process(pid)
                if self._is_game(proc):
                    return True  # games are the recorder's job; never touch them
                active[int(hwnd)] = {"pid": pid, "process": proc, "title": self._title(hwnd)}
            except Exception:
                pass
            return True

        u.EnumWindows(_WNDENUMPROC(_cb), 0)
        return active

    def _foreground_hitch(self) -> dict:
        """Probe only the foreground app for a sub-hang hitch. Returns a one-key
        dict when it fails to answer within the timeout, else empty. Games are
        skipped so the probe never reaches a game window."""
        u = self._u
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return {}
        pid = self._pid(hwnd)
        if not pid or pid == self._own_pid:
            return {}
        proc = self._process(pid)
        if self._is_game(proc):
            return {}
        result = ctypes.c_size_t(0)
        ret = u.SendMessageTimeoutW(
            hwnd, WM_NULL, 0, 0, SMTO_ABORTIFHUNG, STUTTER_TIMEOUT_MS, ctypes.byref(result)
        )
        if ret != 0:
            return {}  # answered in time: responsive
        return {int(hwnd): {"pid": pid, "process": proc, "title": self._title(hwnd)}}

    # -- helpers ---------------------------------------------------------- #
    def _pid(self, hwnd):
        pid = wt.DWORD()
        self._u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def _title(self, hwnd):
        buf = ctypes.create_unicode_buffer(256)
        self._u.GetWindowTextW(hwnd, buf, 256)
        return buf.value

    def _process(self, pid):
        if psutil is None or not pid:
            return ""
        try:
            return psutil.Process(pid).name()
        except psutil.Error:
            return ""

    @staticmethod
    def _is_game(proc_name: str) -> bool:
        if not proc_name:
            return False
        try:
            from .game_booster import is_game_process
            return bool(is_game_process(proc_name.lower(), ""))
        except Exception:
            return False

    def _emit(self, kind, episode):
        onset, end, duration, meta = episode
        record = {
            "epoch": end,
            "kind": kind,
            "onset_epoch": onset,
            "duration_s": round(duration, 3),
            "pid": meta.get("pid"),
            "process": meta.get("process", ""),
            "title": meta.get("title", ""),
        }
        with self._log_lock:
            try:
                store.DATA_DIR.mkdir(parents=True, exist_ok=True)
                if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
                    tail = LOG_PATH.read_text(encoding="utf-8").splitlines()[-KEEP_LINES:]
                    LOG_PATH.write_text("\n".join(tail) + "\n", encoding="utf-8")
                with LOG_PATH.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError:
                pass


def recent_hangs(limit: int = 30):
    """Return the most recent logged freeze and stutter episodes."""
    try:
        lines = LOG_PATH.read_text(encoding="utf-8").splitlines()[-int(limit):]
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


def set_enabled(value: bool) -> bool:
    try:
        settings = store.load_settings()
        settings[SETTING_ENABLED] = bool(value)
        return store.save_settings(settings)
    except (OSError, ValueError):
        return False


def is_enabled() -> bool:
    try:
        return bool(store.load_settings().get(SETTING_ENABLED, True))
    except (OSError, ValueError):
        return True
