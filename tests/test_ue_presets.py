"""Unreal presets: only while the game is closed, minimal edits, exact restore."""
from pc_optimizer import ue_presets as ue

INI = ("[ScalabilityGroups]\r\nsg.ResolutionQuality=74\r\nsg.ViewDistanceQuality=3\r\nsg.ShadowQuality=3\r\n"
       "sg.TextureQuality=3\r\nsg.FoliageQuality=3\r\n\r\n[/Script/TheMound.TMGameUserSettings]\r\n"
       "bUseVSync=True\r\nFrameRateLimit=0.000000\r\n")


def make(tmp_path):
    cfg = tmp_path / "GameUserSettings.ini"
    cfg.write_bytes(INI.encode())
    presets = {"themound-win64-shipping.exe": {**ue.PRESETS["themound-win64-shipping.exe"], "config": cfg}}
    return cfg, ue.UePresets(presets, tmp_path / "state.json")


def test_not_applied_while_the_game_runs(tmp_path):
    cfg, p = make(tmp_path)
    p.sync(["TheMound-Win64-Shipping.exe"])
    assert cfg.read_bytes() == INI.encode()


def test_applies_only_cpu_heavy_groups_and_the_frame_cap(tmp_path):
    cfg, p = make(tmp_path)
    result = p.sync(["gmod.exe"])["games"]["themound-win64-shipping.exe"]
    text = cfg.read_text()
    assert "sg.ShadowQuality=2" in text and "sg.ViewDistanceQuality=2" in text and "sg.FoliageQuality=2" in text
    assert "sg.TextureQuality=3" in text and "sg.ResolutionQuality=74" in text  # untouched
    assert "FrameRateLimit=60.000000" in text
    assert b"sg.ShadowQuality=2\r\n" in cfg.read_bytes()  # Windows line endings kept
    assert result["changed_from"]["sg.ShadowQuality"] == "3"


def test_second_sync_is_a_no_op_and_restore_is_exact(tmp_path):
    cfg, p = make(tmp_path)
    p.sync([])
    assert p.sync([])["games"]["themound-win64-shipping.exe"]["status"] == "already_applied"
    assert p.restore("themound-win64-shipping.exe")["status"] == "restored"
    assert cfg.read_bytes() == INI.encode()


def test_game_resetting_its_file_gets_the_preset_again(tmp_path):
    cfg, p = make(tmp_path)
    p.sync([])
    cfg.write_bytes(INI.encode())  # the game rewrote Epic on exit
    assert p.sync([])["games"]["themound-win64-shipping.exe"]["status"] == "applied"
    p.restore("themound-win64-shipping.exe")
    assert cfg.read_bytes() == INI.encode()  # backup is the very first original
