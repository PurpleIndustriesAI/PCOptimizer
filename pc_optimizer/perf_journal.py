"""Always-on performance journal for the whole PC, not just games.

Every INTERVAL_S it appends one JSON line to %LOCALAPPDATA%\\PCOptimizer\\journal\\journal-<date>.jsonl with the
full system_metrics sample (CPU per core, speed and throttling, RAPL watts, paging, per-disk latency, GPU with throttle
reasons, network per adapter and per link ping, top CPU processes) plus every visible app window that stopped
answering (Task Manager's "Not responding" test). Hangs of any app are also written to hangs-<date>.jsonl with their
duration once they recover. write_daily_report() turns a day into an offline HTML page with charts.

It only reads. Run it with:  python -m pc_optimizer.perf_journal [--interval 5] [--report-only]
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import threading
import time
from ctypes import wintypes as wt
from datetime import datetime
from pathlib import Path

import psutil

from . import store

INTERVAL_S = 5
JOURNAL = store.SETTINGS_FILE.parent / 'journal'
PING_TIMEOUT_MS = 250
RESTART_DELAY_S = 30

log = logging.getLogger(__name__)
# Most recent sample, for in-process readers such as the game hang recorder.
LATEST: dict = {}


def hung_windows(timeout_ms=PING_TIMEOUT_MS):
    """{pid: [window titles]} for visible top-level windows that don't answer a WM_NULL ping."""
    if sys.platform != 'win32':
        return {}
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)]
    user.SendMessageTimeoutW.restype = ctypes.c_size_t
    user.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    dwm = ctypes.WinDLL('dwmapi')
    hung = {}
    proto = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cloaked(hwnd):
        # Suspended Store apps (Settings, Calculator...) keep a cloaked window that never answers; not a hang.
        value = wt.DWORD()
        return dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(value), ctypes.sizeof(value)) == 0 and value.value != 0

    def visit(hwnd, _):
        if not user.IsWindowVisible(hwnd) or user.GetWindow(hwnd, 4) or cloaked(hwnd):   # GW_OWNER: skip owned windows
            return True
        title = ctypes.create_unicode_buffer(256)
        if user.GetWindowTextW(hwnd, title, 256) == 0:
            return True
        answer = ctypes.c_size_t()
        # SMTO_ABORTIFHUNG returns at once for windows Windows already marks hung.
        if user.IsHungAppWindow(hwnd) or not user.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x2, timeout_ms, ctypes.byref(answer)):
            pid = wt.DWORD()
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            hung.setdefault(pid.value, []).append(title.value)
        return True

    user.EnumWindows(proto(visit), 0)
    return hung


def _name(pid):
    try:
        return psutil.Process(pid).name()
    except psutil.Error:
        return '?'


class HangTracker:
    """Turns per-sample hung-window sets into episodes with start, end and duration."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.open = {}   # pid -> {'name', 'titles', 'start'}

    def update(self, hung_now, names=_name):
        now = self.clock()
        finished = []
        for pid, titles in hung_now.items():
            if pid not in self.open:
                self.open[pid] = {'pid': pid, 'name': names(pid), 'titles': titles[:3], 'start': now}
        for pid in [p for p in self.open if p not in hung_now]:
            ep = self.open.pop(pid)
            ep['end'] = now
            ep['seconds'] = round(now - ep['start'], 1)
            finished.append(ep)
        return finished


def _archive_old_journals(keep_days: int = 2) -> None:
    """Move journal files older than keep_days to the archive configured by
    PCOPTIMIZER_JOURNAL_ARCHIVE; delete them when no archive is configured."""
    try:
        cutoff = time.time() - keep_days * 86400
        archive_env = os.environ.get("PCOPTIMIZER_JOURNAL_ARCHIVE")
        d_archive = Path(archive_env) if archive_env else None
        use_d = d_archive is not None
        if use_d:
            d_archive.mkdir(parents=True, exist_ok=True)
        for p in JOURNAL.glob("journal-*.jsonl"):
            try:
                if p.stat().st_mtime < cutoff:
                    if use_d:
                        import shutil
                        shutil.move(str(p), str(d_archive / p.name))
                    else:
                        p.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass


def run(interval=INTERVAL_S, stop_after=None, stop_event=None, gpu=True, ping=True):
    from .system_metrics import SystemMetrics
    JOURNAL.mkdir(parents=True, exist_ok=True)
    _archive_old_journals()
    kwargs = {} if gpu else {'gpu_reader': lambda: {}}
    metrics = SystemMetrics(game_pid=None, ping=ping, **kwargs)
    tracker = HangTracker()
    started = time.time()
    try:
        while (stop_after is None or time.time() - started < stop_after) and not (stop_event and stop_event.is_set()):
            t0 = time.time()
            day = datetime.now().strftime('%Y%m%d')
            sample = metrics.sample()
            hung = hung_windows()
            row = {'time': datetime.now().isoformat(timespec='seconds'), **sample,
                   'hung_apps': [{'pid': p, 'name': _name(p), 'titles': t[:2]} for p, t in hung.items()]}
            LATEST.clear()
            LATEST.update(row, epoch=time.time())
            with open(JOURNAL / f'journal-{day}.jsonl', 'a', encoding='utf-8') as f:
                f.write(json.dumps(row) + '\n')
            for ep in tracker.update(hung):
                ep['start'] = datetime.fromtimestamp(ep['start']).isoformat(timespec='seconds')
                ep['end'] = datetime.fromtimestamp(ep['end']).isoformat(timespec='seconds')
                with open(JOURNAL / f'hangs-{day}.jsonl', 'a', encoding='utf-8') as f:
                    f.write(json.dumps(ep) + '\n')
            delay = max(0.5, interval - (time.time() - t0))
            if stop_event:
                stop_event.wait(delay)
            else:
                time.sleep(delay)
    finally:
        metrics.close()


def latest_sample(max_age_s=15):
    """Newest journal sample: in-process if this process runs the journal, else the file's last line."""
    sample = dict(LATEST)
    if sample and 0 <= time.time() - sample.get('epoch', 0) <= max_age_s:
        return sample
    path = JOURNAL / f"journal-{datetime.now():%Y%m%d}.jsonl"
    try:
        with open(path, 'rb') as f:
            f.seek(max(0, path.stat().st_size - 65536))
            last = f.read().splitlines()[-1]
        row = json.loads(last)
        epoch = datetime.fromisoformat(row['time']).timestamp()
        if not 0 <= time.time() - epoch <= max_age_s:
            return None
        return dict(row, epoch=epoch)
    except (OSError, ValueError, IndexError, KeyError, TypeError):
        return None


def start_supervised(interval=INTERVAL_S, gpu=False, ping=True):
    """Run the journal on a daemon thread inside the app and restart it if a sample fails.

    The standalone journal process could die unnoticed (29 Oct: nothing after 18:22), which left a
    20:47 game hang without process attribution. GPU is off because the app already samples it.
    Network observations use three native IPv4 probes every five seconds, with no shell launches.
    Returns the stop event.
    """
    stop = threading.Event()

    def supervise():
        while not stop.is_set():
            try:
                run(interval, stop_event=stop, gpu=gpu, ping=ping)
            except Exception:
                log.exception('Performance journal stopped; restarting in %s s', RESTART_DELAY_S)
            stop.wait(RESTART_DELAY_S)

    threading.Thread(target=supervise, daemon=True, name='PerfJournal').start()
    log.info('Performance journal running in-process; interval=%ss, folder=%s', interval, JOURNAL)
    return stop


def load_day(day):
    rows = []
    path = JOURNAL / f'journal-{day}.jsonl'
    if path.exists():
        for line in path.read_text(encoding='utf-8').splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    hangs = []
    hpath = JOURNAL / f'hangs-{day}.jsonl'
    if hpath.exists():
        hangs = [json.loads(x) for x in hpath.read_text(encoding='utf-8').splitlines() if x.strip()]
    return rows, hangs


def summarize_day(rows, hangs):
    """Numbers for the daily page: peaks, averages, worst hangs, top CPU users."""
    def series(key):
        return [r.get(key) for r in rows if isinstance(r.get(key), (int, float))]
    hogs = {}
    for r in rows:
        for t in r.get('top_cpu') or []:
            hogs[t['name']] = hogs.get(t['name'], 0) + t['cpu_pct_one_core']
    n = max(len(rows), 1)
    avg_hogs = sorted(((k, round(v / n)) for k, v in hogs.items()), key=lambda kv: -kv[1])[:10]
    by_app = {}
    for h in hangs:
        a = by_app.setdefault(h['name'], {'count': 0, 'total_s': 0.0, 'worst_s': 0.0})
        a['count'] += 1
        a['total_s'] = round(a['total_s'] + h['seconds'], 1)
        a['worst_s'] = max(a['worst_s'], h['seconds'])
    def stat(key):
        v = series(key)
        return {'avg': round(sum(v) / len(v), 1), 'max': round(max(v), 1)} if v else None
    return {'samples': len(rows), 'first': rows[0]['time'] if rows else None, 'last': rows[-1]['time'] if rows else None,
            'cpu_total_pct': stat('cpu_total_pct'), 'cpu_package_w': stat('cpu_package_w'), 'page_faults_s': stat('page_faults_s'),
            'hard_fault_reads_s': stat('hard_fault_reads_s'), 'ram_available_mb': stat('ram_available_mb'),
            'top_cpu_avg_pct_one_core': avg_hogs, 'hangs_by_app': dict(sorted(by_app.items(), key=lambda kv: -kv[1]['total_s']))}


def write_daily_report(day=None):
    from .spike_recorder import _line, _esc
    day = day or datetime.now().strftime('%Y%m%d')
    rows, hangs = load_day(day)
    s = summarize_day(rows, hangs)
    t0 = None
    pts = []
    for r in rows:
        t = datetime.fromisoformat(r['time']).timestamp()
        t0 = t0 or t
        pts.append((t - t0, r))
    def chart(title, getter, ymax=None, cls='b'):
        return f"<h2>{_esc(title)}</h2><div class='card'>{_line([(t / 60, getter(r)) for t, r in pts], ymax, cls=cls)}<p class='sub'>x axis: minutes since {_esc(s['first'])}</p></div>"
    hang_rows = ''.join(f"<tr><td>{_esc(k)}</td><td>{v['count']}</td><td>{v['total_s']} s</td><td>{v['worst_s']} s</td></tr>"
                        for k, v in s['hangs_by_app'].items()) or "<tr><td colspan=4>No app stopped responding.</td></tr>"
    hog_rows = ''.join(f"<tr><td>{_esc(k)}</td><td>{v}%</td></tr>" for k, v in s['top_cpu_avg_pct_one_core'])
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Performance Journal</title><style>
:root{{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1f;--mu:#5f6368;--ln:#d9d9d6;--a:#c8402f;--b:#2f6fb0}}
@media (prefers-color-scheme:dark){{:root{{--bg:#141416;--card:#1d1d20;--ink:#ececee;--mu:#a2a2a8;--ln:#34343a;--a:#ff6b57;--b:#6aa8ff}}}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,Segoe UI,sans-serif}}main{{max-width:1040px;margin:auto;padding:20px 16px 50px}}
.card{{background:var(--card);border:1px solid var(--ln);border-radius:12px;padding:14px 16px;margin:12px 0}}.sub{{color:var(--mu);font-size:14px}}
svg{{width:100%;height:auto}}svg .g{{stroke:var(--ln)}}svg text{{fill:var(--ink);font-size:12px}}svg .ax{{fill:var(--mu)}}svg .l{{fill:none;stroke-width:1.4}}svg .a{{stroke:var(--a)}}svg .b{{stroke:var(--b)}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid var(--ln);padding:5px 8px;text-align:left}}</style></head><body><main>
<h1>Performance journal, {_esc(day)}</h1><p class="sub">{s['samples']} samples from {_esc(s['first'])} to {_esc(s['last'])}, every {INTERVAL_S} s. Measured only.</p>
<h2>Apps that stopped responding</h2><div class="card"><table><tr><th>App</th><th>Times</th><th>Total</th><th>Worst</th></tr>{hang_rows}</table></div>
<h2>Average CPU use by app (% of one core)</h2><div class="card"><table><tr><th>App</th><th>Average</th></tr>{hog_rows}</table></div>
{chart('CPU total (%)', lambda r: r.get('cpu_total_pct'), 100, 'a')}
{chart('CPU package power (W)', lambda r: r.get('cpu_package_w'))}
{chart('Free RAM (MB)', lambda r: r.get('ram_available_mb'))}
{chart('Page faults per second', lambda r: r.get('page_faults_s'))}
{chart('Pages read from disk per second', lambda r: r.get('hard_fault_reads_s'), None, 'a')}
{chart('GPU power (W)', lambda r: (r.get('gpu') or {}).get('power_draw_instant'))}
<p class="sub">Summary JSON: {_esc(json.dumps({k: v for k, v in s.items() if k not in ('hangs_by_app', 'top_cpu_avg_pct_one_core')}))}</p>
</main></body></html>"""
    out = JOURNAL / f'journal-{day}.html'
    out.write_text(page, encoding='utf-8')
    return out


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description='Always-on performance journal')
    ap.add_argument('--interval', type=float, default=INTERVAL_S)
    ap.add_argument('--minutes', type=float, default=0, help='stop after this long (default: run until stopped)')
    ap.add_argument('--report-only', action='store_true', help="write today's HTML report and exit")
    args = ap.parse_args(argv)
    if args.report_only:
        print(write_daily_report())
        return 0
    run(args.interval, args.minutes * 60 if args.minutes else None)
    print(write_daily_report())
    return 0


if __name__ == '__main__':
    sys.exit(main())
