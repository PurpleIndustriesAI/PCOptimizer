from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pc_optimizer import game_booster, interactive_apps, launcher_warmup, store


SETTINGS = {"responsive_app_names": ["ChatGPT.exe", "ChatGPT Classic.exe", "codex.exe"],
            "responsive_app_paths": [r"D:\Core\electron.exe"]}


def test_exact_core_path_and_full_app_family_without_unrelated_runtimes():
    rows = [(10, "ChatGPT.exe", r"C:\Apps\ChatGPT.exe", 5),
            (11, "helper.exe", r"C:\Apps\helper.exe", 10),
            (12, "node.exe", r"C:\Apps\node.exe", 11),
            (20, "electron.exe", r"d:/core/electron.exe", 5),
            (21, "python.exe", r"C:\Python\python.exe", 20),
            (30, "electron.exe", r"D:\Other\electron.exe", 5),
            (31, "python.exe", r"C:\Python\python.exe", 5),
            (32, "ChatGPT.exe", "", 5)]
    assert interactive_apps.selected_pids(list(reversed(rows)), SETTINGS) == {10, 11, 12, 20, 21}
    assert interactive_apps.selected_pids(rows, {}) == set()


def test_windows_and_launched_games_remain_outside_app_policy():
    rows = [(10, "ChatGPT.exe", r"C:\Apps\ChatGPT.exe", 5),
            (11, "conhost.exe", r"C:\Windows\System32\conhost.exe", 10),
            (12, "gmod.exe", r"D:\Games\gmod.exe", 10),
            (13, "helper.exe", r"D:\Games\helper.exe", 12)]
    assert interactive_apps.selected_pids(rows, SETTINGS) == {10}


@pytest.mark.parametrize("gaming", [False, True])
def test_selected_apps_keep_memory_protection_and_respect_game_priority(gaming):
    rows = [(10, "ChatGPT.exe", r"C:\Apps\ChatGPT.exe", False, 500),
            (20, "electron.exe", r"D:\Core\electron.exe", False, 500),
            (30, "brave.exe", r"C:\Apps\brave.exe", False, 500)]
    if gaming:
        rows.append((40, "gmod.exe", r"D:\Games\gmod.exe", True, 500))
    result = game_booster.build_desired_priorities(
        rows, {10, 20}, True, set(), {"chatgpt.exe"}, {10, 20})
    expected = "Normal" if gaming else "AboveNormal"
    assert result[10][1:] == (expected, 5)
    assert result[20][1:] == (expected, 5)
    if gaming:
        assert result[30][1:] == ("BelowNormal", 2)
        assert result[40][1:] == ("AboveNormal", 5)
    else:
        assert 30 not in result


class Process:
    def __init__(self, cpus):
        self.cpus = list(cpus)
    def create_time(self): return 100
    def is_running(self): return True
    def cpu_affinity(self, cpus=None):
        if cpus is not None: self.cpus = cpus
        return self.cpus


def api():
    return Mock(open=Mock(return_value=123), set_cpu_sets=Mock(return_value=True),
                set_eco_qos=Mock(return_value=True), set_io_priority=Mock(return_value=True))


def test_native_policy_removes_throttling_and_preserves_other_affinity_limits():
    p, native = Process([0, 1, 4, 5]), api()
    result = interactive_apps.apply_native(10, lambda pid: p, lambda: native)
    assert result["allowed"] == [4, 5]
    native.set_cpu_sets.assert_called_once_with(123, None)
    native.set_eco_qos.assert_called_once_with(123, False)
    native.set_io_priority.assert_called_once_with(123, 2)
    native.close.assert_called_once_with(123)


def test_conflicting_affinity_is_reported_without_broadening():
    p = Process([0, 1])
    with pytest.raises(OSError, match="no permitted CPU"):
        interactive_apps.apply_native(10, lambda pid: p, lambda: pytest.fail("No native calls"))
    assert p.cpus == [0, 1]


def test_native_failure_is_not_reported_as_verified():
    native = api()
    native.set_eco_qos.return_value = False
    with pytest.raises(OSError, match="incomplete"):
        interactive_apps.apply_native(10, lambda pid: Process([2, 3]), lambda: native)
    native.close.assert_called_once_with(123)


def test_changed_process_identity_is_refused():
    p = Process([0, 1, 2])
    p.create_time = Mock(side_effect=[100, 101])
    with pytest.raises(OSError, match="identity changed"):
        interactive_apps.apply_native(10, lambda pid: p, lambda: pytest.fail("No native calls"))
    assert p.cpus == [0, 1, 2]


def test_launcher_trim_excludes_core_and_helpers(monkeypatch):
    def proc(pid, name, exe, parent):
        return SimpleNamespace(pid=pid, info={"pid": pid, "name": name, "exe": exe, "ppid": parent},
                               memory_info=lambda: SimpleNamespace(rss=1024**3))
    procs = [proc(20, "electron.exe", r"D:\Core\electron.exe", 5),
             proc(21, "python.exe", r"C:\Python\python.exe", 20),
             proc(30, "unrelated.exe", r"D:\Other\unrelated.exe", 5)]
    monkeypatch.setattr(store, "load_settings", lambda: SETTINGS)
    warmup = launcher_warmup.LauncherWarmup(lambda *args: False, dry_run=True,
                                            process_iter=lambda attrs: procs)
    _, _, candidates = warmup._scan()
    assert warmup.trim(candidates, 999)["processes_trimmed"] == 1
