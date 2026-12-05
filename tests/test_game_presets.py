"""Unit tests for GameOptimizerPresets, checklists, and 1-click system tuning."""

import pytest
from pc_optimizer import game_presets, crew, cli


def test_game_profiles_structure():
    presets = game_presets.GameOptimizerPresets()
    profiles = presets.get_all_profiles()
    assert len(profiles) >= 5

    required_keys = [
        "id",
        "category",
        "primary_problem",
        "why_it_happens",
        "in_game_checklist",
        "hardware_tuning",
    ]

    for prof in profiles:
        for k in required_keys:
            assert k in prof, f"Missing key '{k}' in profile {prof.get('id')}"
        assert len(prof["in_game_checklist"]) > 0
        if not prof.get("recommendations_only"):
            assert "recommended_gpu_watts" in prof["hardware_tuning"]


def test_extraction_tactical_profile():
    presets = game_presets.GameOptimizerPresets()
    prof = presets.get_profile("extraction_tactical")
    assert prof is not None
    assert prof["id"] == "extraction_tactical"

    # Verify urban map texture setting is present
    checklist = prof["in_game_checklist"]
    urban_setting = any("Streets" in item["setting"] or "Urban" in item["setting"] for item in checklist)
    assert urban_setting, "Expected Urban / Streets lower texture setting in checklist"

    # Verify MIP streaming setting is present
    mip_setting = any("MIP" in item["setting"] for item in checklist)
    assert mip_setting, "Expected MIP streaming setting in checklist"

    # Verify power safety DLSS/FSR
    dlss_setting = any("DLSS" in item["setting"] or "FSR" in item["setting"] for item in checklist)
    assert dlss_setting, "Expected DLSS/FSR setting in checklist"


def test_competitive_tactical_profile():
    presets = game_presets.GameOptimizerPresets()
    prof = presets.get_profile("competitive_tactical")
    assert prof is not None

    checklist = prof["in_game_checklist"]
    uefi_setting = any("UEFI" in item["setting"] or "VAN9003" in item["reason"] for item in checklist)
    assert uefi_setting, "Expected UEFI Secure Boot check in competitive profile"

    fps_cap_setting = any("FPS" in item["setting"] for item in checklist)
    assert fps_cap_setting, "Expected FPS Limiter in competitive profile for 300W power safety"


def test_apply_system_tuning():
    presets = game_presets.GameOptimizerPresets()
    res = presets.apply_system_tuning_for_profile("extraction_tactical")
    assert res["status"] == "success"
    assert res["profile_id"] == "extraction_tactical"
    assert res["gpu_power_limit_watts"] == 100  # clamped to the GPU safety ceiling
    assert "freed_ram_mb" in res
    assert "available_physical_ram_gb" in res


def test_invalid_profile():
    presets = game_presets.GameOptimizerPresets()
    res = presets.apply_system_tuning_for_profile("non_existent_id")
    assert res["status"] == "error"


def test_crew_game_presets():
    engine = crew.CrewEngine()
    guide = engine.game_guide()
    assert len(guide) >= 5

    prof = engine.game_guide("extraction_tactical")
    assert prof["id"] == "extraction_tactical"

    res = engine.apply_profile("extraction_tactical")
    assert res["status"] == "success"


def test_cli_game_presets(capsys):
    import sys
    orig_argv = sys.argv
    try:
        sys.argv = ["pc_optimizer", "game-guide", "extraction_tactical"]
        cli.main()
        captured = capsys.readouterr()
        assert "extraction_tactical" in captured.out
        assert "Streets" in captured.out or "Urban" in captured.out
    finally:
        sys.argv = orig_argv
