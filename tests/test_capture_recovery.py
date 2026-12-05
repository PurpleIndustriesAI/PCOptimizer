from datetime import datetime
from unittest.mock import Mock, patch

from pc_optimizer import incidents, store
from pc_optimizer.capture_recovery import CaptureRecovery, workshop_context


READY = {'foreground':True, 'not_responding':False}
STALE = {'last_frame_age_seconds':40}


def test_recovery_requires_continuous_foreground_responsiveness():
    recovery=CaptureRecovery(now=0)
    assert recovery.reason(READY, STALE, True, 40) is None
    assert recovery.reason(dict(READY,not_responding=True), STALE, True, 49) is None
    assert recovery.reason(READY, STALE, True, 50) is None
    assert recovery.reason(READY, STALE, True, 60)=='frame_events_stale_while_responsive'
    assert recovery.reason(dict(READY,foreground=False), STALE, False, 100) is None


def test_no_initial_frames_and_stopped_worker_can_recover():
    recovery=CaptureRecovery(now=0)
    assert recovery.reason(READY, {}, True, 0) is None
    assert recovery.reason(READY, {}, True, 20) is None
    assert recovery.reason(READY, {}, True, 30)=='no_initial_frame_events_while_responsive'
    assert recovery.reason(READY, {}, False, 31)=='capture_worker_stopped'


def test_recovery_has_five_minute_cooldown_and_three_per_hour_limit():
    recovery=CaptureRecovery(now=0)
    for start in (40, 340, 640):
        recovery.reason(READY, STALE, True, start)
        assert recovery.reason(READY, STALE, True, start+10)
        recovery.attempted(start+10)
        assert recovery.reason(READY, STALE, True, start+20) is None
    assert recovery.reason(READY, STALE, True, 1000) is None
    assert recovery.reason(READY, STALE, True, 3650)


def test_fresh_frames_are_never_restarted():
    recovery=CaptureRecovery(now=0)
    for t in (0,20,100):
        assert recovery.reason(READY, {'last_frame_age_seconds':0.2}, True, t) is None


def monitor(tmp_path):
    with patch.object(incidents,'GameSampler'), patch.object(incidents,'FrameCapture'):
        result=incidents.LiteMonitor(42,allow_without_frames=True)
    result.sampler.process.pid=42
    result.capture=Mock(executable='PresentMon.exe',output_dir=tmp_path,session='old')
    result.capture.is_running.return_value=True
    result.recovery=CaptureRecovery(now=0)
    result._save=Mock()
    return result


def test_recovery_preserves_pending_incident_and_only_restarts_owned_capture(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'DATA_DIR',tmp_path)
    target=monitor(tmp_path)
    target.detector.pending={'triggers':['window_not_responding']}
    target.detector.buffer.append({'monotonic':0})
    old=target.capture
    new=Mock(session='new')
    new.start.return_value=True
    with patch.object(incidents,'FrameCapture',return_value=new) as factory:
        target._recover_capture(READY,STALE,40)
        target._recover_capture(READY,STALE,50)
    assert target._save.call_args.args[0]['interrupted']
    old.stop.assert_called_once()
    new.start.assert_called_once()
    new.start_elevated.assert_not_called()
    assert factory.call_args.args==(42,)
    assert not target.detector.buffer
    assert target.capture_recovery_status['frames_verified'] is False
    assert (tmp_path/'gmod-capture-recovery.json').exists()


def test_manual_elevation_is_never_repeated(tmp_path):
    target=monitor(tmp_path)
    target.elevated=True
    target._recover_capture(READY,STALE,40)
    target._recover_capture(READY,STALE,50)
    target.capture.stop.assert_not_called()


def test_failed_stop_retains_existing_capture_and_does_not_start_duplicate(tmp_path):
    target=monitor(tmp_path)
    old=target.capture
    old.stop.side_effect=OSError('busy')
    with patch.object(incidents,'FrameCapture') as factory:
        target._recover_capture(READY,STALE,40)
        target._recover_capture(READY,STALE,50)
    factory.assert_not_called()
    assert target.capture is old
    assert target.capture_recovery_status['error']=='Worker stop failed: OSError'


def test_workshop_context_is_time_bounded_and_does_not_save_arbitrary_text():
    text='\n'.join([
        '[2026-11-09 09:42:13] [AppID 4000] Download item 104520368 requested by app',
        '[2026-11-09 09:42:13] [AppID 4000] Workshop update job started while app is running, commit : yes',
        '[2026-11-09 09:42:17] [AppID 4000] Download item 104520368 result : OK',
        '[2026-11-09 09:42:17] [AppID 4000] secret arbitrary message',
        '[2026-11-09 09:42:17] [AppID 123] Download item 1 result : OK',
        '[2026-11-09 06:42:17] [AppID 4000] Download item 2 result : OK'])
    epoch=datetime(2026,11,9,9,42,22).timestamp()
    rows=workshop_context(text,epoch-15,epoch+15)
    assert len(rows)==3
    assert rows[-1]['item']=='104520368'
    assert rows[-1]['result']=='OK'
    assert 'secret' not in str(rows)
