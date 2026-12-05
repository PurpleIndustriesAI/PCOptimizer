"""Keep explicitly selected Electron processes off the first physical core."""
import ctypes
import json
import os
import threading
import time
from ctypes import wintypes

import psutil

from . import store

SETTING = 'electron_exclude_first_core'
STATUS = store.DATA_DIR / 'electron-affinity-status.json'
BASELINES = store.DATA_DIR / 'electron-affinity-originals.json'


def first_core_logicals(rows):
    if not rows or {r['group'] for r in rows} != {0}:
        raise ValueError('This affinity policy requires one processor group')
    first = min(rows, key=lambda r: r['logical'])
    excluded = sorted({r['logical'] for r in rows if r['core'] == first['core']})
    if len(excluded) == len(rows):
        raise ValueError('No other physical core is available')
    return excluded


def cpu_topology():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    query = kernel.GetSystemCpuSetInformation
    query.argtypes = [ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG), wintypes.HANDLE, wintypes.ULONG]
    size = wintypes.ULONG()
    query(None, 0, ctypes.byref(size), None, 0)
    if not 32 <= size.value <= 1024 * 1024:
        raise RuntimeError('Unexpected CPU topology size')
    buffer = (ctypes.c_ubyte * size.value)()
    if not query(buffer, size.value, ctypes.byref(size), None, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    raw, offset, rows = bytes(buffer), 0, []
    while offset < len(raw):
        length = int.from_bytes(raw[offset:offset + 4], 'little')
        if length < 16 or offset + length > len(raw):
            raise ValueError('Invalid CPU topology record')
        if int.from_bytes(raw[offset + 4:offset + 8], 'little') == 0:
            rows.append({'group': int.from_bytes(raw[offset + 12:offset + 14], 'little'),
                         'logical': raw[offset + 14], 'core': raw[offset + 15]})
        offset += length
    first_core_logicals(rows)
    return rows


class ElectronAffinityPolicy:
    def __init__(self, originals=None, persist=None):
        self.originals = originals if isinstance(originals, dict) else {}
        self.persist = persist or (lambda rows: None)

    def apply(self, process, excluded, enabled):
        created = process.create_time()
        key = str(process.pid)
        saved = self.originals.get(key)
        if saved and saved.get('created') != created:
            self.originals.pop(key)
            saved = None
            self.persist(self.originals)
        current = sorted(process.cpu_affinity())
        if not enabled:
            if saved and current == saved['applied']:
                process.cpu_affinity(saved['original'])
                if sorted(process.cpu_affinity()) != saved['original']:
                    raise RuntimeError('Affinity restoration did not verify')
            self.originals.pop(key, None)
            self.persist(self.originals)
            return {'pid': process.pid, 'status': 'disabled', 'allowed': sorted(process.cpu_affinity())}
        desired = sorted(set(current) - set(excluded))
        if not desired:
            return {'pid': process.pid, 'status': 'conflicting_existing_affinity', 'allowed': current}
        if desired != current:
            self.originals[key] = {'created': created, 'original': saved['original'] if saved else current,
                                   'applied': desired}
            self.persist(self.originals)
            if process.create_time() != created or not process.is_running():
                raise RuntimeError('Process identity changed')
            process.cpu_affinity(desired)
        actual = sorted(process.cpu_affinity())
        if set(actual) & set(excluded):
            raise RuntimeError('CPU affinity exclusion did not verify')
        return {'pid': process.pid, 'created': created, 'status': 'verified', 'allowed': actual}

    def reconcile(self, enabled, excluded):
        rows, live = [], set()
        for process in psutil.process_iter(['name']):
            if (process.info['name'] or '').lower() != 'electron.exe':
                continue
            live.add(str(process.pid))
            try:
                rows.append(self.apply(process, excluded, enabled))
            except (psutil.Error, OSError, ValueError, RuntimeError) as exc:
                rows.append({'pid': process.pid, 'status': 'error', 'reason': type(exc).__name__})
        stale = set(self.originals) - live
        if stale:
            for key in stale:
                self.originals.pop(key)
            self.persist(self.originals)
        return {'time': time.time(), 'enabled': enabled, 'excluded_logical_cpus': excluded, 'processes': rows}


class ElectronAffinityWatch:
    def __init__(self):
        self.stop_event = threading.Event()
        self.thread = None
        self.handle = None

    def start(self):
        if os.name != 'nt' or self.thread:
            return self
        kernel = ctypes.windll.kernel32
        kernel.CreateMutexW.restype = ctypes.c_void_p
        self.handle = kernel.CreateMutexW(None, False, 'Local\\PCOptimizerElectronAffinityV1')
        if not self.handle:
            return self
        if kernel.GetLastError() == 183:
            kernel.CloseHandle(ctypes.c_void_p(self.handle))
            self.handle = None
            return self
        self.thread = threading.Thread(target=self._run, name='ElectronAffinity', daemon=True)
        self.thread.start()
        return self

    def _run(self):
        try:
            originals = json.loads(BASELINES.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            originals = {}
        policy = ElectronAffinityPolicy(originals, lambda rows: store._atomic_write(BASELINES, rows))
        while not self.stop_event.is_set():
            try:
                state = policy.reconcile(bool(store.load_settings().get(SETTING, False)), first_core_logicals(cpu_topology()))
            except Exception as exc:
                state = {'time': time.time(), 'status': 'error', 'reason': str(exc)}
            store._atomic_write(STATUS, state)
            self.stop_event.wait(3)

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)
        if self.handle and (not self.thread or not self.thread.is_alive()):
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self.handle))
            self.handle = None


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--attach-pid', required=True, type=int)
    owner = psutil.Process(parser.parse_args().attach_pid)
    watcher = ElectronAffinityWatch().start()
    try:
        while watcher.thread and owner.is_running():
            time.sleep(2)
    finally:
        watcher.stop()
