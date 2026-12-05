"""Evidence-led session audits and comparisons. No guessed FPS or root causes."""
from .frame_capture import SOURCE, normalize_session, metric
import json
from collections import Counter
from .gmod_runtime import recommendations


def format_session_detail(session, mode='Diagnostic Root Cause'):
    """Render all available session evidence with explicit missing values."""
    s = normalize_session(session)
    report = audit(s)
    header = f"{s.get('game_name', 'Unknown')} | {s.get('trigger_time', s.get('date', ''))}\n" + report['frame_summary']
    if 'Raw' in mode:
        return header+'\n'+json.dumps(s, indent=2, default=str)
    hardware = s.get('hardware_evidence', {}) if isinstance(s.get('hardware_evidence'), dict) else {}
    gpu = hardware.get('gpu', {})
    cpu = hardware.get('cpu', {})
    ram = hardware.get('ram', {})
    fields = {
        'Power': [
            ('avg_system_watts','Estimated system W'),('peak_system_watts','Peak estimated system W'),
            ('avg_gpu_watts','GPU board W'),('avg_cpu_watts','Estimated CPU W'),
            ('avg_gpu_util_pct','Average GPU utilization %'),('peak_gpu_util_pct','Peak GPU utilization %'),
            ('avg_gpu_temp_c','Average GPU temperature C'),('avg_cpu_temp_c','Average CPU temperature C'),
        ],
        'Frame': [
            ('avg_fps','Average FPS'),('one_percent_low_fps','1% low FPS'),('frame_time_p95_ms','p95 ms'),
            ('frame_time_p99_ms','p99 ms'),('max_frame_time_ms','Longest interval ms'),
            ('frame_count','Measured frames'),('captured_seconds','Captured seconds'),
        ],
        'Memory': [
            ('avg_ram_gb','Average used RAM GB'),('min_ram_free_mb','Minimum available RAM MB'),
            ('avg_vram_mb','Average used VRAM MB'),('peak_vram_mb','Peak used VRAM MB'),
            ('avg_swap_used_mb','Average swap used MB'),
        ],
        'Storage': [
            ('avg_disk_read_mb_s','Disk read MB/s'),('avg_disk_write_mb_s','Disk write MB/s'),
            ('avg_net_down_kb_s','Network download KB/s'),('avg_net_up_kb_s','Network upload KB/s'),
            ('avg_ping_ms','Mean reference ICMP ms'),('max_ping_ms','Peak reference ICMP ms'),
        ],
    }
    group = next((key for key in fields if key in mode), None)
    if group:
        lines = [header]+[f'{label}: {metric(s.get(key))}' for key,label in fields[group]]
        if group == 'Frame':
            lines += ['FPS source: '+str(s.get('fps_source', 'N/A')),
                      'Game states: '+json.dumps(s.get('game_state_summary', {}), default=str),
                      'Focus: '+json.dumps(s.get('focus_context', {}), default=str)]
        if group == 'Power':
            lines += [f"GPU: {gpu.get('model', 'N/A')} | {gpu.get('source', 'N/A')}",
                      f"CPU: {cpu.get('model', 'N/A')} | Temperature source: {cpu.get('temp_source', 'N/A')}",
                      'Sensor coverage: '+json.dumps(s.get('telemetry_coverage', {}), default=str)]
        if group == 'Memory':
            lines += [f"Installed RAM: {metric(ram.get('total_gb'))} GB {ram.get('type', '')} at {metric(ram.get('configured_mhz'), 0)} MT/s",
                      f"Memory inventory: {ram.get('channel_mode', 'N/A')}"]
        if group == 'Storage':
            network = s.get('network_path', {})
            lines += ['Latency source: '+str(network.get('source', s.get('ping_source','ICMP reference'))),
                      'Gateway: '+json.dumps(network.get('gateway', {}), default=str),
                      'Reference: '+json.dumps(network.get('reference', {}), default=str),
                      'Path RCA: '+str(network.get('interpretation', 'N/A'))]
            for drive in hardware.get('storage', []):
                lines.append(f"Drive {drive.get('model', 'N/A')}: health {drive.get('health', 'N/A')}; temp {metric(drive.get('temperature_c'), 0)} C; {drive.get('partitions', 'N/A')}")
        if s.get('recording_mode') == 'lite_incident':
            lines += ['Lite records RAM, disk, CPU and latency per second; select Raw for complete retained evidence.']
        from .optimal_targets import format_session_third_party_report
        return '\n'.join(lines)+'\n\n'+format_session_third_party_report(s)+'\n\n'+report['limits']
    candidates = bottleneck_candidates(s)
    candidate_lines = [f"{row['subsystem']} {row['code']}: {row['observation']}\n{row['recommendation']}" for row in candidates]
    coverage = ['Telemetry coverage: '+json.dumps(s.get('telemetry_coverage', {}), default=str),
                'Hardware collection: '+str(hardware.get('status', 'Not present in this legacy session')),
                'Adaptive actions: '+str(len(s.get('adaptive_actions', [])))]
    from .optimal_targets import format_session_third_party_report
    return '\n'.join([header]+candidate_lines+report['warnings']+[format_session_third_party_report(s)]+coverage+[report['limits']])

MINIMUM_FRAMES = 1000
MINIMUM_CAPTURE_SECONDS = 30.0
REQUIRED_COMPARABLE_RUNS = 3


def focus_signature(session):
    """Return recorded focus only; legacy sessions remain comparable to legacy sessions."""
    context = session.get('focus_context')
    return context.get('game_is_foreground') if isinstance(context, dict) else None


def evidence_quality(session):
    """Machine-readable gate consumed before comparisons or automatic tuning."""
    s = normalize_session(session)
    reasons = []
    if s.get('fps_source') != SOURCE:
        reasons.append('presentmon_unavailable')
    if s.get('frame_count', 0) < MINIMUM_FRAMES:
        reasons.append(f'need_{MINIMUM_FRAMES}_frames')
    if s.get('captured_seconds', 0) < MINIMUM_CAPTURE_SECONDS:
        reasons.append(f'need_{MINIMUM_CAPTURE_SECONDS:g}_captured_seconds')
    if not s.get('benchmark_context'):
        reasons.append('scene_settings_required')
    if isinstance(s.get('focus_context'), dict) and s['focus_context'].get('mixed_focus'):
        reasons.append('mixed_focus_context')
    return {
        'sufficient': not reasons,
        'reasons': reasons,
        'frame_count': s.get('frame_count', 0),
        'captured_seconds': s.get('captured_seconds', 0),
        'minimum_frames': MINIMUM_FRAMES,
        'minimum_capture_seconds': MINIMUM_CAPTURE_SECONDS,
        'required_comparable_runs': REQUIRED_COMPARABLE_RUNS,
        'automatic_optimization_allowed': False,
        'automatic_optimization_reason': 'Requires three sufficient runs with identical game, scene/settings notes and focus state; measurements alone do not establish causation.',
    }


def comparison_readiness(sessions):
    """Count sufficient, exactly matched runs without inventing scene metadata."""
    normalized = [normalize_session(s) for s in sessions]
    sufficient = [s for s in normalized if evidence_quality(s)['sufficient']]
    groups = {}
    for session in sufficient:
        key = (session.get('game_name'), session.get('benchmark_context'), focus_signature(session))
        groups[key] = groups.get(key, 0) + 1
    matched = max(groups.values(), default=0)
    return {'comparable_runs': matched, 'required_runs': REQUIRED_COMPARABLE_RUNS,
            'ready_for_controlled_comparison': matched >= REQUIRED_COMPARABLE_RUNS,
            'automatic_optimization_allowed': False}


def audit(session):
    s=normalize_session(session)
    measured=s.get('fps_source')==SOURCE and s.get('frame_count',0)>=100
    quality = evidence_quality(s)
    warnings=[]
    target = s.get('target_fps')
    if isinstance(target,(int,float)) and target > 0:
        warnings.append(f'User FPS target: {target:g} ({1000/target:.2f} ms per frame). This is an assessment target, not an applied game cap.')
        if measured:
            warnings.append('Average FPS meets target.' if s['avg_fps'] >= target else 'Average FPS is below target; isolate the cause using the recorded scene and telemetry.')
    if s.get('recording_mode') == 'lite_incident':
        warnings.append('FLAGGED FOR RCA: '+', '.join(s.get('trigger_reasons', [])))
        warnings.append('Trigger time: '+s.get('trigger_time', 'unknown'))
        warnings.append(f"Window: {s.get('pre_trigger_seconds', 0)}s before / {s.get('post_trigger_seconds', 0)}s after; complete={s.get('window_complete', False)}")
        warnings.append('Latency source: '+s.get('ping_source', 'unavailable')+'; ICMP is not game packet loss.')
        warnings.append(s.get('analysis', ''))
        warnings.append('Detailed local evidence: '+str(s.get('incident_file', 'unavailable')))
        samples = s.get('samples', [])
        counts = Counter()
        for sample in samples:
            counts.update(sample.get('console_error_counts',{}))
        virtual = [x['game_virtual_mb'] for x in samples if isinstance(x.get('game_virtual_mb'),(int,float))]
        bits = next((x.get('game_image_bits') for x in samples if x.get('game_image_bits')),None)
        if s.get('game_name','').lower() in ('gmod.exe','gmod_win64.exe','hl2.exe'):
            warnings += recommendations(bits,max(virtual) if virtual else None,counts)
        if counts:
            warnings.append('New console error signatures read during incident: '+str(dict(counts)))
    if not measured:warnings.append('No usable measured frame capture. Record again with PresentMon.')
    if s.get('frame_count', 0) < MINIMUM_FRAMES:
        warnings.append(f"Only {s.get('frame_count', 0)} measured frames; at least {MINIMUM_FRAMES:,} are required for diagnostics.")
    if s.get('captured_seconds',0)<MINIMUM_CAPTURE_SECONDS:
        warnings.append(f'Capture is shorter than {MINIMUM_CAPTURE_SECONDS:g} seconds; repeat a longer representative scene.')
    if not s.get('benchmark_context'):warnings.append('Scene/settings notes are missing; menu, loading and gameplay results are not interchangeable.')
    if isinstance(s.get('focus_context'), dict) and s['focus_context'].get('mixed_focus'):
        warnings.append('Focus changed during capture; record separate foreground and background runs for controlled comparisons.')
    if quality['sufficient']:
        warnings.append('Capture meets the single-run evidence gate. Repeat this exact scene three times before attributing an improvement.')
    samples=s.get('samples',[])
    for field,threshold,title,condition in [
        ('gpu_util_pct',95,'GPU utilization was at least 95%',lambda v,t:v>=t),
        ('cpu_util_pct',95,'Total CPU utilization was at least 95%',lambda v,t:v>=t),
        ('ram_free_mb',1024,'Available RAM was below 1 GiB',lambda v,t:v<t)]:
        values=[x[field] for x in samples if isinstance(x.get(field),(int,float))]
        if len(values)>=5:
            count=sum(condition(v,threshold) for v in values)
            if count/len(values)>=.5:warnings.append(f'{title} in {count}/{len(values)} samples. This is an observation, not proof of the frame-rate limit.')
    return {'measured':measured,'evidence':quality,'sufficient':quality['sufficient'],'warnings':warnings,
            'frame_summary':f"{s.get('frame_count',0)} frames | Avg {metric(s.get('avg_fps'))} FPS | 1% low {metric(s.get('one_percent_low_fps'))} FPS | p99 {metric(s.get('frame_time_p99_ms'))} ms",
            'limits':'Application-present timing; not displayed/generated FPS. CPU/platform watts are estimates. ICMP is not in-game latency. Repeat the same scene three times before attributing an improvement.'}

def _numbers(samples, key):
    values = []
    for sample in samples:
        value = sample.get(key) if isinstance(sample, dict) else getattr(sample, key, None)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            values.append(float(value))
    return values


def telemetry_summary(samples):
    """Aggregate measured sensor series while preserving missing coverage."""
    rows = list(samples)
    result = {}
    for key, prefix in (
        ('gpu_util_pct', 'gpu_util_pct'), ('cpu_util_pct', 'cpu_util_pct'),
        ('gpu_temp_c', 'gpu_temp_c'), ('cpu_temp_c', 'cpu_temp_c'),
        ('swap_used_mb', 'swap_used_mb'),
    ):
        values = _numbers(rows, key)
        result[f'avg_{prefix}'] = round(sum(values) / len(values), 1) if values else None
        result[f'peak_{prefix}'] = round(max(values), 1) if values else None
    for key, output, reducer in (
        ('ram_free_mb', 'min_ram_free_mb', min), ('vram_used_mb', 'peak_vram_mb', max),
    ):
        values = _numbers(rows, key)
        result[output] = round(reducer(values), 1) if values else None
    result['telemetry_coverage'] = {
        'samples': len(rows),
        'gpu_utilization_samples': len(_numbers(rows, 'gpu_util_pct')),
        'gpu_temperature_samples': len(_numbers(rows, 'gpu_temp_c')),
        'cpu_temperature_samples': len(_numbers(rows, 'cpu_temp_c')),
        'vram_samples': len(_numbers(rows, 'vram_used_mb')),
        'network_reference_replies': sum(
            (row.get('reference_ping_ms') if isinstance(row, dict) else getattr(row, 'reference_ping_ms', None)) is not None
            for row in rows
        ),
        'missing_metrics': 'Unavailable sensors are excluded from averages and shown as N/A',
    }
    return result


def bottleneck_candidates(session):
    """Return bounded observations that can guide RCA without claiming causation."""
    normalized = normalize_session(session)
    if not evidence_quality(normalized)['sufficient']:
        return []
    samples = normalized.get('samples', [])
    target = normalized.get('target_fps') or 60
    below_target = isinstance(normalized.get('avg_fps'), (int, float)) and normalized['avg_fps'] < target * .97
    candidates = []

    def add(code, subsystem, observation, recommendation):
        candidates.append({
            'code': code, 'subsystem': subsystem, 'observation': observation,
            'confidence': 'Candidate only; controlled repeats are required',
            'recommendation': recommendation,
        })

    for field, threshold, code, subsystem, title in (
        ('gpu_util_pct', 95, 'gpu_saturation', 'GPU', 'GPU utilization was at least 95%'),
        ('cpu_util_pct', 95, 'cpu_saturation', 'CPU', 'Total CPU utilization was at least 95%'),
        ('ram_free_mb', 1024, 'memory_pressure', 'Memory', 'Available RAM was below 1 GiB'),
        ('gpu_temp_c', 83, 'gpu_thermal_pressure', 'Thermals', 'GPU temperature was at least 83°C'),
        ('cpu_temp_c', 85, 'cpu_thermal_pressure', 'Thermals', 'CPU temperature was at least 85°C'),
    ):
        values = _numbers(samples, field)
        if len(values) < 5:
            continue
        if field == 'ram_free_mb':
            count = sum(value < threshold for value in values)
        else:
            count = sum(value >= threshold for value in values)
        if count / len(values) >= .5 and (below_target or subsystem in ('Memory', 'Thermals')):
            add(code, subsystem, f'{title} in {count} of {len(values)} samples.',
                'Repeat the same scene three times and inspect per core load, power limits, and background work before changing settings.')

    vram_used, vram_total = _numbers(samples, 'vram_used_mb'), _numbers(samples, 'vram_total_mb')
    if len(vram_used) >= 5 and len(vram_used) == len(vram_total):
        pressure = [used >= total * .95 for used, total in zip(vram_used, vram_total) if total > 0]
        if pressure and sum(pressure) / len(pressure) >= .5 and below_target:
            add('vram_pressure', 'VRAM', f'Dedicated VRAM use was at least 95% in {sum(pressure)} of {len(pressure)} paired samples.',
                'Compare texture settings in the same scene and watch memory usage. Capacity counters do not prove a performance cause by themselves.')

    network = normalized.get('network_path', {})
    for name in ('gateway', 'reference'):
        series = network.get(name, {}) if isinstance(network, dict) else {}
        jitter = series.get('mean_successive_jitter_ms')
        loss = series.get('loss_percent')
        if (isinstance(jitter, (int, float)) and jitter >= 20) or (isinstance(loss, (int, float)) and loss >= 1):
            add(f'{name}_icmp_instability', 'Network',
                f'{name.title()} ICMP jitter was {jitter} ms and no reply rate was {loss}%.',
                'Compare gateway and reference results with in game server telemetry. ICMP does not establish game packet loss.')
    return candidates


def live_bottleneck(metrics, fps=None, target_fps=60, game_state=None):
    """Explain current pressure without treating a sample as proof of causation."""
    import math
    def number(value):
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None
    cpu, gpu, ram = (metrics.get(key) or {} for key in ('cpu', 'vram', 'ram'))
    total_cpu, gpu_load = number(cpu.get('percent')), number(gpu.get('gpu_util'))
    cores = [value for value in cpu.get('cores', []) if number(value) is not None]
    peak = max(cores) if cores else None
    available, used, capacity = number(ram.get('available_mb')), number(gpu.get('used_mb')), number(gpu.get('total_mb'))
    gpu_temp = number(gpu.get('temp_c'))
    low = number(fps) is not None and fps < target_fps * .95
    candidates = []
    game_thread = number((game_state or {}).get('busiest_thread_cpu_pct'))
    if game_thread is not None and game_thread >= 90:
        clamped_thread = round(min(100.0, max(0.0, game_thread)), 1)
        candidates.append('Game CPU thread saturation: ' + str(clamped_thread) + '% of 1 logical thread')
    if available is not None and available < 1024:
        candidates.append('RAM pressure: less than 1 GiB available')
    if used is not None and capacity is not None and capacity > 0 and used / capacity >= .95:
        candidates.append('VRAM pressure: at least 95% in use')
    if gpu_temp is not None and gpu_temp >= 80:
        candidates.append('GPU temperature: conservative tuning threshold reached')
    if gpu_load is not None and gpu_load >= 95:
        candidates.append('GPU saturation candidate' if low else 'High GPU load')
    if peak is not None and peak >= 90:
        candidates.append('CPU core saturation candidate' if low else 'High CPU core load')
    elif total_cpu is not None and total_cpu >= 80:
        candidates.append('High total CPU load')
    if low and gpu_load is not None and gpu_load < 70 and not candidates:
        candidates.append('CPU, game engine or wait state candidate: low FPS without GPU saturation')
    if not candidates:
        candidates.append('No dominant pressure observed' if gpu_load is not None and total_cpu is not None else 'Insufficient sensor evidence')
    evidence = f"CPU total {total_cpu if total_cpu is not None else 'N/A'}%, busiest core {peak if peak is not None else 'N/A'}%, GPU {gpu_load if gpu_load is not None else 'N/A'}%"
    suffix = 'No live FPS source; load observations only.' if number(fps) is None else 'Candidate only; repeat the same scene to confirm.'
    return {'candidates': candidates, 'evidence': evidence, 'text': '; '.join(candidates) + '. ' + evidence + '. ' + suffix}


def compare(before, after):
    before,after=normalize_session(before),normalize_session(after)
    reasons=[]
    for name,s in [('Before',before),('After',after)]:
        if s.get('fps_source')!=SOURCE or s.get('frame_count',0)<1000:
            reasons.append(name+' needs at least 1,000 measured frames.')
        if (s.get('captured_seconds') or 0)<30:reasons.append(name+' needs at least 30 captured seconds.')
    if before.get('game_name')!=after.get('game_name'):reasons.append('Games differ.')
    if not before.get('benchmark_context') or before.get('benchmark_context')!=after.get('benchmark_context'):
        reasons.append('Use matching scene/settings notes for both runs.')
    if focus_signature(before) is not None and focus_signature(before)!=focus_signature(after):
        reasons.append('Use matching foreground or background focus state for both runs.')
    deltas={}
    if not reasons:
        for field in ('avg_fps','one_percent_low_fps','frame_time_p99_ms'):
            a,b=before.get(field),after.get(field)
            if a and isinstance(b,(int,float)):
                deltas[field]={'before':a,'after':b,'change_percent':round((b-a)*100/a,2)}
    return dict(comparable=not reasons,reasons=reasons,deltas=deltas,
                interpretation='Observed difference only. A single before/after pair does not establish causation.')
