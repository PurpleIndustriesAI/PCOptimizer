"""Focus observation must never change the human input state."""
import inspect
import json
from unittest.mock import Mock
from pc_optimizer import cursor_guard


def observer(tmp_path):
    guard = cursor_guard.GameCursorGuard(data_dir=tmp_path)
    api = Mock(spec=['GetForegroundWindow', 'GetWindowThreadProcessId'])
    api.GetForegroundWindow.return_value = 10
    guard._user32 = api
    guard.sync_active_games([{'pid': 42, 'name': 'game.exe'}])
    return guard, api


def set_pid(api, value):
    def read_pid(hwnd, pointer):
        pointer._obj.value = value
        return 123
    api.GetWindowThreadProcessId.side_effect = read_pid


def test_focus_transitions_are_observed_without_input(tmp_path):
    guard, api = observer(tmp_path)
    for pid in (42, 42, 99, 99):
        set_pid(api, pid)
        guard._check_and_enforce()
    data = json.loads(guard.focus_log_path.read_text())
    assert [r['event'] for r in data['events']] == ['game_foreground', 'game_background']
    assert all(r['action'] == 'observed_only' for r in data['events'])
    assert data['input_changes'] is False
    assert set(c[0] for c in api.mock_calls) == {'GetForegroundWindow', 'GetWindowThreadProcessId'}


def test_unknown_foreground_is_not_a_focus_loss(tmp_path):
    guard, api = observer(tmp_path)
    set_pid(api, 42)
    guard._check_and_enforce()
    api.GetForegroundWindow.return_value = 0
    guard._check_and_enforce()
    assert len(guard._history) == 1
    assert guard._last_foreground_game == 42


def test_history_is_bounded_and_polling_is_light(tmp_path):
    guard, api = observer(tmp_path)
    for i in range(130):
        set_pid(api, 42 if i % 2 else 99)
        guard._check_and_enforce()
    assert len(guard._history) == 120
    assert cursor_guard.GameCursorGuard(poll_interval=0.001).poll_interval == 0.5


def test_no_mutating_desktop_or_input_api():
    source = inspect.getsource(cursor_guard)
    for name in ('AttachThreadInput', 'SetForegroundWindow', 'ClipCursor', 'SendInput',
                 'PostMessage', 'SetProcessWindowStation', 'SetThreadDesktop'):
        assert name not in source
