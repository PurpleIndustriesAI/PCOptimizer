"""Side Display Window Placement & Gaming Protection Engine.

Ensures that new applications, auxiliary utilities, and PC Optimizer's own windows
open automatically on a side display (secondary monitor) rather than the main display,
especially during gaming sessions, keeping the main monitor dedicated to the game.

Multi-monitor topology discovery:
- Primary Gaming Display (e.g. DISPLAY1 at 1920x1080)
- Portrait / Landscape Side Displays (e.g. DISPLAY2 at Right, DISPLAY5 at Left)
"""

import ctypes
from ctypes import wintypes
import logging
import os
import platform
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

log = logging.getLogger(__name__)

# Win32 Constants
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040

SW_RESTORE = 9
SW_SHOW = 5

MONITOR_DEFAULTTONEAREST = 2
MONITORINFOF_PRIMARY = 1

# System processes whose windows should never be routed
PROTECTED_WINDOW_PROCESSES = {
    "explorer.exe",
    "dwm.exe",
    "shellexperiencehost.exe",
    "startmenuexperiencehost.exe",
    "searchhost.exe",
    "searchapp.exe",
    "textinputhost.exe",
    "lockapp.exe",
    "taskmgr.exe",
    "systemsettings.exe",
    "applicationframehost.exe",
}

# Window titles/classes to ignore
IGNORED_WINDOW_TITLES = {
    "",
    "Program Manager",
    "Windows Input Experience",
    "Task Switching",
    "Snap Assist",
}


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class MONITORINFOEX(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class DisplayMonitor:
    """Represents a connected physical monitor and its desktop working area."""

    def __init__(
        self,
        device: str,
        primary: bool,
        left: int,
        top: int,
        right: int,
        bottom: int,
        work_left: int,
        work_top: int,
        work_right: int,
        work_bottom: int,
    ):
        self.device = device
        self.primary = primary
        self.left = left
        self.top = top
        self.right = right
        self.bottom = bottom
        self.work_left = work_left
        self.work_top = work_top
        self.work_right = work_right
        self.work_bottom = work_bottom

        self.width = right - left
        self.height = bottom - top
        self.work_width = work_right - work_left
        self.work_height = work_bottom - work_top
        self.is_portrait = self.work_height > self.work_width

        # Position classification relative to origin (0, 0)
        if self.primary:
            self.position_name = "Main Display (Gaming)"
        elif self.work_left >= 1920:
            self.position_name = "Side Right Display"
        elif self.work_right <= 0:
            self.position_name = "Side Left Display"
        else:
            self.position_name = "Side Display"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "device": self.device,
            "primary": self.primary,
            "position_name": self.position_name,
            "is_portrait": self.is_portrait,
            "resolution": f"{self.width}x{self.height}",
            "working_area": f"{self.work_width}x{self.work_height}",
            "bounds": {"left": self.left, "top": self.top, "right": self.right, "bottom": self.bottom},
            "work_bounds": {
                "left": self.work_left,
                "top": self.work_top,
                "right": self.work_right,
                "bottom": self.work_bottom,
            },
        }

    def __repr__(self) -> str:
        return f"<DisplayMonitor {self.device} ({self.position_name}) {self.work_width}x{self.work_height} at ({self.work_left},{self.work_top})>"


def get_all_monitors() -> List[DisplayMonitor]:
    """Discover all active monitors and their working areas (excluding taskbars)."""
    monitors: List[DisplayMonitor] = []

    if sys.platform != "win32":
        # Fallback for Linux / macOS non-Win32 environments
        try:
            import tkinter as tk
            root = tk._default_root
            if not root:
                root = tk.Tk()
                root.withdraw()
            w = root.winfo_screenwidth()
            h = root.winfo_screenheight()
            monitors.append(
                DisplayMonitor("DISPLAY_DEFAULT", True, 0, 0, w, h, 0, 0, w, h - 40)
            )
        except Exception:
            monitors.append(
                DisplayMonitor("DISPLAY_FALLBACK", True, 0, 0, 1920, 1080, 0, 0, 1920, 1040)
            )
        return monitors

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFOEX)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(RECT), ctypes.c_void_p, wintypes.LPARAM]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL

    def _monitor_enum_callback(hMonitor, hdcMonitor, lprcMonitor, dwData):
        mi = MONITORINFOEX()
        mi.cbSize = ctypes.sizeof(MONITORINFOEX)
        if user32.GetMonitorInfoW(hMonitor, ctypes.byref(mi)):
            is_primary = bool(mi.dwFlags & MONITORINFOF_PRIMARY)
            mon = DisplayMonitor(
                device=mi.szDevice,
                primary=is_primary,
                left=mi.rcMonitor.left,
                top=mi.rcMonitor.top,
                right=mi.rcMonitor.right,
                bottom=mi.rcMonitor.bottom,
                work_left=mi.rcWork.left,
                work_top=mi.rcWork.top,
                work_right=mi.rcWork.right,
                work_bottom=mi.rcWork.bottom,
            )
            monitors.append(mon)
        return True

    MonitorEnumProc = ctypes.WINFUNCTYPE(
        ctypes.c_bool, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM
    )

    user32.EnumDisplayMonitors(None, None, MonitorEnumProc(_monitor_enum_callback), 0)

    # Sort: Primary first, then by X position from left to right
    monitors.sort(key=lambda m: (not m.primary, m.work_left))
    return monitors


def get_primary_monitor() -> DisplayMonitor:
    """Return the primary (main gaming) monitor."""
    for m in get_all_monitors():
        if m.primary:
            return m
    return DisplayMonitor("DISPLAY_MAIN", True, 0, 0, 1920, 1080, 0, 0, 1920, 1032)


def get_side_monitors() -> List[DisplayMonitor]:
    """Return all non-primary (side) monitors."""
    return [m for m in get_all_monitors() if not m.primary]


def get_preferred_side_display(preference: str = "auto") -> DisplayMonitor:
    """Select the preferred side display based on user preference ('auto', 'right', 'left', or device).
    
    If no secondary monitor exists, safely falls back to the primary display.
    """
    sides = get_side_monitors()
    if not sides:
        return get_primary_monitor()

    pref_lower = (preference or "auto").lower()

    if pref_lower in ("right", "side_right", "display2"):
        for m in sides:
            if m.work_left >= 1920 or "right" in m.position_name.lower():
                return m
    elif pref_lower in ("left", "side_left", "display5"):
        for m in sides:
            if m.work_right <= 0 or "left" in m.position_name.lower():
                return m

    # "auto" or specific device name
    for m in sides:
        if m.device.lower() == pref_lower:
            return m

    # Auto default: prefer right-hand side display if available, else first side display
    for m in sides:
        if m.work_left >= 1920:
            return m
    return sides[0]


def calculate_side_display_geometry(
    desired_width: int,
    desired_height: int,
    preference: str = "auto",
    margin: int = 20,
) -> Tuple[int, int, int, int, str]:
    """Calculate window width, height, X, and Y coordinates to center within the side display.
    
    Returns:
        (clamped_w, clamped_h, target_x, target_y, tk_geometry_string)
    """
    side = get_preferred_side_display(preference)

    # If the side monitor is portrait (or narrow), clamp width to fit comfortably
    max_w = max(400, side.work_width - (2 * margin))
    max_h = max(300, side.work_height - (2 * margin))

    w = min(desired_width, max_w)
    h = min(desired_height, max_h)

    # Center horizontally and vertically within working area
    x = side.work_left + (side.work_width - w) // 2
    y = side.work_top + (side.work_height - h) // 2

    # Format Tkinter geometry string (supports negative offsets)
    x_str = f"+{x}" if x >= 0 else f"+{x}"
    y_str = f"+{y}" if y >= 0 else f"+{y}"
    geom_str = f"{w}x{h}{x_str}{y_str}"

    return (w, h, x, y, geom_str)


def position_tk_window_on_side_display(
    win: Any,
    desired_width: int,
    desired_height: int,
    preference: str = "auto",
    margin: int = 20,
) -> Tuple[int, int, int, int, str]:
    """Position a Tk or Toplevel window centered on the preferred side display."""
    w, h, x, y, geom_str = calculate_side_display_geometry(
        desired_width, desired_height, preference=preference, margin=margin
    )
    try:
        win.geometry(geom_str)
        # Ensure minsize does not exceed the side display bounds
        min_w = min(w, 800)
        min_h = min(h, 500)
        win.minsize(min_w, min_h)
    except Exception as exc:
        log.debug("Could not set Tk window geometry '%s': %s", geom_str, exc)
    return (w, h, x, y, geom_str)


def move_hwnd_to_side_display(hwnd, preference="auto", target_w=None, target_h=None,
                              expected_pid=None):
    """Move only a verified background window; never restore or focus it."""
    if sys.platform != "win32":return False,"Window movement requires Windows"
    from .screen_protection import NativeWindows, select_side, PROTECTED
    from .game_booster import is_game_process
    import psutil
    try:
        api=NativeWindows();identity=api.identity(hwnd)
        if expected_pid is not None and identity[0]!=expected_pid:return False,"Window owner changed"
        if identity[2] in PROTECTED or is_game_process(identity[2],identity[3]):return False,"Protected window"
        side=select_side(get_all_monitors(),preference)
        if side is None:return False,"No secondary display; placement deferred"
        row={"hwnd":hwnd,"pid":identity[0],"identity":identity}
        return api.move(row,side)
    except (OSError,psutil.Error) as exc:return False,type(exc).__name__


def get_desktop_windows() -> List[Dict[str, Any]]:
    """Enumerate all visible top-level application windows across the interactive desktop."""
    windows: List[Dict[str, Any]] = []
    if sys.platform != "win32":
        return windows

    user32 = ctypes.windll.user32
    h_desk = user32.OpenDesktopW("default", 0, False, 0x01FF)
    if not h_desk:
        # Fallback to current desktop
        h_desk = None

    def _enum_proc(hwnd, lParam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True

        buff = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buff, length + 1)
        title = buff.value.strip()
        if not title or title in IGNORED_WINDOW_TITLES:
            return True

        r = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        w = r.right - r.left
        h = r.bottom - r.top
        if w < 60 or h < 60:
            return True

        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))

        proc_name = ""
        try:
            import psutil
            p = psutil.Process(pid.value)
            proc_name = p.name()
        except Exception:
            pass

        windows.append({
            "hwnd": hwnd,
            "pid": pid.value,
            "title": title,
            "process": proc_name.lower(),
            "rect": (r.left, r.top, r.right, r.bottom),
            "width": w,
            "height": h,
        })
        return True

    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    if h_desk:
        user32.EnumDesktopWindows(h_desk, EnumProc(_enum_proc), 0)
        user32.CloseDesktop(h_desk)
    else:
        user32.EnumWindows(EnumProc(_enum_proc), 0)

    return windows


from .screen_protection import SideDisplayGuard


class SideDisplayRouter(SideDisplayGuard):
    """Place eligible background windows on a verified secondary display."""
    pass
