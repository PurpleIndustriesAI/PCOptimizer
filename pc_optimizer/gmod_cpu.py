"""Scoped Windows CPU performance preference and evidence for the real GMod client."""
import ctypes
from ctypes import wintypes as wt
import json
import logging
import math
import ntpath
from pathlib import Path
import threading
import time

import psutil
from . import store

log = logging.getLogger(__name__)
ROOT = store.DATA_DIR / 'gmod-cpu'
EXECUTION_SPEED = 1


def is_client(exe, args):
    path = ntpath.normpath(exe).lower().replace('/', '\\')
    valid = any(path.endswith(suffix) for suffix in (
        '\\garrysmod\\bin\\win64\\gmod.exe', '\\garrysmod\\gmod.exe',
        '\\garrysmod\\gmod_win64.exe', '\\garrysmod\\hl2.exe'))
    return valid and not any(str(a).lower().startswith(('--type', '-type', '--utility')) for a in args)


def read_json(path):
    if path.stat().st_size > 65536:
        raise ValueError('CPU status exceeds size limit')
    return json.loads(path.read_text(encoding='utf-8'))


class PowerState(ctypes.Structure):
    _fields_ = [('Version', wt.ULONG), ('ControlMask', wt.ULONG), ('StateMask', wt.ULONG)]


class ProcessApi:
    """No VM access, thread injection, affinity writes or elevated helper."""
    def __init__(self):
        self.k = ctypes.WinDLL('kernel32', use_last_error=True)
        self.k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        self.k.OpenProcess.restype = wt.HANDLE
        self.k.CloseHandle.argtypes = [wt.HANDLE]
        self.k.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(wt.FILETIME)] * 4
        for name in ('GetProcessInformation', 'SetProcessInformation'):
            getattr(self.k, name).argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]

    def qos(self, pid, created, desired=None):
        handle = self.k.OpenProcess(0x1000 | (0x0200 if desired is not None else 0), False, pid)
        if not handle:
            code = ctypes.get_last_error()
            if code == 87:
                raise ProcessLookupError('Process exited')
            raise ctypes.WinError(code)
        try:
            times = [wt.FILETIME() for _ in range(4)]
            if not self.k.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                raise ctypes.WinError(ctypes.get_last_error())
            actual = ((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime) / 10000000 - 11644473600
            if abs(actual - created) > 0.001:
                raise ProcessLookupError('Process identity changed')
            if desired is not None:
                state = PowerState(1, *desired)
                if not self.k.SetProcessInformation(handle, 4, ctypes.byref(state), ctypes.sizeof(state)):
                    raise ctypes.WinError(ctypes.get_last_error())
            state = PowerState(1, 0, 0)
            if not self.k.GetProcessInformation(handle, 4, ctypes.byref(state), ctypes.sizeof(state)):
                raise ctypes.WinError(ctypes.get_last_error())
            return [int(state.ControlMask), int(state.StateMask)]
        finally:
            self.k.CloseHandle(handle)


class Preference:
    """Journal before mutation; restore only our execution speed bit for the same process."""
    def __init__(self, api, root=ROOT):
        self.api, self.root = api, Path(root)
        self.path = self.root / 'restore.json'

    def saved(self):
        try:
            row = read_json(self.path)
        except FileNotFoundError:
            return None
        if (not isinstance(row, dict) or type(row.get('pid')) is not int or row['pid'] <= 4
                or type(row.get('created')) not in (int, float) or not math.isfinite(row['created'])
                or not isinstance(row.get('qos'), list) or len(row['qos']) != 2
                or any(type(v) is not int or v < 0 or v > 0xffffffff for v in row['qos'])):
            raise ValueError('CPU recovery record is invalid; retained for review')
        return row

    def restore(self):
        saved = self.saved()
        if not saved:
            return 'inactive'
        try:
            current = self.api.qos(saved['pid'], saved['created'])
            target = [(current[i] & ~1) | (saved['qos'][i] & 1) for i in range(2)]
            actual = self.api.qos(saved['pid'], saved['created'], target)
            if actual != target:
                raise OSError('CPU preference restore readback mismatch')
        except ProcessLookupError:
            pass
        self.path.unlink(missing_ok=True)
        return 'restored'

    def apply(self, pid, created):
        saved = self.saved()
        if saved and (saved['pid'], saved['created']) != (pid, created):
            self.restore()
            saved = None
        current = self.api.qos(pid, created)
        if saved is None:
            self.root.mkdir(parents=True, exist_ok=True)
            store._atomic_write(self.path, dict(pid=pid, created=created, qos=current))
        target = [current[0] | 1, current[1] & ~1]
        actual = self.api.qos(pid, created, target) if current != target else current
        if actual != target:
            raise OSError('CPU preference readback mismatch')
        return actual


def thread_load(previous, current, elapsed):
    if not previous or elapsed <= 0:
        return None
    values = [100 * (value - previous[tid]) / elapsed for tid, value in current.items()
              if tid in previous and value >= previous[tid]]
    return round(min(100.0, max(values)), 1) if values else None


def diagnosis(busy, streak, limit):
    if limit is not None and 0 <= limit < 95:
        return 'Windows reports a CPU performance limit. Power, cooling or firmware may be involved.'
    if busy is None:
        return 'Collecting game thread samples.'
    if streak >= 3:
        return 'Sustained busy game thread. A CPU thread bottleneck is possible; compare measured frame times.'
    return 'No sustained game thread saturation measured. FPS, server latency and content need separate checks.'


def power_evidence():
    try:
        from .cpu_game_profile import PowrProf, GAME_SETTINGS, NEVER_WRITTEN
        api = PowrProf()
        scheme = api.active_scheme()
        values = {alias: api.read(scheme, guid) for guid, (alias, _) in GAME_SETTINGS.items()}
        values.update({alias: api.read(scheme, guid) for guid, alias in NEVER_WRITTEN.items()})
        return values
    except (ImportError, OSError, ValueError):
        return {}


class GmodCpuWatch:
    def __init__(self, root=ROOT):
        self.root = Path(root)
        self.stop_event = threading.Event()
        self.thread = None
        self.previous = {}
        self.last_identity = None
        self.last_tick = None
        self.streak = 0

    def publish(self, report):
        store._atomic_write(self.root / 'status.json', report)
        # Keep transitions for later diagnosis without an ever growing log.
        category = (report.get('status'), report.get('cpu_limit_pct') is not None
                    and report['cpu_limit_pct'] < 95, report.get('sustained_samples', 0) >= 3)
        path = self.root / 'events.json'
        try:
            events = read_json(path)
            if not isinstance(events, list):
                events = []
        except (OSError, ValueError):
            events = []
        if not events or events[-1].get('category') != list(category):
            events.append(dict(category=list(category), **report))
            store._atomic_write(path, events[-40:])

    def tick(self, pref, reader):
        settings = store.load_settings()
        enabled = settings.get('auto_game_turbo', True) and settings.get('gmod_single_core', True)
        report = dict(epoch=time.time(), controller_pid=__import__('os').getpid(), enabled=bool(enabled),
                      status='waiting', detail='Waiting for the main GMod client.', busy_thread_pct=None)
        candidates = []
        for p in psutil.process_iter(['pid', 'name']):
            if (p.info['name'] or '').lower() not in ('gmod.exe', 'gmod_win64.exe', 'hl2.exe'):
                continue
            try:
                if is_client(p.exe(), p.cmdline()):
                    candidates.append(p)
            except psutil.Error:
                continue
        # Ambiguous clients never receive a guessed target.
        if not enabled or len(candidates) != 1:
            pref.restore()
            self.previous, self.last_identity, self.streak = {}, None, 0
            if not enabled:
                report.update(status='disabled', detail='Automatic GMod CPU preference is off.')
            elif candidates:
                report.update(status='ambiguous', detail='Multiple GMod clients. CPU preference waits for one client.')
            self.publish(report)
            return report
        p = candidates[0]
        identity = (p.pid, p.create_time())
        report['qos'] = pref.apply(*identity)
        tick = time.monotonic()
        current = {t.id: t.user_time + t.system_time for t in p.threads()}
        busy = thread_load(self.previous, current, tick - self.last_tick) if self.last_identity == identity else None
        self.previous, self.last_identity, self.last_tick = current, identity, tick
        self.streak = self.streak + 1 if busy is not None and busy >= 90 else 0
        counters = reader.collect() if reader else {}
        def scalar(key):
            value = next(iter(counters.get(key, {}).values()), None)
            return round(value, 1) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None
        limit = scalar('limit')
        report.update(status='verified', pid=p.pid, created=identity[1], busy_thread_pct=busy,
                      sustained_samples=self.streak, priority=int(p.nice()), available_logical_cpus=len(p.cpu_affinity()),
                      cpu_performance_pct=scalar('performance'), cpu_limit_pct=limit, power=power_evidence(),
                      detail=diagnosis(busy, self.streak, limit))
        self.publish(report)
        return report

    def run(self):
        self.root.mkdir(parents=True, exist_ok=True)
        import msvcrt
        lock = (self.root / 'observer.lock').open('a+b')
        reader = pref = None
        try:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return
            pref = Preference(ProcessApi(), self.root)
            # Same process after a crash retains its original journal. apply verifies it afresh.
            try:
                from .system_metrics import PdhReader
                reader = PdhReader({'performance': r'\Processor Information(_Total)\% Processor Performance',
                                    'limit': r'\Processor Information(_Total)\% Performance Limit'})
            except (ImportError, OSError, AttributeError):
                pass
            while not self.stop_event.is_set():
                try:
                    self.tick(pref, reader)
                except (OSError, ValueError, TypeError, KeyError, psutil.Error) as exc:
                    log.warning('GMod CPU preference could not be verified: %s', exc)
                    store._atomic_write(self.root / 'status.json', dict(epoch=time.time(), status='unavailable',
                        detail='CPU preference could not be verified. Recovery evidence is retained.'))
                self.stop_event.wait(5)
        finally:
            if pref:
                try:
                    pref.restore()
                    store._atomic_write(self.root / 'status.json', dict(epoch=time.time(), status='stopped',
                        detail='GMod CPU preference stopped and restored.'))
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    log.warning('GMod CPU preference restore pending: %s', exc)
                    store._atomic_write(self.root / 'status.json', dict(epoch=time.time(), status='restore_pending',
                        detail='CPU preference restore is pending. Recovery evidence is retained.'))
            if reader:
                reader.close()
            lock.close()

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.run, daemon=True, name='GmodCpuWatch')
            self.thread.start()
        return self

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=8)
