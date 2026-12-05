"""Voice and audio benchmark: parse mic sessions and frames, then measure frame time with the mic open vs closed."""
from datetime import datetime, timedelta

from pc_optimizer import voice_bench as vb

T0 = datetime(2026, 10, 29, 20, 0, 0)


def frames(pattern):
    """pattern: list of (seconds_offset, ms_between_presents)."""
    return [dict(time=T0 + timedelta(seconds=s), ms=ms) for s, ms in pattern]


def test_mic_csv_parsing_keeps_only_the_game():
    text = ('time,device,pid,process,state\n'
            '2026-10-29 20:00:01.000,Usb Audio Device,44868,gmod,active\n'
            '2026-10-29 20:00:04.500,Usb Audio Device,44868,gmod,inactive\n'
            '2026-10-29 20:00:02.000,Usb Audio Device,14124,steam,active\n')
    events = vb.parse_mic_csv(text, 'gmod')
    assert [(e['state'], e['device']) for e in events] == [('active', 'Usb Audio Device'), ('inactive', 'Usb Audio Device')]


def test_active_intervals_close_at_end_of_recording():
    events = [dict(time=T0 + timedelta(seconds=1), state='active', device='mic'),
              dict(time=T0 + timedelta(seconds=3), state='inactive', device='mic'),
              dict(time=T0 + timedelta(seconds=8), state='active', device='mic')]
    spans = vb.active_intervals(events, end=T0 + timedelta(seconds=10))
    assert spans == [(T0 + timedelta(seconds=1), T0 + timedelta(seconds=3)), (T0 + timedelta(seconds=8), T0 + timedelta(seconds=10))]


def test_presentmon_csv_with_date_time_column():
    text = ('Application,ProcessID,TimeInDateTime,MsBetweenPresents\n'
            'gmod.exe,44868,2026-10-29 20:00:00.0100000,8.3\n'
            'gmod.exe,44868,2026-10-29 20:00:00.0200000,9.1\n'
            'other.exe,1,2026-10-29 20:00:00.0300000,50\n')
    parsed = vb.parse_presentmon_csv(text, 'gmod.exe', utc_offset=timedelta(0))
    assert [f['ms'] for f in parsed] == [8.3, 9.1]
    assert parsed[0]['time'] == datetime(2026, 10, 29, 20, 0, 0, 10000)


def test_voice_causes_spikes_is_detected():
    pattern = [(s / 10, 8.0) for s in range(0, 100)]                 # 10 s of smooth 8 ms frames
    pattern += [(10 + s / 10, 8.0 if s % 5 else 120.0) for s in range(0, 30)]   # mic open: spikes every 0.5 s
    pattern += [(13 + s / 10, 8.0) for s in range(0, 70)]
    events = [dict(time=T0 + timedelta(seconds=10), state='active', device='Usb Audio Device'),
              dict(time=T0 + timedelta(seconds=13), state='inactive', device='Usb Audio Device')]
    result = vb.correlate(frames(pattern), events, end=T0 + timedelta(seconds=20))
    assert result['verdict'] == 'voice_spikes'
    assert result['mic_open']['spikes_per_min'] > result['mic_closed']['spikes_per_min']


def test_no_difference_means_voice_is_not_the_cause():
    pattern = [(s / 10, 8.0 if s % 37 else 60.0) for s in range(0, 200)]
    events = [dict(time=T0 + timedelta(seconds=5), state='active', device='mic'),
              dict(time=T0 + timedelta(seconds=10), state='inactive', device='mic')]
    assert vb.correlate(frames(pattern), events, end=T0 + timedelta(seconds=20))['verdict'] == 'no_voice_effect'


def test_mic_start_hitch_is_reported_separately():
    pattern = [(s / 10, 8.0) for s in range(0, 200)]
    pattern.append((5.05, 300.0))                                     # one stall right as the mic opens
    pattern.sort()
    events = [dict(time=T0 + timedelta(seconds=5), state='active', device='mic'),
              dict(time=T0 + timedelta(seconds=9), state='inactive', device='mic')]
    result = vb.correlate(frames(pattern), events, end=T0 + timedelta(seconds=20))
    assert result['start_hitches'] == [300.0] and result['verdict'] == 'mic_open_hitch'


def test_not_enough_data_is_said_plainly():
    assert vb.correlate([], [], end=T0)['verdict'] == 'insufficient_data'
    assert vb.correlate(frames([(s / 10, 8.0) for s in range(50)]), [], end=T0 + timedelta(seconds=5))['verdict'] == 'mic_never_opened'


def test_report_html_is_offline_and_has_a_chart():
    pattern = [(s / 10, 8.0 if s % 5 else 120.0) for s in range(0, 100)]
    events = [dict(time=T0 + timedelta(seconds=2), state='active', device='mic'),
              dict(time=T0 + timedelta(seconds=6), state='inactive', device='mic')]
    result = vb.correlate(frames(pattern), events, end=T0 + timedelta(seconds=10))
    page = vb.render_html(result, frames(pattern), events, dict(game='gmod.exe', mic='Usb Audio Device'))
    assert '<svg' in page and 'src="http' not in page and 'Mic open' in page


def test_voice_process_is_the_one_that_toggles():
    # GMod keeps its capture session open; Steam Voice opens the mic per push to talk.
    text = ('time,device,pid,process,state\n'
            '2026-10-29 20:00:24.620,Usb Audio Device,44868,gmod,active\n'
            '2026-10-29 20:00:24.620,Usb Audio Device,14124,steam,inactive\n'
            '2026-10-29 20:01:36.356,Usb Audio Device,14124,steam,active\n'
            '2026-10-29 20:01:37.759,Usb Audio Device,14124,steam,inactive\n'
            '2026-10-29 20:01:42.865,Usb Audio Device,14124,steam,active\n'
            '2026-10-29 20:01:44.733,Usb Audio Device,14124,steam,inactive\n')
    assert vb.pick_voice_process(text) == 'steam'
    assert len(vb.active_intervals(vb.parse_mic_csv(text, 'steam'), end=T0 + timedelta(minutes=5))) == 2


def test_real_presentmon_26_row_is_utc_and_lowercase():
    # Captured on 2026-10-29: PresentMon 2.6 with --date_time --v1_metrics.
    text = ('Application,ProcessID,SwapChainAddress,Runtime,SyncInterval,PresentFlags,Dropped,TimeInSeconds,'
            'msInPresentAPI,msBetweenPresents\n'
            'gmod.exe,44868,0x1,D3D9,-1,0,0,2026-10-29 13:00:49.660227000,0.2178,3.1462\n')
    frame = vb.parse_presentmon_csv(text, 'gmod.exe', utc_offset=timedelta(hours=-7))[0]
    assert frame['ms'] == 3.1462 and frame['time'] == datetime(2026, 10, 29, 6, 0, 49, 660227)


def test_toggle_count_ignores_the_first_seen_state():
    text = ('time,device,pid,process,state\n'
            '2026-10-29 20:00:24.620,Usb Audio Device,44868,gmod,active\n'
            '2026-10-29 20:01:11.670,Usb Audio Device,44868,gmod,inactive\n'
            '2026-10-29 20:01:11.764,Usb Audio Device,44868,gmod,active\n'
            '2026-10-29 20:00:24.620,Usb Audio Device,14124,steam,inactive\n'
            '2026-10-29 20:01:36.356,Usb Audio Device,14124,steam,active\n'
            '2026-10-29 20:01:37.759,Usb Audio Device,14124,steam,inactive\n'
            '2026-10-29 20:01:42.865,Usb Audio Device,14124,steam,active\n')
    assert vb.pick_voice_process(text) == 'steam'


def test_frames_are_aligned_to_the_recording_window_from_data():
    raw = [dict(time=datetime(2026, 10, 29, 13, 0, 49) + timedelta(seconds=s), ms=6.0) for s in range(180)]
    window = (datetime(2026, 10, 29, 20, 0, 24), datetime(2026, 10, 29, 20, 3, 44))
    aligned, shift = vb.align_frames(raw, window, utc_offset=timedelta(hours=-7))
    assert shift == timedelta(hours=7) and aligned[0]['time'] == datetime(2026, 10, 29, 20, 0, 49)


def test_first_run_after_boot_records_ten_minutes_then_five(tmp_path):
    state = tmp_path / 'voice-bench-state.json'
    assert vb.default_seconds(state, boot_time=1000.0) == 600
    assert vb.default_seconds(state, boot_time=1000.0) == 300      # same boot: normal window
    assert vb.default_seconds(state, boot_time=2000.0) == 600      # new boot: long window again


def test_corrupt_state_falls_back_to_the_long_window(tmp_path):
    state = tmp_path / 'voice-bench-state.json'
    state.write_text('{not json')
    assert vb.default_seconds(state, boot_time=5.0) == 600
