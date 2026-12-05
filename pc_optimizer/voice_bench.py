"""Voice and audio benchmark: does using the microphone make the game hitch?

Two sensors, recorded at the same time:
- Microphone sessions per process through the Windows Core Audio session API (mic_sessions.ps1, read only).
- Every presented frame from PresentMon (ETW; needs admin or Performance Log Users, so it goes
  through the labeled elevation helper).
The analysis compares frame times while the game's microphone session is active against while it is not,
and looks for a single stall right when the mic opens. The verdict follows the numbers only.

Reproduce: python -m pc_optimizer.voice_bench --game gmod.exe   (10 min on the first run after boot, then 5 min)
Then press the voice key a few times with pauses in between. Re-analyse saved files:
python -m pc_optimizer.voice_bench --analyze-only --mic mic.csv --frames frames.csv
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta
import html
import io
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

SPIKE_FLOOR_MS = 50.0       # a frame slower than this (or 3x the median) is a spike
HITCH_FLOOR_MS = 100.0      # a stall at least this long within 1 s of the mic opening is a start hitch
DEFAULT_SECONDS = 300       # normal recording window
FIRST_BOOT_SECONDS = 600    # the first run after each boot records longer: post-boot problems show up there
HERE = Path(__file__).resolve().parent
MIC_SCRIPT = HERE / 'resources' / 'mic_sessions.ps1'
OUT_DIR = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'PCOptimizer' / 'voice-bench'


def _when(text):
    text = text.strip()
    if '.' in text:
        whole, frac = text.split('.', 1)
        text = f'{whole}.{frac[:6]}'
    return datetime.fromisoformat(text)


def parse_mic_csv(text, process):
    wanted = process.lower().removesuffix('.exe')
    events = []
    for row in csv.DictReader(io.StringIO(text.lstrip('\ufeff'))):
        if (row.get('process') or '').lower() == wanted:
            events.append(dict(time=_when(row['time']), state=row['state'], device=row['device']))
    return sorted(events, key=lambda e: e['time'])


def pick_voice_process(text):
    """The process whose mic session switches on most is doing push to talk (Steam Voice for GMod).

    Only real off to on switches count; the state a process is first seen in does not.
    """
    last, opens = {}, {}
    rows = sorted(csv.DictReader(io.StringIO(text.lstrip('﻿'))), key=lambda r: r.get('time', ''))
    for row in rows:
        name = (row.get('process') or '').lower()
        if not name or name == 'idle':
            continue
        key = (name, row.get('device'))
        if row.get('state') == 'active' and last.get(key) == 'inactive':
            opens[name] = opens.get(name, 0) + 1
        last[key] = row.get('state')
    return max(opens, key=opens.get) if opens else None


def align_frames(frames, window, utc_offset=None):
    """Pick the clock shift (none, +offset or -offset) that puts the frames inside the recording window."""
    offset = _local_offset() if utc_offset is None else utc_offset
    start, end = window
    best = (-1, timedelta(0))
    for shift in (timedelta(0), -offset, offset):
        inside = sum(1 for f in frames if start - timedelta(minutes=2) <= f['time'] + shift <= end + timedelta(minutes=2))
        if inside > best[0]:
            best = (inside, shift)
    shift = best[1]
    return [dict(f, time=f['time'] + shift) for f in frames], shift


def _local_offset():
    return datetime.now().astimezone().utcoffset()


def parse_presentmon_csv(text, application, utc_offset=None):
    """PresentMon 2.x with --date_time writes UTC dates into TimeInSeconds; convert to local time."""
    reader = csv.DictReader(io.StringIO(text.lstrip('﻿')))
    columns = {c.lower(): c for c in reader.fieldnames or []}
    time_col = next((columns[c] for c in ('timeindatetime', 'timeinutc', 'timeinseconds') if c in columns), None)
    ms_col = columns.get('msbetweenpresents')
    if time_col is None or ms_col is None:
        raise ValueError('PresentMon output needs a time column and msBetweenPresents; record with --date_time --v1_metrics.')
    offset = _local_offset() if utc_offset is None else utc_offset
    frames = []
    for row in reader:
        if (row.get('Application') or '').lower() != application.lower():
            continue
        try:
            stamp = row[time_col]
            when = _when(stamp) + offset if '-' in stamp else None
            if when is None:
                raise ValueError('seconds-only time column; record with --date_time')
            frames.append(dict(time=when, ms=float(row[ms_col])))
        except (KeyError, ValueError):
            continue
    return sorted(frames, key=lambda f: f['time'])


def active_intervals(events, end):
    spans, opened = [], {}
    for e in events:
        if e['state'] == 'active' and e['device'] not in opened:
            opened[e['device']] = e['time']
        elif e['state'] != 'active' and e['device'] in opened:
            spans.append((opened.pop(e['device']), e['time']))
    spans += [(start, end) for start in opened.values()]
    return sorted(spans)


def _stats(values, seconds):
    if not values:
        return dict(frames=0, median_ms=None, p99_ms=None, spikes=0, spikes_per_min=0.0, seconds=round(seconds, 1))
    ordered = sorted(v for v, _ in values)
    spikes = sum(1 for _, spike in values if spike)
    return dict(frames=len(values), median_ms=round(statistics.median(ordered), 2),
                p99_ms=round(ordered[min(len(ordered) - 1, int(0.99 * (len(ordered) - 1)))], 2),
                spikes=spikes, spikes_per_min=round(spikes / max(seconds, 1e-6) * 60, 1), seconds=round(seconds, 1))


def correlate(frames, events, end):
    if len(frames) < 20:
        return dict(verdict='insufficient_data', detail='Fewer than 20 frames were recorded.')
    spans = active_intervals(events, end)
    if not spans:
        return dict(verdict='mic_never_opened', detail='The game never opened the microphone during the recording.')
    median = statistics.median(f['ms'] for f in frames)
    threshold = max(SPIKE_FLOOR_MS, 3 * median)
    opened, closed = [], []
    for f in frames:
        is_open = any(start <= f['time'] < stop for start, stop in spans)
        (opened if is_open else closed).append((f['ms'], f['ms'] > threshold))
    open_s = sum((stop - start).total_seconds() for start, stop in spans)
    total_s = (end - frames[0]['time']).total_seconds()
    mic_open, mic_closed = _stats(opened, open_s), _stats(closed, max(total_s - open_s, 0.0))
    hitch_floor = max(HITCH_FLOOR_MS, 5 * median)
    hitches = []
    for start, _ in spans:
        window = [f['ms'] for f in frames if start <= f['time'] < start + timedelta(seconds=1) and f['ms'] >= hitch_floor]
        if window:
            hitches.append(max(window))
    more = mic_open['spikes'] >= 3 and mic_open['spikes_per_min'] > 2 * mic_closed['spikes_per_min'] + 1
    if more:
        verdict, detail = 'voice_spikes', 'Frame spikes are much more frequent while the microphone is open.'
    elif hitches:
        verdict, detail = 'mic_open_hitch', 'The game stalls once right when the microphone opens.'
    else:
        verdict, detail = 'no_voice_effect', 'Frame times are the same with the microphone open or closed.'
    return dict(verdict=verdict, detail=detail, spike_threshold_ms=round(threshold, 1), median_ms=round(median, 2),
                mic_open=mic_open, mic_closed=mic_closed, start_hitches=hitches, mic_opens=len(spans))


# ---------------------------------------------------------------- report

def _chart(frames, spans, width=1000, height=220):
    if not frames:
        return ''
    t0, t1 = frames[0]['time'], frames[-1]['time']
    span = max((t1 - t0).total_seconds(), 1e-3)
    top = max(100.0, max(f['ms'] for f in frames))
    x = lambda t: 40 + (width - 60) * (t - t0).total_seconds() / span
    y = lambda ms: height - 30 - (height - 50) * min(ms, top) / top
    parts = [f'<svg viewBox="0 0 {width} {height}" class="chart" role="img" aria-label="Frame time with microphone open spans">']
    for start, stop in spans:
        parts.append(f'<rect x="{x(max(start, t0)):.1f}" y="10" width="{max(1.0, x(min(stop, t1)) - x(max(start, t0))):.1f}" '
                     f'height="{height - 40}" class="open"><title>Mic open</title></rect>')
    step = max(1, len(frames) // 2000)
    points = ' '.join(f'{x(f["time"]):.1f},{y(f["ms"]):.1f}' for f in frames[::step])
    parts.append(f'<polyline points="{points}" class="line"/>')
    for ms in (16.7, 50, 100):
        if ms < top:
            parts.append(f'<line x1="40" x2="{width - 20}" y1="{y(ms):.1f}" y2="{y(ms):.1f}" class="grid"/>'
                         f'<text x="4" y="{y(ms) + 4:.1f}" class="tick">{ms:g} ms</text>')
    parts.append(f'<text x="40" y="{height - 8}" class="tick">{t0:%H:%M:%S}</text>'
                 f'<text x="{width - 80}" y="{height - 8}" class="tick">{t1:%H:%M:%S}</text></svg>')
    return ''.join(parts)


def _row(name, s):
    return (f'<tr><td>{name}</td><td>{s["seconds"]}</td><td>{s["frames"]}</td><td>{s["median_ms"]}</td>'
            f'<td>{s["p99_ms"]}</td><td>{s["spikes"]}</td><td>{s["spikes_per_min"]}</td></tr>')


def render_html(result, frames, events, meta):
    end = frames[-1]['time'] if frames else datetime.now()
    spans = active_intervals(events, end)
    plain = {'voice_spikes': 'Yes. Using the microphone makes the game stutter.',
             'mic_open_hitch': 'Partly. The game freezes briefly each time the microphone switches on.',
             'no_voice_effect': 'No. The game runs the same with the microphone on or off.',
             'mic_never_opened': 'Not tested. The game never opened the microphone.',
             'insufficient_data': 'Not tested. Too few frames were recorded.'}[result['verdict']]
    table = ''
    if 'mic_open' in result:
        table = ('<table><thead><tr><th></th><th>Seconds</th><th>Frames</th><th>Median ms</th><th>99th pct ms</th>'
                 '<th>Spikes</th><th>Spikes per min</th></tr></thead><tbody>'
                 + _row('Mic open', result['mic_open']) + _row('Mic closed', result['mic_closed']) + '</tbody></table>'
                 f'<p>Spike means a frame slower than {result["spike_threshold_ms"]} ms. Mic opened {result["mic_opens"]} times; '
                 f'stalls right after opening: {", ".join(f"{h:.0f} ms" for h in result["start_hitches"]) or "none"}.</p>')
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Voice Benchmark</title><style>
:root{{--bg:#fff;--fg:#1f2328;--muted:#59636e;--card:#f6f8fa;--line:#d0d7de;--open:rgba(210,153,34,.25)}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0d1117;--fg:#e6edf3;--muted:#8b949e;--card:#161b22;--line:#30363d;--open:rgba(210,153,34,.25)}}}}
body{{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:15px/1.5 "Segoe UI",system-ui,sans-serif;max-width:1040px}}
.chart{{width:100%;height:auto;background:var(--card);border:1px solid var(--line);border-radius:8px}}
.line{{fill:none;stroke:#58a6ff;stroke-width:1}} .open{{fill:var(--open)}} .grid{{stroke:var(--line);stroke-dasharray:4 4}} .tick{{fill:var(--muted);font-size:12px}}
table{{border-collapse:collapse;width:100%;margin-top:12px}} td,th{{border-bottom:1px solid var(--line);padding:6px;text-align:left}} .muted{{color:var(--muted)}}
</style></head><body>
<h1>Voice Benchmark: {html.escape(meta.get("game", ""))}</h1>
<p><b>Does the microphone cause lag? {html.escape(plain)}</b></p>
<p class="muted">{html.escape(result.get("detail", ""))} Microphone: {html.escape(meta.get("mic", "unknown"))}.
Shaded areas are when the game had the microphone open; the line is time per frame (lower is smoother).</p>
{_chart(frames, spans)}
{table}
<p class="muted">Recorded with PresentMon (every frame) and the Windows Core Audio session API (microphone state), generated by pc_optimizer.voice_bench.</p>
</body></html>'''


def render_markdown(result, meta):
    lines = [f'# Voice Benchmark: {meta.get("game")}', '', f'Verdict: **{result["verdict"]}**. {result.get("detail", "")}', '']
    if 'mic_open' in result:
        lines += ['| | Seconds | Frames | Median ms | 99th pct ms | Spikes | Spikes/min |', '|---|---|---|---|---|---|---|']
        for name, key in (('Mic open', 'mic_open'), ('Mic closed', 'mic_closed')):
            s = result[key]
            lines.append(f'| {name} | {s["seconds"]} | {s["frames"]} | {s["median_ms"]} | {s["p99_ms"]} | {s["spikes"]} | {s["spikes_per_min"]} |')
        lines += ['', f'Mic opened {result["mic_opens"]} times. Start stalls: {result["start_hitches"] or "none"}.']
    return '\n'.join(lines) + '\n'


# ---------------------------------------------------------------- recording window

def _boot_time():
    import psutil
    return psutil.boot_time()


def default_seconds(state_path=None, boot_time=None):
    """10 minutes for the first run after a boot, 5 minutes after that."""
    state_path = Path(state_path) if state_path else OUT_DIR / 'voice-bench-state.json'
    boot = _boot_time() if boot_time is None else boot_time
    try:
        last = json.loads(state_path.read_text(encoding='utf-8')).get('boot_time')
    except (OSError, ValueError, AttributeError):
        last = None
    first = last is None or abs(float(last) - float(boot)) > 1.0
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(dict(boot_time=boot)), encoding='utf-8')
    return FIRST_BOOT_SECONDS if first else DEFAULT_SECONDS


# ---------------------------------------------------------------- recording

def _hidden(cmd, **kw):
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
    return subprocess.Popen(cmd, creationflags=flags, **kw)


def record(game, seconds, folder):
    from .frame_capture import find_presentmon
    folder.mkdir(parents=True, exist_ok=True)
    mic_csv, frames_csv = folder / 'mic.csv', folder / 'frames.csv'
    powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    mic = _hidden([str(powershell), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(MIC_SCRIPT),
                   '-Seconds', str(seconds + 10), '-Out', str(mic_csv)])
    presentmon = find_presentmon()
    if not presentmon:
        raise RuntimeError('PresentMon is not installed; see docs/GAMING_TOOLS.md.')
    script = folder / 'frames.ps1'
    quote = lambda v: "'" + str(v).replace("'", "''") + "'"
    script.write_text('param([string]$RequestedBy)\n'
                      f'$RequestedBy | Out-File -LiteralPath {quote(folder / "frames.log")} -Encoding utf8\n'
                      f'& {quote(presentmon)} --process_name {quote(game)} --output_file {quote(frames_csv)} --date_time '
                      f'--v1_metrics --no_console_stats --timed {int(seconds)} --terminate_after_timed --session_name PCOptVoiceBench\n',
                      encoding='utf-8-sig')
    wrapper = Path.home() / '.local' / 'bin' / 'Invoke-LabeledElevation.ps1'
    subprocess.run([str(powershell), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', str(wrapper),
                    '-App', 'PC Optimizer', '-Session', 'Voice benchmark',
                    '-Reason', f'Record {game} frame times with PresentMon for {seconds} s (read only)', '-Script', str(script), '-Wait'],
                   creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0, timeout=seconds + 300)
    mic.wait(timeout=60)
    return mic_csv, frames_csv


def analyze(mic_csv, frames_csv, game, folder):
    mic_text = Path(mic_csv).read_text(encoding='utf-8-sig', errors='replace')
    stamps = [_when(r['time']) for r in csv.DictReader(io.StringIO(mic_text.lstrip('﻿'))) if r.get('time')]
    frames = parse_presentmon_csv(Path(frames_csv).read_text(encoding='utf-8-sig', errors='replace'), game, utc_offset=timedelta(0))
    if stamps:
        frames, _ = align_frames(frames, (min(stamps), max(stamps) + timedelta(seconds=200)))
    voice_process = pick_voice_process(mic_text) or game
    events = parse_mic_csv(mic_text, voice_process)
    end = frames[-1]['time'] if frames else datetime.now()
    result = correlate(frames, events, end)
    meta = dict(game=game, mic=events[0]['device'] if events else 'unknown', voice_process=voice_process)
    result['voice_process'] = voice_process
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'voice-bench.json').write_text(json.dumps(result, indent=1, default=str), encoding='utf-8')
    (folder / 'voice-bench.md').write_text(render_markdown(result, meta), encoding='utf-8')
    (folder / 'voice-bench.html').write_text(render_html(result, frames, events, meta), encoding='utf-8')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='Measure whether voice chat makes a game stutter.')
    parser.add_argument('--game', default='gmod.exe')
    parser.add_argument('--seconds', type=int, default=None, help='default: 600 for the first run after boot, else 300')
    parser.add_argument('--analyze-only', action='store_true')
    parser.add_argument('--mic')
    parser.add_argument('--frames')
    parser.add_argument('--out')
    args = parser.parse_args(argv)
    folder = Path(args.out) if args.out else OUT_DIR / time.strftime('%Y%m%d-%H%M%S')
    if args.analyze_only:
        mic_csv, frames_csv = args.mic, args.frames
    else:
        mic_csv, frames_csv = record(args.game, args.seconds or default_seconds(), folder)
    result = analyze(mic_csv, frames_csv, args.game, folder)
    print(json.dumps(dict(verdict=result['verdict'], report=str(folder / 'voice-bench.html')), default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main())
