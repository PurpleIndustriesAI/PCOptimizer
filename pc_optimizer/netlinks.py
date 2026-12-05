"""Read only discovery of internet links (Ethernet, Wi-Fi, USB/5G tethering) and access type hints.

Nothing in this module changes adapters, routes or DNS. Classification is evidence based and
always reported with its reasons, because an adapter name alone cannot reveal the ISP.
"""
from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

CGNAT = ipaddress.ip_network('100.64.0.0/10')
SYSTEM32 = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32'

_PS_QUERY = (
    "$ErrorActionPreference='SilentlyContinue';"
    "$rows=foreach($a in Get-NetAdapter){"
    "$ip=Get-NetIPAddress -InterfaceIndex $a.ifIndex -AddressFamily IPv4|Select-Object -First 1;"
    "$if=Get-NetIPInterface -InterfaceIndex $a.ifIndex -AddressFamily IPv4;"
    "$gw=(Get-NetRoute -InterfaceIndex $a.ifIndex -DestinationPrefix 0.0.0.0/0|Sort-Object RouteMetric|Select-Object -First 1).NextHop;"
    "[pscustomobject]@{InterfaceAlias=$a.Name;InterfaceIndex=$a.ifIndex;InterfaceDescription=$a.InterfaceDescription;"
    "MediaType=$a.MediaType;PhysicalMediaType=$a.PhysicalMediaType;Status=[string]$a.Status;LinkSpeed=[int64]$a.ReceiveLinkSpeed;"
    "IPv4Address=$ip.IPAddress;PrefixLength=$ip.PrefixLength;IPv4DefaultGateway=$gw;"
    "InterfaceMetric=$if.InterfaceMetric;AutomaticMetric=[string]$if.AutomaticMetric}};"
    "ConvertTo-Json -InputObject @($rows) -Compress"
)


@dataclass
class Link:
    alias: str
    if_index: int
    description: str
    kind: str
    ipv4: str
    prefix: int
    gateway: str
    metric: int
    automatic_metric: bool
    link_speed_bps: int

    @property
    def wired(self):
        return self.kind == 'ethernet'


def adapter_kind(description, media=''):
    text = f'{description} {media}'.lower()
    if any(k in text for k in ('tailscale', 'wireguard', 'vpn', 'hyper-v', 'virtual', 'tap-', 'loopback', 'zerotier')):
        return 'virtual'
    if any(k in text for k in ('remote ndis', 'rndis', 'mobile broadband', 'wireless wan', 'wwan', 'apple mobile device', 'android', 'cellular')) \
            or re.search(r'\b(5g|lte)\b', text):
        return 'cellular'
    if any(k in text for k in ('802.11', 'wi-fi', 'wifi', 'wireless')):
        return 'wifi'
    if '802.3' in text or 'ethernet' in text or 'gbe' in text:
        return 'ethernet'
    return 'other'


def parse_links(rows):
    """Keep up, routable IPv4 links that have a default gateway; skip virtual adapters."""
    links = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            address = ipaddress.ip_address(row.get('IPv4Address') or '')
            gateway = ipaddress.ip_address(row.get('IPv4DefaultGateway') or '')
            int(row['InterfaceIndex'])
        except (ValueError, KeyError, TypeError):
            continue
        kind = adapter_kind(row.get('InterfaceDescription', ''), row.get('PhysicalMediaType') or row.get('MediaType') or '')
        if str(row.get('Status')) != 'Up' or address.is_link_local or kind == 'virtual':
            continue
        links.append(Link(alias=str(row['InterfaceAlias']), if_index=int(row['InterfaceIndex']),
                          description=str(row.get('InterfaceDescription', '')), kind=kind, ipv4=str(address),
                          prefix=int(row.get('PrefixLength') or 24), gateway=str(gateway),
                          metric=int(row.get('InterfaceMetric') or 0),
                          automatic_metric=str(row.get('AutomaticMetric')) in ('Enabled', '1', 'True'),
                          link_speed_bps=int(row.get('LinkSpeed') or 0)))
    return links


def _run_hidden(cmd):
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
    return subprocess.check_output(cmd, text=True, timeout=20, creationflags=flags)


def discover(run=_run_hidden):
    if run is _run_hidden and sys.platform != 'win32':
        return []
    output = run([str(SYSTEM32 / 'WindowsPowerShell/v1.0/powershell.exe'), '-NoProfile', '-NonInteractive', '-Command', _PS_QUERY])
    data = json.loads(output or '[]') or []
    return parse_links(data if isinstance(data, list) else [data])


def same_router(a, b):
    network = ipaddress.ip_network(f'{a.ipv4}/{a.prefix}', strict=False)
    return a.gateway == b.gateway and ipaddress.ip_address(b.ipv4) in network


def relationship(a, b, egress_ips):
    """same_router, same_isp_egress (one public IP) or different_egress (separate internet paths)."""
    if same_router(a, b):
        return 'same_router'
    ea, eb = egress_ips.get(a.alias), egress_ips.get(b.alias)
    if ea and eb:
        return 'same_isp_egress' if ea == eb else 'different_egress'
    return 'unknown'


_RDNS_HINTS = (
    ('Starlink', ('starlinkisp', 'starlink')),
    ('5G/LTE', ('myvzw', 'tmodns', 'mycingular', 'mobile.att', 'wireless', 'lte', 'cellular')),
    ('Fiber', ('fios', 'fiber', 'fibre', 'ftth', 'gfiber', 'sonic')),
    ('DSL', ('dsl', 'adsl', 'vdsl')),
    ('Cable', ('comcast', 'hsd1', 'cable', 'spectrum', 'charter', 'cox.net', 'rr.com', 'hfc', 'docsis')),
)


def classify_access(evidence):
    """Evidence keys: kind, rdns, hop_ips, median_ms, jitter_ms. Returns label, confidence, reasons."""
    reasons = []
    if evidence.get('kind') == 'cellular':
        return dict(label='5G/LTE', confidence='high', reasons=['Adapter is a cellular or phone tethering device.'])
    rdns = (evidence.get('rdns') or '').lower()
    for label, keys in _RDNS_HINTS:
        hit = next((k for k in keys if k in rdns), None)
        if hit:
            return dict(label=label, confidence='medium', reasons=[f'Public reverse DNS {rdns!r} contains {hit!r}.'])
    hops = [h for h in evidence.get('hop_ips') or [] if h]
    if any(ipaddress.ip_address(h) in CGNAT for h in hops if _is_ip(h)):
        reasons.append('A carrier grade NAT hop (100.64.0.0/10) sits right after the router.')
        median, jitter = evidence.get('median_ms'), evidence.get('jitter_ms')
        if median is not None and jitter is not None and 20 <= median <= 90 and jitter >= 5:
            reasons.append(f'Latency {median} ms with {jitter} ms jitter matches a satellite pattern.')
            return dict(label='Starlink', confidence='low', reasons=reasons)
        return dict(label='CGNAT', confidence='low', reasons=reasons + ['Common on 5G home internet, Starlink and some fiber.'])
    return dict(label='Unknown', confidence='none', reasons=['No reverse DNS or hop pattern identifies the access type.'])


def _is_ip(value):
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def reverse_dns(ip):
    try:
        return socket.gethostbyaddr(ip)[0]
    except (OSError, UnicodeError):
        return ''


def egress_ip(source_ip, timeout=6):
    """Public IPv4 seen by Cloudflare's documented trace endpoint, leaving through one link."""
    import http.client
    connection = http.client.HTTPSConnection('www.cloudflare.com', timeout=timeout, source_address=(source_ip, 0))
    try:
        connection.request('GET', '/cdn-cgi/trace')
        body = connection.getresponse().read(4096).decode('ascii', 'replace')
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()
    for line in body.splitlines():
        if line.startswith('ip='):
            value = line[3:].strip()
            return value if _is_ip(value) else None
    return None


def first_hops(target='1.1.1.1', source_ip=None, run=_run_hidden):
    """Up to three hop addresses (tracert -d), read only; used for CGNAT detection.

    tracert can only pin a source address for IPv6, so for IPv4 this follows the current default
    route; callers pass source_ip only to say which link they mean.
    """
    cmd = [str(SYSTEM32 / 'TRACERT.EXE'), '-d', '-h', '3', '-w', '500']
    if source_ip and ipaddress.ip_address(source_ip).version == 6:
        cmd += ['-S', str(source_ip)]
    try:
        output = run(cmd + [str(ipaddress.ip_address(target))])
    except (OSError, subprocess.SubprocessError):
        return []
    hops = []
    for line in output.splitlines():
        parts = line.split()
        if parts and parts[0].isdigit() and _is_ip(parts[-1]):
            hops.append(parts[-1])
    return hops
