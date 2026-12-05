"""Turns the samples around a stutter, freeze or ping spike into ranked findings with the measured evidence.

Works for any game: it only reads the per-second samples GameSampler records (with the "system" block from
system_metrics). Each finding says what was measured, how it compares with the seconds before, and what to try.
Findings are correlations from one incident, not proof; the report says so.
"""
from __future__ import annotations

import statistics

SEVERITY = {'high': 3, 'medium': 2, 'low': 1}


def _vals(samples, getter):
    out = []
    for s in samples:
        try:
            v = getter(s)
        except (KeyError, TypeError, AttributeError):
            v = None
        if isinstance(v, (int, float)):
            out.append(v)
    return out


def _sys(s, key):
    return (s.get('system') or {}).get(key)


def _peak(samples, getter):
    v = _vals(samples, getter)
    return max(v) if v else None


def _median(samples, getter):
    v = _vals(samples, getter)
    return statistics.median(v) if v else None


def split_window(samples, trigger_index, around=3):
    """Baseline = samples before the trigger window; spike = the few seconds around the trigger."""
    lo = max(0, trigger_index - around)
    return samples[:lo], samples[lo:trigger_index + around + 1]


def _finding(fid, severity, title, explanation, evidence, action):
    return {'id': fid, 'severity': severity, 'title': title, 'explanation': explanation, 'evidence': evidence, 'action': action}


def analyze(samples, trigger_index=None, game_name='the game'):
    """Returns findings sorted most severe first."""
    if not samples:
        return []
    if trigger_index is None:
        trigger_index = len(samples) // 2
    base, spike = split_window(samples, trigger_index)
    out = []

    thread = _peak(spike, lambda s: _sys(s, 'game_busiest_thread_pct'))
    if thread is not None and thread >= 90:
        out.append(_finding('game_thread_bound', 'high', f'{game_name} main thread maxed out',
                            'The busiest game thread used a full CPU core. Frames, and in Source games network ticks, wait on it, '
                            'so FPS and ping freeze together. Faster single core speed or less competition helps.',
                            {'busiest_thread_pct_of_core': thread, 'baseline_median': _median(base, lambda s: _sys(s, 'game_busiest_thread_pct'))},
                            'Close CPU heavy background apps; keep CPU turbo available; lower CPU bound game settings (draw distance, physics, addon count).'))

    total = _peak(spike, lambda s: _sys(s, 'cpu_total_pct'))
    if total is not None and total >= 90:
        out.append(_finding('cpu_saturated', 'high', 'CPU fully busy',
                            'All cores were nearly fully used, so the game had to wait for CPU time.',
                            {'cpu_total_pct_peak': total, 'cores_at_95pct_peak': _peak(spike, lambda s: _sys(s, 'cpu_cores_at_95pct'))},
                            'See the competing processes finding; pause syncs, updates and AI apps while playing.'))

    hogs = {}
    for s in spike:
        for row in (_sys(s, 'top_cpu') or []):
            if row['cpu_pct_one_core'] >= 50:
                hogs[row['name']] = max(hogs.get(row['name'], 0), row['cpu_pct_one_core'])
    if hogs:
        ranked = dict(sorted(hogs.items(), key=lambda kv: -kv[1])[:6])
        sev = 'high' if max(ranked.values()) >= 100 else 'medium'
        out.append(_finding('competing_processes', sev, 'Other programs competing for CPU',
                            'These processes used at least half a core each during the spike.',
                            {'pct_of_one_core': ranked},
                            'Pause or close the biggest ones while gaming (sync clients, updaters, local AI, browsers).'))

    limit = _vals(spike, lambda s: _sys(s, 'cpu_perf_limit_pct'))
    if limit and min(limit) < 95:
        out.append(_finding('cpu_throttled', 'high', 'CPU speed held back',
                            'Windows reported the CPU limited below its normal speed (power, thermal or firmware limit).',
                            {'perf_limit_pct_min': min(limit), 'perf_pct_of_base': _median(spike, lambda s: _sys(s, 'cpu_perf_pct_of_base'))},
                            'Check cooling and dust; check power plan limits.'))

    hard = _peak(spike, lambda s: _sys(s, 'hard_fault_reads_s'))
    soft = _peak(spike, lambda s: _sys(s, 'page_faults_s'))
    if hard is not None and hard >= 300:
        out.append(_finding('paging_storm', 'high', 'Reading memory back from the page file',
                            'Many memory pages had to be read from disk, which stalls whichever program needs them.',
                            {'page_reads_per_s_peak': hard, 'ram_available_mb_min': min(_vals(spike, lambda s: _sys(s, 'ram_available_mb')) or [0])},
                            'Close memory heavy apps, or reduce aggressive memory trimming that pushes apps out of RAM.'))
    elif soft is not None and soft >= 50000:
        out.append(_finding('memory_churn', 'medium', 'Heavy memory churn',
                            'Tens of thousands of page faults per second, usually apps re-touching memory that was trimmed from them. '
                            'Each fault costs CPU time.',
                            {'page_faults_per_s_peak': soft, 'baseline_median': _median(base, lambda s: _sys(s, 'page_faults_s'))},
                            'Lower the optimizer free RAM target and flush less often.'))

    ram = _vals(spike, lambda s: _sys(s, 'ram_available_mb'))
    if ram and min(ram) < 1000:
        out.append(_finding('ram_low', 'high', 'Almost out of free RAM', 'Less than 1 GB of RAM was free.',
                            {'ram_available_mb_min': min(ram), 'commit_pct_peak': _peak(spike, lambda s: _sys(s, 'commit_pct'))},
                            'Close apps; check for a memory leak in the game or addons.'))

    worst_disk = None
    for s in spike:
        for name, d in (_sys(s, 'disks') or {}).items():
            score = max(d.get('busy_pct', 0), d.get('read_latency_ms', 0))
            if not worst_disk or score > worst_disk[1]:
                worst_disk = (name, score, d)
    if worst_disk and (worst_disk[2].get('busy_pct', 0) >= 90 or worst_disk[2].get('read_latency_ms', 0) >= 50):
        out.append(_finding('disk_bound', 'high', f'Drive {worst_disk[0]} overloaded',
                            'The drive was nearly always busy or slow to answer, so file loads waited.',
                            {'drive': worst_disk[0], **worst_disk[2]},
                            'Check what is writing to that drive (downloads, sync, updates); check its health.'))

    gpu_util = _peak(spike, lambda s: (_sys(s, 'gpu') or {}).get('utilization_gpu'))
    reasons = set()
    for s in spike:
        reasons.update(((_sys(s, 'gpu') or {}).get('throttle_reasons') or []))
    reasons.discard('gpu_idle')
    if gpu_util is not None and gpu_util >= 97:
        out.append(_finding('gpu_bound', 'medium', 'GPU fully busy', 'The graphics card was the limit.',
                            {'gpu_util_peak': gpu_util, 'gpu_power_w_peak': _peak(spike, lambda s: (_sys(s, 'gpu') or {}).get('power_draw_instant'))},
                            'Lower resolution or graphics settings.'))
    if reasons & {'sw_thermal_slowdown', 'hw_thermal_slowdown', 'hw_slowdown', 'hw_power_brake_slowdown'}:
        out.append(_finding('gpu_throttled', 'high', 'GPU slowed down by the driver',
                            'The NVIDIA driver reported a thermal or hardware slowdown.',
                            {'throttle_reasons': sorted(reasons), 'gpu_temp_c_peak': _peak(spike, lambda s: (_sys(s, 'gpu') or {}).get('temperature_gpu'))},
                            'Check GPU cooling and power cabling.'))
    elif 'sw_power_cap' in reasons and gpu_util is not None and gpu_util >= 90:
        out.append(_finding('gpu_power_cap', 'low', 'GPU at its power cap',
                            'The GPU hit its configured power limit while busy.',
                            {'power_limit_w': _peak(spike, lambda s: (_sys(s, 'gpu') or {}).get('power_limit'))},
                            'Expected on this PC (power budget). Lower graphics settings rather than raising the cap.'))

    dpc = _peak(spike, lambda s: (_sys(s, 'cpu_dpc_pct') or 0) + (_sys(s, 'cpu_interrupt_pct') or 0))
    if dpc is not None and dpc >= 5:
        out.append(_finding('driver_latency', 'medium', 'Drivers taking CPU time',
                            'Interrupt and deferred procedure call time was high, which points at a driver (network, audio, storage, GPU).',
                            {'dpc_plus_interrupt_pct_peak': round(dpc, 2)},
                            'Update or roll back recent drivers; try another network adapter or USB port.'))

    out.extend(_network_findings(base, spike))

    hung = [s for s in spike if s.get('not_responding') is True]
    # Only the seconds the window was hung: busy seconds either side would hide an idle hang.
    game_cpu = _median(hung, lambda s: s.get('game_cpu_percent_one_core'))
    if hung and game_cpu is not None and game_cpu < 20 and not any(f['id'] in ('disk_bound', 'paging_storm') for f in out):
        out.append(_finding('waiting_external', 'high', f'{game_name} waiting, not working',
                            'The window stopped responding while the game used almost no CPU and the disk was not the limit. '
                            'It was waiting on something outside itself: Steam (Workshop downloads), the game server, or a lock.',
                            {'game_cpu_pct_one_core_median': game_cpu},
                            'Check Steam downloads (Steam\\logs\\content_log.txt and workshop_log.txt) and the game console log at that time.'))

    if not out:
        out.append(_finding('nothing_measured', 'low', 'No clear cause in these metrics',
                            'Nothing measured stood out at the spike. The cause may be inside the game (scripts, map, server).',
                            {}, 'Check the game console log for errors at the spike time.'))
    return sorted(out, key=lambda f: -SEVERITY[f['severity']])


def _network_findings(base, spike):
    out = []
    aliases = set()
    for s in base + spike:
        aliases.update((_sys(s, 'links') or {}).keys())
    for alias in sorted(aliases):
        get = lambda s, k: ((_sys(s, 'links') or {}).get(alias) or {}).get(k)
        for kind, label in (('gateway_ms', 'router'), ('internet_ms', 'internet')):
            seen = [s for s in spike if alias in (_sys(s, 'links') or {})]
            lost = sum(get(s, kind) is None for s in seen)
            base_ms = _median(base, lambda s: get(s, kind))
            peak_ms = _peak(spike, lambda s: get(s, kind))
            if seen and lost >= max(2, len(seen) // 2):
                sev = 'high' if kind == 'gateway_ms' else 'medium'
                where = 'inside your home network (PC to router)' if kind == 'gateway_ms' else 'beyond your router (ISP or internet)'
                out.append(_finding(f'loss_{alias}_{label}', sev, f'Packet loss on {alias} to the {label}',
                                    f'Pings went unanswered {where} during the spike.',
                                    {'lost': lost, 'of': len(seen), 'baseline_ms': base_ms}, 'Check that link; switch adapter if one is clean.'))
            elif peak_ms is not None and base_ms is not None and peak_ms >= max(base_ms + 50, base_ms * 2):
                out.append(_finding(f'latency_{alias}_{label}', 'medium', f'Latency spike on {alias} to the {label}',
                                    'Round trip time jumped well above the seconds before.',
                                    {'peak_ms': peak_ms, 'baseline_ms': base_ms},
                                    'Look for uploads or downloads filling the line at that moment (bufferbloat).'))
    for s in spike:
        for name, row in (_sys(s, 'network_adapters') or {}).items():
            if row.get('up_mbps', 0) >= 10 and (row.get('out_queue') or 0) > 0:
                out.append(_finding('upload_saturation', 'high', f'Upload filling {name}',
                                    'Heavy upload with packets queuing: game packets wait behind it (bufferbloat).',
                                    {'up_mbps': row['up_mbps'], 'out_queue': row['out_queue']},
                                    'Throttle or pause the uploader (cloud sync, rclone) while gaming.'))
                return out
    return out
