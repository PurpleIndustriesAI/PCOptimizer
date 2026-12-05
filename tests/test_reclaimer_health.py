import json
import os
import time
from datetime import datetime
from pathlib import Path
import pytest
from pc_optimizer import reclaimer_health as rh


def test_dated_log_discovery_and_session_freshness(tmp_path):
    logs = tmp_path / 'Logs'
    logs.mkdir()
    old = logs / 'client.log'
    old.write_text('old')
    os.utime(old, (time.time() - 100, time.time() - 100))
    new = logs / 'client-2026-11-17_062409-v0.10.5.log'
    new.write_text('new')
    assert rh.find_log(tmp_path, time.time() - 2) == new
    assert rh.find_log(tmp_path, time.time() + 10) is None


def test_only_structured_engine_evidence_is_retained():
    missing = '17:59:07.853 [audio] sound bank haloreach: no file of it (sfx.haloreach.fsb) in []: its sounds play silent'
    assert rh.classify_line(missing)['bank'] == 'haloreach'
    for text in ('[chat] player says [audio] failed to open device', 'name: [host] the game closed normally',
                 '[audio] arbitrary chat or file path', 'x' * 10000):
        assert rh.classify_line(text) is None
    assert rh.classify_line('[audio] output Speakers: 2 ch, 48000 Hz, F32')['event'] == 'audio_output_opened'
    assert rh.classify_line('[host] the game closed normally')['event'] == 'normal_exit'


def test_tail_handles_partial_lines_rotation_and_truncation(tmp_path):
    p = tmp_path / 'one.log'
    p.write_text('[audio] failed to open audio')
    reader = rh.ReclaimerLogReader()
    assert not reader.read(p)['counts']
    with p.open('a') as f:
        f.write(' device\n')
    state = reader.read(p)
    assert state['counts']['audio_device_error'] == 1
    assert reader.read(p)['counts']['audio_device_error'] == 1
    p.write_text('[host] the game closed normally\n')
    state = reader.read(p)
    assert state['counts'] == {'normal_exit': 1}
    other = tmp_path / 'two.log'
    other.write_text('[audio] failed to start output\n')
    assert reader.read(other)['counts'] == {'audio_device_error': 1}


def test_rtt_requires_actual_fresh_timestamp(tmp_path):
    now = time.time()
    stamp = datetime.fromtimestamp(now - 1).strftime('%H:%M:%S.%f')[:12]
    p = tmp_path / 'client.log'
    p.write_text(f'{stamp} [online] peer 0xab at 192.0.2.1:49176: rtt 93.5 ms (min 75.0) loss in 0.4% out 0.0% sent 2 pkt\n')
    reader = rh.ReclaimerLogReader()
    assert reader.read(p, now)['peer']['rtt_ms'] == 93.5
    assert reader.read(p, now + 12)['peer'] is None
    assert rh.ReclaimerLogReader().read(p, now + 12)['peer'] is None
    p.write_text('[online] peer 0xab at 192.0.2.1:1: rtt 2 ms loss in 0% out 0%\n')
    assert rh.ReclaimerLogReader().read(p)['peer'] is None


def test_large_log_has_bounded_reads_and_history(tmp_path):
    p = tmp_path / 'client.log'
    p.write_text('private content\n' * 10000 + '[audio] failed to open output\n' * 500)
    reader = rh.ReclaimerLogReader()
    state = reader.read(p)
    assert len(state['events']) == 80
    assert state['skipped_bytes'] > 0
    assert 'private content' not in json.dumps(state)


def test_missing_default_is_not_a_muted_setting(tmp_path):
    (tmp_path / 'settings.json').write_text(json.dumps({'audio': {'master_volume': 1, 'muted': False}}))
    state = rh.audio_configuration(tmp_path)
    assert state['issues'] == []
    assert state['audibility'] == 'unverified'


@pytest.mark.parametrize('value,suffix', [(0, 'zero'), (-1, 'invalid'), (float('nan'), 'invalid'), (True, 'invalid'), ('0', 'invalid')])
def test_audio_configuration_reports_explicit_failures(tmp_path, value, suffix):
    (tmp_path / 'settings.json').write_text(json.dumps({'audio': {'game_volume': value}}))
    assert 'audio_game_volume_' + suffix in rh.audio_configuration(tmp_path)['issues']


def test_repair_preserves_other_settings_and_exact_backup(tmp_path):
    original = b'{"audio":{"game_volume":0,"master_volume":0.5,"muted":false},"controls":{"special":17}}'
    (tmp_path / 'settings.json').write_bytes(original)
    result = rh.restore_gameplay_volume(tmp_path, tmp_path / 'backup', running=lambda: False)
    assert result['status'] == 'applied'
    assert Path(result['backup']).read_bytes() == original
    actual = json.loads((tmp_path / 'settings.json').read_text())
    assert actual['controls'] == {'special': 17}
    assert actual['audio']['game_volume'] == 1


def test_repair_defers_when_game_running_or_starts_during_repair(tmp_path):
    p = tmp_path / 'settings.json'
    p.write_text('{"audio":{"game_volume":0}}')
    before = p.read_bytes()
    assert rh.restore_gameplay_volume(tmp_path, running=lambda: True)['status'] == 'deferred'
    values = iter([False, True])
    assert rh.restore_gameplay_volume(tmp_path, tmp_path / 'backup', running=lambda: next(values))['status'] == 'deferred'
    assert p.read_bytes() == before


def test_successful_output_is_not_claimed_audible():
    summary = rh.summarize_audio({'counts': {'audio_output_opened': 1}}, {'issues': []})
    assert 'unverified' in summary


def test_queue_does_not_claim_success_when_settings_cannot_be_saved(monkeypatch):
    monkeypatch.setattr(rh.store, 'load_settings', lambda: {})
    monkeypatch.setattr(rh.store, 'save_settings', lambda data: False)
    assert rh.request_volume_repair()['status'] == 'unavailable'


def test_already_correct_settings_are_not_rewritten(tmp_path):
    raw = b'{"audio":{"game_volume":1,"master_volume":1,"muted":false},"custom":42}'
    path = tmp_path / 'settings.json'
    path.write_bytes(raw)
    backup = tmp_path / 'backups'
    result = rh.restore_gameplay_volume(tmp_path, backup, running=lambda: False)
    assert result['status'] == 'unchanged'
    assert path.read_bytes() == raw
    assert not backup.exists()


def test_failure_to_clear_pending_request_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(rh.store, 'load_settings', lambda: {'reclaimer_audio_repair_pending': True})
    monkeypatch.setattr(rh.store, 'save_settings', lambda data: False)
    monkeypatch.setattr(rh.store, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(rh, 'restore_gameplay_volume', lambda: {'status': 'unchanged', 'summary': 'Already correct.'})
    result = rh.apply_pending_repair()
    assert result['pending_clear_failed']
    assert json.loads((tmp_path / 'reclaimer-audio-repair.json').read_text())['pending_clear_failed']
