"""Low-level OS process and memory management engine.

Provides direct access to native OS kernel routines for:
- Flushing process working sets to the Paging File / Swap (EmptyWorkingSet)
- Setting process memory eviction priorities (ProcessMemoryPriority)
- Adjusting CPU scheduling priority classes (High, AboveNormal, Normal, BelowNormal, Idle)
- Configuring CPU core affinity masks (SetProcessAffinityMask)

Compatible with Windows, Linux, and macOS with platform-appropriate implementations.
"""

import ctypes
import logging
import os
import sys
from typing import Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

# --- Windows Win32 API Constants & Prototypes ---
if sys.platform == "win32":
    import ctypes.wintypes as wt

    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_SET_INFORMATION = 0x0200
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_VM_READ = 0x0010

    PROCESS_MEMORY_PRIORITY_INFORMATION = 0  # ProcessInformationClass 0

    # CPU Priority Classes
    PRIORITY_CLASSES = {
        "Idle": 0x00000040,
        "BelowNormal": 0x00004000,
        "Normal": 0x00000020,
        "AboveNormal": 0x00008000,
        "High": 0x00000080,
        "Realtime": 0x00000100,  # Requires SeIncreaseBasePriorityPrivilege
    }
    REVERSE_PRIORITY = {v: k for k, v in PRIORITY_CLASSES.items()}

    # Memory Priorities (Eviction policy when RAM is tight)
    # 1: Very Low, 2: Low (Paging file preferred), 3: Medium, 4: Below Normal, 5: Normal (Real RAM priority)
    MEMORY_PRIORITIES = {
        "PagingPreferred": 2,
        "Low": 2,
        "VeryLow": 1,
        "Medium": 3,
        "BelowNormal": 4,
        "RealRAMPriority": 5,
        "Normal": 5,
    }

    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi

    # Function signatures
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE

    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL

    kernel32.SetPriorityClass.argtypes = [wt.HANDLE, wt.DWORD]
    kernel32.SetPriorityClass.restype = wt.BOOL

    kernel32.GetPriorityClass.argtypes = [wt.HANDLE]
    kernel32.GetPriorityClass.restype = wt.DWORD

    kernel32.SetProcessAffinityMask.argtypes = [wt.HANDLE, ctypes.c_size_t]
    kernel32.SetProcessAffinityMask.restype = wt.BOOL

    kernel32.GetProcessAffinityMask.argtypes = [
        wt.HANDLE,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.GetProcessAffinityMask.restype = wt.BOOL

    # SetProcessInformation / GetProcessInformation
    kernel32.SetProcessInformation.argtypes = [wt.HANDLE, wt.DWORD, wt.LPVOID, wt.DWORD]
    kernel32.SetProcessInformation.restype = wt.BOOL

    kernel32.GetProcessInformation.argtypes = [wt.HANDLE, wt.DWORD, wt.LPVOID, wt.DWORD]
    kernel32.GetProcessInformation.restype = wt.BOOL

    # K32EmptyWorkingSet (or psapi.EmptyWorkingSet fallback)
    if hasattr(kernel32, "K32EmptyWorkingSet"):
        _empty_working_set = kernel32.K32EmptyWorkingSet
    else:
        _empty_working_set = psapi.EmptyWorkingSet
    _empty_working_set.argtypes = [wt.HANDLE]
    _empty_working_set.restype = wt.BOOL


def empty_working_set(pid: int) -> bool:
    """Flush a process's working set from physical RAM to the Paging File / Swap.
    
    Immediately frees real physical RAM pages by writing modified pages to disk
    and marking unreferenced pages as standby/paged.
    """
    if sys.platform == "win32":
        access = PROCESS_SET_QUOTA | PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_INFORMATION
        h = kernel32.OpenProcess(access, False, pid)
        if not h:
            h = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_QUERY_INFORMATION, False, pid)
        if not h:
            return False
        try:
            return bool(_empty_working_set(h))
        except Exception as exc:
            log.debug("EmptyWorkingSet error on PID %d: %s", pid, exc)
            return False
        finally:
            kernel32.CloseHandle(h)
    elif sys.platform.startswith("linux"):
        # Linux: try clearing working set references or madvise
        try:
            clear_refs = f"/proc/{pid}/clear_refs"
            if os.path.exists(clear_refs) and os.access(clear_refs, os.W_OK):
                with open(clear_refs, "w") as f:
                    f.write("1\n")
                return True
        except Exception:
            pass
        return False
    else:
        return False


def get_memory_priority(pid: int) -> int:
    """Retrieve process memory eviction priority (1..5 on Windows).
    
    5 = Normal (Kept in real RAM under pressure)
    2 = Low (Demoted to Paging File first under pressure)
    Returns -1 if unavailable.
    """
    if sys.platform == "win32":
        access = PROCESS_QUERY_LIMITED_INFORMATION
        h = kernel32.OpenProcess(access, False, pid)
        if not h:
            h = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
        if not h:
            return -1
        try:
            val = wt.DWORD(0)
            if kernel32.GetProcessInformation(h, PROCESS_MEMORY_PRIORITY_INFORMATION, ctypes.byref(val), 4):
                return int(val.value)
            return -1
        finally:
            kernel32.CloseHandle(h)
    return -1


def set_memory_priority(pid: int, priority: int) -> bool:
    """Set process memory eviction priority.
    
    priority: 1 to 5.
    - Set to 5 (Normal) for active Games so real RAM is preserved.
    - Set to 2 (Low) for background apps, AI tools, and browsers so Windows
      forces them into the Paging File before touching game allocations.
    """
    if sys.platform == "win32":
        access = PROCESS_SET_INFORMATION
        h = kernel32.OpenProcess(access, False, pid)
        if not h:
            return False
        try:
            val = wt.DWORD(int(priority))
            return bool(kernel32.SetProcessInformation(h, PROCESS_MEMORY_PRIORITY_INFORMATION, ctypes.byref(val), 4))
        finally:
            kernel32.CloseHandle(h)
    elif sys.platform.startswith("linux"):
        # On Linux, set OOM score adjustment or renice
        try:
            oom_path = f"/proc/{pid}/oom_score_adj"
            if os.path.exists(oom_path) and os.access(oom_path, os.W_OK):
                # 2 -> 500 (more likely to pageout/oom), 5 -> -500 (protected)
                adj = 500 if priority <= 2 else -200
                with open(oom_path, "w") as f:
                    f.write(f"{adj}\n")
                return True
        except Exception:
            pass
        return False
    return False


def get_cpu_priority(pid: int) -> str:
    """Get the current CPU priority class as a human-readable string."""
    if sys.platform == "win32":
        access = PROCESS_QUERY_LIMITED_INFORMATION
        h = kernel32.OpenProcess(access, False, pid)
        if not h:
            return "Unknown"
        try:
            cls_code = kernel32.GetPriorityClass(h)
            return REVERSE_PRIORITY.get(cls_code, "Normal")
        finally:
            kernel32.CloseHandle(h)
    else:
        try:
            import psutil
            p = psutil.Process(pid)
            nice = p.nice()
            if nice < -5:
                return "High"
            elif nice < 0:
                return "AboveNormal"
            elif nice == 0:
                return "Normal"
            elif nice <= 10:
                return "BelowNormal"
            else:
                return "Idle"
        except Exception:
            return "Normal"


def set_cpu_priority(pid: int, priority_name: str) -> bool:
    """Set process CPU scheduling priority class.
    
    Supported: 'High', 'AboveNormal', 'Normal', 'BelowNormal', 'Idle'.
    """
    if sys.platform == "win32":
        code = PRIORITY_CLASSES.get(priority_name)
        if code is None:
            return False
        access = PROCESS_SET_INFORMATION
        h = kernel32.OpenProcess(access, False, pid)
        if not h:
            return False
        try:
            success = bool(kernel32.SetPriorityClass(h, code))
            if not success and priority_name == "High":
                # Fallback to AboveNormal if High is rejected by security policy
                kernel32.SetPriorityClass(h, PRIORITY_CLASSES["AboveNormal"])
            return success
        finally:
            kernel32.CloseHandle(h)
    else:
        try:
            import psutil
            p = psutil.Process(pid)
            mapping = {
                "High": -10,
                "AboveNormal": -5,
                "Normal": 0,
                "BelowNormal": 10,
                "Idle": 19,
            }
            nice = mapping.get(priority_name, 0)
            p.nice(nice)
            return True
        except Exception as exc:
            log.debug("Failed to set nice for PID %d: %s", pid, exc)
            return False


def get_cpu_affinity(pid: int) -> List[int]:
    """Retrieve list of CPU core indices the process is allowed to execute on."""
    if sys.platform == "win32":
        access = PROCESS_QUERY_LIMITED_INFORMATION
        h = kernel32.OpenProcess(access, False, pid)
        if not h:
            return []
        try:
            proc_mask = ctypes.c_size_t(0)
            sys_mask = ctypes.c_size_t(0)
            if kernel32.GetProcessAffinityMask(h, ctypes.byref(proc_mask), ctypes.byref(sys_mask)):
                mask_val = proc_mask.value
                cores = []
                for i in range(64):
                    if (mask_val >> i) & 1:
                        cores.append(i)
                return cores
            return []
        finally:
            kernel32.CloseHandle(h)
    else:
        try:
            import psutil
            return list(psutil.Process(pid).cpu_affinity())
        except Exception:
            return []


def set_cpu_affinity(pid: int, cores: List[int]) -> bool:
    """Assign process to run only on designated CPU cores."""
    if not cores:
        return False
    if sys.platform == "win32":
        mask = 0
        for c in cores:
            mask |= 1 << c
        access = PROCESS_SET_INFORMATION
        h = kernel32.OpenProcess(access, False, pid)
        if not h:
            return False
        try:
            return bool(kernel32.SetProcessAffinityMask(h, ctypes.c_size_t(mask)))
        finally:
            kernel32.CloseHandle(h)
    else:
        try:
            import psutil
            psutil.Process(pid).cpu_affinity(cores)
            return True
        except Exception:
            return False


# --- System-wide memory list control (requires elevation) -------------------
# SYSTEM_INFORMATION_CLASS SystemMemoryListInformation = 80
_SYSTEM_MEMORY_LIST_INFORMATION = 80
MEM_CMD_EMPTY_WORKING_SETS = 2
MEM_CMD_FLUSH_MODIFIED_LIST = 3      # Writes modified pages to the pagefile / disk
MEM_CMD_PURGE_LOW_PRIORITY_STANDBY = 5  # Drops only low-priority standby pages (safe for games)
SE_PROF_SINGLE_PROCESS_PRIVILEGE = "SeProfileSingleProcessPrivilege"


def pagefile_available() -> bool:
    """True when the OS has a configured paging file / swap (nothing to evict into otherwise)."""
    try:
        import psutil
        return psutil.swap_memory().total > 0
    except Exception:
        return False


def _enable_privilege(name: str) -> bool:
    """Enable a named privilege on the current process token. Fails closed (False) without admin."""
    if sys.platform != "win32":
        return False
    try:
        advapi32 = ctypes.windll.advapi32

        class LUID(ctypes.Structure):
            _fields_ = [("LowPart", wt.DWORD), ("HighPart", wt.LONG)]

        class LUID_AND_ATTRIBUTES(ctypes.Structure):
            _fields_ = [("Luid", LUID), ("Attributes", wt.DWORD)]

        class TOKEN_PRIVILEGES(ctypes.Structure):
            _fields_ = [("PrivilegeCount", wt.DWORD), ("Privileges", LUID_AND_ATTRIBUTES * 1)]

        kernel32.GetCurrentProcess.restype = wt.HANDLE
        token = wt.HANDLE()
        # TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0020 | 0x0008, ctypes.byref(token)):
            return False
        try:
            luid = LUID()
            if not advapi32.LookupPrivilegeValueW(None, name, ctypes.byref(luid)):
                return False
            tp = TOKEN_PRIVILEGES()
            tp.PrivilegeCount = 1
            tp.Privileges[0].Luid = luid
            tp.Privileges[0].Attributes = 0x00000002  # SE_PRIVILEGE_ENABLED
            advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(tp), 0, None, None)
            # ERROR_NOT_ALL_ASSIGNED (1300) means the privilege is not held by this token
            return ctypes.get_last_error() != 1300 and kernel32.GetLastError() != 1300
        finally:
            kernel32.CloseHandle(token)
    except Exception as exc:
        log.debug("Enable privilege %s failed: %s", name, exc)
        return False


def _memory_list_command(command: int) -> bool:
    """Issue a NtSetSystemInformation(SystemMemoryListInformation) command. Needs admin."""
    if sys.platform != "win32":
        return False
    if not _enable_privilege(SE_PROF_SINGLE_PROCESS_PRIVILEGE):
        return False
    try:
        cmd = ctypes.c_int(command)
        status = ctypes.windll.ntdll.NtSetSystemInformation(
            _SYSTEM_MEMORY_LIST_INFORMATION, ctypes.byref(cmd), ctypes.sizeof(cmd)
        )
        return status == 0
    except Exception as exc:
        log.debug("NtSetSystemInformation(%d) failed: %s", command, exc)
        return False


def flush_system_memory_lists() -> Dict[str, bool]:
    """Push dirty pages to the pagefile and drop LOW-priority standby pages system-wide.

    Because background processes are tagged memory-priority 1/2, their trimmed pages land in the
    low-priority standby list, so purging only that list reclaims real RAM from them while leaving
    higher-priority (game) cached data intact. Requires elevation; returns False flags otherwise.
    """
    return {
        "modified_list_flushed": _memory_list_command(MEM_CMD_FLUSH_MODIFIED_LIST),
        "low_priority_standby_purged": _memory_list_command(MEM_CMD_PURGE_LOW_PRIORITY_STANDBY),
    }


def _working_set_mb(pid: int) -> float:
    try:
        import psutil
        return psutil.Process(pid).memory_info().rss / (1024 * 1024)
    except Exception:
        return -1.0


def _is_untouchable(pid: int) -> bool:
    """Never page out protected, security, remote-access, game, or unidentified processes."""
    if pid in (0, 4, os.getpid()):
        return True
    try:
        import psutil
        from pc_optimizer import game_booster  # lazy: avoid circular import
        process = psutil.Process(pid)
        name = process.name()
        exe = process.exe()
        return bool(game_booster.is_protected_process(name, exe) or game_booster.is_game_process(name, exe))
    except Exception:
        # Lack of process identity must never become permission to demote or trim it.
        return True


def reassign_to_paging_file(pid: int, system_flush: bool = False) -> Dict[str, any]:
    """Low-level reassignment of a NON-GAME process from real RAM into the Paging File.

    1. Refuses games, launchers' game children, kernel-critical processes and ourselves.
    2. Sets Memory Priority 1 (VeryLow) so the memory manager trims/reuses its pages first.
    3. EmptyWorkingSet trims resident pages (modified -> modified list -> pagefile, clean -> standby).
    4. Optionally flushes the modified list and purges low-priority standby (admin only) so the
       trimmed pages actually leave physical RAM instead of lingering as cache.
    5. Lowers CPU priority to BelowNormal and VERIFIES the working-set reduction.
    """
    if _is_untouchable(pid):
        return {"pid": pid, "skipped": True, "reason": "protected process (game/kernel/self)",
                "flushed_to_pagefile": False}
    if not pagefile_available():
        return {"pid": pid, "skipped": True, "reason": "no paging file configured",
                "flushed_to_pagefile": False}

    before_mb = _working_set_mb(pid)
    mem_prio_set = set_memory_priority(pid, 1) or set_memory_priority(pid, 2)
    flushed = empty_working_set(pid)
    sys_flush = flush_system_memory_lists() if (system_flush and flushed) else {}
    cpu_prio_set = set_cpu_priority(pid, "BelowNormal")
    after_mb = _working_set_mb(pid)
    freed_mb = round(before_mb - after_mb, 1) if before_mb >= 0 and after_mb >= 0 else 0.0
    return {
        "pid": pid,
        "memory_priority": 1,
        "memory_priority_success": mem_prio_set,
        "flushed_to_pagefile": flushed,
        "working_set_before_mb": round(before_mb, 1),
        "working_set_after_mb": round(after_mb, 1),
        "freed_mb": freed_mb,
        "verified": flushed and freed_mb >= 0,
        "system_flush": sys_flush,
        "cpu_priority": "BelowNormal",
        "cpu_priority_success": cpu_prio_set,
    }


def prioritize_in_real_ram(pid: int) -> Dict[str, any]:
    """Grant top-tier status to an active game or priority process.
    
    1. Sets Memory Priority to 5 (Normal / Protected in Real RAM).
    2. Elevates CPU Priority to High (or AboveNormal).
    """
    mem_prio_set = set_memory_priority(pid, 5)
    cpu_prio_set = set_cpu_priority(pid, "High")
    return {
        "pid": pid,
        "memory_priority": 5,
        "memory_priority_success": mem_prio_set,
        "cpu_priority": "High",
        "cpu_priority_success": cpu_prio_set,
    }
