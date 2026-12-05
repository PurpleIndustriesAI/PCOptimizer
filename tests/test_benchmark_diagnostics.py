"""Tests for benchmark RCA diagnostics and game optimization presets."""
import tempfile
from pathlib import Path
import pytest
from pc_optimizer import benchmark, game_presets


def test_diagnose_session_rca_bottlenecks():
    be = benchmark.BenchmarkEngine()
    
    mock_session = {
        "session_id": "test_cs2",
        "session_name": "Test CS2 Match",
        "game_name": "cs2.exe",
        "avg_fps": 24.5,
        "one_percent_low_fps": 21.0,
        "avg_system_watts": 85.0,
        "peak_system_watts": 85.0,
        "hardware_settings": {
            "gpu_limit_watts": 100.0,
            "monitor_refresh_hz": 60,
        },
        "samples": [
            {
                "cpu_freq_mhz": 2500.0,
                "gpu_clock_mhz": 840,
                "gpu_util_pct": 35,
                "gpu_limit_watts": 100.0,
            }
        ],
    }

    diag = be.diagnose_session(mock_session)
    assert diag["overall_status"] == "UNVERIFIED"
    assert "bottlenecks" in diag
    codes = [b["code"] for b in diag["bottlenecks"]]
    assert codes == []  # GPU duty cycle/base clocks cannot establish these causes.


def test_cs2_video_config_optimization(tmp_path):
    mock_cfg = tmp_path / "cs2_video.txt"
    sample_content = '''"video.cfg"
{
\t"Version"\t\t"16"
\t"setting.fullscreen"\t\t"0"
\t"setting.nowindowborder"\t\t"1"
\t"setting.fullscreen_min_on_focus_loss"\t\t"1"
\t"setting.refreshrate_numerator"\t\t"0"
\t"setting.msaa_samples"\t\t"4"
\t"setting.r_csgo_cmaa_enable"\t\t"0"
\t"setting.videocfg_dynamic_shadows"\t\t"1"
\t"setting.videocfg_ao_detail"\t\t"2"
\t"setting.videocfg_particle_detail"\t\t"2"
}'''
    mock_cfg.write_text(sample_content, encoding="utf-8")

    ok, msg, changes = game_presets.optimize_cs2_video_config(str(mock_cfg))
    assert ok is True
    for key in ('setting.fullscreen', 'setting.nowindowborder', 'setting.refreshrate_numerator'):
        assert key not in changes
    assert changes["setting.fullscreen_min_on_focus_loss"]["after"] == "0"
    assert changes["setting.msaa_samples"]["after"] == "0"
    assert changes["setting.r_csgo_cmaa_enable"]["after"] == "1"
    assert changes["setting.videocfg_dynamic_shadows"]["after"] == "0"
    assert changes["setting.videocfg_ao_detail"]["after"] == "0"

    # Verify backup created
    bak_file = tmp_path / "cs2_video.txt.bak"
    assert bak_file.exists()


def test_source2_competitive_profile_registered():
    presets = game_presets.GameOptimizerPresets()
    profiles = presets.get_all_profiles()
    pids = [p["id"] for p in profiles]
    assert "source2_competitive" in pids
    prof = presets.get_profile("source2_competitive")
    assert prof is not None
    assert "Source 2" in prof["category"]
