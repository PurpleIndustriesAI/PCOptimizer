"""Bounded loading evidence. Observe public logs and counters, never control a game."""
from datetime import datetime
import html
import json
import math
from pathlib import Path, PureWindowsPath
import re
import time

READ_LIMIT = 256 * 1024
MAX_AGE = 600
STAMP = re.compile(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)$')
REQUEST = re.compile(r'^\[AppID 4000\] Download item (\d{1,20}) requested by app$')
RESULT = re.compile(r'^\[AppID 4000\] Download item (\d{1,20}) result : (OK|[A-Za-z ]{1,60})$')
PHASE = re.compile(r'^AppID 4000 Workshop update changed : ([A-Za-z, ]{1,100})$')
SIZE = re.compile(r'^AppID 4000 update started : download \d+/(\d+), .* stage \d+/(\d+) $')


def number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return value
    return None


def steam_activity(text, now=None):
    """Allowlisted fields only. Old and future records cannot establish current work."""
    now = time.time() if now is None else now
    events = []
    for line in text.splitlines():
        match = STAMP.fullmatch(line[:2048])
        if not match:
            continue
        try:
            epoch = datetime.strptime(match[1], '%Y-%m-%d %H:%M:%S').timestamp()
        except ValueError:
            continue
        if not 0 <= now - epoch <= MAX_AGE:
            continue
        body = match[2]
        item, result, phase, size = REQUEST.fullmatch(body), RESULT.fullmatch(body), PHASE.fullmatch(body), SIZE.fullmatch(body)
        row = {'time': match[1], 'epoch': epoch}
        if item:
            row.update(kind='requested', item=item[1])
        elif result:
            row.update(kind='result', item=result[1], result=result[2])
        elif phase:
            row.update(kind='phase', phase=phase[1].strip(' ,'))
        elif size:
            row.update(kind='size', download_bytes=int(size[1]), staged_bytes=int(size[2]))
        else:
            continue
        events.append(row)
    return sorted(events, key=lambda event: event['epoch'])[-40:]


class SteamLoadingReader:
    """Read at most two bounded log tails per sample, cached until each file changes."""
    def __init__(self, roots=None):
        if roots is None:
            from .steam_library import steam_roots
            roots = steam_roots()
        self.paths = [Path(root)/'logs'/name for root in roots[:1]
                      for name in ('content_log.txt', 'workshop_log.txt')]
        self.cache = {}

    def sample(self, now=None):
        events, readable = [], 0
        for path in self.paths:
            try:
                stat = path.stat()
                signature = (stat.st_mtime_ns, stat.st_size)
                cached = self.cache.get(path)
                if cached is None or cached[0] != signature:
                    with path.open('rb') as stream:
                        offset = max(0, stat.st_size - READ_LIMIT)
                        stream.seek(offset)
                        raw = stream.read(READ_LIMIT)
                    if offset:
                        raw = raw.partition(b'\n')[2]
                    cached = (signature, raw.decode('utf-8', errors='replace'))
                    self.cache[path] = cached
                events.extend(steam_activity(cached[1], now))
                readable += 1
            except OSError:
                self.cache.pop(path, None)
        return {'status': 'available' if readable else 'unavailable',
                'events': sorted(events, key=lambda event: event['epoch'])[-40:]}


def loading_context(executable, attribution, steam):
    drive = PureWindowsPath(executable or '').drive.upper()
    disks = (attribution or {}).get('disks') or {}
    # Do not assign another volume's delay to the game.
    matches = [dict(value, counter=name) for name, value in disks.items()
               if drive and drive in name.upper().split() and isinstance(value, dict)]
    return {'game_drive': drive or None, 'disks': matches,
            'steam': steam or {'status': 'unavailable', 'events': []}}


def diagnose(rows):
    """Correlation over the retained window, not an assertion about engine internals."""
    delays, events, processes = [], {}, {}
    for row in rows:
        context = row.get('loading') or {}
        for disk in context.get('disks', []):
            latency = max(number(disk.get('read_latency_ms')) or 0,
                          number(disk.get('write_latency_ms')) or 0)
            queue = number(disk.get('queue')) or 0
            busy = number(disk.get('busy_pct')) or 0
            if latency >= 100 and (busy >= 90 or queue >= 2):
                delays.append({'time': row.get('timestamp'), 'latency_ms': latency,
                               'queue': queue, 'counter': disk.get('counter')})
        for event in context.get('steam', {}).get('events', []):
            events[(event['epoch'], event['kind'], event.get('item'), event.get('phase'))] = event
        for proc in (row.get('attribution') or {}).get('proc_usage') or []:
            rate = number(proc.get('io_bps'))
            if rate is not None:
                key = (proc.get('pid'), str(proc.get('name', ''))[:80])
                processes[key] = max(rate, processes.get(key, 0))
    evidence = sorted(events.values(), key=lambda event: event['epoch'])[-40:]
    # A request or phase must overlap a pressured sample within 120 seconds.
    # A recent completed job on its own is not an active download.
    overlap = False
    for delay in delays:
        try:
            epoch = datetime.fromisoformat(delay['time']).timestamp()
        except (TypeError, ValueError):
            continue
        preceding = [event for event in evidence if 0 <= epoch - event['epoch'] <= 120
                     and event['kind'] in ('requested', 'phase', 'result')]
        if preceding:
            last = preceding[-1]
            if last['kind'] == 'requested' or (last['kind'] == 'phase' and last['phase'] != 'None'):
                overlap = True
    if delays and overlap:
        classification = 'storage_with_workshop'
        summary = 'Game drive delays overlap a GMod Workshop transfer. Storage contention is an RCA candidate.'
    elif delays:
        classification = 'storage_delay'
        summary = 'Game drive delays were recorded. The responsible operation is not established.'
    else:
        classification = 'unresolved'
        summary = 'No matching game drive stall was established. Loading and addon work remain possible.'
    return {'classification': classification, 'summary': summary,
            'peak_latency_ms': max((d['latency_ms'] for d in delays), default=None),
            'pressure_samples': len(delays), 'storage_samples': delays[-48:], 'steam_events': evidence,
            'process_io_peaks': [{'pid': key[0], 'name': key[1], 'io_bps': rate}
                                 for key, rate in sorted(processes.items(), key=lambda item: -item[1])[:8]],
            'limits': 'Process I/O includes file, network and device activity. It does not identify a disk writer by itself. A download result does not prove that loading or rendering completed.',
            'advice': 'Allow required server content to finish. Limit Steam download speed if transfers coincide with stalls. Do not kill the game, disable Workshop, clear caches or start file verification automatically during loading.'}


def write_report(directory, report):
    """Save the same complete evidence in an offline page and Markdown."""
    directory = Path(directory)
    diagnosis = report['loading_diagnosis']
    payload = json.dumps(report, indent=2, ensure_ascii=True)
    title = 'Game loading and hang evidence'
    summary = diagnosis['summary']
    md = f'# {title}\n\n{summary}\n\n{diagnosis["advice"]}\n\n{diagnosis["limits"]}\n\n## Full evidence\n\n```json\n{payload}\n```\n'
    comparison_link=''
    if report.get('episode_comparison_report'):
        comparison=Path(report['episode_comparison_report'])
        if comparison.parent.resolve()==(directory/'episodes').resolve() and comparison.suffix=='.html':
            md=f'[Full episode and recovery comparison](<{comparison}>)\n\n'+md
            comparison_link='<p><a href="'+html.escape(comparison.as_uri(),quote=True)+'">Full episode and recovery comparison</a></p>'
    points = diagnosis['storage_samples']
    peak = max((row['latency_ms'] for row in points), default=1)
    bars = ''.join(f'<rect x="{i*16}" y="{100-row["latency_ms"]/peak*90:.2f}" width="12" height="{row["latency_ms"]/peak*90:.2f}" fill="#b45309"/>' for i, row in enumerate(points))
    chart = (f'<figure><svg role="img" aria-label="Storage delay per pressure sample" viewBox="0 0 {max(160,len(points)*16)} 110">{bars}</svg><figcaption>Storage delay per pressure sample. Peak {peak:.1f} ms. Full sample times appear below.</figcaption></figure>' if points else '<p>No matching storage pressure samples were recorded.</p>')
    page = f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title><style>:root{{color-scheme:light dark}}body{{font:16px/1.6 system-ui;max-width:960px;margin:2rem auto;padding:1rem}}h1{{line-height:1.2}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}}svg{{width:100%;max-height:170px}}figure{{margin:1rem 0;padding:1rem;border:1px solid #888;border-radius:12px}}</style><h1>{title}</h1><p>{html.escape(summary)}</p><p>{html.escape(diagnosis['advice'])}</p>{chart}<p>{html.escape(diagnosis['limits'])}</p><details><summary>Full evidence</summary><pre>{html.escape(payload)}</pre></details></html>'''
    for suffix, text in (('md', md), ('html', page)):
        if suffix=='html':text=text.replace('<h1>',comparison_link+'<h1>',1)
        path = directory/f'latest.{suffix}'
        tmp = path.with_suffix(path.suffix+'.tmp')
        tmp.write_text(text, encoding='utf-8')
        tmp.replace(path)
