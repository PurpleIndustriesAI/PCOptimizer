import json
import time
from pathlib import Path
from pc_optimizer import perf_overlay, gmod_repair, incidents


def test_evaluator_detects_bad_fps_and_logs_why(tmp_path, monkeypatch):
    monkeypatch.setattr(perf_overlay, "STATE_FILE", tmp_path / "perf-warning-state.json")
    monkeypatch.setattr(perf_overlay, "JSONL_LOG_FILE", tmp_path / "perf-warnings.jsonl")
    monkeypatch.setattr(perf_overlay, "TEXT_LOG_FILE", tmp_path / "perf-warnings.log")

    ev = perf_overlay.PerfWarningEvaluator(target_fps=60.0)
    sample = {
        "monotonic": 100.0,
        "foreground": True,
        "not_responding": False,
        "avg_fps": 12.4,
        "one_percent_low_fps": 5.1,
        "frame_time_p99_ms": 185.0,
        "max_frame_time_ms": 240.0,
        "game_ping_ms": 128.0,
        "game_ping_source": "Source UDP A2S (203.0.113.10:27019)",
        "icmp_ms": 34.0,
        "icmp_status": "reply",
        "server_endpoint": "203.0.113.10:27019",
        "game_cpu_percent_one_core": 98.5,
        "ram_free_mb": 4800,
        "system_context": {
            "top_cpu": [
                {"name": "gmod", "cpu_pct_one_core": 99},
                {"name": "python", "cpu_pct_one_core": 142},
            ]
        },
    }
    state = ev.evaluate(sample, game_name="gmod.exe", game_pid=34980)
    assert state["active"] is True
    assert "bad_fps" in state["triggers"]
    assert "frame_time_spike" in state["triggers"]
    assert "high_ping" in state["triggers"]
    assert "PERF WARNING:" in state["headline"]
    assert "Observed:" in state["why_line"]
    assert any("python" in c for c in state["why_causes"])
    assert any("203.0.113.10:27019" in c for c in state["why_causes"])

    assert (tmp_path / "perf-warning-state.json").is_file()
    assert (tmp_path / "perf-warnings.jsonl").is_file()
    assert (tmp_path / "perf-warnings.log").is_file()
    logged = json.loads((tmp_path / "perf-warnings.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert logged["game_pid"] == 34980
    assert logged["metrics"]["avg_fps"] == 12.4

    # Healthy sample within hold window keeps warning visible briefly
    healthy = {
        "monotonic": 102.0,
        "foreground": True,
        "not_responding": False,
        "avg_fps": 118.0,
        "frame_time_p99_ms": 14.0,
        "max_frame_time_ms": 18.0,
        "game_ping_ms": 54.0,
    }
    held = ev.evaluate(healthy, game_name="gmod.exe", game_pid=34980)
    assert held["active"] is True

    ev.clear()
    assert perf_overlay.read_warning_state()["active"] is False


def test_heal_console_missing_assets_creates_vmt_and_silent_wav(tmp_path):
    gmod_dir = tmp_path / "garrysmod"
    gmod_dir.mkdir(parents=True)
    clog = gmod_dir / "console.log"
    clog.write_text(
        '11/10/2026 - 07:55:57: CMaterial::PrecacheVars: error loading vmt file for models/props_interiors/sconce02a\n'
        '11/10/2026 - 07:55:58: KeyValues Error: RecursiveLoadFromBuffer:  got NULL key in file materials/models/props/rpd/locker2.vmt\n'
        '11/10/2026 - 07:55:59: Failed to load sound "vo\\episode_1\\npc\\male01\\cit_evac_casualty08.wav", file probably missing from disk/repository\n',
        encoding="utf-8",
    )
    res = gmod_repair.heal_console_missing_assets(tmp_path)
    assert res["status"] == "applied"
    assert res["created"] == 3
    assert (gmod_dir / "materials/models/props_interiors/sconce02a.vmt").is_file()
    assert (gmod_dir / "materials/models/props/rpd/locker2.vmt").is_file()
    wav_path = gmod_dir / "sound/vo/episode_1/npc/male01/cit_evac_casualty08.wav"
    assert wav_path.is_file()
    assert wav_path.read_bytes()[:4] == b"RIFF"


def test_game_sampler_discovers_server_from_console_and_probes_a2s(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(incidents, "window_health", lambda pid: {"foreground": True, "not_responding": False})
    gmod_dir = tmp_path / "garrysmod"
    gmod_dir.mkdir(parents=True)
    (gmod_dir / "console.log").write_text("Connecting to 203.0.113.10:27019...\n", encoding="utf-8")

    sampler = incidents.GameSampler(os.getpid(), game_path=tmp_path)
    monkeypatch.setattr(sampler, "_probe_a2s_ping", lambda now: (54.2, "reply"))
    row = sampler.sample()
    assert row["server_endpoint"] == "203.0.113.10:27019"
    assert row["game_ping_ms"] == 54.2
    assert "Source UDP A2S" in row["game_ping_source"]


def test_game_sampler_never_probes_a2s_for_non_source_game(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(incidents, "window_health", lambda pid: {"foreground": True, "not_responding": False})
    sampler = incidents.GameSampler(os.getpid(), game_path=tmp_path)
    # Process is python.exe and tmp_path has no garrysmod/hl2 folder -> not Source
    assert sampler._is_source_engine() is False
    ms, status = sampler._probe_a2s_ping(100.0)
    assert ms is None
    assert status == "disabled_non_source"


def test_game_sampler_reclaimer_passive_client_log(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(incidents, "window_health", lambda pid: {"foreground": True, "not_responding": False})
    # Set up dummy Reclaimer client.log
    logs_dir = tmp_path / "Logs"
    logs_dir.mkdir(parents=True)
    clog = logs_dir / "client.log"
    from datetime import datetime
    stamp = datetime.now().strftime("%H:%M:%S.%f")[:12]
    clog.write_text(
        "[host] state 11 session 0x289ed07e000 error None\n"
        f"{stamp} [online] peer 0xeacd2d268887a759 at 46.110.56.75:49176: rtt 92.5 ms (min 75.2) loss in 2.1% out 0.0% sent 100 pkt\n",
        encoding="utf-8"
    )

    sampler = incidents.GameSampler(os.getpid(), game_path=tmp_path)
    monkeypatch.setattr(sampler, "_is_reclaimer_or_reach", lambda: True)
    monkeypatch.setattr(sampler, "_find_reclaimer_client_log", lambda: clog)

    row = sampler.sample()
    assert row["game_ping_ms"] == 92.5
    assert row["game_ping_source"] == "Project Reclaimer native peer RTT"
    assert row["server_endpoint"] == "46.110.56.75:49176"
    assert row["packet_loss_in_pct"] == 2.1
    assert row["server_probe_status"] == "reply"


def test_diagnose_why_normalizes_cpu_percentages_to_100_max(tmp_path, monkeypatch):
    monkeypatch.setattr(perf_overlay, "STATE_FILE", tmp_path / "perf-warning-state.json")
    monkeypatch.setattr(perf_overlay, "JSONL_LOG_FILE", tmp_path / "perf-warnings.jsonl")
    monkeypatch.setattr(perf_overlay, "TEXT_LOG_FILE", tmp_path / "perf-warnings.log")
    monkeypatch.setattr(perf_overlay, "_read_gmod_cpu_status", lambda: {})
    monkeypatch.setattr(perf_overlay.os, "cpu_count", lambda: 12)

    ev = perf_overlay.PerfWarningEvaluator(target_fps=60.0)
    sample = {
        "monotonic": 200.0,
        "foreground": True,
        "not_responding": False,
        "avg_fps": 22.0,
        "frame_time_p99_ms": 80.0,
        "max_frame_time_ms": 140.0,
        "game_cpu_percent_one_core": 261.0,
        "system_context": {
            "top_cpu": [
                {"name": "python", "cpu_pct_one_core": 667.0},
                {"name": "MsMpEng", "cpu_pct_one_core": 117.0},
            ]
        },
    }
    state = ev.evaluate(sample, game_name="project-reclaimer-client-v0.10.1.exe", game_pid=33372)
    assert "667%" not in state["why_line"]
    assert "python (56% CPU)" in state["why_line"]
    assert "MsMpEng (10% CPU)" in state["why_line"]

    # Also test game CPU total normalization when no background hog dominates
    sample_game_only = {
        "monotonic": 212.0,
        "foreground": True,
        "not_responding": True,
        "avg_fps": 10.0,
        "game_cpu_percent_one_core": 261.0,
        "system_context": {"top_cpu": []},
    }
    ev2 = perf_overlay.PerfWarningEvaluator(target_fps=60.0)
    state2 = ev2.evaluate(sample_game_only, game_name="project-reclaimer-client-v0.10.1.exe", game_pid=33372)
    assert "261%" not in state2["why_line"]
    assert "22% total" in state2["why_line"]


def test_tail_warnings_and_trigger_test_warning_sanitize_legacy_entries(tmp_path, monkeypatch):
    state_file = tmp_path / "perf-warning-state.json"
    jsonl_file = tmp_path / "perf-warnings.jsonl"
    monkeypatch.setattr(perf_overlay, "STATE_FILE", state_file)
    monkeypatch.setattr(perf_overlay, "JSONL_LOG_FILE", jsonl_file)
    monkeypatch.setattr(perf_overlay.os, "cpu_count", lambda: 12)

    empty = perf_overlay.read_warning_state()
    assert isinstance(empty, dict) and empty["active"] is False

    jsonl_file.write_text(
        json.dumps({
            "active": True,
            "timestamp": "2026-11-16T17:58:00-08:00",
            "why_line": "Observed: Background CPU use: python (667% of a core), ChatGPT (280% core) + Game CPU 233% across cores + Game busiest thread 142% of one logical processor",
            "why_causes": ["Background CPU use: python (667% of a core)"],
            "metrics": {"avg_fps": 28.0, "game_cpu_pct": 498.5},
        }) + "\n",
        encoding="utf-8",
    )
    rows = perf_overlay.tail_warnings(limit=5)
    assert len(rows) == 1
    assert "667%" not in rows[0]["why_line"]
    assert "280%" not in rows[0]["why_line"]
    assert "233%" not in rows[0]["why_line"]
    assert "56% CPU" in rows[0]["why_line"]
    assert "23% CPU" in rows[0]["why_line"]
    assert "19% across cores" in rows[0]["why_line"]
    assert "100% of one logical processor" in rows[0]["why_line"]
    assert rows[0]["metrics"]["game_cpu_pct"] == 41.5

    test_state = perf_overlay.trigger_test_warning(duration_seconds=5.0)
    assert test_state["active"] is True
    assert test_state["manual_test"] is True
    loaded = perf_overlay.read_warning_state()
    assert loaded["active"] is True
    assert "TEST OVERLAY" in loaded["headline"]

