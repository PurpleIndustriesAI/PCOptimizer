"""Bounded GMod diagnostics outside the game, without injection or elevation.

Watch real console output and Steam download results. Do not interpret an old
log as evidence of today's session, and never delete an archive held by GMod.
"""
from collections import Counter
from datetime import datetime, timezone
import html
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import threading
import time

import psutil
from . import steam_library, store, gmod_repair

log = logging.getLogger(__name__)
LIMIT = 128 * 1024
INTERVAL = 30
PATTERNS = {
    'connection_challenge_rejected': re.compile(r'^(?:(?:Disconnect|Disconnected):\s*)?Bad challenge\.(?: Try again\.)?$', re.I),
    'missing_lua_include': re.compile(r"^Couldn't include file '[^'\r\n]{1,180}' - File not found or is empty", re.I),
    'deprecated_api': re.compile(r'^\[DEPRECATION WARNING\].*AccessorFuncDT', re.I),
    'invalid_callback': re.compile(r"^(?:\[ERROR\]\s*)?(?:(?:lua|gamemodes)/[^\r\n:]{1,200}:\d+:\s*)?bad argument #3 to 'Add' \(function expected, got string\)", re.I),
    'invalid_entity': re.compile(r'^(?:\[ERROR\]\s*)?(?:lua|gamemodes)/[^\r\n:]{1,200}:\d+: Tried to use a NULL entity', re.I),
    'missing_json_input': re.compile(r"^(?:\[ERROR\]\s*)?(?:lua|gamemodes)/[^\r\n:]{1,200}:\d+: bad argument #1 to 'JSONToTable' \(string expected, got nil\)", re.I),
    'other_lua_error': re.compile(r'^\[(?:ERROR|Lua Error)\]', re.I),
    'missing_model_or_material': re.compile(r'^(?:Error loading model|CModelLoader::|CMaterial::PrecacheVars: error loading VMT)', re.I),
    'missing_texture': re.compile(r'^(?:Error loading (?:texture|material)|Failed to load (?:model|texture|material)|Unable to load (?:model|texture|material)|MDLCache: Failed load of)', re.I),
    'material_definition': re.compile(r'^Error! (?:Variable|Flag) .+ is multiply defined in material ', re.I),
    'missing_particle': re.compile(r'^(?:Particles: Missing |Attemp[t]?ed to precache unknown particle system )', re.I),
    'entity_dependency': re.compile(r'^ERROR: Trying to derive entity .+ from non existant entity ', re.I),
    'texture_creation_error': re.compile(r'^ShaderAPIDX8::CreateD3DTexture: D3DERR_', re.I),
}
ADVICE = {
    'connection_challenge_rejected': 'The connection challenge was rejected. Once the game responds, retry joining once. This message does not establish file corruption and does not justify cache deletion or network resets.',
    'missing_lua_include': 'An addon includes a file that is missing or empty. Check that addon and its dependencies. This alone does not prove archive corruption.',
    'deprecated_api': 'An addon uses an older API. This is a compatibility warning, not proof of a crash.',
    'invalid_callback': 'Addon code passes text where concommand.Add expects a function. The addon author must correct that call.',
    'invalid_entity': 'Addon code uses an entity that no longer exists. Its author must check validity before accessing it.',
    'missing_json_input': 'Addon code passes no JSON text to the decoder. Its author must handle missing input.',
    'other_lua_error': 'A Lua error was recorded. Use the game error panel to identify the owning addon.',
    'missing_model_or_material': 'The engine reported missing content. Check the server content requirements and Steam download results.',
    'missing_texture': 'The engine could not load a named model, texture or material. Steam can verify installed files; addon dependencies or server downloads may still need attention.',
    'material_definition': 'A material defines the same property more than once. Identify its addon; this warning alone does not prove the cause of a visual failure.',
    'missing_particle': 'A particle effect file or definition is missing. Check the addon dependencies and server content list.',
    'entity_dependency': 'An addon entity depends on a base entity that is unavailable. Check the owning addon and its dependencies.',
    'texture_creation_error': 'The graphics API rejected a texture creation request. Inspect the named material and graphics state before changing hardware settings.',
}
STEAM_RESULT = re.compile(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] \[AppID 4000\] Download item (\d{1,20}) result : ([A-Za-z ]{1,80})$')


def classify(text):
    """Persist fixed categories only, never arbitrary chat, console lines or URLs."""
    result = Counter()
    for line in text.splitlines():
        line = re.sub(r'^\[\d{4}-\d\d-\d\d[^\]]{0,32}\]\s*', '', line)
        line = re.sub(r'^\d\d/\d\d/\d{4} - \d\d:\d\d:\d\d:\s*', '', line)
        for name, pattern in PATTERNS.items():
            if pattern.search(line[:2048]):
                result[name] += 1
                break
    return dict(result)


def steam_results(text, now=None):
    """Most recent bounded download result per item. An OK is a download result only."""
    now = time.time() if now is None else now
    rows = {}
    for line in text.splitlines():
        match = STEAM_RESULT.match(line)
        if not match:
            continue
        try:
            epoch = datetime.strptime(match[1], '%Y-%m-%d %H:%M:%S').timestamp()
        except ValueError:
            continue
        if 0 <= now - epoch <= 6 * 3600:
            rows[match[2]] = {'item': match[2], 'result': match[3], 'time': match[1]}
    return list(rows.values())[-100:]


def tail(path, limit=LIMIT):
    with Path(path).open('rb') as stream:
        stream.seek(0, 2)
        size = stream.tell()
        start = max(0, size - limit)
        stream.seek(start)
        data = stream.read(limit)
    if start:
        data = data.partition(b'\n')[2]
    return data.decode('utf-8', 'replace')


def merge_downloads(previous, observed):
    # A log rolling over or a quiet six hour period is not a successful repair.
    # Keep unresolved results until Steam supplies a newer result for that item.
    rows = {r['item']: r for r in previous}
    for row in observed:
        old = rows.get(row['item'])
        if not old or row['time'] >= old['time']:
            rows[row['item']] = row
    return sorted(rows.values(), key=lambda row: row['time'])[-100:]


def session_lines(text, process_started):
    """Only complete lines under a current engine timestamp, including Lua stacks."""
    current = False
    rows = []
    for line in text.split('\n')[:-1]:
        stamp = re.match(r'^(\d\d/\d\d/\d{4} - \d\d:\d\d:\d\d):', line)
        if stamp:
            try:
                epoch = datetime.strptime(stamp[1], '%m/%d/%Y - %H:%M:%S').timestamp()
                current = int(process_started) <= epoch <= time.time() + 60
            except ValueError:
                current = False
        if current:
            rows.append(line)
    return '\n'.join(rows)


class ConsoleTail:
    def __init__(self):
        self.identity = None
        self.offset = 0
        self.partial = b''
        self.total = Counter()
        self.observed_write = False
        self.freshness = 'file timestamp'
        self.assets = Counter()

    def sample(self, path, process_started):
        path = Path(path)
        try:
            stat = path.stat()
        except OSError:
            return {'status': 'missing', 'new_counts': {}, 'counts': {}}
        identity = (str(path), stat.st_ino, process_started)
        reset = identity != self.identity or stat.st_size < self.offset
        initial = {}
        initial_assets = {}
        if reset:
            self.identity = identity
            # Scope the bounded existing tail by engine timestamps, then attach
            # at EOF. An mtime alone never makes historical errors current.
            self.offset = stat.st_size
            self.partial = b''
            self.total.clear()
            self.assets.clear()
            self.observed_write = False
            self.freshness = 'file timestamp'
            scoped = session_lines(tail(path), process_started)
            if scoped:
                initial = classify(scoped)
                initial_assets = gmod_repair.missing_assets(scoped)
                self.observed_write = True
                self.freshness = 'current engine timestamps'
        elif stat.st_size > self.offset:
            # Windows may retain the old modification time while the game's
            # writer handle remains open. Observed appended bytes are new evidence.
            self.observed_write = True
            self.freshness = 'observed appended bytes'
        if stat.st_mtime < process_started and not self.observed_write:
            return {'status': 'stale_before_game_start', 'new_counts': {}, 'counts': {},
                    'modified_utc': datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()}
        dropped = stat.st_size - self.offset > LIMIT
        if dropped:
            self.offset = stat.st_size - LIMIT
            self.partial = b''
        discard_first = (reset or dropped) and self.offset > 0
        with path.open('rb') as stream:
            stream.seek(self.offset)
            data = stream.read(LIMIT)
            self.offset = stream.tell()
        if discard_first:
            data = data.partition(b'\n')[2]
        data = self.partial + data
        complete, separator, self.partial = data.rpartition(b'\n')
        if not separator:
            self.partial = data[-2048:]
            complete = b''
        else:
            self.partial = self.partial[-2048:]
        new = dict(Counter(initial) + Counter(classify(complete.decode('utf-8', 'replace'))))
        for path, count in (Counter(initial_assets) + Counter(gmod_repair.missing_assets(complete.decode('utf-8', 'replace')))).items():
            if path not in self.assets and len(self.assets) >= gmod_repair.ASSET_LIMIT:
                del self.assets[next(iter(self.assets))]
            self.assets[path] += count
        self.total.update(new)
        return {'status': 'current_session_log', 'new_counts': new, 'counts': dict(self.total),
                'assets': dict(self.assets), 'asset_limit': gmod_repair.ASSET_LIMIT,
                'bytes_read_limit': LIMIT, 'skipped_older_bytes': dropped or (reset and stat.st_size > LIMIT),
                'scope': 'Current engine timestamps at attachment, then newly appended complete lines. Untimestamped older text is excluded.',
                'freshness_evidence': self.freshness,
                'modified_utc': datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()}


def active_game():
    for proc in psutil.process_iter(['pid', 'name', 'cmdline', 'exe', 'create_time']):
        info = proc.info
        if (info.get('name') or '').lower() not in ('gmod.exe', 'gmod_win64.exe', 'hl2.exe'):
            continue
        if any(a.startswith('--type=') for a in info.get('cmdline') or []):
            continue
        for folder in Path(info.get('exe') or '').parents:
            if (folder / 'garrysmod/cfg').is_dir():
                return {'pid': proc.pid, 'started': info['create_time'], 'root': folder,
                        'logging_requested': '-condebug' in (info.get('cmdline') or [])}
    return None


def build_report(console, downloads, game, now=None):
    counts = console.get('counts', {})
    blocked = [r for r in downloads if r['result'] != 'OK']
    steps = [ADVICE[key] for key in counts if key in ADVICE]
    if game and console['status'] != 'current_session_log':
        steps.insert(0, 'Console logging is enabled for this process. Waiting for verifiable current output; older text is excluded.' if game.get('logging_requested') else 'Current Lua errors are unavailable. Add -condebug in Steam launch options and restart GMod when the session is finished. Existing old errors are excluded.')
    if blocked:
        steps.append('Steam has incomplete addon updates. Leave GMod normally when ready, let Steam finish, then rejoin. Optimizer watches the results and does not move locked files or stop the game.')
    return {'time_utc': datetime.fromtimestamp(time.time() if now is None else now, timezone.utc).isoformat(),
            'game_pid': game.get('pid') if game else None, 'logging_requested': bool(game and game.get('logging_requested')),
            'console': console, 'downloads': downloads, 'blocked_updates': len(blocked), 'next_steps': steps,
            'content': gmod_repair.content_report(console),
            'limits': 'Download success does not prove addon code is correct. The monitor saves categories, counts, relative asset identifiers and numeric Workshop IDs locally. It does not read game memory or save chat, network addresses or raw console text. No server code is changed.'}


def write_reports(directory, report):
    directory = Path(directory)
    store._atomic_write(directory / 'latest.json', report)
    counts = report['console'].get('counts', {})
    chart = ''.join(f'<text x="5" y="{25+i*30}">{html.escape(k)}: {v}</text><rect x="300" y="{10+i*30}" width="{min(500, 500*v/max(1,*counts.values()))}" height="18" fill="#9966dd"/>' for i,(k,v) in enumerate(counts.items()))
    title = 'GMod automatic diagnostics'
    summary = report.get('content', {}).get('summary', '') + f" Console: {report['console']['status']}. Incomplete addon updates: {report['blocked_updates']}."
    steps = '\n'.join(f'{i+1}. {s}' for i,s in enumerate(report['next_steps'])) or 'No classified issue in the available evidence. This is not a clean bill of health.'
    details = json.dumps(report, indent=2)
    content = report.get('content', {})
    assets = content.get('assets', [])
    asset_md = '\n'.join(f'| `{row["path"]}` | {row["messages"]} |' for row in assets)
    asset_html = ''.join(f'<tr><td><code>{html.escape(row["path"])}</code></td><td>{row["messages"]}</td></tr>' for row in assets)
    markdown = f'# {title}\n\n{summary}\n\n{steps}\n\n{report["limits"]}\n\n```json\n{details}\n```\n'
    markdown += '\n## Missing content reported by the engine\n\n' + content.get('scope', '') + '\n\n| Relative asset | Messages |\n| :--- | ---: |\n' + asset_md + '\n'
    page = f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{title}</title><style>:root{{color-scheme:light dark}}body{{font:16px/1.5 system-ui;max-width:1000px;margin:auto;padding:24px}}pre{{white-space:pre-wrap;overflow-wrap:anywhere}}svg{{width:100%;fill:currentColor}}li{{margin:12px 0}}</style><h1>{title}</h1><p>{html.escape(summary)}</p><p>{html.escape(report["time_utc"])}</p><ol>'+''.join(f'<li>{html.escape(s)}</li>' for s in report['next_steps'])+f'</ol><svg role="img" aria-label="Classified Lua errors" viewBox="0 0 820 {max(50,len(counts)*30+15)}">{chart or "<text x=\"5\" y=\"25\">No current error counts available</text>"}</svg><p>{html.escape(report["limits"])}</p><details><summary>Full evidence</summary><pre>{html.escape(details)}</pre></details></html>'
    page = page.replace('<details>', '<h2>Missing content reported by the engine</h2><p>' + html.escape(content.get('scope', '')) + '</p><table style="width:100%;overflow-wrap:anywhere"><tr><th>Relative asset</th><th>Messages</th></tr>' + asset_html + '</table><details>', 1)
    for name, value in (('latest.md', markdown), ('latest.html', page)):
        temporary = directory / (name + '.tmp')
        temporary.write_text(value, encoding='utf-8')
        temporary.replace(directory / name)


def queue_validation(directory):
    """Called only for an explicit repair request, never from console contents."""
    path = Path(directory) / 'validation-request.json'
    request = {'state': 'pending', 'app_id': 4000,
               'requested_utc': datetime.now(timezone.utc).isoformat()}
    store._atomic_write(path, request)
    return request


def possible_game_running():
    """Steam maintenance waits for all recognized games, including Reclaimer."""
    from .game_booster import is_game_process
    try:
        for proc in psutil.process_iter(['name', 'exe']):
            name = (proc.info.get('name') or '').lower()
            if name.startswith('project-reclaimer-client') or is_game_process(name, proc.info.get('exe') or ''):
                return True
        return False
    except psutil.Error:
        return True


def validation_progress(request, text):
    """Read a validation and its completion from Steam, without assuming success."""
    issued = datetime.fromisoformat(request['updated_utc']).timestamp()
    started = bool(request.get('started_local'))
    progress = dict(request)
    for line in text.splitlines():
        stamp = re.match(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)$', line)
        if not stamp:
            continue
        try:
            when = datetime.strptime(stamp[1], '%Y-%m-%d %H:%M:%S').timestamp()
        except ValueError:
            continue
        if when < issued - 1:
            continue
        message = stamp[2]
        if message.startswith('Start validating appID 4000 '):
            started = True
            progress['started_local'] = stamp[1]
        if not started:
            continue
        scan = re.search(r'Validation: full scan in "[^"]*[\\/]GarrysMod" found (\d+)/(\d+) mismatching files', message)
        if scan:
            progress['base_files_checked'] = int(scan[2])
            progress['base_files_mismatched'] = int(scan[1])
        if message.startswith('AppID 4000 scheduler finished : removed from schedule (result No Error,'):
            progress['state'] = 'completed'
            progress['completed_local'] = stamp[1]
            progress['detail'] = 'Steam completed validation and its queued update work. Gameplay and server addon correctness still require a live check.'
    return progress


def service_validation(directory, game_running):
    path = Path(directory) / 'validation-request.json'
    try:
        request = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'state': 'not_requested'}
    if request.get('state') == 'requested' and request.get('app_id') == 4000:
        for root in steam_library.steam_roots():
            try:
                observed = validation_progress(request, tail(root / 'logs/content_log.txt'))
                if observed != request:
                    store._atomic_write(path, observed)
                    request = observed
            except (OSError, ValueError, KeyError):
                continue
        return request
    if request.get('app_id') != 4000 or request.get('state') != 'pending' or game_running:
        return request
    # Save before launch. A crash cannot silently dispatch the same request again.
    request['state'] = 'dispatching'
    store._atomic_write(path, request)
    try:
        steam = next(root / 'steam.exe' for root in steam_library.steam_roots()
                     if (root / 'steam.exe').is_file())
        subprocess.Popen([str(steam), 'steam://validate/4000'], shell=False,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        request['state'] = 'requested'
        request['detail'] = 'Steam validation was requested. Completion and gameplay repair remain unverified. The game was not launched.'
    except (OSError, StopIteration):
        request['state'] = 'failed'
        request['detail'] = 'Steam validation could not be requested. No automatic retry or game launch was performed.'
    request['updated_utc'] = datetime.now(timezone.utc).isoformat()
    store._atomic_write(path, request)
    return request


class GmodWatch:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory else store.DATA_DIR / 'gmod-watch'
        self.console = ConsoleTail()
        self.stop_event = threading.Event()
        self.thread = None
        self.last_signature = None
        self.downloads = []
        try:
            old = json.loads((self.directory / 'latest.json').read_text(encoding='utf-8'))
            self.downloads = [r for r in old.get('downloads', [])[-100:]
                              if isinstance(r, dict) and set(('item', 'result', 'time')) <= r.keys()
                              and str(r['item']).isdigit() and all(isinstance(r[k], str) for k in ('result', 'time'))]
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def tick(self):
        game = active_game()
        console = {'status': 'game_not_running', 'counts': {}, 'new_counts': {}}
        if game:
            console = self.console.sample(game['root'] / 'garrysmod/console.log', game['started'])
        downloads = []
        for root in steam_library.steam_roots():
            try:
                downloads.extend(steam_results(tail(root / 'logs/workshop_log.txt')))
            except OSError:
                pass
        self.downloads = merge_downloads(self.downloads, downloads)
        report = build_report(console, self.downloads, game)
        report['automatic_repair'] = gmod_repair.auto_validation(self.directory, console, game,
            store.load_settings().get('auto_repair_gmod', True))
        report['next_steps'].append(report['automatic_repair']['detail'])
        report['validation'] = service_validation(self.directory, bool(game) or possible_game_running())
        if report['validation'].get('state') == 'pending':
            report['next_steps'].append('Steam file validation is queued for after GMod exits normally. The game will not be closed or relaunched automatically.')
        elif report['validation'].get('state') == 'requested':
            report['next_steps'].append('Steam file validation was requested. Check Steam for completion before starting the next session.')
        elif report['validation'].get('state') in ('failed', 'dispatching'):
            report['next_steps'].append('Steam validation is not confirmed. Check Steam before requesting it again. Optimizer will not repeat an uncertain request.')
        write_reports(self.directory, report)
        signature = (report['game_pid'], console['status'], tuple(sorted(console.get('counts', {}).items())),
                     tuple((r['item'], r['result'], r['time']) for r in self.downloads),
                     report['validation'].get('state'))
        if signature != self.last_signature:
            self.last_signature = signature
            # Fixed slots bound retention; latest always provides a heartbeat.
            store._atomic_write(self.directory / f'incident-{(int(time.time()) // INTERVAL) % 40:02}.json', report)
            log.info('GMod diagnostics: console=%s incomplete_updates=%s', console['status'], report['blocked_updates'])
        return report

    def run(self, parent_pid=None):
        self.directory.mkdir(parents=True, exist_ok=True)
        # One writer across the GUI and the temporary companion used at install.
        with (self.directory / 'watch.lock').open('a+b') as guard:
            if os.name == 'nt':
                import msvcrt
                if guard.seek(0, 2) == 0:
                    guard.write(b'0'); guard.flush()
                guard.seek(0)
                try:
                    msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    return
            parent = psutil.Process(parent_pid) if parent_pid else None
            while not self.stop_event.is_set():
                if parent and not parent.is_running():
                    return
                try:
                    self.tick()
                except Exception:
                    log.exception('GMod automatic diagnostics failed; retrying next interval')
                self.stop_event.wait(INTERVAL)

    def start(self):
        if not self.thread or not self.thread.is_alive():
            self.thread = threading.Thread(target=self.run, daemon=True, name='GmodWatch')
            self.thread.start()
        return self


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--parent-pid', type=int)
    args = parser.parse_args()
    from .logging_config import configure_logging
    configure_logging()
    GmodWatch().run(args.parent_pid)
