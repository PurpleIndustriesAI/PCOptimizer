import json
import os
from datetime import datetime

from pc_optimizer import gmod_watch as watch


def test_screenshot_errors_are_classified_without_messages():
    text = """Couldn't include file 'demoplayer.lua' - File not found or is empty (@lua/autorun/tttv_shared.lua (line 48))
gamemodes/terrortown/gamemode/cl_voice.lua:671: Tried to use a NULL entity!
lua/entities/gm2_info_screen.lua:110: bad argument #1 to 'JSONToTable' (string expected, got nil)
[DEPRECATION WARNING] Using 'AccessorFuncDT' is deprecated
bad argument #3 to 'Add' (function expected, got string)2
Player: [ERROR] private chat
"""
    assert watch.classify(text) == dict(missing_lua_include=1, invalid_entity=1,
        missing_json_input=1, deprecated_api=1, invalid_callback=1)
    assert 'private' not in json.dumps(watch.classify(text))


def test_old_console_is_never_current_evidence(tmp_path):
    path = tmp_path/'console.log'
    path.write_text('[ERROR] old\n')
    os.utime(path, (1700000000, 1700000000))
    result = watch.ConsoleTail().sample(path, 1700000020)
    assert result['status'] == 'stale_before_game_start'
    assert result['counts'] == {}


def test_open_windows_log_can_grow_without_modification_time_change(tmp_path):
    path = tmp_path/'console.log'
    path.write_bytes(b'[ERROR] historic\n')
    os.utime(path, (1700000000,1700000000))
    reader = watch.ConsoleTail()
    assert reader.sample(path,1700000020)['status'] == 'stale_before_game_start'
    with path.open('ab') as stream:
        stream.write(b'[ERROR] current\n')
    os.utime(path, (1700000000,1700000000))
    result = reader.sample(path,1700000020)
    assert result['counts'] == {'other_lua_error':1}
    assert result['freshness_evidence'] == 'observed appended bytes'
    assert reader.sample(path,1700000020)['counts'] == result['counts']
    assert reader.sample(path,1700000030)['counts'] == {}


def test_current_timestamped_startup_errors_survive_old_windows_mtime(tmp_path, monkeypatch):
    path = tmp_path/'console.log'
    path.write_text('[ERROR] untimestamped old\n01/01/2020 - 00:00:01: [ERROR] old\n'
                    '11/01/2026 - 21:42:55: \n[ERROR] current\n')
    os.utime(path, (1700000000,1700000000))
    started = datetime(2026,11,1,21,42,0).timestamp()
    monkeypatch.setattr(watch.time, 'time', lambda: started + 60)
    reader = watch.ConsoleTail()
    result = reader.sample(path,started)
    assert result['status'] == 'current_session_log'
    assert result['counts'] == {'other_lua_error':1}
    assert result['freshness_evidence'] == 'current engine timestamps'
    assert not reader.sample(path,started)['new_counts']


def test_actual_engine_timestamp_and_content_signatures():
    text = '''11/01/2026 - 21:42:36: Error! Variable "$envmaptint" is multiply defined in material "models/sample"!
11/01/2026 - 21:42:43: ShaderAPIDX8::CreateD3DTexture: D3DERR_INVALIDCALL (models/sample)
11/01/2026 - 21:42:53: Particles: Missing 'particles/example.pcf'
11/01/2026 - 21:42:53: Attemped to precache unknown particle system "example"!
11/01/2026 - 21:42:56: ERROR: Trying to derive entity example from non existant entity base_example!
11/01/2026 - 21:43:00: Player: [ERROR] not an engine error
'''
    assert watch.classify(text) == dict(material_definition=1, texture_creation_error=1,
                                       missing_particle=2, entity_dependency=1)


def test_tail_counts_once_handles_split_lines_and_rotation(tmp_path):
    path = tmp_path/'console.log'
    path.write_bytes(b'[ERROR] historic\n')
    reader = watch.ConsoleTail()
    assert reader.sample(path, 0)['counts'] == {}
    with path.open('ab') as stream:
        stream.write(b'[ERROR] first\n[ERROR] par')
    assert reader.sample(path, 0)['counts'] == {'other_lua_error': 1}
    with path.open('ab') as stream:
        stream.write(b'tial\n')
    assert reader.sample(path, 0)['counts'] == {'other_lua_error': 2}
    assert reader.sample(path, 0)['new_counts'] == {}
    path.write_bytes(b'[ERROR] new\n')
    assert reader.sample(path, 0)['counts'] == {}


def test_tail_bounds_bytes_and_ignores_partial_beginning(tmp_path):
    path = tmp_path/'console.log'
    path.write_bytes(b'')
    reader = watch.ConsoleTail()
    reader.sample(path, 0)
    path.write_bytes(b'x'*(watch.LIMIT+10)+b'\n[ERROR] last\n')
    result = reader.sample(path, 0)
    assert result['counts'] == {'other_lua_error': 1}
    assert result['skipped_older_bytes']


def test_later_steam_success_clears_lock_failure():
    text = '\n'.join([
        '[2026-11-01 19:32:04] [AppID 4000] Download item 123 result : Locking Failed',
        '[2026-11-01 19:33:04] [AppID 4000] Download item 123 result : OK',
        '[2026-10-01 19:33:04] [AppID 4000] Download item 456 result : Locking Failed'])
    rows = watch.steam_results(text, datetime(2026,11,1,20).timestamp())
    assert len(rows) == 1 and rows[0]['result'] == 'OK'


def test_report_keeps_limits_and_creates_offline_twins(tmp_path):
    result = watch.build_report({'status':'stale_before_game_start','counts':{}},
        [{'item':'123','result':'Locking Failed','time':'now'}], {'pid':7})
    watch.write_reports(tmp_path,result)
    assert result['blocked_updates'] == 1
    assert 'restart GMod' in result['next_steps'][0]
    for suffix in ('md','html','json'):
        assert (tmp_path/f'latest.{suffix}').is_file()
    page = (tmp_path/'latest.html').read_text()
    assert '<svg' in page and '<script' not in page


def test_missing_log_entry_is_not_treated_as_repaired():
    pending = [{'item':'123','result':'Locking Failed','time':'2026-11-01 19:32:04'}]
    assert watch.merge_downloads(pending, []) == pending
    newer = [{'item':'123','result':'OK','time':'2026-11-01 19:34:04'}]
    assert watch.merge_downloads(pending, newer) == newer
    assert watch.merge_downloads(newer, pending) == newer


def test_failed_tick_is_retried_and_worker_stops(tmp_path, monkeypatch):
    watcher = watch.GmodWatch(tmp_path)
    calls = []
    def tick():
        calls.append(1)
        if len(calls) == 1:
            raise OSError('temporary failure')
        watcher.stop_event.set()
    monkeypatch.setattr(watcher, 'tick', tick)
    monkeypatch.setattr(watch, 'INTERVAL', 0.001)
    watcher.run()
    assert len(calls) == 2


def test_validation_waits_for_game_exit_and_dispatches_once(tmp_path, monkeypatch):
    steam = tmp_path/'steam.exe'
    steam.write_bytes(b'fixture')
    monkeypatch.setattr(watch.steam_library, 'steam_roots', lambda: [tmp_path])
    calls = []
    monkeypatch.setattr(watch.subprocess, 'Popen', lambda args, **kw: calls.append((args, kw)))
    watch.queue_validation(tmp_path)
    assert watch.service_validation(tmp_path, True)['state'] == 'pending'
    assert not calls
    assert watch.service_validation(tmp_path, False)['state'] == 'requested'
    assert watch.service_validation(tmp_path, False)['state'] == 'requested'
    assert len(calls) == 1
    assert calls[0][0] == [str(steam), 'steam://validate/4000']
    assert calls[0][1]['shell'] is False


def test_validation_failure_does_not_loop_and_unknown_dispatch_does_not_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(watch.steam_library, 'steam_roots', lambda: [])
    watch.queue_validation(tmp_path)
    assert watch.service_validation(tmp_path, False)['state'] == 'failed'
    assert watch.service_validation(tmp_path, False)['state'] == 'failed'
    watch.store._atomic_write(tmp_path/'validation-request.json', {'state':'dispatching', 'app_id':4000})
    assert watch.service_validation(tmp_path, False)['state'] == 'dispatching'


def test_inaccessible_process_scan_defers_maintenance(monkeypatch):
    def denied(*args):
        raise watch.psutil.AccessDenied(1)
    monkeypatch.setattr(watch.psutil, 'process_iter', denied)
    assert watch.possible_game_running()


def test_validation_completion_requires_current_steam_evidence():
    when = datetime(2026, 11, 1, 21, 34, 18).astimezone().isoformat()
    request = {'state':'requested', 'app_id':4000, 'updated_utc':when}
    start = '[2026-11-01 21:34:18] Start validating appID 4000 on BuildID 1\n'
    scan = '[2026-11-01 21:34:53] Validation: full scan in "D:\\SteamLibrary\\steamapps\\common\\GarrysMod" found 1/2853 mismatching files\n'
    end = '[2026-11-01 21:38:00] AppID 4000 scheduler finished : removed from schedule (result No Error, state 0xc)\n'
    assert watch.validation_progress(request, end)['state'] == 'requested'
    partial = watch.validation_progress(request, start+scan)
    assert partial['state'] == 'requested' and partial['base_files_checked'] == 2853
    assert watch.validation_progress(request, start+scan+end)['state'] == 'completed'
    assert watch.validation_progress(request, (start+scan+end).replace('2026-11-01','2026-10-31')) == request
