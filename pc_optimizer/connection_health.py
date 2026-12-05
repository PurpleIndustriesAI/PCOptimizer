"""Bounded native IPv4 probes and sanitized Steam connection evidence.

No routing, adapter, firewall, game or security settings are changed.
ICMP observations are reference measurements, not game packet loss.
"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
from datetime import datetime
import ipaddress
from pathlib import Path
import re
import socket
import statistics
import struct
import threading
import time

REFERENCES = ('1.1.1.1', '8.8.8.8')
LIMIT = 'IPv4 ICMP reference observations only. Game server latency, packet loss and crash cause are not measured.'


class NativeIPv4:
    def __init__(self):
        self.api = ctypes.WinDLL('iphlpapi', use_last_error=True)
        self.api.IcmpCreateFile.restype = wintypes.HANDLE
        self.api.IcmpCreateFile.argtypes = []
        self.api.IcmpCloseHandle.argtypes = [wintypes.HANDLE]
        self.api.IcmpCloseHandle.restype = wintypes.BOOL
        self.api.IcmpSendEcho.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
                                         wintypes.WORD, ctypes.c_void_p, ctypes.c_void_p,
                                         wintypes.DWORD, wintypes.DWORD]
        self.api.IcmpSendEcho.restype = wintypes.DWORD
        self.api.GetBestRoute.argtypes = [wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        self.api.GetBestRoute.restype = wintypes.DWORD

    @staticmethod
    def address(value):
        return struct.unpack('<I', socket.inet_aton(str(ipaddress.IPv4Address(value))))[0]

    def route(self):
        # MIB_IPFORWARDROW consists of fourteen DWORD fields.
        row = (wintypes.DWORD * 14)()
        code = self.api.GetBestRoute(self.address(REFERENCES[0]), 0, ctypes.byref(row))
        if code:
            return {'status': 'unavailable', 'error_code': int(code)}
        gateway = socket.inet_ntoa(struct.pack('<I', row[3]))
        return {'status': 'available', 'interface_index': int(row[4]),
                'gateway': gateway if gateway != '0.0.0.0' else None}

    def echo(self, target, timeout_ms=800):
        destination = self.address(target)
        handle = self.api.IcmpCreateFile()
        if not handle or handle == ctypes.c_void_p(-1).value:
            return {'status': 'probe_error', 'rtt_ms': None, 'error_code': ctypes.get_last_error()}
        try:
            request = ctypes.create_string_buffer(b'PCOptimizer')
            reply = ctypes.create_string_buffer(256)
            ctypes.set_last_error(0)
            count = self.api.IcmpSendEcho(handle, destination, request, 11, None,
                                           reply, len(reply), max(100, min(1000, int(timeout_ms))))
            if not count:
                code = ctypes.get_last_error()
                return {'status': 'no_reply' if code == 11010 else 'probe_error',
                        'rtt_ms': None, 'error_code': code}
            status, rtt = struct.unpack_from('<II', reply.raw, 4)
            return {'status': 'reply' if status == 0 else 'icmp_error',
                    'rtt_ms': float(rtt) if status == 0 else None, 'icmp_status': int(status)}
        finally:
            self.api.IcmpCloseHandle(handle)


def series_summary(rows):
    rows = list(rows)
    values = [r['rtt_ms'] for r in rows if r.get('status') == 'reply' and r.get('rtt_ms') is not None]
    pairs = [abs(b['rtt_ms'] - a['rtt_ms']) for a, b in zip(rows, rows[1:])
             if a.get('status') == b.get('status') == 'reply']
    return {'attempts': len(rows), 'replies': len(values),
            'no_reply_count': sum(r.get('status') == 'no_reply' for r in rows),
            'probe_error_count': sum(r.get('status') not in ('reply', 'no_reply') for r in rows),
            'median_ms': statistics.median(values) if values else None,
            'max_ms': max(values) if values else None,
            'mean_successive_jitter_ms': round(statistics.mean(pairs), 2) if pairs else None}


def observation(probes):
    gateway = probes.get('gateway', {})
    refs = [probes.get(name, {}) for name in ('reference', 'reference_secondary')]
    if gateway.get('status') == 'reply' and all(r.get('status') == 'no_reply' for r in refs):
        return 'Both internet references missed replies while the gateway replied. Investigate the upstream path; this does not prove game packet loss.'
    if gateway.get('status') == 'no_reply':
        return 'Gateway echo reply missing. Local link or router delay is possible; ICMP filtering remains possible.'
    if any(r.get('status') in ('probe_error', 'icmp_error') for r in [gateway] + refs):
        return 'Probe or ICMP error recorded separately from missed echo replies.'
    if any(r.get('status') == 'reply' and r.get('rtt_ms', 0) >= 100 for r in refs):
        return 'Internet reference latency reached at least 100 ms. Correlate with game and local load evidence.'
    return 'Reference samples recorded. No conclusion about game server latency or crash cause.'


def steam_events(text, now=None):
    now = time.time() if now is None else now
    result = []
    for line in text.splitlines():
        match = re.match(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]', line)
        if not match:
            continue
        try:
            stamp = datetime.strptime(match[1], '%Y-%m-%d %H:%M:%S').timestamp()
        except ValueError:
            continue
        if not 0 <= now - stamp <= 3600:
            continue
        kind = None
        if "RecvMsgClientLoggedOff('Service Unavailable')" in line:
            kind = 'steam_service_unavailable'
        elif "ConnectionDisconnected('Disconnected By Remote Host')" in line:
            kind = 'steam_remote_disconnect'
        elif 'RecvMsgClientLogOnResponse() : processing complete' in line:
            kind = 'steam_logon_completed'
        if kind:
            result.append({'time': match[1], 'event': kind})
    return result[-16:]


def steam_connection_path():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam') as key:
            folder = winreg.QueryValueEx(key, 'SteamPath')[0]
        return Path(folder) / 'logs/connection_log.txt'
    except (OSError, ImportError):
        return None


class LinkPinger:
    """Default route reference probes, three native requests every five seconds."""
    def __init__(self, interval=5.0, api=None, steam_path=None, clock=time.time):
        self.interval = max(5.0, float(interval))
        self.api = api
        self.clock = clock
        self.steam_path = steam_path if steam_path is not None else steam_connection_path()
        self.latest = {}
        self.history = {}
        self.route_identity = None
        self.stop_event = threading.Event()
        self.thread = None
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix='NetworkReference')

    def _echo(self, target):
        try:
            return self.api.echo(target, 800)
        except Exception as exc:
            return {'status': 'probe_error', 'rtt_ms': None, 'error_type': type(exc).__name__}

    def sample_once(self):
        if self.api is None:
            self.api = NativeIPv4()
        route = self.api.route()
        identity = (route.get('interface_index'), route.get('gateway'))
        if identity != self.route_identity:
            self.history.clear()
            self.route_identity = identity
        targets = {'reference': REFERENCES[0], 'reference_secondary': REFERENCES[1]}
        if route.get('gateway'):
            targets['gateway'] = route['gateway']
        stamp = self.clock()
        pending = {name: self.pool.submit(self._echo, target) for name, target in targets.items()}
        probes = {name: dict(future.result(timeout=2), target=targets[name]) for name, future in pending.items()}
        stats = {}
        for name, probe in probes.items():
            history = self.history.setdefault(name, deque(maxlen=60))
            history.append(probe)
            stats[name] = series_summary(history)
        events = []
        steam_status = 'unavailable'
        if self.steam_path:
            try:
                with Path(self.steam_path).open('rb') as stream:
                    stream.seek(0, 2)
                    stream.seek(max(0, stream.tell() - 65536))
                    text = stream.read(65536).decode('utf-8', errors='replace')
                events = steam_events(text, now=self.clock())
                steam_status = 'read'
            except OSError:
                pass
        self.latest = {'default_ipv4_route': {'sample_epoch': stamp, 'status': 'sampled',
                        'route': route, 'probes': probes, 'rolling': stats,
                        'observation': observation(probes), 'limits': LIMIT,
                        'recent_steam_events': events, 'steam_log_status': steam_status}}
        return self.latest

    def _run(self):
        while not self.stop_event.is_set():
            try:
                self.sample_once()
            except Exception as exc:
                self.latest = {'default_ipv4_route': {'sample_epoch': self.clock(), 'status': 'probe_error',
                                                     'error_type': type(exc).__name__, 'limits': LIMIT}}
            self.stop_event.wait(self.interval)

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name='NetworkReferenceMonitor', daemon=True)
            self.thread.start()
        return self

    def stop(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=3)
        self.pool.shutdown(wait=True, cancel_futures=True)
