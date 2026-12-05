from datetime import datetime
import json

from pc_optimizer.loading_diagnostics import (
    READ_LIMIT, SteamLoadingReader, diagnose, loading_context, steam_activity, write_report,
)


NOW = datetime(2026, 1, 1, 12, 1).timestamp()
REQUEST = '[2026-01-01 12:00:00] [AppID 4000] Download item 12345 requested by app'
PHASE = '[2026-01-01 12:00:01] AppID 4000 Workshop update changed : Running Update,Downloading,Staging,'


def row(text=REQUEST+'\n'+PHASE, disk=None, exe=r'Q:\Games\gmod.exe'):
    journal = {'disks': {'0 Q:': disk or {'busy_pct': 100, 'queue': 4, 'read_latency_ms': 250}},
               'proc_usage': [{'pid': 8, 'name': 'steam', 'io_bps': 5000000}]}
    return {'timestamp': '2026-01-01T12:01:00', 'attribution': journal,
            'loading': loading_context(exe, journal, {'status': 'available', 'events': steam_activity(text, NOW)})}


def test_real_shape_correlates_and_retains_io():
    result = diagnose([row()])
    assert result['classification'] == 'storage_with_workshop'
    assert result['peak_latency_ms'] == 250
    assert result['process_io_peaks'][0]['name'] == 'steam'
    assert 'RCA candidate' in result['summary']


def test_completed_job_alone_cannot_be_current_download():
    text = REQUEST+'\n[2026-01-01 12:00:30] [AppID 4000] Download item 12345 result : OK'
    assert diagnose([row(text)])['classification'] == 'storage_delay'


def test_other_game_and_raw_text_are_not_persisted():
    text = REQUEST.replace('4000', '730')+'\n[2026-01-01 12:00:00] chat private@example.test'
    assert steam_activity(text, NOW) == []


def test_old_and_future_evidence_is_rejected():
    assert steam_activity(REQUEST, NOW+601) == []
    assert steam_activity(REQUEST, NOW-61) == []


def test_request_not_near_disk_pressure_is_not_attributed():
    r = row()
    r['timestamp'] = '2026-01-01T12:04:00'
    assert diagnose([r])['classification'] == 'storage_delay'


def test_other_volume_is_not_game_volume():
    assert diagnose([row(exe=r'R:\Games\gmod.exe')])['classification'] == 'unresolved'
    assert diagnose([row(exe='')])['classification'] == 'unresolved'


def test_invalid_counters_do_not_become_pressure():
    for value in (None, True, float('nan'), float('inf'), '9999'):
        assert diagnose([row(disk={'busy_pct': 100, 'queue': 4, 'read_latency_ms': value})])['classification'] == 'unresolved'


def test_size_and_phase_are_allowlisted():
    text = '[2026-01-01 12:00:00] AppID 4000 update started : download 0/574851120, store 0/0, reuse 0/0, delta 0/0, stage 0/1220595729 '
    event = steam_activity(text, NOW)[0]
    assert event['staged_bytes'] == 1220595729


def test_reader_bounded_cached_and_rotated(tmp_path):
    logs = tmp_path/'logs'; logs.mkdir()
    path = logs/'workshop_log.txt'
    path.write_text('private '*READ_LIMIT+'\n'+REQUEST+'\n')
    reader = SteamLoadingReader([tmp_path])
    first = reader.sample(NOW)
    assert len(first['events']) == 1
    assert len(reader.cache[path][1].encode()) <= READ_LIMIT
    cached = reader.cache[path]
    assert reader.sample(NOW)['events'] == first['events']
    assert reader.cache[path] is cached
    assert reader.sample(NOW+601)['events'] == []
    path.write_text('new log\n')
    assert reader.sample(NOW)['events'] == []
    path.unlink()
    assert reader.sample(NOW)['status'] == 'unavailable'


def test_reports_keep_complete_same_evidence_and_escape(tmp_path):
    report = {'samples': [row()], 'loading_diagnosis': diagnose([row()]), 'marker': '<script>unsafe</script>'}
    write_report(tmp_path, report)
    md = (tmp_path/'latest.md').read_text()
    page = (tmp_path/'latest.html').read_text()
    assert json.dumps(report, indent=2, ensure_ascii=True) in md
    assert '&lt;script&gt;unsafe&lt;/script&gt;' in page
    assert '<script>' not in page
    assert 'Storage delay per pressure sample' in page
