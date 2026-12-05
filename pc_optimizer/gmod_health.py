"""Conservative Workshop health checks and native GMod download repair queue.

Downloaded archives are validated without executing their contents. Legacy LZMA
packages are supported. Server Lua bugs and missing dependencies are not treated
as corrupt downloads. Quarantined files are retained for restoration.
"""
from dataclasses import asdict, dataclass
from datetime import datetime
import json
import lzma
from pathlib import Path
import struct
import time
import zlib
import psutil
from . import steam_library
from .archive_guard import GuardedReader


@dataclass
class AddonHealth:
    workshop_id: str
    path: str
    status: str
    detail: str
    title: str = ''


def _read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError('Truncated archive')
    return data


def _string(stream, limit=1024*1024):
    value = bytearray()
    for _ in range(limit):
        byte = _read(stream, 1)
        if byte == b'\0':
            return value.decode('utf-8', errors='replace')
        value.extend(byte)
    raise ValueError('Unterminated archive string')


def inspect_archive(path, deep=False, guard=None):
    if guard: guard.check()
    path = Path(path)
    legacy = path.name.endswith('_legacy.bin')
    opener = lzma.open if legacy else open
    with opener(path, 'rb') as stream:
        if guard: stream = GuardedReader(stream, guard)
        if _read(stream, 4) != b'GMAD':
            raise ValueError('Missing GMAD header')
        version = _read(stream, 1)[0]
        if version not in (1, 2, 3):
            raise ValueError('Unsupported GMA version')
        _read(stream, 16)
        if version > 1:
            for _ in range(100):
                if not _string(stream):
                    break
            else:
                raise ValueError('Too many required-content entries')
        title = _string(stream); _string(stream); _string(stream); _read(stream, 4)
        entries = []
        for _ in range(200000):
            number = struct.unpack('<I', _read(stream, 4))[0]
            if number == 0:
                break
            name = _string(stream, 8192)
            size, crc = struct.unpack('<QI', _read(stream, 12))
            if size > 16 * 1024**3:
                raise ValueError('Entry exceeds validation limit')
            entries.append((name, size, crc))
        else:
            raise ValueError('Too many archive entries')
        payload_size = sum(x[1] for x in entries)
        if not legacy and stream.tell() + payload_size > path.stat().st_size:
            raise ValueError('Archive payload is truncated')
        missing_crcs = 0
        if deep:
            for name, size, expected in entries:
                remaining, crc = size, 0
                while remaining:
                    chunk = _read(stream, min(1024*1024, remaining))
                    crc = zlib.crc32(chunk, crc); remaining -= len(chunk)
                if expected == 0:
                    missing_crcs += 1
                elif crc & 0xffffffff != expected:
                    raise ValueError('CRC mismatch: '+name)
            # Some third-party publishers omit the optional archive CRC footer.
            # Individual entry CRCs above still verify the complete payload.
            trailer = stream.read(5)
            if len(trailer) not in (0, 4):
                raise ValueError('Unexpected trailing archive data')
    return title, f'{len(entries)} entries; '+(f'payload read; {missing_crcs} entries have no checksum' if deep and missing_crcs else 'file CRCs verified' if deep else 'header/table valid; payload CRC not checked')


def audit_workshop(library, deep=False, guard=None):
    if guard: guard.check()
    library = Path(library)
    workshop = library/'steamapps/workshop'
    content = workshop/'content/4000'
    manifest = steam_library.read_vdf(workshop/'appworkshop_4000.acf').get('AppWorkshop', {})
    expected = manifest.get('WorkshopItemsInstalled', {})
    downloading = manifest.get('NeedsDownload') == '1' or manifest.get('NeedsUpdate') == '1'
    if (workshop/'downloads/4000').exists():
        downloading = downloading or any((workshop/'downloads/4000').iterdir())
    ids = set(expected) | ({p.name for p in content.iterdir() if p.is_dir() and p.name.isdigit()} if content.exists() else set())
    results = []
    for item_id in sorted(ids):
        if guard: guard.check()
        folder = content/item_id
        if folder.is_symlink():
            results.append(AddonHealth(item_id, str(folder), 'manual', 'Linked folder; left untouched')); continue
        packages = list(folder.rglob('*.gma')) + list(folder.rglob('*_legacy.bin')) if folder.exists() else []
        if not packages:
            has_files = folder.exists() and any(p.is_file() for p in folder.rglob('*'))
            results.append(AddonHealth(item_id, str(folder), 'manual' if has_files else 'downloading' if downloading else 'missing',
                                       'Unrecognized/loose content' if has_files else 'Steam download active' if downloading else 'Manifest item has no downloaded archive'))
        for package in packages:
            if not package.resolve().is_relative_to(content.resolve()) or package.is_symlink():
                results.append(AddonHealth(item_id, str(package), 'manual', 'Linked file; left untouched')); continue
            try:
                title, detail = inspect_archive(package, deep=deep, guard=guard)
                results.append(AddonHealth(item_id, str(package), 'structure-valid' if 'no checksum' in detail else 'verified' if deep else 'header-valid', detail, title))
            except (OSError, ValueError, EOFError, lzma.LZMAError, struct.error) as exc:
                results.append(AddonHealth(item_id, str(package), 'downloading' if downloading else 'corrupt', str(exc)))
    return results


def audit_local_addons(game_dir, deep=False, guard=None):
    """Inspect local GMA files and label loose addons without executing them."""
    if guard: guard.check()
    game_dir = Path(game_dir).resolve()
    addons = game_dir/'garrysmod/addons'
    if not addons.is_dir():
        return [AddonHealth('local', str(addons), 'missing', 'Local addon directory was not found')]
    results = []
    for entry in sorted(addons.iterdir(), key=lambda path: path.name.casefold()):
        if guard: guard.check()
        if entry.is_symlink():
            results.append(AddonHealth('local', str(entry), 'manual', 'Linked local addon; left untouched'))
        elif entry.is_dir():
            results.append(AddonHealth('local', str(entry), 'manual',
                'Loose local addon; inventory only. Dependencies and Lua behavior require separate runtime evidence.'))
        elif entry.suffix.lower() == '.gma' or entry.name.endswith('_legacy.bin'):
            try:
                title, detail = inspect_archive(entry, deep=deep, guard=guard)
                results.append(AddonHealth('local', str(entry),
                    'structure-valid' if 'no checksum' in detail else 'verified' if deep else 'header-valid', detail, title))
            except (OSError, ValueError, EOFError, lzma.LZMAError, struct.error) as exc:
                results.append(AddonHealth('local', str(entry), 'corrupt', str(exc)))
        else:
            results.append(AddonHealth('local', str(entry), 'manual', 'Unrecognized local content; left untouched'))
    return results


def audit_installation(game, deep=False, guard=None):
    """Return separate Workshop and local archive evidence for one installation."""
    workshop = audit_workshop(game['library'], deep=deep, guard=guard)
    local = audit_local_addons(game['path'], deep=deep, guard=guard)
    return workshop + local


def preserve_deep_findings(findings, cache_path, deep=False):
    """Keep proven CRC failures across quick scans until the archive changes.

    Repair still independently rechecks the payload before quarantining it.
    Metadata only avoids repeating a large payload read during active gameplay.
    """
    from .store import _atomic_write
    cache_path = Path(cache_path)
    try:
        cached = json.loads(cache_path.read_text(encoding='utf-8'))
        if not isinstance(cached, dict):
            cached = {}
    except (OSError, ValueError):
        cached = {}
    for finding in findings:
        try:
            stat = Path(finding.path).stat()
            fingerprint = [stat.st_size, stat.st_mtime_ns]
        except OSError:
            cached.pop(finding.path, None)
            continue
        if deep:
            if finding.status == 'corrupt':
                cached[finding.path] = {'fingerprint': fingerprint, 'detail': finding.detail}
            else:
                cached.pop(finding.path, None)
        else:
            prior = cached.get(finding.path, {})
            if not isinstance(prior, dict) or prior.get('fingerprint') != fingerprint:
                cached.pop(finding.path, None)
            elif finding.status == 'header-valid':
                finding.status = 'corrupt'
                finding.detail = str(prior.get('detail', 'Previously verified payload failure'))
    # Bound local metadata; it contains no archive content.
    current_paths = {x.path for x in findings}
    cached = {k: v for k, v in cached.items() if k in current_paths}
    _atomic_write(cache_path, cached)
    return findings


HELPER = '''-- PC Optimizer: bounded repair queue using Garry's Mod's public Workshop API.
-- Only explicitly queued numeric Workshop IDs are downloaded. No subscriptions are changed.
if not CLIENT then return end
local busy = false
file.CreateDir("pcoptimizer")
local attempts = util.JSONToTable(file.Read("pcoptimizer/download_attempts.json", "DATA") or "{}") or {}
timer.Create("PCOptimizerWorkshopRepair", 15, 0, function()
    if busy or not steamworks or not steamworks.DownloadUGC then return end
    local queue = util.JSONToTable(file.Read("pcoptimizer/repair_queue.json", "DATA") or "{}") or {}
    for _, id in ipairs(queue.ids or {}) do
        id = tostring(id)
        if string.match(id, "^%d+$") and #id <= 20 and (attempts[id] or 0) < 3 then
            busy = true
            attempts[id] = (attempts[id] or 0) + 1
            file.Write("pcoptimizer/download_attempts.json", util.TableToJSON(attempts))
            local complete = false
            timer.Simple(120, function() if not complete then busy = false end end)
            steamworks.DownloadUGC(id, function(path, handle)
                complete = true
                busy = false
                file.CreateDir("pcoptimizer")
                local result = {id=id, path=path, time=os.time(), status=path and "download_returned" or "failed"}
                file.Append("pcoptimizer/repair_results.jsonl", util.TableToJSON(result) .. "\\n")
                if path then
                    attempts[id] = 3
                    local latest = util.JSONToTable(file.Read("pcoptimizer/repair_queue.json", "DATA") or "{}") or {}
                    local remaining = {}
                    for _, pending in ipairs(latest.ids or {}) do
                        if tostring(pending) ~= id then table.insert(remaining, tostring(pending)) end
                    end
                    file.Write("pcoptimizer/repair_queue.json", util.TableToJSON({ids=remaining}))
                    file.Write("pcoptimizer/download_attempts.json", util.TableToJSON(attempts))
                end
            end)
            break
        end
    end
end)
'''


def queue_repairs(game_dir, library, findings, now=None, guard=None):
    """Quarantine only independently rechecked bad archives, then queue downloads.

    Waits until GMod closes; does not modify Steam's manifests. Download completion
    is re-audited by the next health scan and is never inferred from queue creation.
    """
    if guard: guard.check(force=True)
    for p in psutil.process_iter(['name']):
        if (p.info.get('name') or '').lower() in ('gmod.exe', 'gmod_win64.exe', 'hl2.exe'):
            return {'status': 'deferred', 'message': 'Waiting for GMod to close before preparing repairs.', 'ids': []}
    game_dir, library = Path(game_dir).resolve(), Path(library).resolve()
    if not (game_dir/'garrysmod').is_dir():
        raise ValueError('GMod installation was not found')
    content = (library/'steamapps/workshop/content/4000').resolve()
    # Refresh health rather than trusting callers or an earlier scan.
    fresh = {x.path: x for x in audit_workshop(library, guard=guard)}
    state_dir = game_dir/'garrysmod/data/pcoptimizer'
    state_dir.mkdir(parents=True, exist_ok=True)
    history_path = state_dir/'repair_history.json'
    try:
        history = json.loads(history_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        history = {}
    now = time.time() if now is None else now
    queue_path = state_dir/'repair_queue.json'
    try:
        pending = json.loads(queue_path.read_text(encoding='utf-8')).get('ids', [])
        pending = list(dict.fromkeys(str(x) for x in pending if str(x).isdigit() and len(str(x)) <= 20))[:20]
    except (OSError, ValueError, AttributeError, TypeError):
        pending = []
    ids, moved = [], []
    deferred = False
    for finding in findings:
        if guard: guard.check()
        current = fresh.get(finding.path)
        if current and current.status == 'header-valid' and finding.status == 'corrupt':
            try:
                inspect_archive(current.path, deep=True, guard=guard)
            except (OSError, ValueError, EOFError, lzma.LZMAError, struct.error) as exc:
                current.status = 'corrupt'; current.detail = str(exc)
        if not current or current.status not in ('corrupt', 'missing'):
            continue
        # Deep validation may take time. Recheck before moving anything if the
        # user launched the game while the payload was being read.
        if any((p.info.get('name') or '').lower() in ('gmod.exe','gmod_win64.exe','hl2.exe')
               for p in psutil.process_iter(['name'])):
            deferred=True
            break
        item_id = current.workshop_id
        if item_id in pending or item_id in ids or len(pending) + len(ids) >= 20:
            continue
        previous = history.get(item_id, {})
        if not item_id.isdigit() or previous.get('attempts', 0) >= 3 or now - previous.get('time', 0) < 3600:
            continue
        target = Path(current.path).resolve()
        if not target.is_relative_to(content) or target == content:
            raise ValueError('Repair target outside the Workshop content folder')
        if current.status == 'corrupt':
            backup = library/'steamapps/workshop/pcoptimizer-quarantine'/datetime.fromtimestamp(now).strftime('%Y%m%d-%H%M%S')/target.relative_to(content)
            backup.parent.mkdir(parents=True, exist_ok=True)
            if backup.exists():
                continue
            target.rename(backup)
            moved.append({'original': str(target), 'backup': str(backup)})
        ids.append(item_id)
        history[item_id] = {'time': now, 'attempts': previous.get('attempts', 0)+1}
        if len(ids) >= 20:
            break
    if ids:
        helper = game_dir/'garrysmod/addons/pcoptimizer_repair/lua/autorun/client/pcoptimizer_repair.lua'
        helper.parent.mkdir(parents=True, exist_ok=True)
        helper.write_text(HELPER, encoding='utf-8')
        queue_path.write_text(json.dumps({'ids': sorted(set(pending + ids))}), encoding='utf-8')
        history_path.write_text(json.dumps(history, indent=2), encoding='utf-8')
        with (state_dir/'quarantine.jsonl').open('a', encoding='utf-8') as f:
            for row in moved:
                f.write(json.dumps(row)+'\n')
    return {'status': 'queued' if ids else 'deferred' if deferred else 'no_action', 'ids': ids, 'quarantined': moved,
            'message': 'Queued downloads need a local GMod map or a server that permits this helper. Public servers may not load it. Re-scan after download; queueing is not a completed repair.' if ids else 'Game started; remaining repairs deferred.' if deferred else 'No new confirmed corrupt or missing downloads to repair.'}


def restore_quarantined(game_dir):
    for process in psutil.process_iter(['name']):
        if (process.info.get('name') or '').lower() in ('gmod.exe', 'gmod_win64.exe', 'hl2.exe'):
            raise ValueError('Close GMod before restoring quarantined addon files.')
    path = Path(game_dir)/'garrysmod/data/pcoptimizer/quarantine.jsonl'
    restored = []
    if path.exists():
        for line in path.read_text(encoding='utf-8').splitlines():
            row = json.loads(line); original, backup = Path(row['original']), Path(row['backup'])
            # Only records in the known Steam quarantine layout can be restored.
            if 'pcoptimizer-quarantine' not in backup.parts or not backup.exists() or original.exists():
                continue
            library = next((p for p in backup.parents if p.name == 'steamapps'), None)
            if library and original.resolve().is_relative_to((library/'workshop/content/4000').resolve()):
                original.parent.mkdir(parents=True, exist_ok=True); backup.rename(original); restored.append(str(original))
    return restored
