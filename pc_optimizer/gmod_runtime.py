"""Bounded, read-only GMod runtime evidence. Never stores chat or console lines."""
from collections import Counter
from datetime import datetime
from pathlib import Path
import struct

import psutil
from .network_audit import server_rejections


def image_architecture(path):
    """Read the PE image header, without loading or executing the image."""
    try:
        with Path(path).open('rb') as stream:
            if stream.read(2) != b'MZ':
                return None
            stream.seek(60)
            offset = struct.unpack('<I', stream.read(4))[0]
            if offset > 1024*1024:
                return None
            stream.seek(offset)
            header = stream.read(24)
            if len(header) != 24 or header[:4] != b'PE\0\0':
                return None
            machine = struct.unpack_from('<H', header, 4)[0]
            return {0x14c:32, 0x8664:64, 0xaa64:64}.get(machine)
    except (OSError, ValueError, struct.error):
        return None


def error_counts(text):
    counts = Counter()
    for line in text.lower().splitlines():
        # Match engine-style prefixes, not arbitrary player chat containing "error".
        if line.startswith(('[error]', '[lua error]', 'lua error:', '[lua]')):
            counts['lua_error'] += 1
        if line.startswith('failed to load sound '):
            counts['missing_sound'] += 1
        if line.startswith('cmaterial::precachevars: error loading vmt'):
            counts['missing_material'] += 1
        if line.startswith('attempted to create unknown particle system type '):
            counts['unknown_particle'] += 1
        if line.startswith(('keyvalues error:', 'error! variable ', 'error! flag ')):
            counts['material_definition'] += 1
        if line.startswith(('error creating entity', "error: trying to derive entity")):
            counts['entity_dependency'] += 1
    return dict(counts)


def recommendations(bits, virtual_mb, counts):
    result = []
    if bits == 32:
        result.append('The running image is 32-bit. After leaving the current session, launch Garry\'s Mod (64-bit) through Steam. A Steam preference does not convert an already-running process.')
        if virtual_mb is not None and virtual_mb >= 3072:
            result.append('32-bit virtual address use is above 3 GiB: address-space pressure is a stability risk. This is not proof of the recorded hang\'s cause; free physical RAM does not remove the address limit.')
    if counts.get('lua_error') or counts.get('entity_dependency'):
        result.append('Lua/entity errors need addon/dependency investigation. A valid CRC cannot repair code supplied by a server. Compare a clean local map before removing any addons.')
    if any(counts.get(k) for k in ('missing_sound','missing_material','unknown_particle','material_definition')):
        result.append('Content warnings are present. Check required game mounts and server Workshop requirements; classify archive corruption separately. Do not repeatedly delete caches or hide the errors.')
    result.append('For a hang or stutter, use Lite and mark the incident. Compare the same scene, focus state and settings. The current snapshot alone cannot establish a performance improvement.')
    return result


def audit(game_root):
    root = Path(game_root).resolve()
    candidates = []
    for proc in psutil.process_iter(['pid','name']):
        try:
            info = proc.info
            if (info.get('name') or '').lower() not in ('gmod.exe','gmod_win64.exe','hl2.exe'):
                continue
            executable = Path(proc.exe()).resolve()
            if not executable.is_relative_to(root) or any(a.startswith('--type=') for a in proc.cmdline()):
                continue
            memory = proc.memory_info()
            if memory:
                candidates.append((memory.rss,proc,executable,memory))
        except (OSError, psutil.Error):
            continue
    current = max(candidates, key=lambda row:row[0], default=None)
    bits = image_architecture(current[2]) if current else None
    virtual_mb = round(current[3].vms/2**20) if current else None
    console = root/'garrysmod/console.log'
    counts, rejections, scope = {}, [], 'Console log unavailable'
    try:
        with console.open('rb') as stream:
            stream.seek(0,2); size=stream.tell(); stream.seek(max(0,size-1024**2))
            text=stream.read(1024**2).decode('utf-8',errors='replace')
        counts = error_counts(text)
        rejections = server_rejections(text)
        scope = 'Last 1 MiB of console.log; lines may span multiple servers and lack timestamps. Counts cannot be assigned to a historical screenshot.'
    except OSError:
        pass
    return dict(timestamp=datetime.now().astimezone().isoformat(),
                game_pid=current[1].pid if current else None, image_bits=bits,
                virtual_mb=virtual_mb, error_counts=counts, console_scope=scope, server_rejections=rejections,
                next_steps=recommendations(bits,virtual_mb,counts),
                cause_status='Not established from this snapshot',
                x64_installed=any(image_architecture(path) == 64 for path in
                                  (root/'gmod_win64.exe', root/'bin/win64/gmod.exe')))


def format_report(report):
    counts=', '.join(f'{k}: {v}' for k,v in report['error_counts'].items()) or 'No matching error signatures in the inspected tail'
    return (f"GMod PID {report['game_pid'] or 'N/A'} | Image {report['image_bits'] or 'unknown'}-bit | Virtual memory {report['virtual_mb'] if report['virtual_mb'] is not None else 'N/A'} MiB\n"
            +counts+'\n'+report['console_scope']+'\n'+'\n'.join(report['server_rejections']+report['next_steps']))
