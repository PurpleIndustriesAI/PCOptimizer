"""Application freeze/stutter watcher: pure episode logic and log reading."""
from pc_optimizer import app_hang_watch as ahw


def test_episode_opens_and_closes_with_duration():
    t = ahw.EpisodeTracker(min_seconds=0.0)
    assert t.update(100.0, {1: {"pid": 1, "process": "a.exe", "title": "A"}}) == []
    done = t.update(101.5, {})
    assert len(done) == 1
    onset, end, duration, meta = done[0]
    assert onset == 100.0 and end == 101.5
    assert abs(duration - 1.5) < 1e-6
    assert meta["process"] == "a.exe"


def test_episode_below_minimum_is_dropped():
    t = ahw.EpisodeTracker(min_seconds=0.5)
    t.update(0.0, {7: {"pid": 7}})
    assert t.update(0.2, {}) == []  # 0.2s < 0.5s


def test_episode_above_minimum_is_kept():
    t = ahw.EpisodeTracker(min_seconds=0.5)
    t.update(0.0, {7: {"pid": 7, "process": "chrome.exe"}})
    kept = t.update(0.8, {})
    assert len(kept) == 1 and kept[0][2] >= 0.5


def test_two_concurrent_episodes_tracked_independently():
    t = ahw.EpisodeTracker(min_seconds=0.0)
    t.update(0.0, {1: {"pid": 1}, 2: {"pid": 2}})
    done = t.update(1.0, {2: {"pid": 2}})  # key 1 cleared, key 2 still active
    assert len(done) == 1 and done[0][3]["pid"] == 1
    rest = t.update(2.0, {})
    assert len(rest) == 1 and rest[0][3]["pid"] == 2


def test_flush_closes_open_episodes():
    t = ahw.EpisodeTracker(min_seconds=0.0)
    t.update(0.0, {5: {"pid": 5}})
    flushed = t.flush(2.0)
    assert len(flushed) == 1 and abs(flushed[0][2] - 2.0) < 1e-6
    assert t.flush(3.0) == []  # nothing left open


def test_recent_hangs_handles_missing_log(tmp_path, monkeypatch):
    monkeypatch.setattr(ahw, "LOG_PATH", tmp_path / "absent.jsonl")
    assert ahw.recent_hangs() == []


def test_recent_hangs_reads_lines(tmp_path, monkeypatch):
    log = tmp_path / "app-hangs.jsonl"
    log.write_text(
        '{"kind":"freeze","process":"a.exe"}\n{"kind":"stutter","process":"b.exe"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(ahw, "LOG_PATH", log)
    events = ahw.recent_hangs(limit=5)
    assert [e["kind"] for e in events] == ["freeze", "stutter"]
