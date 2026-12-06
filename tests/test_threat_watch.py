"""Resource-hog / evasion detector: monitoring-tool ID, hog + evasion logic, scoring, tracker."""
from pc_optimizer import threat_watch as tw


def test_monitoring_tool_detection():
    assert tw.is_monitoring_tool("taskmgr.exe")
    assert tw.is_monitoring_tool("ProcessHacker.exe")
    assert tw.is_monitoring_tool("procmon64.exe")
    assert not tw.is_monitoring_tool("notepad.exe")


def test_active_monitor_names_sorted_unique():
    assert tw.active_monitor_names(["notepad.exe", "Taskmgr.exe", "procmon.exe", "taskmgr.exe"]) == \
        ["procmon.exe", "taskmgr.exe"]


def test_sustained_hog_threshold():
    assert tw.is_sustained_hog(40)
    assert not tw.is_sustained_hog(3)


def test_evasion_drop_signature():
    assert tw.evasion_drop(45, 0.5)       # busy -> near idle = the tell
    assert not tw.evasion_drop(45, 30)    # stayed busy
    assert not tw.evasion_drop(5, 0)      # was never busy


def test_suspicion_score_flags_hidden_hog_in_temp():
    score, reasons = tw.suspicion_score({
        "name": "svhost.exe", "avg_cpu": 60, "no_window": True,
        "exe": r"C:\Users\x\AppData\Local\Temp\svhost.exe",
    })
    assert score >= 4
    assert any("CPU" in r for r in reasons)


def test_suspicion_score_ignores_known_heavy():
    score, _ = tw.suspicion_score({"name": "MsMpEng.exe", "avg_cpu": 80, "no_window": True, "exe": ""})
    assert score == 0


def test_suspicion_score_evasion_adds_weight():
    base, _ = tw.suspicion_score({"name": "x.exe", "avg_cpu": 40, "no_window": False, "exe": "c:\\prog\\x.exe"})
    ev, reasons = tw.suspicion_score({"name": "x.exe", "avg_cpu": 40, "no_window": False,
                                      "exe": "c:\\prog\\x.exe", "evasion": True})
    assert ev > base
    assert any("collapses" in r for r in reasons)


def test_evasion_tracker_detects_drop_when_monitor_opens():
    t = tw.EvasionTracker()
    t.update([{"pid": 100, "name": "miner.exe", "cpu": 50}], monitor_open=False)
    t.update([{"pid": 100, "name": "miner.exe", "cpu": 50}], monitor_open=True)   # monitor opens
    events = t.update([{"pid": 100, "name": "miner.exe", "cpu": 0.3}], monitor_open=True)
    assert any(e["pid"] == 100 for e in events)


def test_evasion_tracker_no_false_positive_when_process_stays_busy():
    t = tw.EvasionTracker()
    t.update([{"pid": 1, "name": "a", "cpu": 50}], monitor_open=False)
    t.update([{"pid": 1, "name": "a", "cpu": 50}], monitor_open=True)
    assert t.update([{"pid": 1, "name": "a", "cpu": 48}], monitor_open=True) == []
