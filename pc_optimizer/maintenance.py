"""Visible, logged C:→D: relocation and conservative Garry's Mod maintenance.

Only approved project folders are relocated. GMod Workshop repairs retain a
quarantine and use the existing bounded download queue. Steam validation and a
local-map launch are separate evidence steps; neither is inferred from a scan.
"""
from collections import Counter
import concurrent.futures
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import psutil

from . import gmod_health, gmod_runtime, steam_library, store


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _remove_readonly(func, path, _):
    """Handle normal read-only Git objects after destination verification."""
    import stat
    os.chmod(path, stat.S_IWRITE)
    func(path)


class RunLogger:
    def __init__(self, callback=None, directory=None):
        self.callback = callback
        root = Path(directory) if directory else store.DATA_DIR / 'logs'
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        self.jsonl = root / f'maintenance-{stamp}.jsonl'
        self.text = root / f'maintenance-{stamp}.log'
        self.latest = root / 'maintenance-latest.json'
        self.rows = []

    def log(self, step, status, message, **details):
        row = {'time': datetime.now().astimezone().isoformat(), 'step': step,
               'status': status, 'message': message, 'details': details}
        self.rows.append(row)
        line = json.dumps(row, ensure_ascii=False)
        with self.jsonl.open('a', encoding='utf-8') as stream:
            stream.write(line + '\n')
        with self.text.open('a', encoding='utf-8') as stream:
            stream.write(f"[{row['time']}] {status.upper()} {step}: {message}\n")
        store._atomic_write(self.latest, {'log': str(self.text), 'jsonl': str(self.jsonl),
                                         'latest': row, 'events': self.rows[-100:]})
        if self.callback:
            self.callback(row)
        return row


def _regular_files(root):
    files = []
    for current, dirs, names in os.walk(root):
        current = Path(current)
        for name in list(dirs):
            path = current / name
            if path.is_symlink() or path.is_junction():
                raise ValueError(f'Linked folders need manual review: {path}')
        for name in names:
            path = current / name
            if path.is_symlink() or path.is_junction():
                raise ValueError(f'Linked files need manual review: {path}')
            if path.is_file():
                files.append(path)
    return files


def move_verified(source, destination, logger, projects_c=None, projects_d=None):
    """Copy, hash-verify, then remove one approved project folder."""
    source, destination = Path(source), Path(destination)
    custom_roots = projects_c is not None or projects_d is not None
    projects_c = Path(projects_c) if projects_c else Path(os.path.expandvars(r'%USERPROFILE%\Projects'))
    projects_d = Path(projects_d) if projects_d else Path(r'D:\Projects')
    if not source.is_relative_to(projects_c) or source == projects_c:
        raise ValueError('Relocation is restricted to a source project folder.')
    if not destination.is_relative_to(projects_d) or destination == projects_d:
        raise ValueError('Destination must be inside the approved project root.')
    if not custom_roots and (destination.drive.upper() != 'D:' or source.drive.upper() != 'C:'):
        raise ValueError('This plan only supports C: to D: relocation.')
    if not source.is_dir():
        logger.log('move_c_to_d', 'skipped', f'Already moved or unavailable: {source}')
        return {'status': 'skipped', 'source': str(source), 'destination': str(destination)}
    if destination.exists():
        raise ValueError(f'Destination already exists; nothing was overwritten: {destination}')
    files = _regular_files(source)
    total = sum(p.stat().st_size for p in files)
    projects_d.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(projects_d).free < total + 1024**3:
        raise ValueError('D: does not have enough free space for the verified move plus a 1 GiB buffer.')
    logger.log('move_c_to_d', 'started', f'Copying {len(files)} files ({total / 1024**2:.1f} MiB) to {destination}')
    for path in files:
        relative = path.relative_to(source)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        if path.stat().st_size != target.stat().st_size or sha256(path) != sha256(target):
            raise ValueError(f'Verification failed; source retained: {relative}')
    for current, dirs, _ in os.walk(source):
        for name in dirs:
            (destination / (Path(current) / name).relative_to(source)).mkdir(parents=True, exist_ok=True)
    logger.log('move_c_to_d', 'verified', 'Every copied file matched its SHA-256 hash; removing the C: original.')
    shutil.rmtree(source, onerror=_remove_readonly)
    logger.log('move_c_to_d', 'success', f'Moved to {destination}; C: original removed after verification.',
               files=len(files), bytes=total)
    return {'status': 'moved', 'source': str(source), 'destination': str(destination),
            'files': len(files), 'bytes': total}


def _any_gmod_process(game_root=None):
    """Conservatively detect any GMod process; never change its state."""
    for proc in psutil.process_iter(['name']):
        if (proc.info.get('name') or '').lower() in ('gmod.exe', 'gmod_win64.exe', 'hl2.exe'):
            return proc
    return None


def _main_gmod_process(game_root):
    root = Path(game_root).resolve()
    for proc in psutil.process_iter(['pid', 'name', 'exe', 'cmdline']):
        try:
            if (proc.info.get('name') or '').lower() not in ('gmod.exe', 'gmod_win64.exe', 'hl2.exe'):
                continue
            if any(str(a).startswith('--type=') for a in proc.cmdline()):
                continue
            if Path(proc.exe()).resolve().is_relative_to(root):
                return proc
        except (OSError, psutil.Error):
            continue
    return None


def hung_window_status(pid):
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    hung = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd) and user32.IsHungAppWindow(hwnd):
            hung.append(hwnd)
        return True
    user32.EnumWindows(callback_type(callback), 0)
    return bool(hung)


def launch_local_map(game, logger, timeout=90):
    steam = steam_library.steam_roots()[0] / 'steam.exe'
    subprocess.Popen([str(steam), '-applaunch', '4000', '-novid', '+map', 'gm_construct'],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    logger.log('gmod_launch_test', 'started', 'Steam is launching a local gm_construct map. This also lets the bounded Workshop helper run.')
    deadline = time.time() + timeout
    proc = None
    while time.time() < deadline:
        proc = _main_gmod_process(game['path'])
        if proc:
            break
        time.sleep(2)
    if not proc:
        logger.log('gmod_launch_test', 'warning', 'GMod did not start within 90 seconds. Check the Steam launch dialog.')
        return {'status': 'not_observed'}
    time.sleep(15)
    running = proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    hung = hung_window_status(proc.pid) if running else None
    status = 'success' if running and hung is False else 'warning'
    message = (f'GMod is running locally (PID {proc.pid}); no hung window was detected.'
               if status == 'success' else 'GMod started, but its window still needs a manual responsiveness check.')
    logger.log('gmod_launch_test', status, message, pid=proc.pid, hung=hung)
    return {'status': status, 'pid': proc.pid, 'hung': hung}


def deep_audit_workshop(library, workers=6, progress=None, checkpoint=None):
    """Resumable CRC verification with bounded parallelism and visible progress."""
    findings = gmod_health.audit_workshop(library, deep=False)
    checkpoint = Path(checkpoint) if checkpoint else store.DATA_DIR/'gmod-deep-scan-checkpoint.json'
    try:
        cached = json.loads(checkpoint.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        cached = {}
    targets = []
    for index, finding in enumerate(findings):
        if finding.status not in ('header-valid', 'corrupt') or not Path(finding.path).is_file():
            continue
        try:
            stat = Path(finding.path).stat(); fingerprint = [stat.st_size, stat.st_mtime_ns]
        except OSError:
            continue
        prior = cached.get(finding.path, {})
        if prior.get('fingerprint') == fingerprint and prior.get('status') in ('verified', 'structure-valid', 'corrupt'):
            finding.status = prior['status']; finding.title = prior.get('title', '')
            finding.detail = prior.get('detail', 'Cached CRC result')
            continue
        targets.append((index, finding, fingerprint))
    def verify(pair):
        index, finding, fingerprint = pair
        try:
            title, detail = gmod_health.inspect_archive(finding.path, deep=True)
            finding.title = title; finding.detail = detail
            finding.status = 'structure-valid' if 'no checksum' in detail else 'verified'
        except Exception as exc:
            finding.status = 'corrupt'; finding.detail = str(exc)
        return index, finding, fingerprint
    if progress:
        progress(len(findings) - len(targets), len(findings))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix='GModCRC') as pool:
        futures = [pool.submit(verify, pair) for pair in targets]
        for completed, future in enumerate(concurrent.futures.as_completed(futures), 1):
            index, finding, fingerprint = future.result()
            cached[finding.path] = {'fingerprint': fingerprint, 'status': finding.status,
                                    'title': finding.title, 'detail': finding.detail}
            if completed % 5 == 0 or completed == len(targets):
                store._atomic_write(checkpoint, cached)
            done = len(findings) - len(targets) + completed
            if progress and (completed % 25 == 0 or completed == len(targets)):
                progress(done, len(findings))
    return findings


def request_steam_validation(game, logger):
    """Request validation once, or leave a persistent request while GMod is open."""
    settings = store.load_settings()
    if _any_gmod_process(game['path']):
        settings['gmod_validation_pending'] = True
        if not store.save_settings(settings):
            raise OSError('Could not save the deferred Steam validation request.')
        logger.log('steam_validation', 'deferred',
                   'GMod is running. Validation is queued for after you close it; the game was left alone.')
        return {'status': 'deferred'}
    # Clear first so a settings failure cannot cause repeated validation requests.
    settings['gmod_validation_pending'] = False
    if not store.save_settings(settings):
        raise OSError('Could not clear the deferred Steam validation request; nothing was launched.')
    steam = steam_library.steam_roots()[0] / 'steam.exe'
    try:
        subprocess.Popen([str(steam), 'steam://validate/4000'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        settings['gmod_validation_pending'] = True
        store.save_settings(settings)
        raise
    logger.log('steam_validation', 'requested',
               'Steam file validation was requested once. Wait for Steam to finish; GMod will not be launched.')
    return {'status': 'requested'}


def run_all(execute=False, callback=None, log_directory=None, launch=False):
    logger = RunLogger(callback=callback, directory=log_directory)
    result = {'status': 'started', 'log': str(logger.text)}
    logger.log('maintenance', 'started', 'Maintenance started in EXECUTE mode; no game process will be closed.' if execute else 'Maintenance dry run; no files or processes will be changed.')
    try:
        source = Path(os.path.expandvars(r'%USERPROFILE%\Projects\pc-optimizer'))
        move_dest = os.environ.get('PCOPTIMIZER_MOVE_DEST', '')
        if move_dest:
            destination = Path(move_dest)
            if execute:
                result['move'] = move_verified(source, destination, logger)
            else:
                logger.log('move_c_to_d', 'planned', f'{source} -> {destination}')
        else:
            logger.log('move_c_to_d', 'skipped', 'No PCOPTIMIZER_MOVE_DEST configured; self-relocation skipped.')

        game = steam_library.installed_games().get('4000')
        if not game:
            raise ValueError('Garry\'s Mod was not found in a discovered Steam library.')
        runtime = gmod_runtime.audit(game['path'])
        logger.log('gmod_runtime', 'info', f"Runtime architecture: {runtime['image_bits'] or 'not running'}; cause: {runtime['cause_status']}.")
        findings = deep_audit_workshop(game['library'], progress=lambda done, total: logger.log(
            'gmod_crc_scan', 'progress', f'CRC-verified {done}/{total} Workshop archives.'))
        findings = gmod_health.preserve_deep_findings(
            findings, store.SETTINGS_FILE.parent / 'addon-payload-findings.json', deep=True)
        counts = Counter(x.status for x in findings)
        logger.log('gmod_crc_scan', 'success' if not counts.get('corrupt') else 'warning',
                   'Workshop deep scan: ' + ', '.join(f'{k}={v}' for k, v in sorted(counts.items())),
                   counts=dict(counts))
        result['gmod_scan'] = dict(counts)
        result['findings'] = [x.__dict__ for x in findings if x.status in ('corrupt', 'missing')]
        if execute:
            result['repair'] = gmod_health.queue_repairs(
                game['path'], game['library'], findings,
                trusted_cache_path=store.SETTINGS_FILE.parent / 'addon-payload-findings.json')
            logger.log('gmod_repair', 'success' if result['repair']['status'] != 'deferred' else 'warning',
                       result['repair']['message'], ids=result['repair'].get('ids', []))
            result['steam_validation'] = request_steam_validation(game, logger)
            if launch:
                time.sleep(20)
                result['launch'] = launch_local_map(game, logger)
        result['status'] = 'success'
        logger.log('maintenance', 'success', 'Maintenance completed. Review the visible evidence above; Steam downloads may continue in the background.')
    except Exception as exc:
        result['status'] = 'error'
        result['error'] = str(exc)
        logger.log('maintenance', 'error', str(exc))
        logger.log('maintenance', 'help', 'No further actions were attempted. Review the log; verified source files are retained until every copied file matches.')
    result['events'] = logger.rows
    return result
