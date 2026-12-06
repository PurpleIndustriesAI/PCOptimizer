"""Terminal and console window guard.

A console window that steals focus from the main (gaming) display is hidden or
routed to a side display the instant it takes the foreground, logged, and
remembered so it can be reopened on demand. Background daemon consoles that
never take the foreground are left completely alone.

Detection is event driven through a Win32 WinEvent hook (EVENT_OBJECT_SHOW and
EVENT_SYSTEM_FOREGROUND) rather than polling. The guard only acts on a console
that is the foreground window at the moment of the event, so it targets exactly
the flashers that disrupt the user and never touches hidden background services.

The guard can be toggled live through the ``terminal_guard_enabled`` setting.
Every console it hides is persisted so ``restore`` reopens only what the guard
hid, never other applications' intentionally hidden consoles.

The pure decision logic (``is_console_window``, ``wants_user_input``,
``decide_action``) is importable and testable on any platform; the Win32
plumbing only runs on Windows.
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
SW_MINIMIZE = 6
SW_SHOWNA = 8          # show without activating (never steal focus on restore)
WM_QUIT = 0x0012
SWP_NOACTIVATE = 0x0010
SWP_NOZORDER = 0x0004
SWP_NOOWNERZORDER = 0x0200
SWP_ASYNCWINDOWPOS = 0x4000

# Settings keys (the preference is shared with the side display router).
SETTING_ENABLED = "terminal_guard_enabled"
SETTING_PREFERENCE = "side_display_preference"
REFRESH_SECONDS = 2.0

LOG_PATH = store.DATA_DIR / "terminal-guard.jsonl"
LOG_MAX_BYTES = 512 * 1024
# Windows the guard hid, persisted so the CLI (a separate process) can reopen
# only these, never other applications' intentionally hidden consoles.
HIDDEN_PATH = store.DATA_DIR / "terminal-guard-hidden.json"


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

    A terminal launched to run a command or a script runs and exits, so it is
    safe to hide. A bare shell, or ``cmd /k``, stays open for interaction, so it
    is routed to a side display rather than hidden, to avoid swallowing input.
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
# Win32 primitives shared by the guard and the restore helper.
# --------------------------------------------------------------------------- #
def _user32():
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u.IsWindow.argtypes = [wt.HWND]
    u.IsWindowVisible.argtypes = [wt.HWND]
    u.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    u.GetForegroundWindow.restype = wt.HWND
    u.GetForegroundWindow.argtypes = []
    u.SetForegroundWindow.argtypes = [wt.HWND]
    u.SetForegroundWindow.restype = wt.BOOL
    u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    u.GetWindowThreadProcessId.restype = wt.DWORD
    u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, wt.UINT]
    u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    return u


def _class_name(u, hwnd):
    buf = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(hwnd, buf, 128)
    return buf.value


def _route_to_side(u, hwnd, side):
    from . import screen_protection as sp
    rect = wt.RECT()
    if u.GetWindowRect(hwnd, ctypes.byref(rect)):
        w, h = rect.right - rect.left, rect.bottom - rect.top
    else:
        w, h = 900, 500
    target = sp.placed_rect(side, w, h)
    u.SetWindowPos(hwnd, 0, target[0], target[1], target[2] - target[0], target[3] - target[1],
                   SWP_NOACTIVATE | SWP_NOZORDER | SWP_NOOWNERZORDER | SWP_ASYNCWINDOWPOS)


def _side_display(preference="auto"):
    try:
        from . import display_manager, screen_protection as sp
        return sp.select_side(display_manager.get_all_monitors(), preference)
    except Exception:
        return None


def _read_hidden():
    try:
        return json.loads(HIDDEN_PATH.read_text(encoding="utf-8")) if HIDDEN_PATH.exists() else []
    except (OSError, ValueError):
        return []


def restore_hidden_consoles(preference="auto") -> int:
    """Reopen only the consoles the guard hid (from the persisted list), shown
    without activation and routed to a side display. Callable from any process.
    Returns the number reopened and clears the persisted list."""
    if os.name != "nt":
        return 0
    records = _read_hidden()
    if not records:
        return 0
    u = _user32()
    side = _side_display(preference)
    reopened = 0
    for rec in records:
        hwnd = rec.get("hwnd")
        try:
            if hwnd and u.IsWindow(hwnd) and not u.IsWindowVisible(hwnd):
                if _class_name(u, hwnd).strip().lower() in CONSOLE_CLASSES:
                    u.ShowWindow(hwnd, SW_SHOWNA)
                    if side is not None:
                        _route_to_side(u, hwnd, side)
                    reopened += 1
        except Exception:
            pass
    try:
        HIDDEN_PATH.write_text("[]", encoding="utf-8")
    except OSError:
        pass
    return reopened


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
        self._refresh_thread = None
        self._thread_id = None
        self._hooks = []
        self._proc = None  # keep a reference so the callback is not garbage collected
        self._u = None
        self._k = None
        self._own_pid = os.getpid()
        self._mutex = None
        self._status = None
        self._seen_observed = {}
        self._seen_acted = {}
        self._last_non_terminal_hwnd = 0
        self._hidden = {}  # hwnd -> {epoch, pid, process, title}
        self._lock = threading.Lock()
        self._log_lock = threading.Lock()
        self.stats = {"observed": 0, "hidden": 0, "routed": 0, "left_visible": 0, "restored": 0}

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
        self._load_settings()
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="TerminalGuard")
        self._thread.start()
        self._refresh_thread = threading.Thread(target=self._refresh_loop, daemon=True,
                                                 name="TerminalGuardRefresh")
        self._refresh_thread.start()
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

    # -- settings and periodic upkeep ------------------------------------- #
    def _load_settings(self):
        try:
            s = store.load_settings()
            self.enabled = bool(s.get(SETTING_ENABLED, self.enabled))
            self.preference = s.get(SETTING_PREFERENCE, self.preference)
        except (OSError, ValueError):
            pass

    def _refresh_loop(self):
        while self._running:
            time.sleep(REFRESH_SECONDS)
            if not self._running:
                break
            self._load_settings()
            self._prune_hidden()

    def _prune_hidden(self):
        """Drop only windows that have closed, keeping the restore list accurate
        for windows still hidden. A window shown again is left in the list and
        simply skipped by restore (it checks visibility), which avoids dropping a
        window during a transient re-show. Never reopens anything on its own."""
        if not self._u:
            return
        changed = False
        with self._lock:
            for hwnd in list(self._hidden):
                try:
                    if not self._u.IsWindow(hwnd):
                        self._hidden.pop(hwnd, None)
                        changed = True
                except Exception:
                    self._hidden.pop(hwnd, None)
                    changed = True
        if changed:
            self._persist_hidden()

    def restore_all(self) -> int:
        """Reopen every window this guard hid that is still alive."""
        count = restore_hidden_consoles(self.preference)
        with self._lock:
            self._hidden.clear()
        self.stats["restored"] += count
        return count

    def _persist_hidden(self):
        try:
            with self._lock:
                data = [{"hwnd": h, "pid": r.get("pid"), "title": r.get("title"),
                         "epoch": r.get("epoch")} for h, r in self._hidden.items()]
            store.DATA_DIR.mkdir(parents=True, exist_ok=True)
            HIDDEN_PATH.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass

    # -- message loop ----------------------------------------------------- #
    def _run(self):
        self._u = _user32()
        self._u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        self._u.SetWinEventHook.restype = wt.HANDLE
        self._u.SetWinEventHook.argtypes = [
            wt.DWORD, wt.DWORD, wt.HMODULE, _WINEVENTPROC,
            wt.DWORD, wt.DWORD, wt.DWORD,
        ]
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
            self._handle_window(int(hwnd), int(event))
        except Exception:
            pass

    def _is_foreground(self, hwnd):
        try:
            return int(self._u.GetForegroundWindow() or 0) == hwnd
        except Exception:
            return False

    def _restore_previous_focus(self, exclude_hwnd):
        prev = self._last_non_terminal_hwnd
        if not prev or prev == exclude_hwnd:
            return
        try:
            if self._u.IsWindow(prev) and self._u.IsWindowVisible(prev):
                self._u.SetForegroundWindow(prev)
        except Exception:
            pass

    def _handle_window(self, hwnd, event=EVENT_OBJECT_SHOW):
        class_name = self._class_name(hwnd)
        pid = self._pid(hwnd)
        if pid == self._own_pid:
            return
        proc_name, args, parent_pid, parent_name = self._process(pid)
        if not is_console_window(class_name, proc_name):
            if event == EVENT_SYSTEM_FOREGROUND and self._u.IsWindowVisible(hwnd):
                self._last_non_terminal_hwnd = hwnd
            return
        now = time.time()
        is_fg = (event == EVENT_SYSTEM_FOREGROUND) or self._is_foreground(hwnd)
        # Never let an earlier EVENT_OBJECT_SHOW (fg=False) silence a subsequent
        # EVENT_SYSTEM_FOREGROUND (fg=True) milliseconds later when a terminal
        # actually steals focus.
        cache = self._seen_acted if is_fg else self._seen_observed
        if now - cache.get(hwnd, 0) < 1.0:
            return
        cache[hwnd] = now
        if len(cache) > 256:
            trimmed = {h: t for h, t in cache.items() if now - t < 10}
            if is_fg:
                self._seen_acted = trimmed
            else:
                self._seen_observed = trimmed

        input_wanted = wants_user_input(proc_name, args)
        cmdline_preview = " ".join(str(a) for a in args)[:200] if args else ""
        record = {
            "epoch": now,
            "pid": pid,
            "process": proc_name,
            "parent_pid": parent_pid,
            "parent_process": parent_name,
            "cmdline": cmdline_preview,
            "class": class_name,
            "title": self._title(hwnd),
        }
        self.stats["observed"] += 1
        # Every console launch is logged so the user can review all flashes, even
        # ones the guard does not act on. Only a visible console stealing focus
        # (or a visible Windows Terminal window popping onto the primary display)
        # is hidden/routed; hidden background daemon consoles are never touched.
        cls_low = (class_name or "").strip().lower()
        is_wt_top = cls_low == "cascadia_hosting_window_class" and bool(self._u.IsWindowVisible(hwnd))
        if not is_fg and not is_wt_top:
            self._log({**record, "wants_input": input_wanted, "action": "observed",
                       "foreground": False, "hwnd": int(hwnd)})
            return
        side = _side_display(self.preference)
        action = decide_action(True, input_wanted, side is not None)
        result = self._apply(hwnd, action, side, cls_low)
        if result == "hide":
            self._restore_previous_focus(hwnd)
            with self._lock:
                self._hidden[hwnd] = record
            self._persist_hidden()
            self.stats["hidden"] += 1
        elif result == "side_display":
            self.stats["routed"] += 1
        else:
            self.stats["left_visible"] += 1
        self._log({**record, "wants_input": input_wanted, "action": result,
                   "foreground": bool(is_fg), "hwnd": int(hwnd)})

    def _apply(self, hwnd, action, side, class_low=""):
        if action == "hide":
            # Move Windows Terminal off the primary display first and fall back
            # to SW_MINIMIZE if Cascadia resists SW_HIDE.
            if class_low == "cascadia_hosting_window_class" and side is not None:
                _route_to_side(self._u, hwnd, side)
            self._u.ShowWindow(hwnd, SW_HIDE)
            if class_low == "cascadia_hosting_window_class" and self._u.IsWindowVisible(hwnd):
                self._u.ShowWindow(hwnd, SW_MINIMIZE)
            return "hide"
        if action == "side_display" and side is not None:
            _route_to_side(self._u, hwnd, side)
            return "side_display"
        return "leave_visible_logged"

    # -- helpers ---------------------------------------------------------- #
    def _class_name(self, hwnd):
        return _class_name(self._u, hwnd)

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
            return "", [], 0, ""
        try:
            p = psutil.Process(pid)
            name = p.name()
            parent_pid = 0
            parent_name = ""
            try:
                par = p.parent()
                if par is not None:
                    parent_pid = par.pid
                    parent_name = par.name()
            except psutil.Error:
                pass
            if name.lower() == "conhost.exe":
                try:
                    kids = p.children()
                    if kids:
                        p = kids[0]
                        name = p.name()
                        par2 = p.parent()
                        if par2 is not None:
                            parent_pid = par2.pid
                            parent_name = par2.name()
                except psutil.Error:
                    pass
            return name, (p.cmdline()[1:] if p.cmdline() else []), parent_pid, parent_name
        except psutil.Error:
            return "", [], 0, ""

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


def set_enabled(value: bool) -> bool:
    """Persist the guard on/off toggle; the running guard picks it up live."""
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
