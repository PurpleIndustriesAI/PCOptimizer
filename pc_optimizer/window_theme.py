"""Title bar and colour theme that follow the Windows app theme.

The GUI is drawn in a GitHub Dark palette. This module keeps every window in
step with the "Choose your app mode" setting:

* The native title bar is switched through DWM (immersive dark mode, plus a
  caption colour that matches the app background on Windows 11).
* Native popup menus (tray icon, Tk menus) are allowed to go dark through the
  uxtheme preferred app mode.
* In light mode the dark palette is swapped for GitHub Light, both for
  existing widgets and ttk styles and, through a hook on Tk option
  formatting, for every colour the app sets afterwards.
* Changes are picked up live from a RegNotifyChangeKeyValue wait on the
  Personalize key, so nothing polls.
"""

import ctypes
import logging
import sys
import threading
import tkinter as tk
from ctypes import wintypes
from tkinter import ttk
from typing import Callable, Dict, Optional

log = logging.getLogger(__name__)

PERSONALIZE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
LIGHT_THEME_VALUE = "AppsUseLightTheme"

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1 = 19
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
DWMWA_COLOR_DEFAULT = 0xFFFFFFFF

DARK_CAPTION = "#0d1117"
DARK_CAPTION_TEXT = "#f0f6fc"
DARK_BORDER = "#30363d"

SWP_FLAGS_FRAME_CHANGED = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED
REG_NOTIFY_CHANGE_LAST_SET = 0x4
KEY_NOTIFY_READ = 0x20019
WAIT_INFINITE = 0xFFFFFFFF
WAIT_OBJECT_0 = 0
UXTHEME_SET_PREFERRED_APP_MODE = 135
UXTHEME_FLUSH_MENU_THEMES = 136
APP_MODE_ALLOW_DARK = 1
FIRST_BUILD_WITH_APP_MODE = 18362

# GitHub Dark -> GitHub Light. Every dark colour the GUI uses has exactly one
# light partner, so the inverse map restores the dark look exactly.
DARK_TO_LIGHT: Dict[str, str] = {
    "#0d1117": "#ffffff",  # window background
    "#161b22": "#f6f8fa",  # card background
    "#21262d": "#eaeef2",  # buttons, troughs
    "#30363d": "#d0d7de",  # hover, borders
    "#ffffff": "#1f2328",  # emphasis text
    "#f0f6fc": "#24292f",  # body text
    "#e6edf3": "#25292e",  # body text (newer views)
    "#3fb950": "#1f7a35",
    "#c9d1d9": "#32383f",  # secondary text
    "#8b949e": "#59636e",  # muted text
    "#58a6ff": "#0969da",
    "#79c0ff": "#0550ae",
    "#1f6feb": "#0a58ca",
    "#2ea043": "#1a7f37",
    "#56d364": "#116329",
    "#238636": "#1f883d",
    "#1f6f2e": "#0e4f20",
    "#f85149": "#cf222e",
    "#ff7b72": "#a40e26",
    "#bc8cff": "#6639ba",
    "#6e40c9": "#8250df",
    "#8a63d2": "#a475f9",
    "#5a32a3": "#512a97",
    "#d29922": "#9a6700",
    "#f0883e": "#bc4c00",
    "#2d2214": "#fff8c5",
    "#3b1d24": "#ffebe9",
    "#16291e": "#dafbe1",
}
LIGHT_TO_DARK: Dict[str, str] = {light: dark for dark, light in DARK_TO_LIGHT.items()}

# Filled accent backgrounds keep white text in both palettes.
_ACCENT_DARK = ("#238636", "#2ea043", "#1f6f2e", "#6e40c9", "#8a63d2", "#5a32a3", "#1f6feb")
ACCENT_BACKGROUNDS = frozenset(_ACCENT_DARK) | frozenset(DARK_TO_LIGHT[c] for c in _ACCENT_DARK)

_FOREGROUND_OPTIONS = ("foreground", "fg", "activeforeground", "selectforeground")
_CANVAS_COLOR_OPTIONS = ("fill", "outline", "activefill", "activeoutline")


def _norm(value) -> str:
    return str(value).strip().lower()


def map_color(value, mapping: Dict[str, str]):
    """Return the partner colour for ``value`` or ``value`` itself."""
    if not isinstance(value, str):
        return value
    return mapping.get(_norm(value), value)


def system_uses_light_theme() -> bool:
    """Read the Windows app mode. Anything unreadable keeps the dark design."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PERSONALIZE_KEY) as key:
            value, _ = winreg.QueryValueEx(key, LIGHT_THEME_VALUE)
        return bool(value)
    except (ImportError, OSError):
        return False


def _colorref(hex_color: str) -> int:
    rgb = int(hex_color.lstrip("#"), 16)
    return ((rgb & 0xFF) << 16) | (rgb & 0xFF00) | ((rgb >> 16) & 0xFF)


def _dwm_set(hwnd: int, attribute: int, value: int) -> bool:
    data = wintypes.DWORD(value)
    hr = ctypes.windll.dwmapi.DwmSetWindowAttribute(
        wintypes.HWND(hwnd), wintypes.DWORD(attribute), ctypes.byref(data), ctypes.sizeof(data))
    return hr == 0


def _frame_hwnd(win: tk.Misc) -> int:
    """Native top level window handle (Tk's wrapper, not the client child)."""
    try:
        return int(win.wm_frame(), 16)
    except (tk.TclError, ValueError):
        return 0


def apply_title_bar(win: tk.Misc, light: bool) -> bool:
    """Make the native title bar dark or light. Returns True when DWM accepted it."""
    if sys.platform != "win32":
        return False
    hwnd = _frame_hwnd(win)
    if not hwnd:
        return False
    dark_flag = 0 if light else 1
    ok = _dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, dark_flag)
    if not ok:
        ok = _dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1, dark_flag)
    # Windows 11 only; Windows 10 rejects these and keeps the immersive colours.
    if light:
        for attribute in (DWMWA_CAPTION_COLOR, DWMWA_TEXT_COLOR, DWMWA_BORDER_COLOR):
            _dwm_set(hwnd, attribute, DWMWA_COLOR_DEFAULT)
    else:
        _dwm_set(hwnd, DWMWA_CAPTION_COLOR, _colorref(DARK_CAPTION))
        _dwm_set(hwnd, DWMWA_TEXT_COLOR, _colorref(DARK_CAPTION_TEXT))
        _dwm_set(hwnd, DWMWA_BORDER_COLOR, _colorref(DARK_BORDER))
    # A caption that is already drawn only repaints after a frame change.
    ctypes.windll.user32.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0, SWP_FLAGS_FRAME_CHANGED)
    return ok


def allow_dark_menus() -> None:
    """Let native popup menus follow the system theme (uxtheme ordinals 135/136)."""
    if sys.platform != "win32" or sys.getwindowsversion().build < FIRST_BUILD_WITH_APP_MODE:
        return
    try:
        uxtheme = ctypes.WinDLL("uxtheme")
        set_mode = uxtheme[UXTHEME_SET_PREFERRED_APP_MODE]
        set_mode.argtypes = [ctypes.c_int]
        set_mode.restype = ctypes.c_int
        set_mode(APP_MODE_ALLOW_DARK)
        flush_menu_themes()
    except (OSError, AttributeError) as exc:
        log.debug("Dark menus unavailable: %s", exc)


def flush_menu_themes() -> None:
    if sys.platform != "win32":
        return
    try:
        flush = ctypes.WinDLL("uxtheme")[UXTHEME_FLUSH_MENU_THEMES]
        flush.argtypes = []
        flush.restype = None
        flush()
    except (OSError, AttributeError):
        pass


class RegistryChangeWatcher(threading.Thread):
    """Blocks in RegNotifyChangeKeyValue and calls ``on_change`` for each write."""

    def __init__(self, on_change: Callable[[], None], subkey: str = PERSONALIZE_KEY):
        super().__init__(name="ThemeWatcher", daemon=True)
        self.on_change = on_change
        self.subkey = subkey
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateEventW.restype = wintypes.HANDLE
        self._kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        self._kernel32.WaitForMultipleObjects.argtypes = [
            wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
        self._kernel32.SetEvent.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._stop_event = self._kernel32.CreateEventW(None, True, False, None)

    def stop(self) -> None:
        if self._stop_event:
            self._kernel32.SetEvent(self._stop_event)

    def run(self) -> None:
        advapi32 = ctypes.WinDLL("advapi32")
        advapi32.RegOpenKeyExW.argtypes = [
            wintypes.HKEY, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.HKEY)]
        advapi32.RegNotifyChangeKeyValue.argtypes = [
            wintypes.HKEY, wintypes.BOOL, wintypes.DWORD, wintypes.HANDLE, wintypes.BOOL]
        advapi32.RegCloseKey.argtypes = [wintypes.HKEY]
        hkcu = wintypes.HKEY(0x80000001)
        key = wintypes.HKEY()
        if advapi32.RegOpenKeyExW(hkcu, self.subkey, 0, KEY_NOTIFY_READ, ctypes.byref(key)) != 0:
            log.warning("Theme watcher could not open HKCU\\%s", self.subkey)
            return
        changed = self._kernel32.CreateEventW(None, False, False, None)
        handles = (wintypes.HANDLE * 2)(changed, self._stop_event)
        try:
            while True:
                if advapi32.RegNotifyChangeKeyValue(key, False, REG_NOTIFY_CHANGE_LAST_SET, changed, True) != 0:
                    log.warning("Theme watcher stopped: RegNotifyChangeKeyValue failed")
                    return
                if self._kernel32.WaitForMultipleObjects(2, handles, False, WAIT_INFINITE) != WAIT_OBJECT_0:
                    return
                try:
                    self.on_change()
                except Exception:
                    log.exception("Theme change handler failed")
        finally:
            self._kernel32.CloseHandle(changed)
            advapi32.RegCloseKey(key)


class WindowTheme:
    """Keeps every window of one Tk app in step with the Windows app mode."""

    def __init__(self, root: tk.Misc, light: Optional[bool] = None):
        self.root = root
        self.light = system_uses_light_theme() if light is None else light
        self.watcher: Optional[RegistryChangeWatcher] = None
        self._original_options = None
        self._original_style_configure = None
        self._original_style_map = None
        # Tk 8.6 cannot list ttk styles, so record every name the app configures.
        self.style_names = {".", "TFrame", "TLabel", "TButton", "TCheckbutton", "TRadiobutton", "TEntry",
                            "TCombobox", "TNotebook", "TNotebook.Tab", "Treeview", "Treeview.Heading",
                            "TScrollbar", "TProgressbar", "TLabelframe", "TLabelframe.Label", "TSeparator"}

    # --- setup ---------------------------------------------------------------

    def install(self, watch: bool = True) -> "WindowTheme":
        """Call before the ttk styles are configured and widgets are built."""
        allow_dark_menus()
        self._hook_option_formatting()
        self._hook_styles()
        for widget_class in ("Toplevel", self.root.winfo_class()):
            self.root.bind_class(widget_class, "<Map>", self._on_map, add="+")
        if self.light:
            self._remap_everything(DARK_TO_LIGHT)
        apply_title_bar(self.root, self.light)
        if watch and sys.platform == "win32":
            self.watcher = RegistryChangeWatcher(self._on_registry_change)
            self.watcher.start()
        return self

    def uninstall(self) -> None:
        if self.watcher:
            self.watcher.stop()
        if self._original_options is not None:
            tk.Misc._options = self._original_options
            self._original_options = None
        if self._original_style_configure is not None:
            ttk.Style.configure = self._original_style_configure
            ttk.Style.map = self._original_style_map
            self._original_style_configure = self._original_style_map = None

    def _hook_styles(self) -> None:
        """Record style names and translate colours set while in light mode."""
        configure, state_map = ttk.Style.configure, ttk.Style.map
        theme = self

        def themed_configure(style, name, query_opt=None, **kw):
            theme.style_names.add(name)
            if theme.light and kw:
                kw = _mapped_style_options(kw, DARK_TO_LIGHT)
            return configure(style, name, query_opt, **kw)

        def themed_map(style, name, query_opt=None, **kw):
            theme.style_names.add(name)
            if theme.light and kw:
                kw = _mapped_state_specs(kw, DARK_TO_LIGHT)
            return state_map(style, name, query_opt, **kw)

        self._original_style_configure, self._original_style_map = configure, state_map
        ttk.Style.configure, ttk.Style.map = themed_configure, themed_map

    def _hook_option_formatting(self) -> None:
        """Translate dark colours at the point Tk options are formatted.

        ``Misc._options`` builds the option list for widget creation,
        ``configure`` and canvas items, so colours the app sets later on
        follow the current theme without touching each call site.
        """
        original = tk.Misc._options
        theme = self

        def themed_options(widget, cnf, kw=None):
            formatted = original(widget, cnf, kw)
            if not theme.light:
                return formatted
            return theme._map_option_tuple(formatted, DARK_TO_LIGHT)

        self._original_options = original
        tk.Misc._options = themed_options

    @staticmethod
    def _map_option_tuple(formatted, mapping: Dict[str, str]):
        values = list(formatted)
        on_accent = any(isinstance(v, str) and _norm(v) in ACCENT_BACKGROUNDS for v in values[1::2])
        for i in range(1, len(values), 2):
            if on_accent and str(values[i - 1]).lstrip("-") in _FOREGROUND_OPTIONS:
                continue
            values[i] = map_color(values[i], mapping)
        return tuple(values)

    # --- events --------------------------------------------------------------

    def _on_map(self, event) -> None:
        widget = event.widget
        if isinstance(widget, (tk.Tk, tk.Toplevel)) or widget is self.root:
            apply_title_bar(widget, self.light)

    def _on_registry_change(self) -> None:
        # Runs on the watcher thread; hand the work to the Tk thread.
        try:
            self.root.after(0, self.sync)
        except (RuntimeError, tk.TclError) as exc:
            log.debug("Theme change before the main loop started: %s", exc)

    def sync(self) -> None:
        """Re-read the app mode and repaint everything if it changed."""
        light = system_uses_light_theme()
        if light == self.light:
            return
        self.light = light
        self._remap_everything(DARK_TO_LIGHT if light else LIGHT_TO_DARK)
        for win in self._toplevels():
            apply_title_bar(win, light)
        flush_menu_themes()
        log.info("Switched to the %s theme to match Windows", "light" if light else "dark")

    # --- remapping -------------------------------------------------------------

    def _toplevels(self):
        yield self.root
        stack = list(self.root.winfo_children())
        while stack:
            widget = stack.pop()
            if isinstance(widget, tk.Toplevel):
                yield widget
            stack.extend(widget.winfo_children())

    def _remap_everything(self, mapping: Dict[str, str]) -> None:
        self._remap_styles(mapping)
        remap_widget_tree(self.root, mapping)

    def _remap_styles(self, mapping: Dict[str, str]) -> None:
        """Swap palette colours in every recorded ttk style, bypassing the hooks."""
        configure = self._original_style_configure or ttk.Style.configure
        state_map = self._original_style_map or ttk.Style.map
        style = ttk.Style(self.root)
        for name in sorted(self.style_names):
            try:
                current = configure(style, name) or {}
                updated = _mapped_style_options(current, mapping)
                changed = {k: v for k, v in updated.items() if str(v) != str(current[k])}
                if changed:
                    configure(style, name, **changed)
                specs = state_map(style, name) or {}
                updated_specs = _mapped_state_specs(specs, mapping)
                for option, new in updated_specs.items():
                    if new != [tuple(s) for s in specs[option]]:
                        state_map(style, name, **{option: new})
            except tk.TclError as exc:
                log.debug("Style %s not remapped: %s", name, exc)


def _is_accent(value) -> bool:
    return isinstance(value, str) and _norm(value) in ACCENT_BACKGROUNDS


def _mapped_style_options(options: Dict, mapping: Dict[str, str]) -> Dict:
    keep_fg = _is_accent(str(options.get("background", "")))
    return {
        option: value if (keep_fg and option in _FOREGROUND_OPTIONS) else map_color(str(value), mapping)
        if isinstance(value, str) or hasattr(value, "typename") else value
        for option, value in options.items()
    }


def _mapped_state_specs(specs: Dict, mapping: Dict[str, str]) -> Dict:
    keep_fg = any(_is_accent(str(spec[-1])) for spec in specs.get("background", []))
    mapped = {}
    for option, entries in specs.items():
        entries = [tuple(spec) for spec in entries]
        if keep_fg and option in _FOREGROUND_OPTIONS:
            mapped[option] = entries
        else:
            mapped[option] = [spec[:-1] + (map_color(str(spec[-1]), mapping),) for spec in entries]
    return mapped


def remap_widget_tree(root: tk.Misc, mapping: Dict[str, str]) -> None:
    """Swap palette colours already applied to ``root`` and all its children."""
    stack = [root]
    while stack:
        widget = stack.pop()
        _remap_widget(widget, mapping)
        if isinstance(widget, tk.Canvas):
            _remap_canvas_items(widget, mapping)
        stack.extend(widget.winfo_children())


def _remap_widget(widget: tk.Misc, mapping: Dict[str, str]) -> None:
    try:
        options = widget.configure() or {}
    except tk.TclError:
        return
    try:
        on_accent = _is_accent(str(widget.cget("background")))
    except tk.TclError:
        on_accent = False
    for option, spec in options.items():
        if len(spec) < 5 or (on_accent and option in _FOREGROUND_OPTIONS):
            continue
        current = str(spec[4])
        new = map_color(current, mapping)
        if new != current:
            # Straight to Tcl so the light-mode hook cannot translate it twice.
            widget.tk.call(widget._w, "configure", "-" + option, new)


def _remap_canvas_items(canvas: tk.Canvas, mapping: Dict[str, str]) -> None:
    for item in canvas.find_all():
        for option in _CANVAS_COLOR_OPTIONS:
            try:
                current = str(canvas.tk.call(canvas._w, "itemcget", item, "-" + option))
            except tk.TclError:
                continue
            new = map_color(current, mapping)
            if new != current:
                canvas.tk.call(canvas._w, "itemconfigure", item, "-" + option, new)


def install(root: tk.Misc, watch: bool = True) -> WindowTheme:
    """Theme ``root`` and every window it opens after the ttk styles are set."""
    return WindowTheme(root).install(watch=watch)
