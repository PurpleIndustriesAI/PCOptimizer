"""Finds GMod Lua errors in console output and says where each one comes from, so the right fix is clear:

- local addon (garrysmod/addons/<name>)   -> you can disable or update that folder
- Workshop item (a .gma under workshop/content/4000) -> unsubscribe, update or report it on its Workshop page
- unresolved (anything else)              -> identify base game, legacy archive or server source first

Nothing here edits addons. The Workshop index reads only each .gma header and file table, never file contents.
"""
from __future__ import annotations

import json
import re
import struct
from pathlib import Path

ERROR_LINE = re.compile(
    r"(?:\[ERROR\]\s*|\[(?P<tag>[^\]\r\n]{1,80})\]\s*)?"
    r"(?P<file>(?:addons/[^/:\s]+/)?(?:lua|gamemodes)/[^:\r\n]+?\.lua):(?P<line>\d+):\s*(?P<msg>[^\r\n]+)")

# Order matters: runtime messages such as "bad argument (string expected, got nil)" also contain "expected".
KINDS = (
    ('bad_argument', re.compile(r"bad argument", re.I)),
    ('nil_access', re.compile(r"attempt to (index|call|perform arithmetic on|compare|concatenate)", re.I)),
    ('deprecated', re.compile(r"deprecat", re.I)),
    ('stack_overflow', re.compile(r"stack overflow", re.I)),
    ('syntax', re.compile(r"expected|unexpected symbol|unfinished|malformed number|near '|near \"", re.I)),
)

ADVICE = {
    'local_addon': 'This addon is installed on your PC. Update it, or disable it by moving its folder out of garrysmod/addons.',
    'workshop': 'This comes from a Workshop item on your PC. Update or unsubscribe it, or report the error on its Workshop page.',
    'unresolved': 'The script was not attributed by the local addon index. It may come from the base game, a legacy archive or the server. Do not disable addons or blame the server without identifying the source.',
}


def classify(message):
    for kind, pattern in KINDS:
        if pattern.search(message):
            return kind
    return 'runtime'


def parse(text):
    """Unique errors (by file, line and message) in order of first appearance, with a count."""
    seen = {}
    for m in ERROR_LINE.finditer(text):
        key = (m['file'], int(m['line']), m['msg'].strip())
        if key in seen:
            seen[key]['count'] += 1
            continue
        seen[key] = {'file': m['file'], 'line': int(m['line']), 'message': m['msg'].strip(), 'tag': m['tag'],
                     'kind': classify(m['msg']), 'count': 1}
    return list(seen.values())


def _cstr(f):
    out = bytearray()
    while (b := f.read(1)) and b != b'\0':
        out += b
        if len(out) > 4096:
            raise ValueError('corrupt string')
    return out.decode('utf-8', 'replace')


def gma_files(path):
    """Paths listed in a .gma file table (header only)."""
    with open(path, 'rb') as f:
        if f.read(4) != b'GMAD':
            raise ValueError('not a GMA')
        version = f.read(1)[0]
        f.read(16)
        if version > 1:
            while _cstr(f):
                pass
        name = _cstr(f); _cstr(f); _cstr(f); f.read(4)
        files = []
        while True:
            (num,) = struct.unpack('<I', f.read(4))
            if num == 0:
                break
            files.append(_cstr(f).replace('\\', '/').lower())
            f.read(12)
        return name, files


def build_workshop_index(workshop_dir, cache_file=None):
    """{lua path: [(workshop id, title)]}, cached by file size and mtime so later runs are fast."""
    workshop_dir = Path(workshop_dir)
    cache = {}
    if cache_file and Path(cache_file).exists():
        try:
            cache = json.loads(Path(cache_file).read_text(encoding='utf-8'))
        except ValueError:
            cache = {}
    fresh = {}
    for gma in workshop_dir.glob('*/*.gma'):
        st = gma.stat()
        key = str(gma)
        entry = cache.get(key)
        if not entry or entry['size'] != st.st_size or entry['mtime'] != st.st_mtime:
            try:
                title, files = gma_files(gma)
            except (OSError, ValueError, struct.error):
                continue
            entry = {'size': st.st_size, 'mtime': st.st_mtime, 'id': gma.parent.name, 'title': title,
                     'lua': [p for p in files if p.endswith('.lua')]}
        fresh[key] = entry
    if cache_file:
        Path(cache_file).write_text(json.dumps(fresh), encoding='utf-8')
    index = {}
    for entry in fresh.values():
        for p in entry['lua']:
            index.setdefault(p, []).append((entry['id'], entry['title']))
    return index


def locate(error, garrysmod_dir, workshop_index):
    """Adds source, owner and advice to one parsed error."""
    path = error['file'].replace('\\', '/').lower()
    garrysmod_dir = Path(garrysmod_dir)
    if path.startswith('addons/'):
        folder = path.split('/')[1]
        if (garrysmod_dir / 'addons' / folder).exists():
            return {**error, 'source': 'local_addon', 'owner': folder, 'advice': ADVICE['local_addon']}
        path = path.split('/', 2)[2]
    hits = workshop_index.get(path, [])
    if hits:
        wid, title = hits[0]
        return {**error, 'source': 'workshop', 'owner': f'{title} ({wid})', 'workshop_url': f'https://steamcommunity.com/sharedfiles/filedetails/?id={wid}',
                'advice': ADVICE['workshop']}
    for addon in (garrysmod_dir / 'addons').glob('*'):
        if (addon / path).exists():
            return {**error, 'source': 'local_addon', 'owner': addon.name, 'advice': ADVICE['local_addon']}
    return {**error, 'source': 'unresolved', 'owner': 'not established', 'advice': ADVICE['unresolved']}


def report(console_text, garrysmod_dir, workshop_dir, cache_file=None):
    index = build_workshop_index(workshop_dir, cache_file)
    return [locate(e, garrysmod_dir, index) for e in parse(console_text)]
