"""Title bar and palette follow the Windows app theme."""
import sys
import threading
import tkinter as tk
from tkinter import ttk

import pytest

from pc_optimizer import window_theme as wt

TEST_KEY = r"Software\PCOptimizerThemeWatcherTest"


@pytest.fixture(scope="module")
def shared_root():
    # One interpreter for the module: repeated Tk() creation on this machine
    # occasionally fails to read init.tcl.
    win = tk.Tk()
    win.withdraw()
    yield win
    win.destroy()


@pytest.fixture
def root(shared_root):
    yield shared_root
    for child in shared_root.winfo_children():
        child.destroy()


@pytest.fixture
def no_native(monkeypatch):
    calls = []
    monkeypatch.setattr(wt, "apply_title_bar", lambda win, light: calls.append(light) or True)
    monkeypatch.setattr(wt, "allow_dark_menus", lambda: None)
    monkeypatch.setattr(wt, "flush_menu_themes", lambda: None)
    return calls


def test_palette_is_one_to_one_and_reversible():
    assert len(set(wt.DARK_TO_LIGHT.values())) == len(wt.DARK_TO_LIGHT)
    for dark, light in wt.DARK_TO_LIGHT.items():
        assert wt.LIGHT_TO_DARK[light] == dark


def test_every_colour_the_gui_uses_has_a_light_partner():
    import re
    from pathlib import Path
    pkg = Path(wt.__file__).parent
    used = set()
    for name in ("app.py", "game_tools_ui.py", "netlink_ui.py", "media_gallery.py", "benchmark_chart.py",
                 "live_views.py", "network_ui.py", "safety_ui.py"):
        path = pkg / name
        if path.exists():
            used |= {c.lower() for c in re.findall(r"#[0-9a-fA-F]{6}\b", path.read_text(encoding="utf-8"))}
    missing = used - set(wt.DARK_TO_LIGHT)
    assert not missing, f"add light partners for {sorted(missing)}"


def test_hook_translates_only_in_light_mode_and_keeps_white_on_accent(root, no_native):
    theme = wt.WindowTheme(root, light=False).install(watch=False)
    try:
        dark_label = tk.Label(root, bg="#0d1117", fg="#ffffff")
        assert dark_label.cget("bg") == "#0d1117"
        theme.light = True
        light_label = tk.Label(root, bg="#0d1117", fg="#ffffff")
        assert light_label.cget("bg") == "#ffffff"
        assert light_label.cget("fg") == "#1f2328"
        button = tk.Label(root, bg="#238636", fg="#ffffff")
        assert button.cget("fg") == "#ffffff"
        assert button.cget("bg") == wt.DARK_TO_LIGHT["#238636"]
        canvas = tk.Canvas(root, bg="#0d1117")
        item = canvas.create_line(0, 0, 5, 5, fill="#58a6ff")
        assert canvas.itemcget(item, "fill") == "#0969da"
    finally:
        theme.uninstall()


def test_switching_back_and_forth_restores_the_dark_design(root, no_native, monkeypatch):
    system_light = {"value": False}
    monkeypatch.setattr(wt, "system_uses_light_theme", lambda: system_light["value"])
    # Same order as the app: install, then styles, then widgets.
    theme = wt.WindowTheme(root).install(watch=False)
    ttk.Style(root).theme_use("clam")
    ttk.Style(root).configure("Card.TLabel", background="#161b22", foreground="#f0f6fc")
    ttk.Style(root).configure("Accent.TButton", background="#238636", foreground="#ffffff")
    text = tk.Text(root, bg="#0d1117", fg="#c9d1d9", insertbackground="#ffffff")
    label = ttk.Label(root, foreground="#ffffff", style="Card.TLabel")
    canvas = tk.Canvas(root, bg="#0d1117")
    bar = canvas.create_rectangle(0, 0, 5, 5, fill="#2ea043", outline="#30363d")
    try:
        system_light["value"] = True
        theme.sync()
        style = ttk.Style(root)
        assert text.cget("bg") == "#ffffff" and text.cget("fg") == "#32383f"
        assert str(label.cget("foreground")) == "#1f2328"
        assert canvas.itemcget(bar, "fill") == "#1a7f37"
        assert style.lookup("Card.TLabel", "background") == "#f6f8fa"
        assert style.lookup("Accent.TButton", "foreground") == "#ffffff"
        assert no_native[-1] is True

        system_light["value"] = False
        theme.sync()
        assert text.cget("bg") == "#0d1117" and text.cget("insertbackground") == "#ffffff"
        assert str(label.cget("foreground")) == "#ffffff"
        assert canvas.itemcget(bar, "outline") == "#30363d"
        assert style.lookup("Card.TLabel", "foreground") == "#f0f6fc"
        assert no_native[-1] is False
    finally:
        theme.uninstall()


def test_unchanged_theme_does_not_repaint(root, no_native, monkeypatch):
    monkeypatch.setattr(wt, "system_uses_light_theme", lambda: False)
    theme = wt.WindowTheme(root).install(watch=False)
    try:
        calls_before = len(no_native)
        theme.sync()
        assert len(no_native) == calls_before
    finally:
        theme.uninstall()


def test_title_bar_asks_dwm_for_dark_mode_and_matching_caption(root, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("DWM is Windows only")
    sent = []
    monkeypatch.setattr(wt, "_frame_hwnd", lambda win: 0x1234)
    monkeypatch.setattr(wt, "_dwm_set", lambda hwnd, attr, value: sent.append((attr, value)) or True)
    monkeypatch.setattr(wt.ctypes.windll.user32, "SetWindowPos", lambda *a: 1, raising=False)
    assert wt.apply_title_bar(root, light=False)
    assert (wt.DWMWA_USE_IMMERSIVE_DARK_MODE, 1) in sent
    assert (wt.DWMWA_CAPTION_COLOR, 0x0017110D) in sent
    sent.clear()
    wt.apply_title_bar(root, light=True)
    assert (wt.DWMWA_USE_IMMERSIVE_DARK_MODE, 0) in sent
    assert (wt.DWMWA_CAPTION_COLOR, wt.DWMWA_COLOR_DEFAULT) in sent


def test_unreadable_registry_keeps_the_dark_design(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def no_winreg(name, *args, **kwargs):
        if name == "winreg":
            raise ImportError
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_winreg)
    assert wt.system_uses_light_theme() is False


@pytest.mark.skipif(sys.platform != "win32", reason="registry notifications are Windows only")
def test_registry_watcher_reports_a_write_without_polling():
    import winreg
    winreg.CreateKey(winreg.HKEY_CURRENT_USER, TEST_KEY).Close()
    fired = threading.Event()
    watcher = wt.RegistryChangeWatcher(fired.set, subkey=TEST_KEY)
    watcher.start()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, TEST_KEY, 0, winreg.KEY_SET_VALUE) as key:
            # The watch is armed once the thread runs; retry the write until it is seen.
            for attempt in range(20):
                winreg.SetValueEx(key, "Probe", 0, winreg.REG_DWORD, attempt)
                if fired.wait(0.1):
                    break
        assert fired.is_set()
    finally:
        watcher.stop()
        watcher.join(2)
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, TEST_KEY)
    assert not watcher.is_alive()
