"""Tests for Anti-Cheat UEFI and Map Loading Diagnostics."""
import pytest
from pc_optimizer import diagnostics


def test_anti_cheat_uefi_check():
    diag = diagnostics.SystemDiagnostics()
    res = diag.check_anti_cheat_and_uefi()
    assert "status" in res
    assert "uefi_secure_boot" in res
    assert "tpm_2_0_ready" in res
    assert "hvci_memory_integrity" in res
    assert "issues" in res
    assert "motherboard" in res


def test_map_loading_bottleneck_diagnosis():
    diag = diagnostics.SystemDiagnostics()
    res = diag.diagnose_map_loading_bottlenecks()
    assert "available_physical_ram_gb" in res
    assert "drives" in res
    assert "bottlenecks" in res
    assert "optimal_p_cores" in res
    assert res["optimal_p_cores"] is None
    assert res['ram_ready_for_heavy_maps'] is None


def test_loading_accelerator_pipeline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Loading inspection must not change process memory, priorities or affinity')
    from pc_optimizer import game_booster
    monkeypatch.setattr(game_booster.GameBooster, 'flush_non_game_processes_to_pagefile', forbidden)
    monkeypatch.setattr(diagnostics.low_level, 'set_cpu_affinity', forbidden)
    monkeypatch.setattr(diagnostics.low_level, 'set_cpu_priority', forbidden)
    diag = diagnostics.SystemDiagnostics()
    res = diag.accelerate_loading_pipeline(target_pid=__import__('os').getpid())
    assert res["status"] == "inspection_only"
    assert "freed_mb" in res
    assert "available_ram_gb" in res
    assert res['flushed_processes']==0 and res['affinity_assigned'] is None
