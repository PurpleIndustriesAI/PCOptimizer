"""Automated Tests for 100% Offline Hardware Specification & Temperature Engine."""

import pytest
from pc_optimizer import crew, hardware


def test_get_cpu_specs():
    cpu = hardware.get_cpu_specs()
    assert "model" in cpu
    assert isinstance(cpu["model"], str)
    assert cpu["cores"] >= 1
    assert cpu["threads"] >= cpu["cores"]
    assert cpu["base_mhz"] > 0
    assert "temperature_c" in cpu
    assert cpu["temperature_c"] is None or 10 <= cpu["temperature_c"] <= 110  # None: no sensor
    assert "temp_status" in cpu
    assert "temp_source" in cpu


def test_get_ram_specs():
    ram = hardware.get_ram_specs()
    assert "total_gb" in ram
    assert ram["total_gb"] > 0
    assert "sticks" in ram
    assert isinstance(ram["sticks"], list)
    assert len(ram["sticks"]) >= 1
    for s in ram["sticks"]:
        assert "slot" in s
        assert "capacity_gb" in s
        assert "clock_mhz" in s
        assert s["clock_mhz"] > 0
    assert "channel_mode" in ram
    assert "configured_mhz" in ram


def test_get_storage_specs():
    storage = hardware.get_storage_specs()
    assert isinstance(storage, list)
    assert len(storage) >= 1
    for d in storage:
        assert "model" in d
        assert "bus_interface" in d
        assert "size_gb" in d
        assert "rated_throughput" in d
        assert "health" in d


def test_get_gpu_specs():
    gpu = hardware.get_gpu_specs()
    assert "model" in gpu
    assert "vram_mb" in gpu
    assert "temperature_c" in gpu
    assert gpu["temperature_c"] is None or 10 <= gpu["temperature_c"] <= 110
    assert "power_watts" in gpu


def test_get_all_temperatures():
    temps = hardware.get_all_temperatures()
    assert isinstance(temps, list)
    assert len(temps) >= 2  # At least GPU and CPU
    components = [t["component"] for t in temps]
    assert any("GPU" in c for c in components)
    assert any("CPU" in c for c in components)
    for t in temps:
        assert "temperature_c" in t
        assert t["temperature_c"] is None or 15 <= t["temperature_c"] <= 115
        assert "safe_threshold_c" in t
        assert "status" in t


def test_get_full_hardware_report_and_caching():
    rep = hardware.get_full_hardware_report(cached=False)
    assert "motherboard" in rep
    assert "cpu" in rep
    assert "ram" in rep
    assert "storage" in rep
    assert "gpu" in rep
    assert "temperatures" in rep

    # Test cache retrieval
    cached_rep = hardware.get_full_hardware_report(cached=True)
    assert cached_rep["cpu"]["model"] == rep["cpu"]["model"]
    assert cached_rep["motherboard"]["model"] == rep["motherboard"]["model"]


def test_crew_hardware_methods():
    engine = crew.CrewEngine()
    specs = engine.hardware_specs()
    assert "cpu" in specs
    assert "ram" in specs
    assert "storage" in specs
    assert "gpu" in specs

    temps = engine.hardware_temps()
    assert isinstance(temps, list)
    assert len(temps) >= 2
