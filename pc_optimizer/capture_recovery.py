"""Bounded recovery of this recorder, with no game changes or elevation."""
from collections import deque
from datetime import datetime
import re
import time

REVISION = '20261110.2'


class CaptureRecovery:
    def __init__(self, now=None):
        self.started = time.monotonic() if now is None else now
        self.responsive_since = None
        self.attempts = deque()

    def reason(self, sample, stats, running, now):
        if sample.get('foreground') is not True or sample.get('not_responding') is not False:
            self.responsive_since = None
            return None
        if self.responsive_since is None:
            self.responsive_since = now
        while self.attempts and now-self.attempts[0] >= 3600:
            self.attempts.popleft()
        if (now-self.responsive_since < 10 or len(self.attempts) >= 3
                or self.attempts and now-self.attempts[-1] < 300):
            return None
        age = stats.get('last_frame_age_seconds')
        if not running:
            return 'capture_worker_stopped'
        if age is not None and age >= 30:
            return 'frame_events_stale_while_responsive'
        if age is None and now-self.started >= 30:
            return 'no_initial_frame_events_while_responsive'
        return None

    def attempted(self, now):
        self.attempts.append(now)
        self.started = now
        self.responsive_since = None


WORKSHOP = re.compile(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] \[AppID 4000\] (.*)$')


def workshop_context(text, start, end):
    """Keep only fixed event types and numeric item IDs around an incident."""
    rows = []
    for line in text.splitlines():
        match = WORKSHOP.match(line)
        if not match:
            continue
        try:
            epoch = datetime.strptime(match[1], '%Y-%m-%d %H:%M:%S').timestamp()
        except ValueError:
            continue
        if not start-120 <= epoch <= end:
            continue
        body = match[2]
        item = re.fullmatch(r'Download item (\d{1,20}) (requested by app|result : [A-Za-z ]{1,80})', body)
        if item:
            row = {'time':match[1], 'item':item[1],
                   'event':'app_requested_download' if item[2]=='requested by app' else 'download_result'}
            if row['event']=='download_result':
                row['result']=item[2].removeprefix('result : ')
        elif body == 'Workshop update job started while app is running, commit : yes':
            row = {'time':match[1], 'event':'workshop_commit_allowed_while_running'}
        else:
            continue
        rows.append(row)
    return rows[-100:]


def recent_workshop_context(start, end):
    from . import gmod_watch, steam_library
    rows = []
    for root in steam_library.steam_roots():
        try:
            rows.extend(workshop_context(gmod_watch.tail(root/'logs/workshop_log.txt'), start, end))
        except OSError:
            continue
    return sorted(rows, key=lambda row:row['time'])[-100:]
