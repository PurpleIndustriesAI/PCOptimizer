"""lua_errors: parsing, classification and source attribution, with a synthetic .gma and addon tree."""
import struct

from pc_optimizer import lua_errors

CONSOLE = """
[bazinga] lua/autorun/client/weapon_finder.lua:12: '[' expected (to close '[' at line 3) near 'Shows disabled weapons'
[ERROR] lua/includes/modules/concommand.lua:35: bad argument #3 to 'Add' (string expected, got nil)
  1. Add - lua/includes/modules/concommand.lua:35
[ERROR] lua/includes/modules/concommand.lua:35: bad argument #3 to 'Add' (string expected, got nil)
[ERROR] addons/mylocal/lua/autorun/thing.lua:7: attempt to index a nil value (global 'LocalPlayer')
[TTT2] gamemodes/terrortown/gamemode/shared/sh_util.lua:90: AccessorFunc is deprecated, use AccessorFuncNW
"""


def _gma(path, title, files):
    with open(path, 'wb') as f:
        f.write(b'GMAD' + bytes([3]) + b'\0' * 16 + b'\0')
        for s in (title, 'desc', 'author'):
            f.write(s.encode() + b'\0')
        f.write(struct.pack('<i', 1))
        for i, name in enumerate(files, 1):
            f.write(struct.pack('<I', i) + name.encode() + b'\0' + struct.pack('<qI', 10, 0))
        f.write(struct.pack('<I', 0))


def test_parse_dedupes_counts_and_classifies():
    errors = lua_errors.parse(CONSOLE)
    by_file = {e['file']: e for e in errors}
    assert by_file['lua/autorun/client/weapon_finder.lua']['kind'] == 'syntax'
    assert by_file['lua/autorun/client/weapon_finder.lua']['tag'] == 'bazinga'
    assert by_file['lua/includes/modules/concommand.lua']['kind'] == 'bad_argument'
    assert by_file['lua/includes/modules/concommand.lua']['count'] == 2
    assert by_file['addons/mylocal/lua/autorun/thing.lua']['kind'] == 'nil_access'
    assert by_file['gamemodes/terrortown/gamemode/shared/sh_util.lua']['kind'] == 'deprecated'


def test_sources_local_workshop_and_server(tmp_path):
    gmod = tmp_path / 'garrysmod'
    (gmod / 'addons' / 'mylocal' / 'lua' / 'autorun').mkdir(parents=True)
    ws = tmp_path / 'workshop' / '4000'
    (ws / '123456').mkdir(parents=True)
    _gma(ws / '123456' / 'addon.gma', 'Bazinga Pack', ['lua/autorun/client/weapon_finder.lua', 'materials/x.vmt'])
    rows = {r['file']: r for r in lua_errors.report(CONSOLE, gmod, ws, tmp_path / 'index.json')}
    assert rows['addons/mylocal/lua/autorun/thing.lua']['source'] == 'local_addon'
    w = rows['lua/autorun/client/weapon_finder.lua']
    assert w['source'] == 'workshop' and w['owner'] == 'Bazinga Pack (123456)'
    assert w['workshop_url'].endswith('id=123456')
    assert rows['lua/includes/modules/concommand.lua']['source'] == 'unresolved'
    assert (tmp_path / 'index.json').exists()   # cached for the next run


def test_gma_reader_rejects_other_files(tmp_path):
    bad = tmp_path / 'x.gma'
    bad.write_bytes(b'NOPE')
    try:
        lua_errors.gma_files(bad)
    except ValueError:
        return
    raise AssertionError('expected ValueError')
