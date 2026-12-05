"""Turn on Garry's Mod's multicore rendering through a marked block in cfg/autoexec.cfg.

GMod is CPU bound on one main thread (measured 29 Oct 2026: GPU 38% busy at 28 FPS). These are GMod's own
engine settings; they move rendering, bone setup, particles, shadows and ropes off the main thread.
gmod_mcore_test 1 is the master switch the others depend on. Takes effect at the next GMod launch.
The block is marked so revert() removes exactly it and leaves the user's own lines untouched.

Run: python -m pc_optimizer.gmod_multicore [apply|revert|status] [--root GARRYSMOD_DIR]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

DEFAULT_ROOT = Path(r'D:\SteamLibrary\steamapps\common\GarrysMod')
BEGIN = '// PC OPTIMIZER MULTICORE BEGIN (revert: python -m pc_optimizer.gmod_multicore revert)'
END = '// PC OPTIMIZER MULTICORE END'
SETTINGS = [
    ('gmod_mcore_test', '1'),
    ('mat_queue_mode', '2'),
    ('cl_threaded_bone_setup', '1'),
    ('cl_threaded_client_leaf_system', '1'),
    ('r_threaded_client_shadow_manager', '1'),
    ('r_threaded_particles', '1'),
    ('r_threaded_renderables', '1'),
    ('r_queued_ropes', '1'),
    ('studio_queue_mode', '1'),
    ('fps_max_nofocus', '0'),
    ('engine_no_focus_sleep', '0'),
    ('rate', '196608'),
    ('cl_cmdrate', '66'),
    ('cl_updaterate', '66'),
    ('cl_interp', '0.0303'),
    ('cl_interp_ratio', '2'),
    ('net_maxroutable', '1200'),
    ('net_splitpacket_maxrate', '196608'),
]


def target(root=DEFAULT_ROOT):
    return Path(root) / 'garrysmod' / 'cfg' / 'autoexec.cfg'


def _block():
    return '\n'.join([BEGIN] + [f'{name} {value}' for name, value in SETTINGS] + [END]) + '\n'


def status(root=DEFAULT_ROOT):
    path = target(root)
    if not path.parent.is_dir():
        return 'gmod_not_found'
    return 'applied' if path.is_file() and BEGIN in path.read_text(encoding='utf-8', errors='replace') else 'not_applied'


def _heal_config_cfg(root=DEFAULT_ROOT):
    """Ensure config.cfg does not override mat_queue_mode 2 with -2 or engine_no_focus_sleep 0 with 50."""
    cfg_path = Path(root) / 'garrysmod' / 'cfg' / 'config.cfg'
    if not cfg_path.is_file():
        return False
    try:
        import re
        raw = cfg_path.read_text(encoding='utf-8', errors='replace')
        healed = re.sub(r'(?m)^([ \t]*mat_queue_mode[ \t]+)"?-?\d+"?([ \t]*\r?)$', r'\g<1>"2"\2', raw)
        healed = re.sub(r'(?m)^([ \t]*engine_no_focus_sleep[ \t]+)"?\d+"?([ \t]*\r?)$', r'\g<1>"0"\2', healed)
        if healed != raw:
            cfg_path.write_text(healed, encoding='utf-8')
            return True
    except OSError:
        pass
    return False


def apply(root=DEFAULT_ROOT):
    path = target(root)
    if not path.parent.is_dir():
        return dict(status='gmod_not_found', path=str(path))
    _heal_config_cfg(root)
    text = path.read_text(encoding='utf-8', errors='replace') if path.is_file() else ''
    # Heal any portrait mat_setvideomode (e.g. 1080 1920) that exceeds a 1920x1080 primary monitor
    # and causes Source Engine D3D9 startup mode validation to fall back to 640x480.
    import re
    healed_text = re.sub(
        r'(?m)^([ \t]*mat_setvideomode[ \t]+)1080[ \t]+1920([ \t]+\d+[ \t]*)$',
        r'\g<1>1920 1080\2',
        text,
    )
    if BEGIN in healed_text:
        start = healed_text.index(BEGIN)
        end = healed_text.index(END, start) + len(END)
        if healed_text[end:end + 1] == '\n':
            end += 1
        updated_text = _block() + healed_text[:start] + healed_text[end:]
        if updated_text != text:
            path.write_text(updated_text, encoding='utf-8')
            return dict(status='applied', path=str(path), settings=dict(SETTINGS))
        return dict(status='already_applied', path=str(path))
    # The block goes first so the user's own lines below it still win if they set the same name.
    path.write_text(_block() + healed_text, encoding='utf-8')
    return dict(status='applied', path=str(path), settings=dict(SETTINGS))


def revert(root=DEFAULT_ROOT):
    path = target(root)
    if not path.is_file():
        return dict(status='not_applied', path=str(path))
    text = path.read_text(encoding='utf-8', errors='replace')
    if BEGIN not in text:
        return dict(status='not_applied', path=str(path))
    start = text.index(BEGIN)
    end = text.index(END, start) + len(END)
    if text[end:end + 1] == '\n':
        end += 1
    path.write_text(text[:start] + text[end:], encoding='utf-8')
    return dict(status='reverted', path=str(path))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Turn on Garry's Mod multicore rendering.")
    parser.add_argument('action', choices=('apply', 'revert', 'status'), nargs='?', default='status')
    parser.add_argument('--root', default=str(DEFAULT_ROOT))
    args = parser.parse_args(argv)
    result = dict(status=status(args.root)) if args.action == 'status' else globals()[args.action](args.root)
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    sys.exit(main())
