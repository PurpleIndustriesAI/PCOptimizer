from datetime import datetime, timezone
from types import SimpleNamespace

from pc_optimizer import auto_incidents, game_booster, game_orientation, gmod_watch, perf_overlay


def test_recorder_keeps_game_when_focus_moves_to_non_game(monkeypatch):
    rows = [SimpleNamespace(pid=1, info={"name": "cs2.exe", "exe": "C:/cs2.exe", "create_time": 10}),
            SimpleNamespace(pid=2, info={"name": "other.exe", "exe": "C:/other.exe", "create_time": 20})]
    monkeypatch.setattr(gmod_watch, "active_game", lambda: None)
    monkeypatch.setattr(auto_incidents.psutil, "process_iter", lambda attrs: rows)
    monkeypatch.setattr(game_booster, "is_game_process", lambda *args: True)
    monkeypatch.setattr(game_booster, "get_foreground_process_name", lambda: "chat.exe")
    assert auto_incidents.active_any_game(preferred_pid=1)["pid"] == 1
    monkeypatch.setattr(game_booster, "get_foreground_process_name", lambda: "other.exe")
    assert auto_incidents.active_any_game(preferred_pid=1)["pid"] == 2
    rows.pop(0)
    assert auto_incidents.active_any_game(preferred_pid=1)["pid"] == 2


def test_hud_distinguishes_icmp_and_stale_frames():
    row = {"time": datetime.fromtimestamp(100, timezone.utc).isoformat(), "active": True,
           "avg_fps": 120, "last_frame_age_seconds": 1, "icmp_ms": 45,
           "frame_time_p99_ms": 18, "saved_count": 3, "game_name": "cs2.exe"}
    state = perf_overlay.recording_hud_state(row, now=101)
    assert "FPS 120" in state["headline"]
    assert "Internet ICMP 45 ms; game ping unavailable" in state["why_line"]
    row["last_frame_age_seconds"] = 8
    state = perf_overlay.recording_hud_state(row, now=101)
    assert "FPS unavailable" in state["headline"] and "P99" not in state["headline"]
    assert perf_overlay.recording_hud_state(row, now=113) is None
    row["game_ping_ms"] = 77
    row["game_ping_source"] = "Native log"
    assert "77 ms (Native log)" in perf_overlay.recording_hud_state(row, now=101)["why_line"]


def test_ping_spike_label_identifies_icmp_and_records(monkeypatch, tmp_path):
    for key, filename in (("STATE_FILE", "state.json"), ("JSONL_LOG_FILE", "events.jsonl"), ("TEXT_LOG_FILE", "events.log")):
        monkeypatch.setattr(perf_overlay, key, tmp_path / filename)
    monkeypatch.setattr(perf_overlay, "_read_gmod_cpu_status", lambda: {})
    ev = perf_overlay.PerfWarningEvaluator()
    state = ev.evaluate({"monotonic": 100, "icmp_ms": 180, "icmp_status": "reply"}, "cs2.exe", 1)
    assert "ICMP: 180ms" in state["headline"]
    assert state["metrics"]["ping_source"] == "ICMP"
    assert (tmp_path / "events.jsonl").exists()


def test_unknown_causes_are_not_fabricated(monkeypatch):
    monkeypatch.setattr(perf_overlay, "_read_gmod_cpu_status", lambda: {})
    assert perf_overlay.diagnose_why({}, []) == ["Cause not determined from measured telemetry"]


def test_no_automatic_defender_mutation(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Must not launch antivirus changes")
    monkeypatch.setattr(game_booster.subprocess, "run", forbidden)
    assert game_booster.ensure_defender_game_exclusions() is False


def test_cs2_live_display_guard_runs_before_win32_access(monkeypatch):
    class NoWindowCalls:
        def __getattr__(self, name):
            raise AssertionError("Must not modify running competitive game window")
    monkeypatch.setattr(game_orientation, "user32", NoWindowCalls())
    assert game_orientation.GameOrientationManager().adapt_single_window(1, "CS2.exe", "landscape") is False
