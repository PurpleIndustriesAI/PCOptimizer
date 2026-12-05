from datetime import datetime, timezone
import json

from pc_optimizer import hang_comparison as hc, gmod_watch, network_audit, game_health, store


def row(t, responding=True, cpu=20, latency=1):
    return {'timestamp':datetime.fromtimestamp(1700000000+t,timezone.utc).isoformat(),
            'game_pid':42,'window_responding':responding,'process_status':'running',
            'attribution':{'cpu_total_pct':cpu,'ram_available_mb':7000,
                           'disks':{'0 D:':{'read_latency_ms':latency,'busy_pct':99 if latency>100 else 5}}}}


def test_full_hang_and_recovery_are_compared_without_claiming_a_cure(tmp_path,monkeypatch):
    monkeypatch.setattr(hc,'repair_observation',lambda:{})
    recorder=hc.EpisodeRecorder(tmp_path)
    for t in range(0,20,5):recorder.observe(row(t))
    for t in range(20,125,5):recorder.observe(row(t,False,60,500))
    assert len(list((tmp_path/'episodes').glob('*.json')))==1
    for t in range(125,145,5):recorder.observe(row(t,True,25,2))
    report=json.loads(next((tmp_path/'episodes').glob('*.json')).read_text())
    assert report['complete'] and report['observed_hang_seconds']==105
    assert report['comparison']['before']['sample_count']==3
    assert report['comparison']['during']['sample_count']==21
    assert report['comparison']['after']['sample_count']==4
    assert report['comparison']['during']['disks']['0 D:']['read_latency_ms']['max']==500
    assert report['comparison']['after']['disks']['0 D:']['read_latency_ms']['max']==2
    assert report['comparison']['fps_result']=='no_measured_frames_available'
    assert 'does not prove' in report['comparison']['causation']
    assert next((tmp_path/'episodes').glob('*.html')).exists()
    assert next((tmp_path/'episodes').glob('*.md')).exists()


def test_unknown_values_are_not_zero_load():
    result=hc.summarize([{'timestamp':row(0)['timestamp'],'attribution':None}])
    assert result['system_cpu_pct']['max'] is None
    assert result['ram_available_mb']['min'] is None
    assert result['gpu_util_pct']['count']==0


def test_exit_and_stop_do_not_claim_successful_recovery(tmp_path,monkeypatch):
    monkeypatch.setattr(hc,'repair_observation',lambda:{})
    recorder=hc.EpisodeRecorder(tmp_path)
    for t in (0,5,10):recorder.observe(row(t,False))
    recorder.observe(dict(row(15,None),process_status='exited'))
    report=json.loads(next((tmp_path/'episodes').glob('*.json')).read_text())
    assert report['process_exited'] and not report['complete']
    assert report['comparison']['after']['sample_count']==0
    recorder=hc.EpisodeRecorder(tmp_path)
    for t in (30,35,40):recorder.observe(row(t,False))
    recorder.finish()
    assert len(list((tmp_path/'episodes').glob('*.json')))==2


def test_brief_response_does_not_end_a_hang_comparison(tmp_path,monkeypatch):
    monkeypatch.setattr(hc,'repair_observation',lambda:{})
    recorder=hc.EpisodeRecorder(tmp_path)
    for t in (0,5,10):recorder.observe(row(t,False))
    recorder.observe(row(15,True))
    recorder.observe(row(20,False))
    assert recorder.current['recovered_epoch'] is None
    for t in (25,30,35,40):recorder.observe(row(t,True))
    assert len(list((tmp_path/'episodes').glob('*.json')))==1
    assert json.loads(next((tmp_path/'episodes').glob('*.json')).read_text())['observed_hang_seconds']==25


def test_episode_memory_limit_is_explicit_and_baseline_is_retained(tmp_path,monkeypatch):
    monkeypatch.setattr(hc,'repair_observation',lambda:{})
    monkeypatch.setattr(hc,'write_episode',lambda *_:None)
    recorder=hc.EpisodeRecorder(tmp_path)
    for t in range(0,20,5):recorder.observe(row(t))
    for t in range(20,1200,5):recorder.observe(row(t,False))
    assert len(recorder.current['samples'])==hc.MAX_ROWS
    assert recorder.current['truncated_samples']>0
    assert recorder.current['samples'][0]['window_responding'] is True


def test_repair_observation_rejects_stale_policy_files(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'DATA_DIR',tmp_path)
    (tmp_path/'game-state.json').write_text(json.dumps({'heartbeat_epoch':10,'enforcement':{'status':'enforced'}}))
    assert hc.repair_observation(now=100)=={}
    (tmp_path/'game-state.json').write_text(json.dumps({'heartbeat_epoch':99,'enforcement':{'status':'enforced'}}))
    assert hc.repair_observation(now=100)['controller']['status']=='enforced'


def test_challenge_message_is_a_connection_condition_not_player_chat():
    real='11/10/2026 - 00:41:31: Bad challenge. Try again.'
    assert gmod_watch.classify(real)=={'connection_challenge_rejected':1}
    assert len(network_audit.server_rejections(real))==1
    assert 'challenge' in network_audit.server_rejections(real)[0]
    chat='Player: Bad challenge. Try again.'
    assert gmod_watch.classify(chat)=={}
    assert network_audit.server_rejections(chat)==[]


def test_journal_attribution_keeps_actual_cpu_load_and_queue():
    result=game_health.journal_attribution({'epoch':100,'cpu_total_pct':81,'cpu_ready_queue':4,'cpu_cores_at_95pct':2},now=101)
    assert result['cpu_total_pct']==81
    assert result['cpu_ready_queue']==4
    assert result['cpu_cores_at_95pct']==2


def test_frame_observation_requires_current_game_and_fresh_timestamp(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'DATA_DIR',tmp_path)
    value={'game_pid':42,'active':True,'time':datetime.fromtimestamp(100,timezone.utc).isoformat(),
           'fps_source':'PresentMon / MsBetweenPresents','avg_fps':119.5}
    path=tmp_path/'gmod-incident-recorder.json'
    path.write_text(json.dumps(value))
    assert hc.capture_observation(42,now=105)['avg_fps']==119.5
    assert hc.capture_observation(43,now=105) is None
    assert hc.capture_observation(42,now=121) is None


def test_comparison_never_uses_unknown_or_estimated_fps():
    rows=[dict(row(1),frame_observation={'fps_source':'unavailable','avg_fps':999}),
          dict(row(2),frame_observation={'fps_source':'PresentMon / MsBetweenPresents','avg_fps':73.2})]
    assert hc.summarize(rows)['measured_fps']['mean']==73.2
    assert hc.compare(rows,1700000000)['fps_result']=='linked_measured_samples'
