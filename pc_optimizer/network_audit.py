"""Small explicit ICMP tests and server-rejection classification; no network tweaks."""
from datetime import datetime
import ipaddress
import statistics
import time
import re

import psutil


def server_rejections(text):
    """Summarize known rejection reasons, without saving server addresses or chat."""
    results=[]
    for line in text.splitlines():
        line=re.sub(r'^\d\d/\d\d/\d{4} - \d\d:\d\d:\d\d:\s*','',line)
        if re.fullmatch(r'(?:(?:Disconnect|Disconnected):\s*)?Bad challenge\.(?: Try again\.)?',line,re.I):
            value='Connection challenge rejected: once the game responds, retry joining once. No cache deletion, firewall or DNS change is justified by this message.'
            if value not in results:results.append(value)
            continue
        if not line.lower().startswith(('disconnected:', 'disconnect:')):
            continue
        reason=line.split(':',1)[1].strip().lower()
        if '服务器人数已满' in reason or 'server is full' in reason or 'server full' in reason:
            value='Server full: wait for a public slot or choose another server.'
        elif ('vip' in reason and ('预留' in reason or 'reserved' in reason)) or 'reserved slot' in reason:
            value='Reserved/VIP slot: server admission policy. Choose an available public slot; client network changes cannot grant access.'
        elif 'timed out' in reason or 'timeout' in reason:
            value='Connection timeout: compare game latency with local gateway and reference probes before identifying a cause.'
        else:
            value='Other server disconnection: review the in-game message; no cause inferred.'
        if value not in results:results.append(value)
    return results[-5:]


def probe(target, count=8, ping=None, wait=time.sleep):
    address=ipaddress.ip_address(target)
    if address.is_multicast or address.is_unspecified:
        raise ValueError('Use a single gateway, reference or server IP address.')
    target=str(address)
    if not 3 <= count <= 20:raise ValueError('Use 3–20 probes.')
    if ping is None:
        from .benchmark import measure_ping
        ping=measure_ping
    before=psutil.net_io_counters()
    started=time.monotonic()
    samples=[]
    for n in range(count):
        samples.append(ping(target,timeout_ms=500))
        if n+1<count:wait(.5)
    after=psutil.net_io_counters()
    duration=max(.001,time.monotonic()-started)
    valid=[v for v in samples if isinstance(v,(int,float)) and v>=0]
    return dict(timestamp=datetime.now().astimezone().isoformat(),target=target,
        source='ICMP reference; not in-game ping',attempts=count,replies=len(valid),
        no_reply=count-len(valid),samples_ms=samples,
        min_ms=min(valid) if valid else None,max_ms=max(valid) if valid else None,
        average_ms=round(statistics.mean(valid),2) if valid else None,
        jitter_ms=round(statistics.mean(abs(b-a) for a,b in zip(samples,samples[1:]) if a is not None and b is not None),2) if sum(a is not None and b is not None for a,b in zip(samples,samples[1:])) else None,
        system_upload_mbit_s=round(max(0,after.bytes_sent-before.bytes_sent)*8/duration/1e6,2),
        system_download_mbit_s=round(max(0,after.bytes_recv-before.bytes_recv)*8/duration/1e6,2),
        limits='A short ICMP test cannot establish game packet loss or a server fault. Compare the gateway and remote target, then repeat under similar upload load. No DNS, adapter, firewall or registry settings were changed.')


def format_report(report):
    from .frame_capture import metric
    return (f"ICMP {report['target']}: {report['replies']}/{report['attempts']} replies, "
            f"mean {metric(report['average_ms'])} ms, range {metric(report['min_ms'])}–{metric(report['max_ms'])} ms, "
            f"successive jitter {metric(report['jitter_ms'])} ms. System upload {report['system_upload_mbit_s']} Mbit/s.\n"+report['limits'])
