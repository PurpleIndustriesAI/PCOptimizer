"""Fast optional process memory queries; skip inaccessible processes on Windows.

psutil's Windows access-denied fallback queries the entire process table for
each protected process. Repeating that from multiple dashboard workers is costly.
"""
import ctypes
from ctypes import wintypes as wt
import sys
from types import SimpleNamespace


class MemoryCounters(ctypes.Structure):
    _fields_ = [('cb',wt.DWORD),('PageFaultCount',wt.DWORD)]+[
        (name,ctypes.c_size_t) for name in ('PeakWorkingSetSize','WorkingSetSize',
        'QuotaPeakPagedPoolUsage','QuotaPagedPoolUsage','QuotaPeakNonPagedPoolUsage',
        'QuotaNonPagedPoolUsage','PagefileUsage','PeakPagefileUsage','PrivateUsage')]


def readable_memory(process):
    if sys.platform != 'win32':
        return process.memory_info()
    kernel = ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.argtypes = [wt.DWORD,wt.BOOL,wt.DWORD]
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    query = ctypes.WinDLL('psapi').GetProcessMemoryInfo
    query.argtypes = [wt.HANDLE,ctypes.POINTER(MemoryCounters),wt.DWORD]
    query.restype = wt.BOOL
    handle = kernel.OpenProcess(0x410,False,process.pid)
    if not handle:
        return None
    try:
        counters = MemoryCounters(); counters.cb=ctypes.sizeof(counters)
        if not query(handle,ctypes.byref(counters),counters.cb):
            return None
        return SimpleNamespace(rss=counters.WorkingSetSize,private=counters.PrivateUsage,vms=None)
    finally:
        kernel.CloseHandle(handle)
