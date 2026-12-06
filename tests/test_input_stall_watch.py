"""Mouse-movement stall watcher: pure StallDetector logic and helpers."""
from pc_optimizer import input_stall_watch as isw


def _det():
    return isw.StallDetector(open_seconds=0.18, min_counts=16, gap_seconds=0.6)


def test_normal_tracking_never_opens_an_episode():
    d = _det()
    # Cursor moves with the device on every event: healthy tracking.
    for i in range(10):
        ep = d.on_move(i * 0.05, 5, 0, 100 + i * 5, 100)
        assert ep is None
    assert d.open_episode is None


def test_stall_opens_then_closes_on_cursor_resume():
    d = _det()
    # Device keeps moving but the cursor is pinned at (100, 100).
    assert d.on_move(0.00, 5, 0, 100, 100) is None
    assert d.on_move(0.10, 6, 0, 100, 100) is None
    assert d.on_move(0.25, 6, 0, 100, 100) is None  # crosses open_seconds + min_counts
    assert d.open_episode is not None
    d.on_click(0.55)
    # Cursor finally moves: the episode completes.
    ep = d.on_move(1.00, 3, 0, 130, 100)
    assert ep is not None
    assert ep["onset"] == 0.00
    assert ep["end"] == 1.00
    assert abs(ep["duration"] - 1.00) < 1e-6
    assert ep["reason"] == "cursor_resumed"
    assert ep["clicks"] == 1
    assert ep["max_accum"] >= 16
    assert d.open_episode is None


def test_small_movement_below_threshold_does_not_open():
    d = _det()
    # A tiny nudge while frozen: enough elapsed time but far under min_counts.
    d.on_move(0.0, 2, 0, 50, 50)
    d.on_move(0.5, 2, 0, 50, 50)  # only 4 counts total, well under 16
    assert d.open_episode is None


def test_open_requires_both_time_and_counts():
    d = _det()
    # Enough counts immediately, but not enough elapsed time yet.
    d.on_move(0.00, 20, 0, 10, 10)
    assert d.open_episode is None  # 0s < open_seconds
    d.on_move(0.30, 1, 0, 10, 10)  # now past open_seconds and over min_counts
    assert d.open_episode is not None


def test_tick_closes_with_movement_ceased_after_gap():
    d = _det()
    d.on_move(0.00, 20, 0, 10, 10)
    d.on_move(0.30, 5, 0, 10, 10)  # opens; last_move = 0.30
    assert d.open_episode is not None
    assert d.on_tick(0.50) is None  # gap not yet reached
    ep = d.on_tick(1.00)            # 1.00 - 0.30 >= 0.6
    assert ep is not None
    assert ep["reason"] == "movement_ceased"
    assert ep["end"] == 0.30


def test_flush_closes_open_episode():
    d = _det()
    d.on_move(0.00, 20, 0, 10, 10)
    d.on_move(0.30, 5, 0, 10, 10)
    ep = d.flush(2.0)
    assert ep is not None
    assert ep["reason"] == "flush"
    assert d.open_episode is None


def test_clicks_outside_an_episode_are_ignored():
    d = _det()
    d.on_click(0.0)  # no open episode: must not raise, must not count anywhere
    assert d.open_episode is None


def test_active_injectors_returns_a_list():
    # Read-only live scan; we only assert the shape so it is not flaky.
    result = isw.active_injectors()
    assert isinstance(result, list)
    for row in result:
        assert "process" in row and "pid" in row
