"""The voice chat auto grant patch: idempotent, reversible, and limited to voicerecord."""
import pytest

from pc_optimizer import gmod_voice_permission as vp

ORIGINAL = '''function RequestPermission( perm )

	OpenConfirmationDialog( perm, "permission" )

end
'''


def lua_root(tmp_path, text=ORIGINAL):
    menu = tmp_path / 'garrysmod' / 'lua' / 'menu'
    menu.mkdir(parents=True)
    (menu / 'openurl.lua').write_text('-- head\n' + text, encoding='utf-8')
    return tmp_path


def test_apply_inserts_one_guarded_line_and_backs_up(tmp_path):
    root = lua_root(tmp_path)
    assert vp.apply(root)['status'] == 'applied'
    text = vp.target(root).read_text(encoding='utf-8')
    assert text.count(vp.MARKER) == 1
    assert 'if ( perm == "voicerecord" ) then permissions.Grant( perm, false ) return end' in text
    assert 'OpenConfirmationDialog( perm, "permission" )' in text      # other permissions still ask
    assert vp.backup(root).read_text(encoding='utf-8') == '-- head\n' + ORIGINAL


def test_apply_twice_changes_nothing(tmp_path):
    root = lua_root(tmp_path)
    vp.apply(root)
    first = vp.target(root).read_text(encoding='utf-8')
    assert vp.apply(root)['status'] == 'already_applied'
    assert vp.target(root).read_text(encoding='utf-8') == first


def test_revert_restores_the_original_exactly(tmp_path):
    root = lua_root(tmp_path)
    vp.apply(root)
    assert vp.revert(root)['status'] == 'reverted'
    assert vp.target(root).read_text(encoding='utf-8') == '-- head\n' + ORIGINAL
    assert vp.status(root) == 'not_applied'


def test_unknown_menu_code_is_left_alone(tmp_path):
    root = lua_root(tmp_path, 'function RequestPermission( p ) Something() end\n')
    assert vp.apply(root)['status'] == 'unrecognised_menu_code'
    assert vp.MARKER not in vp.target(root).read_text(encoding='utf-8')


def test_game_update_is_detected_and_reapplied(tmp_path):
    root = lua_root(tmp_path)
    vp.apply(root)
    vp.target(root).write_text('-- head\n' + ORIGINAL, encoding='utf-8')   # Steam replaced the file
    assert vp.status(root) == 'not_applied'
    assert vp.apply(root)['status'] == 'applied'


def test_crlf_files_keep_their_line_endings(tmp_path):
    root = lua_root(tmp_path)
    vp.target(root).write_bytes(('-- head\n' + ORIGINAL).replace('\n', '\r\n').encode())
    vp.apply(root)
    data = vp.target(root).read_bytes()
    assert b'\r\n' in data and b'\n' not in data.replace(b'\r\n', b'')
