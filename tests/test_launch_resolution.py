from types import SimpleNamespace

import pytest
from pc_optimizer.launch_resolution import LaunchResolutionPolicy, cs2_native_config, gmod_native_config


def monitor(width=1920, height=1080, device="main", primary=True):
    return SimpleNamespace(width=width, height=height, device=device, primary=primary)


VIDEO = '"video.cfg"\n{\n"setting.defaultres" "1280"\n"setting.defaultresheight" "768"\n"setting.aspectratiomode" "2"\n"setting.msaa_samples" "4"\n}\n'


def policy(tmp_path, inventory=lambda: set(), monitors=lambda: [monitor()]):
    path = tmp_path / "cs2_video.txt"
    path.write_text(VIDEO)
    return LaunchResolutionPolicy({"cs2": path}, inventory, monitors), path


def test_low_resolution_and_wrong_aspect_are_prepared_with_backup(tmp_path):
    p, path = policy(tmp_path)
    result = p.reconcile({"native_launch_resolution": True})["games"]["cs2"]
    assert result["status"] == "prepared_for_next_launch"
    saved = path.read_text()
    assert '"setting.defaultres" "1920"' in saved
    assert '"setting.defaultresheight" "1080"' in saved
    assert '"setting.aspectratiomode" "1"' in saved
    assert '"setting.msaa_samples" "4"' in saved
    assert path.with_name(result["backup"].split("\\")[-1]).exists()
    assert p.reconcile({"native_launch_resolution": True})["games"]["cs2"]["status"] == "ready_for_next_launch"


def test_running_game_and_exit_flush_are_never_changed(tmp_path):
    names = {"cs2.exe"}
    p, path = policy(tmp_path, lambda: names)
    assert p.reconcile({"native_launch_resolution": True}, 0)["games"]["cs2"]["status"] == "waiting_for_game_exit"
    names.clear()
    assert p.reconcile({"native_launch_resolution": True}, 5)["games"]["cs2"]["status"] == "waiting_for_config_flush"
    assert path.read_text() == VIDEO
    assert p.reconcile({"native_launch_resolution": True}, 10)["games"]["cs2"]["status"] == "prepared_for_next_launch"


def test_relaunch_during_preparation_prevents_write(tmp_path):
    calls = iter([set(), {"cs2.exe"}])
    p, path = policy(tmp_path, lambda: next(calls))
    assert p.reconcile({"native_launch_resolution": True})["games"]["cs2"]["status"] == "error"
    assert path.read_text() == VIDEO


def test_actual_monitor_dimensions_and_disconnected_target(tmp_path):
    p, path = policy(tmp_path, monitors=lambda: [monitor(2560, 1440)])
    assert p.reconcile({"native_launch_resolution": True})["games"]["cs2"]["width"] == 2560
    result = p.reconcile({"native_launch_resolution": True, "native_launch_monitors": {"cs2": "missing"}})
    assert result["games"]["cs2"]["status"] == "monitor_unavailable"


def test_disabled_and_failed_inventory_leave_configuration_untouched(tmp_path):
    def failed():
        raise OSError("inventory unavailable")
    p, path = policy(tmp_path, failed)
    assert not p.reconcile({})["enabled"]
    with pytest.raises(OSError):
        p.reconcile({"native_launch_resolution": True})
    assert path.read_text() == VIDEO


def test_gmod_preserves_commands_and_uses_primary_native_dimensions():
    original = '// user note\r\nmat_setvideomode 640 480 1\r\nbind "x" "say hello"\r\n'
    saved = gmod_native_config(original, 2560, 1440)
    assert 'bind "x" "say hello"' in saved
    assert 'mat_setvideomode 2560 1440 1\r\n' in saved
    assert saved == gmod_native_config(saved, 2560, 1440)


@pytest.mark.parametrize("text", ['"video.cfg"\n{}\n{}', VIDEO.replace('"setting.defaultres" "1280"', '"setting.defaultres" "1280"\n"setting.defaultres" "640"')])
def test_ambiguous_config_is_rejected(text):
    with pytest.raises(ValueError):
        cs2_native_config(text, 1920, 1080)
