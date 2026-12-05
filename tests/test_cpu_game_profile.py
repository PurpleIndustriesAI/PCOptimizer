"""Game-time CPU profile: applies, restores, survives crashes, never touches limits."""
import json
import sys

import pytest

from pc_optimizer import cpu_game_profile as cgp

SCHEME = "aba4c4b2-5584-48b4-84f8-cf01a01f5e81"


class FakeApi:
    def __init__(self):
        self.values = {"36687f9e-e3a5-4dbf-b1dc-15eb381c6863": 33, "36687f9e-e3a5-4dbf-b1dc-15eb381c6864": 33,
                       "0cc5b647-c1df-4637-891a-dec35c318583": 4, "893dee8e-2bef-41e0-89c6-b55d0929964c": 5,
                       "be337238-0d82-4146-a960-4f3749d470c7": 3, "bc5038f7-23e0-4960-96da-33abaf5935ec": 100}
        self.applied = 0
        self.fail_write = False

    def active_scheme(self):
        return SCHEME

    def read(self, scheme, setting):
        return self.values[setting]

    def write(self, scheme, setting, value):
        if self.fail_write:
            raise OSError(5, "denied")
        assert setting not in cgp.NEVER_WRITTEN
        self.values[setting] = value

    def apply(self, scheme):
        self.applied += 1


@pytest.fixture
def win(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")


def test_game_start_applies_and_exit_restores_exactly(tmp_path, win):
    api = FakeApi()
    before = dict(api.values)
    profile = cgp.CpuGameProfile(api, tmp_path / "state.json")
    result = profile.sync(True)
    assert result["status"] == "applied"
    assert result["values"] == {"PERFEPP": 0, "PERFEPP1": 0, "CPMINCORES": 100, "PROCTHROTTLEMIN": 100, "PERFBOOSTMODE": 2}
    assert (tmp_path / "state.json").exists()
    profile.sync(True)  # steady state: no rewrite
    assert api.applied == 1
    assert profile.sync(False)["status"] == "restored"
    assert api.values == before
    assert not (tmp_path / "state.json").exists()


def test_maximum_state_and_limits_are_never_written(tmp_path, win):
    api = FakeApi()
    cgp.CpuGameProfile(api, tmp_path / "s.json").sync(True)
    assert api.values["bc5038f7-23e0-4960-96da-33abaf5935ec"] == 100
    assert not set(cgp.GAME_SETTINGS) & set(cgp.NEVER_WRITTEN)


def test_crash_left_profile_is_restored_on_next_start(tmp_path, win):
    api = FakeApi()
    before = dict(api.values)
    cgp.CpuGameProfile(api, tmp_path / "s.json").sync(True)  # app "crashes" here
    restarted = cgp.CpuGameProfile(api, tmp_path / "s.json")
    assert restarted.recover()["status"] == "restored"
    assert api.values == before


def test_failed_write_rolls_back_and_reports(tmp_path, win):
    api = FakeApi()
    before = dict(api.values)
    api.fail_write = True
    profile = cgp.CpuGameProfile(api, tmp_path / "s.json")
    assert profile.sync(True)["status"] == "failed"
    api.fail_write = False
    profile.recover()
    assert api.values == before


def test_disabled_setting_keeps_the_plan(tmp_path, win):
    api = FakeApi()
    before = dict(api.values)
    cgp.CpuGameProfile(api, tmp_path / "s.json", enabled=lambda: False).sync(True)
    assert api.values == before


@pytest.mark.skipif(sys.platform != "win32", reason="powrprof is Windows only")
def test_real_powrprof_reads_the_active_plan():
    api = cgp.PowrProf()
    scheme = api.active_scheme()
    assert len(scheme) == 36
    assert 0 <= api.read(scheme, "893dee8e-2bef-41e0-89c6-b55d0929964c") <= 100
