"""Device/error-sound event logger: event classification and log reading."""
from pc_optimizer import sound_events as se


def test_classify_known_events():
    assert se.classify_device_event(se.DBT_DEVICEARRIVAL) == "device_arrived"
    assert se.classify_device_event(se.DBT_DEVICEREMOVECOMPLETE) == "device_removed"
    assert se.classify_device_event(se.DBT_DEVNODES_CHANGED) == "device_nodes_changed"


def test_classify_unknown_event_is_none():
    assert se.classify_device_event(0x1234) is None


def test_recent_events_handles_missing_log(tmp_path, monkeypatch):
    monkeypatch.setattr(se, "LOG_PATH", tmp_path / "absent.jsonl")
    assert se.recent_events() == []


def test_recent_events_reads_lines(tmp_path, monkeypatch):
    log = tmp_path / "sound-events.jsonl"
    log.write_text('{"event":"device_removed"}\n{"event":"device_arrived"}\n', encoding="utf-8")
    monkeypatch.setattr(se, "LOG_PATH", log)
    events = se.recent_events(limit=5)
    assert [e["event"] for e in events] == ["device_removed", "device_arrived"]
