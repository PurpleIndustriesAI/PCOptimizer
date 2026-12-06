"""Terminal and console window guard.

Catches console windows (classic console, Windows Terminal, cmd, PowerShell,
pwsh, Python consoles) the instant they are shown, logs every one, decides
whether it is likely waiting for user input, and then either hides it or routes
it to a side display, so a flashing terminal never steals focus from the main
(gaming) display.

Detection is event driven through a Win32 WinEvent hook (EVENT_OBJECT_SHOW and
EVENT_SYSTEM_FOREGROUND) rather than polling, so a window is acted on as it
appears instead of up to a poll interval later. The pure decision logic
(``is_console_window``, ``wants_user_input``, ``decide_action``) is importable
and testable on any platform; the Win32 plumbing only runs on Windows.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import time
from ctypes import wintypes as wt

try:
    import psutil
except Exception:  # pragma: no cover - psutil is a runtime dependency
    psutil = None

from . import store

# Window classes used by console hosts and terminals.
CONSOLE_CLASSES = {
    "consolewindowclass",            # classic conhost / cmd / powershell / python console
    "cascadia_hosting_window_class",  # Windows Terminal
    "pseudoconsolewindow",           # ConPTY pseudo console
}
# Processes that are terminals or console hosts even if the class check misses.
TERMINAL_PROCESSES = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "conhost.exe",
    "windowsterminal.exe", "openconsole.exe", "wt.exe",
}
# A command line carrying any of these runs a command and exits: non interactive.
NONINTERACTIVE_FLAGS = ("-command", "-c", "-encodedcommand", "-enc", "-ec", "/c")
SCRIPT_SUFFIXES = (".ps1", ".py", ".pyw", ".bat", ".cmd", ".vbs", ".js")
INTERACTIVE_SHELLS = {"powershell", "pwsh", "cmd", "bash", "wsl", "python", "py",
                      "windowsterminal", "wt", "openconsole"}

# Win32 constants.
EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_OBJECT_SHOW = 0x8002
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
OBJID_WINDOW = 0
SW_HIDE = 0
WM_QUIT = 0x0012
SWP_NOACTIVATE = 0x0010
SWP_NOZORDER = 0x0004
SWP_NOOWNERZORDER = 0x0200
SWP_ASYNCWINDOWPOS = 0x4000

LOG_PATH = store.DATA_DIR / "terminal-guard.jsonl"
LOG_MAX_BYTES = 512 * 1024


# --------------------------------------------------------------------------- #
# Pure decision logic (platform independent, unit tested).
# --------------------------------------------------------------------------- #
def is_console_window(class_name: str, process_name: str) -> bool:
    """True when a window belongs to a terminal or console host."""
    cls = (class_name or "").strip().lower()
    proc = (process_name or "").strip().lower()
    return cls in CONSOLE_CLASSES or proc in TERMINAL_PROCESSES


def wants_user_input(process_name: str, args) -> bool:
    """Heuristic: does this terminal look like it is waiting for the user?

    A terminal launched to run a command or a script (``-Command``, ``/c``, a
    ``.ps1``/``.py`` argument) runs and exits, so it is safe to hide. A bare
    shell, or ``cmd /k``, stays open for interaction, so it should be routed to
    a side display rather than hidden, to avoid swallowing input. Unknown
    console flashers default to non interactive (hide), which is the user's
    primary complaint.
    """
    low = [str(a).lower() for a in (args or [])]
    if any(flag in low for flag in NONINTERACTIVE_FLAGS):
        return False
    if any(a.endswith(SCRIPT_SUFFIXES) for a in low):
        return False
    if "/k" in low:
        return True
    name = (process_name or "").strip().lower()
    if name.endswith(".exe"):
        name = name[:-4]
    if name in INTERACTIVE_SHELLS and not low:
        return True
    return False


def decide_action(is_terminal: bool, input_wanted: bool, has_side_display: bool) -> str:
    """Return one of: ignore, hide, side_display, leave_visible_logged."""
    if not is_terminal:
        return "ignore"
    if input_wanted:
        return "side_display" if has_side_display else "leave_visible_logged"
    return "hide"


# --------------------------------------------------------------------------- #
# Win32 guard.
# --------------------------------------------------------------------------- #
_WINEVENTPROC = ctypes.WINFUNCTYPE(
    None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD
)


class TerminalGuardWatch:
    """Event driven console window guard. Mirrors the start/stop lifecycle of
    the other PC Optimizer background watches."""

    def __init__(self, preference="auto", enabled=True):
        self.preference = preference
        self.enabled = enabled
        self._running = False
        self._thread = None
        self._thread_id = None
        self._hooks = []
        self._proc = None  # keep a reference so the callback is not garbage collected
        self._u = None
        self._k = None
        self._own_pid = os.getpid()
        self._mutex = None
        self._status = None
        self._seen = {}
        self._log_lock = threading.Lock()
        self.stats = {"observed": 0, "hidden": 0, "routed": 0, "left_visible": 0}

    # -- lifecycle -------------------------------------------------------- #
    def start(self):
        if self._running or os.name != "nt":
            return self
        # Single guard across the tray, the headless controller and any standalone
        # launch: the first to take the named mutex hooks; the rest no-op.
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
        k.CreateMutexW.restype = wt.HANDLE
        k.CloseHandle.argtypes = [wt.HANDLE]
        k.CloseHandle.restype = wt.BOOL
        handle = k.CreateMutexW(None, False, "Local\\PCOptimizerTerminalGuard")
        if not handle or ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            if handle:
                k.CloseHandle(handle)
            self._status = "managed_by_existing_guard"
            return self
        self._mutex = (k, handle)
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="TerminalGuard")
        self._thread.start()
        return self

    def stop(self):
        self._running = False
        if self._thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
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

    def is_alive(self):
        return bool(self._running and self._thread and self._thread.is_alive())

    # -- message loop ----------------------------------------------------- #
    def _run(self):
        self._u = ctypes.WinDLL("user32", use_last_error=True)
        self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        self._u.SetWinEventHook.restype = wt.HANDLE
        self._u.SetWinEventHook.argtypes = [
            wt.DWORD, wt.DWORD, wt.HMODULE, _WINEVENTPROC,
            wt.DWORD, wt.DWORD, wt.DWORD,
        ]
        self._u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        self._u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        self._u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        self._u.GetWindowThreadProcessId.restype = wt.DWORD
        self._u.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
        self._u.SetWindowPos.argtypes = [
            wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wt.UINT,
        ]
        self._u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]

        self._thread_id = self._k.GetCurrentThreadId()
        self._proc = _WINEVENTPROC(self._on_event)
        for event in (EVENT_OBJECT_SHOW, EVENT_SYSTEM_FOREGROUND):
            handle = self._u.SetWinEventHook(
                event, event, None, self._proc, 0, 0,
                WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS,
            )
            if handle:
                self._hooks.append(handle)
        if not self._hooks:
            self._running = False
            return

        msg = wt.MSG()
        get_message = self._u.GetMessageW
        get_message.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
        while self._running and get_message(ctypes.byref(msg), 0, 0, 0) > 0:
            self._u.TranslateMessage(ctypes.byref(msg))
            self._u.DispatchMessageW(ctypes.byref(msg))

        for handle in self._hooks:
            try:
                self._u.UnhookWinEvent(handle)
            except Exception:
                pass
        self._hooks = []

    # -- event handling --------------------------------------------------- #
    def _on_event(self, hook, event, hwnd, id_object, id_child, thread_id, event_time):
        if not self.enabled or not hwnd or id_object != OBJID_WINDOW or id_child != 0:
            return
        try:
            self._handle_window(int(hwnd))
        except Exception:
            # The guard must never crash the host; a failed decision is logged
            # only when we have enough context, otherwise it is swallowed.
            pass

    def _handle_window(self, hwnd):
        class_name = self._class_name(hwnd)
        pid = self._pid(hwnd)
        if pid == self._own_pid:
            return
        proc_name, args = self._process(pid)
        if not is_console_window(class_name, proc_name):
            return
        # Debounce repeated SHOW/FOREGROUND events for the same window.
        now = time.time()
        if now - self._seen.get(hwnd, 0) < 1.0:
            return
        self._seen[hwnd] = now
        if len(self._seen) > 256:
            self._seen = {h: t for h, t in self._seen.items() if now - t < 10}

        input_wanted = wants_user_input(proc_name, args)
        side = self._side_display()
        action = decide_action(True, input_wanted, side is not None)
        result = self._apply(hwnd, action, side)
        self.stats["observed"] += 1
        if result == "hide":
            self.stats["hidden"] += 1
        elif result == "side_display":
            self.stats["routed"] += 1
        else:
            self.stats["left_visible"] += 1
        self._log({
            "epoch": now,
            "pid": pid,
            "process": proc_name,
            "class": class_name,
            "title": self._title(hwnd),
            "wants_input": input_wanted,
            "action": result,
        })

    def _apply(self, hwnd, action, side):
        if action == "hide":
            self._u.ShowWindow(hwnd, SW_HIDE)
            return "hide"
        if action == "side_display" and side is not None:
            from . import screen_protection as sp
            rect = wt.RECT()
            if self._u.GetWindowRect(hwnd, ctypes.byref(rect)):
                w, h = rect.right - rect.left, rect.bottom - rect.top
            else:
                w, h = 900, 500
            target = sp.placed_rect(side, w, h)
            self._u.SetWindowPos(
                hwnd, 0, target[0], target[1], target[2] - target[0], target[3] - target[1],
                SWP_NOACTIVATE | SWP_NOZORDER | SWP_NOOWNERZORDER | SWP_ASYNCWINDOWPOS,
            )
            return "side_display"
        return "leave_visible_logged"

    # -- helpers ---------------------------------------------------------- #
    def _side_display(self):
        try:
            from . import display_manager, screen_protection as sp
            return sp.select_side(display_manager.get_all_monitors(), self.preference)
        except Exception:
            return None

    def _class_name(self, hwnd):
        buf = ctypes.create_unicode_buffer(128)
        self._u.GetClassNameW(hwnd, buf, 128)
        return buf.value

    def _title(self, hwnd):
        buf = ctypes.create_unicode_buffer(256)
        self._u.GetWindowTextW(hwnd, buf, 256)
        return buf.value

    def _pid(self, hwnd):
        pid = wt.DWORD()
        self._u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def _process(self, pid):
        if psutil is None or not pid:
            return "", []
        try:
            p = psutil.Process(pid)
            name = p.name()
            # A console host reflects the hosted shell; look at the real child/parent.
            if name.lower() == "conhost.exe":
                try:
                    kids = p.children()
                    if kids:
                        p = kids[0]
                        name = p.name()
                except psutil.Error:
                    pass
            return name, (p.cmdline()[1:] if p.cmdline() else [])
        except psutil.Error:
            return "", []

    def _log(self, record):
        with self._log_lock:
            try:
                store.DATA_DIR.mkdir(parents=True, exist_ok=True)
                if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
                    tail = LOG_PATH.read_text(encoding="utf-8").splitlines()[-2000:]
                    LOG_PATH.write_text("\n".join(tail) + "\n", encoding="utf-8")
                with LOG_PATH.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError:
                pass
