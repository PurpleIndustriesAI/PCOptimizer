"""Tests for Power Management and Hardware PSU Safety Controller."""
import pytest
from pc_optimizer import power


def test_calculate_power_budget_300w():
    pm = power.PowerManager()
    budget = pm.calculate_power_budget(300)
    assert budget["psu_wattage"] == 300
    assert budget["safe_system_ceiling"] <= 275.0
    assert budget["gpu_recommended_limit"] >= 100.0
    assert budget["gpu_recommended_limit"] <= 175.0
    assert budget["projected_managed_peak"] <= 275.0
    assert budget["is_stock_dangerous"] is True  # 352W stock peak exceeds 300W PSU!


def test_calculate_power_budget_custom():
    pm = power.PowerManager()
    budget_500 = pm.calculate_power_budget(500)
    assert budget_500["psu_wattage"] == 500
    # Ceiling capped at 275W safe ceiling or 90%
    assert budget_500["safe_system_ceiling"] == 275.0


def test_power_telemetry():
    pm = power.PowerManager()
    tel = pm.get_power_telemetry()
    assert "total_system_watts" in tel
    assert "psu_wattage" in tel
    assert "gpu" in tel
    assert "cpu" in tel
    assert "status" in tel
    assert tel["total_system_watts"] > 0
