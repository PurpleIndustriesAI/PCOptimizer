"""Keep background CPU and disk hogs off the cores and the disk a game needs, while it runs.

29 Oct 21:03 to 21:14: a background PowerShell (already at BelowNormal priority) used a full
core for twelve minutes and the game drive sat at 99.7 % busy, and GMod hung. Priority alone
does not help on 12 logical CPUs: a low priority thread still runs whenever a core is free and
shares the game core's cache, SMT sibling and power budget.

So for any non-protected process that keeps using CPU (or disk) while a game runs, this module:

* confines it to the logical CPUs above RESERVED_LOGICAL (SetProcessDefaultCpuSets), which keeps
  physical cores 0 and 1 free for the game's main thread;
* turns on EcoQoS (SetProcessInformation ProcessPowerThrottling), so it runs at efficient clocks;
* drops its I/O priority to very low (NtSetInformationProcess ProcessIoPriority).

Everything is undone when the game exits or the process ends. Only processes the current user
can open are touched; protected, system, anti-cheat and game processes never are.
"""
import ctypes
import logging
import os
import sys
import time
from ctypes import wintypes
from typing import Callable, Dict, Iterable, List, Optional

log = logging.getLogger(__name__)

FIRST_CORE_LOGICAL = 2        # logical CPUs 0-1 = physical core 0 (reserved for games and OS)
RESERVED_LOGICAL = 4          # logical CPUs 0-3 = physical cores 0 and 1 (with SMT)
PINNED_LOGICAL = 3            # logical CPU 3 reserved for pinned apps (owner request, 26 Nov 2026)
PINNED_APPS: set = set()      # Discord moved to responsive_app_names (10 threads, cores 1..5) to avoid single-thread Electron starvation
HOG_CPU_PCT = 25.0            # % of one core, sustained
# A game using this many cores (The Mound: 6 to 9.7 of 12 threads) needs more than cores 0 and 1:
# background hogs then share only the last physical core, at a lower threshold.
WIDE_GAME_CORES = 4.0
WIDE_HOG_CPU_PCT = 15.0
WIDE_BACKGROUND_LOGICAL = 2
EXTREME_HOG_CPU_PCT = 200.0   # >= 2 full cores in one sample confines immediately (catches 60s burst hogs)
HOG_IO_BPS = 4 * 2**20        # 4 MB/s of I/O, sustained
SUSTAIN_SAMPLES = 2           # consecutive journal samples (5 s each)
NEVER_TOUCH = {"system", "idle", "registry", "memory compression", "secure system", "csrss", "smss", "wininit",
               "services", "lsass", "winlogon", "dwm", "audiodg", "msmpeng", "mpdefendercoreservice", "nissrv",
               "vgc", "vgk", "vgtray", "easyanticheat", "beservice", "steam", "steamwebhelper", "gameoverlayui",
               "nvcontainer", "nvdisplay.container", "explorer", "taskmgr", "ctfmon", "fontdrvhost",
               "sihost", "applicationframehost", "startmenuexperiencehost", "shellexperiencehost",
               "searchhost", "searchapp", "textinputhost", "runtimebroker", "rac", "remote-access-crew",
               "remoteaccesscoreclient", "reach renaissance", "project-reclaimer-client-v0.9.23",
               "project-reclaimer-client-v0.10.1", "project-reclaimer-dedicated-v0.10.1",
                "menu-overlay", "rr-voice", "rr-browser", "rr-master", "host-probe", "discord"}
PYTHON_NAMES = {"python", "pythonw"}
KNOWN_BACKGROUND_HOGS = {"chatgpt", "chatgpt classic", "onedrive", "searchindexer", "searchprotocolhost", "searchfilterhost"}


def _is_optimizer(pid: int) -> bool:
    """Python is fair game (agent tools used 3 cores during The Mound), except PC Optimizer itself."""
    try:
        import psutil
        return any("pc_optimizer" in part for part in psutil.Process(pid).cmdline())
    except Exception:
        return True  # unreadable: leave it alone

PROCESS_SET_LIMITED_INFORMATION = 0x2000
PROCESS_SET_INFORMATION = 0x0200
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1
PROCESS_INFORMATION_CLASS_POWER_THROTTLING = 4
NT_PROCESS_IO_PRIORITY = 33
IO_PRIORITY_VERY_LOW, IO_PRIORITY_NORMAL = 0, 2


class _PowerThrottling(ctypes.Structure):
    _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]


class Win32:
    """The four native calls, typed. Replaceable in tests."""

    def __init__(self):
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k, self.nt = k, ctypes.WinDLL("ntdll")
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.GetSystemCpuSetInformation.argtypes = [ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG),
                                                 wintypes.HANDLE, wintypes.ULONG]
        k.SetProcessDefaultCpuSets.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG), wintypes.ULONG]
        k.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
        k.GetProcessAffinityMask.restype = wintypes.BOOL
        k.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
        k.SetProcessAffinityMask.restype = wintypes.BOOL
        self.nt.NtSetInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG]
        self._first_core_count = FIRST_CORE_LOGICAL
        self._cpu_set_ids = self._read_cpu_set_ids()

    def _read_cpu_set_ids(self) -> List[int]:
        """CPU set IDs in logical processor order (SYSTEM_CPU_SET_INFORMATION records)."""
        size = wintypes.ULONG(0)
        self.k.GetSystemCpuSetInformation(None, 0, ctypes.byref(size), None, 0)
        buf = (ctypes.c_ubyte * size.value)()
        if not self.k.GetSystemCpuSetInformation(buf, size, ctypes.byref(size), None, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        ids, first_core_ids, offset = [], 0, 0
        first_core_idx = None
        while offset < size.value:
            record_size = int.from_bytes(bytes(buf[offset:offset + 4]), "little")
            cpu_id = int.from_bytes(bytes(buf[offset + 8:offset + 12]), "little")
            logical = buf[offset + 14]
            core_idx = buf[offset + 15]
            if first_core_idx is None:
                first_core_idx = core_idx
            if core_idx == first_core_idx:
                first_core_ids += 1
            ids.append((logical, cpu_id))
            offset += record_size
        if 0 < first_core_ids < len(ids):
            self._first_core_count = first_core_ids
        return [cpu_id for _, cpu_id in sorted(ids)]

    def non_first_core_cpu_set(self) -> List[int]:
        """Return all CPU set IDs excluding physical core 0 (reserved for games and the OS)."""
        count = getattr(self, "_first_core_count", FIRST_CORE_LOGICAL)
        if len(self._cpu_set_ids) <= count:
            return list(self._cpu_set_ids)
        return self._cpu_set_ids[count:]

    def background_cpu_set(self, wide: bool = False) -> List[int]:
        if wide:
            return self._cpu_set_ids[-WIDE_BACKGROUND_LOGICAL:]
        return self._cpu_set_ids[RESERVED_LOGICAL:]

    def open(self, pid: int) -> Optional[int]:
        return self.k.OpenProcess(PROCESS_SET_LIMITED_INFORMATION | PROCESS_SET_INFORMATION
                                  | PROCESS_QUERY_LIMITED_INFORMATION, False, pid) or None

    def close(self, handle: int) -> None:
        self.k.CloseHandle(handle)

    def set_cpu_sets(self, handle: int, ids: Optional[List[int]]) -> bool:
        if not ids:
            return bool(self.k.SetProcessDefaultCpuSets(handle, None, 0))
        arr = (wintypes.ULONG * len(ids))(*ids)
        return bool(self.k.SetProcessDefaultCpuSets(handle, arr, len(ids)))

    def exclude_first_core_affinity(self, handle: int) -> bool:
        """Clear logical CPUs 0 and 1 (Physical Core 0 SMT pair) from process affinity mask."""
        proc_mask = ctypes.c_size_t(0)
        sys_mask = ctypes.c_size_t(0)
        if not self.k.GetProcessAffinityMask(handle, ctypes.byref(proc_mask), ctypes.byref(sys_mask)):
            return False
        count = max(1, min(2, int(getattr(self, "_first_core_count", FIRST_CORE_LOGICAL))))
        reserve_bits = (1 << count) - 1  # 0x3 for logical CPUs 0 and 1
        target_mask = sys_mask.value & ~reserve_bits
        if target_mask == 0:
            return False
        desired = (proc_mask.value & target_mask) or target_mask
        if proc_mask.value == desired:
            return True
        return bool(self.k.SetProcessAffinityMask(handle, desired))

    def restore_full_affinity(self, handle: int) -> bool:
        """Restore full system CPU affinity mask so active games can use Physical Core 0 freely."""
        proc_mask = ctypes.c_size_t(0)
        sys_mask = ctypes.c_size_t(0)
        if not self.k.GetProcessAffinityMask(handle, ctypes.byref(proc_mask), ctypes.byref(sys_mask)):
            return False
        if sys_mask.value == 0 or proc_mask.value == sys_mask.value:
            return True
        return bool(self.k.SetProcessAffinityMask(handle, sys_mask.value))

    def pin_to_logical(self, handle: int, logical: int) -> bool:
        """Pin a process to one logical CPU (owner-reserved thread for pinned apps)."""
        return bool(self.k.SetProcessAffinityMask(handle, 1 << logical))

    def set_eco_qos(self, handle: int, on: bool) -> bool:
        state = _PowerThrottling(PROCESS_POWER_THROTTLING_CURRENT_VERSION,
                                 PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
                                 PROCESS_POWER_THROTTLING_EXECUTION_SPEED if on else 0)
        return bool(self.k.SetProcessInformation(handle, PROCESS_INFORMATION_CLASS_POWER_THROTTLING,
                                                 ctypes.byref(state), ctypes.sizeof(state)))

    def set_io_priority(self, handle: int, level: int) -> bool:
        value = wintypes.ULONG(level)
        return self.nt.NtSetInformationProcess(handle, NT_PROCESS_IO_PRIORITY, ctypes.byref(value),
                                               ctypes.sizeof(value)) == 0


class GameCoreGuard:
    def __init__(self, api: Optional[Win32] = None, now: Callable[[], float] = time.time,
                 is_protected: Callable[[str], bool] = lambda name: False,
                 agent_may_share_last_core: Callable[[str], bool] = lambda name: False,
                 agent_may_use_background_cores: Callable[[str], bool] = lambda name: False):
        self.api = api
        self.now = now
        self.is_protected = is_protected
        # Interactive agents are protected on purpose (kept responsive at AboveNormal). In a game
        # that needs most cores the owner can opt in to CPU sets only for them: same priority and
        # responsiveness, but on the last physical core. Off unless that callable says yes.
        self.agent_may_share_last_core = agent_may_share_last_core
        self.agent_may_use_background_cores = agent_may_use_background_cores
        self.streak: Dict[int, int] = {}
        self.confined: Dict[int, Dict] = {}
        self.pinned: Dict[int, Dict] = {}
        self.last_result: Dict = {"status": "inactive"}

    def _win(self) -> Win32:
        if self.api is None:
            self.api = Win32()
        return self.api

    @staticmethod
    def game_cores(sample: Dict, game_names: Iterable[str]) -> float:
        """How many cores the game itself is using in this sample."""
        names = {n.lower().removesuffix(".exe") for n in game_names if n}
        return sum(p.get("cpu_pct_one_core", 0) for p in sample.get("proc_usage", [])
                   if (p.get("name") or "").lower() in names) / 100.0

    @staticmethod
    def hogs_from(sample: Dict, game_names: Iterable[str], cpu_threshold: float = HOG_CPU_PCT) -> List[Dict]:
        """Processes over the CPU or I/O threshold in one journal sample (needs per-process PIDs)."""
        skip = {n.lower().removesuffix(".exe") for n in game_names if n}
        out = []
        for proc in sample.get("proc_usage", []):
            name = (proc.get("name") or "").lower()
            if not proc.get("pid") or name in NEVER_TOUCH or name in skip:
                continue
            proc_threshold = max(10.0, cpu_threshold * 0.5) if name in KNOWN_BACKGROUND_HOGS else cpu_threshold
            if proc.get("cpu_pct_one_core", 0) >= proc_threshold or proc.get("io_bps", 0) >= HOG_IO_BPS:
                if name in PYTHON_NAMES and _is_optimizer(proc["pid"]):
                    continue
                out.append(proc)
        return out

    def sync(self, gaming_active: bool, game_names: Iterable[str], sample: Optional[Dict],
             protected_pids: Optional[Iterable[int]] = None) -> Dict:
        if sys.platform != "win32":
            return self.last_result
        if not gaming_active:
            if self.confined:
                self.release_all()
            if self.pinned:
                self.release_pins()
            self.streak.clear()
            return self.last_result
        game_names = list(game_names)
        wide = self.game_cores(sample or {}, game_names) >= WIDE_GAME_CORES
        hogs = self.hogs_from(sample or {}, game_names, WIDE_HOG_CPU_PCT if wide else HOG_CPU_PCT)
        protected = set(protected_pids or ())
        hogs = [hog for hog in hogs if hog.get("pid") not in protected]
        seen = {h["pid"]: h for h in hogs}
        self.streak = {
            pid: self.streak.get(pid, 0) + (SUSTAIN_SAMPLES if h.get("cpu_pct_one_core", 0) >= EXTREME_HOG_CPU_PCT else 1)
            for pid, h in seen.items()
        }
        for hog in hogs:
            if self.streak[hog["pid"]] < SUSTAIN_SAMPLES or hog["pid"] in self.confined:
                continue
            if not self.is_protected(hog["name"]):
                self.confine(hog["pid"], hog["name"], hog, wide)
            elif wide and self.agent_may_share_last_core(hog["name"]):
                self.confine(hog["pid"], hog["name"], hog, wide, cpu_sets_only=True)
            elif not wide and self.agent_may_use_background_cores(hog["name"]):
                self.confine(hog["pid"], hog["name"], hog, False, cpu_sets_only=True)
        for pid, info in list(self.confined.items()):
            if info.get("wide") != wide:
                self._recut(pid, info, wide)
        self._sync_pins(sample or {}, game_names, protected)
        self.last_result = {"status": "guarding", "wide": wide,
                            "confined": [dict(pid=p, **v) for p, v in self.confined.items()],
                            "pinned": [dict(pid=p, **v) for p, v in self.pinned.items()]}
        return self.last_result

    def _sync_pins(self, sample: Dict, game_names: Iterable[str],
                   protected: Optional[Iterable[int]] = None) -> None:
        """Pin owner-designated apps (Discord) to their reserved logical CPU while gaming."""
        skip_games = {n.lower().removesuffix(".exe") for n in game_names if n}
        protected_pids = set(protected or ())
        api = self._win()
        for proc in sample.get("proc_usage", []):
            name = (proc.get("name") or "").lower().removesuffix(".exe")
            pid = proc.get("pid")
            if not pid or name not in PINNED_APPS or name in skip_games or pid in self.pinned:
                continue
            if pid in protected_pids:
                continue
            handle = api.open(pid)
            if not handle:
                continue
            try:
                if api.pin_to_logical(handle, PINNED_LOGICAL):
                    self.pinned[pid] = {"name": name, "since": self.now(), "logical": PINNED_LOGICAL}
                    log.info("Game core guard: pinned %s (pid %s) to logical CPU %s",
                             name, pid, PINNED_LOGICAL)
            finally:
                api.close(handle)

    def release_pins(self) -> None:
        api = self._win()
        for pid, info in list(self.pinned.items()):
            handle = api.open(pid)
            if handle:
                try:
                    api.restore_full_affinity(handle)
                finally:
                    api.close(handle)
            log.info("Game core guard: unpinned %s (pid %s)", info["name"], pid)
        self.pinned.clear()

    def _recut(self, pid: int, info: Dict, wide: bool) -> None:
        """Move an already confined process when the game widens or narrows."""
        api = self._win()
        handle = api.open(pid)
        if not handle:
            self.confined.pop(pid, None)  # it exited
            return
        try:
            api.set_cpu_sets(handle, api.background_cpu_set(wide))
            info["wide"] = wide
        finally:
            api.close(handle)

    def confine(self, pid: int, name: str, why: Dict, wide: bool = False, cpu_sets_only: bool = False) -> bool:
        api = self._win()
        handle = api.open(pid)
        if not handle:
            return False
        try:
            done = {"cpu_sets": api.set_cpu_sets(handle, api.background_cpu_set(wide))}
            if not cpu_sets_only:
                done["eco_qos"] = api.set_eco_qos(handle, True)
                done["io_very_low"] = api.set_io_priority(handle, IO_PRIORITY_VERY_LOW)
        finally:
            api.close(handle)
        if any(done.values()):
            raw_core_pct = float(why.get("cpu_pct_one_core") or 0.0)
            logical_threads = max(1, int(os.cpu_count() or 12))
            total_cpu_pct = round(min(100.0, max(0.0, raw_core_pct / logical_threads)), 1)
            threads_equiv = round(min(float(logical_threads), max(0.0, raw_core_pct / 100.0)), 1)
            self.confined[pid] = {"name": name, "since": self.now(), "wide": wide, **done,
                                  "cpu_pct_one_core": why.get("cpu_pct_one_core"),
                                  "cpu_total_pct": total_cpu_pct, "io_bps": why.get("io_bps")}
            log.info("Game core guard: confined %s (pid %s, %.1f%% total CPU [%.1f/%d logical threads], %.1f MB/s I/O): %s",
                     name, pid, total_cpu_pct, threads_equiv, logical_threads, (why.get("io_bps") or 0) / 2**20, done)
        return any(done.values())

    def run_while_game(self, game_names=("gmod.exe",), interval=5.0, sample_source=None) -> None:
        """Standalone mode: guard until no listed game runs, then release (used before an app restart)."""
        import psutil
        if sample_source is None:
            from .perf_journal import latest_sample as sample_source
        wanted = {n.lower() for n in game_names}
        try:
            while any((p.info["name"] or "").lower() in wanted for p in psutil.process_iter(["name"])):
                self.sync(True, list(wanted), sample_source())
                time.sleep(interval)
        finally:
            self.sync(False, [], None)

    def release_all(self) -> None:
        api = self._win()
        for pid, info in list(self.confined.items()):
            handle = api.open(pid)
            if handle:
                try:
                    api.set_cpu_sets(handle, None)
                    if "eco_qos" in info:
                        api.set_eco_qos(handle, False)
                    if "io_very_low" in info:
                        api.set_io_priority(handle, IO_PRIORITY_NORMAL)
                finally:
                    api.close(handle)
            log.info("Game core guard: released %s (pid %s)", info["name"], pid)
        self.confined.clear()
        self.last_result = {"status": "released"}
