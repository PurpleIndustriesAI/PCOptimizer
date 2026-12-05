"""Tests for Game Orientation & Resolution Adaptation Engine."""
import pytest
from pc_optimizer import game_orientation


def test_game_orientation_manager_init():
    mgr = game_orientation.GameOrientationManager()
    assert mgr is not None


def test_get_all_game_resolutions():
    mgr = game_orientation.GameOrientationManager()
    res_list = mgr.get_all_game_resolutions()
    assert isinstance(res_list, list)
    assert len(res_list) >= 4
    game_names = [g["game"] for g in res_list]
    assert "Garry's Mod" in game_names
    assert "Counter-Strike 2" in game_names
    assert "VRChat" in game_names
    assert "Halo" in game_names


def test_gmod_resolution_detection_and_switch(tmp_path, monkeypatch):
    mgr = game_orientation.GameOrientationManager()
    cfg_dir = tmp_path / "garrysmod" / "cfg"
    cfg_dir.mkdir(parents=True)
    autoexec = cfg_dir / "autoexec.cfg"
    (tmp_path / "hl2.exe").write_text("", encoding="utf-8")

    monkeypatch.setattr(mgr, "find_gmod_paths", lambda: {
        "game_dir": tmp_path,
        "autoexec_cfg": autoexec,
        "config_cfg": cfg_dir / "config.cfg",
    })

    # Set Portrait on a portrait primary monitor
    monkeypatch.setattr(game_orientation, "get_primary_display_profile", lambda: ("portrait", 1080, 1920))
    ok, msg = mgr.set_gmod_resolution("portrait", 1080, 1920)
    assert ok is True
    assert "PORTRAIT" in msg
    assert autoexec.exists()
    content = autoexec.read_text(encoding="utf-8")
    assert "mat_setvideomode 1080 1920 1" in content

    # Query
    q = mgr.get_gmod_resolution()
    assert q["detected"] is True
    assert q["orientation"] == "portrait"
    assert q["width"] == 1080
    assert q["height"] == 1080 or q["height"] == 1920

    # Set Portrait when primary monitor is Landscape (1920x1080): must clamp autoexec.cfg to 1920x1080
    # so Source Engine D3D9 startup never rejects 1080x1920 and falls back to 640x480
    monkeypatch.setattr(game_orientation, "get_primary_display_profile", lambda: ("landscape", 1920, 1080))
    ok_clamp, _ = mgr.set_gmod_resolution("portrait", 1080, 1920)
    assert ok_clamp is True
    assert "mat_setvideomode 1920 1080 1" in autoexec.read_text(encoding="utf-8")

    # Set Landscape
    ok2, msg2 = mgr.set_gmod_resolution("landscape", 1920, 1080)
    assert ok2 is True
    assert "LANDSCAPE" in msg2
    content2 = autoexec.read_text(encoding="utf-8")
    assert "mat_setvideomode 1920 1080 1" in content2


def test_cs2_resolution_switch(tmp_path, monkeypatch):
    mgr = game_orientation.GameOrientationManager()
    video_txt = tmp_path / "cs2_video.txt"
    video_txt.write_text('"video-config"\n{\n\t"setting.defaultres"\t\t"1920"\n\t"setting.defaultresheight"\t\t"1080"\n}\n', encoding="utf-8")

    monkeypatch.setattr(mgr, "find_cs2_video_txt", lambda: video_txt)

    # Set Portrait
    ok, msg = mgr.set_cs2_resolution("portrait", 1080, 1920)
    assert ok is True
    txt = video_txt.read_text(encoding="utf-8")
    assert '"setting.defaultres"\t\t"1080"' in txt
    assert '"setting.defaultresheight"\t\t"1920"' in txt

    # Set Landscape
    ok2, msg2 = mgr.set_cs2_resolution("landscape", 1920, 1080)
    assert ok2 is True
    txt2 = video_txt.read_text(encoding="utf-8")
    assert '"setting.defaultres"\t\t"1920"' in txt2
    assert '"setting.defaultresheight"\t\t"1080"' in txt2


def test_auto_orientation_sentinel_toggle():
    mgr = game_orientation.GameOrientationManager()
    sentinel = game_orientation.AutoOrientationSentinel(manager=mgr)
    sentinel.set_enabled(True)
    assert sentinel.enabled is True
    sentinel.set_enabled(False)
    assert sentinel.enabled is False
    # Restore enabled
    sentinel.set_enabled(True)


def test_sentinel_known_games_includes_gmod_win64():
    sentinel = game_orientation.AutoOrientationSentinel()
    assert "gmod_win64.exe" in sentinel.KNOWN_GAMES
    assert sentinel.KNOWN_GAMES["gmod_win64.exe"] == "gmod"
    assert "cs2.exe" in sentinel.KNOWN_GAMES
    assert "vrchat.exe" in sentinel.KNOWN_GAMES
