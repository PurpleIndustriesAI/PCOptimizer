"""Per-link latency, jitter, loss and bounded throughput, plus the single vs dual link A/B proof.

Probes leave through one link by binding to that link's source address (ping -S, socket
source_address), so measuring never changes routes. Throughput tests are capped in size,
rate limited, and refused while a game is running.
"""
from collections import deque
from datetime import datetime
import ipaddress
import re
import statistics
import subprocess
import sys
import threading
import time
import os
from pathlib import Path

SYSTEM32 = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32'
NEUTRAL_TARGETS = ('1.1.1.1', '8.8.8.8')
DOWNLOAD_HOST = 'speed.cloudflare.com'
MAX_DOWNLOAD_BYTES = 25_000_000
RAC_PORTS = frozenset({48765})
_TAILNET = ipaddress.ip_network('100.64.0.0/10')
_DOCUMENTATION = tuple(ipaddress.ip_network(n) for n in ('192.0.2.0/24', '198.51.100.0/24', '203.0.113.0/24'))
GAME_PROCESSES = frozenset({'cs2.exe', 'gmod.exe', 'hl2.exe', 'vrchat.exe', 'rustclient.exe', 'valorant-win64-shipping.exe',
                            'r5apex.exe', 'r5apex_dx12.exe', 'fortniteclient-win64-shipping.exe', 'leagueoflegends.exe',
                            'dota2.exe', 'tf_win64.exe', 'deadlock.exe'})
BULK_PROCESSES = frozenset({'steam.exe', 'steamwebhelper.exe', 'epicgameslauncher.exe', 'battle.net.exe', 'eadesktop.exe',
                            'riotclientservices.exe', 'chrome.exe', 'msedge.exe', 'brave.exe', 'firefox.exe',
                            'onedrive.exe', 'rclone.exe', 'qbittorrent.exe'})


def _hidden(cmd):
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
    return subprocess.run(cmd, capture_output=True, text=True, timeout=5, creationflags=flags).stdout


def stats(samples):
    """samples: RTTs in ms with None for a lost probe."""
    samples = list(samples)
    got = [s for s in samples if isinstance(s, (int, float))]
    pairs = [abs(b - a) for a, b in zip(samples, samples[1:]) if a is not None and b is not None]
    ordered = sorted(got)
    p95 = ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))] if ordered else None
    return dict(sent=len(samples), received=len(got),
                loss_pct=round(100 * (len(samples) - len(got)) / len(samples), 1) if samples else 100.0,
                median_ms=statistics.median(got) if got else None, p95_ms=p95,
                jitter_ms=round(statistics.mean(pairs), 2) if pairs else (0.0 if len(got) == 1 else None))


def score(s):
    """Lower is better. Jitter and loss outweigh raw latency, because games feel spikes most."""
    if not s or not s.get('received'):
        return float('inf')
    return (s['median_ms'] + 0.5 * (s['p95_ms'] - s['median_ms']) + 2.0 * (s['jitter_ms'] or 0)
            + 25.0 * s['loss_pct'])


class RateLimiter:
    def __init__(self, per_second, burst, clock=time.monotonic):
        self.rate, self.capacity, self.clock = per_second, burst, clock
        self.tokens, self.stamp = float(burst), clock()

    def allow(self):
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.stamp) * self.rate)
        self.stamp = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False


_ICMP = None


def _icmp_api():
    global _ICMP
    if _ICMP is None:
        import ctypes
        api = ctypes.WinDLL('iphlpapi')
        api.IcmpCreateFile.restype = ctypes.c_void_p
        api.IcmpCloseHandle.argtypes = [ctypes.c_void_p]
        api.IcmpSendEcho2Ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                                        ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint16, ctypes.c_void_p, ctypes.c_void_p,
                                        ctypes.c_uint32, ctypes.c_uint32]
        _ICMP = api
    return _ICMP


def icmp_ping(source_ip, target, timeout_ms=800):
    """One echo through IcmpSendEcho2Ex bound to source_ip; no child process. None on loss."""
    import ctypes
    import socket
    import struct
    api = _icmp_api()
    handle = api.IcmpCreateFile()
    if not handle or handle == ctypes.c_void_p(-1).value:
        raise OSError('IcmpCreateFile failed')
    try:
        addr = lambda ip: struct.unpack('<I', socket.inet_aton(ip))[0]
        payload = b'PCOptimizerLink!'
        reply = ctypes.create_string_buffer(256)
        count = api.IcmpSendEcho2Ex(handle, None, None, None, addr(source_ip), addr(target), payload, len(payload), None,
                                    reply, len(reply), timeout_ms)
        if not count:
            return None
        status, rtt = struct.unpack_from('<II', reply.raw, 4)
        return float(rtt) if status == 0 else None
    finally:
        api.IcmpCloseHandle(handle)


def ping_from(source_ip, target, timeout_ms=800, run=_hidden):
    source, target = str(ipaddress.ip_address(source_ip)), str(ipaddress.ip_address(target))
    timeout_ms = max(100, min(3000, int(timeout_ms)))
    if run is _hidden and sys.platform == 'win32':
        try:
            return icmp_ping(source, target, timeout_ms)
        except (OSError, AttributeError, ValueError):
            pass
        except Exception:  # ctypes.ArgumentError and similar: count as a lost probe, keep sampling
            return None
    cmd = [str(SYSTEM32 / 'PING.EXE'), '-n', '1', '-w', str(timeout_ms), '-S', source, target] if sys.platform == 'win32' or run is not _hidden \
        else ['ping', '-c', '1', '-W', '1', '-I', source, target]
    try:
        output = run(cmd)
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r'time[=<]\s*(\d+(?:\.\d+)?)\s*ms', output or '')
    return float(match.group(1)) if match else None


def download_from(source_ip, max_bytes=10_000_000, timeout=20):
    """Mbit/s for one bounded download from Cloudflare's public speed endpoint over one link."""
    if not 100_000 <= int(max_bytes) <= MAX_DOWNLOAD_BYTES:
        raise ValueError(f'Download size must be 100 kB to {MAX_DOWNLOAD_BYTES // 1_000_000} MB.')
    import http.client
    source = str(ipaddress.ip_address(source_ip))
    connection = http.client.HTTPSConnection(DOWNLOAD_HOST, timeout=min(timeout, 10), source_address=(source, 0))
    try:
        started = time.monotonic()
        connection.request('GET', f'/__down?bytes={int(max_bytes)}')
        response = connection.getresponse()
        if response.status != 200:
            raise OSError(f'Speed endpoint answered HTTP {response.status}')
        received = 0
        while received < max_bytes and time.monotonic() - started < timeout:
            chunk = response.read(min(65536, max_bytes - received))
            if not chunk:
                break
            received += len(chunk)
        elapsed = max(0.001, time.monotonic() - started)
    finally:
        connection.close()
    if received < 100_000:
        raise OSError('Too little data arrived to measure speed')
    return round(received * 8 / elapsed / 1e6, 2)


def public_endpoints(connections, allow_documentation=False):
    """Remote public IPs of live connections. Never LAN, tailnet/CGNAT, loopback or the RAC bridge."""
    found = []
    for c in connections:
        raddr = getattr(c, 'raddr', None)
        if not raddr or getattr(c, 'status', 'NONE') not in ('ESTABLISHED', 'NONE'):
            continue
        try:
            ip = ipaddress.ip_address(raddr.ip)
        except ValueError:
            continue
        documentation = any(ip in n for n in _DOCUMENTATION) if ip.version == 4 else False
        if raddr.port in RAC_PORTS or ip.version != 4 or ip in _TAILNET:
            continue
        if not (ip.is_global or (allow_documentation and documentation)):
            continue
        if str(ip) not in found:
            found.append(str(ip))
    return found


def endpoints_by_process(names):
    """{exe: [public IPv4]} for running processes whose name is in names (TCP and connected UDP)."""
    import psutil
    wanted = {n.lower() for n in names}
    pids = {p.pid: (p.info.get('name') or '').lower() for p in psutil.process_iter(['name'])
            if (p.info.get('name') or '').lower() in wanted}
    if not pids:
        return {}
    try:
        connections = psutil.net_connections(kind='inet')   # one system call, grouped by pid below
    except (psutil.Error, OSError):
        return {}
    result = {}
    for pid, name in pids.items():
        ips = public_endpoints(c for c in connections if c.pid == pid)
        if ips:
            result.setdefault(name, [])
            result[name] += [ip for ip in ips if ip not in result[name]]
    return result


def game_running(names=GAME_PROCESSES):
    import psutil
    return any((p.info.get('name') or '').lower() in names for p in psutil.process_iter(['name']))


class Sampler:
    """Background per-link sampler: one probe per link and target every interval, bounded history."""

    def __init__(self, links_fn, targets_fn, interval=2.0, window=60, ping=ping_from):
        self.links_fn, self.targets_fn, self.interval, self.ping = links_fn, targets_fn, interval, ping
        self.history = {}
        self.window = window
        self.limiter = RateLimiter(per_second=4, burst=8)   # total budget shared fairly across links
        self._cursor = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name='MultiLinkSampler')
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.sample_once()
            except Exception:
                pass
            self._stop.wait(self.interval)

    def sample_once(self):
        """Round robin over (link, target) pairs, so every link gets probes even when the budget is short."""
        targets = list(dict.fromkeys(self.targets_fn()))[:6]
        pairs = [(link, target) for target in targets for link in self.links_fn()]
        if not pairs:
            return
        step = 0
        for step in range(len(pairs)):
            if not self.limiter.allow():
                break
            link, target = pairs[(self._cursor + step) % len(pairs)]
            rtt = self.ping(link.ipv4, target)
            with self._lock:
                self.history.setdefault((link.alias, target), deque(maxlen=self.window)).append(rtt)
        self._cursor = (self._cursor + step + 1) % len(pairs)
        live = {(link.alias, target) for link, target in pairs}
        with self._lock:
            for key in [k for k in self.history if k not in live]:
                del self.history[key]

    def snapshot(self):
        with self._lock:
            return {key: stats(values) for key, values in self.history.items()}

    def link_stats(self, alias, targets=None):
        """Per target stats averaged, so a 1 ms gateway and a 40 ms resolver do not read as jitter."""
        with self._lock:
            series = [list(d) for (a, t), d in self.history.items() if a == alias and (targets is None or t in targets)]
        return combine([stats(s) for s in series])


def combine(per_target):
    got = [s for s in per_target if s['received']]
    sent = sum(s['sent'] for s in per_target)
    received = sum(s['received'] for s in per_target)
    if not got:
        return dict(sent=sent, received=0, loss_pct=100.0, median_ms=None, p95_ms=None, jitter_ms=None)
    def mean(key):
        values = [s[key] for s in got if s[key] is not None]
        return round(statistics.mean(values), 2) if values else None
    return dict(sent=sent, received=received, loss_pct=round(100 * (sent - received) / sent, 1),
                median_ms=mean('median_ms'), p95_ms=mean('p95_ms'), jitter_ms=mean('jitter_ms'))


def _ping_series(source, target, samples, ping, wait, gap=0.25):
    values = []
    for n in range(samples):
        values.append(ping(source, target, timeout_ms=800))
        if n + 1 < samples:
            wait(gap)
    return values


def _loaded(game_link, bulk_link, target, samples, ping, download, wait, size):
    """Ping on game_link while a bounded download runs on bulk_link (the same link for case A)."""
    result = {}
    worker = threading.Thread(target=lambda: result.update(mbit=_safe_download(download, bulk_link.ipv4, size)), daemon=True)
    worker.start()
    series = _ping_series(game_link.ipv4, target, samples, ping, wait)
    worker.join(timeout=30)
    return series, result.get('mbit')


def _safe_download(download, source, size):
    try:
        return download(source, max_bytes=size, timeout=20)
    except (OSError, ValueError):
        return None


def ab_benchmark(links, game_running=game_running, ping=ping_from, download=download_from, target=NEUTRAL_TARGETS[0],
                 samples=20, size=10_000_000, wait=time.sleep):
    """A: everything on the best single link. B: game traffic on one link, bulk download on the other."""
    stamp = datetime.now().astimezone().isoformat()
    if game_running():
        return dict(timestamp=stamp, status='skipped', single=None, dual=None,
                    reason='A game is running; load tests would raise its ping. Run the A/B test from the menu or lobby.',
                    verdict=dict(gain=False, reason='Not measured while a game was running.'))
    if not links:
        return dict(timestamp=stamp, status='skipped', single=None, dual=None, reason='No connected link.',
                    verdict=dict(gain=False, reason='No connected link.'))
    idle = {l.alias: stats(_ping_series(l.ipv4, target, samples, ping, wait)) for l in links}
    ranked = sorted(links, key=lambda l: score(idle[l.alias]))
    best = ranked[0]
    series, mbit = _loaded(best, best, target, samples, ping, download, wait, size)
    single = dict(link=best.alias, idle_ping=idle[best.alias], loaded_ping=stats(series), download_mbit_s=mbit)
    dual = None
    if len(ranked) > 1:
        other = ranked[1]
        series, mbit_other = _loaded(best, other, target, samples, ping, download, wait, size)
        both = {}
        workers = [threading.Thread(target=lambda l=l: both.update({l.alias: _safe_download(download, l.ipv4, size)}), daemon=True)
                   for l in (best, other)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(timeout=30)
        aggregate = round(sum(v for v in both.values() if v), 2) if any(both.values()) else None
        dual = dict(game_link=best.alias, bulk_link=other.alias, idle_ping=idle[other.alias],
                    loaded_ping=stats(series), bulk_download_mbit_s=mbit_other, download_mbit_s=aggregate)
    return dict(timestamp=stamp, status='measured', target=target, single=single, dual=dual, verdict=ab_verdict(single, dual))


def ab_verdict(single, dual):
    if not dual:
        return dict(gain=False, reason='Only one link is connected; a second link is needed for the dual link case.')
    a, b = single['loaded_ping'], dual['loaded_ping']
    if not a.get('received') or not b.get('received'):
        return dict(gain=False, reason='Probes were lost in one case; repeat the test.')
    p95 = round(b['p95_ms'] - a['p95_ms'], 1)
    jitter = round((b['jitter_ms'] or 0) - (a['jitter_ms'] or 0), 1)
    loss = round(b['loss_pct'] - a['loss_pct'], 1)
    down = None if not (single.get('download_mbit_s') and dual.get('download_mbit_s')) else \
        round(dual['download_mbit_s'] - single['download_mbit_s'], 1)
    gain = p95 <= -2 and jitter <= 0.5 and loss <= 0
    return dict(gain=gain, ping_p95_delta_ms=p95, jitter_delta_ms=jitter, loss_delta_pct=loss, download_delta_mbit_s=down,
                reason=('Dual link lowered loaded ping without more loss.' if gain else
                        'No reliable gain under load; the feature stays off by default.'))
