"""Resource-hog and spyware evasion detection (read-only).

Finds processes quietly consuming the machine and flags the classic cryptojacker
evasion signature: a high-CPU process that collapses to near zero the moment a
system monitor (Task Manager, Process Explorer, Process Hacker, Process Monitor,
perfmon, System Informer) opens, so it looks idle under inspection. See
docs/SECURITY_THREAT_WATCH.md.

Nothing is ever killed. Suspicious processes are scored and reported for the
owner to review. The pure decision logic is importable and tested on any
platform; the psutil/Win32 sampling runs where available.
"""
from __future__ import annotations

import time

try:
    import psutil
except Exception:  # pragma: no cover - psutil is a runtime dependency
    psutil = None

# System monitors whose presence an evasive miner watches for.
MONITORING_TOOLS = {
    "taskmgr.exe", "procexp.exe", "procexp64.exe", "processhacker.exe",
    "systeminformer.exe", "procmon.exe", "procmon64.exe", "perfmon.exe",
    "resmon.exe", "procexp64a.exe", "pe-sieve.exe", "pe-sieve64.exe",
}
# Processes that legitimately use heavy CPU; never flagged as hogs by name.
KNOWN_HEAVY_ALLOW = {
    "system", "system idle process", "memory compression", "dwm.exe",
    "msmpeng.exe", "msmpengcp.exe",  # Defender
}
# Staging paths that malware commonly runs from.
SUSPICIOUS_DIR_HINTS = (
    "\\appdata\\local\\temp\\", "\\windows\\temp\\", "\\temp\\",
    "\\users\\public\\", "\\$recycle", "\\perflogs\\",
)

HOG_CPU_PERCENT = 25.0        # sustained % of ONE logical core (100 = one full core)
EVASION_HIGH = 25.0           # was clearly busy
EVASION_LOW = 5.0             # then went near idle
MAX_SCAN_SECONDS = 20


# --------------------------------------------------------------------------- #
# Pure decision logic (platform independent, unit tested).
# --------------------------------------------------------------------------- #
def is_monitoring_tool(name: str) -> bool:
    return (name or "").strip().lower() in MONITORING_TOOLS


def active_monitor_names(names) -> list:
    """Which system monitors are currently running (they can mask evaders)."""
    return sorted({n.lower() for n in names if is_monitoring_tool(n)})


def is_sustained_hog(avg_cpu: float, threshold: float = HOG_CPU_PERCENT) -> bool:
    return float(avg_cpu or 0) >= threshold


def evasion_drop(cpu_before: float, cpu_after: float) -> bool:
    """A process that was busy and dropped to near idle (the monitor-open tell)."""
    return float(cpu_before or 0) >= EVASION_HIGH and float(cpu_after or 0) <= EVASION_LOW


def suspicion_score(info: dict):
    """Score a process and explain why. info keys: avg_cpu, peak_cpu, exe,
    no_window, evasion, name. Returns (score, reasons)."""
    score, reasons = 0, []
    name = (info.get("name") or "").strip().lower()
    if name in KNOWN_HEAVY_ALLOW:
        return 0, []
    avg = float(info.get("avg_cpu") or 0)
    if is_sustained_hog(avg):
        score += 2
        reasons.append(f"sustained high CPU ({avg:.0f}%)")
    if info.get("no_window") and avg >= HOG_CPU_PERCENT:
        score += 2
        reasons.append("high CPU with no visible window")
    path = (info.get("exe") or "").lower()
    if any(hint in path for hint in SUSPICIOUS_DIR_HINTS):
        score += 2
        reasons.append("runs from a temp or staging path")
    if not path:
        score += 1
        reasons.append("executable path is hidden")
    if info.get("evasion"):
        score += 3
        reasons.append("CPU collapses when a system monitor opens")
    return score, reasons


# --------------------------------------------------------------------------- #
# Evasion tracker: feed it samples over time; it reports the drop signature.
# --------------------------------------------------------------------------- #
class EvasionTracker:
    """Stateful detector for the 'goes to 0% when Task Manager opens' pattern.

    Feed update() periodic snapshots. When a monitoring tool first appears, each
    process's CPU from just before is compared to its CPU shortly after; a busy
    process that drops to near idle is reported as an evasion suspect.
    """

    def __init__(self):
        self._prev = {}            # pid -> cpu at last sample
        self._monitor_open = False
        self._pre_open = {}        # pid -> cpu captured just before a monitor opened

    def update(self, procs, monitor_open: bool):
        """procs: list of {pid, name, avg_cpu or cpu}. Returns evasion events."""
        now = {p["pid"]: float(p.get("avg_cpu", p.get("cpu", 0)) or 0) for p in procs}
        names = {p["pid"]: p.get("name", "") for p in procs}
        events = []
        if monitor_open and not self._monitor_open:
            # Monitor just opened: remember who was busy a moment ago.
            self._pre_open = dict(self._prev)
        elif monitor_open and self._monitor_open:
            for pid, before in self._pre_open.items():
                after = now.get(pid, 0)
                if evasion_drop(before, after):
                    events.append({"pid": pid, "name": names.get(pid, ""),
                                   "cpu_before": before, "cpu_after": after})
            self._pre_open = {}
        elif not monitor_open:
            self._pre_open = {}
        self._monitor_open = monitor_open
        self._prev = now
        return events


# --------------------------------------------------------------------------- #
# psutil / Win32 scanner.
# --------------------------------------------------------------------------- #
def _visible_window_pids():
    """PIDs owning a visible top-level window (best effort, Windows only)."""
    import sys
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes as wt
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u.IsWindowVisible.argtypes = [wt.HWND]
        pids = set()

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def visit(hwnd, _):
            if u.IsWindowVisible(hwnd):
                pid = wt.DWORD()
                u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                pids.add(int(pid.value))
            return True

        u.EnumWindows.argtypes = [ctypes.c_void_p, wt.LPARAM]
        u.EnumWindows(visit, 0)
        return pids
    except Exception:
        return None


def scan(seconds: float = 5.0, samples: int = 5):
    """Sample per-process CPU over a window and return suspicious processes
    sorted by score. Read-only; never kills."""
    if psutil is None:
        return {"error": "psutil unavailable", "suspects": [], "monitors_open": []}
    seconds = max(1.0, min(float(seconds), MAX_SCAN_SECONDS))
    samples = max(2, int(samples))
    interval = seconds / samples

    procs = {}
    for p in psutil.process_iter(["pid", "name", "exe"]):
        try:
            p.cpu_percent(None)       # prime the per-object baseline
            procs[p.pid] = {"proc": p, "name": p.info.get("name") or "",
                            "exe": p.info.get("exe") or "", "cpus": []}
        except psutil.Error:
            continue
    for _ in range(samples):
        time.sleep(interval)
        for pid, rec in list(procs.items()):
            try:
                # Reuse the SAME Process object so cpu_percent measures the delta
                # since the previous sample. Raw: 100 == one full logical core.
                rec["cpus"].append(rec["proc"].cpu_percent(None))
            except psutil.Error:
                procs.pop(pid, None)

    windowed = _visible_window_pids()
    monitors = active_monitor_names([r["name"] for r in procs.values()])
    suspects = []
    for pid, rec in procs.items():
        cpus = rec["cpus"]
        if not cpus:
            continue
        avg, peak = sum(cpus) / len(cpus), max(cpus)
        name = rec["name"]
        # Only actual resource hogs are reported; a path or hidden window on an
        # idle process is not a threat. Known-heavy system processes are excluded.
        if not is_sustained_hog(avg) or name.lower() in KNOWN_HEAVY_ALLOW:
            continue
        info = {"pid": pid, "name": name, "exe": rec["exe"], "avg_cpu": avg, "peak_cpu": peak,
                "no_window": windowed is not None and pid not in windowed}
        score, reasons = suspicion_score(info)
        suspects.append({"pid": pid, "name": name, "exe": rec["exe"],
                         "avg_cpu": round(avg, 1), "peak_cpu": round(peak, 1),
                         "score": score, "reasons": reasons})
    suspects.sort(key=lambda s: (-s["score"], -s["avg_cpu"]))
    result = {"suspects": suspects, "monitors_open": monitors, "sampled_seconds": seconds}
    if monitors:
        result["note"] = ("A system monitor is open; evasive miners may be hiding. "
                          "Close it and rescan to reveal them.")
    return result
