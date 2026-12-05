"""gmod_content parsers (GMA, VPK, BSP) and gmod_doctor checks, with synthetic files. No running game needed."""
import io
import struct
import zipfile
from datetime import datetime

from pc_optimizer import gmod_content as gc
from pc_optimizer import gmod_doctor as gd


def _gma(path, files):
    with open(path, 'wb') as f:
        f.write(b'GMAD' + bytes([3]) + b'\0' * 16 + b'\0')
        for s in ('Title', 'desc', 'author'):
            f.write(s.encode() + b'\0')
        f.write(struct.pack('<i', 1))
        for i, (name, data) in enumerate(files, 1):
            f.write(struct.pack('<I', i) + name.encode() + b'\0' + struct.pack('<qI', len(data), 0))
        f.write(struct.pack('<I', 0))
        for _, data in files:
            f.write(data)


def _vpk(path, files):
    tree = bytearray()
    by_ext = {}
    for p in files:
        folder, _, rest = p.rpartition('/')
        name, _, ext = rest.rpartition('.')
        by_ext.setdefault(ext, {}).setdefault(folder or ' ', []).append(name)
    for ext, folders in by_ext.items():
        tree += ext.encode() + b'\0'
        for folder, names in folders.items():
            tree += folder.encode() + b'\0'
            for n in names:
                tree += n.encode() + b'\0' + struct.pack('<IHHIIH', 0, 0, 0, 0, 0, 0xFFFF)
            tree += b'\0'
        tree += b'\0'
    tree += b'\0'
    with open(path, 'wb') as f:
        f.write(struct.pack('<III', 0x55AA1234, 2, len(tree)) + b'\0' * 16 + tree)


def _bsp(models, materials, packed=()):
    entities = ''.join(f'{{ "model" "{m}" }}' for m in models).encode() + b'\0'
    texdata = b'\0'.join(m.encode() for m in materials) + b'\0'
    pak = io.BytesIO()
    with zipfile.ZipFile(pak, 'w') as z:
        for p in packed:
            z.writestr(p, b'x')
    pak = pak.getvalue()
    header = 8 + 16 * 64 + 4
    lumps = {0: entities, 40: pak, 43: texdata}
    body, table, offset = b'', [], header
    for i in range(64):
        data = lumps.get(i, b'')
        table.append(struct.pack('<iiii', offset if data else 0, len(data), 0, 0))
        body += data
        offset += len(data)
    return b'VBSP' + struct.pack('<i', 20) + b''.join(table) + struct.pack('<i', 1) + body


def test_gma_vpk_and_bsp_parsers(tmp_path):
    bsp = _bsp(['models/props/cs_office/chair.mdl', 'models/props_c17/oildrum001.mdl'], ['CONCRETE/WALL01', 'TOOLS/TOOLSNODRAW'],
               packed=['materials/custom/sign.vmt'])
    _gma(tmp_path / 'map.gma', [('maps/ttt_test.bsp', bsp), ('models/extra.mdl', b'm')])
    entries = gc.gma_entries(tmp_path / 'map.gma')
    assert [e[0] for e in entries] == ['maps/ttt_test.bsp', 'models/extra.mdl']
    assert gc.read_entry(tmp_path / 'map.gma', entries[0]) == bsp
    models, mats, packed = gc.bsp_refs(bsp)
    assert models == {'models/props/cs_office/chair.mdl', 'models/props_c17/oildrum001.mdl'}
    assert 'materials/concrete/wall01.vmt' in mats and 'materials/custom/sign.vmt' in packed
    _vpk(tmp_path / 'hl2_dir.vpk', ['models/props_c17/oildrum001.mdl', 'materials/concrete/wall01.vmt'])
    assert gc.vpk_files(tmp_path / 'hl2_dir.vpk') == {'models/props_c17/oildrum001.mdl', 'materials/concrete/wall01.vmt'}


def test_css_and_unmounted_causes(tmp_path, monkeypatch):
    bsp = _bsp(['models/props/cs_office/chair.mdl', 'models/custom/thing.mdl', 'models/gone/x.mdl'], ['CONCRETE/WALL01'])
    ws = tmp_path / 'ws'
    (ws / '111').mkdir(parents=True)
    (ws / '222').mkdir(parents=True)
    _gma(ws / '111' / 'map.gma', [('maps/ttt_test.bsp', bsp)])
    _gma(ws / '222' / 'other.gma', [('models/custom/thing.mdl', b'm')])     # on disk, not mounted
    _vpk(tmp_path / 'hl2_dir.vpk', ['materials/concrete/wall01.vmt'])
    monkeypatch.setattr(gc, 'mounted_archives', lambda pid: ([str(ws / '111' / 'map.gma')], [str(tmp_path / 'hl2_dir.vpk')]))
    r = gc.diagnose(1, tmp_path / 'gmod', ws, map_name='ttt_test')
    causes = {row['path']: row['cause'] for row in r['missing']}
    assert r['map'] == 'ttt_test' and r['missing_materials'] == 0
    assert causes == {'models/props/cs_office/chair.mdl': 'css_content', 'models/custom/thing.mdl': 'on_disk_not_mounted',
                      'models/gone/x.mdl': 'not_downloaded'}


def test_console_missing_and_workshop_failures():
    text = ('Model models/weapons/w_custom.mdl not found\nsome line about models/ok.mdl\n'
            "Couldn't load material materials/bad/thing.vmt\nModel models/weapons/w_custom.mdl not found\n")
    assert gd.missing_from_console(text) == {'models/weapons/w_custom.mdl': 2, 'materials/bad/thing.vmt': 1}
    log = ('[2026-10-29 15:00:00] [AppID 4000] Download item 1 requested by app\n'
           '[2026-10-29 15:00:01] [AppID 4000] Download item 1 result : No Connection\n'
           '[2026-10-29 15:00:02] [AppID 4000] Download item 2 requested by app\n'
           '[2026-10-29 15:00:09] [AppID 4000] Download item 2 result : OK\n')
    assert gd.failed_workshop_downloads(log, datetime(2026, 10, 29, 14)) == {'1': 'No Connection'}


def test_doctor_fixes_download_filter_and_reports_no_console(tmp_path):
    cfg = tmp_path / 'garrysmod' / 'cfg'
    cfg.mkdir(parents=True)
    (cfg / 'config.cfg').write_text('cl_downloadfilter "mapsonly"\n')
    (cfg / 'autoexec.cfg').write_text('mat_queue_mode 2\n')
    r = gd.check(None, gmod=tmp_path, workshop=tmp_path / 'ws', steam_logs=tmp_path / 'logs', fix=True)
    assert 'cl_downloadfilter "all"' in (cfg / 'autoexec.cfg').read_text()
    assert r['summary']['fixed'] == 1
    assert any('-condebug' in a['step'] for a in r['actions'])
    page = gd.render(r)
    assert '<table>' in page and 'http' not in page.split('<table>')[0]


def test_archive_size_never_selects_current_map(tmp_path, monkeypatch):
    monkeypatch.setattr(gc, 'mounted_archives', lambda pid: (_ for _ in ()).throw(AssertionError('no map identity')))
    assert gc.diagnose(1, tmp_path, tmp_path)['status'] == 'map_unconfirmed'
    assert gc.find_map([]) is None


def test_last_config_value_wins_and_fix_does_not_repeat(tmp_path):
    cfg = tmp_path/'garrysmod/cfg'
    cfg.mkdir(parents=True)
    (cfg/'config.cfg').write_text('cl_downloadfilter "mapsonly"')
    original = 'cl_downloadfilter "none"\ncl_downloadfilter "all" // user setting\n'
    (cfg/'autoexec.cfg').write_text(original)
    result = gd.check(gmod=tmp_path, workshop=tmp_path/'ws', steam_logs=tmp_path/'logs', fix=True)
    assert result['cl_downloadfilter'] == 'all'
    assert not result['fixed']
    assert (cfg/'autoexec.cfg').read_text() == original
