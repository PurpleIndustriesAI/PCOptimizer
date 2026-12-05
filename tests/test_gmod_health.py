import lzma
import struct
import zlib
import json
from pathlib import Path
import pytest
from pc_optimizer import gmod_health as health


def gma(data=b'hello', footer=True):
    header=b'GMAD\x03'+b'\0'*16+b'\0Fixture\0Description\0Author\0'+struct.pack('<I',1)
    table=struct.pack('<I',1)+b'lua/example.lua\0'+struct.pack('<QI',len(data),zlib.crc32(data))+b'\0'*4
    return header+table+data+(b'\0'*4 if footer else b'')


@pytest.mark.parametrize('legacy,footer',[(False,True),(False,False),(True,True),(True,False)])
def test_valid_gma_and_legacy_packages(tmp_path,legacy,footer):
    p=tmp_path/('test_legacy.bin' if legacy else 'test.gma')
    data=gma(footer=footer);p.write_bytes(lzma.compress(data,format=lzma.FORMAT_ALONE) if legacy else data)
    assert health.inspect_archive(p,deep=True)[0]=='Fixture'


def test_payload_crc_rejects_corruption(tmp_path):
    p=tmp_path/'addon.gma';p.write_bytes(gma().replace(b'hello',b'jello'))
    with pytest.raises(ValueError,match='CRC mismatch'):health.inspect_archive(p,deep=True)


def test_repair_is_reversible_and_not_repeated(tmp_path,monkeypatch):
    monkeypatch.setattr(health.psutil,'process_iter',lambda *a: [])
    game=tmp_path/'game';(game/'garrysmod').mkdir(parents=True)
    content=tmp_path/'steamapps/workshop/content/4000/123';content.mkdir(parents=True)
    broken=content/'addon.gma';broken.write_bytes(b'broken')
    findings=health.audit_workshop(tmp_path)
    assert findings[0].status=='corrupt'
    result=health.queue_repairs(game,tmp_path,findings,now=100000)
    assert result['ids']==['123']
    backup=Path(result['quarantined'][0]['backup'])
    assert backup.read_bytes()==b'broken'
    assert not broken.exists()
    assert health.queue_repairs(game,tmp_path,findings,now=100010)['ids']==[]
    assert health.restore_quarantined(game)==[str(broken)]
    assert broken.read_bytes()==b'broken'


def test_pending_steam_download_is_not_quarantined(tmp_path):
    folder=tmp_path/'steamapps/workshop';folder.mkdir(parents=True)
    (folder/'appworkshop_4000.acf').write_text('"AppWorkshop" { "NeedsDownload" "1" "WorkshopItemsInstalled" { "123" { "size" "50" } } }')
    assert health.audit_workshop(tmp_path)[0].status=='downloading'


def test_new_repair_preserves_pending_queue(tmp_path, monkeypatch):
    monkeypatch.setattr(health.psutil, 'process_iter', lambda *a: [])
    game = tmp_path/'game'
    state = game/'garrysmod/data/pcoptimizer'
    state.mkdir(parents=True)
    (state/'repair_queue.json').write_text(json.dumps({'ids': ['111']}))
    content = tmp_path/'steamapps/workshop/content/4000/222'
    content.mkdir(parents=True)
    (content/'addon.gma').write_bytes(b'broken')
    health.queue_repairs(game, tmp_path, health.audit_workshop(tmp_path), now=100000)
    assert json.loads((state/'repair_queue.json').read_text())['ids'] == ['111', '222']


def test_full_queue_does_not_quarantine_another_addon(tmp_path, monkeypatch):
    monkeypatch.setattr(health.psutil, 'process_iter', lambda *a: [])
    game = tmp_path/'game'
    state = game/'garrysmod/data/pcoptimizer'
    state.mkdir(parents=True)
    (state/'repair_queue.json').write_text(json.dumps({'ids': [str(x) for x in range(20)]}))
    content = tmp_path/'steamapps/workshop/content/4000/222'
    content.mkdir(parents=True)
    broken = content/'addon.gma'
    broken.write_bytes(b'broken')
    assert health.queue_repairs(game, tmp_path, health.audit_workshop(tmp_path), now=100000)['ids'] == []
    assert broken.exists()


def test_quick_scan_remembers_crc_failure_until_content_changes(tmp_path):
    content = tmp_path/'steamapps/workshop/content/4000/222'
    content.mkdir(parents=True)
    archive = content/'addon.gma'
    archive.write_bytes(gma().replace(b'hello', b'jello'))
    cache = tmp_path/'findings.json'
    health.preserve_deep_findings(health.audit_workshop(tmp_path, deep=True), cache, deep=True)
    assert health.preserve_deep_findings(health.audit_workshop(tmp_path), cache)[0].status == 'corrupt'
    archive.write_bytes(gma(data=b'repaired'))
    assert health.preserve_deep_findings(health.audit_workshop(tmp_path), cache)[0].status == 'header-valid'
