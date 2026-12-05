"""Bounded, local-only flight recorder. Observations are not automatic diagnoses."""
from collections import deque
from datetime import datetime
import ctypes
import ipaddress
import json
import math
import os
from pathlib import Path
import statistics
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid

import psutil

from . import store
from .frame_capture import FrameCapture, SOURCE, frame_statistics
from .gmod_runtime import image_architecture, error_counts
from .optimization_ledger import OptimizationLedger
from .capture_recovery import CaptureRecovery, REVISION, recent_workshop_context
from .system_metrics import ThreadMeter


def iso(epoch):
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec='milliseconds')


def finite(value, maximum=100000):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= maximum


def window_health(pid):
    """Read focus and Windows hung-window state; never send input or kill a process."""
    if sys.platform != 'win32':
        return {'foreground': None, 'not_responding': None}
    from ctypes import wintypes as wt
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.GetForegroundWindow.restype = wt.HWND
    user.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user.IsWindowVisible.argtypes = [wt.HWND]
    user.IsHungAppWindow.argtypes = [wt.HWND]
    foreground_pid = wt.DWORD()
    user.GetWindowThreadProcessId(user.GetForegroundWindow(), ctypes.byref(foreground_pid))
    hung = []
    callback_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def collect(hwnd, _):
        owner = wt.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(hwnd):
            hung.append(bool(user.IsHungAppWindow(hwnd)))
        return True
    user.EnumWindows.argtypes = [callback_type, wt.LPARAM]
    user.EnumWindows(callback_type(collect), 0)
    return {'foreground': foreground_pid.value == pid,
            'not_responding': any(hung) if hung else None}


class IncidentDetector:
    """One fixed 15s-before/15s-after window; repeated triggers do not extend it."""
    def __init__(self, target_fps=60):
        self.target_fps = store.validate_target_fps(target_fps)
        self.buffer = deque(maxlen=64)
        self.pending = None
        self.cooldown_until = 0
        self.below_fps_cooldown_until = 0

    def add(self, sample, manual=False):
        now = sample['monotonic']
        prior = [x for x in self.buffer if now-x['monotonic'] <= 15]
        self.buffer.append(sample)
        reasons = []
        if manual:
            reasons.append('user_marked_stutter')
        if sample.get('not_responding') is True:
            reasons.append('window_not_responding')
        # Foreground changes and loading screens must remain visible in evidence.
        # Do not flag a normal background FPS cap as a gameplay regression.
        if sample.get('foreground') is True:
            baseline = [x['frame_time_ms'] for x in prior
                        if x.get('foreground') is True and finite(x.get('frame_time_ms'))]
            threshold = max(50, statistics.median(baseline)*3) if baseline else 50
            p99_spike = finite(sample.get('frame_time_p99_ms')) and sample['frame_time_p99_ms'] > threshold
            max_threshold = (
                max(threshold, 100)
                if (finite(sample.get('avg_fps')) and sample['avg_fps'] >= max(self.target_fps * 1.25, 90))
                else threshold
            )
            max_spike = finite(sample.get('max_frame_time_ms')) and sample['max_frame_time_ms'] > max_threshold
            if p99_spike or max_spike:
                reasons.append('frame_time_spike')
            if sample.get('frame_source_active') and sample.get('no_frame_seconds', 0) >= 2:
                reasons.append('no_recent_present_events')
            fps_baseline = [x['avg_fps'] for x in prior if x.get('foreground') is True and finite(x.get('avg_fps'))]
            if len(fps_baseline) >= 5 and finite(sample.get('avg_fps')):
                base_fps = statistics.median(fps_baseline)
                if base_fps >= 30 and sample['avg_fps'] < base_fps*.5:
                    reasons.append('fps_drop')
            last_three = prior[-2:]+[sample]
            if (
                now >= self.below_fps_cooldown_until
                and len(last_three) == 3
                and all(x.get('foreground') is True and finite(x.get('avg_fps')) and x['avg_fps'] < self.target_fps*.9 for x in last_three)
            ):
                reasons.append('below_fps_target')
        for field in ('game_ping_ms', 'icmp_ms'):
            previous = [x[field] for x in prior if finite(x.get(field))]
            if len(previous) >= 5 and finite(sample.get(field)):
                base = statistics.median(previous)
                if sample[field] >= max(base+30, base*1.5):
                    reasons.append(field+'_spike')
        if sample.get('icmp_status') == 'no_reply' and sum(x.get('icmp_status') == 'no_reply' for x in prior[-2:]) == 2:
            reasons.append('icmp_no_reply')
        if self.pending:
            self.pending['samples'].append(sample)
            self.pending['triggers'] = sorted(set(self.pending['triggers']) | set(reasons))
            if now >= self.pending['trigger_monotonic']+15:
                result = self.pending
                self.pending = None
                self.cooldown_until = now+30
                if 'below_fps_target' in result['triggers']:
                    self.below_fps_cooldown_until = now + 300
                return result
        elif reasons and (manual or now >= self.cooldown_until):
            self.pending = {'trigger_monotonic': now, 'trigger_time': sample['timestamp'],
                            'samples': prior+[sample], 'triggers': reasons}
        return None

    def finish(self):
        result, self.pending = self.pending, None
        if result:
            result['interrupted'] = True
        return result


class GameSampler:
    def __init__(self, pid, icmp_target='', game_path=None):
        self.process = psutil.Process(pid)
        self.created = self.process.create_time()
        self.self_process = psutil.Process()
        self.process.cpu_percent(); self.self_process.cpu_percent(); psutil.cpu_percent()
        self.thread_meter = ThreadMeter(self.process)
        self.thread_meter.sample()
        self.icmp_target = str(ipaddress.ip_address(icmp_target)) if icmp_target else ''
        self.game_path = Path(game_path) if game_path else None
        try:
            self.image_bits = image_architecture(self.process.exe())
        except psutil.Error:
            self.image_bits = None
        self.console_offset = None
        self.reclaimer_log_offset = None
        self._reclaimer_rtt_ms = None
        self._reclaimer_loss_in = None
        self._reclaimer_loss_out = None
        self._reclaimer_last_update = 0.0
        self.server_addr = None  # (ip, port) discovered from console.log or active network connections
        self._last_net_scan_at = 0.0
        self._last_server_icmp_at = 0.0
        self._last_server_icmp_ms = None
        self._last_a2s_at = 0.0
        self._last_a2s_ms = None
        self._last_a2s_status = 'unavailable'
        self.last_io = None
        self.last_disk = None
        self.last_faults = None
        self.last_time = time.monotonic()

    def _is_source_engine(self) -> bool:
        """Valve Source Engine games support A2S UDP queries on their server ports."""
        try:
            name = (self.process.name() or '').lower()
        except psutil.Error:
            return False
        if name in ('gmod.exe', 'gmod_win64.exe', 'hl2.exe', 'srcds.exe'):
            return True
        if self.game_path and ((self.game_path / 'garrysmod').is_dir() or (self.game_path / 'hl2').is_dir()):
            return True
        return False

    def _is_reclaimer_or_reach(self) -> bool:
        try:
            name = (self.process.name() or '').lower()
        except psutil.Error:
            return False
        return (
            'reclaimer' in name
            or 'reach renaissance' in name
            or name in ('mcc-win64-shipping.exe',)
        )

    def _find_reclaimer_client_log(self) -> Optional[Path]:
        from .reclaimer_health import find_log, profile_path
        profiles = [profile_path()]
        if self.game_path:
            profiles += [self.game_path, self.game_path / 'Local']
        candidates = [p for profile in profiles if (p := find_log(profile, self.created))]
        return max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None

    def _sample_reclaimer_log(self, now: float) -> Optional[dict]:
        from .reclaimer_health import ReclaimerLogReader, audio_configuration, profile_path, summarize_audio
        if not hasattr(self, '_reclaimer_reader'):
            self._reclaimer_reader = ReclaimerLogReader()
        path = self._find_reclaimer_client_log()
        state = self._reclaimer_reader.read(path)
        config = audio_configuration(path.parent.parent if path else profile_path())
        result = {'reclaimer_audio_counts': state['counts'],
                  'reclaimer_audio_summary': summarize_audio(state, config),
                  'reclaimer_log_status': state['status']}
        if state['peer']:
            peer = state['peer']
            result.update(game_ping_ms=peer['rtt_ms'],
                          game_ping_source='Project Reclaimer native peer RTT',
                          packet_loss_in_pct=peer['loss_in_pct'],
                          packet_loss_out_pct=peer['loss_out_pct'],
                          server_endpoint=peer['endpoint'])
            host, port = peer['endpoint'].rsplit(':', 1)
            self.server_addr = (host, int(port))
            self._reclaimer_rtt_ms = peer['rtt_ms']
        else:
            self._reclaimer_rtt_ms = None
        return result

    def _discover_server_from_net(self) -> None:
        """Locate active external game server IP from process network connections."""
        if self._is_reclaimer_or_reach() and self._reclaimer_rtt_ms is not None:
            return
        try:
            for c in self.process.net_connections(kind='inet'):
                if c.raddr:
                    rip = getattr(c.raddr, 'ip', None) or (c.raddr[0] if isinstance(c.raddr, tuple) else None)
                    rport = getattr(c.raddr, 'port', None) or (c.raddr[1] if isinstance(c.raddr, tuple) and len(c.raddr) > 1 else None)
                    if not rip:
                        continue
                    if rip.startswith(('127.', '192.168.', '10.', '172.16.', '169.254.', '0.')) or rip == '::1':
                        continue
                    if c.status in ('ESTABLISHED', 'NONE'):
                        self.server_addr = (str(rip), int(rport or 0))
                        return
        except Exception:
            pass

    def _probe_server_icmp(self, ip: str, now: float) -> Optional[float]:
        """Measure round-trip ICMP latency to the game server, cached for 2 seconds."""
        if self._is_reclaimer_or_reach():
            # Never send ICMP pings to Project Reclaimer or sensitive game servers
            return None
        if now - self._last_server_icmp_at < 2.0 and self._last_server_icmp_at > 0:
            return self._last_server_icmp_ms
        self._last_server_icmp_at = now
        try:
            from .benchmark import measure_ping
            self._last_server_icmp_ms = measure_ping(ip, timeout_ms=350)
        except Exception:
            self._last_server_icmp_ms = None
        return self._last_server_icmp_ms

    def _discover_server_from_text(self, text: str) -> None:
        import re
        for m in re.finditer(r'(?:Connecting|Connected) to (\d+\.\d+\.\d+\.\d+):(\d+)', text, re.I):
            try:
                ip = str(ipaddress.IPv4Address(m.group(1)))
                port = int(m.group(2))
                if 1 <= port <= 65535 and not ip.startswith('127.'):
                    self.server_addr = (ip, port)
            except ValueError:
                pass

    def _initial_console_server_scan(self, console: Path, size: int) -> None:
        chunk = 4 * 1024 * 1024
        pos = size
        while pos > 0 and self.server_addr is None:
            read_from = max(0, pos - chunk)
            with console.open('rb') as stream:
                stream.seek(read_from)
                data = stream.read(pos - read_from + 256).decode('utf-8', errors='replace')
            self._discover_server_from_text(data)
            if self.server_addr is not None or read_from == 0:
                break
            pos = read_from

    def _probe_a2s_ping(self, now: float):
        if not self._is_source_engine():
            # ABSOLUTELY NEVER send UDP query packets to non-Source games!
            return None, 'disabled_non_source'
        if not self.server_addr:
            return None, 'unavailable'
        if now - self._last_a2s_at < 2.0 and self._last_a2s_at > 0:
            return self._last_a2s_ms, self._last_a2s_status
        self._last_a2s_at = now
        import socket
        ip, port = self.server_addr
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.45)
        t0 = time.perf_counter()
        try:
            sock.sendto(b'\xff\xff\xff\xffTSource Engine Query\x00', (ip, port))
            data, _ = sock.recvfrom(4096)
            if data and len(data) >= 5:
                self._last_a2s_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                self._last_a2s_status = 'reply'
            else:
                self._last_a2s_ms = None
                self._last_a2s_status = 'no_reply'
        except OSError:
            self._last_a2s_ms = None
            self._last_a2s_status = 'no_reply'
        finally:
            sock.close()
        return self._last_a2s_ms, self._last_a2s_status

    def sample(self):
        if not self.process.is_running() or self.process.create_time() != self.created:
            raise psutil.NoSuchProcess(self.process.pid)
        now = time.monotonic()
        memory = self.process.memory_info()
        vm = psutil.virtual_memory()
        counters = psutil.net_io_counters()
        previous = self.last_io
        dt = max(.001, now-self.last_time)
        self.last_io, self.last_time = counters, now
        disk = psutil.disk_io_counters()
        faults = getattr(memory, 'num_page_faults', None)
        busiest_thread_pct, game_thread_count = self.thread_meter.sample()
        logical_procs = max(1, psutil.cpu_count(logical=True) or 12)
        raw_game_cpu = float(self.process.cpu_percent() or 0.0)
        game_cpu_total_pct = round(min(100.0, max(0.0, raw_game_cpu / logical_procs)), 1)
        result = {'timestamp': iso(time.time()), 'monotonic': now,
                  'game_pid': self.process.pid, 'game_started': self.created,
                  'logical_processors': logical_procs,
                  'physical_cores': psutil.cpu_count(logical=False),
                  'game_cpu_percent_one_core': raw_game_cpu,
                  'game_cpu_total_pct': game_cpu_total_pct,
                  'busiest_thread_cpu_pct': busiest_thread_pct,
                  'game_thread_count': game_thread_count,
                  'optimizer_process_cpu_percent_one_core': self.self_process.cpu_percent(),
                  'cpu_util_pct': psutil.cpu_percent(), 'ram_free_mb': round(vm.available/2**20),
                  'game_working_set_mb': round(memory.rss/2**20),
                  'game_private_mb': round(getattr(memory, 'private', memory.vms)/2**20),
                  'game_virtual_mb': round(memory.vms/2**20), 'game_image_bits': self.image_bits,
                  'net_up_kb_s': round((counters.bytes_sent-previous.bytes_sent)/dt/1024, 1) if previous else None,
                  'net_down_kb_s': round((counters.bytes_recv-previous.bytes_recv)/dt/1024, 1) if previous else None,
                  'game_ping_ms': None, 'game_ping_source': 'unavailable',
                  'icmp_ms': None, 'icmp_status': 'disabled', 'lua_error_lines': 0, 'console_error_counts': {},
                  **window_health(self.process.pid)}
        result.update(
            disk_read_mb_s=(disk.read_bytes-self.last_disk.read_bytes)/dt/2**20 if disk and self.last_disk else None,
            disk_write_mb_s=(disk.write_bytes-self.last_disk.write_bytes)/dt/2**20 if disk and self.last_disk else None,
            game_page_faults_per_sec=max(0, faults-self.last_faults)/dt if faults is not None and self.last_faults is not None else None,
        )
        self.last_disk, self.last_faults = disk, faults
        if self.game_path:
            ping_file = self.game_path/'garrysmod/data/pcoptimizer/latency.json'
            try:
                if ping_file.stat().st_size <= 4096 and time.time()-ping_file.stat().st_mtime <= 3:
                    data = json.loads(ping_file.read_text(encoding='utf-8'))
                    if isinstance(data, dict) and finite(data.get('ping_ms')) and type(data.get('epoch')) in (int, float) and abs(time.time()-data['epoch']) <= 3:
                        result.update(game_ping_ms=data['ping_ms'], game_ping_source='GMod Player:Ping (scoreboard latency)')
            except (OSError, ValueError, TypeError):
                pass
            console = self.game_path/'garrysmod/console.log'
            try:
                size = console.stat().st_size
                if self.console_offset is None:
                    self._initial_console_server_scan(console, size)
                elif size > self.console_offset:
                    with console.open('rb') as stream:
                        stream.seek(max(self.console_offset, size-65536))
                        raw_bytes = stream.read(65536)
                    decoded = raw_bytes.decode('utf-8', errors='replace')
                    self._discover_server_from_text(decoded)
                    result['console_error_counts'] = error_counts(decoded.lower())
                    result['lua_error_lines'] = result['console_error_counts'].get('lua_error',0)
                self.console_offset = size
            except OSError:
                pass

        if self._is_reclaimer_or_reach():
            rec_telemetry = self._sample_reclaimer_log(now)
            if rec_telemetry:
                result.update(rec_telemetry)
                if result.get('game_ping_ms') is not None:
                    result['server_probe_status'] = 'reply'

        if now - self._last_net_scan_at >= 4.0 or self._last_net_scan_at == 0.0:
            self._last_net_scan_at = now
            if not self._is_reclaimer_or_reach():
                self._discover_server_from_net()

        if self.server_addr:
            ip, port = self.server_addr
            result['server_endpoint'] = f'{ip}:{port}' if port else ip
            if result['game_ping_ms'] is None:
                if self._is_source_engine():
                    a2s_ms, a2s_status = self._probe_a2s_ping(now)
                    if a2s_ms is not None:
                        result['server_probe_status'] = a2s_status
                        result.update(game_ping_ms=a2s_ms, game_ping_source=f'Source UDP A2S ({ip}:{port})')
                    else:
                        srv_icmp = self._probe_server_icmp(ip, now)
                        if srv_icmp is not None:
                            result['server_probe_status'] = 'reply'
                            result.update(game_ping_ms=srv_icmp, game_ping_source=f'Game Server Ping ({ip})')
                        else:
                            result['server_probe_status'] = 'icmp_unresponsive'
                elif not self._is_reclaimer_or_reach():
                    # Non-Source games: strictly passive or ICMP ping only; NEVER send UDP packets to the game port!
                    srv_icmp = self._probe_server_icmp(ip, now)
                    if srv_icmp is not None:
                        result['server_probe_status'] = 'reply'
                        result.update(game_ping_ms=srv_icmp, game_ping_source=f'Game Server Ping ({ip})')
                    else:
                        result['server_probe_status'] = 'icmp_unresponsive'
            else:
                if 'server_probe_status' not in result:
                    result['server_probe_status'] = 'reply'

        if self.icmp_target:
            from .benchmark import measure_ping
            value = measure_ping(self.icmp_target, timeout_ms=500)
            result.update(icmp_ms=value, icmp_status='reply' if value is not None else 'no_reply')
        elif result.get('icmp_ms') is None:
            try:
                from . import perf_journal
                latest = getattr(perf_journal, 'LATEST', None) or {}
                if not latest:
                    latest = perf_journal.latest_sample() or {}
                route = latest.get('links', {}).get('default_ipv4_route', {})
                ref = route.get('probes', {}).get('reference', {})
                if ref.get('status') == 'reply' and finite(ref.get('rtt_ms')):
                    result.update(icmp_ms=ref['rtt_ms'], icmp_status='reply')
            except Exception:
                pass
        return result


def incident_record(event, capture, game_name, pid, icmp_target='', target_fps=60):
    start, end = event['trigger_monotonic']-15, event['trigger_monotonic']+15
    chain, frames = capture.timeline(start, end)
    stats = frame_statistics([ms for _, ms in frames])
    samples = event['samples']
    game_pings = [s['game_ping_ms'] for s in samples if finite(s.get('game_ping_ms'))]
    icmp_pings = [s['icmp_ms'] for s in samples if finite(s.get('icmp_ms'))]
    pings = game_pings or icmp_pings
    actual = samples[-1]['monotonic']-samples[0]['monotonic'] if samples else 0
    return {**stats, 'session_id': uuid.uuid4().hex[:8], 'session_name': 'RCA: '+', '.join(event['triggers']),
            'recording_mode': 'lite_incident', 'rca_status': 'needs_review', 'ai_review_required': True, 'target_fps': target_fps,
            'game_name': game_name, 'game_pid': pid, 'date': event['trigger_time'],
            'window_owner': {'application': game_name, 'pid': pid},
            'hang_safety': 'A Windows End Process action terminates the identified owning application. It is not a system restart control. Do not use it before preserving evidence unless the application must be closed.',
            'start_time_iso': samples[0]['timestamp'], 'end_time_iso': samples[-1]['timestamp'],
            'trigger_time': event['trigger_time'], 'trigger_reasons': event['triggers'],
            'duration_sec': round(actual, 2), 'requested_window_seconds': 30,
            'pre_trigger_seconds': round(event['trigger_monotonic']-samples[0]['monotonic'], 2),
            'post_trigger_seconds': round(samples[-1]['monotonic']-event['trigger_monotonic'], 2),
            'window_complete': actual >= 29 and not event.get('interrupted', False),
            'fps_source': SOURCE if frames else 'unavailable', 'fps_status': 'measured' if frames else capture.error or 'No frame events recorded in this incident window',
            'swap_chain': chain, 'raw_frame_file': None,
            'frame_timing_alignment': 'Reader receipt time; frame durations are PresentMon measurements. Buffering can delay receipt.',
            'frame_intervals': [{'relative_seconds': round(t-event['trigger_monotonic'], 4), 'ms': ms} for t, ms in frames],
            'samples': samples, 'sample_count': len(samples),
            'avg_ping_ms': round(statistics.mean(pings), 2) if pings else None,
            'ping_source': 'GMod scoreboard' if game_pings else 'ICMP reference' if icmp_pings else 'unavailable',
            'icmp_target': icmp_target or None,
            'icmp_no_reply_count': sum(s.get('icmp_status') == 'no_reply' for s in samples),
            'icmp_jitter_ms': round(statistics.mean(abs(b-a) for a,b in zip(icmp_pings,icmp_pings[1:])),2) if len(icmp_pings)>1 else None,
            'analysis': 'Correlated observations only. Check foreground/loading state, Lua errors, memory and independent network evidence before selecting a fix. Page faults include soft faults; system disk traffic is not attributed to the game. ICMP no-reply is not proof of game packet loss.',
            'benchmark_context': 'Automatically triggered incident; scene and settings not controlled.'}


class LiteMonitor:
    def __init__(self, pid, icmp_target='', game_path=None, elevated=False, target_fps=60, allow_without_frames=False):
        self.sampler = GameSampler(pid, icmp_target, game_path)
        self.capture = FrameCapture(pid, rolling_seconds=45)
        self.game_name = self.sampler.process.name()
        self.detector = IncidentDetector(target_fps)
        from .perf_overlay import PerfWarningEvaluator
        self.warning_evaluator = PerfWarningEvaluator(target_fps)
        self.elevated = elevated
        self.allow_without_frames = allow_without_frames
        self._heartbeat_at = 0.0
        self.stop_event = threading.Event()
        self.mark_event = threading.Event()
        self.status = 'Ready'
        self.saved_count = 0
        self.thread = None
        self.last_frame = time.monotonic()
        self.latest_sample = {}
        self.recovery = CaptureRecovery()
        self.capture_recovery_status = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        if self.stop_event.is_set():
            raise RuntimeError('Create a new recorder after stopping.')
        started = self.capture.start_elevated() if self.elevated else self.capture.start()
        if not started:
            self.status = self.capture.error or 'Frame capture could not start'
            if not self.allow_without_frames:
                raise RuntimeError(self.status)
        self.thread = threading.Thread(target=self._run, daemon=True, name='LiteIncidentRecorder')
        self.thread.start()

    def _save(self, event):
        record = incident_record(event, self.capture, self.game_name, self.sampler.process.pid, self.sampler.icmp_target, self.detector.target_fps)
        if self.game_name.lower() in ('gmod.exe', 'gmod_win64.exe', 'hl2.exe'):
            record['workshop_events'] = recent_workshop_context(
                datetime.fromisoformat(record['start_time_iso']).timestamp(),
                datetime.fromisoformat(record['end_time_iso']).timestamp())
        record['capture_revision'] = REVISION
        record['capture_recovery'] = self.capture_recovery_status
        folder = store.SETTINGS_FILE.parent/'incidents'
        path = folder/(record['session_id']+'.json')
        store._atomic_write(path, record)
        record['incident_file'] = str(path)
        # Full frame arrays remain in the bounded incident file, not the table index.
        record.pop('frame_intervals')
        if not store.append_benchmark(record):
            raise OSError('Incident file saved, but Benchmark History could not be updated')
        if 'window_not_responding' in event['triggers']:
            try:
                OptimizationLedger().record_note(
                    self.game_name, 'needs_attention',
                    f'{self.game_name} owned the window observed as not responding.',
                    ['The incident file contains the owner PID, timing, frames, and resource evidence.',
                     'End Process terminates that owning application. It is not a Windows restart control.',
                     'A hang observation alone does not establish the underlying cause.'])
            except (OSError, ValueError, TypeError) as exc:
                self.status = 'Incident saved; optimization ledger unavailable: ' + type(exc).__name__
        # Preserve incident evidence until the user explicitly removes it.
        self.saved_count += 1

    def _recover_capture(self, sample, stats, now):
        # Manual elevated workers must never produce an automatic UAC request.
        if not self.allow_without_frames or self.elevated:
            return
        reason = self.recovery.reason(sample, stats, self.capture.is_running(), now)
        if not reason:
            return
        self.recovery.attempted(now)
        pending = self.detector.finish()
        if pending:
            self._save(pending)
        old = self.capture
        # Only our owned capture worker is stopped. The game remains untouched.
        try:
            old.stop()
        except Exception as exc:
            self.capture_recovery_status = {
                'time':iso(time.time()), 'reason':reason, 'worker_started':False,
                'frames_verified':False, 'error':'Worker stop failed: '+type(exc).__name__}
            return
        new = FrameCapture(self.sampler.process.pid, executable=old.executable,
                           output_dir=old.output_dir, rolling_seconds=45)
        self.capture = new
        started = new.start()
        self.capture_recovery_status = {
            'time':iso(time.time()), 'reason':reason, 'worker_started':started,
            'frames_verified':False, 'old_session':old.session, 'new_session':new.session,
            'error':new.error if not started else None,
            'attempts_last_hour':len(self.recovery.attempts)}
        # Never merge frame intervals across capture sessions.
        self.detector.buffer.clear()
        store._atomic_write(store.DATA_DIR/'gmod-capture-recovery.json', self.capture_recovery_status)

    def _run(self):
        try:
            while not self.stop_event.is_set():
                if not self.capture.is_running() and not self.allow_without_frames:
                    self.status = 'Recorder stopped: ' + (self.capture.error or 'Frame source ended')
                    self.latest_sample = {}
                    break
                started = time.monotonic()
                sample = self.sampler.sample()
                from .game_health import journal_attribution
                sample["system_context"] = journal_attribution()
                stats = self.capture.snapshot(live=True)
                if (self.capture_recovery_status and not self.capture_recovery_status.get('frames_verified')
                        and stats.get('fps_source') == SOURCE):
                    self.capture_recovery_status['frames_verified'] = True
                    self.capture_recovery_status['frames_verified_at'] = iso(time.time())
                    store._atomic_write(store.DATA_DIR/'gmod-capture-recovery.json', self.capture_recovery_status)
                sample.update({k:stats.get(k) for k in ('avg_fps','frame_time_ms','frame_time_p99_ms','max_frame_time_ms','one_percent_low_fps','fps_source')})
                age = stats.get('last_frame_age_seconds')
                sample['frame_source_active'] = self.capture.is_running() and age is not None and age < 30
                sample['frame_capture_status'] = ('measured' if stats.get('fps_source') == SOURCE else
                    'events_stale' if age is not None and age >= 30 else 'frames_unavailable')
                sample['no_frame_seconds'] = stats.get('last_frame_age_seconds') or 0
                self.latest_sample = sample
                warn_state = self.warning_evaluator.evaluate(sample, getattr(self, 'game_name', 'game.exe'), self.sampler.process.pid) if hasattr(self, 'warning_evaluator') else {}
                event = self.detector.add(sample, manual=self.mark_event.is_set())
                self.mark_event.clear()
                if event:
                    self._save(event)
                self.status = ('Collecting 15 seconds after trigger' if self.detector.pending else 'Armed')+' | '+stats.get('fps_status','')+f' | {self.saved_count} incidents saved'
                if time.monotonic() >= self._heartbeat_at:
                    self._heartbeat_at = time.monotonic() + 2
                    hb_payload = {
                        'time': iso(time.time()), 'controller_pid': __import__('os').getpid(), 'active': True,
                        'game_name': self.game_name,
                        'game_pid': self.sampler.process.pid, 'game_started': self.sampler.created,
                        'status': self.status, 'saved_count': self.saved_count,
                        'fps_source': sample.get('fps_source'), 'avg_fps': sample.get('avg_fps'),
                        'one_percent_low_fps': sample.get('one_percent_low_fps'),
                        'frame_time_ms': sample.get('frame_time_ms'),
                        'frame_time_p99_ms': sample.get('frame_time_p99_ms'),
                        'max_frame_time_ms': sample.get('max_frame_time_ms'),
                        'game_ping_ms': sample.get('game_ping_ms'),
                        'game_ping_source': sample.get('game_ping_source'),
                        'icmp_ms': sample.get('icmp_ms'),
                        'server_endpoint': sample.get('server_endpoint'),
                        'ram_free_mb': sample.get('ram_free_mb'),
                        'game_cpu_percent_one_core': sample.get('game_cpu_percent_one_core'),
                        'game_cpu_total_pct': sample.get('game_cpu_total_pct'),
                        'busiest_thread_cpu_pct': sample.get('busiest_thread_cpu_pct'),
                        'game_thread_count': sample.get('game_thread_count'),
                        'physical_cores': sample.get('physical_cores'),
                        'logical_processors': sample.get('logical_processors'),
                        'game_working_set_mb': sample.get('game_working_set_mb'),
                        'perf_warning': warn_state,
                        'frame_capture_running': self.capture.is_running(),
                        'last_frame_age_seconds': stats.get('last_frame_age_seconds'),
                        'window_not_responding': sample.get('not_responding'),
                        'capture_revision': REVISION,
                        'trace_cleanup': stats.get('trace_cleanup'),
                        'capture_recovery': self.capture_recovery_status,
                        'frame_capture_status': sample.get('frame_capture_status'),
                        'system_context': sample.get('system_context')}
                    store._atomic_write(store.DATA_DIR / 'gmod-incident-recorder.json', hb_payload)
                    store._atomic_write(store.DATA_DIR / 'game-incident-recorder.json', hb_payload)
                self._recover_capture(sample, stats, started)
                self.stop_event.wait(max(.05, 1-(time.monotonic()-started)))
        except psutil.NoSuchProcess:
            self.status = 'Game closed; recorder stopped'
        except Exception as exc:
            self.status = 'Recorder stopped: '+type(exc).__name__
        finally:
            if hasattr(self, 'warning_evaluator'):
                try:
                    self.warning_evaluator.clear()
                except Exception:
                    pass
            pending = self.detector.finish()
            if pending:
                try:
                    self._save(pending)
                except OSError:
                    self.status = 'Could not save incident: storage error'
            self.capture.stop()
            try:
                fin_payload = {
                    'time': iso(time.time()), 'controller_pid': __import__('os').getpid(),
                    'active': False, 'game_pid': self.sampler.process.pid, 'status': self.status}
                store._atomic_write(store.DATA_DIR / 'gmod-incident-recorder.json', fin_payload)
                store._atomic_write(store.DATA_DIR / 'game-incident-recorder.json', fin_payload)
            except OSError:
                pass
            if self.stop_event.is_set() and not self.status.startswith('Recorder stopped:'):
                self.status = f'Stopped | {self.saved_count} incidents saved'

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=10)
