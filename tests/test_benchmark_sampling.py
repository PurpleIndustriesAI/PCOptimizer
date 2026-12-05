"""Sampling must reuse telemetry and never invent clocks when sensors are missing."""
from types import SimpleNamespace
import pytest
from pc_optimizer import benchmark


def sample_with_clocks(monkeypatch, cpu, gpu):
    def forbidden(*args, **kwargs):
        raise AssertionError('A redundant sensor query was attempted')

    monkeypatch.setattr(benchmark.subprocess, 'check_output', forbidden)
    monkeypatch.setattr(benchmark.psutil, 'cpu_freq', forbidden)
    monkeypatch.setattr(benchmark.psutil, 'virtual_memory', lambda: SimpleNamespace(
        used=4 * 2**30, available=8 * 2**30, total=12 * 2**30))
    monkeypatch.setattr(benchmark.psutil, 'swap_memory', lambda: SimpleNamespace(used=0))
    monkeypatch.setattr(benchmark, 'measure_ping', lambda *a, **k: 20)
    if hasattr(benchmark, 'network_path'):
        monkeypatch.setattr(benchmark.network_path, 'probe_path', lambda *a, **k: {
            'reference_ping_ms': 20, 'gateway_ping_ms': 1,
            'gateway_status': 'reply', 'reference_status': 'reply'})
    engine = benchmark.BenchmarkEngine.__new__(benchmark.BenchmarkEngine)
    engine.server_ip = engine.candidate_probe_address = None
    engine.reference_ip, engine.gateway_ip = '1.1.1.1', None
    engine.wireless_sensors = SimpleNamespace(snapshot=lambda: {'interfaces': []})
    calls = []
    def telemetry():
        calls.append(True)
        return {'cpu': {'freq_mhz': cpu, 'percent': 45, 'cores': [25, 65]},
                'vram': {'clock_graphics_mhz': gpu, 'used_mb': 2048, 'total_mb': 12288}}
    engine.telemetry_collector = SimpleNamespace(_sample_all=telemetry)
    engine.power_mgr = SimpleNamespace(get_power_telemetry=lambda **kw: {
        'total_system_watts': 100, 'gpu': {'power_draw_watts': 30},
        'cpu': {'estimated_power_watts': 35, 'utilization_pct': 45}})
    engine.frame_capture = SimpleNamespace(snapshot=lambda **kw: {
        'avg_fps': 90, 'frame_time_ms': 11.1, 'frame_count': 180,
        'fps_source': 'PresentMon / MsBetweenPresents'})
    result = engine._sample_once()
    assert len(calls) == 1
    assert result.fps == 90 and result.frame_count == 180
    assert result.vram_used_mb == 2048 and result.cpu_util_pct == 45
    return result


def test_sample_reuses_both_clocks_without_driver_or_cpu_query(monkeypatch):
    row = sample_with_clocks(monkeypatch, 2500.0, 1095)
    assert row.cpu_freq_mhz == 2500.0
    assert row.gpu_clock_mhz == 1095


@pytest.mark.parametrize('invalid', [None, 0, -1, True, '2500', float('nan'), float('inf')])
def test_unavailable_clock_stays_unknown_without_fallback_process(monkeypatch, invalid):
    row = sample_with_clocks(monkeypatch, invalid, invalid)
    assert row.cpu_freq_mhz is None and row.gpu_clock_mhz is None
