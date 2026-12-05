"""system_metrics parsing, spike_analysis rules and the incident HTML report. No live counters or processes."""
from pc_optimizer import spike_analysis, spike_recorder, system_metrics


def test_gpu_line_decodes_throttle_reasons():
    line = '96.5, 100.00, 1800, 10501, 99, 40, 71, 5120, 12282, 30, P2, 0x0000000000000004'
    gpu = system_metrics.parse_gpu_line(line)
    assert gpu['power_draw_instant'] == 96.5
    assert gpu['pstate'] == 'P2'
    assert gpu['throttle_reasons'] == ['sw_power_cap']


def test_gpu_line_marks_unsupported_fields_none():
    line = '20.1, 100.00, 210, 405, 3, 1, 45, 900, 12282, [N/A], P8, 0x0000000000000001'
    gpu = system_metrics.parse_gpu_line(line)
    assert gpu['fan_speed'] is None
    assert gpu['throttle_reasons'] == ['gpu_idle']
    assert system_metrics.parse_gpu_line('only, three, fields') is None


def test_summarize_flattens_pdh_maps():
    raw = {
        'cpu_core_pct': {'0,0': 99.0, '0,1': 50.0, '_Total': 74.5, '0,_Total': 74.5},
        'rapl_mw': {'RAPL_Package0_PKG': 64900.0, 'RAPL_Package0_PP0': 53000.0},
        'disk_idle_pct': {'0 D:': 4.0, '_Total': 50.0}, 'disk_read_s': {'0 D:': 0.065},
        'net_sent_bps': {'Realtek': 2_500_000.0}, 'net_out_queue': {'Realtek': 3.0},
        'available_mb': {'': 812.0},
    }
    s = system_metrics.summarize(raw)
    assert s['cpu_total_pct'] == 74.5
    assert s['cpu_core_pct'] == {'0,0': 99.0, '0,1': 50.0}
    assert s['cpu_cores_at_95pct'] == 1
    assert s['cpu_package_w'] == 64.9 and s['cpu_cores_w'] == 53.0
    assert s['disks']['0 D:']['busy_pct'] == 96.0 and s['disks']['0 D:']['read_latency_ms'] == 65.0
    assert s['network_adapters']['Realtek'] == {'up_mbps': 20.0, 'down_mbps': 0.0, 'out_queue': 3.0}
    assert s['cpu_temperature_c'] is None   # never estimated
    assert s['ram_available_mb'] == 812


def test_top_processes_sums_instances_and_skips_the_game():
    proc = {'OneDrive': 120.0, 'OneDrive#1': 70.0, 'gmod': 190.0, '_Total': 900.0, 'Idle': 400.0, 'kimi': 20.0}
    top = system_metrics.top_processes(proc, exclude=('gmod.exe',))
    assert top[0] == {'name': 'OneDrive', 'cpu_pct_one_core': 190}
    assert all(row['name'] != 'gmod' for row in top)


def _sample(t, **system):
    base = {'cpu_total_pct': 40, 'game_busiest_thread_pct': 50, 'page_faults_s': 2000, 'hard_fault_reads_s': 0,
            'ram_available_mb': 6000, 'top_cpu': [], 'disks': {}, 'gpu': {}, 'links': {}, 'network_adapters': {}}
    base.update(system)
    return {'monotonic': t, 'timestamp': f't{t}', 'game_cpu_percent_one_core': 150, 'system': base}


def _ids(samples, trigger):
    return [f['id'] for f in spike_analysis.analyze(samples, trigger, 'gmod.exe')]


def test_cpu_bound_spike_names_thread_saturation_and_competitor():
    samples = [_sample(i) for i in range(10)]
    samples[7] = _sample(7, cpu_total_pct=99, game_busiest_thread_pct=97,
                         top_cpu=[{'name': 'OneDrive', 'cpu_pct_one_core': 190}])
    ids = _ids(samples, 7)
    assert ids[:3] == ['game_thread_bound', 'cpu_saturated', 'competing_processes']


def test_memory_churn_versus_paging_storm():
    churn = [_sample(i) for i in range(8)]
    churn[5] = _sample(5, page_faults_s=72000)
    assert 'memory_churn' in _ids(churn, 5)
    storm = [_sample(i) for i in range(8)]
    storm[5] = _sample(5, page_faults_s=72000, hard_fault_reads_s=900)
    ids = _ids(storm, 5)
    assert 'paging_storm' in ids and 'memory_churn' not in ids


def test_disk_and_gpu_throttle_findings():
    samples = [_sample(i) for i in range(8)]
    samples[4] = _sample(4, disks={'0 D:': {'busy_pct': 98, 'read_latency_ms': 80}},
                         gpu={'utilization_gpu': 60, 'throttle_reasons': ['hw_thermal_slowdown'], 'temperature_gpu': 88})
    ids = _ids(samples, 4)
    assert 'disk_bound' in ids and 'gpu_throttled' in ids


def test_network_loss_is_placed_inside_or_outside_the_home():
    samples = [_sample(i, links={'Wi-Fi': {'gateway_ms': 2, 'internet_ms': 40}}) for i in range(10)]
    for i in (6, 7, 8):
        samples[i] = _sample(i, links={'Wi-Fi': {'gateway_ms': None, 'internet_ms': None}})
    findings = {f['id']: f for f in spike_analysis.analyze(samples, 7)}
    assert findings['loss_Wi-Fi_router']['severity'] == 'high'
    assert 'PC to router' in findings['loss_Wi-Fi_router']['explanation']


def test_hung_and_idle_means_waiting_on_something_else():
    samples = [_sample(i) for i in range(8)]
    for i in (3, 4, 5):
        samples[i]['not_responding'] = True
        samples[i]['game_cpu_percent_one_core'] = 3
    assert 'waiting_external' in _ids(samples, 4)


def test_quiet_metrics_say_so():
    assert _ids([_sample(i) for i in range(6)], 3) == ['nothing_measured']


def test_incident_html_is_self_contained():
    samples = [_sample(i, cpu_total_pct=40 + i) for i in range(6)]
    record = {'game_name': 'gmod.exe', 'trigger_reasons': ['window_not_responding'], 'trigger_time': 't3',
              'samples': samples, 'sample_count': 6, 'duration_sec': 5,
              'frame_intervals': [{'relative_seconds': i / 10, 'ms': 8 + i} for i in range(-20, 20)],
              'findings': spike_analysis.analyze(samples, 3, 'gmod.exe'),
              'health': {'volumes': [{'drive': 'D:', 'fs': 'exFAT', 'health': 'Warning', 'status': 'Full Repair Needed', 'free_gb': 259}]}}
    page = spike_recorder.render_html(record)
    assert page.count('<svg') >= 3
    assert 'Full Repair Needed' in page
    assert 'http://' not in page and 'https://' not in page
