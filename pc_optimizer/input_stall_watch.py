"""Always-on mouse-movement stall watcher.

Symptom this catches: the mouse pointer stops MOVING for tens of seconds while
clicking still works, then recovers on its own. It is intermittent, so it is
never caught when it happens. This watcher runs quietly in the background and
logs every episode with the context needed to root-cause it later.

How it tells a real stall from "the user just stopped moving the mouse":

* **device movement** -- the physical mouse's relative deltas are read with the
  Raw Input API in sink mode (``RIDEV_INPUTSINK``). This is the device-level
  signal: it is non-zero whenever the mouse is physically moved, regardless of
  whether the on-screen cursor moves. Raw Input is a passive OS observation, the
  same API OBS, Discord and most games use; it does NOT hook, read or inject
  into any other process.
* **cursor movement** -- ``GetCursorPos`` is sampled on each movement event. If
  the device keeps sending movement but the cursor position never changes, the
  pointer is frozen while the hardware is alive -- the exact "clicks work, mouse
  won't move" state. Button activity from the same Raw Input stream is counted,
  so the log proves clicks kept arriving during the freeze.

This is deliberately NOT a game probe. It never enumerates, messages, hooks or
reads a game window or a game process -- it only observes OS input state and the
global cursor. Running games are therefore never disturbed, and nothing here
touches anti-cheat-protected software.

Events are written to ``%LOCALAPPDATA%/PCOptimizer/input-stalls.jsonl`` with, per
episode: onset, duration, how the episode ended, peak un-applied device counts,
clicks seen during the freeze, the foreground process (context only), cursor
visibility flags, and which known input-injecting tools (remote-desktop hosts,
virtual-HID / remapper software) were active and busy at the time -- the prime
suspects for a frozen-cursor-but-live-device stall.

The pure episode logic (``StallDetector``) is importable and unit-tested on any
platform; the Win32 plumbing only runs on Windows.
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

LOG_PATH = store.DATA_DIR / "input-stalls.jsonl"
STATUS_PATH = store.DATA_DIR / "input-stall-status.json"
LOG_MAX_BYTES = 512 * 1024
KEEP_LINES = 2000

SETTING_ENABLED = "input_stall_watch_enabled"

# Detection tuning. A stall opens only once the device has sent real movement
# (>= MIN_COUNTS of accumulated |dx|+|dy|) for at least OPEN_SECONDS while the
# cursor has not moved one pixel. GAP_SECONDS closes an open episode when device
# movement stops arriving (the user let go of the mouse) so a freeze whose end we
# cannot observe is still recorded, with an honest "movement_ceased" reason.
OPEN_SECONDS = 0.18
MIN_COUNTS = 16
GAP_SECONDS = 0.6
TICK_MS = 100           # watchdog + heartbeat cadence
HEARTBEAT_SECONDS = 5.0

# Processes that inject or virtualize mouse input and are the usual cause of a
# frozen cursor while the HID device stays alive. Matched case-insensitively
# against the process name; recorded as context on every episode.
INJECTOR_HINTS = (
    "parsecd", "parsec", "sunshine", "sunshinesvc", "remoteaccesscoreclient",
    "rustdesk", "teamviewer", "anydesk", "moonlight", "kdeconnect",
    "logioptionsplus", "lghub", "logi", "synergy", "mousewithoutborders",
    "rewasd", "autohotkey", "vjoy", "antimicro", "razer", "synapse",
)

# Raw Input constants.
RIDEV_INPUTSINK = 0x00000100
RID_INPUT = 0x10000003
RIM_TYPEMOUSE = 0
RIDI_DEVICEINFO = 0x2000000b
# Button-down flags in RAWMOUSE.usButtonFlags.
_BUTTON_DOWN_MASK = 0x0001 | 0x0004 | 0x0010 | 0x0040 | 0x0100  # L / R / M / X1 / X2 down
WM_INPUT = 0x00FF
WM_TIMER = 0x0113
WM_QUIT = 0x0012
HWND_MESSAGE = wt.HWND(-3)
CURSOR_SHOWING = 0x00000001


# --------------------------------------------------------------------------- #
# Pure episode logic (platform independent, unit tested).
# --------------------------------------------------------------------------- #
class StallDetector:
    """Decide, from a stream of mouse-movement and click events, when the
    cursor is frozen while the device is alive, and emit each completed episode.

    Feed it ``on_move(now, dx, dy, cx, cy)`` for every device movement (``dx``/
    ``dy`` are the raw relative deltas, ``cx``/``cy`` the cursor position sampled
    at that instant), ``on_click(now)`` for every button-down, and ``on_tick``
    periodically. Each of those returns a completed episode dict or ``None``.
    """

    def __init__(self, open_seconds: float = OPEN_SECONDS,
                 min_counts: int = MIN_COUNTS, gap_seconds: float = GAP_SECONDS):
        self.open_seconds = float(open_seconds)
        self.min_counts = int(min_counts)
        self.gap_seconds = float(gap_seconds)
        self._last_cursor = None
        self._cand_start = None
        self._accum = 0
        self._last_move = None
        self._open = None

    def on_move(self, now: float, dx: int, dy: int, cx: int, cy: int):
        completed = None
        counts = abs(int(dx)) + abs(int(dy))
        cursor_moved = self._last_cursor is not None and (cx, cy) != self._last_cursor
        if cursor_moved:
            if self._open is not None:
                completed = self._close(now, "cursor_resumed")
            self._cand_start = None
            self._accum = 0
        elif counts > 0:
            if self._cand_start is None:
                self._cand_start = now
                self._accum = 0
            self._accum += counts
            if (self._open is None and (now - self._cand_start) >= self.open_seconds
                    and self._accum >= self.min_counts):
                self._open = {"onset": self._cand_start, "max_accum": self._accum,
                              "clicks": 0, "frozen_at": [cx, cy]}
            elif self._open is not None:
                self._open["max_accum"] = max(self._open["max_accum"], self._accum)
        self._last_cursor = (cx, cy)
        if counts > 0:
            self._last_move = now
        return completed

    def on_click(self, now: float):
        if self._open is not None:
            self._open["clicks"] += 1

    def on_tick(self, now: float):
        if (self._open is not None and self._last_move is not None
                and (now - self._last_move) >= self.gap_seconds):
            return self._close(self._last_move, "movement_ceased")
        return None

    def flush(self, now: float):
        if self._open is not None:
            end = self._last_move if self._last_move is not None else now
            return self._close(end, "flush")
        return None

    @property
    def open_episode(self):
        return self._open

    def _close(self, end: float, reason: str):
        ep = self._open
        self._open = None
        self._cand_start = None
        self._accum = 0
        ep["end"] = end
        ep["duration"] = max(0.0, end - ep["onset"])
        ep["reason"] = reason
        return ep


# --------------------------------------------------------------------------- #
# Context snapshot (best effort, read-only).
# --------------------------------------------------------------------------- #
def active_injectors():
    """Return a list of currently running input-injecting tools, newest CPU
    reading first. Context only -- never acted on here."""
    if psutil is None:
        return []
    out = []
    for proc in psutil.process_iter(["name"]):
        try:
            name = (proc.info.get("name") or "").lower()
        except psutil.Error:
            continue
        if not name:
            continue
        stem = name[:-4] if name.endswith(".exe") else name
        if any(hint in stem for hint in INJECTOR_HINTS):
            try:
                cpu_s = round(sum(proc.cpu_times()[:2]), 1)
            except psutil.Error:
                cpu_s = None
            out.append({"process": name, "pid": proc.pid, "cpu_s": cpu_s})
    out.sort(key=lambda r: (r.get("cpu_s") or 0), reverse=True)
    return out[:12]


# --------------------------------------------------------------------------- #
# Win32 plumbing.
# --------------------------------------------------------------------------- #
if os.name == "nt":
    _WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class POINT(ctypes.Structure):
        _fields_ = [("x", wt.LONG), ("y", wt.LONG)]

    class CURSORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD),
                    ("hCursor", wt.HANDLE), ("ptScreenPos", POINT)]

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", _WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wt.HINSTANCE), ("hIcon", wt.HANDLE), ("hCursor", wt.HANDLE),
                    ("hbrBackground", wt.HANDLE), ("lpszMenuName", wt.LPCWSTR),
                    ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HANDLE)]

    class RAWINPUTDEVICE(ctypes.Structure):
        _fields_ = [("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT),
                    ("dwFlags", wt.DWORD), ("hwndTarget", wt.HWND)]

    class RAWINPUTHEADER(ctypes.Structure):
        _fields_ = [("dwType", wt.DWORD), ("dwSize", wt.DWORD),
                    ("hDevice", wt.HANDLE), ("wParam", wt.WPARAM)]

    class _RAWMOUSE_BUTTONS(ctypes.Structure):
        _fields_ = [("usButtonFlags", wt.USHORT), ("usButtonData", wt.USHORT)]

    class _RAWMOUSE_U(ctypes.Union):
        _fields_ = [("ulButtons", wt.ULONG), ("btn", _RAWMOUSE_BUTTONS)]

    class RAWMOUSE(ctypes.Structure):
        _fields_ = [("usFlags", wt.USHORT), ("u", _RAWMOUSE_U),
                    ("ulRawButtons", wt.ULONG), ("lLastX", wt.LONG),
                    ("lLastY", wt.LONG), ("ulExtraInformation", wt.ULONG)]

    class RAWINPUT(ctypes.Structure):
        _fields_ = [("header", RAWINPUTHEADER), ("mouse", RAWMOUSE)]


class InputStallWatch:
    """Background watcher mirroring the start/stop lifecycle of the other
    PC Optimizer watches, with a named mutex so only one runs machine-wide."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._running = False
        self._thread = None
        self._mutex = None
        self._own_pid = os.getpid()
        self._det = StallDetector()
        self._log_lock = threading.Lock()
        self._hwnd = None
        self._thread_id = None
        self._wndproc_ref = None
        self._u = None
        self._last_heartbeat = 0.0
        self.stats = {"stalls": 0}

    def start(self):
        if self._running or os.name != "nt":
            return self
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
        k.CreateMutexW.restype = wt.HANDLE
        handle = k.CreateMutexW(None, False, "Local\\PCOptimizerInputStallWatch")
        if not handle or ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return self
        self._mutex = (k, handle)
        self._load_settings()
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="InputStallWatch")
        self._thread.start()
        return self

    def stop(self):
        self._running = False
        if os.name == "nt" and self._thread_id:
            try:
                ctypes.WinDLL("user32").PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(2.0)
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

    # -- Win32 run loop --------------------------------------------------- #
    def _run(self):  # pragma: no cover - requires a Windows message loop
        try:
            self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
            ctypes.windll.kernel32.SetThreadPriority(
                ctypes.windll.kernel32.GetCurrentThread(), -1)  # below normal
        except Exception:
            pass
        try:
            self._setup_window()
        except Exception:
            self._running = False
            return
        user32 = self._u
        msg = ctypes.create_string_buffer(ctypes.sizeof(wt.MSG) if hasattr(wt, "MSG") else 48)
        MSG = wt.MSG
        m = MSG()
        try:
            while self._running:
                ret = user32.GetMessageW(ctypes.byref(m), None, 0, 0)
                if ret == 0 or ret == -1:
                    break
                user32.TranslateMessage(ctypes.byref(m))
                user32.DispatchMessageW(ctypes.byref(m))
        finally:
            self._teardown_window()
            ep = self._det.flush(time.time())
            if ep:
                self._emit(ep)

    def _setup_window(self):  # pragma: no cover - Win32
        u = ctypes.WinDLL("user32", use_last_error=True)
        self._u = u
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        u.GetCursorInfo.argtypes = [ctypes.POINTER(CURSORINFO)]
        u.GetForegroundWindow.restype = wt.HWND
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u.GetWindowThreadProcessId.restype = wt.DWORD
        u.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        u.RegisterClassExW.restype = wt.ATOM
        u.CreateWindowExW.restype = wt.HWND
        u.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wt.UINT, wt.UINT]
        u.GetRawInputData.argtypes = [wt.HANDLE, wt.UINT, ctypes.c_void_p,
                                      ctypes.POINTER(wt.UINT), wt.UINT]
        self._wndproc_ref = _WNDPROC(self._wndproc)
        hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
        cls = WNDCLASSEXW()
        cls.cbSize = ctypes.sizeof(WNDCLASSEXW)
        cls.lpfnWndProc = self._wndproc_ref
        cls.hInstance = hinst
        cls.lpszClassName = "PCOptimizerInputStallWnd"
        if not u.RegisterClassExW(ctypes.byref(cls)):
            if ctypes.get_last_error() not in (0, 1410):  # 1410 = class already exists
                raise ctypes.WinError(ctypes.get_last_error())
        self._hwnd = u.CreateWindowExW(0, "PCOptimizerInputStallWnd", "PCOptimizerInputStall",
                                       0, 0, 0, 0, 0, HWND_MESSAGE, None, hinst, None)
        if not self._hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        rid = RAWINPUTDEVICE(0x01, 0x02, RIDEV_INPUTSINK, self._hwnd)  # generic desktop / mouse
        if not u.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(RAWINPUTDEVICE)):
            raise ctypes.WinError(ctypes.get_last_error())
        u.SetTimer(self._hwnd, 1, TICK_MS, None)

    def _teardown_window(self):  # pragma: no cover - Win32
        u = self._u
        try:
            if self._hwnd:
                u.KillTimer(self._hwnd, 1)
                rid = RAWINPUTDEVICE(0x01, 0x02, 0x00000001, None)  # RIDEV_REMOVE
                u.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(RAWINPUTDEVICE))
                u.DestroyWindow(self._hwnd)
                self._hwnd = None
        except Exception:
            pass

    def _wndproc(self, hwnd, msg, wparam, lparam):  # pragma: no cover - Win32
        try:
            if msg == WM_INPUT:
                self._on_raw_input(lparam)
            elif msg == WM_TIMER:
                self._on_tick()
        except Exception:
            pass
        return self._u.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _on_raw_input(self, lparam):  # pragma: no cover - Win32
        u = self._u
        size = wt.UINT(0)
        header = ctypes.sizeof(RAWINPUTHEADER)
        u.GetRawInputData(ctypes.c_void_p(lparam), RID_INPUT, None, ctypes.byref(size), header)
        if size.value == 0 or size.value > 1024:
            return
        buf = ctypes.create_string_buffer(size.value)
        got = u.GetRawInputData(ctypes.c_void_p(lparam), RID_INPUT, buf, ctypes.byref(size), header)
        if got == 0xFFFFFFFF or got == 0:
            return
        raw = ctypes.cast(buf, ctypes.POINTER(RAWINPUT)).contents
        if raw.header.dwType != RIM_TYPEMOUSE:
            return
        now = time.time()
        dx, dy = int(raw.mouse.lLastX), int(raw.mouse.lLastY)
        flags = int(raw.mouse.u.btn.usButtonFlags)
        if flags & _BUTTON_DOWN_MASK:
            self._det.on_click(now)
        if dx != 0 or dy != 0:
            pt = POINT()
            u.GetCursorPos(ctypes.byref(pt))
            ep = self._det.on_move(now, dx, dy, int(pt.x), int(pt.y))
            if ep:
                self._finish(ep, now)

    def _on_tick(self):  # pragma: no cover - Win32
        now = time.time()
        if self.enabled:
            ep = self._det.on_tick(now)
            if ep:
                self._finish(ep, now)
        if now - self._last_heartbeat >= HEARTBEAT_SECONDS:
            self._last_heartbeat = now
            self._write_status(now)
            self._load_settings()

    def _finish(self, ep, now):  # pragma: no cover - Win32
        if not self.enabled:
            return
        self.stats["stalls"] += 1
        self._emit(ep)

    # -- context + output ------------------------------------------------- #
    def _foreground(self):  # pragma: no cover - Win32
        try:
            hwnd = self._u.GetForegroundWindow()
            pid = wt.DWORD()
            self._u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            name = ""
            if psutil is not None and pid.value:
                try:
                    name = psutil.Process(int(pid.value)).name()
                except psutil.Error:
                    name = ""
            return {"pid": int(pid.value), "process": name}
        except Exception:
            return {"pid": 0, "process": ""}

    def _cursor_showing(self):  # pragma: no cover - Win32
        try:
            ci = CURSORINFO()
            ci.cbSize = ctypes.sizeof(CURSORINFO)
            if self._u.GetCursorInfo(ctypes.byref(ci)):
                return bool(ci.flags & CURSOR_SHOWING)
        except Exception:
            pass
        return None

    def _emit(self, ep):
        fg = self._foreground() if os.name == "nt" and self._u else {}
        record = {
            "epoch": ep.get("end"),
            "kind": "mouse_move_stall",
            "onset_epoch": ep.get("onset"),
            "duration_s": round(ep.get("duration", 0.0), 3),
            "ended": ep.get("reason"),
            "peak_unapplied_counts": ep.get("max_accum"),
            "clicks_during_stall": ep.get("clicks"),
            "frozen_at": ep.get("frozen_at"),
            "foreground": fg,
            "cursor_showing": self._cursor_showing() if os.name == "nt" and self._u else None,
            "injectors_active": active_injectors(),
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

    def _write_status(self, now):
        status = {
            "sampled_at": now,
            "running": self.is_alive(),
            "enabled": self.enabled,
            "stalls_seen": self.stats["stalls"],
            "pid": self._own_pid,
        }
        try:
            store.DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = STATUS_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(STATUS_PATH)
        except OSError:
            pass


def recent_stalls(limit: int = 30):
    """Return the most recent logged stall episodes, newest last."""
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


def _run_standalone():  # pragma: no cover - manual deployment entry
    """Run the watcher in the foreground of a hidden process until Ctrl-Break.

    Launch it with ``pythonw.exe -m pc_optimizer.input_stall_watch`` so no
    console window is created and nothing steals focus. The process drops to a
    low priority class and requests EcoQoS so it never competes with a game.
    """
    if os.name == "nt":
        try:
            k = ctypes.windll.kernel32
            k.SetPriorityClass(k.GetCurrentProcess(), 0x00004000)  # PROCESS_MODE_BACKGROUND_BEGIN
        except Exception:
            try:
                ctypes.windll.kernel32.SetPriorityClass(
                    ctypes.windll.kernel32.GetCurrentProcess(), 0x00000040)  # IDLE_PRIORITY_CLASS
            except Exception:
                pass
    watch = InputStallWatch(enabled=True)
    watch.start()
    try:
        while watch.is_alive():
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        watch.stop()


if __name__ == "__main__":  # pragma: no cover
    _run_standalone()
