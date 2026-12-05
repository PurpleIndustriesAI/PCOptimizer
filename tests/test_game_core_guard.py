"""Game core guard: sustained hogs are confined while gaming and released afterwards."""
import sys

import pytest

from pc_optimizer import game_core_guard as gcg


class FakeWin:
    def __init__(self):
        self.state = {}
        self.unopenable = set()

    def background_cpu_set(self, wide=False):
        return [266, 267] if wide else [260, 261, 262, 263]

    def open(self, pid):
        return None if pid in self.unopenable else pid

    def close(self, handle):
        pass

    def set_cpu_sets(self, h, ids):
        self.state.setdefault(h, {})["cpu_sets"] = ids
        return True

    def set_eco_qos(self, h, on):
        self.state.setdefault(h, {})["eco"] = on
        return True

    def set_io_priority(self, h, level):
        self.state.setdefault(h, {})["io"] = level
        return True

    def pin_to_logical(self, h, logical):
        self.state.setdefault(h, {})["pin"] = 1 << logical
        return True

    def restore_full_affinity(self, h):
        self.state.setdefault(h, {})["pin"] = None
        return True


def sample(*procs):
    return {"proc_usage": [dict(name=n, pid=p, cpu_pct_one_core=c, io_bps=io) for n, p, c, io in procs]}


@pytest.fixture
def guard(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    return gcg.GameCoreGuard(FakeWin(), is_protected=lambda name: name == "steam")


def test_sustained_cpu_hog_is_confined_with_all_three_levers(guard):
    hog = sample(("powershell", 43676, 90, 0), ("gmod", 44868, 165, 0))
    guard.sync(True, ["gmod.exe"], hog)
    assert not guard.confined  # one sample is not sustained
    guard.sync(True, ["gmod.exe"], hog)
    assert list(guard.confined) == [43676]
    assert guard.api.state[43676] == {"cpu_sets": [260, 261, 262, 263], "eco": True, "io": gcg.IO_PRIORITY_VERY_LOW}
    assert 44868 not in guard.api.state  # the game is never touched


def test_disk_hog_counts_too(guard):
    s = sample(("SearchProtocolHost", 900, 3, 20 * 2**20))
    guard.sync(True, ["gmod.exe"], s); guard.sync(True, ["gmod.exe"], s)
    assert 900 in guard.confined


def test_protected_system_and_unopenable_processes_are_left_alone(guard):
    guard.api.unopenable.add(31312)
    s = sample(("MsMpEng", 6636, 90, 0), ("steam", 5, 90, 0), ("VSSVC", 31312, 60, 0), ("System", 4, 90, 0))
    guard.sync(True, ["gmod.exe"], s); guard.sync(True, ["gmod.exe"], s)
    assert not guard.confined and not guard.api.state


def test_interrupted_streak_does_not_confine(guard):
    guard.sync(True, ["gmod.exe"], sample(("node", 7, 90, 0)))
    guard.sync(True, ["gmod.exe"], sample())
    guard.sync(True, ["gmod.exe"], sample(("node", 7, 90, 0)))
    assert not guard.confined


def test_game_exit_releases_everything(guard):
    s = sample(("powershell", 1, 90, 0))
    guard.sync(True, ["gmod.exe"], s); guard.sync(True, ["gmod.exe"], s)
    guard.sync(False, [], None)
    assert guard.api.state[1] == {"cpu_sets": None, "eco": False, "io": gcg.IO_PRIORITY_NORMAL}
    assert not guard.confined


def test_many_core_game_squeezes_background_onto_the_last_core(guard, monkeypatch):
    monkeypatch.setattr(gcg, "_is_optimizer", lambda pid: False)
    s = sample(("TheMound-Win64-Shipping", 42804, 650, 0), ("Kimi", 77, 20, 0), ("python", 99, 90, 0))
    names = ["TheMound-Win64-Shipping.exe"]
    guard.sync(True, names, s)
    result = guard.sync(True, names, s)
    assert result["wide"] is True
    assert set(guard.confined) == {77, 99}  # 15 % threshold in wide mode
    assert guard.api.state[77]["cpu_sets"] == [266, 267]


def test_confined_hogs_move_when_the_game_widens(guard):
    narrow = sample(("gmod", 1, 150, 0), ("node", 7, 90, 0))
    guard.sync(True, ["gmod.exe"], narrow)
    guard.sync(True, ["gmod.exe"], narrow)
    assert guard.api.state[7]["cpu_sets"] == [260, 261, 262, 263]
    guard.sync(True, ["gmod.exe"], sample(("gmod", 1, 600, 0), ("node", 7, 90, 0)))
    assert guard.api.state[7]["cpu_sets"] == [266, 267]


@pytest.mark.skipif(sys.platform != "win32", reason="CPU sets are Windows only")
def test_real_cpu_set_ids_leave_two_cores_for_the_game():
    w = gcg.Win32()
    ids = w._cpu_set_ids
    assert len(ids) >= gcg.RESERVED_LOGICAL + 2
    assert w.background_cpu_set() == ids[gcg.RESERVED_LOGICAL:]


def test_the_optimizer_itself_is_never_confined(guard, monkeypatch):
    monkeypatch.setattr(gcg, "_is_optimizer", lambda pid: pid == 5)
    s = sample(("gmod", 1, 150, 0), ("pythonw", 5, 90, 0), ("python", 6, 90, 0))
    guard.sync(True, ["gmod.exe"], s); guard.sync(True, ["gmod.exe"], s)
    assert set(guard.confined) == {6}


def test_protected_agents_are_left_alone_unless_the_owner_opts_in(guard, monkeypatch):
    monkeypatch.setattr(gcg, "_is_optimizer", lambda pid: False)
    s = sample(("TheMound-Win64-Shipping", 1, 650, 0), ("Kimi", 42892, 77, 0))
    names = ["TheMound-Win64-Shipping.exe"]
    guard.is_protected = lambda name: name == "Kimi"
    guard.sync(True, names, s); guard.sync(True, names, s)
    assert not guard.confined  # default: agents keep their policy

    guard.agent_may_share_last_core = lambda name: name == "Kimi"
    guard.sync(True, names, s)
    assert guard.api.state[42892] == {"cpu_sets": [266, 267]}  # CPU sets only: no EcoQoS, no I/O change
    guard.sync(False, [], None)
    assert guard.api.state[42892] == {"cpu_sets": None}  # release undoes only what was set


def test_narrow_games_never_touch_protected_agents(guard):
    guard.is_protected = lambda name: True
    guard.agent_may_share_last_core = lambda name: True
    s = sample(("gmod", 1, 150, 0), ("Kimi", 42892, 77, 0))
    guard.sync(True, ["gmod.exe"], s); guard.sync(True, ["gmod.exe"], s)
    assert not guard.confined


def test_win32_affinity_helpers_reserve_and_restore_core0():
    win = object.__new__(gcg.Win32)
    win._first_core_count = 2
    masks = {"proc": 0xFFF, "sys": 0xFFF}

    class FakeK:
        def GetProcessAffinityMask(self, handle, proc_ptr, sys_ptr):
            proc_ptr._obj.value = masks["proc"]
            sys_ptr._obj.value = masks["sys"]
            return True

        def SetProcessAffinityMask(self, handle, new_mask):
            masks["proc"] = int(new_mask)
            return True

    win.k = FakeK()
    assert win.exclude_first_core_affinity(123) is True
    assert masks["proc"] == 0xFFC
    assert win.restore_full_affinity(123) is True
    assert masks["proc"] == 0xFFF
    assert win.pin_to_logical(123, gcg.PINNED_LOGICAL) is True
    assert masks["proc"] == 1 << gcg.PINNED_LOGICAL


@pytest.mark.xfail(
    reason="Discord single-thread pinning was intentionally removed: PINNED_APPS is now empty "
    "and Discord uses 10-thread affinity (cores 1-5). This asserts the superseded pin-to-CPU3 "
    "behavior; see CHANGELOG 1.6.x.",
    strict=False,
)
def test_discord_is_pinned_to_the_reserved_thread_and_never_confined(guard):
    s = sample(("gmod", 1, 150, 0), ("discord", 9, 80, 0))
    guard.sync(True, ["gmod.exe"], s)
    result = guard.sync(True, ["gmod.exe"], s)
    assert not guard.confined  # Discord is never throttled, EcoQoS'd or I/O demoted
    assert list(guard.pinned) == [9]
    assert guard.api.state[9]["pin"] == 1 << gcg.PINNED_LOGICAL
    assert result["pinned"][0]["logical"] == gcg.PINNED_LOGICAL


@pytest.mark.xfail(
    reason="Discord single-thread pinning was intentionally removed: PINNED_APPS is now empty. "
    "This asserts the superseded pin/unpin-on-exit behavior; see CHANGELOG 1.6.x.",
    strict=False,
)
def test_game_exit_unpins_discord(guard):
    s = sample(("gmod", 1, 150, 0), ("discord", 9, 80, 0))
    guard.sync(True, ["gmod.exe"], s)
    guard.sync(True, ["gmod.exe"], s)
    assert 9 in guard.pinned
    guard.sync(False, [], None)
    assert not guard.pinned
    assert guard.api.state[9]["pin"] is None
