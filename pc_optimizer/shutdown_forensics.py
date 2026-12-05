"""Why did the machine go down? Evidence based shutdown and crash classification for Windows, Linux and macOS.

Rules that keep false positives down:
- A Windows Kernel-Power 41 is only "power loss or hard reset" when there is no bugcheck, no power button
  timestamp, no long press flag and no sleep transition. A held power button is reported as such.
- On Linux a boot that ends without a shutdown or panic trace is "abrupt, cause unknown": the journal cannot
  tell a held button from a power cut, so it is never labelled a power loss.
- macOS reports its own cause code; unknown codes are shown as numbers, not guessed.
Every incident carries the evidence it was classified from.

Run: python -m pc_optimizer.shutdown_forensics [--days 14] [--out DIR]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import html
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

NS = '{http://schemas.microsoft.com/win/2004/08/events/event}'
BUGCHECKS = {
    0x0A: 'IRQL_NOT_LESS_OR_EQUAL', 0x19: 'BAD_POOL_HEADER', 0x1A: 'MEMORY_MANAGEMENT', 0x1E: 'KMODE_EXCEPTION_NOT_HANDLED',
    0x3B: 'SYSTEM_SERVICE_EXCEPTION', 0x50: 'PAGE_FAULT_IN_NONPAGED_AREA', 0x7E: 'SYSTEM_THREAD_EXCEPTION_NOT_HANDLED',
    0x9F: 'DRIVER_POWER_STATE_FAILURE', 0xD1: 'DRIVER_IRQL_NOT_LESS_OR_EQUAL', 0xEF: 'CRITICAL_PROCESS_DIED',
    0x101: 'CLOCK_WATCHDOG_TIMEOUT', 0x116: 'VIDEO_TDR_FAILURE', 0x117: 'VIDEO_TDR_TIMEOUT_DETECTED',
    0x124: 'WHEA_UNCORRECTABLE_ERROR', 0x133: 'DPC_WATCHDOG_VIOLATION', 0x139: 'KERNEL_SECURITY_CHECK_FAILURE',
}
KINDS = {
    'forced_power_button': ('Forced off: power button held','#d29922', 'Someone held the power button (often to escape a freeze).'),
    'crash_bugcheck': ('Windows crash (blue screen)', '#f85149', 'Windows stopped with a bugcheck code.'),
    'crash_kernel_panic': ('Kernel panic', '#f85149', 'The kernel crashed.'),
    'failed_resume_from_sleep': ('Failed to wake from sleep', '#a371f7', 'The PC went down during a sleep or wake transition.'),
    'power_loss_or_hard_reset': ('Power loss or hard reset', '#ff7b72', 'Power vanished with no crash and no button press recorded.'),
    'power_loss': ('Power loss', '#ff7b72', 'macOS recorded that power was removed.'),
    'abrupt_end_unknown_cause': ('Abrupt end, cause unknown', '#8b949e', 'The log just stops; a held button and a power cut look the same.'),
    'unknown_code': ('Unknown cause code', '#8b949e', 'The OS reported a code this tool does not interpret.'),
    'clean': ('Clean shutdown', '#3fb950', 'A normal shutdown or restart.'),
}


# ---------------------------------------------------------------- Windows

def parse_event_xml(text):
    root = ET.fromstring(text)
    system = root.find(f'{NS}System')
    stamp = system.find(f'{NS}TimeCreated').get('SystemTime')
    whole, _, frac = stamp.rstrip('Z').partition('.')
    when = datetime.fromisoformat(whole).replace(tzinfo=timezone.utc)
    if frac:
        when = when.replace(microsecond=int(frac[:6].ljust(6, '0')))
    data = {}
    for item in root.iter(f'{NS}Data'):
        if item.get('Name'):
            data[item.get('Name')] = item.text or ''
    return dict(id=int(system.find(f'{NS}EventID').text), provider=system.find(f'{NS}Provider').get('Name'), time=when, data=data)


def read_windows_events(days=14):
    """System log events of the last `days`, newest last, read through wevtapi (no PowerShell)."""
    import ctypes
    from ctypes import wintypes
    wevt = ctypes.WinDLL('wevtapi', use_last_error=True)
    wevt.EvtQuery.restype = ctypes.c_void_p
    wevt.EvtQuery.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    wevt.EvtNext.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), wintypes.DWORD, wintypes.DWORD,
                             ctypes.POINTER(wintypes.DWORD)]
    wevt.EvtRender.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                               ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
    wevt.EvtClose.argtypes = [ctypes.c_void_p]
    ms = int(timedelta(days=days).total_seconds() * 1000)
    query = wevt.EvtQuery(None, 'System', f'*[System[TimeCreated[timediff(@SystemTime) <= {ms}]]]', 0x1)
    if not query:
        raise OSError(ctypes.get_last_error(), 'EvtQuery failed')
    events, batch = [], (ctypes.c_void_p * 64)()
    try:
        while True:
            returned = wintypes.DWORD()
            if not wevt.EvtNext(query, 64, batch, 2000, 0, ctypes.byref(returned)):
                break
            for i in range(returned.value):
                handle = batch[i]
                used, props = wintypes.DWORD(), wintypes.DWORD()
                wevt.EvtRender(None, handle, 1, 0, None, ctypes.byref(used), ctypes.byref(props))
                buffer = ctypes.create_unicode_buffer(used.value // 2 + 1)
                if wevt.EvtRender(None, handle, 1, used.value, buffer, ctypes.byref(used), ctypes.byref(props)):
                    try:
                        events.append(parse_event_xml(buffer.value))
                    except (ET.ParseError, AttributeError, ValueError):
                        pass
                wevt.EvtClose(handle)
    finally:
        wevt.EvtClose(query)
    return sorted(events, key=lambda e: e['time'])


def _flag(value):
    return str(value).strip().lower() in ('true', '1')


def _int(value):
    try:
        return int(str(value), 0)
    except (TypeError, ValueError):
        return 0


def classify_windows(event, before, context=None):
    """One Kernel-Power 41. `before` are events from before that boot (for the last alive time)."""
    d = event.get('data', {})
    bugcheck, button = _int(d.get('BugcheckCode')), _int(d.get('PowerButtonTimestamp'))
    long_press, sleeping = _flag(d.get('LongPowerButtonPressDetected')), _int(d.get('SleepInProgress'))
    evidence = [f'Kernel-Power 41 at {event["time"].isoformat()}',
                f'BugcheckCode={bugcheck}, PowerButtonTimestamp={button}, LongPowerButtonPressDetected={long_press}, SleepInProgress={sleeping}']
    if bugcheck:
        kind, confidence = 'crash_bugcheck', 'high'
        detail = f'Bugcheck 0x{bugcheck:X} {BUGCHECKS.get(bugcheck, "(name not in table)")}'
    elif button or long_press:
        kind, confidence, detail = 'forced_power_button', 'high', 'The power button was held down until the PC turned off.'
    elif sleeping:
        kind, confidence, detail = 'failed_resume_from_sleep', 'medium', f'Sleep state {sleeping} was in progress.'
    else:
        kind, confidence = 'power_loss_or_hard_reset', 'medium'
        detail = 'No crash code and no button press recorded. A PSU trip, a cable, or a hard hang that reset the PC all look like this.'
    last_alive = max((e['time'] for e in before), default=None)
    return dict(platform='windows', time=event['time'].isoformat(), kind=kind, confidence=confidence, detail=detail,
                evidence=evidence, last_alive=last_alive.isoformat() if last_alive else None, context=context or {})


def incidents_windows(events):
    """Kernel-Power 41 events become incidents; planned shutdowns (1074, 13, 109) never do."""
    events = sorted(events, key=lambda e: e['time'])
    found = []
    for index, event in enumerate(events):
        if event['id'] != 41 or event.get('provider') != 'Microsoft-Windows-Kernel-Power':
            continue
        boot = max((e['time'] for e in events[:index] if e['id'] == 12 and 'Kernel-General' in e.get('provider', '')),
                   default=event['time'])
        before = [e for e in events if e['time'] < boot and not (e['id'] == 12 and e['time'] == boot)]
        day = event['time'] - timedelta(hours=24)
        whea = sum(1 for e in events if 'WHEA' in e.get('provider', '') and day <= e['time'] <= event['time'])
        found.append(classify_windows(event, before, dict(whea_corrected_24h=whea)))
    return found


# ---------------------------------------------------------------- Linux

PANIC = re.compile(r'Kernel panic|BUG: |Oops|general protection fault|soft lockup|hard LOCKUP|Unable to handle kernel', re.I)
CLEAN = re.compile(r'Reached target (System )?(Power[ -]?Off|Reboot|Halt|Shutdown)|Journal stopped|systemd-shutdown|'
                   r'Powering off|Rebooting\.|Halting|reboot: (Power down|Restarting system)', re.I)
HARDWARE = re.compile(r'mce: |Hardware Error|EDAC|PCIe Bus Error|AER:', re.I)


def classify_linux_boot(boot_id, tail, pstore_files, end_time=None):
    messages = [str(m.get('MESSAGE', '')) for m in tail]
    hardware = sum(1 for m in messages if HARDWARE.search(m))
    base = dict(platform='linux', time=end_time, boot=boot_id, context=dict(hardware_errors_in_tail=hardware))
    panic = next((m for m in messages if PANIC.search(m)), None)
    if panic or pstore_files:
        evidence = ([f'journal: {panic}'] if panic else []) + [f'pstore: {f}' for f in pstore_files]
        return dict(base, kind='crash_kernel_panic', confidence='high', detail='Kernel crash trace found.', evidence=evidence)
    clean = next((m for m in reversed(messages) if CLEAN.search(m)), None)
    if clean:
        return dict(base, kind='clean', confidence='high', detail='Shutdown sequence reached the end.', evidence=[f'journal: {clean}'])
    return dict(base, kind='abrupt_end_unknown_cause', confidence='low',
                detail='The journal stops with no shutdown or panic trace. A held power button, a power cut and a hard hang look the same here.',
                evidence=[f'last line: {messages[-1]}' if messages else 'no journal lines'])


def read_linux(days=14, run=subprocess.run):
    out = run(['journalctl', '--list-boots', '-o', 'json', '--no-pager'], capture_output=True, text=True, timeout=30).stdout
    boots = json.loads(out or '[]')
    pstore = [p.name for d in ('/sys/fs/pstore', '/var/lib/systemd/pstore') if os.path.isdir(d) for p in Path(d).iterdir()]
    found = []
    for i, boot in enumerate(boots[:-1]):          # the current boot has not ended
        tail = run(['journalctl', '-b', boot['boot_id'], '-n', '80', '-o', 'json', '--no-pager'],
                   capture_output=True, text=True, timeout=30).stdout
        lines = [json.loads(l) for l in tail.splitlines() if l.strip()]
        end = datetime.fromtimestamp(int(boot.get('last_entry', 0)) / 1e6, timezone.utc).isoformat()
        latest = i == len(boots) - 2
        found.append(classify_linux_boot(boot['boot_id'], lines, pstore if latest else [], end))
    return found


# ---------------------------------------------------------------- macOS

MAC_CAUSES = {5: 'clean', 3: 'forced_power_button', 0: 'power_loss'}
MAC_LINE = re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?)([+-]\d{4})?.*Previous shutdown cause: (-?\d+)')


def parse_mac_causes(text):
    found = []
    for line in text.splitlines():
        m = MAC_LINE.match(line.strip())
        if m:
            when = datetime.fromisoformat(m.group(1)).replace(tzinfo=timezone.utc)
            found.append((when, int(m.group(3))))
    return found


def classify_mac_cause(code, when):
    kind = MAC_CAUSES.get(code, 'unknown_code')
    detail = {'clean': 'Normal shutdown.', 'forced_power_button': 'Hard shutdown with the power button.',
              'power_loss': 'Power was removed.'}.get(kind, f'macOS cause code {code}; not interpreted to avoid guessing.')
    return dict(platform='macos', time=when.isoformat(), kind=kind, confidence='high' if kind != 'unknown_code' else 'low',
                detail=detail, evidence=[f'kernel: Previous shutdown cause: {code}'], context={})


def read_mac(days=14, run=subprocess.run):
    out = run(['log', 'show', '--style', 'syslog', '--last', f'{days}d', '--predicate',
               'eventMessage CONTAINS "Previous shutdown cause"'], capture_output=True, text=True, timeout=120).stdout
    found = [classify_mac_cause(code, when) for when, code in parse_mac_causes(out)]
    panics = [p.name for d in ('/Library/Logs/DiagnosticReports',) if os.path.isdir(d)
              for p in Path(d).iterdir() if p.suffix in ('.panic',) or p.name.startswith('Kernel')]
    for name in panics:
        found.append(dict(platform='macos', time=None, kind='crash_kernel_panic', confidence='high',
                          detail='Kernel panic report on disk.', evidence=[f'report: {name}'], context={}))
    return found


# ---------------------------------------------------------------- report

def summarize(incidents):
    summary = {k: 0 for k in KINDS}
    for i in incidents:
        summary[i['kind']] = summary.get(i['kind'], 0) + 1
    return {k: v for k, v in summary.items() if v}


def _timeline_svg(incidents, days):
    width, height, pad = 1000, 120, 40
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)
    span = (end - start).total_seconds()
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Incident timeline" class="chart">',
             f'<line x1="{pad}" y1="70" x2="{width - pad}" y2="70" class="axis"/>']
    for d in range(days + 1):
        x = pad + (width - 2 * pad) * d / days
        label = (start + timedelta(days=d)).strftime('%d %b')
        parts.append(f'<line x1="{x:.1f}" y1="66" x2="{x:.1f}" y2="74" class="axis"/>')
        if d % max(1, days // 7) == 0:
            parts.append(f'<text x="{x:.1f}" y="95" class="tick">{label}</text>')
    for i in incidents:
        if not i.get('time'):
            continue
        t = datetime.fromisoformat(i['time'])
        x = pad + (width - 2 * pad) * max(0.0, min(1.0, (t - start).total_seconds() / span))
        name, color, _ = KINDS.get(i['kind'], (i['kind'], '#8b949e', ''))
        parts.append(f'<circle cx="{x:.1f}" cy="45" r="7" fill="{color}"><title>{html.escape(t.strftime("%d %b %H:%M"))}: {html.escape(name)}</title></circle>')
    parts.append('</svg>')
    return ''.join(parts)


def render_html(incidents, summary, meta):
    rows = ''.join(
        f'<tr><td>{html.escape((i.get("time") or "")[:16].replace("T", " "))}</td>'
        f'<td><span class="dot" style="background:{KINDS.get(i["kind"], ("", "#8b949e", ""))[1]}"></span>'
        f'{html.escape(KINDS.get(i["kind"], (i["kind"],))[0])}</td><td>{html.escape(i["confidence"])}</td>'
        f'<td>{html.escape(i["detail"])}<br><small>{html.escape("; ".join(i["evidence"]))}'
        f'{"; last alive " + html.escape(i["last_alive"][:19]) if i.get("last_alive") else ""}'
        f'{"; corrected hardware errors in 24 h: " + str(i["context"].get("whea_corrected_24h")) if i.get("context", {}).get("whea_corrected_24h") else ""}</small></td></tr>'
        for i in sorted(incidents, key=lambda x: x.get('time') or '', reverse=True))
    cards = ''.join(f'<div class="card"><b style="color:{KINDS[k][1]}">{v}</b><span>{html.escape(KINDS[k][0])}</span>'
                    f'<small>{html.escape(KINDS[k][2])}</small></div>' for k, v in summary.items() if k in KINDS)
    real_loss = summary.get('power_loss_or_hard_reset', 0) + summary.get('power_loss', 0)
    headline = (f'{len(incidents)} unexpected or recorded shutdowns in {meta["days"]} days. '
                f'{summary.get("forced_power_button", 0)} were the power button held down, '
                f'{summary.get("crash_bugcheck", 0) + summary.get("crash_kernel_panic", 0)} were crashes, and '
                f'{real_loss} had no crash or button press recorded (possible power loss).')
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Shutdown Forensics</title><style>
:root{{--bg:#ffffff;--fg:#1f2328;--muted:#59636e;--card:#f6f8fa;--line:#d0d7de}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0d1117;--fg:#e6edf3;--muted:#8b949e;--card:#161b22;--line:#30363d}}}}
body{{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:15px/1.5 "Segoe UI",system-ui,sans-serif;max-width:1040px}}
h1{{font-size:22px;margin:0 0 6px}} p.lead{{font-size:16px}} .muted{{color:var(--muted)}}
.cards{{display:flex;flex-wrap:wrap;gap:10px;margin:14px 0}} .card{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px;flex:1 1 200px;display:flex;flex-direction:column}}
.card b{{font-size:26px}} .card small{{color:var(--muted)}}
.chart{{width:100%;height:auto;background:var(--card);border:1px solid var(--line);border-radius:8px}} .axis{{stroke:var(--muted);stroke-width:1}} .tick{{fill:var(--muted);font-size:12px;text-anchor:middle}}
table{{width:100%;border-collapse:collapse;margin-top:12px;font-size:14px}} td,th{{border-bottom:1px solid var(--line);padding:6px;text-align:left;vertical-align:top}}
.dot{{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}} small{{color:var(--muted)}}
</style></head><body>
<h1>Shutdown Forensics: {html.escape(meta["host"])}</h1>
<p class="lead">{html.escape(headline)}</p>
<p class="muted">How to read this: a held power button and a crash are recorded by the OS, so those labels are certain.
"Possible power loss" only means nothing else was recorded; confirm it with a wall power meter before blaming the power supply.</p>
<div class="cards">{cards}</div>
{_timeline_svg(incidents, meta["days"])}
<table><thead><tr><th>When (UTC)</th><th>What</th><th>Confidence</th><th>Evidence</th></tr></thead><tbody>{rows}</tbody></table>
<p class="muted">Platform {html.escape(meta["platform"])}; generated {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")} UTC by pc_optimizer.shutdown_forensics.</p>
</body></html>'''


def render_markdown(incidents, summary, meta):
    lines = [f'# Shutdown Forensics: {meta["host"]}', '', f'Window: last {meta["days"]} days, platform {meta["platform"]}.', '',
             '| Kind | Count |', '|---|---|'] + [f'| {KINDS[k][0]} | {v} |' for k, v in summary.items() if k in KINDS]
    lines += ['', '| When (UTC) | What | Confidence | Evidence |', '|---|---|---|---|']
    for i in sorted(incidents, key=lambda x: x.get('time') or '', reverse=True):
        lines.append(f'| {(i.get("time") or "")[:16]} | {KINDS.get(i["kind"], (i["kind"],))[0]} | {i["confidence"]} | '
                     f'{i["detail"]} {"; ".join(i["evidence"])} |')
    return '\n'.join(lines) + '\n'


def analyze(days=14):
    system = platform.system()
    if system == 'Windows':
        return 'windows', incidents_windows(read_windows_events(days))
    if system == 'Linux':
        return 'linux', [i for i in read_linux(days) if i['kind'] != 'clean']
    if system == 'Darwin':
        return 'macos', [i for i in read_mac(days) if i['kind'] != 'clean']
    raise RuntimeError(f'Unsupported platform {system}')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Classify shutdowns and crashes from OS evidence.')
    parser.add_argument('--days', type=int, default=14)
    parser.add_argument('--out', default=str(Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'PCOptimizer' / 'shutdowns'))
    args = parser.parse_args(argv)
    name, incidents = analyze(args.days)
    summary = summarize(incidents)
    meta = dict(host=platform.node(), platform=name, days=args.days)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = out / f'shutdowns-{datetime.now():%Y%m%d-%H%M%S}'
    stem.with_suffix('.json').write_text(json.dumps(dict(meta=meta, summary=summary, incidents=incidents), indent=1), encoding='utf-8')
    stem.with_suffix('.md').write_text(render_markdown(incidents, summary, meta), encoding='utf-8')
    stem.with_suffix('.html').write_text(render_html(incidents, summary, meta), encoding='utf-8')
    print(json.dumps(dict(summary=summary, report=str(stem.with_suffix('.html')))))
    return 0


if __name__ == '__main__':
    sys.exit(main())
