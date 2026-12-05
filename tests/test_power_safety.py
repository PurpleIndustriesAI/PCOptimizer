"""The 300 W supply in this PC lost power with the GPU already held at 100 W (2026-10-22).

These tests pin the optimizer to that proven limit: no path may raise the GPU above the
safety ceiling or switch CPU turbo back on unless the owner explicitly changes the setting.
The conftest replaces both functions with test doubles, so the real ones are captured at
import time and run here against a fake subprocess, so no hardware is touched.
"""
import subprocess

import pytest

from pc_optimizer import game_presets, power, store

REAL_APPLY_SAFE_CAPS = power.PowerManager.apply_safe_caps
REAL_RESTORE_TURBO = game_presets.restore_cpu_turbo_boost


@pytest.fixture
def recorded_commands(monkeypatch):
    calls = []

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, *args, **kwargs):
        calls.append(list(cmd))
        return Done()

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, *a, **k: calls.append(list(cmd)))
    return calls


def _manager_reading(monkeypatch, current_limit=200.0, calls=None):
    pm = power.PowerManager()

    def limit_now():
        # Reads back whatever the last "-pl" command set, like the real driver would.
        applied = [c[c.index("-pl") + 1] for c in (calls or []) if "-pl" in c]
        return (40.0, float(applied[-1]) if applied else current_limit, 50, 0)

    monkeypatch.setattr(pm, "_query_gpu_power", limit_now)
    if hasattr(pm, "_query_gpu_limits"):  # newer builds read the driver's settable range
        monkeypatch.setattr(pm, "_query_gpu_limits", lambda: (100.0, 200.0))
    return pm


def _pl_values(calls):
    """Power limits passed to nvidia-smi, however the executable path is spelled."""
    return [c[c.index("-pl") + 1] for c in calls if "-pl" in c]


def _flat(calls):
    return [" ".join(c) for c in calls]


def test_budget_for_300w_supply_never_recommends_more_than_100w():
    budget = power.PowerManager().calculate_power_budget(300)
    assert budget["gpu_recommended_limit"] <= 100.0
    assert budget["cpu_recommended_watts"] <= 65.0


def test_cap_above_safety_ceiling_is_refused_without_touching_the_gpu(recorded_commands, monkeypatch):
    pm = _manager_reading(monkeypatch, calls=recorded_commands)
    ok, msg = REAL_APPLY_SAFE_CAPS(pm, 150)
    assert ok is False
    assert "100" in msg
    assert not any("-pl" in c for c in _flat(recorded_commands))


def test_cap_at_the_safety_ceiling_is_applied(recorded_commands, monkeypatch):
    pm = _manager_reading(monkeypatch, calls=recorded_commands)
    ok, _ = REAL_APPLY_SAFE_CAPS(pm, 100)
    assert ok is True
    assert "100" in _pl_values(recorded_commands)


def test_default_cap_uses_the_safety_ceiling(recorded_commands, monkeypatch):
    pm = _manager_reading(monkeypatch, calls=recorded_commands)
    ok, _ = REAL_APPLY_SAFE_CAPS(pm, None)
    assert ok is True
    assert "100" in _pl_values(recorded_commands)


def test_owner_can_change_the_safety_ceiling_in_settings(recorded_commands, monkeypatch):
    store.save_settings({"gpu_safety_ceiling_watts": 120})
    pm = _manager_reading(monkeypatch, calls=recorded_commands)
    ok, _ = REAL_APPLY_SAFE_CAPS(pm, 120)
    assert ok is True
    assert "120" in _pl_values(recorded_commands)


def test_turbo_restore_is_refused_by_default(recorded_commands):
    ok, msg = REAL_RESTORE_TURBO()
    assert ok is False
    assert "turbo" in msg.lower()
    assert recorded_commands == []


def test_turbo_restore_runs_only_when_the_owner_allows_it(recorded_commands):
    store.save_settings({"allow_cpu_turbo": True})
    ok, _ = REAL_RESTORE_TURBO()
    assert ok is True
    assert any("PROCTHROTTLEMAX" in c for c in _flat(recorded_commands))


def test_game_profile_tuning_is_clamped_to_the_safety_ceiling():
    res = game_presets.GameOptimizerPresets().apply_system_tuning_for_profile("extraction_tactical")
    assert res["status"] == "success"
    assert res["gpu_power_limit_watts"] <= 100
