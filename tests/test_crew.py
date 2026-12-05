"""Tests for Command Core integration engine."""
import pytest

from pc_optimizer import crew


def test_crew_status():
    engine = crew.CrewEngine()
    st = engine.status()
    assert st["app"] == "PC Optimizer"
    assert "summary" in st
    assert "telemetry" in st
    assert "vram" in st["telemetry"]
    assert "ram" in st["telemetry"]
    assert "swap" in st["telemetry"]
    assert "cpu" in st["telemetry"]


def test_crew_pre_game_flush():
    engine = crew.CrewEngine()
    res = engine.pre_game_flush()
    assert res["action"] == "pre_game_flush"
    assert res["status"] == "success"
    assert "processes_flushed" in res
    assert "freed_mb" in res
    assert "available_ram_mb" in res


def test_crew_pin_unpin():
    engine = crew.CrewEngine()
    r = engine.pin("test_tool.exe")
    assert r["action"] == "pin"
    assert r["status"] == "success"

    r2 = engine.pin("test_tool.exe", unpin=True)
    assert r2["action"] == "unpin"
    assert r2["status"] == "success"


def test_crew_launcher_pre_flush():
    engine = crew.CrewEngine()
    r = engine.launcher_pre_flush("status")
    assert "enabled" in r
    r_on = engine.launcher_pre_flush("on")
    assert r_on["status"] == "enabled"
    r_off = engine.launcher_pre_flush("off")
    assert r_off["status"] == "disabled"


def test_crew_power_and_diagnostics():
    engine = crew.CrewEngine()
    p_stat = engine.power_status()
    assert "total_system_watts" in p_stat
    assert "psu_wattage" in p_stat

    psu_res = engine.set_psu(300)
    assert psu_res["status"] == "success"
    assert psu_res["budget"]["psu_wattage"] == 300

    uefi_res = engine.check_uefi()
    assert "status" in uefi_res
    assert "uefi_secure_boot" in uefi_res

    load_res = engine.accelerate_loading()
    assert load_res["status"] == "inspection_only"
    assert load_res["freed_mb"] == 0


def test_crew_benchmark_commands(monkeypatch):
    engine = crew.CrewEngine()
    monkeypatch.setattr(engine.bench, '_detect_active_game', lambda pid: ('System Workload', None))
    b_stat = engine.benchmark_status()
    assert "is_recording" in b_stat
    assert "overhead" in b_stat

    # Start
    start_res = engine.benchmark_start(session_name="Crew Test")
    assert start_res["status"] == "started"

    # Stop
    stop_res = engine.benchmark_stop()
    assert stop_res["status"] == "completed"
    assert "summary" in stop_res

    # List
    sess_list = engine.benchmark_list()
    assert isinstance(sess_list, list)

    # Benchmark diagnose
    diag_res = engine.benchmark_diagnose()
    assert "action" in diag_res
    assert diag_res["action"] == "benchmark_diagnose"


def test_crew_quick_fixes():
    engine = crew.CrewEngine()
    turbo_res = engine.fix_turbo()
    assert "action" in turbo_res
    assert turbo_res["action"] == "fix_turbo"
    assert "success" in turbo_res

    cs2_res = engine.fix_cs2()
    assert "action" in cs2_res
    assert cs2_res["action"] == "fix_cs2"
    assert "success" in cs2_res


def test_crew_game_resolution():
    engine = crew.CrewEngine()
    resolutions = engine.game_resolution_status()
    assert isinstance(resolutions, list)
    assert len(resolutions) >= 4

    auto_on = engine.set_auto_game_resolution("on")
    assert auto_on["status"] == "enabled"

    auto_off = engine.set_auto_game_resolution("off")
    assert auto_off["status"] == "disabled"

    # Restore default enabled state
    engine.set_auto_game_resolution("on")

    swap_res = engine.game_resolution_swap()
    assert "action" in swap_res
    assert swap_res["action"] == "game_resolution_swap"
