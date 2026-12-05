"""Always grant GMod's "Voice Chat" (voicerecord) permission instead of asking on every new server.

GMod stores "Don't ask again" per server address (settings/permissions.bin), so each new server or port
asks again. The engine calls the menu function RequestPermission(perm) in lua/menu/openurl.lua; this
inserts one marked line there that grants only "voicerecord" permanently. Every other permission still
shows its dialog. Note the trade off: voicerecord lets a server turn the microphone on or off.

A Steam update or file verify restores the original file; status() detects that and apply() puts the
line back. revert() restores the exact original from the backup.

Run: python -m pc_optimizer.gmod_voice_permission [apply|revert|status] [--root GARRYSMOD_DIR]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

DEFAULT_ROOT = Path(r'D:\SteamLibrary\steamapps\common\GarrysMod')
MARKER = '-- PC Optimizer: always allow Voice Chat (owner request; revert with gmod_voice_permission revert)'
ANCHOR = 'function RequestPermission( perm )\n'
LINE = '\tif ( perm == "voicerecord" ) then permissions.Grant( perm, false ) return end ' + MARKER + '\n'


def target(root=DEFAULT_ROOT):
    return Path(root) / 'garrysmod' / 'lua' / 'menu' / 'openurl.lua'


def backup(root=DEFAULT_ROOT):
    return target(root).with_suffix('.lua.pcoptimizer-backup')


def _read(path):
    raw = path.read_bytes()
    crlf = b'\r\n' in raw
    return raw.decode('utf-8').replace('\r\n', '\n'), crlf


def _write(path, text, crlf):
    path.write_bytes((text.replace('\n', '\r\n') if crlf else text).encode('utf-8'))


def status(root=DEFAULT_ROOT):
    path = target(root)
    if not path.is_file():
        return 'gmod_not_found'
    return 'applied' if MARKER in _read(path)[0] else 'not_applied'


def apply(root=DEFAULT_ROOT):
    path = target(root)
    if not path.is_file():
        return dict(status='gmod_not_found', path=str(path))
    text, crlf = _read(path)
    if MARKER in text:
        return dict(status='already_applied', path=str(path))
    if text.count(ANCHOR) != 1:
        return dict(status='unrecognised_menu_code', path=str(path))   # never patch code we do not recognise
    backup(root).write_bytes(path.read_bytes())                       # refreshed after each game update
    _write(path, text.replace(ANCHOR, ANCHOR + LINE), crlf)
    return dict(status='applied', path=str(path), backup=str(backup(root)))


def revert(root=DEFAULT_ROOT):
    path = target(root)
    if not path.is_file():
        return dict(status='gmod_not_found', path=str(path))
    text, crlf = _read(path)
    if MARKER not in text:
        return dict(status='not_applied', path=str(path))
    _write(path, text.replace(LINE, ''), crlf)
    return dict(status='reverted', path=str(path))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Always allow GMod voice chat permission.')
    parser.add_argument('action', choices=('apply', 'revert', 'status'), nargs='?', default='status')
    parser.add_argument('--root', default=str(DEFAULT_ROOT))
    args = parser.parse_args(argv)
    result = dict(status=status(args.root)) if args.action == 'status' else globals()[args.action](args.root)
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    sys.exit(main())
