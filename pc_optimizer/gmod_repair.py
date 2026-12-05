"""Bounded content evidence and an explicit, persistent Steam repair policy."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time

from . import store

ASSET_LIMIT = 64
COOLDOWN = 24 * 3600
CONTENT_KINDS = ('missing_model_or_material', 'missing_texture')


def engine_line(line):
    line = re.sub(r'^\[\d{4}-\d\d-\d\d[^\]]{0,32}\]\s*', '', line)
    return re.sub(r'^\d\d/\d\d/\d{4} - \d\d:\d\d:\d\d:\s*', '', line)


def asset_path(value):
    """Accept game relative asset identifiers, never OS paths or commands."""
    value = value.strip().strip('\"\'').replace('\\', '/').lower()
    if not re.fullmatch(r'(?:models|materials|particles)/[a-z0-9_./ ()+\-]{1,220}', value):
        return None
    if any(part in ('', '.', '..') for part in value.split('/')):
        return None
    if not value.endswith(('.mdl', '.vmt', '.vtf', '.pcf')):
        return None
    return value


def missing_assets(text):
    """Extract identifiers only from known engine error prefixes, not chat."""
    result = {}
    for raw in text.splitlines():
        line = engine_line(raw)[:2048]
        candidates = []
        vmt = re.fullmatch(r'CMaterial::PrecacheVars: error loading vmt file for (.+)', line, re.I)
        if vmt:
            name = vmt[1].strip().strip('\"\'')
            name = name if name.lower().startswith('materials/') else 'materials/' + name
            candidates = [name if name.lower().endswith('.vmt') else name + '.vmt']
        elif re.match(r'^(?:Error loading (?:model|texture|material)|Failed to load (?:model|texture|material)|Unable to load (?:model|texture|material)|MDLCache: Failed load of|CModelLoader::|Particles: Missing )', line, re.I):
            candidates = re.findall(r'(?<![a-z0-9_./:\\\-])(?:models|materials|particles)/[^\"\'\r\n]*?\.(?:mdl|vmt|vtf|pcf)', line, re.I)
        for value in candidates:
            path = asset_path(value)
            if path and (path in result or len(result) < ASSET_LIMIT):
                result[path] = result.get(path, 0) + 1
    return result


def content_report(console):
    counts = console.get('counts', {})
    missing = sum(counts.get(key, 0) for key in CONTENT_KINDS)
    if console.get('status') != 'current_session_log':
        state = 'unavailable'
        summary = 'Current game error evidence is unavailable.'
    elif missing:
        state = 'missing_content_reported'
        summary = f'The engine reported {missing} missing model, material or texture messages.'
    elif counts:
        state = 'errors_reported'
        summary = 'Current addon or graphics errors are recorded.'
    else:
        state = 'no_matching_messages'
        summary = 'No matching messages in the observed output. Visual correctness is not verified.'
    return {'state': state, 'summary': summary,
            'assets': [{'path': path, 'messages': n} for path, n in console.get('assets', {}).items()],
            'scope': 'Engine reports only. No screenshots or game memory are read. Silent missing textures and visible ERROR models are not guaranteed to be detected. Asset paths do not establish addon ownership.'}


def _read(path):
    try:
        if path.stat().st_size > 65536:
            return {'state': 'invalid'}
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {'state': 'invalid'}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {'state': 'invalid'}


def auto_validation(directory, console, game, enabled, now=None):
    """Queue one official verification, never a console supplied command or ID.

    The user enables this policy through the existing automatic repair setting.
    Steam decides whether files need replacement. Runtime errors alone never
    authorize moving local archives, executing Lua, or changing subscriptions.
    """
    now = time.time() if now is None else now
    directory = Path(directory)
    request_path = directory / 'validation-request.json'
    request = _read(request_path)
    if not enabled:
        if request.get('origin') == 'automatic_content_check' and request.get('state') == 'pending':
            request.update(state='cancelled', detail='Automatic content repair was disabled before dispatch.')
            store._atomic_write(request_path, request)
        return {'state': 'disabled', 'detail': 'Automatic repair is off. Error observation remains active.'}
    if request.get('state') in ('pending', 'requested', 'dispatching', 'failed', 'invalid'):
        return {'state': request['state'], 'detail': 'Existing validation is pending or needs review. No duplicate request was made.'}
    if not game or console.get('status') != 'current_session_log':
        return {'state': 'watching', 'detail': 'Waiting for current game evidence.'}
    assets = sorted(path for path in console.get('assets', {}) if asset_path(path) and path.endswith(('.mdl', '.vmt', '.vtf')))
    if not assets or sum(console.get('counts', {}).get(k, 0) for k in CONTENT_KINDS) < 3:
        return {'state': 'watching', 'detail': 'No repeated named missing content evidence. Lua bugs and graphics warnings alone do not trigger file verification.'}
    ledger_path = directory / 'automatic-validation.json'
    ledger = _read(ledger_path)
    fingerprint = hashlib.sha256('\n'.join(assets).encode()).hexdigest()
    if ledger.get('fingerprint') == fingerprint or ledger.get('state') == 'invalid':
        return {'state': 'needs_content_review', 'detail': 'This content signature already received an automatic verification attempt. Check addon dependencies or server content if it persists.'}
    timestamps = [ledger.get('attempted_epoch', 0)]
    try:
        if request.get('updated_utc'):
            timestamps.append(datetime.fromisoformat(request['updated_utc']).timestamp())
        latest = max(float(value) for value in timestamps)
    except (TypeError, ValueError):
        return {'state': 'needs_content_review', 'detail': 'Repair timing is invalid. No automatic retry was made.'}
    if now - latest < COOLDOWN:
        return {'state': 'cooldown', 'detail': 'Steam verification was requested within the last 24 hours. Repeated verification is deferred; persistent content may need its addon or server owner.'}
    if not any(console.get('new_counts', {}).get(k, 0) for k in CONTENT_KINDS):
        return {'state': 'watching', 'detail': 'Waiting for a new missing content message. Historical counts do not start a repair.'}
    # Persist before dispatch so restarting Optimizer cannot repeat this attempt.
    store._atomic_write(ledger_path, {'fingerprint': fingerprint, 'attempted_epoch': now})
    request = {'state': 'pending', 'app_id': 4000, 'origin': 'automatic_content_check',
               'requested_utc': datetime.fromtimestamp(now, timezone.utc).isoformat(),
               'detail': 'Repeated named missing content was observed. Steam will verify files after GMod exits. Replacement and visual repair are not yet confirmed.'}
    store._atomic_write(request_path, request)
    return {'state': 'pending', 'detail': 'Steam verification is queued for after GMod closes. Gameplay will not be interrupted.'}


DEFAULT_GMOD_ROOT = Path(r'D:\SteamLibrary\steamapps\common\GarrysMod')

_MALE_VMT_SHIMS = {
    'mouth.vmt': '"Teeth"\r\n{\r\n\t"$basetexture" "models/Humans/Male/mouth"\r\n\t"$model" 1\r\n\t"$clientshader" "MouthShader"\r\n\t"$halflambert" 1\r\n}\r\n',
    'eyeball_l.vmt': '"eyes"\r\n{\r\n\t"$basetexture" "models/Humans/Male/eyeball_l"\r\n\t"$iris" "models/Humans/Male/pupil_l"\r\n\t"$halflambert" 1\r\n}\r\n',
    'eyeball_r.vmt': '"eyes"\r\n{\r\n\t"$basetexture" "models/Humans/Male/eyeball_r"\r\n\t"$iris" "models/Humans/Male/pupil_r"\r\n\t"$halflambert" 1\r\n}\r\n',
    'dark_eyeball_l.vmt': '"eyes"\r\n{\r\n\t"$basetexture" "models/Humans/Male/dark_eyeball_l"\r\n\t"$iris" "models/Humans/Male/pupil_l"\r\n\t"$halflambert" 1\r\n}\r\n',
    'dark_eyeball_r.vmt': '"eyes"\r\n{\r\n\t"$basetexture" "models/Humans/Male/dark_eyeball_r"\r\n\t"$iris" "models/Humans/Male/pupil_r"\r\n\t"$halflambert" 1\r\n}\r\n',
    'glint.vmt': '"UnlitGeneric"\r\n{\r\n\t"$basetexture" "models/Humans/Male/glint"\r\n\t"$additive" 1\r\n\t"$model" 1\r\n}\r\n',
    'pupil_l.vmt': '"Eyeball"\r\n{\r\n\t"$basetexture" "models/Humans/Male/pupil_l"\r\n}\r\n',
    'pupil_r.vmt': '"Eyeball"\r\n{\r\n\t"$basetexture" "models/Humans/Male/pupil_r"\r\n}\r\n',
    'grn_pupil_l.vmt': '"Eyeball"\r\n{\r\n\t"$basetexture" "models/Humans/Male/grn_pupil_l"\r\n}\r\n',
    'grn_pupil_r.vmt': '"Eyeball"\r\n{\r\n\t"$basetexture" "models/Humans/Male/grn_pupil_r"\r\n}\r\n',
}

_FEMALE_VMT_SHIMS = {
    'fmouth.vmt': '"Teeth"\r\n{\r\n\t"$basetexture" "models/Humans/Female/fmouth"\r\n\t"$model" 1\r\n\t"$clientshader" "MouthShader"\r\n\t"$halflambert" 1\r\n}\r\n',
    'mouth.vmt': '"Teeth"\r\n{\r\n\t"$basetexture" "models/Humans/Female/fmouth"\r\n\t"$model" 1\r\n\t"$clientshader" "MouthShader"\r\n\t"$halflambert" 1\r\n}\r\n',
    'eyeball_l.vmt': '"eyes"\r\n{\r\n\t"$basetexture" "models/Humans/Female/eyeball_l"\r\n\t"$iris" "models/Humans/Female/pupil_l"\r\n\t"$halflambert" 1\r\n}\r\n',
    'eyeball_r.vmt': '"eyes"\r\n{\r\n\t"$basetexture" "models/Humans/Female/eyeball_r"\r\n\t"$iris" "models/Humans/Female/pupil_r"\r\n\t"$halflambert" 1\r\n}\r\n',
    'dark_eyeball_l.vmt': '"eyes"\r\n{\r\n\t"$basetexture" "models/Humans/Female/dark_eyeball_l"\r\n\t"$iris" "models/Humans/Female/pupil_l"\r\n\t"$halflambert" 1\r\n}\r\n',
    'dark_eyeball_r.vmt': '"eyes"\r\n{\r\n\t"$basetexture" "models/Humans/Female/dark_eyeball_r"\r\n\t"$iris" "models/Humans/Female/pupil_r"\r\n\t"$halflambert" 1\r\n}\r\n',
    'glint.vmt': '"UnlitGeneric"\r\n{\r\n\t"$basetexture" "models/Humans/Female/glint"\r\n\t"$additive" 1\r\n\t"$model" 1\r\n}\r\n',
    'pupil_l.vmt': '"Eyeball"\r\n{\r\n\t"$basetexture" "models/Humans/Female/pupil_l"\r\n}\r\n',
    'pupil_r.vmt': '"Eyeball"\r\n{\r\n\t"$basetexture" "models/Humans/Female/pupil_r"\r\n}\r\n',
}


def ensure_citizen_vmt_fallbacks(root=DEFAULT_GMOD_ROOT):
    """Provision missing HL2 citizen group01/02/03/03m mouth/eyeball/glint VMT shims.

    Many Workshop NPCs and playermodels compile with $cdmaterials pointing to
    models/humans/male/group01/ without including models/humans/male/, causing
    CMaterial::PrecacheVars to fail on every frame across 80+ archives and write
    hundreds of thousands of lines to console.log.
    """
    gmod_dir = Path(root) / 'garrysmod'
    if not gmod_dir.is_dir():
        return {'status': 'gmod_not_found', 'created': 0}
    created = 0
    try:
        for grp in ('group01', 'group02', 'group03', 'group03m'):
            m_dir = gmod_dir / 'materials' / 'models' / 'humans' / 'male' / grp
            m_dir.mkdir(parents=True, exist_ok=True)
            for fname, content in _MALE_VMT_SHIMS.items():
                p = m_dir / fname
                if not p.is_file():
                    p.write_text(content, encoding='utf-8')
                    created += 1
            f_dir = gmod_dir / 'materials' / 'models' / 'humans' / 'female' / grp
            f_dir.mkdir(parents=True, exist_ok=True)
            for fname, content in _FEMALE_VMT_SHIMS.items():
                p = f_dir / fname
                if not p.is_file():
                    p.write_text(content, encoding='utf-8')
                    created += 1
        glass_p = gmod_dir / 'materials' / 'glass' / 'glasswindow_frosted.vmt'
        if not glass_p.is_file():
            glass_p.parent.mkdir(parents=True, exist_ok=True)
            glass_p.write_text(
                '"LightmappedGeneric"\r\n{\r\n\t"$basetexture" "glass/glasswindow007a"\r\n\t"$translucent" 1\r\n\t"$surfaceprop" "glass"\r\n}\r\n',
                encoding='utf-8',
            )
            created += 1
        healed = heal_console_missing_assets(root)
        created += healed.get('created', 0)
        return {'status': 'applied' if created else 'already_applied', 'created': created}
    except OSError as exc:
        return {'status': 'error', 'reason': str(exc), 'created': created}


def _silent_wav_bytes() -> bytes:
    """Return a valid 204-byte 8000 Hz 16-bit mono PCM silent WAV file."""
    import struct
    sample_rate = 8000
    num_samples = 80  # 10 ms silent sample
    data_size = num_samples * 2
    header = struct.pack(
        '<4sI4s4sIHHIIHH4sI',
        b'RIFF',
        36 + data_size,
        b'WAVE',
        b'fmt ',
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b'data',
        data_size,
    )
    return header + (b'\x00\x00' * num_samples)


def heal_console_missing_assets(root=DEFAULT_GMOD_ROOT):
    """Provision lightweight VMT and silent WAV fallbacks for missing assets in console.log.

    Prevents CMaterial::PrecacheVars and S_LoadSound from walking 80+ Workshop .gma
    and 9 .vpk archives on the main thread when a server/map references unmounted
    Episode 1, CS:S, or broken addon assets.
    """
    gmod_dir = Path(root) / 'garrysmod'
    clog = gmod_dir / 'console.log'
    if not clog.is_file():
        return {'status': 'no_console', 'created': 0}
    created = 0
    try:
        size = clog.stat().st_size
        with clog.open('rb') as f:
            if size > 30 * 1024 * 1024:
                f.seek(size - 30 * 1024 * 1024)
            text = f.read().decode('utf-8', errors='replace')

        # 1. Missing VMTs from CMaterial::PrecacheVars
        vmt_names = set(re.findall(r'CMaterial::PrecacheVars: error loading vmt file for ([^\r\n]+)', text))
        for raw_name in vmt_names:
            rel = raw_name.strip().strip('"\'').replace('\\', '/').lower()
            if rel.startswith('materials/'):
                rel = rel[len('materials/'):]
            if not rel.endswith('.vmt'):
                rel += '.vmt'
            if not re.fullmatch(r'[a-z0-9_./\-]{3,220}\.vmt', rel) or '..' in rel.split('/'):
                continue
            target_p = gmod_dir / 'materials' / rel
            if not target_p.is_file():
                target_p.parent.mkdir(parents=True, exist_ok=True)
                if 'glasswindow' in rel or '/glass/' in rel:
                    content = '"LightmappedGeneric"\r\n{\r\n\t"$basetexture" "glass/glasswindow007a"\r\n\t"$translucent" 1\r\n\t"$surfaceprop" "glass"\r\n}\r\n'
                else:
                    content = '"VertexLitGeneric"\r\n{\r\n\t"$basetexture" "dev/graygrid"\r\n\t"$model" 1\r\n}\r\n'
                target_p.write_text(content, encoding='utf-8')
                created += 1

        # 2. Malformed VMTs throwing KeyValues NULL key errors
        kv_names = set(re.findall(r'KeyValues Error: RecursiveLoadFromBuffer:\s+got NULL key in file (materials/[^\r\n]+\.vmt)', text))
        for raw_kv in kv_names:
            rel = raw_kv.strip().strip('"\'').replace('\\', '/').lower()
            if rel.startswith('materials/'):
                rel = rel[len('materials/'):]
            if not re.fullmatch(r'[a-z0-9_./\-]{3,220}\.vmt', rel) or '..' in rel.split('/'):
                continue
            target_p = gmod_dir / 'materials' / rel
            if not target_p.is_file():
                target_p.parent.mkdir(parents=True, exist_ok=True)
                target_p.write_text('"VertexLitGeneric"\r\n{\r\n\t"$basetexture" "dev/graygrid"\r\n\t"$model" 1\r\n}\r\n', encoding='utf-8')
                created += 1

        # 3. Missing WAV sounds from Failed to load sound
        snd_names = set(re.findall(r'Failed to load sound "([^"]+\.wav)", file probably missing from disk/repository', text))
        wav_bytes = None
        for raw_snd in snd_names:
            rel = raw_snd.strip().strip('"\'').lstrip('*#@><^()$!?').replace('\\', '/').lower()
            if rel.startswith('sound/'):
                rel = rel[len('sound/'):]
            if not re.fullmatch(r'[a-z0-9_./\-]{3,220}\.wav', rel) or '..' in rel.split('/'):
                continue
            target_p = gmod_dir / 'sound' / rel
            if not target_p.is_file():
                target_p.parent.mkdir(parents=True, exist_ok=True)
                if wav_bytes is None:
                    wav_bytes = _silent_wav_bytes()
                target_p.write_bytes(wav_bytes)
                created += 1

        return {'status': 'applied' if created else 'already_applied', 'created': created}
    except OSError as exc:
        return {'status': 'error', 'reason': str(exc), 'created': created}

