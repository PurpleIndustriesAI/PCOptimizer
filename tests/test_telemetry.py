"""Tests for telemetry metrics collection."""
import time
import pytest

from pc_optimizer import telemetry


def test_telemetry_sampling():
    collector = telemetry.TelemetryCollector(interval=0.5)
    metrics = collector._sample_all()

    assert "vram" in metrics
    assert "ram" in metrics
    assert "swap" in metrics
    assert "cpu" in metrics
    assert "disk_io" in metrics
    assert "drives" in metrics
    assert "network" in metrics

    # Verify RAM
    ram = metrics["ram"]
    assert ram["total_mb"] > 1024
    assert ram["used_mb"] > 0
    assert 0.0 <= ram["percent"] <= 100.0

    # Verify Swap
    swap = metrics["swap"]
    assert swap["total_mb"] >= 0

    # Verify CPU
    cpu = metrics["cpu"]
    assert 0.0 <= cpu["percent"] <= 100.0
    assert len(cpu["cores"]) >= 1

    # Verify Drives
    assert isinstance(metrics["drives"], list)
    if metrics["drives"]:
        d = metrics["drives"][0]
        assert "mountpoint" in d
        assert "total_gb" in d
        assert "free_gb" in d


def test_process_snapshot():
    procs = telemetry.get_process_snapshot()
    assert len(procs) > 0

    top = procs[0]
    assert "pid" in top
    assert "name" in top
    assert "ws_mb" in top
    assert "priv_mb" in top
    assert "cpu_percent" in top
    assert "memory_priority" in top
    assert "cpu_priority" in top

    # Test filtering
    filtered = telemetry.get_process_snapshot("python")
    assert all("python" in p["name"].lower() for p in filtered)
