"""Measured system metrics for game stutter diagnosis. Every value is read from Windows, the GPU driver or the
process table; when a source is unavailable the field is None with a reason, never an estimate.

Sources:
- Windows performance counters through the native PDH API (CPU per core, speed, performance limit, DPC and
  interrupt time, Intel RAPL package power, paging, commit, per-disk busy/latency/throughput, network queues).
- nvidia-smi for GPU power, clocks, load, temperature, VRAM, P-state and the driver's active throttle reasons.
- psutil for the top CPU consumers and the game's busiest thread (the render/game thread in most engines).
- A background ICMP pinger per local IPv4 link, reusing netmetrics.icmp_ping.
"""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import threading
import time
from ctypes import wintypes as wt

import psutil

PDH_FMT_DOUBLE = 0x00000200
PDH_FMT_NOCAP100 = 0x00008000
PDH_MORE_DATA = 0x800007D2
_NO_WINDOW = 0x08000000 if sys.platform == 'win32' else 0

# English counter paths (locale independent). Wildcards return one value per instance.
COUNTERS = {
    'cpu_core_pct': r'\Processor Information(*)\% Processor Time',
    'cpu_perf_pct': r'\Processor Information(_Total)\% Processor Performance',
    'cpu_perf_limit_pct': r'\Processor Information(_Total)\% Performance Limit',
    'cpu_dpc_pct': r'\Processor(_Total)\% DPC Time',
    'cpu_interrupt_pct': r'\Processor(_Total)\% Interrupt Time',
    'cpu_queue': r'\System\Processor Queue Length',
    'context_switches_s': r'\System\Context Switches/sec',
    'rapl_mw': r'\Energy Meter(*)\Power',
    'page_faults_s': r'\Memory\Page Faults/sec',
    'pages_input_s': r'\Memory\Pages Input/sec',
    'hard_fault_reads_s': r'\Memory\Page Reads/sec',
    'available_mb': r'\Memory\Available MBytes',
    'commit_pct': r'\Memory\% Committed Bytes In Use',
    'disk_idle_pct': r'\PhysicalDisk(*)\% Idle Time',
    'disk_queue': r'\PhysicalDisk(*)\Avg. Disk Queue Length',
    'disk_read_s': r'\PhysicalDisk(*)\Avg. Disk sec/Read',
    'disk_write_s': r'\PhysicalDisk(*)\Avg. Disk sec/Write',
    'disk_read_bps': r'\PhysicalDisk(*)\Disk Read Bytes/sec',
    'disk_write_bps': r'\PhysicalDisk(*)\Disk Write Bytes/sec',
    'net_sent_bps': r'\Network Interface(*)\Bytes Sent/sec',
    'net_recv_bps': r'\Network Interface(*)\Bytes Received/sec',
    'net_out_queue': r'\Network Interface(*)\Output Queue Length',
    # One call for every process (instances are "name", "name#1", ...). psutil per-process polling took 3.4 s here.
    'proc_cpu_pct': r'\Process(*)\% Processor Time',
    # Same instances as above, so a busy name maps to a PID the game core guard can confine.
    'proc_pid': r'\Process(*)\ID Process',
    'proc_io_bps': r'\Process(*)\IO Data Bytes/sec',
}

GPU_FIELDS = ('power.draw.instant', 'power.limit', 'clocks.gr', 'clocks.mem', 'utilization.gpu', 'utilization.memory',
              'temperature.gpu', 'memory.used', 'memory.total', 'fan.speed', 'pstate', 'clocks_event_reasons.active')
# nvidia-smi clocks_event_reasons bit flags.
GPU_THROTTLE_BITS = {
    0x1: 'gpu_idle', 0x2: 'application_clocks_setting', 0x4: 'sw_power_cap', 0x8: 'hw_slowdown',
    0x10: 'sync_boost', 0x20: 'sw_thermal_slowdown', 0x40: 'hw_thermal_slowdown', 0x80: 'hw_power_brake_slowdown',
    0x100: 'display_clock_setting',
}


class _FmtValue(ctypes.Structure):
    _fields_ = [('CStatus', wt.DWORD), ('doubleValue', ctypes.c_double)]


class _FmtItem(ctypes.Structure):
    _fields_ = [('szName', ctypes.c_wchar_p), ('FmtValue', _FmtValue)]


class PdhReader:
    """One PDH query holding every counter; collect() once per sample."""

    def __init__(self, counters=COUNTERS):
        self.available = sys.platform == 'win32'
        self.errors = {}
        self.handles = {}
        if not self.available:
            return
        self.pdh = ctypes.WinDLL('pdh')
        self.query = ctypes.c_void_p()
        if self.pdh.PdhOpenQueryW(None, None, ctypes.byref(self.query)) != 0:
            self.available = False
            return
        for name, path in counters.items():
            handle = ctypes.c_void_p()
            status = self.pdh.PdhAddEnglishCounterW(self.query, ctypes.c_wchar_p(path), None, ctypes.byref(handle))
            if status == 0:
                self.handles[name] = handle
            else:
                self.errors[name] = f'counter unavailable (PDH 0x{status & 0xFFFFFFFF:08X})'
        self.pdh.PdhCollectQueryData(self.query)   # rate counters need a first reading

    def collect(self):
        """Returns {name: {instance: value}}; single counters use the instance key ''."""
        if not self.available:
            return {}
        self.pdh.PdhCollectQueryData(self.query)
        out = {}
        for name, handle in self.handles.items():
            size, count = wt.DWORD(0), wt.DWORD(0)
            fmt = PDH_FMT_DOUBLE | PDH_FMT_NOCAP100
            status = self.pdh.PdhGetFormattedCounterArrayW(handle, fmt, ctypes.byref(size), ctypes.byref(count), None)
            if status & 0xFFFFFFFF != PDH_MORE_DATA:
                continue
            buffer = (ctypes.c_byte * size.value)()
            status = self.pdh.PdhGetFormattedCounterArrayW(handle, fmt, ctypes.byref(size), ctypes.byref(count), buffer)
            if status != 0:
                continue
            items = ctypes.cast(buffer, ctypes.POINTER(_FmtItem))
            # The array repeats a name for every process of that image (six "gmod" for GMod), so
            # keying by name kept only the last one. Number repeats in array order, before any
            # filtering, so the CPU, PID and I/O arrays of one collection stay aligned.
            values, seen = {}, {}
            for i in range(count.value):
                inst = items[i].szName or ''
                n = seen.get(inst, 0)
                seen[inst] = n + 1
                if items[i].FmtValue.CStatus in (0, 1):
                    values[inst if n == 0 else f'{inst}#{n}'] = items[i].FmtValue.doubleValue
            out[name] = values
        return out

    def close(self):
        if self.available and self.query:
            self.pdh.PdhCloseQuery(self.query)
            self.query = None


def parse_gpu_line(line):
    """Parses one nvidia-smi CSV line (noheader, nounits) into a dict with decoded throttle reasons."""
    parts = [p.strip() for p in line.split(',')]
    if len(parts) != len(GPU_FIELDS):
        return None
    out = {}
    for key, raw in zip(GPU_FIELDS, parts):
        if key == 'pstate':
            out[key] = raw
            continue
        if key == 'clocks_event_reasons.active':
            try:
                mask = int(raw, 16)
            except ValueError:
                out['throttle_reasons'] = None
                continue
            out['throttle_mask'] = mask
            out['throttle_reasons'] = [name for bit, name in GPU_THROTTLE_BITS.items() if mask & bit]
            continue
        try:
            out[key.replace('.', '_')] = float(raw)
        except ValueError:
            out[key.replace('.', '_')] = None   # "[N/A]" or "[Not Supported]"
    return out


def read_gpu(run=subprocess.run):
    try:
        done = run(['nvidia-smi', '--query-gpu=' + ','.join(GPU_FIELDS), '--format=csv,noheader,nounits'],
                   capture_output=True, text=True, timeout=3, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {'error': f'nvidia-smi unavailable: {type(exc).__name__}'}
    if done.returncode != 0 or not done.stdout.strip():
        return {'error': 'nvidia-smi returned no data'}
    return parse_gpu_line(done.stdout.strip().splitlines()[0]) or {'error': 'unexpected nvidia-smi output'}


class ThreadMeter:
    """Busiest thread of a process, as % of one core, from per-thread CPU time deltas."""

    def __init__(self, process):
        self.process = process
        self.last = None

    def sample(self):
        try:
            now = time.monotonic()
            threads = {t.id: t.user_time + t.system_time for t in self.process.threads()}
        except (psutil.Error, OSError):
            return None, None
        previous, self.last = self.last, (now, threads)
        if not previous:
            return None, len(threads)
        dt = max(1e-3, now - previous[0])
        busiest = max((threads[i] - previous[1].get(i, threads[i])) / dt * 100 for i in threads) if threads else 0
        return round(min(100.0, max(0.0, busiest)), 1), len(threads)


def process_usage(proc_cpu, proc_pid, proc_io, min_cpu=5.0, min_io=2**20):
    """Per-instance CPU (% of one core) and I/O bytes/s with PIDs, only for processes doing something."""
    out = []
    for inst, cpu in proc_cpu.items():
        name = inst.split('#', 1)[0]
        if name in ('_Total', 'Idle'):
            continue
        io = proc_io.get(inst, 0.0)
        if cpu >= min_cpu or io >= min_io:
            out.append({'name': name, 'pid': int(proc_pid.get(inst, 0)), 'cpu_pct_one_core': round(cpu),
                        'io_bps': round(io)})
    return sorted(out, key=lambda r: -(r['cpu_pct_one_core'] + r['io_bps'] / 2**20))[:20]


def top_processes(proc_cpu, limit=8, exclude=()):
    """Top CPU consumers from the PDH \\Process(*) map, summed by name ("chrome", "chrome#1" -> "chrome").
    Values are % of one core, like Task Manager's per-process column times the core count."""
    totals = {}
    for inst, value in proc_cpu.items():
        name = inst.split('#', 1)[0]
        if name in ('_Total', 'Idle'):
            continue
        totals[name] = totals.get(name, 0.0) + value
    skip = {e.lower().removesuffix('.exe') for e in exclude if e}
    ranked = sorted(((n, round(v)) for n, v in totals.items() if n.lower() not in skip), key=lambda kv: -kv[1])
    return [{'name': n, 'cpu_pct_one_core': v} for n, v in ranked[:limit] if v > 0]


# Native probes avoid shell launches and record route, jitter and missed replies.
from .connection_health import LinkPinger


def _first(values):
    return next(iter(values.values()), None) if values else None


def summarize(raw):
    """Turns raw PDH instance maps into a flat, labeled sample."""
    cores = {k: round(v, 1) for k, v in raw.get('cpu_core_pct', {}).items() if not k.endswith('_Total')}
    rapl = raw.get('rapl_mw', {})
    disks = {}
    for metric in ('disk_idle_pct', 'disk_queue', 'disk_read_s', 'disk_write_s', 'disk_read_bps', 'disk_write_bps'):
        for inst, v in raw.get(metric, {}).items():
            if inst != '_Total':
                disks.setdefault(inst, {})[metric] = v
    disk_rows = {inst: {'busy_pct': round(100 - min(100, d.get('disk_idle_pct', 100)), 1),
                        'queue': round(d.get('disk_queue', 0), 2),
                        'read_latency_ms': round(d.get('disk_read_s', 0) * 1000, 1),
                        'write_latency_ms': round(d.get('disk_write_s', 0) * 1000, 1),
                        'read_mb_s': round(d.get('disk_read_bps', 0) / 2**20, 2),
                        'write_mb_s': round(d.get('disk_write_bps', 0) / 2**20, 2)} for inst, d in disks.items()}
    nets = {}
    for metric in ('net_sent_bps', 'net_recv_bps', 'net_out_queue'):
        for inst, v in raw.get(metric, {}).items():
            nets.setdefault(inst, {})[metric] = v
    net_rows = {inst: {'up_mbps': round(n.get('net_sent_bps', 0) * 8 / 1e6, 2), 'down_mbps': round(n.get('net_recv_bps', 0) * 8 / 1e6, 2),
                       'out_queue': n.get('net_out_queue')} for inst, n in nets.items()
                if n.get('net_sent_bps', 0) + n.get('net_recv_bps', 0) > 0 or n.get('net_out_queue')}
    pkg = next((v for k, v in rapl.items() if k.endswith('_PKG')), None)
    cores_w = next((v for k, v in rapl.items() if k.endswith('_PP0')), None)
    total = raw.get('cpu_core_pct', {}).get('_Total')
    return {
        'cpu_total_pct': round(total, 1) if total is not None else None,
        'cpu_core_pct': cores,
        'cpu_cores_at_95pct': sum(v >= 95 for v in cores.values()),
        'cpu_perf_pct_of_base': round(_first(raw.get('cpu_perf_pct', {})) or 0, 1) if raw.get('cpu_perf_pct') else None,
        # Windows "% Performance Limit": 100 means unrestricted; below 100 the CPU is held back (power, thermal, firmware).
        'cpu_perf_limit_pct': round(_first(raw.get('cpu_perf_limit_pct', {})), 1) if raw.get('cpu_perf_limit_pct') else None,
        'cpu_dpc_pct': round(_first(raw.get('cpu_dpc_pct', {})) or 0, 2) if raw.get('cpu_dpc_pct') else None,
        'cpu_interrupt_pct': round(_first(raw.get('cpu_interrupt_pct', {})) or 0, 2) if raw.get('cpu_interrupt_pct') else None,
        'cpu_ready_queue': _first(raw.get('cpu_queue', {})),
        'context_switches_s': round(_first(raw.get('context_switches_s', {})) or 0) if raw.get('context_switches_s') else None,
        'cpu_package_w': round(pkg / 1000, 1) if pkg is not None else None,
        'cpu_cores_w': round(cores_w / 1000, 1) if cores_w is not None else None,
        'cpu_temperature_c': None,
        'cpu_temperature_note': 'Not read: Windows exposes no CPU sensor without a vendor driver. cpu_perf_limit_pct below 100 shows throttling instead.',
        'page_faults_s': round(_first(raw.get('page_faults_s', {})) or 0) if raw.get('page_faults_s') else None,
        'pages_input_s': round(_first(raw.get('pages_input_s', {})) or 0) if raw.get('pages_input_s') else None,
        'hard_fault_reads_s': round(_first(raw.get('hard_fault_reads_s', {})) or 0) if raw.get('hard_fault_reads_s') else None,
        'ram_available_mb': round(_first(raw.get('available_mb', {})) or 0) if raw.get('available_mb') else None,
        'commit_pct': round(_first(raw.get('commit_pct', {})) or 0, 1) if raw.get('commit_pct') else None,
        'disks': disk_rows,
        'network_adapters': net_rows,
    }


class SystemMetrics:
    """Call sample(game_pid) about once per second."""

    def __init__(self, game_pid=None, ping=True, gpu_reader=read_gpu):
        self.pdh = PdhReader()
        self.gpu_reader = gpu_reader
        self.thread_meter = ThreadMeter(psutil.Process(game_pid)) if game_pid else None
        if self.thread_meter:
            self.thread_meter.sample()
        self.pinger = LinkPinger().start() if ping else None

    def sample(self, game_name=None):
        raw = self.pdh.collect()
        out = summarize(raw)
        out['counter_errors'] = dict(self.pdh.errors)
        out['gpu'] = self.gpu_reader()
        out['top_cpu'] = top_processes(raw.get('proc_cpu_pct', {}), exclude=(game_name,))
        out['proc_usage'] = process_usage(raw.get('proc_cpu_pct', {}), raw.get('proc_pid', {}),
                                          raw.get('proc_io_bps', {}))
        if self.thread_meter:
            out['game_busiest_thread_pct'], out['game_thread_count'] = self.thread_meter.sample()
        out['links'] = dict(self.pinger.latest) if self.pinger else {}
        return out

    def close(self):
        if self.pinger:
            self.pinger.stop()
        self.pdh.close()


HEALTH_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$o = [ordered]@{}
$o.physical_disks = @(Get-PhysicalDisk | ForEach-Object {
  $r = $_ | Get-StorageReliabilityCounter
  [ordered]@{ name = $_.FriendlyName; media = "$($_.MediaType)"; bus = "$($_.BusType)"; health = "$($_.HealthStatus)";
    status = "$($_.OperationalStatus)"; wear_pct = $r.Wear; temperature_c = $r.Temperature; read_errors = $r.ReadErrorsTotal;
    write_errors = $r.WriteErrorsTotal; power_on_hours = $r.PowerOnHours } })
$o.volumes = @(Get-Volume | Where-Object DriveLetter | ForEach-Object {
  [ordered]@{ drive = "$($_.DriveLetter):"; fs = $_.FileSystem; health = "$($_.HealthStatus)"; status = "$($_.OperationalStatus)";
    free_gb = [math]::Round($_.SizeRemaining / 1GB, 1); size_gb = [math]::Round($_.Size / 1GB, 1) } })
$since = (Get-Date).AddDays(-7)
$o.unexpected_shutdowns_7d = @(Get-WinEvent -FilterHashtable @{LogName='System'; Id=41; StartTime=$since}).Count
$o.whea_corrected_errors_24h = @(Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Microsoft-Windows-WHEA-Logger'; StartTime=(Get-Date).AddDays(-1)}).Count
$o.gpu_driver_resets_7d = @(Get-WinEvent -FilterHashtable @{LogName='System'; Id=4101; StartTime=$since}).Count
$o.app_hangs_24h = @(Get-WinEvent -FilterHashtable @{LogName='Application'; Id=1002; StartTime=(Get-Date).AddDays(-1)}).Count
$cpu = powercfg /query SCHEME_CURRENT SUB_PROCESSOR PROCTHROTTLEMAX | Select-String 'Current AC Power Setting Index: (0x[0-9a-f]+)'
$o.cpu_max_state_ac_pct = if ($cpu) { [Convert]::ToInt32($cpu.Matches[0].Groups[1].Value, 16) } else { $null }
$o.pagefile = @(Get-CimInstance Win32_PageFileUsage | ForEach-Object { [ordered]@{ path = $_.Name; allocated_mb = $_.AllocatedBaseSize; used_mb = $_.CurrentUsage; peak_mb = $_.PeakUsage } })
$o.reboot_pending = (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') -or (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending')
$sac = Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy' -Name VerifiedAndReputablePolicyState
$o.smart_app_control_state = $sac.VerifiedAndReputablePolicyState
$o | ConvertTo-Json -Depth 4 -Compress
"""


def health_snapshot(run=subprocess.run):
    """Drive, volume, stability and configuration health. Slow (seconds): call once per session or report."""
    try:
        done = run(['powershell', '-NoProfile', '-NonInteractive', '-Command', HEALTH_SCRIPT],
                   capture_output=True, text=True, timeout=45, creationflags=_NO_WINDOW)
        data = json.loads(done.stdout.strip() or '{}')
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return {'error': f'health snapshot failed: {type(exc).__name__}'}
    data['note'] = 'Some reliability fields need administrator rights and read empty otherwise.'
    data['gpu'] = read_gpu()
    return data
