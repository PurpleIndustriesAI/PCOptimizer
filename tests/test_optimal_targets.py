"""Tests for third-party optimal reference benchmarks and session/live grading."""
from __future__ import annotations

from pc_optimizer import optimal_targets, performance_audit


def test_resolve_game_profile_matches_supported_games():
    assert optimal_targets.resolve_game_profile("gmod.exe")["optimal_fps"] == 100.0
    assert optimal_targets.resolve_game_profile("cs2.exe")["optimal_fps"] == 180.0
    assert optimal_targets.resolve_game_profile("MCC-Win64-Shipping.exe")["optimal_fps"] == 144.0
    assert optimal_targets.resolve_game_profile("HaloInfinite.exe")["optimal_fps"] == 120.0
    assert optimal_targets.resolve_game_profile("VRChat.exe")["optimal_fps"] == 72.0
    assert optimal_targets.resolve_game_profile("unknown_game.exe")["optimal_fps"] == 90.0


def test_evaluate_metrics_against_third_party_optimal_gmod():
    snap = {
        "game_name": "gmod.exe",
        "avg_fps": 118.9,
        "one_percent_low_fps": 82.4,
        "frame_time_p99_ms": 13.67,
        "max_frame_time_ms": 24.5,
        "game_ping_ms": 64.0,
        "game_ping_source": "Source UDP A2S (203.0.113.10:27019)",
        "server_endpoint": "203.0.113.10:27019",
        "icmp_jitter_ms": 2.4,
        "lerp_ms": 30.3,
        "cl_cmdrate": 66,
        "cl_updaterate": 66,
        "rate": 196608,
        "busy_thread_pct": 68.5,
        "cpu_freq_mhz": 3992,
        "cpu_limit_pct": 100,
        "bg_hog_pct": 4.0,
        "ram_free_mb": 6500,
        "hard_fault_reads_s": 1.2,
        "gpu_temp_c": 58,
        "gpu_watts": 92,
        "system_watts": 175,
    }
    rows = {r["key"]: r for r in optimal_targets.evaluate_metrics_against_third_party(snap, "gmod.exe")}
    assert rows["avg_fps"]["grade"] == "OPTIMAL"
    assert rows["one_percent_low_fps"]["grade"] == "OPTIMAL"
    assert rows["frame_time_p99_ms"]["grade"] == "OPTIMAL"
    assert rows["max_frame_time_ms"]["grade"] == "OPTIMAL"
    assert rows["game_ping_ms"]["grade"] == "GOOD"
    assert rows["icmp_jitter_ms"]["grade"] == "OPTIMAL"
    assert rows["lerp_ms"]["grade"] == "OPTIMAL"
    assert rows["source_net_rates"]["grade"] == "OPTIMAL"
    assert rows["busy_thread_pct"]["grade"] == "OPTIMAL"
    assert rows["cpu_freq_mhz"]["grade"] == "OPTIMAL"
    assert rows["ram_free_mb"]["grade"] == "OPTIMAL"
    assert rows["hard_fault_reads_s"]["grade"] == "OPTIMAL"
    assert rows["gpu_temp_c"]["grade"] == "OPTIMAL"
    assert rows["power_watts"]["grade"] == "OPTIMAL"


def test_evaluate_metrics_against_third_party_degraded_session():
    snap = {
        "game_name": "gmod.exe",
        "avg_fps": 6.0,
        "one_percent_low_fps": 4.0,
        "frame_time_p99_ms": 265.25,
        "max_frame_time_ms": 280.0,
        "game_ping_ms": 127.0,
        "icmp_jitter_ms": 28.0,
        "lerp_ms": 101.0,
        "cl_cmdrate": 30,
        "cl_updaterate": 20,
        "rate": 30000,
        "busy_thread_pct": 99.1,
        "cpu_freq_mhz": 2100,
        "bg_hog_pct": 45.0,
        "bg_hog_name": "updater.exe",
        "ram_free_mb": 900,
        "hard_fault_reads_s": 220.0,
        "gpu_temp_c": 85,
        "gpu_watts": 165,
        "system_watts": 285,
    }
    rows = {r["key"]: r for r in optimal_targets.evaluate_metrics_against_third_party(snap, "gmod.exe")}
    assert rows["avg_fps"]["grade"] == "CRITICAL"
    assert rows["one_percent_low_fps"]["grade"] == "CRITICAL"
    assert rows["frame_time_p99_ms"]["grade"] == "CRITICAL"
    assert rows["max_frame_time_ms"]["grade"] == "CRITICAL"
    assert rows["game_ping_ms"]["grade"] == "CRITICAL"
    assert rows["icmp_jitter_ms"]["grade"] == "CRITICAL"
    assert rows["lerp_ms"]["grade"] == "CRITICAL"
    assert rows["source_net_rates"]["grade"] == "WARN"
    assert rows["busy_thread_pct"]["grade"] == "CRITICAL"
    assert rows["bg_hog_pct"]["grade"] == "CRITICAL"
    assert rows["ram_free_mb"]["grade"] == "CRITICAL"
    assert rows["hard_fault_reads_s"]["grade"] == "CRITICAL"
    assert rows["gpu_temp_c"]["grade"] == "CRITICAL"
    assert rows["power_watts"]["grade"] == "CRITICAL"


def test_format_session_detail_includes_third_party_comparison():
    session = {
        "session_id": "test1234",
        "game_name": "gmod.exe",
        "date": "2026-11-10T10:00:00-08:00",
        "fps_source": "PresentMon-2.6.0-x64.exe",
        "frame_count": 1500,
        "captured_seconds": 35.0,
        "avg_fps": 115.6,
        "one_percent_low_fps": 78.2,
        "frame_time_p99_ms": 14.9,
        "max_frame_time_ms": 22.1,
        "avg_ping_ms": 68.5,
        "min_ram_free_mb": 6400,
        "avg_gpu_temp_c": 56.0,
        "avg_gpu_watts": 88.0,
        "avg_system_watts": 168.0,
    }
    detail = performance_audit.format_session_detail(session, "Diagnostic Root Cause")
    assert "THIRD-PARTY OPTIMAL BENCHMARK COMPARISON" in detail
    assert "[OPTIMAL] Average FPS" in detail
    assert "[OPTIMAL] P99 Frame Time" in detail


def test_live_combined_snapshot_normalizes_cpu_and_distinguishes_cores_threads(tmp_path, monkeypatch):
    monkeypatch.setattr(optimal_targets.store, "DATA_DIR", tmp_path)
    monkeypatch.setattr(optimal_targets.psutil, "cpu_count", lambda logical=True: 12 if logical else 6)

    snap = optimal_targets.build_live_combined_snapshot(
        metrics={"cpu": {"percent": 42.0, "physical_cores_count": 6, "logical_threads_count": 12, "freq_mhz": 4100}},
        hud={"fps": 120.0, "low_1pct": 85.0},
        lite_sample={
            "game_cpu_percent_one_core": 498.5,
            "system_context": {
                "top_cpu": [{"name": "ChatGPT", "cpu_pct_one_core": 171.0}],
            },
        },
        external_state={"game_name": "project-reclaimer-client-v0.10.1.exe"},
        game_state={},
    )
    assert snap["physical_cores"] == 6
    assert snap["logical_threads"] == 12
    assert snap["busy_thread_pct"] == 41.5
    assert snap["bg_hog_pct"] == 14.2

    rows = {r["key"]: r for r in optimal_targets.evaluate_metrics_against_third_party(snap, "project-reclaimer-client-v0.10.1.exe")}
    assert "6C / 12T" in rows["busy_thread_pct"]["measured"]
    assert "12 Logical Threads" in rows["busy_thread_pct"]["metric"]
    assert "498.5%" not in rows["busy_thread_pct"]["measured"]
    assert "14.2% CPU (ChatGPT)" == rows["bg_hog_pct"]["measured"]
    assert "171.0%" not in rows["bg_hog_pct"]["measured"]
