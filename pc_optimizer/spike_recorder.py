"""Headless stutter and hang recorder for any running game, with an HTML report per incident.

    python -m pc_optimizer.spike_recorder                 # auto-detect the game, record until it exits
    python -m pc_optimizer.spike_recorder --minutes 20 --elevated-frames

Each incident (window not responding, frame time spike, FPS drop, ping spike) keeps 15 s before and after,
every per-second system metric (system_metrics), and ranked findings (spike_analysis). Files land in
%LOCALAPPDATA%\\PCOptimizer\\incidents as <id>.json and <id>.html. Frame times need PresentMon, which needs
administrator rights or the Performance Log Users group; --elevated-frames asks through the labeled helper.
"""
from __future__ import annotations

import argparse
import html
import json
import sys
import time
from pathlib import Path

import psutil

from . import store
from .game_booster import is_game_process
from .incidents import LiteMonitor

INCIDENTS = store.SETTINGS_FILE.parent / 'incidents'


def find_game(name=None):
    """The game process with the largest working set (helper processes of the same game are small)."""
    best = None
    for p in psutil.process_iter(['name', 'exe', 'memory_info']):
        try:
            pname, exe = p.info['name'] or '', p.info['exe'] or ''
            if name and pname.lower() != name.lower():
                continue
            if not name and not is_game_process(pname.lower(), exe):
                continue
            if not best or p.info['memory_info'].rss > best.info['memory_info'].rss:
                best = p
        except (psutil.Error, TypeError):
            continue
    return best


def _game_path(exe):
    parts = Path(exe).parts
    lowered = [x.lower() for x in parts]
    if 'common' in lowered:
        i = lowered.index('common')
        return str(Path(*parts[:i + 2]))
    return None


def _esc(v):
    return html.escape(str(v))


def _line(series, ymax, w=980, h=220, cls='a'):
    left, bottom = 46, 24
    pts = [(t, v) for t, v in series if isinstance(v, (int, float))]
    if len(pts) < 2:
        return '<p class="sub">Not enough data for this chart.</p>'
    t0, t1 = pts[0][0], pts[-1][0]
    span = max(t1 - t0, 1e-6)
    ymax = ymax or max(v for _, v in pts) * 1.1 or 1
    x = lambda t: left + (t - t0) / span * (w - left - 10)
    y = lambda v: h - bottom - min(v, ymax) / ymax * (h - bottom - 10)
    zero = x(0) if t0 <= 0 <= t1 else None
    grid = ''.join(f'<line class="g" x1="{left}" y1="{y(ymax * f):.0f}" x2="{w - 10}" y2="{y(ymax * f):.0f}"/>'
                   f'<text class="ax" x="{left - 6}" y="{y(ymax * f) + 4:.0f}" text-anchor="end">{ymax * f:.0f}</text>' for f in (0, .5, 1))
    mark = f'<line class="m" x1="{zero:.0f}" y1="6" x2="{zero:.0f}" y2="{h - bottom}"/><text class="ax m-t" x="{zero + 4:.0f}" y="14">spike</text>' if zero else ''
    poly = ' '.join(f'{x(t):.1f},{y(v):.1f}' for t, v in pts)
    return (f'<svg viewBox="0 0 {w} {h}" role="img">{grid}{mark}<polyline class="l {cls}" points="{poly}"/>'
            f'<text class="ax" x="{left}" y="{h - 6}">{t0:.0f} s</text><text class="ax" x="{w - 10}" y="{h - 6}" text-anchor="end">+{t1:.0f} s</text></svg>')


def render_html(record):
    """Self-contained incident page: findings first, then charts of every measured series around the spike."""
    samples = record.get('samples') or []
    trig = next((s['monotonic'] for s in samples if s.get('timestamp') == record.get('trigger_time')), None)
    if trig is None and samples:
        trig = samples[len(samples) // 2]['monotonic']
    rel = lambda s: s['monotonic'] - trig
    sys_ = lambda s, k: (s.get('system') or {}).get(k)
    charts = [
        ('Frame time (ms)', [(f['relative_seconds'], f['ms']) for f in record.get('frame_intervals') or []], 100, 'a'),
        ('Game busiest thread (% of one core)', [(rel(s), sys_(s, 'game_busiest_thread_pct')) for s in samples], 100, 'a'),
        ('CPU total (%)', [(rel(s), sys_(s, 'cpu_total_pct')) for s in samples], 100, 'b'),
        ('Page faults per second', [(rel(s), sys_(s, 'page_faults_s')) for s in samples], None, 'b'),
        ('Free RAM (MB)', [(rel(s), sys_(s, 'ram_available_mb')) for s in samples], None, 'b'),
        ('GPU load (%)', [(rel(s), (sys_(s, 'gpu') or {}).get('utilization_gpu')) for s in samples], 100, 'b'),
        ('CPU package power (W)', [(rel(s), sys_(s, 'cpu_package_w')) for s in samples], None, 'a'),
    ]
    aliases = sorted({a for s in samples for a in (sys_(s, 'links') or {})})
    for a in aliases:
        charts.append((f'Ping to internet via {a} (ms)', [(rel(s), ((sys_(s, 'links') or {}).get(a) or {}).get('internet_ms')) for s in samples], None, 'b'))
    findings = ''.join(
        f'<div class="card f {f["severity"]}"><b>{_esc(f["title"])}</b> <span class="sev">{f["severity"]}</span>'
        f'<p>{_esc(f["explanation"])}</p><p class="sub">Evidence: {_esc(json.dumps(f["evidence"]))}</p>'
        f'<p><b>Try:</b> {_esc(f["action"])}</p></div>' for f in record.get('findings') or [])
    health = record.get('health') or {}
    vols = ''.join(f'<tr><td>{_esc(v.get("drive"))}</td><td>{_esc(v.get("fs"))}</td><td>{_esc(v.get("health"))}</td>'
                   f'<td>{_esc(v.get("status"))}</td><td>{_esc(v.get("free_gb"))} GB</td></tr>' for v in health.get('volumes') or [])
    disks = ''.join(f'<tr><td>{_esc(d.get("name"))}</td><td>{_esc(d.get("health"))}</td><td>{_esc(d.get("wear_pct"))}</td>'
                    f'<td>{_esc(d.get("temperature_c"))}</td><td>{_esc(d.get("read_errors"))}</td></tr>' for d in health.get('physical_disks') or [])
    stab = {k: health.get(k) for k in ('unexpected_shutdowns_7d', 'whea_corrected_errors_24h', 'gpu_driver_resets_7d',
                                        'app_hangs_24h', 'cpu_max_state_ac_pct', 'reboot_pending', 'smart_app_control_state')}
    body = ''.join(f'<h2>{_esc(t)}</h2><div class="card">{_line(sr, ym, cls=c)}</div>' for t, sr, ym, c in charts)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Stutter Incident</title><style>
:root{{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1f;--mu:#5f6368;--ln:#d9d9d6;--a:#c8402f;--b:#2f6fb0}}
@media (prefers-color-scheme:dark){{:root{{--bg:#141416;--card:#1d1d20;--ink:#ececee;--mu:#a2a2a8;--ln:#34343a;--a:#ff6b57;--b:#6aa8ff}}}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,Segoe UI,sans-serif}}main{{max-width:1040px;margin:auto;padding:20px 16px 50px}}
.card{{background:var(--card);border:1px solid var(--ln);border-radius:12px;padding:14px 16px;margin:12px 0}}.sub{{color:var(--mu);font-size:14px}}
.f.high{{border-left:5px solid var(--a)}}.f.medium{{border-left:5px solid #d39b1e}}.f.low{{border-left:5px solid var(--mu)}}.sev{{color:var(--mu);font-size:13px}}
svg{{width:100%;height:auto}}svg .g{{stroke:var(--ln)}}svg .m{{stroke:var(--a);stroke-dasharray:4 4}}svg text{{fill:var(--ink);font-size:12px}}svg .ax{{fill:var(--mu)}}svg .m-t{{fill:var(--a)}}
svg .l{{fill:none;stroke-width:1.6}}svg .a{{stroke:var(--a)}}svg .b{{stroke:var(--b)}}table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid var(--ln);padding:5px 8px;text-align:left}}
</style></head><body><main>
<h1>{_esc(record.get('game_name'))}: {_esc(', '.join(record.get('trigger_reasons') or []))}</h1>
<p class="sub">Spike at {_esc(record.get('trigger_time'))}. Window {_esc(record.get('duration_sec'))} s, {_esc(record.get('sample_count'))} samples.
FPS source: {_esc(record.get('fps_source'))} ({_esc(record.get('fps_status'))}). Findings are correlations from one incident, not proof.</p>
<h2>Findings</h2>{findings or '<p>No findings.</p>'}
{body}
<h2>System health at session start</h2><div class="card"><table><tr><th>Drive</th><th>File system</th><th>Health</th><th>Status</th><th>Free</th></tr>{vols}</table>
<table><tr><th>Disk</th><th>Health</th><th>Wear %</th><th>Temp C</th><th>Read errors</th></tr>{disks}</table>
<p class="sub">{_esc(json.dumps(stab))}</p><p class="sub">CPU temperature: not readable on this PC without a vendor driver; CPU throttling is measured instead.</p></div>
</main></body></html>"""


def write_reports(since):
    written = []
    for path in sorted(INCIDENTS.glob('*.json')):
        if path.stat().st_mtime < since:
            continue
        out = path.with_suffix('.html')
        if out.exists() and out.stat().st_mtime >= path.stat().st_mtime:
            continue
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        out.write_text(render_html(record), encoding='utf-8')
        written.append(out)
    return written


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--name', help='game process name, for example gmod.exe (default: auto-detect)')
    ap.add_argument('--minutes', type=float, default=0, help='stop after this long (default: when the game exits)')
    ap.add_argument('--elevated-frames', action='store_true', help='ask for admin through the labeled helper so PresentMon can record frames')
    ap.add_argument('--icmp-target', default='', help='optional public IP for the legacy ICMP reference column')
    args = ap.parse_args(argv)
    game = find_game(args.name)
    if not game:
        print('No running game found.')
        return 2
    started = time.time()
    monitor = LiteMonitor(game.pid, args.icmp_target, _game_path(game.info['exe'] or ''), elevated=args.elevated_frames)
    monitor.start()
    print(f'Recording {game.info["name"]} (PID {game.pid}). Ctrl+C stops.')
    try:
        while monitor.thread.is_alive():
            if args.minutes and time.time() - started >= args.minutes * 60:
                break
            for out in write_reports(started):
                print('incident report:', out)
            time.sleep(2)
    except KeyboardInterrupt:
        pass
    monitor.stop()
    for out in write_reports(started):
        print('incident report:', out)
    print(monitor.status)
    return 0


if __name__ == '__main__':
    sys.exit(main())
