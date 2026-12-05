"""Unit tests for Side Display Window Placement & Gaming Protection."""

import sys
import pytest
from pc_optimizer import display_manager, crew, cli


def test_get_all_monitors():
    monitors = display_manager.get_all_monitors()
    assert len(monitors) >= 1

    primary = display_manager.get_primary_monitor()
    assert primary is not None
    assert primary.primary is True
    assert primary.width > 0
    assert primary.height > 0
    assert primary.work_width > 0
    assert primary.work_height > 0


def test_side_displays_and_preference():
    monitors = display_manager.get_all_monitors()
    sides = display_manager.get_side_monitors()

    # Preferred side display (auto)
    preferred = display_manager.get_preferred_side_display("auto")
    assert preferred is not None

    # Right side display
    pref_right = display_manager.get_preferred_side_display("right")
    assert pref_right is not None

    # Left side display
    pref_left = display_manager.get_preferred_side_display("left")
    assert pref_left is not None

    # If side displays exist, verify they are classified as non-primary
    if len(monitors) > 1:
        assert len(sides) >= 1
        assert preferred.primary is False


def test_calculate_side_display_geometry():
    # Test calculating geometry for a 1240x780 window on preferred side display
    w, h, x, y, geom = display_manager.calculate_side_display_geometry(1240, 780, preference="auto")
    assert w > 0
    assert h > 0
    assert "x" in geom
    assert "+" in geom

    side = display_manager.get_preferred_side_display("auto")
    # Verify clamped width fits comfortably on the side monitor
    assert w <= side.work_width

    # Verify coordinates center within the working area bounds
    assert x >= side.work_left
    assert x + w <= side.work_right
    assert y >= side.work_top
    assert y + h <= side.work_bottom


def test_side_display_router_lifecycle(monkeypatch):
    # The actual desktop router may be running. A lifecycle unit test must not
    # acquire its production mutex or compete with real window placement.
    import os
    from types import SimpleNamespace
    from pc_optimizer import screen_protection
    monkeypatch.setattr(screen_protection, 'os', SimpleNamespace(
        name='test', environ=os.environ, getpid=os.getpid))
    router = display_manager.SideDisplayRouter(
        preference="auto",
        enabled=True,
        only_when_gaming=True,
        poll_interval=0.5,
    )
    status = router.get_status()
    assert status["router_enabled"] is True
    assert status["preference"] == "auto"
    assert "primary_monitor" in status
    assert "preferred_side_display" in status

    router.start()
    assert router.is_alive() is True

    router.set_preference("right")
    assert router.preference == "right"

    router.set_enabled(False)
    assert router.enabled is False

    router.stop()
    assert router.is_alive() is False


def test_crew_side_display_methods():
    engine = crew.CrewEngine()
    status = engine.side_display_status()
    assert "primary_monitor" in status
    assert "preferred_side_display" in status

    # Toggle routing
    res = engine.side_display_set_routing("on")
    assert res["status"] == "enabled"
    assert res["success"] is True

    # Set preference
    res_pref = engine.side_display_set_pref("right")
    assert res_pref["preference"] == "right"
    assert res_pref["success"] is True

    # Sweep all
    res_sweep = engine.side_display_sweep_all()
    assert res_sweep["status"] == "success"
    assert "moved_windows_count" in res_sweep


def test_cli_side_display(capsys):
    orig_argv = sys.argv
    try:
        sys.argv = ["pc_optimizer", "side-display", "status"]
        cli.main()
        captured = capsys.readouterr()
        assert "primary_monitor" in captured.out
        assert "preferred_side_display" in captured.out
    finally:
        sys.argv = orig_argv
