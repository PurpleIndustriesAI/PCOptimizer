from pc_optimizer.frame_capture import frame_statistics, SOURCE
from pc_optimizer.performance_audit import audit, compare


def measured(interval=20):
    return dict(frame_statistics([interval]*2000), fps_source=SOURCE,
                game_name='fixture.exe', benchmark_context='map A, 1080p, high, foreground')


def test_comparison_rejects_unmeasured_or_mismatched_runs():
    before=measured()
    after=dict(measured(16), benchmark_context='menu')
    assert not compare(before,after)['comparable']
    assert compare(before,after)['deltas']=={}
    assert not compare(before,dict(before,fps_source='legacy estimate'))['comparable']


def test_comparison_uses_frame_time_and_flags_short_runs():
    result=compare(measured(),measured(16))
    assert result['comparable']
    assert result['deltas']['avg_fps']['change_percent']==25
    assert result['deltas']['frame_time_p99_ms']['change_percent']==-20
    assert 'shorter' in ' '.join(audit(dict(measured(),captured_seconds=3))['warnings'])


def test_percentiles_and_slow_frames():
    stats=frame_statistics([10]*990+[100]*10)
    assert stats['frame_time_p99_ms']==10
    assert stats['frames_over_50ms']==10
    assert stats['one_percent_low_fps']==10
