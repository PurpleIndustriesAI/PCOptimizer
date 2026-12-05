"""Tests for Hardware & Gaming Benchmark Engine."""
import os
import tempfile
import time
from datetime import datetime
import pytest

from pc_optimizer import benchmark


@pytest.fixture(autouse=True)
def deterministic_hardware(monkeypatch):
    """Exercise worker lifecycle without hardware queries competing with live games."""
    def sample(self):
        data = {name: 0 for name in benchmark.BenchmarkSample.__dataclass_fields__}
        data.update(timestamp=datetime.now().isoformat(), fps=None, frame_time_ms=None,
                    fps_source='unavailable', diagnostic_tags='', total_system_watts=60)
        return benchmark.BenchmarkSample(**data)
    monkeypatch.setattr(benchmark.BenchmarkEngine, '_sample_once', sample)
    monkeypatch.setattr(benchmark.BenchmarkEngine, '_detect_active_game', lambda *a: ('System Workload', None))


def test_overhead_disclosure():
    engine = benchmark.BenchmarkEngine()
    disc = engine.get_overhead_disclosure()
    assert disc["status"] == "OFF"
    assert "Worker stopped" in disc["overhead_cpu_pct"]
    assert "no game injection" in disc["safety_profile"]


def test_display_refresh_rate():
    hz = benchmark.get_display_refresh_rate()
    assert isinstance(hz, int)
    assert hz >= 30


def test_measure_ping():
    # Test ping helper (returns float or None)
    res = benchmark.measure_ping("8.8.8.8", timeout_ms=500)
    assert res is None or (isinstance(res, float) and res > 0)


def test_benchmark_lifecycle_and_aggregates(monkeypatch):
    engine = benchmark.BenchmarkEngine()
    monkeypatch.setattr(engine, '_detect_active_game', lambda pid: ('System Workload', None))
    start_res = engine.start_benchmark(session_name="Test Session")
    assert start_res["status"] == "started"
    assert engine.is_recording is True

    # Allow samples to record
    deadline = time.monotonic() + 5
    while len(engine.samples) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)

    status = engine.get_status()
    assert status["is_recording"] is True
    assert status["samples_recorded"] >= 1
    assert "current_fps" in status
    assert "current_system_watts" in status

    summary = engine.stop_benchmark()
    assert engine.is_recording is False
    assert summary is not None
    assert summary["sample_count"] >= 2
    assert summary["avg_fps"] is None
    assert summary["one_percent_low_fps"] is None
    assert summary["fps_source"] == 'unavailable'
    assert summary["avg_system_watts"] > 0
    assert "avg_disk_read_mb_s" in summary
    assert "avg_net_down_kb_s" in summary
    assert "hardware_settings" in summary
    assert "psu_wattage" in summary["hardware_settings"]


def test_list_sort_filter_sessions():
    engine = benchmark.BenchmarkEngine()
    # List sessions
    sessions = engine.list_sessions(sort_by="date", reverse=True)
    assert isinstance(sessions, list)

    # Sort by FPS
    fps_sorted = engine.list_sessions(sort_by="avg_fps", reverse=True)
    assert isinstance(fps_sorted, list)

    # Filter
    filtered = engine.list_sessions(game_filter="Test")
    assert isinstance(filtered, list)


def test_export_and_cleanup():
    engine = benchmark.BenchmarkEngine()
    sessions = engine.list_sessions()
    if not sessions:
        engine.start_benchmark("Export Test")
        time.sleep(1.2)
        engine.stop_benchmark()
        sessions = engine.list_sessions()

    session_id = sessions[0]["session_id"]

    with tempfile.TemporaryDirectory() as tmpdir:
        json_path = os.path.join(tmpdir, "session.json")
        csv_path = os.path.join(tmpdir, "session.csv")

        ok_json = engine.export_json(session_id, json_path)
        assert ok_json is True
        assert os.path.exists(json_path)

        ok_csv = engine.export_csv(session_id, csv_path)
        assert ok_csv is True
        assert os.path.exists(csv_path)

    # Delete test session
    deleted = engine.delete_session(session_id)
    assert deleted is True
