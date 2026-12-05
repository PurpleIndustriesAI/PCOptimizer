"""Cooperative archive maintenance gate. Never changes processes or disks."""
from datetime import datetime
import json
from pathlib import PureWindowsPath
import time


class ScanDeferred(RuntimeError):
    """Incomplete work must not become a corrupt archive finding."""


class ScanGuard:
    def __init__(self, paths=(), *, activity=None, snapshot=None, clock=time.monotonic,
                 wall_clock=time.time):
        from . import store
        from .disk_maintenance import game_is_active
        self.paths = tuple(paths)
        self.activity = activity or game_is_active
        self.snapshot = snapshot or (lambda: json.loads(
            (store.SETTINGS_FILE.parent / 'disk-maintenance/latest.json').read_text(encoding='utf-8')))
        self.clock, self.wall_clock = clock, wall_clock
        self.next_check = 0.0

    def check(self, force=False):
        now = self.clock()
        if not force and now < self.next_check:
            return
        active = self.activity()
        if active is not False:
            raise ScanDeferred('Addon maintenance deferred while a game is running.' if active else
                               'Addon maintenance deferred because game activity is unavailable.')
        drives = {PureWindowsPath(str(p)).drive.upper() for p in self.paths}
        drives.discard('')
        if drives:
            try:
                report = self.snapshot()
                age = self.wall_clock() - datetime.fromisoformat(report['recorded_at']).timestamp()
                if not 0 <= age <= 600:
                    raise ValueError('Stale volume observation')
                volumes = report['snapshot']['volumes']
                for drive in drives:
                    volume = next(v for v in volumes if str(v.get('DriveLetter', '')).upper() + ':' == drive)
                    if volume.get('HealthStatus') != 'Healthy' or volume.get('OperationalStatus') != 'OK':
                        raise ScanDeferred(f'Addon maintenance deferred: Windows reports that {drive} needs attention. See Disk Safety.')
            except (OSError, ValueError, TypeError, KeyError, StopIteration):
                raise ScanDeferred('Addon maintenance deferred until a fresh volume health observation is available.') from None
        self.next_check = now + 1.0


class GuardedReader:
    def __init__(self, stream, guard):
        self.stream, self.guard = stream, guard

    def read(self, size=-1):
        self.guard.check()
        return self.stream.read(size)

    def tell(self):
        return self.stream.tell()
