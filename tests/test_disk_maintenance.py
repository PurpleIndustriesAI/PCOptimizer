import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
from pc_optimizer import disk_maintenance as dm, disk_elevation as de, disk_tools as dt


@pytest.fixture(autouse=True)
def fixture_helper(tmp_path, monkeypatch):
    helper = tmp_path / 'helper.ps1'
    helper.write_text('# Fixture only, never executed')
    monkeypatch.setattr(de, 'HELPER', helper)


def snapshot(**changes):
    value = dict(recorded_at='2026-11-02T18:00:00+00:00', system_drive='C:', app_paths=['C:\\Apps\\optimizer.py'],
                 pagefiles=[{'Name': 'D:\\pagefile.sys'}],
                 volumes=[dict(DriveLetter='D', UniqueId='volume123', FileSystem='exFAT',
                               HealthStatus='Warning', OperationalStatus=['Full Repair Needed'])])
    value.update(changes)
    return value


def test_active_pagefile_defers_even_when_confirmed():
    plan = dm.repair_plan(snapshot(), 'D:', backup_verified=True, game_active=False)
    assert plan['status'] == 'deferred'
    assert any('pagefile' in x for x in plan['blockers'])
    assert not plan['repair_completed']


@pytest.mark.parametrize('game', [True, None])
def test_game_and_unknown_activity_block_repair(game):
    assert dm.repair_plan(snapshot(pagefiles=[]), 'D:', backup_verified=True, game_active=game)['blockers']


@pytest.mark.parametrize('changes', [dict(pagefiles=None), dict(system_drive='D:'),
                                   dict(app_paths=['D:\\Apps\\optimizer.py']), dict(volumes=[])])
def test_system_self_missing_identity_and_unknown_pagefile_block(changes):
    assert dm.repair_plan(snapshot(**changes), 'D:', backup_verified=True, game_active=False)['blockers']


def test_backup_is_not_inferred_from_health():
    assert dm.repair_plan(snapshot(pagefiles=[]), 'D:', game_active=False)['blockers']
    assert dm.repair_plan(snapshot(pagefiles=[]), 'D:', backup_verified=True, game_active=False)['status'] == 'eligible_for_confirmed_repair'


def test_automatic_observation_never_elevates(tmp_path, monkeypatch):
    monkeypatch.setattr(dm, 'read_snapshot', snapshot)
    monkeypatch.setattr(dm, 'game_is_active', lambda: True)
    monkeypatch.setattr(de, 'run_action', lambda *a, **k: pytest.fail('Automatic watcher elevated'))
    dm.observe(tmp_path)
    assert json.loads((tmp_path/'latest.json').read_text())['status'] == 'attention'
    assert (tmp_path/'latest.md').is_file() and (tmp_path/'latest.html').is_file()


def test_transition_and_html_escaping(tmp_path):
    record = dm.describe(snapshot(), False)
    record['detail'] = '<script>alert(1)</script>'
    dm.save_report(tmp_path, record)
    assert '<script>' not in (tmp_path/'latest.html').read_text()
    clean = snapshot()
    clean['volumes'][0].update(HealthStatus='Healthy', OperationalStatus=['OK'])
    dm.save_report(tmp_path, dm.describe(clean, False))
    assert len(list(tmp_path.glob('transition-*.json'))) == 1
    assert 'does not prove repair completed' in (tmp_path/'latest.html').read_text()


def test_scan_has_no_repair_switches_and_async_output():
    script = de.chkdsk_body('d:')
    assert "$info.Arguments='D:'" in script
    for flag in (' /f', ' /r', ' /x', ' /scan', ' /markclean'):
        assert flag not in script
    assert 'ReadToEndAsync' in script and 'StandardInput.Close()' in script


def test_repair_has_identity_and_pagefile_checks():
    body = de.chkdsk_body('D:', repair=True, volume_id='volume123')
    assert "$info.Arguments='D: /f'" in body
    assert 'UniqueId' in body and 'Win32_PageFileUsage' in body
    assert ' /x' not in body and ' /r' not in body
    assert '$child.Kill' not in body and '$child.WaitForExit()' in body
    with pytest.raises(ValueError):
        de.chkdsk_body('D:', repair=True)


@pytest.mark.parametrize('drive', ['D:;exit', 'D:\\data', '../', 'C: /x'])
def test_drive_injection_rejected(drive):
    with pytest.raises(ValueError):
        de.chkdsk_body(drive)


def test_action_uses_labeled_helper_logs_request_first_and_reads_result(tmp_path):
    def run(command, **kwargs):
        assert '-WindowStyle' in command and 'Hidden' in command
        assert command[command.index('-App')+1] == 'PC Optimizer'
        assert command[command.index('-Session')+1] == 'Test session'
        script = Path(command[command.index('-Script')+1])
        body = script.read_text(encoding='utf-8-sig')
        assert body.index('$RequestedBy | Out-File') < body.index('$ErrorActionPreference')
        assert kwargs['creationflags'] == 0x08000000
        (script.parent/'result.json').write_text(json.dumps({'status':'completed', 'exit_code':0}))
        return SimpleNamespace(returncode=0)
    result = de.run_action('$outcome=@{status="completed"}', 'Test only', directory=tmp_path,
                           session='Test session', runner=run)
    assert result['status'] == 'completed'


def test_missing_worker_result_is_not_success(tmp_path):
    result = de.run_action('', 'Test failure', directory=tmp_path,
                           runner=lambda *a, **k: SimpleNamespace(returncode=0))
    assert result['status'] == 'cancelled_or_failed'


def test_timeout_never_claims_cancellation(tmp_path):
    def timeout(*a, **k):
        raise subprocess.TimeoutExpired('request', 660)
    result = de.run_action('', 'Test timeout', directory=tmp_path, runner=timeout)
    assert result['status'] == 'unconfirmed' and 'still be running' in result['detail']


def test_real_repair_preflight_blocks_before_uac(monkeypatch):
    monkeypatch.setattr(dm, 'read_snapshot', snapshot)
    monkeypatch.setattr(dm, 'game_is_active', lambda: False)
    monkeypatch.setattr(de, 'run_action', lambda *a, **k: pytest.fail('Unsafe repair elevated'))
    assert dt.start_filesystem_repair('D:', confirmed=True, backup_verified=True)['status'] == 'deferred'


def test_disk_benchmark_blocks_unknown_game(monkeypatch):
    monkeypatch.setattr(dm, 'game_is_active', lambda: None)
    assert dt.launch_crystal('crystaldiskmark', benchmark_confirmed=True)['status'] == 'blocked'


def test_no_direct_elevation_remains():
    code = Path(dt.__file__).read_text()
    assert 'ShellExecuteW' not in code and '-Verb RunAs' not in code


def test_crystal_gui_does_not_pass_an_empty_argument_array(tmp_path, monkeypatch):
    monkeypatch.setattr(dt, 'find_crystal_tools', lambda: {'crystaldiskinfo': str(tmp_path/'DiskInfo64.exe')})
    bodies = []
    monkeypatch.setattr(de, 'run_action', lambda body, reason: bodies.append(body) or {'status': 'launched'})
    assert dt.launch_crystal('crystaldiskinfo')['status'] == 'launched'
    assert '-ArgumentList' not in bodies[0]
    assert 'Get-AuthenticodeSignature' in bodies[0]


def test_crystal_snapshot_does_not_accept_an_old_report(tmp_path, monkeypatch):
    (tmp_path/'DiskInfo.txt').write_text('old report')
    monkeypatch.setattr(dt, '_crystal_action', lambda *a: {'status': 'launched'})
    assert dt.crystaldiskinfo_snapshot(tmp_path)['status'] == 'unconfirmed'


def test_query_failure_replaces_old_healthy_result(tmp_path, monkeypatch):
    monkeypatch.setattr(dm, 'read_snapshot', lambda: (_ for _ in ()).throw(OSError('denied')))
    result = dm.observe(tmp_path)
    assert result['status'] == 'unavailable'
    assert 'Storage status unavailable' in (tmp_path/'latest.html').read_text()


def test_missing_helper_never_launches(tmp_path, monkeypatch):
    monkeypatch.setattr(de, 'HELPER', tmp_path / 'missing.ps1')
    result = de.run_action('', 'test', runner=lambda *a, **k: pytest.fail('launched'))
    assert result['status'] == 'blocked'


def test_launch_denial_does_not_infer_missing_administrator_rights(monkeypatch):
    monkeypatch.setattr(dt, '_powershell_json', lambda *a, **k: {'FileSystem': 'exFAT'})
    def denied(*a, **k):
        raise PermissionError('Access denied')
    monkeypatch.setattr(dt.subprocess, 'run', denied)
    result = dt.online_scan('D:')
    assert result['status'] == 'access_denied'
    assert 'does not establish why' in result['detail']


def test_script_cannot_change_while_pending(tmp_path):
    def run(command, **kwargs):
        script = Path(command[command.index('-Script') + 1])
        with pytest.raises(OSError):
            script.write_text('swapped')
        return SimpleNamespace(returncode=1)
    assert de.run_action('', 'Test script lock', directory=tmp_path, runner=run)['status'] == 'cancelled_or_failed'


def test_disk_ui_schedules_observation_and_keeps_warning_visible(monkeypatch):
    import tkinter as tk
    from pc_optimizer.disk_ui import DiskSafety
    root = tk.Tk()
    root.withdraw()
    panel = DiskSafety(root)
    try:
        calls = []
        monkeypatch.setattr(panel, 'background', lambda title, action: calls.append(action))
        panel.auto_observe()
        assert calls == [dm.observe]
        record = dm.describe(snapshot(), True)
        panel.events.put(('result', record))
        panel.drain()
        assert 'D:' in panel.status.get() and 'pagefile' in panel.status.get()
        assert '"repair_completed": false' in panel.output.get('1.0', 'end')
        scheduled = []
        monkeypatch.setattr(panel, 'after', lambda delay, action: scheduled.append(delay))
        panel.busy = True
        panel.auto_observe()
        assert scheduled == [5000] and len(calls) == 1
    finally:
        for timer in root.tk.call('after', 'info'):
            root.tk.call('after', 'cancel', timer)
        panel.destroy()
        root.destroy()
        import gc
        panel = root = None
        gc.collect()
