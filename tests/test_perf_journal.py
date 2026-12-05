"""perf_journal: hang episodes and the daily summary. No live windows or counters."""
from pc_optimizer import perf_journal as pj


def test_hang_tracker_opens_and_closes_episodes():
    clock = {'t': 100.0}
    tr = pj.HangTracker(clock=lambda: clock['t'])
    assert tr.update({42: ['Garry\'s Mod']}, names=lambda p: 'gmod.exe') == []
    clock['t'] = 112.5
    assert tr.update({42: ['Garry\'s Mod']}, names=lambda p: 'gmod.exe') == []   # still hung
    clock['t'] = 120.0
    done = tr.update({}, names=lambda p: 'gmod.exe')
    assert done[0]['name'] == 'gmod.exe' and done[0]['seconds'] == 20.0


def test_summarize_day_ranks_hogs_and_hangs():
    rows = [{'time': f'2026-10-29T16:00:0{i}', 'cpu_total_pct': 50 + i, 'page_faults_s': 1000,
             'top_cpu': [{'name': 'OneDrive', 'cpu_pct_one_core': 200}, {'name': 'kimi', 'cpu_pct_one_core': 20}]} for i in range(4)]
    hangs = [{'name': 'gmod.exe', 'seconds': 12.0}, {'name': 'gmod.exe', 'seconds': 30.0}, {'name': 'Code.exe', 'seconds': 3.0}]
    s = pj.summarize_day(rows, hangs)
    assert s['samples'] == 4 and s['cpu_total_pct'] == {'avg': 51.5, 'max': 53}
    assert s['top_cpu_avg_pct_one_core'][0] == ('OneDrive', 200)
    assert list(s['hangs_by_app']) == ['gmod.exe', 'Code.exe']
    assert s['hangs_by_app']['gmod.exe'] == {'count': 2, 'total_s': 42.0, 'worst_s': 30.0}


def test_summarize_handles_empty_day():
    s = pj.summarize_day([], [])
    assert s['samples'] == 0 and s['cpu_total_pct'] is None and s['hangs_by_app'] == {}
