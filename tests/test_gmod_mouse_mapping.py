import pytest
from pc_optimizer import game_orientation

def test_source_games_default_to_fit_profile():
    settings = {}
    for proc in ("gmod.exe", "gmod_win64.exe", "hl2.exe", "GMOD.EXE"):
        assert game_orientation.get_orientation_profile(settings, proc) == "fit"
    # Other games default to fill unless configured
    assert game_orientation.get_orientation_profile(settings, "cs2.exe") == "fill"
    assert game_orientation.get_orientation_profile(settings, "vrchat.exe") == "fill"

def test_explicit_orientation_profile_override():
    settings = {"orientation_profiles": {"gmod.exe": "fill", "cs2.exe": "fit"}}
    assert game_orientation.get_orientation_profile(settings, "gmod.exe") == "fill"
    assert game_orientation.get_orientation_profile(settings, "cs2.exe") == "fit"

def test_update_steam_launch_options(tmp_path, monkeypatch):
    user_cfg = tmp_path / "123456" / "config"
    user_cfg.mkdir(parents=True)
    vdf = user_cfg / "localconfig.vdf"
    vdf.write_text('"UserLocalConfigStore"\n{\n\t"Apps"\n\t{\n\t\t"4000"\n\t\t{\n\t\t\t"Playtime"\t\t"100"\n\t\t}\n\t}\n}\n', encoding="utf-8")

    monkeypatch.setattr(game_orientation.Path, "exists", lambda self: True)
    # Test update function directly on a mock vdf
    from pathlib import Path
    steam_userdata = tmp_path
    monkeypatch.setattr(game_orientation, "Path", lambda p: steam_userdata if "userdata" in str(p) else Path(p))

    ok = game_orientation.update_steam_launch_options("4000", "-condebug -adapter 2 -w 1080 -h 1920 -windowed -noborder")
    assert ok is True
    updated_txt = vdf.read_text(encoding="utf-8")
    assert "LaunchOptions" in updated_txt
    assert "-adapter 2 -w 1080 -h 1920" in updated_txt
