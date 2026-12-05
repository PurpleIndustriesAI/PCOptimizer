"""Local volume observations and conservative repair prerequisites.

The watcher never elevates, repairs, dismounts, reboots or changes a pagefile.
An observation is not proof of successful backup or completed repair.
"""
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path, PureWindowsPath
import sys
import subprocess

from . import store


def repair_plan(snapshot, drive, *, backup_verified=False, game_active=None):
    drive = drive.upper().rstrip('\\')
    volume = next((v for v in snapshot.get('volumes', [])
                   if str(v.get('DriveLetter', '')).upper() + ':' == drive), None)
    blockers = []
    if not volume or not volume.get('UniqueId'):
        blockers.append('Volume identity unavailable')
    if not backup_verified:
        blockers.append('Verified backup on a separate drive required')
    pagefiles = snapshot.get('pagefiles')
    if pagefiles is None:
        blockers.append('Active pagefile locations unavailable')
    elif any(PureWindowsPath(str(p.get('Name', ''))).drive.upper() == drive for p in pagefiles):
        blockers.append('Active pagefile on this volume requires offline maintenance')
    if drive == str(snapshot.get('system_drive', '')).upper():
        blockers.append('Windows system volume requires offline maintenance')
    if any(PureWindowsPath(str(p)).drive.upper() == drive for p in snapshot.get('app_paths', [])):
        blockers.append('Optimizer is running from this volume')
    if game_active is not False:
        blockers.append('Exit the game before maintenance' if game_active else 'Game activity is unknown')
    if volume and str(volume.get('FileSystem', '')).upper() not in {'NTFS', 'EXFAT', 'FAT32'}:
        blockers.append('Filesystem is unsupported or unavailable')
    return {'drive': drive, 'volume_id': volume.get('UniqueId') if volume else None,
            'status': 'deferred' if blockers else 'eligible_for_confirmed_repair',
            'blockers': blockers, 'backup_verified': bool(backup_verified),
            'repair_completed': False,
            'detail': '; '.join(blockers) if blockers else 'Explicit confirmation and Windows approval required. Lock failure stops repair.'}


def read_snapshot():
    from .disk_tools import _powershell_json
    data = _powershell_json(
        "[pscustomobject]@{volumes=@(Get-Volume | Where-Object DriveLetter | "
        "Select-Object DriveLetter,UniqueId,FileSystem,HealthStatus,OperationalStatus,Size,SizeRemaining);"
        "pagefiles=@(Get-CimInstance Win32_PageFileUsage | Select-Object Name,AllocatedBaseSize);"
        "system_drive=$env:SystemDrive} | ConvertTo-Json -Depth 5 -Compress", timeout=30)
    if not isinstance(data, dict) or not isinstance(data.get('volumes'), list):
        raise ValueError('Windows volume query returned an invalid snapshot')
    data['app_paths'] = [sys.executable, str(Path(__file__).resolve())]
    data['recorded_at'] = datetime.now(timezone.utc).isoformat()
    return data


def game_is_active():
    """Inspect names only; unknown activity blocks repair and disk benchmarks."""
    import psutil
    from .game_booster import is_game_process
    try:
        for process in psutil.process_iter(['name']):
            name = process.info.get('name')
            if not name:
                continue
            if is_game_process(name, ''):
                return True
        return False
    except (OSError, psutil.Error):
        return None


def describe(snapshot, game_active):
    plans = []
    for volume in snapshot['volumes']:
        operational = str(volume.get('OperationalStatus', ''))
        health = str(volume.get('HealthStatus', ''))
        if health != 'Healthy' or 'repair' in operational.lower():
            plan = repair_plan(snapshot, str(volume['DriveLetter']) + ':', game_active=game_active)
            plan.update(filesystem=volume.get('FileSystem'), health=health, operational=operational)
            plans.append(plan)
    return {'status': 'attention' if plans else 'observed_healthy',
            'recorded_at': snapshot['recorded_at'], 'plans': plans, 'snapshot': snapshot,
            'detail': ' | '.join(p['drive'] + ' ' + p['detail'] for p in plans) or
                      'Windows reports healthy volumes. This is not backup or repair verification.',
            'automatic_actions': 'Observe, log and prepare maintenance prerequisites. No automatic dismount or reboot.'}


def save_report(directory, record):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    previous_path = directory / 'latest.json'
    try:
        previous = json.loads(previous_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        previous = {}
    signature = lambda r: [(p['drive'], p['volume_id'], p['health'], p['operational']) for p in r.get('plans', [])]
    if previous and signature(previous) != signature(record):
        # Fixed slots keep transition history bounded across restarts.
        import time
        store._atomic_write(directory / f'transition-{int(time.time()) % 20:02}.json',
                            {'previous': previous.get('plans', []), 'current': record})
    store._atomic_write(previous_path, record)
    evidence = json.dumps(record, indent=2, ensure_ascii=False)
    summary = record['detail']
    md = '# Storage maintenance observations\n\n' + summary + '\n\n' + record['automatic_actions']
    md += '\n\nChecks repeat every five minutes while Optimizer is open. A healthy reading alone does not prove repair completed.\n\n```json\n' + evidence + '\n```\n'
    (directory / 'latest.md').write_text(md, encoding='utf-8')
    count = len(record['plans'])
    chart_label = 'Storage status unavailable' if record['status'] == 'unavailable' else f'{count} volumes need attention'
    page = '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Storage maintenance</title><style>:root{color-scheme:light dark}body{font:17px/1.6 system-ui;max-width:1000px;margin:2em auto;padding:0 1em}pre{white-space:pre-wrap;overflow-wrap:anywhere;padding:1em;border:1px solid #888;border-radius:12px}svg{max-width:100%;height:auto}text{fill:currentColor}</style><h1>Storage maintenance observations</h1><p>'
    page += html.escape(summary) + '</p><p>' + html.escape(record['automatic_actions']) + '</p>'
    page += f'<svg viewBox="0 0 640 90" role="img" aria-label="{chart_label}"><rect x="0" y="10" width="640" height="70" rx="12" fill="none" stroke="currentColor"/><text x="20" y="52" font-size="21">{chart_label} · Repair not verified</text></svg>'
    page += '<p>Checks repeat every five minutes while Optimizer is open. A healthy reading alone does not prove repair completed.</p><h2>Full local evidence</h2><pre>' + html.escape(evidence) + '</pre></html>'
    (directory / 'latest.html').write_text(page, encoding='utf-8')


def observe(directory=None):
    try:
        snapshot = read_snapshot()
        record = describe(snapshot, game_is_active())
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        record = {'status': 'unavailable', 'recorded_at': datetime.now(timezone.utc).isoformat(),
                  'plans': [], 'detail': 'Storage query failed: ' + str(exc),
                  'automatic_actions': 'No repair was attempted. Retry the health query.'}
    save_report(directory or store.DATA_DIR / 'disk-maintenance', record)
    return record
