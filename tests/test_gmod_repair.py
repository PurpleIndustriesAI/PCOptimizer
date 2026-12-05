from datetime import datetime, timezone
import json

from pc_optimizer import gmod_repair as repair, gmod_watch as watch


def evidence(**updates):
    value = {'status': 'current_session_log', 'counts': {'missing_model_or_material': 3},
             'new_counts': {'missing_model_or_material': 1},
             'assets': {'materials/example.vmt': 3}}
    value.update(updates)
    return value


def test_assets_only_from_engine_prefixes_and_safe_relative_identifiers():
    text = '''11/02/2026 - 00:40:00: CMaterial::PrecacheVars: error loading vmt file for models/example/body
Error loading model 'models/example.mdl'
Failed to load texture "materials/example.vtf"
Particles: Missing 'particles/example.pcf'
Player: Error loading model 'models/private.mdl'
CMaterial::PrecacheVars: error loading vmt file for ../../private
Error loading model 'C:/Users/private/models/private.mdl'
CMaterial::PrecacheVars: error loading vmt file for https://example.com/private
'''
    result = repair.missing_assets(text)
    assert result == {'materials/models/example/body.vmt': 1, 'models/example.mdl': 1,
                      'materials/example.vtf': 1, 'particles/example.pcf': 1}
    assert 'private' not in json.dumps(result)


def test_assets_are_bounded():
    result = repair.missing_assets('\n'.join(f'Error loading model "models/m{i}.mdl"' for i in range(500)))
    assert len(result) == repair.ASSET_LIMIT


def test_watcher_retains_assets_without_duplicate_counts(tmp_path):
    path = tmp_path/'console.log'
    path.write_bytes(b'')
    reader = watch.ConsoleTail()
    reader.sample(path, 0)
    path.write_text('CMaterial::PrecacheVars: error loading vmt file for models/example\n')
    first = reader.sample(path, 0)
    assert first['assets'] == {'materials/models/example.vmt': 1}
    assert reader.sample(path, 0)['assets'] == first['assets']


def test_named_repeated_errors_queue_fixed_validation_and_do_not_duplicate(tmp_path):
    result = repair.auto_validation(tmp_path, evidence(), {'pid': 1}, True, now=100000)
    assert result['state'] == 'pending'
    request = json.loads((tmp_path/'validation-request.json').read_text())
    assert request['app_id'] == 4000 and request['origin'] == 'automatic_content_check'
    assert 'example' not in json.dumps(request)
    assert repair.auto_validation(tmp_path, evidence(), {'pid': 1}, True, now=100030)['state'] == 'pending'


def test_lua_and_texture_creation_errors_do_not_trigger_file_repair(tmp_path):
    for kind in ('missing_json_input', 'invalid_callback', 'texture_creation_error', 'material_definition'):
        data = evidence(counts={kind: 100}, new_counts={kind: 1})
        assert repair.auto_validation(tmp_path, data, {'pid': 1}, True, now=100000)['state'] == 'watching'
    assert not (tmp_path/'validation-request.json').exists()


def test_stale_and_quiet_output_do_not_start_repairs(tmp_path):
    for data in (evidence(status='stale_before_game_start'), evidence(new_counts={}), evidence(assets={})):
        assert repair.auto_validation(tmp_path, data, {'pid': 1}, True, now=100000)['state'] == 'watching'


def test_recent_manual_verification_prevents_another_expensive_scan(tmp_path):
    watch.store._atomic_write(tmp_path/'validation-request.json', {'state':'completed', 'app_id':4000,
        'updated_utc': datetime.fromtimestamp(99900, timezone.utc).isoformat()})
    assert repair.auto_validation(tmp_path, evidence(), {'pid': 1}, True, now=100000)['state'] == 'cooldown'


def test_same_evidence_is_not_automatically_retried_after_completed_verification(tmp_path):
    repair.auto_validation(tmp_path, evidence(), {'pid': 1}, True, now=100000)
    watch.store._atomic_write(tmp_path/'validation-request.json', {'state':'completed', 'app_id':4000})
    assert repair.auto_validation(tmp_path, evidence(), {'pid': 1}, True, now=200000)['state'] == 'needs_content_review'


def test_disabling_cancels_only_an_automatic_pending_request(tmp_path):
    repair.auto_validation(tmp_path, evidence(), {'pid': 1}, True, now=100000)
    assert repair.auto_validation(tmp_path, evidence(), None, False)['state'] == 'disabled'
    assert json.loads((tmp_path/'validation-request.json').read_text())['state'] == 'cancelled'
    watch.queue_validation(tmp_path)
    repair.auto_validation(tmp_path, evidence(), None, False)
    assert json.loads((tmp_path/'validation-request.json').read_text())['state'] == 'pending'


def test_failed_or_corrupt_request_requires_review(tmp_path):
    for content in ('{bad', '[]', '{"state":"failed"}'):
        (tmp_path/'validation-request.json').write_text(content)
        assert repair.auto_validation(tmp_path, evidence(), {'pid': 1}, True, now=100000)['state'] in ('failed', 'invalid')


def test_content_report_never_claims_screen_was_checked():
    report = repair.content_report(evidence())
    assert report['state'] == 'missing_content_reported'
    assert 'not guaranteed' in report['scope']
    assert repair.content_report(evidence(counts={}, assets={}))['state'] == 'no_matching_messages'


def test_gui_summary_marks_stale_evidence():
    from pc_optimizer.gmod_status_panel import status_text
    now = datetime(2026, 11, 2, tzinfo=timezone.utc)
    report = {'time_utc': now.isoformat(), 'content': {'summary': 'Missing content recorded.'},
              'automatic_repair': {'detail': 'Waiting for GMod to close.'}}
    assert 'Missing content recorded' in status_text(report, now)
    report['time_utc'] = '2020-01-01T00:00:00+00:00'
    assert 'stale' in status_text(report, now)
    assert 'unavailable' in status_text({}, now)


def test_automatic_request_runs_once_only_after_game_exit(tmp_path, monkeypatch):
    (tmp_path/'steam.exe').write_bytes(b'fixture')
    monkeypatch.setattr(watch.steam_library, 'steam_roots', lambda: [tmp_path])
    calls = []
    monkeypatch.setattr(watch.subprocess, 'Popen', lambda args, **kw: calls.append(args))
    repair.auto_validation(tmp_path, evidence(), {'pid': 1}, True, now=100000)
    assert watch.service_validation(tmp_path, True)['state'] == 'pending'
    assert calls == []
    assert watch.service_validation(tmp_path, False)['state'] == 'requested'
    watch.service_validation(tmp_path, False)
    assert calls == [[str(tmp_path/'steam.exe'), 'steam://validate/4000']]
