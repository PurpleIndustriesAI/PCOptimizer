"""Terminal guard decision logic: classification, input detection, action choice."""
from pc_optimizer import terminal_guard as tg


def test_classic_console_class_is_a_terminal():
    assert tg.is_console_window("ConsoleWindowClass", "python.exe") is True
    assert tg.is_console_window("CASCADIA_HOSTING_WINDOW_CLASS", "WindowsTerminal.exe") is True


def test_terminal_process_without_console_class_is_a_terminal():
    assert tg.is_console_window("SomeHostClass", "powershell.exe") is True
    assert tg.is_console_window("", "cmd.exe") is True


def test_non_terminal_window_is_ignored():
    assert tg.is_console_window("Chrome_WidgetWin_1", "brave.exe") is False
    assert tg.is_console_window("TkTopLevel", "pythonw.exe") is False


def test_command_and_script_launches_are_non_interactive():
    # A PowerShell metrics probe: runs a command and exits -> hide it.
    assert tg.wants_user_input("powershell.exe", ["-NoProfile", "-Command", "Get-Counter"]) is False
    assert tg.wants_user_input("cmd.exe", ["/c", "powercfg", "/query"]) is False
    assert tg.wants_user_input("python.exe", ["C:\\scripts\\probe.py"]) is False
    assert tg.wants_user_input("powershell.exe", ["-File", "run.ps1"]) is False


def test_bare_and_keep_open_shells_want_input():
    assert tg.wants_user_input("powershell.exe", []) is True
    assert tg.wants_user_input("cmd.exe", []) is True
    assert tg.wants_user_input("cmd.exe", ["/k", "doskey"]) is True


def test_unknown_console_flasher_defaults_to_hide():
    # Unknown short-lived console with no recognizable interactive signal.
    assert tg.wants_user_input("conhost.exe", ["0xffffffff", "-ForceV1"]) is False


def test_decide_action_hides_non_interactive():
    assert tg.decide_action(True, input_wanted=False, has_side_display=True) == "hide"
    assert tg.decide_action(True, input_wanted=False, has_side_display=False) == "hide"


def test_decide_action_routes_interactive_to_side_display():
    assert tg.decide_action(True, input_wanted=True, has_side_display=True) == "side_display"


def test_decide_action_keeps_interactive_visible_when_no_side_display():
    # Never hide a terminal that wants input and cannot be moved: input would be lost.
    assert tg.decide_action(True, input_wanted=True, has_side_display=False) == "leave_visible_logged"


def test_non_terminal_action_is_ignore():
    assert tg.decide_action(False, input_wanted=False, has_side_display=True) == "ignore"


def test_toggle_round_trips_through_settings(monkeypatch):
    saved = {}
    monkeypatch.setattr(tg.store, "load_settings", lambda: dict(saved))

    def _save(s):
        saved.clear()
        saved.update(s)
        return True

    monkeypatch.setattr(tg.store, "save_settings", _save)
    assert tg.is_enabled() is True              # default on when unset
    assert tg.set_enabled(False) is True
    assert saved.get("terminal_guard_enabled") is False
    assert tg.is_enabled() is False
    tg.set_enabled(True)
    assert tg.is_enabled() is True
