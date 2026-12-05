"""Tests for low-level process and memory management routines."""
import os
import sys
import pytest

from pc_optimizer import low_level


def test_self_memory_priority():
    pid = os.getpid()
    orig = low_level.get_memory_priority(pid)
    assert orig in (1, 2, 3, 4, 5, -1)

    # Test setting to low (paging preferred)
    res = low_level.set_memory_priority(pid, 2)
    if sys.platform == "win32":
        assert res is True
        assert low_level.get_memory_priority(pid) == 2

    # Restore to normal
    res = low_level.set_memory_priority(pid, 5)
    if sys.platform == "win32":
        assert res is True
        assert low_level.get_memory_priority(pid) == 5


def test_empty_working_set_self():
    pid = os.getpid()
    res = low_level.empty_working_set(pid)
    if sys.platform == "win32":
        assert res is True


def test_cpu_priority_self():
    pid = os.getpid()
    orig = low_level.get_cpu_priority(pid)
    assert orig in ("High", "AboveNormal", "Normal", "BelowNormal", "Idle", "Unknown")

    # Set to BelowNormal
    res = low_level.set_cpu_priority(pid, "BelowNormal")
    assert res is True
    assert low_level.get_cpu_priority(pid) == "BelowNormal"

    # Restore to Normal
    res = low_level.set_cpu_priority(pid, "Normal")
    assert res is True
    assert low_level.get_cpu_priority(pid) == "Normal"


def test_cpu_affinity_self():
    pid = os.getpid()
    affinity = low_level.get_cpu_affinity(pid)
    assert isinstance(affinity, list)
    assert len(affinity) >= 1

    # Pin to first core and then restore
    res = low_level.set_cpu_affinity(pid, [0])
    if sys.platform == "win32":
        assert res is True
        assert low_level.get_cpu_affinity(pid) == [0]
        # Restore full affinity
        low_level.set_cpu_affinity(pid, affinity)


def test_reassignment_helpers():
    import subprocess

    pid = os.getpid()
    # Safety: the optimizer must never page itself out
    own = low_level.reassign_to_paging_file(pid)
    assert own.get("skipped") is True

    # A throwaway non-game child process is eligible
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"],
                             creationflags=0x08000000 if sys.platform == 'win32' else 0)
    try:
        r = low_level.reassign_to_paging_file(child.pid)
        if not r.get("skipped"):
            assert r["memory_priority"] == 1
            assert "working_set_before_mb" in r and "freed_mb" in r
    finally:
        child.kill()

    p = low_level.prioritize_in_real_ram(pid)
    assert p["pid"] == pid
    assert p["memory_priority"] == 5

    # Reset
    low_level.set_cpu_priority(pid, "Normal")


def test_system_flush_fails_closed_without_admin(monkeypatch):
    monkeypatch.setattr(low_level, '_memory_list_command', lambda command: False)
    res = low_level.flush_system_memory_lists()
    assert set(res) == {"modified_list_flushed", "low_priority_standby_purged"}
    assert all(isinstance(v, bool) for v in res.values())
    assert not any(res.values())
