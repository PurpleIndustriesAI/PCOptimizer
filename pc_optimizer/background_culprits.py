"""Name the background workloads that steal CPU or disk from a game, with what to do about each.

Built from the 29 Oct 2026 GMod freeze: TiWorker (Windows Update servicing) at 80 MB/s, Defender at 47% CPU
scanning what it wrote, and OneDrive syncing, while GMod ran at 28 FPS with the GPU mostly idle.
Only processes that are actually heavy in the snapshot are reported; the game is never blamed.
"""
from __future__ import annotations

import os
import psutil

CPU_HEAVY_PCT = 25.0     # of one core
IO_HEAVY_MB_S = 10.0
NOT_LOAD = {'system idle process', 'idle', 'memory compression'}

KNOWN = [
    (('tiworker.exe', 'trustedinstaller.exe', 'setuphost.exe', 'mousocoreworker.exe', 'wuauclt.exe', 'setupprep.exe'),
     'Windows Update servicing', 'update',
     'Windows is installing updates. Pause updates for a week in Settings, Windows Update, before gaming, '
     'or let it finish while you are away.'),
    (('msmpeng.exe', 'mpdefendercoreservice.exe', 'nissrv.exe'),
     'Microsoft Defender scan', 'antivirus',
     'Defender is scanning files, often the ones an update just wrote. It calms down once the update finishes; '
     'do not disable it.'),
    (('onedrive.exe', 'onedrive.sync.service.exe', 'filecoauth.exe'),
     'OneDrive sync', 'sync',
     'Pause OneDrive syncing (tray icon, Pause syncing) while you play, or move large build folders out of OneDrive.'),
    (('searchindexer.exe', 'searchprotocolhost.exe'), 'Windows Search indexing', 'indexing',
     'Indexing settles on its own; exclude large game and build folders from indexing.'),
    (('compattelrunner.exe', 'devicecensus.exe'), 'Windows telemetry scan', 'telemetry',
     'A scheduled compatibility scan; it ends within minutes.'),
    (('claude.exe', 'codex.exe', 'kimi.exe', 'chatgpt.exe', 'chatgpt classic.exe', 'cursor.exe', 'kiro.exe', 'ollama.exe',
      'llama-server.exe'),
     'AI agent apps', 'agents',
     'Agent sessions (Claude, Codex, Kimi and similar) are working in the background. Pause or finish them while you play.'),
    (('steam.exe', 'steamwebhelper.exe', 'steamservice.exe'), 'Steam download or shader work', 'launcher',
     'Check Steam Downloads; keep "Allow downloads during gameplay" off.'),
]


def _match(name):
    lower = name.lower()
    for names, culprit, kind, advice in KNOWN:
        if lower in names:
            return culprit, kind, advice
    return None


def find(rows, game):
    """rows: [{name, cpu_pct, io_mb_s}] from one snapshot. Returns heavy culprits, heaviest first."""
    merged = {}
    for row in rows:
        name = row['name']
        if name.lower() == (game or '').lower() or name.lower() in NOT_LOAD:
            continue
        known = _match(name)
        key = known[0] if known else name
        entry = merged.setdefault(key, dict(culprit=key, kind=known[1] if known else 'unknown_heavy',
                                            advice=known[2] if known else 'An unrecognised process is busy; check what it is.',
                                            cpu_pct=0.0, io_mb_s=0.0, processes=[]))
        entry['cpu_pct'] += float(row.get('cpu_pct') or 0)
        entry['io_mb_s'] += float(row.get('io_mb_s') or 0)
        entry['processes'].append(name)
    found = []
    logical_threads = max(1, int(psutil.cpu_count(logical=True) or os.cpu_count() or 12))
    for entry in merged.values():
        heavy = entry['cpu_pct'] >= CPU_HEAVY_PCT or entry['io_mb_s'] >= IO_HEAVY_MB_S
        if not heavy or (entry['kind'] == 'unknown_heavy' and entry['cpu_pct'] < 100 and entry['io_mb_s'] < 50):
            continue
        total_cpu_pct = round(min(100.0, max(0.0, entry['cpu_pct'] / logical_threads)), 1)
        threads_used = round(min(float(logical_threads), max(0.0, entry['cpu_pct'] / 100.0)), 1)
        entry['cpu_total_pct'] = total_cpu_pct
        entry['evidence'] = (
            f'{", ".join(sorted(set(entry["processes"])))}: '
            f'{total_cpu_pct:.0f}% total CPU ({threads_used:.1f}/{logical_threads} threads), {entry["io_mb_s"]:.1f} MB/s disk'
        )
        found.append(entry)
    weight = lambda e: e['io_mb_s'] * 2 + e['cpu_pct']
    return sorted(found, key=weight, reverse=True)


def snapshot(interval_s=1.0):
    """CPU % (of one core) and disk MB/s per process, each timed on its own clock; this process is excluded."""
    import os
    import time
    import psutil
    me = os.getpid()
    first = {}
    for p in psutil.process_iter(['name']):
        if p.pid in (0, me):
            continue
        try:
            io = p.io_counters()
            times = p.cpu_times()
            first[p.pid] = (p, time.perf_counter(), times.user + times.system, io.read_bytes + io.write_bytes)
        except (psutil.Error, OSError):
            continue
    time.sleep(interval_s)
    cap = (psutil.cpu_count() or 1) * 100.0
    rows = []
    for pid, (p, t0, cpu0, io0) in first.items():
        try:
            times, io = p.cpu_times(), p.io_counters()
            elapsed = max(time.perf_counter() - t0, 1e-3)
            cpu = min(cap, ((times.user + times.system) - cpu0) / elapsed * 100)
            rows.append(dict(pid=pid, name=p.info['name'] or str(pid), cpu_pct=round(cpu, 1),
                             io_mb_s=round(((io.read_bytes + io.write_bytes) - io0) / elapsed / 2**20, 2)))
        except (psutil.Error, OSError):
            continue
    return rows


if __name__ == '__main__':
    import json
    import sys
    print(json.dumps(find(snapshot(), sys.argv[1] if len(sys.argv) > 1 else 'gmod.exe'), indent=1))
