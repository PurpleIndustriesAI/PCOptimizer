"""Finds why a GMod map shows ERROR models or missing (purple and black) textures, from the files themselves.

It reads the .gma and .vpk files the running game has open and checks an explicitly identified map
inside them, lists every model and material the map references (entities, static props, texture table), and checks
each against what is mounted: base game packs (garrysmod, HL2, the CS:S subset GMod ships), Workshop archives,
loose files, the download folder, and the map's own packed files. Each missing item gets a cause and a next step:

- on_disk_not_mounted : the file exists in a Workshop archive on this PC that the server didn't ask GMod to mount
- css_content         : a path naming hint for Counter-Strike: Source, not a confirmed dependency
- not_downloaded      : no matching path in the inspected archives and loose content locations

Read only: nothing is modified. File formats: GMA (Garry's Mod addon), VPK v1/v2 directory, BSP v19 to 21.
"""
from __future__ import annotations

import io
import re
import struct
import zipfile
from pathlib import Path

CSS_HINT = re.compile(r"^(models|materials)/(props/cs_|props_cs|cs_|de_|player/(ct|t)_|weapons/(w|v)_(rif|smg|pist|snip|mach|shot|eq|knife|c4)|"
                      r"props/de_|props_de|ct_|t_|props_militia|props/cs_militia|props_office|props/cs_office|props_assault|props/cs_assault|"
                      r"props_italy|props/de_inferno|props/de_nuke|props/de_train|props/de_tides|props/de_dust|props_fortifications)", re.I)


def norm(p):
    return p.replace('\\', '/').lower().strip('/')


def _cstr(f):
    out = bytearray()
    while (b := f.read(1)) and b != b'\0':
        out += b
    return out.decode('utf-8', 'replace')


def gma_entries(path):
    """[(name, size, absolute offset)] for a .gma file."""
    with open(path, 'rb') as f:
        if f.read(4) != b'GMAD':
            raise ValueError('not a GMA')
        version = f.read(1)[0]
        f.read(16)
        if version > 1:
            while _cstr(f):
                pass
        _cstr(f); _cstr(f); _cstr(f); f.read(4)
        rows = []
        while True:
            (num,) = struct.unpack('<I', f.read(4))
            if num == 0:
                break
            name = norm(_cstr(f))
            size, _crc = struct.unpack('<qI', f.read(12))
            rows.append([name, size, 0])
        offset = f.tell()
    for row in rows:
        row[2] = offset
        offset += row[1]
    return [tuple(r) for r in rows]


def vpk_files(dir_vpk):
    """Every path in a VPK directory file (v1 or v2)."""
    out = set()
    with open(dir_vpk, 'rb') as f:
        sig, version, tree = struct.unpack('<III', f.read(12))
        if sig != 0x55AA1234:
            raise ValueError('not a VPK')
        if version == 2:
            f.read(16)
        while True:
            ext = _cstr(f)
            if not ext:
                break
            while True:
                folder = _cstr(f)
                if not folder:
                    break
                while True:
                    name = _cstr(f)
                    if not name:
                        break
                    _crc, preload = struct.unpack('<IH', f.read(6))
                    f.read(12)          # archive index, offset, length, terminator
                    f.read(preload)
                    base = '' if folder == ' ' else folder + '/'
                    out.add(norm(f'{base}{name}.{ext}'))
    return out


def bsp_refs(data):
    """(models, materials, packed files) referenced by a BSP's entities, static props, texture table and pak lump."""
    if data[:4] != b'VBSP':
        raise ValueError('not a BSP')
    lumps = [struct.unpack_from('<iiii', data, 8 + 16 * i) for i in range(64)]
    def lump(i):
        ofs, length = lumps[i][0], lumps[i][1]
        return data[ofs:ofs + length]
    models = {norm(m.decode('latin-1')) for m in re.findall(rb'models/[\w/\-\.\s]+?\.mdl', lump(0) + lump(35), re.I)}
    materials = set()
    for name in lump(43).split(b'\0'):
        if name.strip():
            materials.add(norm('materials/' + name.decode('latin-1')) + '.vmt')
    packed = set()
    pak = lump(40)
    if pak[:2] == b'PK':
        try:
            packed = {norm(n) for n in zipfile.ZipFile(io.BytesIO(pak)).namelist()}
        except zipfile.BadZipFile:
            pass
    return models, materials, packed


def mounted_archives(pid):
    """The .gma and .vpk files the running game has open: what is mounted for the current server."""
    import psutil
    gmas, vpks = [], []
    for f in psutil.Process(pid).open_files():
        p = f.path.lower()
        if p.endswith('.gma'):
            gmas.append(f.path)
        elif re.search(r'_\d{3}\.vpk$', p):
            vpks.append(re.sub(r'_\d{3}\.vpk$', '_dir.vpk', f.path, flags=re.I))
    return sorted(set(gmas)), sorted(set(vpks))


def find_map(gmas, name=None):
    """Find an explicitly identified map. Mounted archives do not prove the active map."""
    if not name:
        return None
    best = None
    for g in gmas:
        try:
            for entry in gma_entries(g):
                if entry[0].startswith('maps/') and entry[0].endswith('.bsp'):
                    if name and Path(entry[0]).stem != name.lower():
                        continue
                    if not best or entry[1] > best[1][1]:
                        best = (g, entry)
        except (OSError, ValueError, struct.error):
            continue
    return best


def read_entry(gma, entry):
    with open(gma, 'rb') as f:
        f.seek(entry[2])
        return f.read(entry[1])


def available(gmod_root, gmas, vpks):
    gmod_root = Path(gmod_root)
    have = set()
    for v in vpks:
        try:
            have |= vpk_files(v)
        except (OSError, ValueError, struct.error):
            continue
    for g in gmas:
        try:
            have |= {e[0] for e in gma_entries(g)}
        except (OSError, ValueError, struct.error):
            continue
    for sub in ('garrysmod', 'garrysmod/download'):
        root = gmod_root / sub
        for kind in ('models', 'materials'):
            base = root / kind
            if base.exists():
                have |= {norm(str(p.relative_to(root))) for p in base.rglob('*') if p.is_file()}
    return have


def unmounted_index(workshop_dir, mounted):
    """{path: workshop id} for archives on this PC that are NOT mounted right now."""
    idx = {}
    mounted = {norm(m) for m in mounted}
    for g in Path(workshop_dir).glob('*/*.gma'):
        if norm(str(g)) in mounted:
            continue
        try:
            for e in gma_entries(g):
                idx.setdefault(e[0], g.parent.name)
        except (OSError, ValueError, struct.error):
            continue
    return idx


def diagnose(pid, gmod_root, workshop_dir, map_name=None, scan_unmounted=True):
    if not map_name:
        return {'status': 'map_unconfirmed', 'message': 'The current map has not been identified. Supply its name from the game console status command. Mounted archives alone cannot identify the current map.'}
    gmas, vpks = mounted_archives(pid)
    found = find_map(gmas, map_name)
    if not found:
        return {'status': 'no_map', 'message': 'No mounted map archive found. Is the game on a server or map?'}
    gma, entry = found
    models, materials, packed = bsp_refs(read_entry(gma, entry))
    have = available(gmod_root, gmas, vpks) | packed
    missing_models = sorted(m for m in models if m not in have)
    # A material can be a .vmt next to a same-named texture; only the .vmt is checked.
    missing_mats = sorted(m for m in materials if m not in have and not m.startswith(('materials/tools/', 'materials/maps/')))
    other = unmounted_index(workshop_dir, gmas) if scan_unmounted and (missing_models or missing_mats) else {}
    rows = []
    for path in missing_models + missing_mats:
        if path in other:
            cause, step = 'on_disk_not_mounted', f'Workshop item {other[path]} contains this path but was not observed among the open archives. Check its mount and dependency requirements. Open file handles do not prove the complete engine mount state.'
        elif CSS_HINT.search(path):
            cause, step = 'css_content', 'This path resembles Counter-Strike: Source content. That is a naming hint, not proof of a required purchase. Check the map author requirements and existing content mounts.'
        else:
            cause, step = 'not_downloaded', 'This path was not found in the inspected content. Check Steam download results, local addon folders and the server content requirements before attributing the failure.'
        rows.append({'path': path, 'cause': cause, 'next_step': step})
    by_cause = {}
    for r in rows:
        by_cause[r['cause']] = by_cause.get(r['cause'], 0) + 1
    return {'status': 'ok', 'scope': 'Map file references only. Texture dependencies inside materials, dynamically spawned addon models, archive integrity and actual rendering are separate checks. Zero missing paths does not prove the game is repaired.', 'map': Path(entry[0]).stem, 'map_archive': gma, 'mounted_gma_count': len(gmas),
            'mounted_vpk_count': len(vpks), 'models_referenced': len(models), 'materials_referenced': len(materials),
            'missing_models': len(missing_models), 'missing_materials': len(missing_mats), 'by_cause': by_cause, 'missing': rows}
