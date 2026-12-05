"""One GMod health check that fixes what the client can and tells you exactly what it can't.

    python -m pc_optimizer.gmod_doctor            # report on the running GMod, writes JSON and HTML
    python -m pc_optimizer.gmod_doctor --fix      # also applies the safe automatic fixes listed below

Checks:
1. Map content (gmod_content): every model and material the current map references, against what is mounted.
2. Console (needs the -condebug launch option): runtime "model / material not found" lines, plus Lua errors
   attributed to a local addon, a Workshop item or server code (lua_errors).
3. Steam Workshop downloads GMod requested in the last 6 hours that failed.
4. Settings that hide content: cl_downloadfilter.

Automatic fixes (--fix): only reversible, client-side ones.
- cl_downloadfilter not "all": set it to "all" in autoexec.cfg (missing FastDL content otherwise).
Everything else is reported with a next step, because it needs Steam, the server owner, or your decision.
"""
from __future__ import annotations

import html
import json
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

GMOD = Path(r'D:\SteamLibrary\steamapps\common\GarrysMod')
WORKSHOP = Path(r'D:\SteamLibrary\steamapps\workshop\content\4000')
STEAM_LOGS = Path(r'C:\Program Files (x86)\Steam\logs')

MISSING_LINE = re.compile(r"(?P<path>(?:models|materials)/[^\s'\"]+?\.(?:mdl|vmt|vtf))", re.I)
MISSING_WORDS = re.compile(r"missing|not found|couldn'?t|could not|unable|failed|error", re.I)


def missing_from_console(text):
    """{path: count} of models and materials the engine reported missing."""
    out = {}
    for line in text.splitlines():
        if not MISSING_WORDS.search(line):
            continue
        for m in MISSING_LINE.finditer(line):
            p = m['path'].replace('\\', '/').lower()
            out[p] = out.get(p, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def failed_workshop_downloads(log_text, since):
    """Workshop items GMod asked for whose last result wasn't OK, with that result."""
    last = {}
    for line in log_text.splitlines():
        m = re.match(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] \[AppID 4000\] Download item (\d+) (requested by app|result : (.+))$', line)
        if not m or datetime.strptime(m[1], '%Y-%m-%d %H:%M:%S') < since:
            continue
        last[m[2]] = 'requested' if m[3] == 'requested by app' else m[4].strip()
    return {k: v for k, v in last.items() if v not in ('OK', 'requested')}


def read_cvar(cfg_text, name):
    matches = re.findall(rf'^\s*{re.escape(name)}\s+(?:"([^"\r\n]*)"|([^\s;/]+))', cfg_text, re.M | re.I)
    return next((value for value in matches[-1] if value), None) if matches else None


def check(pid=None, gmod=GMOD, workshop=WORKSHOP, steam_logs=STEAM_LOGS, fix=False, map_name=None):
    actions, done = [], []
    report = {'time': datetime.now().isoformat(timespec='seconds')}
    if pid:
        try:
            from .gmod_content import diagnose
            report['map_content'] = diagnose(pid, gmod, workshop, map_name=map_name)
        except Exception as exc:
            report['map_content'] = {'status': 'error', 'message': f'{type(exc).__name__}: {exc}'}
        mc = report['map_content']
        if mc.get('status') == 'map_unconfirmed':
            actions.append({'who': 'you', 'what': 'Current map not confirmed', 'step': mc['message']})
        for row in (mc.get('missing') or [])[:200]:
            actions.append({'who': 'you' if row['cause'] != 'not_downloaded' else 'steam_or_server', 'what': row['path'], 'step': row['next_step']})

    console = gmod / 'garrysmod' / 'console.log'
    if console.exists() and time.time() - console.stat().st_mtime < 6 * 3600:
        from .gmod_watch import tail
        text = tail(console, limit=2_000_000)
        report['console_scope'] = 'Recent file tail, at most 2000000 bytes. May include previous servers or maps. Use the automatic observer for newly recorded session errors.'
        report['console_missing'] = missing_from_console(text)
        from .lua_errors import report as lua_report
        report['lua_errors'] = lua_report(text, gmod / 'garrysmod', workshop,
                                          Path.home() / 'AppData/Local/PCOptimizer/lua-index.json')
        for path, n in list(report['console_missing'].items())[:50]:
            actions.append({'who': 'steam_or_server', 'what': f'{path} (reported missing {n}x)',
                            'step': 'The engine reported missing content. Check the owning addon, mounts and Steam download results before attributing the failure to the server.'})
        for e in report['lua_errors']:
            actions.append({'who': 'unresolved' if e['source'] == 'unresolved' else 'you', 'what': f"{e['file']}:{e['line']} {e['message'][:120]}",
                            'step': e['advice']})
    else:
        report['console_missing'] = None
        actions.append({'who': 'you', 'what': 'GMod console log is off',
                        'step': 'In Steam: Garry\'s Mod, Properties, Launch options: add -condebug. Then every missing model and Lua error gets recorded.'})

    log = steam_logs / 'workshop_log.txt'
    if log.exists():
        from .gmod_watch import tail
        failed = failed_workshop_downloads(tail(log), datetime.now() - timedelta(hours=6))
        report['workshop_failed'] = failed
        for wid, result in failed.items():
            actions.append({'who': 'steam', 'what': f'Workshop item {wid}: {result}',
                            'step': f'Let Steam finish downloads with no game running, then rejoin. Item page: https://steamcommunity.com/sharedfiles/filedetails/?id={wid}'})

    autoexec = gmod / 'garrysmod' / 'cfg' / 'autoexec.cfg'
    cfg = '\n'.join(p.read_text(encoding='utf-8', errors='replace') for p in (gmod / 'garrysmod/cfg/config.cfg', autoexec) if p.exists())
    filt = read_cvar(cfg, 'cl_downloadfilter')
    report['cl_downloadfilter'] = filt or 'all (default)'
    if filt and filt.lower() != 'all':
        if fix:
            with open(autoexec, 'a', encoding='ascii') as f:
                f.write('\n// PC Optimizer GMod doctor: allow server content downloads (was %s)\ncl_downloadfilter "all"\n' % filt)
            done.append(f'cl_downloadfilter was "{filt}"; set to "all" in autoexec.cfg (applies next launch).')
        else:
            actions.append({'who': 'optimizer', 'what': f'cl_downloadfilter is "{filt}"', 'step': 'Run with --fix to set it to "all".'})

    if fix and report.get('console_missing') and any('models/humans/' in k for k in report['console_missing']):
        from . import gmod_repair
        vmt_res = gmod_repair.ensure_citizen_vmt_fallbacks(gmod)
        if vmt_res.get('created', 0) > 0:
            done.append(f"Provisioned {vmt_res['created']} fallback HL2 citizen VMT shims to stop per-frame CMaterial::PrecacheVars stalls.")

    report['fixed'] = done
    report['actions'] = actions
    report['summary'] = {'fixed': len(done), 'for_you': sum(a['who'] == 'you' for a in actions),
                         'for_server_owner': sum(a['who'] in ('server_owner', 'steam_or_server') for a in actions),
                         'for_steam': sum(a['who'] == 'steam' for a in actions)}
    return report


def render(report):
    e = lambda s: html.escape(str(s))
    mc = report.get('map_content') or {}
    who = {'you': 'You', 'server_owner': 'Server owner', 'steam_or_server': 'Steam or server', 'steam': 'Steam', 'optimizer': 'Optimizer', 'unresolved': 'Source not established'}
    rows = ''.join(f"<tr><td>{e(who.get(a['who'], a['who']))}</td><td><code>{e(a['what'])}</code></td><td>{e(a['step'])}</td></tr>" for a in report['actions'])
    fixed = ''.join(f'<li>{e(x)}</li>' for x in report['fixed']) or '<li>No automatic change was applied.</li>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>GMod Doctor</title>
<style>:root{{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1f;--mu:#5f6368;--ln:#d9d9d6}}@media (prefers-color-scheme:dark){{:root{{--bg:#141416;--card:#1d1d20;--ink:#ececee;--mu:#a2a2a8;--ln:#34343a}}}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,Segoe UI,sans-serif}}main{{max-width:1040px;margin:auto;padding:20px 16px 50px}}
.card{{background:var(--card);border:1px solid var(--ln);border-radius:12px;padding:14px 16px;margin:12px 0}}.sub{{color:var(--mu);font-size:14px}}table{{border-collapse:collapse;width:100%}}
td,th{{border-bottom:1px solid var(--ln);padding:6px 8px;text-align:left;vertical-align:top}}code{{font-size:13px;word-break:break-all}}</style></head><body><main>
<h1>GMod doctor</h1><p class="sub">{e(report['time'])}. Fixed: {report['summary']['fixed']}. For you: {report['summary']['for_you']}. For the server owner or Steam: {report['summary']['for_server_owner'] + report['summary']['for_steam']}.</p>
<div class="card"><b>Map:</b> {e(mc.get('map', 'not confirmed'))}. Models referenced {e(mc.get('models_referenced', '?'))}, missing {e(mc.get('missing_models', '?'))}.
Materials referenced {e(mc.get('materials_referenced', '?'))}, missing {e(mc.get('missing_materials', '?'))}. Mounted: {e(mc.get('mounted_gma_count', '?'))} Workshop archives, {e(mc.get('mounted_vpk_count', '?'))} content packs.
<br>{e(mc.get('scope', mc.get('message', '')))}<br>Download filter: {e(report.get('cl_downloadfilter'))}.</div>
<h2>Fixed automatically</h2><div class="card"><ul>{fixed}</ul></div>
<h2>What's left, and who can fix it</h2><div class="card"><table><tr><th>Who</th><th>What</th><th>Next step</th></tr>{rows}</table></div>
</main></body></html>"""


def main(argv=None):
    import argparse
    import psutil
    ap = argparse.ArgumentParser(description='GMod health check')
    ap.add_argument('--fix', action='store_true', help='apply safe automatic client-side fixes')
    ap.add_argument('--map', dest='map_name', help='map name observed in the game console status command')
    args = ap.parse_args(argv)
    game = max((p for p in psutil.process_iter(['name', 'memory_info']) if (p.info['name'] or '').lower() in ('gmod.exe', 'gmod_win64.exe', 'hl2.exe')),
               key=lambda p: p.info['memory_info'].rss, default=None)
    report = check(game.pid if game else None, fix=args.fix, map_name=args.map_name)
    out = Path.home() / 'AppData/Local/PCOptimizer/gmod-doctor'
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    (out / f'doctor-{stamp}.json').write_text(json.dumps(report, indent=1), encoding='utf-8')
    (out / f'doctor-{stamp}.html').write_text(render(report), encoding='utf-8')
    (out / f'doctor-{stamp}.md').write_text('# GMod doctor\n\nThis report records inspected evidence and remaining actions. It does not certify that gameplay is fixed.\n\n```json\n' + json.dumps(report, indent=2) + '\n```\n', encoding='utf-8')
    print(out / f'doctor-{stamp}.html')
    print(json.dumps(report['summary']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
