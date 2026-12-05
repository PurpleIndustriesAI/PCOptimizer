"""GMod multicore block in autoexec.cfg: idempotent, reversible, keeps the user's own lines."""
from pc_optimizer import gmod_multicore as mc

USER = 'mat_queue_mode 2\n\n// HANG DIAGNOSTICS BEGIN\ncon_timestamp 1\n// HANG DIAGNOSTICS END\nmat_setvideomode 1920 1080 1\n'


def cfg(tmp_path, text=USER):
    path = tmp_path / 'garrysmod' / 'cfg' / 'autoexec.cfg'
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding='utf-8')
    return tmp_path, path


def test_apply_adds_every_multicore_setting_once(tmp_path):
    root, path = cfg(tmp_path)
    assert mc.apply(root)['status'] == 'applied'
    text = path.read_text(encoding='utf-8')
    for name, value in mc.SETTINGS:
        assert f'{name} {value}' in text
    assert text.count(mc.BEGIN) == 1 and 'con_timestamp 1' in text and 'mat_setvideomode 1920 1080 1' in text
    assert mc.apply(root)['status'] == 'already_applied'


def test_revert_restores_the_user_file_exactly(tmp_path):
    root, path = cfg(tmp_path)
    mc.apply(root)
    assert mc.revert(root)['status'] == 'reverted'
    assert path.read_text(encoding='utf-8') == USER


def test_missing_autoexec_is_created(tmp_path):
    (tmp_path / 'garrysmod' / 'cfg').mkdir(parents=True)
    assert mc.apply(tmp_path)['status'] == 'applied'
    assert mc.status(tmp_path) == 'applied'


def test_master_switch_comes_first():
    assert mc.SETTINGS[0] == ('gmod_mcore_test', '1')
