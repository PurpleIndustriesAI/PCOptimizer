import struct
from types import SimpleNamespace
import pytest
from pc_optimizer import gmod_runtime, network_audit, store, incidents


def test_pe_architecture_validated_without_execution(tmp_path):
    for machine,bits in [(0x14c,32),(0x8664,64),(0xaa64,64),(0, None)]:
        image=bytearray(128);image[:2]=b'MZ';struct.pack_into('<I',image,60,80)
        image[80:84]=b'PE\0\0';struct.pack_into('<H',image,84,machine)
        path=tmp_path/'image.exe';path.write_bytes(image)
        assert gmod_runtime.image_architecture(path)==bits
    path.write_bytes(b'MZ')
    assert gmod_runtime.image_architecture(path) is None


def test_console_classification_does_not_retain_chat_or_addresses():
    text='''Player: [ERROR] this is chat
[ERROR] addon code failure
Failed to load sound "private/path.wav", file probably missing
Attempted to create unknown particle system type "impact_glass"!
Disconnected: 服务器人数已满,请稍后再试.
Disconnected: 抱歉，VIP预留通道
'''
    assert gmod_runtime.error_counts(text)=={'lua_error':1,'missing_sound':1,'unknown_particle':1}
    reasons=network_audit.server_rejections(text)
    assert len(reasons)==2 and 'Server full' in reasons[0] and 'Reserved/VIP' in reasons[1]
    advice=' '.join(gmod_runtime.recommendations(32,3600,{}))
    assert 'not proof' in advice and '64-bit' in advice


def test_explicit_network_probe_and_no_reply_meaning():
    values=iter([1,None,40,50])
    result=network_audit.probe('192.0.2.1',count=4,ping=lambda *a,**k:next(values),wait=lambda _:None)
    assert result['replies']==3 and result['no_reply']==1
    assert result['jitter_ms']==10  # Never bridge across the missing reply.
    assert 'cannot establish game packet loss' in result['limits']
    with pytest.raises(ValueError):network_audit.probe('-n 500')


def test_fps_target_persists_and_uses_foreground_measured_samples():
    assert store.load_settings()['target_fps']==60
    config=store.load_settings();config['target_fps']=144;store.save_settings(config)
    assert store.load_settings()['target_fps']==144
    for bad in ('nan','inf',True,0,'no',1001):
        with pytest.raises(ValueError):store.validate_target_fps(bad)
    detector=incidents.IncidentDetector(60)
    for t in range(3):
        detector.add({'monotonic':t,'timestamp':str(t),'foreground':False,'avg_fps':20})
    assert detector.pending is None
    for t in range(3,6):
        detector.add({'monotonic':t,'timestamp':str(t),'foreground':True,'avg_fps':20})
    assert 'below_fps_target' in detector.pending['triggers']


def test_process_table_skips_denied_process_before_cpu_query(monkeypatch):
    from pc_optimizer import telemetry, process_metrics
    process=SimpleNamespace(pid=99,info={'pid':99,'name':'protected.exe'})
    monkeypatch.setattr(telemetry.psutil,'process_iter',lambda attrs:iter([process]))
    monkeypatch.setattr(process_metrics,'readable_memory',lambda p:None)
    assert telemetry.get_process_snapshot()==[]
