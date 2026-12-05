"""Read only per process game state for benchmark correlation.

Windows GDI and USER counts come from public process query APIs. This module never
reads game memory, injects code, changes a window, or terminates a process.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
import sys
import time
from pathlib import Path
from typing import Any

import psutil

from . import low_level
from .gmod_runtime import image_architecture

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class ProcessExitObserver:
    """Keep a query handle so an observed exit code survives process removal."""
    def __init__(self, pid):
        self.handle = None
        self.code = None
        if sys.platform != 'win32':
            return
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel.WaitForSingleObject.restype = wintypes.DWORD
        self.kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        self.kernel.GetExitCodeProcess.restype = wintypes.BOOL
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.kernel.OpenProcess(0x100000 | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid)

    def read(self):
        if self.handle and self.kernel.WaitForSingleObject(self.handle, 0) == 0:
            code = wintypes.DWORD()
            if self.kernel.GetExitCodeProcess(self.handle, ctypes.byref(code)):
                self.code = code.value
            self.close()
        return self.code

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None

    def __del__(self):
        self.close()


def _windows_resources(pid: int) -> dict[str, Any]:
    """Return GDI, USER, and visible window state without retaining a process handle."""
    if sys.platform != "win32":
        return {"gdi_objects": None, "user_objects": None, "visible_windows": None, "window_responding": None}
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    user32.GetGuiResources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    user32.GetGuiResources.restype = wintypes.DWORD
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsHungAppWindow.argtypes = [wintypes.HWND]
    user32.IsHungAppWindow.restype = wintypes.BOOL
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return {"gdi_objects": None, "user_objects": None, "visible_windows": None, "window_responding": None,
                "resource_error": ctypes.get_last_error()}
    try:
        gdi = user32.GetGuiResources(handle, 0)
        user = user32.GetGuiResources(handle, 1)
    finally:
        kernel32.CloseHandle(handle)

    windows: list[int] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def visit(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            windows.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    hung = [hwnd for hwnd in windows if user32.IsHungAppWindow(hwnd)]
    foreground_pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(foreground_pid))
    return {
        "gdi_objects": int(gdi),
        "user_objects": int(user),
        "visible_windows": len(windows),
        "window_responding": not hung if windows else None,
        "hung_windows": len(hung),
        "window_foreground": foreground_pid.value == pid,
        "window_minimized": all(user32.IsIconic(hwnd) for hwnd in windows) if windows else None,
    }


class GameStateSampler:
    """Sample one process identity at low frequency and retain no private content."""

    def __init__(self, pid: int):
        self.pid = int(pid)
        self._process = psutil.Process(self.pid)
        self._created = self._process.create_time()
        self._executable = self._process.exe()
        self._exit = ProcessExitObserver(self.pid)
        self._previous_threads = None
        self._thread_sample_at = None

    def _thread_load(self):
        try:
            current = {thread.id: thread.user_time + thread.system_time for thread in self._process.threads()}
            now = time.monotonic()
            previous, sampled = self._previous_threads, self._thread_sample_at
            self._previous_threads, self._thread_sample_at = current, now
            if previous is None or sampled is None or now <= sampled:
                return {"busiest_thread_cpu_pct": None, "game_cpu_core_equivalents": None, "top_threads": []}
            elapsed = now - sampled
            percentages = [max(0, (used - previous[key]) * 100 / elapsed)
                           for key, used in current.items() if key in previous and used >= previous[key]]
            top = sorted([{"id": key, "cpu_pct": round(min(100, max(0, (used - previous[key]) * 100 / elapsed)), 1)}
                          for key, used in current.items() if key in previous and used >= previous[key]],
                         key=lambda row: row["cpu_pct"], reverse=True)[:8]
            return {"busiest_thread_cpu_pct": round(min(100, max(percentages)), 1) if percentages else None,
                    "game_cpu_core_equivalents": round(sum(percentages) / 100, 2) if percentages else None,
                    "top_threads": top}
        except (psutil.Error, OSError):
            return {"busiest_thread_cpu_pct": None, "game_cpu_core_equivalents": None, "top_threads": []}

    def snapshot(self) -> dict[str, Any]:
        base = {
            "timestamp": datetime.now().astimezone().isoformat(),
            "game_pid": self.pid,
            "process_started": self._created,
            "exit_code": self._exit.read(),
            "logical_processors": psutil.cpu_count(logical=True),
            "physical_cores": psutil.cpu_count(logical=False),
            "process_name": Path(self._executable).name[:260],
            "image_bits": image_architecture(self._executable),
            "observed_monotonic": time.monotonic(),
            "process_age_seconds": round(max(0,time.time()-self._created),2),
        }
        try:
            if not self._process.is_running() or self._process.create_time() != self._created:
                return {**base, "process_status": "exited"}
            memory = self._process.memory_info()
            result = {
                **base,
                "process_status": self._process.status(),
                "process_rss_mb": round(memory.rss / 2**20, 2),
                "process_vms_mb": round(memory.vms / 2**20, 2),
                "process_threads": self._process.num_threads(),
                "process_handles": self._process.num_handles() if hasattr(self._process, "num_handles") else None,
                "cpu_priority": low_level.get_cpu_priority(self.pid),
                "memory_priority": low_level.get_memory_priority(self.pid),
            }
            result.update(_windows_resources(self.pid))
            result.update(self._thread_load())
            return result
        except psutil.NoSuchProcess:
            return {**base, "process_status": "exited"}
        except (psutil.Error, OSError) as exc:
            return {**base, "process_status": "unavailable", "state_error": type(exc).__name__}


def summarize_game_states(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize resource maxima and hang observations without claiming causation."""
    def maximum(key):
        values = [row.get(key) for row in rows if isinstance(row.get(key), (int, float))]
        return max(values) if values else None

    responding = [row.get("window_responding") for row in rows if isinstance(row.get("window_responding"), bool)]
    states = [row for row in rows if row.get("process_status") not in (None, "exited")]
    return {
        "samples": len(rows),
        "image_bits": next((row.get("image_bits") for row in rows if row.get("image_bits")), None),
        "max_gdi_objects": maximum("gdi_objects"),
        "max_user_objects": maximum("user_objects"),
        "max_process_handles": maximum("process_handles"),
        "max_process_rss_mb": maximum("process_rss_mb"),
        "max_process_vms_mb": maximum("process_vms_mb"),
        "hung_observations": responding.count(False),
        "responding_observations": responding.count(True),
        "gdi_growth": (states[-1].get("gdi_objects") - states[0].get("gdi_objects"))
        if len(states) > 1 and isinstance(states[-1].get("gdi_objects"), int) and isinstance(states[0].get("gdi_objects"), int)
        else None,
        "interpretation": "Process resource and window observations support correlation, not proof of a hang root cause.",
    }
