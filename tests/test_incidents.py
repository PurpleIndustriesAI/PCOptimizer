import json
import pytest
from pc_optimizer import incidents, store, benchmark
from pc_optimizer.frame_capture import FrameCapture, SOURCE


def sample(t, **changes):
    return dict(timestamp=incidents.iso(1700000000+t), monotonic=t, foreground=True,
                not_responding=False, frame_time_ms=8, frame_time_p99_ms=12,
                game_ping_ms=40, icmp_ms=2, icmp_status='reply', **changes)


def test_fixed_thirty_second_window_and_repeated_spikes():
    detector=incidents.IncidentDetector()
    for t in range(20):
        assert detector.add(sample(t)) is None
    for t in range(20,35):
        row=sample(t); row['frame_time_p99_ms']=120
        assert detector.add(row) is None
    result=detector.add(sample(35))
    assert result['trigger_monotonic']==20
    assert result['samples'][0]['monotonic']==5
    assert result['samples'][-1]['monotonic']==35
    assert 'frame_time_spike' in result['triggers']
    assert detector.add(dict(sample(36),frame_time_p99_ms=200)) is None
    assert detector.pending is None


def test_ping_spikes_are_separate_from_frames_and_timeouts():
    detector=incidents.IncidentDetector()
    for t in range(10):detector.add(sample(t))
    detector.add(dict(sample(10),game_ping_ms=100))
    assert detector.pending['triggers']==['game_ping_ms_spike']
    detector=incidents.IncidentDetector()
    for t in range(3):detector.add(dict(sample(t),icmp_ms=None,icmp_status='no_reply'))
    assert detector.pending['triggers']==['icmp_no_reply']


def test_background_cap_unavailable_frames_and_partial_shutdown():
    detector=incidents.IncidentDetector()
    detector.add(dict(sample(0),foreground=False,frame_time_p99_ms=500,game_ping_ms=None,icmp_ms=None))
    assert detector.pending is None
    detector.add(sample(1),manual=True)
    assert detector.finish()['interrupted'] is True


def test_rolling_frames_bound_memory_and_select_one_swapchain(tmp_path):
    capture=FrameCapture(10,output_dir=tmp_path,rolling_seconds=45)
    for t in range(100):
        for chain,ms in [('a',10),('a',10),('b',100)]:
            capture.ingest({'ProcessID':'10','MsBetweenPresents':str(ms),'SwapChainAddress':chain},now=t)
    assert not capture._frames
    assert len(capture._timeline['a'])<=92
    chain,rows=capture.timeline(80,90)
    assert chain=='a' and len(rows)==22
    assert capture.snapshot(live=True,now=99)['avg_fps']==100


def test_incident_persists_and_history_flags_rca(tmp_path):
    capture=FrameCapture(10,output_dir=tmp_path,rolling_seconds=45)
    for n in range(301):
        capture.ingest({'ProcessID':'10','MsBetweenPresents':'100','SwapChainAddress':'a'},now=5+n/10)
    event={'trigger_monotonic':20,'trigger_time':incidents.iso(1700000020),
           'triggers':['frame_time_spike'],'samples':[sample(t) for t in range(5,36)]}
    record=incidents.incident_record(event,capture,'example.exe',10)
    assert record['window_complete'] and record['duration_sec']==30
    assert record['fps_source']==SOURCE and record['avg_fps']==10
    assert record['rca_status']=='needs_review'
    store.append_benchmark(record)
    engine=benchmark.BenchmarkEngine()
    assert engine.get_session_details(record['session_id'])['ai_review_required']
    assert 'FLAGGED FOR RCA' in engine.get_session_details(record['session_id'])['diagnostics']['detailed_logs']


def test_bad_ping_target_rejected_before_any_probe():
    with pytest.raises(ValueError):
        incidents.GameSampler(__import__('os').getpid(), '-n')


def test_missing_measurements_are_not_zero_fps_or_ping(tmp_path):
    event={'trigger_monotonic':1,'trigger_time':incidents.iso(1700000001),
           'triggers':['user_marked_stutter'],
           'samples':[dict(sample(1),game_ping_ms=None,icmp_ms=None)]}
    record=incidents.incident_record(event,FrameCapture(10,output_dir=tmp_path),'example.exe',10)
    assert record['avg_fps'] is None and record['avg_ping_ms'] is None
    assert not record['window_complete']


def test_single_long_frame_and_relative_fps_drop():
    detector=incidents.IncidentDetector()
    for t in range(16):detector.add(dict(sample(t),avg_fps=144))
    detector.add(dict(sample(16),avg_fps=60,max_frame_time_ms=250))
    assert set(detector.pending['triggers']) == {'frame_time_spike','fps_drop'}


def test_malformed_or_stale_ping_bridge_is_unavailable(tmp_path,monkeypatch):
    import os,time
    monkeypatch.setattr(incidents,'window_health',lambda pid:{'foreground':True,'not_responding':False})
    path=tmp_path/'garrysmod/data/pcoptimizer/latency.json'
    path.parent.mkdir(parents=True)
    sampler=incidents.GameSampler(os.getpid(),game_path=tmp_path)
    for invalid in [[],{'ping_ms':True,'epoch':time.time()},{'ping_ms':42,'epoch':time.time()-10},{'ping_ms':42,'epoch':None}]:
        path.write_text(json.dumps(invalid))
        assert sampler.sample()['game_ping_ms'] is None
    path.write_text(json.dumps({'ping_ms':42,'epoch':time.time()}))
    assert sampler.sample()['game_ping_ms']==42


def test_bridge_install_preserves_edits_and_all_detail_views(tmp_path):
    from pc_optimizer.ping_bridge import install,LUA
    from pc_optimizer.performance_audit import format_session_detail
    (tmp_path/'garrysmod').mkdir()
    path=install(tmp_path)
    assert path.read_text()==LUA
    path.write_text('user edit')
    with pytest.raises(ValueError):install(tmp_path)
    s={'fps_source':'unavailable','recording_mode':'lite_incident','avg_ping_ms':None,'samples':[]}
    for view in ['Diagnostic Root Cause','Power','Frame','Memory','Storage','Raw']:
        detail=format_session_detail(s,view)
        assert 'N/A' in detail
        assert '300W PSU' not in detail


def test_swapchain_churn_cannot_grow_rolling_recorder(tmp_path):
    capture=FrameCapture(10,output_dir=tmp_path,rolling_seconds=45)
    for n in range(1000):
        capture.ingest({'ProcessID':'10','MsBetweenPresents':'10','SwapChainAddress':str(n)},now=10)
    assert len(capture._timeline)<=8
    assert len(capture._recent)<=8


def test_below_fps_target_has_300s_cooldown():
    detector = incidents.IncidentDetector(target_fps=60)
    saved = []
    for t in range(36):
        res = detector.add(dict(sample(t), avg_fps=35.0, frame_time_p99_ms=25.0))
        if res is not None:
            saved.append(res)
    assert len(saved) == 1
    assert 'below_fps_target' in saved[0]['triggers']
    saved2 = []
    for t in range(36, 120):
        res = detector.add(dict(sample(t), avg_fps=35.0, frame_time_p99_ms=25.0))
        if res is not None:
            saved2.append(res)
    assert saved2 == []

