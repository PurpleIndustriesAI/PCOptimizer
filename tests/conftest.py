"""Tests must never rewrite user settings, game configs, power plans or windows."""
import pytest
from pc_optimizer import store, game_orientation, game_booster, display_manager, power, game_presets
from pc_optimizer import game_tools_ui


@pytest.fixture(autouse=True)
def isolate_user_state(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(game_tools_ui.GameTools, 'scan', lambda *a, **k: None)
    monkeypatch.setattr(store, 'SETTINGS_FILE', tmp_path/'settings.json')
    monkeypatch.setattr(store, 'BENCHMARKS_FILE', tmp_path/'benchmarks.json')
    monkeypatch.setattr(game_orientation, 'winreg', None)
    monkeypatch.setattr(game_orientation.GameOrientationManager, 'adapt_live_window_if_running', lambda *a, **k: 0)
    monkeypatch.setattr(game_orientation.AutoOrientationSentinel, 'start', lambda self: None)
    monkeypatch.setattr(display_manager, 'move_hwnd_to_side_display', lambda *a, **k: (False, 'No window changes in tests'))
    monkeypatch.setattr(game_booster.GameBooster, 'flush_non_game_processes_to_pagefile', lambda *a, **k: (0, 0))
    monkeypatch.setattr(game_booster.GameBooster, 'flush_all_background_to_pagefile', lambda *a, **k: (0, 0))
    monkeypatch.setattr(game_booster.GameBooster, '_acquire_controller_mutex', lambda self: True)
    monkeypatch.setattr(game_booster.GameBooster, '_cycle', lambda self: None)
    monkeypatch.setattr(power.PowerManager, 'apply_safe_caps', lambda *a, **k: (True, 'Test double: no hardware changed'))
    monkeypatch.setattr(game_presets, 'restore_cpu_turbo_boost', lambda: (True, 'Test double: no power plan changed'))
    monkeypatch.setattr(game_presets, 'find_cs2_video_config_path', lambda: None)
    # Crew's quick-fix wrapper must not edit the installed CS2 video config.
    if hasattr(game_presets, 'apply_cs2_competitive_config'):
        original = game_presets.apply_cs2_competitive_config
        monkeypatch.setattr(game_presets, 'apply_cs2_competitive_config', lambda path=None: original(path) if path else (False, 'No fixture config'))
    # Imports can retain paths outside store.DATA_DIR. Redirect every declared
    # state file before constructing workers or widgets during the full suite.
    from pathlib import Path
    for name, value in list(vars(store).items()):
        if name.endswith('_FILE') and isinstance(value, Path):
            monkeypatch.setattr(store, name, tmp_path / value.name)
    from pc_optimizer import frame_capture, cpu_game_profile
    monkeypatch.setattr(frame_capture, 'find_presentmon', lambda: None)
    monkeypatch.setattr(cpu_game_profile, 'STATE_FILE', tmp_path / 'cpu-game-profile.json')

    class _StubPowrProf:
        def __init__(self):
            self.values = {guid: value for guid, (_, value) in cpu_game_profile.GAME_SETTINGS.items()}

        def active_scheme(self):
            return '00000000-0000-0000-0000-000000000000'

        def read(self, scheme, setting):
            return self.values.get(setting, 100)

        def write(self, scheme, setting, value):
            if setting in cpu_game_profile.NEVER_WRITTEN:
                raise ValueError('Never written')
            self.values[setting] = value

        def apply(self, scheme):
            pass

    monkeypatch.setattr(cpu_game_profile.CpuGameProfile, '_powrprof',
                        lambda self: self.api if self.api is not None else setattr(self, 'api', _StubPowrProf()) or self.api)
    from pc_optimizer import app as ui
    monkeypatch.setattr(ui.PCOptimizerApp, '_start_ipc_server', lambda self: None)
    if hasattr(ui, 'GameHealthMonitor'):
        monkeypatch.setattr(ui.GameHealthMonitor, 'start', lambda self: None)
    import importlib.util
    if importlib.util.find_spec('pc_optimizer.perf_journal') is not None:
        from pc_optimizer import perf_journal
        if hasattr(perf_journal, 'start_supervised'):
            import threading
            monkeypatch.setattr(perf_journal, 'start_supervised', lambda: threading.Event())
    # Native widget construction is exercised while all windows stay hidden.
    import tkinter as tk
    for cls in (tk.Tk, tk.Toplevel):
        original_init = cls.__init__
        def hidden_init(self, *args, _original=original_init, **kwargs):
            _original(self, *args, **kwargs)
            self.withdraw()
        monkeypatch.setattr(cls, '__init__', hidden_init)
