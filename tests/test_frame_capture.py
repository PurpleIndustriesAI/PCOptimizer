import json
import math
from types import SimpleNamespace
import pytest
from pc_optimizer.frame_capture import FrameCapture, SOURCE, frame_statistics, normalize_session
from pc_optimizer import benchmark, store


def test_actual_intervals_are_not_limited_by_display_refresh():
    stats = frame_statistics([1000/144]*1000)
    assert stats['avg_fps'] == 144
    assert stats['one_percent_low_fps'] == 144


def test_weighted_average_and_slowest_one_percent():
    stats = frame_statistics([5]*99+[50])
    assert stats['avg_fps'] == round(100000/545, 2)
    assert stats['one_percent_low_fps'] == 20
    assert frame_statistics([5]*99)['one_percent_low_fps'] is None


def test_pid_swap_chain_and_staleness(tmp_path):
    capture=FrameCapture(10,output_dir=tmp_path)
    for _ in range(120):
        assert capture.ingest({'ProcessID':'10','msBetweenPresents':'5','SwapChainAddress':'A'}, now=10)
    for _ in range(2):
        capture.ingest({'ProcessID':'10','msBetweenPresents':'100','SwapChainAddress':'B'}, now=10)
    for pid,value in [('11','1'),('10','NaN'),('10','inf'),('10','0'),('10','-3')]:
        assert not capture.ingest({'ProcessID':pid,'msBetweenPresents':value},now=10)
    assert capture.snapshot(live=True,now=11)['avg_fps']==200
    assert capture.snapshot(live=True,now=14)['avg_fps'] is None
    assert capture.snapshot()['frame_count']==120


def test_unavailable_capture_never_fabricates_frames(tmp_path):
    capture=FrameCapture(None,output_dir=tmp_path)
    assert not capture.start()
    assert capture.snapshot()['avg_fps'] is None
    engine=benchmark.BenchmarkEngine()
    assert engine.get_live_performance_hud()['fps'] is None
    assert engine.get_live_performance_hud()['render_latency_ms'] is None


def test_legacy_data_retained_but_not_reported_as_real():
    original={'session_id':'old','game_name':'cs2.exe','avg_fps':25.1,'one_percent_low_fps':23,'samples':[{'fps':25.1,'frame_time_ms':39.8}]}
    store.save_benchmarks([original])
    engine=benchmark.BenchmarkEngine()
    view=engine.get_session_details('old')
    assert view['avg_fps'] is None
    assert view['legacy_estimated_fps']['avg_fps']==25.1
    assert view['samples'][0]['fps'] is None
    assert view['diagnostics']['overall_status']=='UNVERIFIED'
    assert view['diagnostics']['bottlenecks']==[]
    assert store.load_benchmarks()[0]==original


@pytest.mark.parametrize('exit_code', [0, 1])
def test_exited_elevation_request_does_not_wait_forever(tmp_path, exit_code):
    capture = FrameCapture(10, output_dir=tmp_path)
    capture.done_path = tmp_path/'worker.done'
    capture._launcher = SimpleNamespace(poll=lambda: exit_code)
    capture._tail()
    result = capture.snapshot(live=True)
    assert result['avg_fps'] is None
    assert 'exited without frames' in result['fps_status']


def test_completed_elevated_capture_drains_final_frames(tmp_path):
    capture = FrameCapture(10, output_dir=tmp_path)
    capture.done_path = tmp_path/'worker.done'
    capture.done_path.touch()
    capture.raw_path.write_text('ProcessID,msBetweenPresents,SwapChainAddress\n10,10,A\n10,10,A\n')
    capture._launcher = SimpleNamespace(poll=lambda: 0)
    capture._tail()
    assert capture.snapshot()['frame_count'] == 2
    assert capture.snapshot()['avg_fps'] == 100


def test_elevation_launch_failure_is_unavailable(tmp_path, monkeypatch):
    from pathlib import Path
    from pc_optimizer import frame_capture
    wrapper = tmp_path/'.local/bin/Invoke-LabeledElevation.ps1'
    wrapper.parent.mkdir(parents=True)
    wrapper.touch()
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    def fail(*args, **kwargs):
        raise OSError('Launch denied')
    monkeypatch.setattr(frame_capture.subprocess, 'Popen', fail)
    capture = FrameCapture(10, executable='PresentMon.exe', output_dir=tmp_path)
    assert not capture.start_elevated()
    assert not capture.is_running()
    assert capture.snapshot()['avg_fps'] is None
    assert 'Could not request' in capture.error
