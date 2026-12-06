"""Unit tests for bulk download throttling (never pause) and WASAPI sound classification."""
from pc_optimizer import download_throttle as dt
from pc_optimizer import sound_events as se


def test_clamp_kbps_never_pauses():
    assert dt.clamp_kbps(0) == dt.MIN_KBPS
    assert dt.clamp_kbps(-500) == dt.MIN_KBPS
    assert dt.clamp_kbps(2000) == 2000
    assert dt.clamp_kbps(999999) == dt.MAX_KBPS
    assert dt.clamp_kbps("not-a-number") == dt.DEFAULT_KBPS


def test_read_config_defaults_and_overrides():
    cfg = dt.read_config({})
    assert cfg["enabled"] is True
    assert cfg["throttle_kbps"] == dt.DEFAULT_KBPS
    assert cfg["never_pause"] is True

    cfg2 = dt.read_config({"download_throttle_enabled": False, "download_throttle_kbps": 1500})
    assert cfg2["enabled"] is False
    assert cfg2["throttle_kbps"] == 1500


def test_patch_steam_vdf_updates_rate_without_pausing():
    sample = '\t\t"Steam"\n\t\t{\n\t\t\t"DownloadThrottleKbps"\t\t"16000"\n\t\t}\n'
    updated, prev = dt.patch_steam_vdf_text(sample, 2000)
    assert prev == 16000
    assert '"DownloadThrottleKbps"\t\t"2000"' in updated

    updated2, prev2 = dt.patch_steam_vdf_text(sample, 0)
    assert prev2 == 16000
    assert f'"DownloadThrottleKbps"\t\t"{dt.MIN_KBPS}"' in updated2


def test_classify_audio_burst():
    # System sound spike -> caught
    assert se.classify_audio_burst(True, "taskhostw.exe", 0.15, False, "Game.exe") == "system_sound"
    # Already active -> not logged repeatedly
    assert se.classify_audio_burst(True, "taskhostw.exe", 0.15, True, "Game.exe") is None
    # Foreground game audio -> ignored
    assert se.classify_audio_burst(False, "Game.exe", 0.35, False, "Game.exe") is None
    # Background remote desktop audio spike -> caught
    assert se.classify_audio_burst(False, "RemoteAccessCoreClient.exe", 0.12, False, "Game.exe") == "background_audio_burst"
    # Below threshold -> ignored
    assert se.classify_audio_burst(True, "taskhostw.exe", 0.001, False, "Game.exe") is None
