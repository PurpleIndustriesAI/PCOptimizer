"""Bounded Reclaimer audio, network and exit evidence. Never record chat or sound."""
from collections import Counter, deque
from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import re
import time
import uuid
import psutil

from . import store

MAX_READ = 64 * 1024
MAX_LINE = 2048
LINE = re.compile(r'^(?:(\d\d:\d\d:\d\d\.\d{3}) )?\[(audio|host|online)\] (.*)$')
RTT = re.compile(r'^peer 0x[0-9a-fA-F]+ at ([0-9.]+):(\d+): rtt ([0-9.]+) ms(?: \(min [0-9.]+\))? loss in ([0-9.]+)% out ([0-9.]+)%')


def profile_path():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'ProjectReclaimer'


def find_log(profile, started=0):
    """Accept current timestamped logs as well as the legacy client.log name."""
    folder = Path(profile) / 'Logs'
    candidates = []
    try:
        for index, path in enumerate(folder.iterdir()):
            if index >= 512:
                break
            if not (path.name == 'client.log' or re.fullmatch(r'client-\d{4}-\d\d-\d\d_\d{6}-v[\w.]+\.log', path.name)):
                continue
            stat = path.stat()
            if stat.st_mtime >= started - 2:
                candidates.append((stat.st_mtime, path))
    except OSError:
        return None
    return max(candidates, default=(0, None), key=lambda row: row[0])[1]


def audio_configuration(profile):
    result = {'issues': [], 'settings_available': False, 'audibility': 'unverified'}
    for filename, section, keys in (
        ('settings.json', 'audio', ('master_volume', 'game_volume', 'muted', 'mute_unfocused')),
        ('Native/engine-settings.json', 'game_audio', ('volume',)),
    ):
        try:
            path = Path(profile) / filename
            if path.stat().st_size > 1024 * 1024:
                raise ValueError('Settings exceed limit')
            values = json.loads(path.read_text(encoding='utf-8-sig')).get(section, {})
            if not isinstance(values, dict):
                raise ValueError('Invalid audio settings')
            result['settings_available'] = True
            result[section] = {key: values.get(key) for key in keys}
            for key in keys:
                value = values.get(key)
                if key == 'muted' and value is True:
                    result['issues'].append('master_muted')
                if key.endswith('volume') or key == 'volume':
                    if value is None:
                        continue  # Missing key means game default, not a proven defect.
                    if type(value) not in (float, int) or not math.isfinite(value) or not 0 <= value <= 1:
                        result['issues'].append(section + '_' + key + '_invalid')
                    elif value == 0:
                        result['issues'].append(section + '_' + key + '_zero')
        except (OSError, ValueError, TypeError, AttributeError):
            result.setdefault('unavailable_files', []).append(filename)
    return result


def classify_line(line):
    """Return structured facts only. Never copy arbitrary console lines or paths."""
    if len(line) > MAX_LINE:
        return None
    match = LINE.fullmatch(line.rstrip('\r\n'))
    if not match:
        return None
    stamp, group, message = match.groups()
    row = {'log_time': stamp}
    if group == 'audio':
        bank = re.match(r'^sound bank ([\w.]+): no file of it .*: its sounds play silent$', message)
        if bank:
            return dict(row, event='missing_sound_bank', bank=bank[1][:100])
        missing = re.match(r'^sound ([\w]+) is not in bank ([\w.]+) \([\w ]+\): it plays silent$', message)
        if missing:
            return dict(row, event='missing_sound', bank=missing[2][:100])
        if message.startswith('output ') and re.search(r': \d+ ch, \d+ Hz, ', message):
            return dict(row, event='audio_output_opened')
        if re.match(r'^(?:could not|failed to|cannot) (?:open|initialize|start) (?:audio|output|device)', message, re.I):
            return dict(row, event='audio_device_error')
    elif group == 'host':
        if message == 'the game closed normally':
            return dict(row, event='normal_exit')
        if re.match(r'^(?:the )?previous .*did not (?:close|exit) normally', message, re.I):
            return dict(row, event='previous_unclean_exit')
    elif group == 'online':
        peer = RTT.match(message)
        if peer:
            return dict(row, event='peer_telemetry', endpoint=peer[1] + ':' + peer[2],
                        rtt_ms=float(peer[3]), loss_in_pct=float(peer[4]), loss_out_pct=float(peer[5]))
    return None


def line_epoch(stamp, now):
    if not stamp:
        return None
    try:
        clock = datetime.strptime(stamp, '%H:%M:%S.%f').time()
        today = datetime.fromtimestamp(now).date()
        return min((datetime.combine(today + timedelta(days=d), clock).timestamp()
                    for d in (-1, 0, 1)), key=lambda value: abs(value - now))
    except ValueError:
        return None


class ReclaimerLogReader:
    def __init__(self):
        self.identity = None
        self.offset = 0
        self.pending = b''
        self.counts = Counter()
        self.events = deque(maxlen=80)
        self.peer = None
        self.last_peer_epoch = 0
        self.skipped_bytes = 0

    def read(self, path, now=None):
        now = time.time() if now is None else now
        if path is None:
            return self.public(now, 'log_unavailable')
        path = Path(path)
        try:
            stat = path.stat()
            identity = (str(path), stat.st_ino)
            first = identity != self.identity or stat.st_size < self.offset
            if first:
                self.identity, self.offset, self.pending = identity, 0, b''
                self.counts.clear()
                self.events.clear()
                self.peer = None
                self.last_peer_epoch = 0
            start = max(self.offset, stat.st_size - MAX_READ)
            dropped = start > self.offset
            self.skipped_bytes += max(0, start - self.offset)
            with path.open('rb') as stream:
                stream.seek(start)
                data = stream.read(MAX_READ)
            self.offset = start + len(data)
            data = (b'' if dropped else self.pending) + data
            lines = data.split(b'\n')
            self.pending = lines.pop()[-MAX_LINE:]
            if dropped and lines:
                lines.pop(0)  # The first line may start in its middle.
            for raw in lines:
                row = classify_line(raw.decode('utf-8', 'replace'))
                if row is None:
                    continue
                event = row['event']
                epoch = line_epoch(row.get('log_time'), now)
                # Windows may defer a continuously open file's last write time.
                dated_today = path.name.startswith(datetime.fromtimestamp(now).strftime('client-%Y-%m-%d_'))
                fresh_file = not first or dated_today or now - stat.st_mtime <= 8
                fresh = epoch is not None and 0 <= now - epoch <= 8 and fresh_file
                if event == 'peer_telemetry':
                    if fresh and 0 <= row['rtt_ms'] <= 60000 and 0 <= row['loss_in_pct'] <= 100 and 0 <= row['loss_out_pct'] <= 100:
                        self.peer, self.last_peer_epoch = row, epoch
                    continue
                row['scope'] = 'existing_log_tail' if first else 'new_log_entry'
                row['observed_epoch'] = now
                self.counts[event] += 1
                self.events.append(row)
            return self.public(now, 'observing')
        except OSError:
            return self.public(now, 'log_unavailable')

    def public(self, now, status):
        peer = self.peer if status == 'observing' and 0 <= now - self.last_peer_epoch <= 8 else None
        return {'status': status, 'counts': dict(self.counts), 'events': list(self.events),
                'peer': peer, 'skipped_bytes': self.skipped_bytes,
                'limits': 'Bounded log observations can miss events. Missing assets affect their sounds only. Output initialization does not prove audible gameplay. Exit alone does not prove a crash.'}


def summarize_audio(state, configuration):
    counts = state.get('counts', {})
    if configuration.get('issues'):
        return 'Audio setting needs attention: ' + ', '.join(configuration['issues'])
    if counts.get('audio_device_error'):
        return 'Audio output error recorded. Check the selected output device.'
    if counts.get('missing_sound_bank') or counts.get('missing_sound'):
        return 'Missing sound assets recorded. Gameplay audibility remains unverified.'
    return 'Audio audibility unverified. No confirmed failure in the observed log.'


def restore_gameplay_volume(profile=None, directory=None, running=None):
    """Explicit repair action only, with exact backups and a closed game."""
    profile = Path(profile) if profile else profile_path()
    directory = Path(directory) if directory else store.DATA_DIR / 'reclaimer-audio-repairs'
    if running is None:
        def running():
            return any((p.info['name'] or '').lower().startswith('project-reclaimer-client')
                       for p in psutil.process_iter(['name']))
    if running():
        return {'status': 'deferred', 'summary': 'Close Reclaimer normally before repairing its settings.'}
    path = profile / 'settings.json'
    try:
        if path.stat().st_size > 1024 * 1024:
            raise ValueError('Settings exceed limit')
        original = path.read_bytes()
        data = json.loads(original.decode('utf-8-sig'))
        audio = data.get('audio')
        if not isinstance(audio, dict):
            raise ValueError('Audio settings unavailable')
        before = {key: audio.get(key) for key in ('game_volume', 'master_volume', 'muted')}
        if before == {'game_volume': 1.0, 'master_volume': 1.0, 'muted': False}:
            return {'status': 'unchanged', 'before': before,
                    'summary': 'Gameplay and master volume are already at 100 percent and unmuted. Gameplay audibility still needs verification.'}
        audio.update(game_volume=1.0, master_volume=1.0, muted=False)
        transaction = directory / uuid.uuid4().hex
        transaction.mkdir(parents=True)
        backup = transaction / 'settings.before.json'
        backup.write_bytes(original)
        temp = path.with_name(path.name + '.' + transaction.name + '.tmp')
        try:
            temp.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
            if running() or path.read_bytes() != original:
                return {'status': 'deferred', 'summary': 'Game or settings changed during repair. No settings replaced.', 'backup': str(backup)}
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
        verified = json.loads(path.read_text(encoding='utf-8'))['audio']
        if any(verified.get(k) != audio[k] for k in before):
            raise RuntimeError('Setting readback mismatch')
        return {'status': 'applied', 'before': before, 'backup': str(backup),
                'summary': 'Gameplay and master volume set to 100 percent. Relaunch normally and verify gameplay sound. No audible result is assumed.'}
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        return {'status': 'unavailable', 'summary': 'Audio repair could not complete: ' + type(exc).__name__}


def request_volume_repair():
    settings = store.load_settings()
    settings['reclaimer_audio_repair_pending'] = True
    if not store.save_settings(settings):
        return {'status': 'unavailable', 'summary': 'The audio repair request could not be saved. No repair was queued.'}
    return {'status': 'queued', 'summary': 'Gameplay volume repair queued. The controller will wait until Reclaimer is closed, save a backup and apply it once.'}


def apply_pending_repair():
    settings = store.load_settings()
    if not settings.get('reclaimer_audio_repair_pending'):
        return None
    result = restore_gameplay_volume()
    if result['status'] != 'deferred':
        # Reload settings so unrelated changes during the repair are preserved.
        settings = store.load_settings()
        settings['reclaimer_audio_repair_pending'] = False
        if not store.save_settings(settings):
            result['pending_clear_failed'] = True
            result['summary'] += ' The request could not be cleared from settings. Already correct audio settings will not be rewritten.'
    store._atomic_write(store.DATA_DIR / 'reclaimer-audio-repair.json', result)
    return result
