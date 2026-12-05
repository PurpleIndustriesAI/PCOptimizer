"""Remove only abandoned trace sessions with this app's ownership evidence."""
from datetime import datetime
import ctypes
from pathlib import Path
import re
import subprocess
import time

import psutil

SESSION = re.compile(r'^PCOptimizer-[0-9a-f]{12}$')
MAX_CLEANUP = 4
MIN_AGE_SECONDS = 60


def _privileged():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def _run(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=5,
                          creationflags=subprocess.CREATE_NO_WINDOW)


def _active_sessions():
    result = _run(['logman.exe', 'query', '-ets'])
    if result.returncode != 0:
        raise OSError('Trace inventory unavailable')
    return {line.split()[0] for line in result.stdout.splitlines()
            if line.split() and SESSION.fullmatch(line.split()[0])}


def _live_sessions(executable):
    """An unreadable capture worker makes absence of an owner unprovable."""
    sessions = set()
    for process in psutil.process_iter(['name']):
        name = (process.info.get('name') or '').lower()
        if not name.startswith('presentmon') and name != Path(executable).name.lower():
            continue
        try:
            args = process.cmdline()
            if not args:
                raise OSError('Capture owner command unavailable')
            for index, arg in enumerate(args[:-1]):
                if arg in ('--session_name', '--etw-session-name'):
                    sessions.add(args[index + 1])
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            raise OSError('Capture owner inventory unavailable') from exc
    return sessions


def _owned_and_old(directory, session, now):
    path = Path(directory) / (session + '.log')
    try:
        if path.resolve().parent != Path(directory).resolve() or not path.is_file():
            return False
        stat = path.stat()
        return now - max(stat.st_ctime, stat.st_mtime) >= MIN_AGE_SECONDS
    except OSError:
        return False


def cleanup_abandoned(executable, directory, now=None):
    """Called before capture starts, using existing privilege and never requesting UAC."""
    result = {'time': datetime.now().astimezone().isoformat(), 'status': 'not_elevated',
              'actions': [], 'limits': 'Only old app owned trace names with no readable live owner are eligible. No game or capture process is terminated.'}
    if not _privileged():
        return result
    observed_now = time.time() if now is None else now
    try:
        active = _active_sessions()
        live = _live_sessions(executable)
        candidates = sorted(session for session in active - live
                            if _owned_and_old(directory, session, observed_now))[:MAX_CLEANUP]
        result['status'] = 'clean'
        for session in candidates:
            # Recheck owner and log freshness immediately before the scoped stop.
            if session in _live_sessions(executable) or not _owned_and_old(directory, session, time.time() if now is None else now):
                continue
            stopped = _run([str(executable), '--session_name', session, '--terminate_existing_session'])
            absent = session not in _active_sessions()
            result['actions'].append({'session': session, 'exit_code': stopped.returncode,
                                      'removal_verified': stopped.returncode == 0 and absent})
        if result['actions']:
            result['status'] = 'cleaned' if all(row['removal_verified'] for row in result['actions']) else 'incomplete'
    except (OSError, psutil.Error, subprocess.TimeoutExpired) as exc:
        result['status'] = 'unavailable'
        result['error_type'] = type(exc).__name__
    return result
