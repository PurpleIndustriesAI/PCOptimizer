"""Known background workloads are named, with plain advice, only when they are actually heavy."""
from pc_optimizer import background_culprits as bc


def snap(**procs):
    return [dict(name=n, cpu_pct=v[0], io_mb_s=v[1]) for n, v in procs.items()]


def test_windows_update_and_defender_are_named_from_the_29_oct_freeze():
    rows = snap(**{'gmod.exe': (185, 0.1), 'TiWorker.exe': (20, 80.5), 'MsMpEng.exe': (47, 1.0),
                   'OneDrive.Sync.Service.exe': (10, 21.6), 'svchost.exe': (54, 0.5)})
    found = bc.find(rows, game='gmod.exe')
    names = [f['culprit'] for f in found]
    assert names[:3] == ['Windows Update servicing', 'OneDrive sync', 'Microsoft Defender scan']   # disk weighs double
    assert all(f['advice'] and f['evidence'] for f in found)


def test_quiet_background_is_not_blamed():
    rows = snap(**{'gmod.exe': (150, 0.1), 'TiWorker.exe': (1, 0.2), 'MsMpEng.exe': (2, 0.0)})
    assert bc.find(rows, game='gmod.exe') == []


def test_the_game_itself_is_never_a_culprit():
    rows = snap(**{'gmod.exe': (300, 90.0)})
    assert bc.find(rows, game='gmod.exe') == []


def test_unknown_heavy_process_is_reported_generically():
    rows = snap(**{'gmod.exe': (150, 0), 'mystery.exe': (120, 0)})
    found = bc.find(rows, game='gmod.exe')
    assert found[0]['culprit'] == 'mystery.exe' and found[0]['kind'] == 'unknown_heavy'


def test_idle_time_is_never_load():
    assert bc.find(snap(**{'System Idle Process': (2000, 0)}), game='gmod.exe') == []


def test_agent_apps_are_named():
    found = bc.find(snap(**{'claude.exe': (200, 5), 'codex.exe': (60, 0)}), game='gmod.exe')
    assert found[0]['culprit'] == 'AI agent apps' and found[0]['cpu_pct'] == 260


def test_snapshot_never_counts_itself_and_stays_physical(monkeypatch):
    import os
    rows = bc.snapshot(interval_s=0.5)
    assert all(r.get('pid') != os.getpid() for r in rows)
    import psutil
    limit = psutil.cpu_count() * 100 * 1.1          # nothing can use more than every logical CPU
    assert all(r['cpu_pct'] <= limit for r in rows)
