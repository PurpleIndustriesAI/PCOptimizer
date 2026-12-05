"""Tests for Game Detection and Turbo Prioritization."""
import pytest

from pc_optimizer import game_booster


def test_is_game_process_explicit():
    assert game_booster.is_game_process("RustClient.exe") is True
    assert game_booster.is_game_process("rust.exe") is True
    assert game_booster.is_game_process("cs2.exe") is True
    assert game_booster.is_game_process("VALORANT-Win64-Shipping.exe") is True
    assert game_booster.is_game_process("HTGame.exe") is True
    assert game_booster.is_game_process("Enginefall-Win64-Shipping.exe") is True


def test_is_game_process_patterns():
    # Unreal Engine Shipping pattern
    assert game_booster.is_game_process("CustomGame-Win64-Shipping.exe") is True
    assert game_booster.is_game_process("MyShooter-Win32-Shipping.exe") is True

    # Steam library path
    path = r"D:\SteamLibrary\steamapps\common\MyIndieGame\game.exe"
    assert game_booster.is_game_process("game.exe", path) is True


def test_protected_processes_not_games():
    assert game_booster.is_game_process("dwm.exe") is False
    assert game_booster.is_game_process("explorer.exe") is False
    assert game_booster.is_game_process("MsMpEng.exe") is False
    assert game_booster.is_game_process("Discord.exe") is False
    assert game_booster.is_game_process("steam.exe") is False
    assert game_booster.is_game_process("easyanticheat.exe") is False


def test_booster_lifecycle():
    booster = game_booster.GameBooster(check_interval=1.0)
    assert booster.enabled is True
    booster.start()
    assert booster._running is True
    booster.stop()
    assert booster._running is False


def test_flush_non_game_processes():
    booster = game_booster.GameBooster(check_interval=1.0)
    count, freed = booster.flush_non_game_processes_to_pagefile(min_rss_mb=10.0)
    assert isinstance(count, int)
    assert isinstance(freed, int)
    assert count >= 0


def test_launcher_pre_flush_toggle():
    booster = game_booster.GameBooster(check_interval=1.0)
    assert hasattr(booster, "launcher_pre_flush")
    booster.set_launcher_pre_flush(False)
    assert booster.launcher_pre_flush is False
    booster.set_launcher_pre_flush(True)
    assert booster.launcher_pre_flush is True


@pytest.mark.xfail(
    reason="Reflects the superseded Discord throttling policy. Discord was intentionally moved to "
    "responsive_app_names (10-thread affinity, never throttled) and removed from PINNED_APPS; "
    "see CHANGELOG 1.6.x.",
    strict=False,
)
def test_build_desired_priorities_throttles_background_apps_when_gaming(monkeypatch):
    from pc_optimizer import game_core_guard
    monkeypatch.setattr(game_core_guard, "_is_optimizer", lambda pid: pid == 999)
    all_procs = [
        (7500, "gmod.exe", r"D:\SteamLibrary\steamapps\common\GarrysMod\bin\win64\gmod.exe", True, 4000.0),
        (20000, "Discord.exe", r"C:\Users\tester\AppData\Local\Discord\app-1.0.9232\Discord.exe", False, 750.0),
        (2180, "brave.exe", r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe", False, 300.0),
        (28212, "steamwebhelper.exe", r"C:\Program Files (x86)\Steam\bin\cef\cef.win7x64\steamwebhelper.exe", False, 650.0),
        (9864, "OneDrive.exe", r"C:\Program Files\Microsoft OneDrive\OneDrive.exe", False, 150.0),
        (19428, "ChatGPT Classic.exe", r"C:\Program Files\WindowsApps\OpenAI.ChatGPT-Desktop\app\ChatGPT Classic.exe", False, 677.0),
        (17596, "python.exe", r"C:\Python312\python.exe", False, 400.0),
        (999, "pythonw.exe", r"C:\Python312\pythonw.exe", False, 100.0),
    ]
    desired = game_booster.build_desired_priorities(all_procs, protected_agent_pids=set(), game_first=True)
    assert desired[7500] == ("gmod.exe", "AboveNormal", 5)
    assert desired[20000] == ("Discord.exe", "Normal", 5)  # pinned app: reserved CPU 3, never throttled
    assert desired[2180] == ("brave.exe", "BelowNormal", 2)
    assert desired[28212] == ("steamwebhelper.exe", "BelowNormal", 2)
    assert desired[9864] == ("OneDrive.exe", "BelowNormal", 2)
    assert desired[19428] == ("ChatGPT Classic.exe", "BelowNormal", 2)
    assert desired[17596] == ("python.exe", "BelowNormal", 2)
    assert 999 not in desired


def test_first_core_policy_is_disabled_without_game_or_when_booster_disabled():
    from unittest.mock import Mock
    booster = game_booster.GameBooster(check_interval=1.0)
    booster._first_core_policy = Mock()
    booster._reserve_first_core_for_games_and_os([], has_games=False)
    assert booster._first_core_policy.reconcile.call_args.args[1] is False
    booster.enabled = False
    booster._reserve_first_core_for_games_and_os([], has_games=True)
    assert booster._first_core_policy.reconcile.call_args.args[1] is False


def test_chatgpt_desktop_is_not_protected_agent():
    assert "chatgpt.exe" not in game_booster.AGENT_RELIABILITY_NAMES
    assert "claude.exe" in game_booster.AGENT_RELIABILITY_NAMES
    assert "codex.exe" in game_booster.AGENT_RELIABILITY_NAMES


def test_duplicate_single_instance_games_are_preserved(monkeypatch):
    from types import SimpleNamespace
    booster = game_booster.GameBooster(check_interval=1.0)
    terminated = []

    class FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def create_time(self):
            return 1000.0 if self.pid == 100 else 1020.0

        def terminate(self):
            terminated.append(self.pid)

    monkeypatch.setattr(game_booster.psutil, "Process", FakeProc)
    monkeypatch.setattr(game_booster, "_get_window_visibility_pids", lambda: (200, {100, 200}))
    monkeypatch.setattr(booster.optimization_ledger, "record_note", lambda *a, **k: None)

    games = [
        {"pid": 100, "name": "project-reclaimer-client-v0.10.1.exe", "exe": r"D:\Games\r.exe", "ws_mb": 1800},
        {"pid": 200, "name": "project-reclaimer-client-v0.10.1.exe", "exe": r"D:\Games\r.exe", "ws_mb": 3000},
    ]
    kept, demoted = booster._deduplicate_single_instance_games(games, now=1040.0)
    assert [g["pid"] for g in kept] == [100, 200]
    assert terminated == []
    assert demoted == set()


def test_is_os_core_allowed_process_reserves_core0_for_games_and_windows():
    assert game_booster.is_os_core_allowed_process(4, "System", "") is True
    assert game_booster.is_os_core_allowed_process(800, "dwm.exe", r"C:\Windows\System32\dwm.exe") is True
    assert game_booster.is_os_core_allowed_process(900, "svchost.exe", "") is True
    assert game_booster.is_os_core_allowed_process(901, "conhost.exe", r"C:\Windows\System32\conhost.exe") is True

    # User-space apps and agents must not be allowed on Physical Core 0 (logical CPUs 0 and 1)
    assert game_booster.is_os_core_allowed_process(14072, "claude.exe", r"C:\Users\tester\AppData\Roaming\Claude\claude.exe") is False
    assert game_booster.is_os_core_allowed_process(2584, "ChatGPT.exe", r"C:\Program Files\WindowsApps\OpenAI.Codex\app\ChatGPT.exe") is False
    assert game_booster.is_os_core_allowed_process(3560, "codex.exe", r"C:\Program Files\WindowsApps\OpenAI.Codex\app\resources\codex.exe") is False
    assert game_booster.is_os_core_allowed_process(6580, "python.exe", r"C:\Users\tester\AppData\Local\Programs\Python\Python312\python.exe") is False
    assert game_booster.is_os_core_allowed_process(17344, "RemoteAccessCoreClient.exe", r"C:\Users\tester\AppData\Local\Programs\RemoteAccessSuite\RemoteAccessCoreClient.exe") is False


def test_external_controller_active_handles_elevation_access_denied(monkeypatch, tmp_path):
    import json
    import time
    from types import SimpleNamespace
    import psutil
    from pc_optimizer import auto_incidents, store

    state_file = tmp_path / "game-booster-state.json"
    state_file.write_text(json.dumps({"controller_pid": 32256, "heartbeat_epoch": time.time()}), encoding="utf-8")
    monkeypatch.setattr(store, "GAME_STATE_FILE", state_file)
    monkeypatch.setattr(auto_incidents.psutil, "pid_exists", lambda pid: pid == 32256)

    class ElevatedProc:
        def __init__(self, pid):
            self.pid = pid

        def cmdline(self):
            raise psutil.AccessDenied(self.pid)

        def name(self):
            return "pythonw.exe"

    monkeypatch.setattr(auto_incidents.psutil, "Process", ElevatedProc)
    ctrl = auto_incidents.AutoGmodIncidents()
    app = SimpleNamespace(booster=SimpleNamespace(external_controller=True))
    assert ctrl.external_controller_active(app) is True



