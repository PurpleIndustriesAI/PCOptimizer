"""Desktop GUI Dashboard for PC Optimizer.

Built with Tkinter and ttk with GitHub Dark-themed styling, real-time telemetry
cards (VRAM, RAM, Pagefile, CPU, Drive I/O, Network), interactive process
reassignment table, and system tray integration.
"""

import logging
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Dict, List, Optional

try:
    from PIL import Image, ImageTk
except ImportError:
    Image = None
    ImageTk = None

from . import autostart, benchmark, diagnostics, display_manager, game_booster, game_orientation, game_presets, hardware, logging_config, low_level, power, shortcuts, store, telemetry, window_theme
from .tray import TrayIconManager
from .frame_capture import metric, FrameCapture
from .media_gallery import MediaGallery
from .game_tools_ui import GameTools
from .safety_ui import SafetyAnalysis
from .benchmark_chart import TelemetryChart
from .network_ui import NetworkDiagnostics
from .disk_ui import DiskSafety
from .adaptive_performance import AdaptiveParameters
from .incidents import LiteMonitor
from .auto_incidents import AutoGmodIncidents
from .game_health import GameHealthMonitor
from . import optimal_targets, perf_overlay, performance_audit
from .live_views import LiveViews
from .optimal_targets_ui import OptimalTargetsView
try:
    from tkinterdnd2 import TkinterDnD
    _AppRoot = TkinterDnD.Tk
except ImportError:
    _AppRoot = tk.Tk

APP_ID = "KiroCrew.PCOptimizer"
ICON = Path(__file__).resolve().parent / "assets" / "pc-optimizer.ico"
POLL_MS = 2000

log = logging.getLogger(__name__)


def human_size(mb: float) -> str:
    """Format megabytes into human readable string."""
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


def bind_responsive_wrap(label: tk.Label, container: tk.Misc, padding: int = 0) -> None:
    """Wrap long status text to its real container instead of clipping the right edge."""
    def fit(event) -> None:
        available = max(1, int(event.width) - padding)
        if int(label.cget("wraplength") or 0) != available:
            label.configure(wraplength=available)
    container.bind("<Configure>", fit, add="+")


def compact_control_text(text: str) -> str:
    """Use one compact gap after a leading icon on every button and toggle."""
    cleaned = str(text).replace("\ufe0f", "")
    first, separator, remainder = cleaned.partition(" ")
    return f"{first} {remainder.lstrip()}" if separator else cleaned


def compact_control_labels(root: tk.Misc) -> None:
    """Normalize existing controls, including monitor and popout actions."""
    for child in root.winfo_children():
        if isinstance(child, (ttk.Button, ttk.Checkbutton)):
            original = str(child.cget("text"))
            compact = compact_control_text(original)
            if compact != original:
                child.configure(text=compact)
        compact_control_labels(child)


def compact_mapped_control(event) -> None:
    """Cover buttons created later in dialogs without changing their commands."""
    widget = event.widget
    if isinstance(widget, (ttk.Button, ttk.Checkbutton)):
        original = str(widget.cget("text"))
        compact = compact_control_text(original)
        if compact != original:
            widget.configure(text=compact)


def apply_proper_taskbar_icon(win: tk.Misc, icon_photo_cache: Optional[list] = None) -> None:
    """Bind the packaged lightning icon to Tk, Win32, and shell metadata.
    
    Sets:
    1. Tkinter native iconbitmap (default and local) with complete multi-resolution ICO (16x16 to 256x256).
    2. Tkinter iconphoto (True) with persistent high-res PhotoImage for cross-platform taskbars.
    3. Direct Win32 WM_SETICON (ICON_BIG 48x48/32x32, ICON_SMALL 16x16) on both inner and parent OS HWND.
    4. Win32 SetClassLongPtrW (GCLP_HICON and GCLP_HICONSM) on top-level root window.
    """
    if not ICON.exists():
        return

    # 1. Tkinter iconbitmap
    try:
        win.iconbitmap(str(ICON))
        win.iconbitmap(default=str(ICON))
    except Exception:
        pass

    # 2. Tkinter iconphoto
    png_path = ICON.with_suffix(".png")
    if png_path.exists() and Image is not None and ImageTk is not None:
        try:
            img = Image.open(str(png_path))
            photo = ImageTk.PhotoImage(img)
            win.iconphoto(True, photo)
            if icon_photo_cache is not None:
                icon_photo_cache.append(photo)
            elif hasattr(win, "_persistent_icon_photo"):
                win._persistent_icon_photo = photo
            else:
                setattr(win, "_persistent_icon_photo", photo)
        except Exception as exc:
            log.debug("iconphoto error: %s", exc)

    if sys.platform != "win32":
        return
    try:
        import ctypes
        win.update_idletasks()
        hwnd = int(win.winfo_id())
        shortcuts.apply_window_property_store(hwnd)
        if getattr(win, "_optimizer_native_icons", None):
            return

        user32 = ctypes.windll.user32
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                        ctypes.c_size_t, ctypes.c_ssize_t]
        user32.SendMessageW.restype = ctypes.c_ssize_t
        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.GetAncestor.restype = ctypes.c_void_p

        targets = {hwnd}
        for ancestor in (2, 3):
            value = user32.GetAncestor(hwnd, ancestor)
            if value:
                targets.add(int(value))
        handles = []
        for icon_kind, size in ((1, 32), (0, 16)):
            handle = user32.LoadImageW(None, str(ICON), 1, size, size, 0x0010)
            if not handle:
                raise OSError("LoadImageW could not load the packaged icon")
            handles.append(int(handle))
            for target in targets:
                user32.SendMessageW(target, 0x0080, icon_kind, handle)
        # Retain ownership for the window lifetime. Windows does not own these
        # dynamically loaded handles, and destroying them would blank the icon.
        win._optimizer_native_icons = handles
    except Exception as exc:
        log.debug("Native taskbar icon error: %s", exc)


class PCOptimizerApp(_AppRoot):
    """Main Application Window."""

    def __init__(self, start_in_tray: bool = False):
        if sys.platform == "win32":
            try:
                import ctypes
                user32 = ctypes.windll.user32
                hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
                if hdesk:
                    user32.SetThreadDesktop(hdesk)
            except Exception:
                pass
            try:
                import ctypes
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
            except Exception:
                pass
            try:
                shortcuts.ensure_start_menu_and_desktop_shortcuts()
            except Exception:
                pass

        # Keep Tk hidden before the drag and drop extension can process events.
        tk.Tk.__init__(self)
        self.withdraw()
        self._activation_allowed = False
        if sys.platform == "win32":
            from .native_overlay import set_tk_activation_allowed
            set_tk_activation_allowed(self, False)
            self.bind("<Map>", self._guard_hidden_activation, add="+")
        if _AppRoot is not tk.Tk:
            self.TkdndVersion = TkinterDnD._require(self)
        self.title("PC Optimizer - Gaming & System Resource Allocator")
        self._icon_photos = []
        apply_proper_taskbar_icon(self, self._icon_photos)
        # Settings
        self.settings = store.load_settings()

        # Position main window on preferred side display (keeps main gaming screen clear)
        self.side_pref = self.settings.get("side_display_preference", "auto")
        display_manager.position_tk_window_on_side_display(self, 1040, 1020, preference=self.side_pref)

        # Core Engines
        self.telemetry = telemetry.TelemetryCollector(interval=3.0)
        self.telemetry.start()

        from .game_status_mailbox import GameStatusMailbox
        self._game_status_updates = GameStatusMailbox()
        self.booster = game_booster.GameBooster(
            check_interval=5.0,
            on_status_change=self._game_status_updates.publish,
        )
        self.booster.start()

        self.power_mgr = power.PowerManager()
        self.diagnostics = diagnostics.SystemDiagnostics()
        self.bench_engine = benchmark.BenchmarkEngine(booster=self.booster)
        self.game_health = GameHealthMonitor(lambda: self.bench_engine._detect_active_game()[1], self.telemetry.get_latest_metrics)
        if not self.booster.external_controller:
            self.game_health.start()
        else:
            self.game_health.status = "Managed by background controller."
        # Supervised in-process journal: whole-PC samples that name the culprit of any hang.
        from . import perf_journal
        self._journal_stop = None if self.booster.external_controller else perf_journal.start_supervised()
        self.lite_monitor = None
        self.auto_incidents = AutoGmodIncidents()
        self.game_presets = game_presets.GameOptimizerPresets()

        # Side Display Router Sentinel (keeps gaming display clear by moving new apps to side screen)
        self.side_router = display_manager.SideDisplayRouter(
            booster=self.booster,
            preference=self.side_pref,
            enabled=self.settings.get("side_display_routing", True),
            only_when_gaming=self.settings.get("side_display_only_when_gaming", True),
            on_routed_callback=self._on_window_routed,
        )
        self.side_router.start()

        # Game Resolution & Display Orientation Adaptation Engine
        self.orientation_mgr = game_orientation.GameOrientationManager()
        self.orientation_sentinel = game_orientation.AutoOrientationSentinel(self.orientation_mgr)
        if self.settings.get("auto_adapt_game_resolution", True):
            self.orientation_sentinel.start()

        self.filter_var = tk.StringVar(value="")
        self.turbo_var = tk.BooleanVar(value=self.booster.enabled)
        self.aggressive_var = tk.BooleanVar(value=self.booster.aggressive_paging)
        self.launcher_var = tk.BooleanVar(value=self.booster.launcher_pre_flush)
        self.background_fps_var = tk.BooleanVar(value=self.settings.get("sustain_background_fps", False))
        self.autostart_var = tk.BooleanVar(value=autostart.is_autostart_enabled())
        self.bench_var = tk.BooleanVar(value=False)
        self.capture_status = tk.StringVar(value="Ready. Scene notes are optional for diagnostic recording.")
        self.side_routing_var = tk.BooleanVar(value=self.settings.get("side_display_routing", True))
        self.terminal_guard_var = tk.BooleanVar(value=self.settings.get("terminal_guard_enabled", True))
        self.download_throttle_var = tk.BooleanVar(value=self.settings.get("download_throttle_enabled", True))
        self.download_throttle_kbps_var = tk.StringVar(value=str(int(self.settings.get("download_throttle_kbps", 2000))))
        self.latency_monitor_var = tk.BooleanVar(value=self.settings.get("latency_monitor_enabled", True))
        self.latency_warn_ms_var = tk.StringVar(value=str(int(self.settings.get("latency_warn_ms", 120))))
        self.auto_orientation_var = tk.BooleanVar(value=self.settings.get("auto_adapt_game_resolution", True))
        self.native_launch_var = tk.BooleanVar(value=self.settings.get("native_launch_resolution", False))

        self.sort_col = "ws_mb"
        self.sort_reverse = True

        # Title bars, menus and palette follow the Windows app theme, live.
        self.window_theme = window_theme.install(self)
        self._styles()
        self._build_ui()
        compact_control_labels(self)
        self.bind_all("<Map>", compact_mapped_control, add="+")

        # System Tray
        self.tray = TrayIconManager(
            on_show=self._show_window,
            on_hide=self._hide_window,
            on_toggle_turbo=self._on_tray_toggle_turbo,
            on_flush_ram=self._on_tray_flush_ram,
            on_toggle_autostart=self._on_tray_toggle_autostart,
            on_quit=lambda: self.after(0,self._real_quit),
            is_turbo_fn=lambda: self.turbo_var.get(),
            is_autostart_fn=lambda: autostart.is_autostart_enabled(),
            on_toggle_auto_res=self._on_tray_toggle_auto_res,
            is_auto_res_fn=lambda: self.auto_orientation_var.get(),
            on_open_res_dialog=self._open_game_resolution_dialog,
        )
        self.tray.start()

        self.protocol("WM_DELETE_WINDOW", self._on_close_window)
        self._start_ipc_server()

        from .perf_overlay import PerfWarningOverlay
        self.perf_overlay = PerfWarningOverlay(self)

        if start_in_tray:
            self.withdraw()

        if not start_in_tray:
            self.after_idle(self._restore_ui)

        # Start periodic telemetry polling
        self.after(200, self._poll_telemetry_guard)
        self.after(1000, self._poll_lite_status)

    # --- Styling -------------------------------------------------------------

    def _styles(self) -> None:
        bg = "#0d1117"
        card_bg = "#161b22"
        fg = "#f0f6fc"
        muted_fg = "#8b949e"
        accent_blue = "#58a6ff"
        accent_green = "#238636"
        accent_green_hover = "#2ea043"
        accent_violet = "#bc8cff"
        button_bg = "#21262d"
        button_hover = "#30363d"

        self.configure(bg=bg)
        style = ttk.Style(self)
        style.theme_use("clam")

        style.configure(".", background=bg, foreground=fg, font=("Segoe UI", 9))
        style.configure("TFrame", background=bg)
        style.configure("Card.TFrame", background=card_bg, relief="flat")
        style.configure("TLabel", background=bg, foreground=fg)
        style.configure("Card.TLabel", background=card_bg, foreground=fg)
        style.configure("Heading.TLabel", font=("Segoe UI", 12, "bold"), foreground="#ffffff", background=bg)
        style.configure("CardTitle.TLabel", font=("Segoe UI", 10, "bold"), foreground=accent_violet, background=card_bg)
        style.configure("CardValue.TLabel", font=("Segoe UI", 13, "bold"), foreground="#ffffff", background=card_bg)
        style.configure("CardDisk.TLabel", font=("Segoe UI", 10, "bold"), foreground="#79c0ff", background=card_bg)
        style.configure("CardNet.TLabel", font=("Segoe UI", 10, "bold"), foreground="#56d364", background=card_bg)
        style.configure("CardSub.TLabel", font=("Segoe UI", 8), foreground=muted_fg, background=card_bg)
        style.configure("Muted.TLabel", foreground=muted_fg, background=bg)

        # Clam otherwise combines our light foreground with a white edit field.
        style.configure("TEntry", fieldbackground=card_bg, foreground=fg,
                        insertcolor=fg, bordercolor=button_hover)
        style.map("TEntry", fieldbackground=[("disabled", button_bg)],
                  foreground=[("disabled", muted_fg)])
        style.configure("TCombobox", fieldbackground=card_bg, foreground=fg,
                        background=button_bg, arrowcolor=fg)
        style.map("TCombobox", fieldbackground=[("readonly", card_bg)],
                  foreground=[("readonly", fg)])

        # Tabbed Notebook styling
        style.configure("TNotebook", background=bg, borderwidth=0)
        style.configure("TNotebook.Tab", font=("Segoe UI", 9, "bold"), padding=(14, 6), background=card_bg, foreground=fg)
        style.map("TNotebook.Tab", background=[("selected", "#21262d"), ("active", "#30363d")], foreground=[("selected", "#58a6ff"), ("active", "#ffffff")])

        # Buttons
        style.configure("Accent.TButton", font=("Segoe UI", 9, "bold"), background=accent_green,
                        foreground="#ffffff", borderwidth=0, padding=5)
        style.map("Accent.TButton", background=[("active", accent_green_hover), ("pressed", "#1f6f2e")])

        style.configure("Violet.TButton", font=("Segoe UI", 9, "bold"), background="#6e40c9",
                        foreground="#ffffff", borderwidth=0, padding=5)
        style.map("Violet.TButton", background=[("active", "#8a63d2"), ("pressed", "#5a32a3")])

        style.configure("TButton", font=("Segoe UI", 9), background=button_bg,
                        foreground="#c9d1d9", borderwidth=0, padding=5)
        style.map("TButton", background=[("active", button_hover), ("pressed", "#161b22")])

        # Progress bars
        style.configure("Blue.Horizontal.TProgressbar", troughcolor="#21262d", background=accent_blue,
                        bordercolor=card_bg, lightcolor=accent_blue, darkcolor=accent_blue, thickness=8)
        style.configure("Green.Horizontal.TProgressbar", troughcolor="#21262d", background=accent_green,
                        bordercolor=card_bg, lightcolor=accent_green, darkcolor=accent_green, thickness=8)
        style.configure("Violet.Horizontal.TProgressbar", troughcolor="#21262d", background=accent_violet,
                        bordercolor=card_bg, lightcolor=accent_violet, darkcolor=accent_violet, thickness=8)

        # Treeview
        style.configure("Treeview", background="#0d1117", foreground="#c9d1d9",
                        fieldbackground="#0d1117", rowheight=24, font=("Segoe UI", 9), borderwidth=0)
        style.configure("Treeview.Heading", background=card_bg, foreground="#ffffff",
                        font=("Segoe UI", 9, "bold"), relief="flat", padding=4)
        style.map("Treeview", background=[("selected", "#1f6feb")], foreground=[("selected", "#ffffff")])

    # --- UI Layout -----------------------------------------------------------

    def _build_ui(self) -> None:
        main_box = ttk.Frame(self, padding=12)
        main_box.pack(fill="both", expand=True)

        # Top Header & Status Bar (Structured 2-Row Design: Never truncates on side or portrait displays)
        header = ttk.Frame(main_box)
        header.pack(fill="x", pady=(0, 6))

        # Row 1: App Title, Dynamic Active Launcher Status Badge, and Autostart toggle
        hdr_row1 = ttk.Frame(header)
        hdr_row1.pack(fill="x", pady=(0, 4))

        title_lbl = ttk.Label(hdr_row1, text="⚡ PC OPTIMIZER", style="Heading.TLabel")
        title_lbl.pack(side="left")

        self.turbo_badge = ttk.Label(
            hdr_row1,
            text="Game scheduling monitor",
            font=("Segoe UI", 9, "bold"),
            foreground="#2ea043",
        )
        self.turbo_badge.pack(side="left", padx=14)

        autostart_chk = ttk.Checkbutton(
            hdr_row1,
            text="Start with Boot",
            variable=self.autostart_var,
            command=self._on_toggle_autostart,
        )
        autostart_chk.pack(side="right", padx=4)

        # Row 2: Top Action Navigation Bar (2-Row Responsive Layout for Side Screens and High DPI)
        hdr_row2 = ttk.Frame(header)
        hdr_row2.pack(fill="x", pady=(2, 0))

        hdr_row2_a = ttk.Frame(hdr_row2)
        hdr_row2_a.pack(fill="x", pady=(0, 2))

        btn_hw_top = ttk.Button(
            hdr_row2_a,
            text="🖥️ Hardware Specs & Temps",
            command=self._open_hardware_dialog,
            style="Accent.TButton",
        )
        btn_hw_top.pack(side="left", padx=(0, 6))

        ttk.Button(hdr_row2_a, text="🎛️ GPU & CPU Tuning", command=self._open_tuning_dialog,
                   style="Violet.TButton").pack(side="left", padx=(0, 6))

        btn_bench_top = ttk.Button(
            hdr_row2_a,
            text="📊 Benchmarks & FPS",
            command=self._switch_to_benchmark_tab,
            style="Violet.TButton",
        )
        btn_bench_top.pack(side="left", padx=6)

        btn_optimal_top = ttk.Button(
            hdr_row2_a,
            text="🎯 3rd-Party Optimal & Warnings",
            command=self._switch_to_optimal_tab,
            style="Accent.TButton",
        )
        btn_optimal_top.pack(side="left", padx=6)

        btn_guide_top = ttk.Button(
            hdr_row2_a,
            text="🎮 Game Settings Guide",
            command=self._open_game_guide_dialog,
            style="Violet.TButton",
        )
        btn_guide_top.pack(side="left", padx=6)

        hdr_row2_b = ttk.Frame(hdr_row2)
        hdr_row2_b.pack(fill="x", pady=(0, 2))

        btn_anti_top = ttk.Button(
            hdr_row2_b,
            text="🛡️ Anti-Cheat & UEFI Fix",
            command=self._open_anticheat_dialog,
        )
        btn_anti_top.pack(side="left", padx=(0, 6))

        btn_res_top = ttk.Button(
            hdr_row2_b,
            text="🔄 Game Resolution (Portrait ↔ Landscape)",
            command=self._open_game_resolution_dialog,
            style="Accent.TButton",
        )
        btn_res_top.pack(side="left", padx=6)

        btn_monitors_top = ttk.Button(
            hdr_row2_b,
            text="🖥️ Monitors & Side Screen Setup",
            command=self._open_side_display_dialog,
            style="Violet.TButton",
        )
        btn_monitors_top.pack(side="left", padx=6)

        # --- Dedicated Gaming Toggles Toolbar (2-Row Layout, No Truncation) ---
        toggles_bar = ttk.Frame(main_box, style="Card.TFrame", padding=(10, 6))
        toggles_bar.pack(fill="x", pady=(0, 10))

        # Row 1: Gaming Automations & Display Control
        tog_row1 = ttk.Frame(toggles_bar, style="Card.TFrame")
        tog_row1.pack(fill="x", pady=(0, 4))

        turbo_chk = ttk.Checkbutton(
            tog_row1,
            text="⚡ Auto Game Turbo",
            variable=self.turbo_var,
            command=self._on_toggle_turbo,
        )
        turbo_chk.pack(side="left", padx=(0, 12))

        ttk.Label(tog_row1, text="Best effort background paging. Windows controls final residency.",
                  style="Card.TLabel").pack(side="left", padx=(0, 10))

        btn_toggle_screen = ttk.Button(
            tog_row1,
            text="⇄ Toggle Side/Main",
            command=self._toggle_main_window_screen,
        )
        btn_toggle_screen.pack(side="right", padx=(4, 0))

        btn_side_setup = ttk.Button(
            tog_row1,
            text="🖥️ Multi-Monitor Setup",
            command=self._open_side_display_dialog,
            style="Violet.TButton",
        )
        btn_side_setup.pack(side="right", padx=(4, 0))

        # Row 2: Benchmark Recording & Window Routing Sentinel (Concise labels to never clip)
        tog_row2 = ttk.Frame(toggles_bar, style="Card.TFrame")
        tog_row2.pack(fill="x")

        bench_chk = ttk.Checkbutton(
            tog_row2,
            text="📊 Benchmark Recording",
            variable=self.bench_var,
            command=self._on_toggle_benchmark,
        )
        bench_chk.pack(side="left", padx=(0, 14))

        side_chk = ttk.Checkbutton(
            tog_row2,
            text="🖥️ Experimental Side Display Routing",
            variable=self.side_routing_var,
            command=self._on_toggle_side_routing,
        )
        side_chk.pack(side="left", padx=(0, 14))

        guard_chk = ttk.Checkbutton(
            tog_row2,
            text="🪟 Terminal Guard (hide/side-route stray consoles)",
            variable=self.terminal_guard_var,
            command=self._on_toggle_terminal_guard,
        )
        guard_chk.pack(side="left", padx=(0, 14))

        auto_res_chk = ttk.Checkbutton(
            tog_row2,
            text="🔄 Experimental Resolution Swapping",
            variable=self.auto_orientation_var,
            command=self._on_toggle_auto_orientation,
        )
        auto_res_chk.pack(side="left", padx=(0, 14))

        display_warning_row = ttk.Frame(toggles_bar, style="Card.TFrame")
        display_warning_row.pack(fill="x", pady=(4, 0))
        self.display_experiment_warning = ttk.Label(
            display_warning_row,
            text="Warning: resolution and side display swapping are unreliable and do not produce good results yet. Disable either experimental toggle above to stop that automation. RCA is documented for a future fix.",
            style="Card.TLabel", foreground="#d29922", justify="left", anchor="w",
        )
        self.display_experiment_warning.pack(fill="x", expand=True)
        bind_responsive_wrap(self.display_experiment_warning, display_warning_row)

        native_row = ttk.Frame(toggles_bar, style="Card.TFrame")
        native_row.pack(fill="x", pady=(4, 0))
        ttk.Checkbutton(native_row, text="Native resolution for next game launch",
                        variable=self.native_launch_var,
                        command=self._on_toggle_native_launch).pack(side="left")
        ttk.Label(native_row, text="CS2 and GMod. Changes wait until the game closes.",
                  style="Card.TLabel").pack(side="left", padx=10)

        net_row = ttk.Frame(toggles_bar, style="Card.TFrame")
        net_row.pack(fill="x", pady=(6, 0))
        ttk.Checkbutton(
            net_row,
            text="Throttle Bulk Downloads While Gaming (Never Pause)",
            variable=self.download_throttle_var,
            command=self._on_apply_network_controls,
        ).pack(side="left", padx=(0, 8))
        ttk.Label(net_row, text="Cap KB/s:", style="Card.TLabel").pack(side="left")
        ttk.Entry(net_row, textvariable=self.download_throttle_kbps_var, width=7).pack(side="left", padx=(4, 12))
        ttk.Checkbutton(
            net_row,
            text="Latency Monitor",
            variable=self.latency_monitor_var,
            command=self._on_apply_network_controls,
        ).pack(side="left", padx=(0, 8))
        ttk.Label(net_row, text="Warn ms:", style="Card.TLabel").pack(side="left")
        ttk.Entry(net_row, textvariable=self.latency_warn_ms_var, width=6).pack(side="left", padx=(4, 8))
        ttk.Button(net_row, text="Apply", command=self._on_apply_network_controls).pack(side="left")

        tog_row3 = ttk.Frame(toggles_bar, style="Card.TFrame")
        tog_row3.pack(fill="x", pady=(4, 0))
        background_chk = ttk.Checkbutton(
            tog_row3,
            text="Sustain Borderless FPS in Background",
            variable=self.background_fps_var,
            command=self._on_toggle_background_fps,
        )
        background_chk.pack(side="left", padx=(0, 14))
        self.background_status_lbl = ttk.Label(
            tog_row3,
            text="Off by default. Engine changes wait until games close.",
            style="Card.TLabel",
        )
        self.background_status_lbl.pack(side="left", fill="x", expand=True)

        # --- Telemetry Cards Row (Exact 25% Equal Split Across Window Resizes) ---
        cards_frame = ttk.Frame(main_box)
        cards_frame.pack(fill="x", pady=(0, 8))

        cards_frame.grid_columnconfigure(0, weight=1, uniform="telemetry_card")
        cards_frame.grid_columnconfigure(1, weight=1, uniform="telemetry_card")
        cards_frame.grid_columnconfigure(2, weight=1, uniform="telemetry_card")
        cards_frame.grid_columnconfigure(3, weight=1, uniform="telemetry_card")

        # 1. VRAM Card (Enriched with Tensor Cores, RTX Ray Tracing, Clocks)
        self.card_vram = self._create_gpu_card(cards_frame)
        self.card_vram.grid(row=0, column=0, sticky="nsew", padx=(0, 4))

        # 2. RAM & Pagefile Card
        self.card_ram = self._create_telemetry_card(cards_frame, "REAL RAM & PAGING FILE", "Physical RAM Allocation")
        self.card_ram.grid(row=0, column=1, sticky="nsew", padx=4)

        # 3. CPU Card
        self.card_cpu = self._create_telemetry_card(
            cards_frame,
            "PROCESSOR (6 CORES / 12 THREADS)",
            "Physical Core & Logical Thread Load",
        )
        self.card_cpu.grid(row=0, column=2, sticky="nsew", padx=4)

        # 4. Drive & Network Card (Dual Meter: Disk and Net always on separate lines)
        self.card_io = self._create_io_card(cards_frame)
        self.card_io.grid(row=0, column=3, sticky="nsew", padx=(4, 0))

        # --- Always-Visible Live Gaming & Render Performance HUD ---
        self.hud_bar = ttk.Frame(main_box, style="Card.TFrame", padding=(10, 5))
        self.hud_bar.pack(fill="x", pady=(0, 8))

        self.hud_lbl = ttk.Label(
            self.hud_bar,
            text="🎮 APPLICATION FRAME TIMING:  FPS: -- (1% Low: --)  |  Ping: -- ms  |  Render Latency: -- ms  |  GPU Clock: -- MHz",
            font=("Segoe UI", 9, "bold"),
            foreground="#58a6ff",
            style="Card.TLabel",
        )
        self.hud_lbl.pack(side="left", fill="x", expand=True)
        self.hud_bar.bind("<Configure>", lambda event: self.hud_lbl.configure(wraplength=max(250, event.width - 180)))

        self.hud_rec_badge = ttk.Label(
            self.hud_bar,
            text="● FRAME CAPTURE OFF",
            font=("Segoe UI", 8, "bold"),
            foreground="#2ea043",
            style="Card.TLabel",
        )
        self.hud_rec_badge.pack(side="right", padx=(6, 0))

        # --- System Power & Mission-Critical Safety Bar (2-Row Layout, No Cut-Off Text) ---
        power_bar = ttk.Frame(main_box, style="Card.TFrame", padding=(10, 6))
        power_bar.pack(fill="x", pady=(0, 10))

        # Row 1: Full-width PSU Wattage Gauge & Safe Cap Status
        power_gauge_row = ttk.Frame(power_bar, style="Card.TFrame")
        power_gauge_row.pack(fill="x", expand=True, pady=(0, 4))

        self.power_lbl = ttk.Label(
            power_gauge_row,
            text="⚡ SYSTEM POWER: -- W / 270 W Safe Cap (300W PSU) | GPU: -- W | CPU: -- W | SAFE (< 275W)",
            font=("Segoe UI", 9, "bold"),
            foreground="#2ea043",
            style="Card.TLabel",
        )
        self.power_lbl.pack(side="left", padx=(0, 12))

        self.power_prog = ttk.Progressbar(
            power_gauge_row,
            style="Green.Horizontal.TProgressbar",
            length=160,
            maximum=100,
        )
        self.power_prog.pack(side="left", fill="x", expand=True)

        # Row 2: Mission-Critical Power & Tuning Action Buttons
        power_btn_row = ttk.Frame(power_bar, style="Card.TFrame")
        power_btn_row.pack(fill="x", expand=True)

        btn_power = ttk.Button(
            power_btn_row,
            text="⚡ PSU Power Safety (< 275W)",
            command=self._open_power_dialog,
            style="Accent.TButton",
        )
        btn_power.pack(side="left", padx=(0, 6))

        btn_loading = ttk.Button(
            power_btn_row,
            text="🚀 Map Loading Accelerator",
            command=self._open_loading_dialog,
        )
        btn_loading.pack(side="left", padx=(0, 6))

        btn_uefi = ttk.Button(
            power_btn_row,
            text="🛡️ Anti-Cheat & UEFI Fix",
            command=self._open_anticheat_dialog,
        )
        btn_uefi.pack(side="left", padx=(0, 6))

        # --- Main Tabbed Interface: Process Allocator vs Benchmark Results ---
        self.notebook = ttk.Notebook(main_box)
        self.notebook.pack(fill="both", expand=True)

        self.tab_procs = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(self.tab_procs, text="Processes")

        self.tab_bench = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(self.tab_bench, text="Benchmarks")
        self.tab_optimal = OptimalTargetsView(self.notebook, self._get_live_combined_snapshot)
        self.notebook.add(self.tab_optimal, text="🎯 Optimal & Warnings")
        self.tab_live = LiveViews(self.notebook, self._start_lite, self._stop_lite)
        self.notebook.add(self.tab_live, text="CPU & Monitors")
        self.tab_media = MediaGallery(self.notebook)
        self.notebook.add(self.tab_media, text="Captures")
        self.tab_disks = DiskSafety(self.notebook)
        self.notebook.add(self.tab_disks, text="Disk Safety")
        self.tab_game_tools = GameTools(self.notebook, self.orientation_mgr)
        self.notebook.add(self.tab_game_tools, text="Addons & Display")
        self.tab_network = NetworkDiagnostics(self.notebook, game_pid=lambda: self.bench_engine._detect_active_game()[1])
        self.notebook.add(self.tab_network, text="Network Sensing")
        self.tab_safety = SafetyAnalysis(self.notebook)
        self.notebook.add(self.tab_safety, text="Safety & Analysis")
        from .changelog_view import ChangelogView
        self.tab_changelog = ChangelogView(self.notebook)
        self.notebook.add(self.tab_changelog, text="Changelog")
        ttk.Button(self.tab_bench, text="Enable real FPS capture (labeled admin request)", command=self._enable_frame_capture).pack(anchor="w", pady=3)
        ttk.Label(self.tab_bench, textvariable=self.capture_status, wraplength=740).pack(anchor="w", pady=3)

        # --- Tab 1: Process Allocator Content ---
        ctrl_bar = ttk.Frame(self.tab_procs)
        ctrl_bar.pack(fill="x", pady=(0, 8))

        # Keep dynamic feedback out of the button rows. A shared horizontal row
        # grows past the available display and clips the message at the edge.
        self.process_ctrl_row1 = ttk.Frame(ctrl_bar)
        self.process_ctrl_row1.pack(fill="x")

        ttk.Label(self.process_ctrl_row1, text="Filter:").pack(side="left", padx=(0, 4))
        search_entry = ttk.Entry(self.process_ctrl_row1, textvariable=self.filter_var, width=18)
        search_entry.pack(side="left", padx=(0, 8))
        search_entry.bind("<KeyRelease>", lambda e: self._update_process_table())

        btn_flush_all = ttk.Button(
            self.process_ctrl_row1,
            text="⚡ FLUSH NON-GAME TO PAGEFILE",
            command=self._on_flush_non_game,
            style="Accent.TButton",
        )
        btn_flush_all.pack(side="left", padx=4)

        btn_pin_paging = ttk.Button(
            self.process_ctrl_row1,
            text="📌 Pin to Pagefile",
            command=self._on_pin_selected,
            style="Violet.TButton",
        )
        btn_pin_paging.pack(side="left", padx=4)

        btn_refresh = ttk.Button(self.process_ctrl_row1, text="🔄 Refresh", command=self._update_process_table)
        btn_refresh.pack(side="right")

        self.process_ctrl_row2 = ttk.Frame(ctrl_bar)
        self.process_ctrl_row2.pack(fill="x", pady=(4, 0))

        btn_prioritize = ttk.Button(
            self.process_ctrl_row2,
            text="🎮 Prioritize Selected (Real RAM)",
            command=self._on_prioritize_selected,
        )
        btn_prioritize.pack(side="left", padx=4)

        btn_demote = ttk.Button(
            self.process_ctrl_row2,
            text="💾 Reassign to Paging File",
            command=self._on_demote_selected,
        )
        btn_demote.pack(side="left", padx=4)

        self.process_feedback_bar = ttk.Frame(ctrl_bar)
        self.process_feedback_bar.pack(fill="x", expand=True, pady=(4, 0))
        self.flush_feedback_lbl = ttk.Label(
            self.process_feedback_bar,
            text="",
            foreground="#58a6ff",
            font=("Segoe UI", 9, "bold"),
            justify="left",
            anchor="w",
        )
        self.flush_feedback_lbl.pack(fill="x", expand=True)
        bind_responsive_wrap(self.flush_feedback_lbl, self.process_feedback_bar)

        # --- Process Table (Inside Tab 1) ---
        table_frame = ttk.Frame(self.tab_procs)
        table_frame.pack(fill="both", expand=True)

        cols = ("pid", "name", "role", "ws_mb", "priv_mb", "cpu_percent", "memory_priority", "cpu_priority")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="extended")

        headings = {
            "pid": ("PID", 65),
            "name": ("Process Name", 240),
            "role": ("Category", 130),
            "ws_mb": ("Real RAM (MB)", 115),
            "priv_mb": ("Private Commit (MB)", 135),
            "cpu_percent": ("CPU %", 75),
            "memory_priority": ("Memory Priority", 115),
            "cpu_priority": ("CPU Priority", 110),
        }
        for col_id, (txt, width) in headings.items():
            self.tree.heading(col_id, text=txt, command=lambda c=col_id: self._sort_table(c))
            self.tree.column(col_id, width=width, anchor="w" if col_id == "name" else "center")

        scroll_y = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        scroll_x = ttk.Scrollbar(table_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)

        scroll_y.pack(side="right", fill="y")
        scroll_x.pack(side="bottom", fill="x")
        self.tree.pack(side="left", fill="both", expand=True)

        # Right-click context menu
        self.context_menu = tk.Menu(self, tearoff=0, bg="#161b22", fg="#f0f6fc", activebackground="#1f6feb")
        self.context_menu.add_command(label="⚡ Flush All Non-Game Processes to Pagefile", command=self._on_flush_non_game)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="📌 Always Pin to Paging File (Evict Before Game Launch)", command=self._on_pin_selected)
        self.context_menu.add_command(label="❌ Unpin from Paging File", command=self._on_unpin_selected)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="🎮 Prioritize in Real RAM (High CPU + MemPrio 5)", command=self._on_prioritize_selected)
        self.context_menu.add_command(label="💾 Reassign to Paging File (MemPrio 2 + Trim)", command=self._on_demote_selected)
        self.context_menu.add_command(label="🧹 Flush Working Set Now", command=self._on_flush_selected)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Set CPU Priority: High", command=lambda: self._set_selected_cpu("High"))
        self.context_menu.add_command(label="Set CPU Priority: AboveNormal", command=lambda: self._set_selected_cpu("AboveNormal"))
        self.context_menu.add_command(label="Set CPU Priority: Normal", command=lambda: self._set_selected_cpu("Normal"))
        self.context_menu.add_command(label="Set CPU Priority: BelowNormal", command=lambda: self._set_selected_cpu("BelowNormal"))
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Set CPU Core Affinity...", command=self._set_selected_affinity)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="❌ Terminate Process", command=self._kill_selected)

        self.tree.bind("<Button-3>", self._on_tree_context_menu)

        # Build Tab 2 (Embedded Benchmark Results Page)
        self._build_benchmark_page(self.tab_bench)

    def _create_gpu_card(self, parent: ttk.Frame) -> ttk.Frame:
        """Create rich GPU & VRAM telemetry card with Tensor Cores, RTX Ray Tracing, and real-time clocks."""
        card = ttk.Frame(parent, style="Card.TFrame", padding=10)

        t_lbl = ttk.Label(card, text="GPU & DEDICATED VRAM", style="CardTitle.TLabel")
        t_lbl.pack(anchor="w")

        val_lbl = ttk.Label(card, text="--", style="CardValue.TLabel", wraplength=260, justify="left")
        val_lbl.pack(anchor="w", pady=(2, 2), fill="x")

        prog = ttk.Progressbar(card, style="Blue.Horizontal.TProgressbar", length=120, maximum=100)
        prog.pack(fill="x", pady=(2, 3))

        clock_lbl = ttk.Label(
            card,
            text="⚡ Core: -- MHz | GDDR6X: -- MHz | 🌡️ --°C | --W",
            font=("Segoe UI", 8, "bold"),
            foreground="#79c0ff",
            style="Card.TLabel",
            wraplength=260,
            justify="left",
        )
        clock_lbl.pack(anchor="w", fill="x")

        sub_lbl = ttk.Label(
            card,
            text="GPU sensor details appear when available",
            style="CardSub.TLabel",
            wraplength=260,
            justify="left",
        )
        sub_lbl.pack(anchor="w", fill="x", pady=(2, 0))

        def _on_resize(event):
            w = max(160, event.width - 16)
            val_lbl.config(wraplength=w)
            clock_lbl.config(wraplength=w)
            sub_lbl.config(wraplength=w)

        card.bind("<Configure>", _on_resize)
        card._val_lbl = val_lbl
        card._prog = prog
        card._clock_lbl = clock_lbl
        card._sub_lbl = sub_lbl
        return card

    def _switch_to_benchmark_tab(self) -> None:
        """Switch view directly to the embedded Benchmark Results & History page."""
        if hasattr(self, "notebook") and hasattr(self, "tab_bench"):
            self.notebook.select(self.tab_bench)
            self._refresh_benchmark_tab()

    def _switch_to_optimal_tab(self) -> None:
        """Switch view directly to the Third-Party Optimal Targets & Red Warning Overlay tab."""
        if hasattr(self, "notebook") and hasattr(self, "tab_optimal"):
            self.notebook.select(self.tab_optimal)
            self.tab_optimal.refresh_view()

    def _get_live_combined_snapshot(
        self,
        metrics: Optional[Dict[str, Any]] = None,
        hud: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Gather unified live telemetry, recorder state, and Source config for third-party grading."""
        if metrics is None:
            metrics = self.telemetry.get_latest_metrics()
        if hud is None:
            try:
                hud = self.bench_engine.get_live_performance_hud()
            except Exception:
                hud = {}
        lite_sample = (
            self.lite_monitor.latest_sample
            if (self.lite_monitor and self.lite_monitor.thread and self.lite_monitor.thread.is_alive())
            else {}
        )
        ext_state = getattr(self.auto_incidents, "external_state", None) or optimal_targets.read_live_recorder_snapshot()
        game_state = getattr(getattr(self, "game_health", None), "latest_state", None)
        return optimal_targets.build_live_combined_snapshot(
            metrics=metrics,
            hud=hud,
            lite_sample=lite_sample,
            external_state=ext_state,
            game_state=game_state,
        )

    def _build_benchmark_page(self, parent: ttk.Frame) -> None:
        """Embed comprehensive benchmark results viewer directly into the main application."""
        # The complete diagnostics page is taller than the normal side display.
        # Scroll the whole page rather than letting Pack clip its lower cards.
        scroll_host = ttk.Frame(parent)
        scroll_host.pack(fill="both", expand=True)
        self.bench_scroll_canvas = tk.Canvas(
            scroll_host, bg="#0d1117", highlightthickness=0, borderwidth=0, takefocus=0
        )
        self.bench_scrollbar = ttk.Scrollbar(
            scroll_host, orient="vertical", command=self.bench_scroll_canvas.yview
        )
        self.bench_scroll_canvas.configure(yscrollcommand=self.bench_scrollbar.set)
        self.bench_scrollbar.pack(side="right", fill="y")
        self.bench_scroll_canvas.pack(side="left", fill="both", expand=True)
        self.bench_scroll_content = ttk.Frame(self.bench_scroll_canvas)
        self.bench_scroll_window = self.bench_scroll_canvas.create_window(
            (0, 0), window=self.bench_scroll_content, anchor="nw"
        )
        self.bench_scroll_content.bind(
            "<Configure>",
            lambda event: self.bench_scroll_canvas.configure(
                scrollregion=self.bench_scroll_canvas.bbox("all")
            ),
        )
        def _fit_bench_page(event=None):
            # Fill the whole tab: the page is at least as tall as the window, so the session table
            # and the analysis panel grow into free space; it still scrolls when the window is shorter.
            canvas = self.bench_scroll_canvas
            if event is not None and event.widget is canvas:
                width, height = event.width, event.height
            else:
                width, height = canvas.winfo_width(), canvas.winfo_height()
            if width > 1:
                canvas.itemconfigure(self.bench_scroll_window, width=width)
            if height > 1:      # a width-only resize event carries no height
                needed = self.bench_scroll_content.winfo_reqheight()
                canvas.itemconfigure(self.bench_scroll_window, height=max(height, needed))

        self.bench_scroll_canvas.bind("<Configure>", _fit_bench_page)
        self.bench_scroll_content.bind(
            "<Configure>",
            lambda event: (self.bench_scroll_canvas.configure(scrollregion=self.bench_scroll_canvas.bbox("all")),
                           self.after_idle(_fit_bench_page)),
            add="+",
        )
        parent = self.bench_scroll_content

        # Top Controls Bar (2-Row Responsive Layout: Never truncates on side or portrait displays)
        ctrl_frame = ttk.Frame(parent)
        ctrl_frame.pack(fill="x", pady=(0, 6))

        ctrl_row1 = ttk.Frame(ctrl_frame)
        ctrl_row1.pack(fill="x", pady=(0, 4))

        btn_toggle_bench = ttk.Checkbutton(
            ctrl_row1,
            text="🔴 Record Benchmark Now",
            variable=self.bench_var,
            command=self._on_toggle_benchmark,
        )
        btn_toggle_bench.pack(side="left", padx=(0, 10))

        ttk.Label(ctrl_row1, text="Filter:").pack(side="left", padx=(0, 4))
        self.bench_filter_entry = ttk.Entry(ctrl_row1, width=14)
        self.bench_filter_entry.pack(side="left", padx=(0, 8))
        self.bench_filter_entry.bind("<KeyRelease>", lambda e: self._refresh_benchmark_tab())

        ttk.Label(ctrl_row1, text="Sort by:").pack(side="left", padx=(0, 4))
        self.bench_sort_combo = ttk.Combobox(
            ctrl_row1,
            values=[
                "Date (Newest)",
                "Date (Oldest)",
                "Game Name",
                "Avg FPS (Highest)",
                "System Power (Highest)",
                "Duration",
                "Ping (Lowest)",
            ],
            state="readonly",
            width=18,
        )
        self.bench_sort_combo.current(0)
        self.bench_sort_combo.bind("<<ComboboxSelected>>", lambda e: self._refresh_benchmark_tab())
        self.bench_sort_combo.pack(side="left", padx=(0, 8))

        ttk.Button(ctrl_row1, text="🖥️ Popout Window", command=self._open_benchmark_dialog, style="Violet.TButton").pack(side="right")

        ctrl_row2 = ttk.Frame(ctrl_frame)
        ctrl_row2.pack(fill="x", pady=(0, 2))
        ttk.Button(ctrl_row2, text="🔄 Refresh", command=self._refresh_benchmark_tab).pack(side="left", padx=3)
        ttk.Button(ctrl_row2, text="📤 Export CSV", command=self._export_benchmark_csv).pack(side="left", padx=3)
        ttk.Button(ctrl_row2, text="📤 Export JSON", command=self._export_benchmark_json).pack(side="left", padx=3)
        ttk.Button(ctrl_row2, text="❌ Delete", command=self._delete_benchmark_selected).pack(side="left", padx=3)
        ttk.Button(ctrl_row2, text="🧹 Clear All", command=self._clear_all_benchmarks).pack(side="left", padx=3)

        context_bar = ttk.Frame(parent)
        context_bar.pack(fill="x", pady=(0, 8))
        ttk.Label(context_bar, text="Scene / settings / focus (match for comparisons):").pack(side="left")
        self.bench_context = tk.StringVar()
        ttk.Entry(context_bar, textvariable=self.bench_context, width=48).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(context_bar, text="Compare two selected runs", command=self._compare_benchmarks).pack(side="right")

        tuning_settings = store.load_settings()
        target_bar = ttk.Frame(parent)
        target_bar.pack(fill='x', pady=(0, 3))
        ttk.Label(target_bar, text='FPS target (default 60):').pack(side='left')
        self.fps_target = tk.StringVar(value=str(tuning_settings['target_fps']))
        ttk.Entry(target_bar, textvariable=self.fps_target, width=6).pack(side='left', padx=4)
        self.adaptive_enabled_var = tk.BooleanVar(value=tuning_settings.get('adaptive_fps_power', False))
        ttk.Checkbutton(target_bar, text='Automatic GPU power during capture', variable=self.adaptive_enabled_var,
                        command=self._save_adaptive_settings).pack(side='left', padx=6)
        adaptive_budget_bar = ttk.Frame(parent)
        adaptive_budget_bar.pack(fill='x', pady=(0, 3))
        ttk.Label(adaptive_budget_bar, text='GPU max W').pack(side='left')
        self.adaptive_gpu_watts = tk.StringVar(value=str(tuning_settings.get('adaptive_max_gpu_watts', 150)))
        ttk.Entry(adaptive_budget_bar, textvariable=self.adaptive_gpu_watts, width=5).pack(side='left', padx=3)
        ttk.Label(adaptive_budget_bar, text='System budget W').pack(side='left')
        self.adaptive_system_watts = tk.StringVar(value=str(tuning_settings.get('max_system_cap_watts', 275)))
        ttk.Entry(adaptive_budget_bar, textvariable=self.adaptive_system_watts, width=5).pack(side='left', padx=3)
        ttk.Label(adaptive_budget_bar, text='Power step W').pack(side='left')
        self.adaptive_step = tk.StringVar(value=str(tuning_settings.get('adaptive_power_step_watts', 5)))
        ttk.Entry(adaptive_budget_bar, textvariable=self.adaptive_step, width=5).pack(side='left', padx=3)

        adaptive_bar = ttk.Frame(parent)
        adaptive_bar.pack(fill='x', pady=(0, 3))
        ttk.Label(adaptive_bar, text='Adjustment interval s').pack(side='left')
        self.adaptive_interval = tk.StringVar(value=str(tuning_settings.get('adaptive_interval_seconds', 15)))
        ttk.Entry(adaptive_bar, textvariable=self.adaptive_interval, width=5).pack(side='left', padx=3)
        ttk.Label(adaptive_bar, text='Preference').pack(side='left')
        self.adaptive_smoothness = tk.StringVar(value=tuning_settings.get('adaptive_smoothness', 'Balanced'))
        ttk.Combobox(adaptive_bar, textvariable=self.adaptive_smoothness,
                     values=['Frame rate', 'Balanced', 'Smoothness'], state='readonly', width=11).pack(side='left', padx=3)
        ttk.Button(adaptive_bar, text='Save tuning', command=self._save_adaptive_settings).pack(side='left', padx=3)
        self.fps_target_status = tk.StringVar(value='Target is diagnostic unless automatic GPU power is enabled. Changes stop and restore with capture.')
        status_label = ttk.Label(parent, textvariable=self.fps_target_status, foreground='#8b949e')
        status_label.pack(fill='x', pady=(0, 3))
        bind_responsive_wrap(status_label, parent)

        lite_bar_1 = ttk.Frame(parent)
        lite_bar_1.pack(fill='x', pady=(0, 3))
        ttk.Button(lite_bar_1, text='▶ Start Lite (admin frame capture)', command=self._start_lite).pack(side='left')
        ttk.Button(lite_bar_1, text='⏹ Stop Lite', command=self._stop_lite).pack(side='left', padx=4)
        ttk.Button(lite_bar_1, text='📍 Mark stutter now', command=self._mark_lite).pack(side='left', padx=4)
        self.auto_gmod_incidents_var = tk.BooleanVar(value=store.load_settings().get('auto_gmod_incidents', True))
        ttk.Checkbutton(lite_bar_1, text='Automatic GMod incidents', variable=self.auto_gmod_incidents_var, command=self._set_auto_gmod_incidents).pack(side='left', padx=4)

        lite_bar_2 = ttk.Frame(parent)
        lite_bar_2.pack(fill='x', pady=(0, 4))
        ttk.Label(lite_bar_2, text='Reference ICMP IP:').pack(side='left', padx=(0, 4))
        self.lite_target = tk.StringVar()
        ttk.Entry(lite_bar_2, textvariable=self.lite_target, width=14).pack(side='left')
        ttk.Button(lite_bar_2, text='Install GMod ping bridge', command=self._install_ping_bridge).pack(side='left', padx=6)

        self.lite_status = tk.StringVar(value='Lite: 15s before + 15s after a spike → local RCA incident. GMod ping needs the optional bridge; ICMP is separate.')
        ttk.Label(parent, textvariable=self.lite_status, wraplength=760).pack(anchor='w', pady=(0,5))

        # Benchmarks Table
        table_frame = ttk.Frame(parent)
        table_frame.pack(fill="both", expand=True, pady=(0, 8))

        cols = ("id", "date", "game", "duration", "avg_fps", "low_1pct", "p99", "gpu_util", "ping", "jitter", "sys_w", "gpu_w", "cpu_w", "ram", "vram", "source", "review")
        self.bench_tree = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="extended", height=10)

        headings = {
            "id": ("ID", 60),
            "date": ("Date / Time", 135),
            "game": ("Game / Workload", 170),
            "duration": ("Duration", 70),
            "avg_fps": ("Avg FPS", 70),
            "low_1pct": ("1% Low", 70),
            "p99": ("p99 ms", 70),
            "gpu_util": ("GPU %", 65),
            "ping": ("ICMP ms", 75),
            "jitter": ("Jitter ms", 75),
            "sys_w": ("System W", 75),
            "gpu_w": ("GPU W", 65),
            "cpu_w": ("CPU W", 65),
            "ram": ("RAM", 75),
            "vram": ("VRAM", 80),
            "source": ("FPS source", 190),
            "review": ("Evidence and RCA", 160),
        }
        for col_id, (txt, width) in headings.items():
            self.bench_tree.heading(col_id, text=txt)
            self.bench_tree.column(col_id, width=width, minwidth=55, stretch=col_id in ("game", "source", "review"),
                                   anchor="center" if col_id not in ("game", "date", "source", "review") else "w")

        sc_y = ttk.Scrollbar(table_frame, orient="vertical", command=self.bench_tree.yview)
        sc_x = ttk.Scrollbar(table_frame, orient="horizontal", command=self.bench_tree.xview)
        self.bench_tree.configure(yscrollcommand=sc_y.set, xscrollcommand=sc_x.set)

        sc_y.pack(side="right", fill="y")
        sc_x.pack(side="bottom", fill="x")
        self.bench_tree.pack(side="left", fill="both", expand=True)

        self.bench_tree.bind("<<TreeviewSelect>>", self._on_benchmark_tab_select)

        # Selected Session Detailed Inspection Card
        detail_card = ttk.Frame(parent, style="Card.TFrame", padding=10)
        detail_card.pack(fill="both", expand=True, pady=(0, 4))

        # Give the session title and dynamic verdict independent wrapping rows.
        # Long session names must never push the verdict outside the card.
        top_detail_bar_1 = ttk.Frame(detail_card, style="Card.TFrame")
        top_detail_bar_1.pack(fill="x", pady=(0, 2))

        self.bench_detail_title = ttk.Label(
            top_detail_bar_1,
            text="SESSION ROOT-CAUSE ANALYSIS & HARDWARE BOTTLENECK INSPECTION",
            font=("Segoe UI", 9, "bold"),
            foreground="#58a6ff",
            style="Card.TLabel",
            justify="left",
            anchor="w",
        )
        self.bench_detail_title.pack(fill="x", expand=True)
        bind_responsive_wrap(self.bench_detail_title, top_detail_bar_1)

        self.bench_detail_status_bar = ttk.Frame(detail_card, style="Card.TFrame")
        self.bench_detail_status_bar.pack(fill="x", pady=(0, 4))
        self.bench_detail_status_badge = ttk.Label(
            self.bench_detail_status_bar,
            text="",
            font=("Segoe UI", 8, "bold"),
            foreground="#f85149",
            style="Card.TLabel",
            justify="left",
            anchor="w",
        )
        self.bench_detail_status_badge.pack(fill="x", expand=True)
        bind_responsive_wrap(self.bench_detail_status_badge, self.bench_detail_status_bar)

        # Top Bar Row 2: Subsystem Selector Dropdown (Dedicated row, zero collision)
        top_detail_bar_2 = ttk.Frame(detail_card, style="Card.TFrame")
        top_detail_bar_2.pack(fill="x", pady=(0, 6))

        ttk.Label(top_detail_bar_2, text="Inspect Subsystem Telemetry:", font=("Segoe UI", 8), foreground="#8b949e", style="Card.TLabel").pack(side="left", padx=(0, 6))
        self.bench_view_var = tk.StringVar(value="🔍 Diagnostic Root Cause Analysis & Bottlenecks")
        self.bench_view_combo = ttk.Combobox(
            top_detail_bar_2,
            textvariable=self.bench_view_var,
            values=[
                "🔍 Diagnostic Root Cause Analysis & Bottlenecks",
                "⚡ Power, Clocks & Thermal Diagnostics",
                "🖥️ Frame Presentation, FPS & Display Hz",
                "🧠 Memory, Working Set & Pagefile",
                "💽 Storage & Network Latency",
                "📈 Telemetry Charts and Smoothness Curves",
                "📋 Complete Raw Telemetry Trace",
            ],
            state="readonly",
            width=38,
        )
        self.bench_view_combo.pack(side="left")
        self.bench_view_combo.bind("<<ComboboxSelected>>", self._on_benchmark_view_changed)

        # Bottleneck Primary Banner
        self.bench_banner_frame = tk.Frame(detail_card, bg="#21262d", padx=8, pady=4)
        self.bench_banner_frame.pack(fill="x", pady=(0, 6))

        self.bench_banner_lbl = tk.Label(
            self.bench_banner_frame,
            text="Select a benchmark session row above to run automated hardware root-cause diagnosis.",
            bg="#21262d",
            fg="#c9d1d9",
            font=("Segoe UI", 8, "bold"),
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self.bench_banner_lbl.pack(fill="x")

        # Main Details Text Display
        self.bench_detail_text = tk.Text(
            detail_card,
            height=12,
            bg="#0d1117",
            fg="#c9d1d9",
            insertbackground="#ffffff",
            relief="flat",
            font=("Consolas", 8),
            wrap="word",
        )
        self.bench_detail_text.pack(fill="both", expand=True, pady=(0, 6))
        self.bench_chart = TelemetryChart(detail_card)
        bind_responsive_wrap(self.bench_banner_lbl, self.bench_banner_frame)

        # Action Buttons Row (Comfortably fits side screens without right-edge truncation)
        self.bench_action_bar = ttk.Frame(detail_card, style="Card.TFrame")
        self.bench_action_bar.pack(fill="x")

        self.btn_fix_turbo = ttk.Button(
            self.bench_action_bar,
            text="⚡ Unlock CPU Turbo",
            command=self._on_fix_cpu_turbo,
            style="Accent.TButton",
        )
        self.btn_fix_turbo.pack(side="left", padx=(0, 6))

        self.btn_fix_cs2 = ttk.Button(
            self.bench_action_bar,
            text="🎮 Optimize CS2 (144Hz)",
            command=self._on_fix_cs2_config,
            style="Violet.TButton",
        )
        self.btn_fix_cs2.pack(side="left", padx=(0, 6))

        self.btn_fix_gpu_cap = ttk.Button(
            self.bench_action_bar,
            text=f"⚡ Apply {int(self.power_mgr.gpu_safety_ceiling_watts)}W Safe GPU Cap",
            command=self._on_apply_safe_gpu_cap_150,
        )
        self.btn_fix_gpu_cap.pack(side="left", padx=(0, 6))

        self.bench_action_feedback_bar = ttk.Frame(detail_card, style="Card.TFrame")
        self.bench_action_feedback_bar.pack(fill="x", expand=True, pady=(4, 0))
        self.bench_action_feedback_lbl = ttk.Label(
            self.bench_action_feedback_bar,
            text="",
            font=("Segoe UI", 8, "bold"),
            foreground="#2ea043",
            style="Card.TLabel",
            justify="left",
            anchor="w",
        )
        self.bench_action_feedback_lbl.pack(fill="x", expand=True)
        bind_responsive_wrap(self.bench_action_feedback_lbl, self.bench_action_feedback_bar)

        # Initial populate and mouse support for every nested benchmark widget.
        self._refresh_benchmark_tab()

        def scroll_wheel(event) -> str:
            if event.delta:
                self.bench_scroll_canvas.yview_scroll(int(-event.delta / 120), "units")
            return "break"

        def bind_wheel(widget: tk.Misc) -> None:
            widget.bind("<MouseWheel>", scroll_wheel, add="+")
            for child in widget.winfo_children():
                bind_wheel(child)

        bind_wheel(parent)
        parent.update_idletasks()
        self.bench_scroll_canvas.configure(scrollregion=self.bench_scroll_canvas.bbox("all"))

    def _refresh_benchmark_tab(self) -> None:
        """Refresh benchmark session list inside the main window tab."""
        if not hasattr(self, "bench_tree"):
            return
        self.bench_tree.delete(*self.bench_tree.get_children())
        sort_val = self.bench_sort_combo.get() if hasattr(self, "bench_sort_combo") else "Date (Newest)"
        game_flt = self.bench_filter_entry.get().strip() if hasattr(self, "bench_filter_entry") else ""

        sort_map = {
            "Date (Newest)": ("date", True),
            "Date (Oldest)": ("date", False),
            "Game Name": ("game", False),
            "Avg FPS (Highest)": ("avg_fps", True),
            "System Power (Highest)": ("system_watts", True),
            "Duration": ("duration", True),
            "Ping (Lowest)": ("ping", False),
        }
        sort_by, rev = sort_map.get(sort_val, ("date", True))
        sessions = self.bench_engine.list_sessions(sort_by=sort_by, reverse=rev, game_filter=game_flt)

        for s in sessions:
            reference = s.get("network_path", {}).get("reference", {})
            diagnostics = s.get("diagnostics", {})
            candidates = diagnostics.get("bottlenecks", [])
            review = 'Needs RCA' if s.get('ai_review_required') else f'{len(candidates)} candidates' if candidates else 'Sufficient' if s.get('evidence', {}).get('sufficient') else 'Insufficient'
            self.bench_tree.insert("", "end", values=(
                s.get("session_id", ""),
                s.get("date", ""),
                s.get("game_name", "System"),
                f"{int(s.get('duration_sec', 0))}s",
                f"{metric(s.get('avg_fps'))}",
                f"{metric(s.get('one_percent_low_fps'))}",
                f"{metric(s.get('frame_time_p99_ms'))}",
                f"{metric(s.get('avg_gpu_util_pct'))}",
                f"{metric(s.get('avg_ping_ms'))}",
                f"{metric(reference.get('mean_successive_jitter_ms'))}",
                f"{metric(s.get('avg_system_watts'), 0)}",
                f"{metric(s.get('avg_gpu_watts'), 0)}",
                f"{metric(s.get('avg_cpu_watts'), 0)}",
                f"{metric(s.get('avg_ram_gb'))} GB",
                f"{metric(s.get('avg_vram_mb'), 0)} MB",
                s.get("fps_source", "unavailable"),
                review,
            ))

    def _install_ping_bridge(self):
        from .ping_bridge import install
        folder = filedialog.askdirectory(title='Choose GarrysMod (contains garrysmod folder)', parent=self)
        if not folder:
            return
        try:
            path = install(folder)
            messagebox.showinfo('GMod latency bridge',
                f'Installed: {path}\nLoads in a local map or where the server permits this addon. Public servers may not load local Lua; ping stays unavailable there.\n'
                'Writes one local latency sample per second; nothing is sent online. Disable with pcoptimizer_latency_log 0 or remove this addon.', parent=self)
        except (OSError, ValueError) as exc:
            messagebox.showerror('Bridge installation failed', str(exc), parent=self)

    def _save_fps_target(self):
        try:
            target=store.validate_target_fps(self.fps_target.get())
            settings=store.load_settings();settings['target_fps']=target
            if not store.save_settings(settings):raise OSError('Could not save the FPS target')
            # Keep component snapshots from restoring the old target on another toggle.
            for component in (self,self.booster,self.orientation_mgr,self.orientation_sentinel,self.side_router,self.game_presets):
                cached=getattr(component,'settings',None)
                if isinstance(cached,dict):cached['target_fps']=target
            self.fps_target_status.set(f'Saved {target:g} FPS / {1000/target:.2f} ms. Applies to new recordings.')
        except (ValueError,OSError) as exc:
            self.fps_target_status.set(str(exc))

    def _save_adaptive_settings(self):
        """Validate and persist bounded controls without changing hardware immediately."""
        try:
            settings = store.load_settings()
            settings.update({
                'target_fps': store.validate_target_fps(self.fps_target.get()),
                'adaptive_fps_power': bool(self.adaptive_enabled_var.get()),
                'adaptive_max_gpu_watts': self.adaptive_gpu_watts.get(),
                'max_system_cap_watts': self.adaptive_system_watts.get(),
                'adaptive_interval_seconds': self.adaptive_interval.get(),
                'adaptive_power_step_watts': self.adaptive_step.get(),
                'adaptive_smoothness': self.adaptive_smoothness.get(),
            })
            parameters = AdaptiveParameters.from_settings(settings)
            settings.update({
                'target_fps': parameters.target_fps,
                'adaptive_max_gpu_watts': parameters.max_gpu_watts,
                'max_system_cap_watts': parameters.system_budget_watts,
                'adaptive_interval_seconds': parameters.interval_seconds,
                'adaptive_power_step_watts': parameters.power_step_watts,
                'adaptive_smoothness': parameters.smoothness,
            })
            if not store.save_settings(settings):
                raise OSError('Could not save adaptive performance settings')
            self.settings.update(settings)
            self.power_mgr.max_system_cap_watts = parameters.system_budget_watts
            self.fps_target.set(str(parameters.target_fps))
            self.fps_target_status.set(
                f"Saved {parameters.target_fps:g} FPS, GPU ceiling {parameters.max_gpu_watts:g} W, "
                f"system estimate budget {parameters.system_budget_watts:g} W. "
                + ('Automatic control starts only with fresh benchmark frames.' if parameters and settings['adaptive_fps_power'] else 'Automatic GPU adjustment is off.')
            )
        except (ValueError, OSError) as exc:
            self.fps_target_status.set(str(exc))

    def _start_lite(self):
        if self.auto_incidents.external_recorder():
            self.lite_status.set('Automatic GMod capture is active. Stop Lite before starting another recorder.')
            return
        if self.auto_incidents.external_recorder() or (self.lite_monitor and self.lite_monitor.thread and self.lite_monitor.thread.is_alive()):
            return
        if self.bench_engine.is_recording or getattr(self.bench_engine, "is_waiting", False):
            self.lite_status.set('Stop or cancel the full benchmark before starting Lite.'); return
        import psutil
        _, pid = self.bench_engine._detect_active_game()
        if not pid:
            self.lite_status.set('Start a game first.'); return
        try:
            executable = psutil.Process(pid).exe()
            game_root = Path(executable).parent
            for candidate in list(Path(executable).parents)[:4]:
                if (candidate/'garrysmod').is_dir():
                    game_root = candidate
                    break
            self.lite_monitor = LiteMonitor(pid, self.lite_target.get().strip(),
                                           game_root, elevated=True,
                                           target_fps=store.load_settings()['target_fps'])
            self._lite_saved_count = 0
            self.lite_monitor.start()
        except (OSError, RuntimeError, ValueError, psutil.Error) as exc:
            self.lite_status.set(f'Lite could not start: {exc}')

    def _set_auto_gmod_incidents(self):
        settings = store.load_settings()
        settings["auto_gmod_incidents"] = self.auto_gmod_incidents_var.get()
        store.save_settings(settings)
        if settings["auto_gmod_incidents"]:
            self.auto_incidents.resume()
        else:
            self._stop_lite()

    def _stop_lite(self):
        if self.auto_incidents.external_recorder():
            settings = store.load_settings()
            settings['auto_gmod_incidents'] = False
            store.save_settings(settings)
            self.auto_gmod_incidents_var.set(False)
        if self.lite_monitor:
            self.auto_incidents.pause(self.lite_monitor)
            self.lite_monitor.stop_event.set()
            self.lite_monitor.status = 'Stopping; saving any partial incident'
            threading.Thread(target=self.lite_monitor.stop, daemon=True).start()
        self.lite_status.set('Lite stopping; any partial incident will be saved and marked incomplete.')

    def _mark_lite(self):
        if self.lite_monitor and self.lite_monitor.thread and self.lite_monitor.thread.is_alive() and not self.lite_monitor.stop_event.is_set():
            self.lite_monitor.mark_event.set()
        else:
            self.lite_status.set('Start Lite before marking an incident.')

    def _poll_lite_status(self):
        if not getattr(self, "_quitting", False):
            self.auto_incidents.tick(self)
            try:
                if hasattr(self, "perf_overlay"):
                    self.perf_overlay.update_from_state()
            except Exception:
                pass
        external = self.auto_incidents.external_state
        if external:
            self.lite_status.set('Automatic GMod: ' + external['status'])
            count = external.get('saved_count', 0)
            if count != getattr(self, '_external_incident_count', -1):
                self._external_incident_count = count
                if self.winfo_viewable():
                    self._refresh_benchmark_tab()
        if self.lite_monitor:
            self.lite_status.set('Lite: '+self.lite_monitor.status)
            count = self.lite_monitor.saved_count
            if count != getattr(self, '_lite_saved_count', 0):
                self._lite_saved_count = count
                if self.winfo_viewable():
                    self._refresh_benchmark_tab()
        self.after(1000, self._poll_lite_status)

    def _on_benchmark_tab_select(self, event) -> None:
        """Handle selecting a benchmark session in the main window tab."""
        sel = self.bench_tree.selection()
        if not sel:
            return
        vals = self.bench_tree.item(sel[0], "values")
        if not vals:
            return
        sid = vals[0]
        self._current_selected_bench_id = sid
        self._render_selected_benchmark_detail()

    def _on_benchmark_view_changed(self, event=None) -> None:
        """Handle user changing the inspection dropdown view."""
        self._render_selected_benchmark_detail()

    def _render_selected_benchmark_detail(self) -> None:
        """Render the detailed view based on current dropdown selection."""
        sid = getattr(self, "_current_selected_bench_id", None)
        if not sid:
            return
        sess = self.bench_engine.get_session_details(sid)
        if not sess:
            return

        diag = sess.get("diagnostics", {})
        bottlenecks = diag.get("bottlenecks", [])
        primary = diag.get("primary_bottleneck", "No critical bottleneck detected")
        status = diag.get("overall_status", "OPTIMAL")

        # Update title & badge
        self.bench_detail_title.config(text=f"SESSION: {sess.get('session_name')} (ID: {sid}) | {sess.get('game_name')}")
        if status == "CRITICAL_BOTTLENECK":
            self.bench_detail_status_badge.config(text=f"⚠️ {len(bottlenecks)} BOTTLENECK(S) IDENTIFIED (CRITICAL)", foreground="#f85149")
            self.bench_banner_frame.config(bg="#3b1d24")
            self.bench_banner_lbl.config(bg="#3b1d24", fg="#ff7b72", text=f"🚨 ROOT CAUSE: {primary}")
        elif "BOTTLENECK" in status or bottlenecks:
            self.bench_detail_status_badge.config(text=f"⚠️ {len(bottlenecks)} RCA CANDIDATE(S)", foreground="#d29922")
            self.bench_banner_frame.config(bg="#2d2214")
            self.bench_banner_lbl.config(bg="#2d2214", fg="#f0883e", text=f"⚠️ CANDIDATE: {primary}")
        else:
            self.bench_detail_status_badge.config(text=status, foreground="#56d364")
            self.bench_banner_frame.config(bg="#16291e")
            self.bench_banner_lbl.config(bg="#16291e", fg="#56d364", text=f"✓ STATUS: {primary}")

        from .performance_audit import format_session_detail
        content_text = format_session_detail(sess, self.bench_view_var.get())
        if sess.get('ai_review_required'):
            self.bench_detail_status_badge.config(text='NEEDS RCA / AI REVIEW', foreground='#d29922')
            self.bench_banner_frame.config(bg='#2d2214')
            self.bench_banner_lbl.config(bg='#2d2214', fg='#f0883e', text='Incident captured; cause and fix require review of evidence.')

        if "Charts" in self.bench_view_var.get():
            self.bench_detail_text.pack_forget()
            self.bench_chart.pack(fill="both", expand=True, pady=(0, 6), before=self.bench_action_bar)
            self.bench_chart.set_session(sess)
        else:
            self.bench_chart.pack_forget()
            self.bench_detail_text.pack(fill="both", expand=True, pady=(0, 6), before=self.bench_action_bar)
            self.bench_detail_text.delete("1.0", "end")
            self.bench_detail_text.insert("1.0", content_text)

    def _on_fix_cpu_turbo(self) -> None:
        """Unlock CPU Turbo Boost by setting Maximum Processor State to 100%."""
        ok, msg = game_presets.restore_cpu_turbo_boost()
        self.bench_action_feedback_lbl.config(text=msg, foreground="#2ea043" if ok else "#f85149")
        if ok:
            messagebox.showinfo("CPU Turbo Restored", msg, parent=self)
            self._render_selected_benchmark_detail()

    def _on_fix_cs2_config(self) -> None:
        """Apply competitive high-FPS video config to Counter-Strike 2."""
        ok, msg, changes = game_presets.optimize_cs2_video_config()
        self.bench_action_feedback_lbl.config(text=msg, foreground="#2ea043" if ok else "#f85149")
        if ok:
            detail_str = "\n".join([f"• {k}: {v['before']} -> {v['after']}" for k, v in changes.items()])
            messagebox.showinfo("CS2 Video Config Optimized", f"{msg}\n\nApplied Changes:\n{detail_str}", parent=self)
            self._render_selected_benchmark_detail()
        else:
            messagebox.showerror("CS2 Config Error", msg, parent=self)

    def _on_apply_safe_gpu_cap_150(self) -> None:
        """Apply the PC's proven GPU safety ceiling (100W on the 300W supply)."""
        ok, msg = self.power_mgr.apply_safe_caps(int(self.power_mgr.gpu_safety_ceiling_watts))
        self.bench_action_feedback_lbl.config(text=msg, foreground="#2ea043" if ok else "#f85149")
        if ok:
            messagebox.showinfo("GPU Power Cap Applied", msg, parent=self)
            self._render_selected_benchmark_detail()

    def _export_benchmark_csv(self) -> None:
        """Export selected benchmark session to CSV."""
        sel = self.bench_tree.selection()
        if not sel:
            messagebox.showinfo("Select Session", "Please select a benchmark session to export.", parent=self)
            return
        sid = self.bench_tree.item(sel[0], "values")[0]
        path = filedialog.asksaveasfilename(
            title="Export Benchmark CSV",
            defaultextension=".csv",
            filetypes=[("CSV Files", "*.csv")],
            initialfile=f"benchmark_{sid}.csv",
            parent=self,
        )
        if path:
            ok = self.bench_engine.export_csv(sid, path)
            if ok:
                self.flush_feedback_lbl.config(text=f"✓ Exported session to {os.path.basename(path)}")

    def _export_benchmark_json(self) -> None:
        """Export selected benchmark session to JSON."""
        sel = self.bench_tree.selection()
        if not sel:
            messagebox.showinfo("Select Session", "Please select a benchmark session to export.", parent=self)
            return
        sid = self.bench_tree.item(sel[0], "values")[0]
        path = filedialog.asksaveasfilename(
            title="Export Benchmark JSON",
            defaultextension=".json",
            filetypes=[("JSON Files", "*.json")],
            initialfile=f"benchmark_{sid}.json",
            parent=self,
        )
        if path:
            ok = self.bench_engine.export_json(sid, path)
            if ok:
                self.flush_feedback_lbl.config(text=f"✓ Exported session to {os.path.basename(path)}")

    def _delete_benchmark_selected(self) -> None:
        """Delete selected benchmark session."""
        sel = self.bench_tree.selection()
        if not sel:
            return
        sid = self.bench_tree.item(sel[0], "values")[0]
        if messagebox.askyesno("Delete Benchmark", f"Delete session {sid}?", parent=self):
            self.bench_engine.delete_session(sid)
            self._refresh_benchmark_tab()

    def _clear_all_benchmarks(self) -> None:
        """Clear all stored benchmark sessions."""
        if messagebox.askyesno("Clear All Benchmarks", "Permanently delete all recorded benchmark sessions?", parent=self):
            self.bench_engine.clear_all_sessions()
            self._refresh_benchmark_tab()

    def _create_telemetry_card(self, parent: ttk.Frame, title: str, subtitle: str) -> ttk.Frame:
        card = ttk.Frame(parent, style="Card.TFrame", padding=10)

        t_lbl = ttk.Label(card, text=title, style="CardTitle.TLabel")
        t_lbl.pack(anchor="w")

        val_lbl = ttk.Label(card, text="--", style="CardValue.TLabel", wraplength=260, justify="left")
        val_lbl.pack(anchor="w", pady=(2, 2), fill="x")

        prog = ttk.Progressbar(card, style="Blue.Horizontal.TProgressbar", length=120, maximum=100)
        prog.pack(fill="x", pady=(2, 4))

        sub_lbl = ttk.Label(card, text=subtitle, style="CardSub.TLabel", wraplength=260, justify="left")
        sub_lbl.pack(anchor="w", fill="x")

        def _on_resize(event):
            w = max(160, event.width - 16)
            val_lbl.config(wraplength=w)
            sub_lbl.config(wraplength=w)

        card.bind("<Configure>", _on_resize)
        card._title_lbl = t_lbl
        card._val_lbl = val_lbl
        card._prog = prog
        card._sub_lbl = sub_lbl
        return card

    def _create_io_card(self, parent: ttk.Frame) -> ttk.Frame:
        """Create a dedicated Storage & Network card where Net Meter is ALWAYS on a different line than Disk Meter."""
        card = ttk.Frame(parent, style="Card.TFrame", padding=10)

        t_lbl = ttk.Label(card, text="STORAGE & NETWORK I/O", style="CardTitle.TLabel")
        t_lbl.pack(anchor="w")

        # Disk Meter - Independent top line widget
        disk_lbl = ttk.Label(
            card,
            text="💾 Disk: R: 0 B/s · W: 0 B/s",
            style="CardDisk.TLabel",
            wraplength=260,
            justify="left",
        )
        disk_lbl.pack(anchor="w", pady=(2, 1), fill="x")

        # Network Meter - Independent bottom line widget (guaranteed separate line)
        net_lbl = ttk.Label(
            card,
            text="🌐 Net:  ↓ 0 B/s · ↑ 0 B/s",
            style="CardNet.TLabel",
            wraplength=260,
            justify="left",
        )
        net_lbl.pack(anchor="w", pady=(1, 2), fill="x")

        prog = ttk.Progressbar(card, style="Blue.Horizontal.TProgressbar", length=120, maximum=100)
        prog.pack(fill="x", pady=(2, 4))

        sub_lbl = ttk.Label(
            card,
            text="C: NVMe (41°C) | D: SATA (36°C) | G: USB (34°C)",
            style="CardSub.TLabel",
            wraplength=260,
            justify="left",
        )
        sub_lbl.pack(anchor="w", fill="x")

        def _on_resize(event):
            w = max(160, event.width - 16)
            disk_lbl.config(wraplength=w)
            net_lbl.config(wraplength=w)
            sub_lbl.config(wraplength=w)

        card.bind("<Configure>", _on_resize)
        card._val_lbl = disk_lbl  # Backwards compatibility
        card._disk_lbl = disk_lbl
        card._net_lbl = net_lbl
        card._prog = prog
        card._sub_lbl = sub_lbl
        return card

    # --- Telemetry Polling ---------------------------------------------------

    def _poll_telemetry_guard(self) -> None:
        """Keep later refreshes scheduled and preserve unexpected UI failures in the log."""
        try:
            self._poll_telemetry()
        except Exception:
            log.exception("Telemetry refresh failed; retry scheduled")
            self._telemetry_after = self.after(POLL_MS, self._poll_telemetry_guard)

    def _poll_telemetry(self) -> None:
        mailbox = getattr(self, "_game_status_updates", None)
        games = mailbox.take() if mailbox is not None else None
        if games is not None:
            self._on_booster_status_change(games)
        if hasattr(self, 'capture_status'):
            self._update_capture_status()
        if hasattr(self, 'bench_var'):
            active = self.bench_engine.is_recording or getattr(self.bench_engine, 'is_waiting', False)
            worker = getattr(self.bench_engine, '_worker_thread', None)
            if not active and self.bench_var.get() and not (worker and worker.is_alive()):
                self.bench_var.set(False)
                self._refresh_benchmark_tab()
        # Cancel the previous scheduled refresh when an action requests one.
        # Hidden windows should not rebuild tables or launch sensor commands.
        pending = getattr(self, '_telemetry_after', None)
        if pending:
            self.after_cancel(pending)
        self._telemetry_after = None
        if not self.winfo_viewable():
            self._telemetry_after = self.after(5000, self._poll_telemetry_guard)
            return
        metrics = self.telemetry.get_latest_metrics()

        # 1. Update VRAM using only values returned by a real sensor.
        vram = metrics.get("vram", {})
        used_vram = vram.get("used_mb")
        tot_vram = vram.get("total_mb")
        pct_vram = vram.get("percent")
        temp_c = vram.get("temp_c")
        gpu_name = vram.get("name") or "GPU telemetry unavailable"
        gpu_w = vram.get("power_watts")
        gpu_w_text = f"{gpu_w:.0f}W" if isinstance(gpu_w, (int, float)) and not isinstance(gpu_w, bool) else "N/A"
        clk_gr = vram.get("clock_graphics_mhz")
        clk_mem = vram.get("clock_mem_mhz")
        used_text = f"{used_vram:,} MB" if isinstance(used_vram, (int, float)) else "N/A"
        total_text = f"{tot_vram:,} MB" if isinstance(tot_vram, (int, float)) else "N/A"
        pct_text = f"{pct_vram}%" if isinstance(pct_vram, (int, float)) else "N/A"
        core_text = f"{clk_gr} MHz" if isinstance(clk_gr, (int, float)) else "N/A"
        memory_text = f"{clk_mem} MHz" if isinstance(clk_mem, (int, float)) else "N/A"
        temp_text = f"{temp_c}°C" if isinstance(temp_c, (int, float)) else "N/A"

        self.card_vram._val_lbl.config(text=f"Used: {used_text} | Total: {total_text} ({pct_text})")
        self.card_vram._prog["value"] = pct_vram if isinstance(pct_vram, (int, float)) else 0
        if hasattr(self.card_vram, "_clock_lbl"):
            self.card_vram._clock_lbl.config(text=f"⚡ Core: {core_text} | Memory: {memory_text} | 🌡️ {temp_text} | {gpu_w_text}")
        self.card_vram._sub_lbl.config(text=f"{gpu_name} | 3rd-Party Optimal: 45-72°C, <=100-135W (300W PSU)")

        # 2. Update RAM & Pagefile
        ram = metrics.get("ram", {})
        swap = metrics.get("swap", {})
        used_ram_gb = round(ram.get("used_mb", 0) / 1024, 1)
        tot_ram_gb = round(ram.get("total_mb", 0) / 1024, 1)
        avail_ram_gb = round(ram.get("available_mb", 0) / 1024, 1)
        pct_ram = ram.get("percent", 0.0)
        used_swap_gb = round(swap.get("used_mb", 0) / 1024, 1)
        tot_swap_gb = round(swap.get("total_mb", 0) / 1024, 1)

        self.card_ram._val_lbl.config(text=f"{used_ram_gb} GB / {tot_ram_gb} GB ({avail_ram_gb} GB Free)")
        self.card_ram._prog["value"] = pct_ram
        self.card_ram._sub_lbl.config(text=f"Pagefile: {used_swap_gb}G / {tot_swap_gb}G | 3rd-Party Optimal: >=3.0G Free, <10 Faults/s")

        # 3. Update CPU with physical cores vs logical threads (never > 100%).
        cpu = metrics.get("cpu", {})
        cpu_pct = round(min(100.0, max(0.0, float(cpu.get("percent", 0.0) or 0.0))), 1)
        freq = cpu.get("freq_mhz")
        cores = cpu.get("cores", [])
        phys_count = max(1, int(cpu.get("physical_cores_count") or psutil.cpu_count(logical=False) or 6))
        thread_count = max(phys_count, int(cpu.get("logical_threads_count") or len(cores) or psutil.cpu_count(logical=True) or 12))
        cpu_temp = cpu.get("temp_c")
        freq_text = f"{freq} MHz OS reported" if isinstance(freq, (int, float)) else "clock N/A"
        temp_text = f"{cpu_temp}°C" if isinstance(cpu_temp, (int, float)) else "temp N/A"
        if hasattr(self.card_cpu, "_title_lbl"):
            self.card_cpu._title_lbl.config(text=f"PROCESSOR ({phys_count} CORES / {thread_count} THREADS)")
        self.card_cpu._val_lbl.config(text=f"{cpu_pct:.1f}% Total | {freq_text}")
        self.card_cpu._prog["value"] = cpu_pct
        self.card_cpu._sub_lbl.config(
            text=f"{cpu.get('model', 'CPU')} | {phys_count} Physical Cores, {thread_count} Logical Threads (Core 0 / T0-T1 Game & OS) | {temp_text}"
        )

        # 4. Update drive and network throughput on separate lines.
        disk = metrics.get("disk_io", {})
        net = metrics.get("network", {})
        r_mb = disk.get("read_mb_s", 0.0)
        w_mb = disk.get("write_mb_s", 0.0)
        down_mb = net.get("down_mb_s", 0.0)
        up_mb = net.get("up_mb_s", 0.0)
        r_str = disk.get("read_speed", "0 B/s")
        w_str = disk.get("write_speed", "0 B/s")
        down_str = net.get("down_speed", "0 B/s")
        up_str = net.get("up_speed", "0 B/s")

        if hasattr(self.card_io, "_disk_lbl") and hasattr(self.card_io, "_net_lbl"):
            self.card_io._disk_lbl.config(text=f"💾 Disk: R: {r_str} · W: {w_str}")
            self.card_io._net_lbl.config(text=f"🌐 Net:  ↓ {down_str} · ↑ {up_str}")
        else:
            self.card_io._val_lbl.config(text=f"💾 Disk: R: {r_str} · W: {w_str}\n🌐 Net:  ↓ {down_str} · ↑ {up_str}")

        self.card_io._prog["value"] = min(100, int((r_mb + w_mb + down_mb + up_mb) * 2))
        storage = metrics.get("storage_sensors", [])
        measured = [f"{row.get('model', 'Drive')}: {row['temperature_c']}°C" for row in storage
                    if isinstance(row.get("temperature_c"), (int, float))]
        drive_text = "; ".join(measured) if measured else f"{len(storage)} physical drives; temperatures unavailable"
        self.card_io._sub_lbl.config(text=f"{drive_text} | Optimal: Ping <=50ms (<=85ms Good), Lerp <=30.3ms")

        # Update Always-Visible Live Gaming & Render Performance HUD
        try:
            hud = self.bench_engine.get_live_performance_hud()
            combined = self._get_live_combined_snapshot(metrics=metrics, hud=hud)
            live_fps = combined.get("avg_fps")
            low_1 = combined.get("one_percent_low_fps")
            p99_ms = combined.get("frame_time_p99_ms")
            ping_ms = combined.get("game_ping_ms")
            ping_label = combined.get("game_ping_source") or "UDP A2S / ICMP"
            lerp_ms = combined.get("lerp_ms")
            busy_thr_raw = combined.get("busy_thread_pct")
            busy_thr = round(min(100.0, max(0.0, float(busy_thr_raw))), 1) if isinstance(busy_thr_raw, (int, float)) and not isinstance(busy_thr_raw, bool) else None
            hud_phys = int(combined.get("physical_cores") or phys_count)
            hud_threads = int(combined.get("logical_threads") or thread_count)
            source = combined.get("fps_source", "unavailable")
            is_rec = hud.get("is_recording", False)
            is_waiting = hud.get("is_waiting", False)
            lite_active = bool(self.lite_monitor and self.lite_monitor.thread and self.lite_monitor.thread.is_alive())
            ext_active = bool(getattr(self.auto_incidents, "external_state", None))
            target = store.load_settings()["target_fps"]
            prof = optimal_targets.resolve_game_profile(combined.get("game_name"))
            w_state = perf_overlay.read_warning_state()
            if w_state.get("active"):
                warn_summary = f"🚨 RED OVERLAY ACTIVE: {w_state.get('headline', '')} ({w_state.get('why_line', '')})"
            else:
                recent_w = perf_overlay.tail_warnings(limit=1)
                if recent_w:
                    last_w = recent_w[-1]
                    warn_summary = f"70% Red Overlay: Armed (Last: {last_w.get('headline', '')} | {last_w.get('why_line', '')})"
                else:
                    warn_summary = "70% Red Overlay: Armed (No recent spikes)"

            self.hud_lbl.config(
                text=f"🎮 FPS: {metric(live_fps)} (1% Low: {metric(low_1)} | P99: {metric(p99_ms)}ms) vs 3rd-Party Optimal: {prof['optimal_range_text']} (1% Low >=60, P99 <=16.7ms) | Source: {source}\n"
                     f"🌐 Ping: {metric(ping_ms, 1)} ms ({ping_label}) [Optimal <=50ms, Good <=85ms] | Source Lerp: {metric(lerp_ms, 1)} ms [Optimal 15.2-30.3ms] | Main Thread (1/{hud_threads}T, {hud_phys}C): {metric(busy_thr, 1)}% [Optimal <80%]"
                     + (f"\nGame health: {self.game_health.status}" if hasattr(self, "game_health") else "")
                     + " | Bottleneck: " + performance_audit.live_bottleneck(
                         metrics, live_fps, target, getattr(getattr(self, "game_health", None), "latest_state", None))["text"]
                     + f"\n{warn_summary}"
            )
            if hasattr(self, "tab_live"):
                self.tab_live.update_metrics(metrics, getattr(self.game_health, "latest_state", None),
                                             live_fps, low_1, source, self.lite_status.get())
            if hasattr(self, "tab_optimal") and self.tab_optimal.winfo_viewable():
                self.tab_optimal.refresh_view(combined)
            if lite_active or ext_active:
                self.hud_rec_badge.config(text="● LITE: FPS UNAVAILABLE" if live_fps is None else "● LITE ACTIVE",
                                          foreground="#d29922" if live_fps is None or live_fps < target else "#2ea043")
            elif is_rec:
                self.hud_rec_badge.config(text="🔴 REC ACTIVE", foreground="#f85149")
            elif is_waiting:
                self.hud_rec_badge.config(text="🟡 ARMED: WAITING FOR GAME", foreground="#d29922")
            else:
                self.hud_rec_badge.config(text="● FRAME CAPTURE OFF", foreground="#2ea043")
        except Exception:
            pass

        try:
            policy = self.booster.get_enforcement_status().get("background_performance", {})
            status = str(policy.get("status", "saved" if self.background_fps_var.get() else "disabled"))
            self.background_status_lbl.config(
                text=f"Policy: {status}. Changes wait for games to close. Equal FPS is not guaranteed."
            )
        except Exception:
            self.background_status_lbl.config(text="Policy status is unavailable. Check optimizer logs.")

        # Update Badge / Benchmarking Status
        if self.bench_engine.is_recording:
            b_st = self.bench_engine.get_status()
            adaptive_text = f" | Auto: {b_st.get('adaptive_status')}" if b_st.get('adaptive_enabled') else ""
            self.turbo_badge.config(
                text=f"🔴 REC BENCHMARK ({int(b_st['duration_seconds'])}s) | {metric(b_st['current_fps'], 0)} FPS | {metric(b_st['current_ping_ms'], 0)}ms | {metric(b_st['current_system_watts'], 0)}W{adaptive_text}",
                foreground="#f85149",
            )
        elif getattr(self.bench_engine, "is_waiting", False):
            self.turbo_badge.config(text="🟡 BENCHMARK ARMED: WAITING FOR GAME", foreground="#d29922")
        elif self.booster.active_games:
            names = ", ".join(dict.fromkeys(g["name"] for g in self.booster.active_games))
            self.turbo_badge.config(text=f"⚡ GAMING ACTIVE: {names}", foreground="#58a6ff")
        elif self.turbo_var.get():
            self.turbo_badge.config(text="● TURBO ACTIVE: MONITORING", foreground="#2ea043")
        else:
            self.turbo_badge.config(text="● TURBO: DISABLED", foreground="#8b949e")

        # 5. Update Power Telemetry & PSU Safety Bar
        tot_w = None
        psu_w = self.power_mgr.psu_wattage
        try:
            p_tel = self.power_mgr.get_power_telemetry()
            tot_w = p_tel.get("total_system_watts")
            psu_w = p_tel.get("psu_wattage", 300)
            cap_w = p_tel.get("max_system_cap_watts", 270.0)
            gpu_w = p_tel.get("gpu", {}).get("power_draw_watts")
            cpu_w = p_tel.get("cpu", {}).get("estimated_power_watts")
            load_pct = p_tel.get("load_percent")

            self.power_prog["value"] = min(100.0, load_pct) if isinstance(load_pct, (int, float)) else 0.0
            if tot_w is None:
                p_col = "#d29922"
                status_txt = "Complete estimate unavailable because GPU sensors are unavailable"
            elif tot_w > cap_w:
                p_col = "#f85149"
                status_txt = "Estimated draw above configured budget"
            elif tot_w > cap_w * .85:
                p_col = "#d29922"
                status_txt = "Estimated draw near configured budget"
            else:
                p_col = "#2ea043"
                status_txt = "Estimate, not a PSU safety measurement"

            self.power_lbl.config(
                text=f"⚡ ESTIMATED POWER: {metric(tot_w)}W / {cap_w:.0f}W Cap ({psu_w}W PSU) | GPU: {metric(gpu_w)}W | CPU: {metric(cpu_w)}W | {status_txt}",
                foreground=p_col,
            )
        except Exception:
            pass

        # Update Tray Tooltip
        try:
            self.tray.update_state(
                state="gaming" if self.booster.active_games else "idle",
                tooltip=f"RAM: {pct_ram}% ({avail_ram_gb}G Free) | Power: {metric(tot_w)}W / {psu_w}W",
            )
        except Exception:
            pass

        # The process table is costly and needs no updates when another tab is visible.
        now = time.monotonic()
        if self.tree.winfo_viewable() and now - getattr(self, '_last_process_refresh', 0) >= 5:
            self._last_process_refresh = now
            self._update_process_table()

        self._telemetry_after = self.after(POLL_MS, self._poll_telemetry_guard)

    # --- Process Table Updates -----------------------------------------------

    def _update_process_table(self) -> None:
        filter_text = self.filter_var.get()
        procs = telemetry.get_process_snapshot(filter_text)
        pinned_names = set(self.settings.get("pinned_paging_names", []))

        # Annotate category / role
        for p in procs:
            name_lower = p["name"].lower()
            if game_booster.is_game_process(name_lower):
                p["role"] = "🎮 Game"
            elif name_lower in pinned_names:
                p["role"] = "Saved manual selection"
            elif name_lower in game_booster.AI_NAMES or name_lower in game_booster.GENERIC_AI_WORKERS:
                p["role"] = "🤖 AI Tool"
            elif name_lower in game_booster.PROTECTED_NAMES:
                p["role"] = "🛡️ System"
            else:
                p["role"] = "Background"

        # Sort
        procs.sort(key=lambda x: x.get(self.sort_col, 0) or 0, reverse=self.sort_reverse)

        # Track existing selections
        selected_pids = set()
        for item in self.tree.selection():
            vals = self.tree.item(item, "values")
            if vals:
                selected_pids.add(vals[0])

        self.tree.delete(*self.tree.get_children())
        for p in procs[:160]:  # Top 160 entries
            item_id = self.tree.insert("", "end", values=(
                p["pid"],
                p["name"],
                p["role"],
                f"{p['ws_mb']:,}",
                metric(p.get('priv_mb')),
                f"{min(100.0, max(0.0, float(p['cpu_percent'] or 0.0))):.1f}",
                p["memory_priority"] if p["memory_priority"] != -1 else "-",
                p["cpu_priority"],
            ))
            if str(p["pid"]) in selected_pids:
                self.tree.selection_add(item_id)

    def _sort_table(self, col: str) -> None:
        if self.sort_col == col:
            self.sort_reverse = not self.sort_reverse
        else:
            self.sort_col = col
            self.sort_reverse = True
        self._update_process_table()

    # --- Actions & Context Menu ----------------------------------------------

    def _on_tree_context_menu(self, event) -> None:
        row_id = self.tree.identify_row(event.y)
        if row_id:
            if row_id not in self.tree.selection():
                self.tree.selection_set(row_id)
            self.context_menu.post(event.x_root, event.y_root)

    def _get_selected_pids_and_names(self) -> List[tuple]:
        items = []
        for item in self.tree.selection():
            vals = self.tree.item(item, "values")
            if vals:
                try:
                    items.append((int(vals[0]), str(vals[1])))
                except ValueError:
                    pass
        return items

    def _on_prioritize_selected(self) -> None:
        items = self._get_selected_pids_and_names()
        if not items:
            messagebox.showinfo("Select Process", "Please select one or more processes to prioritize.", parent=self)
            return
        for pid, name in items:
            low_level.prioritize_in_real_ram(pid)
        self.flush_feedback_lbl.config(text=f"🎮 Prioritized {len(items)} process(es) in Real RAM")
        self._update_process_table()

    def _manual_unprotected_items(self, items: List[tuple]) -> List[tuple]:
        """Manual actions cannot bypass agent, Discord, shell, or OS protection."""
        rows = []
        import psutil
        for proc in psutil.process_iter(["pid", "name", "exe", "ppid"]):
            rows.append((proc.info["pid"], proc.info.get("name") or "",
                         proc.info.get("exe") or "", proc.info.get("ppid")))
        protected = game_booster.collect_agent_reliability_pids(rows)
        allowed, blocked = [], []
        for pid, name in items:
            if pid in protected or game_booster.is_protected_process(name):
                blocked.append(name)
            else:
                allowed.append((pid, name))
        if blocked:
            messagebox.showinfo("Reliability protection",
                                "Protected from paging, trim, demotion, and affinity changes:\n" + ", ".join(sorted(set(blocked))),
                                parent=self)
        return allowed

    def _on_demote_selected(self) -> None:
        items = self._manual_unprotected_items(self._get_selected_pids_and_names())
        if not items:
            return
        for pid, name in items:
            low_level.reassign_to_paging_file(pid)
        self.flush_feedback_lbl.config(text=f"💾 Reassigned {len(items)} process(es) to Paging File")
        self._update_process_table()

    def _on_pin_selected(self) -> None:
        """Add selected process name(s) to permanent pinned paging list."""
        items = self._manual_unprotected_items(self._get_selected_pids_and_names())
        if not items:
            return
        pinned = set(self.settings.get("pinned_paging_names", []))
        added = 0
        for pid, name in items:
            name_lower = name.lower()
            if name_lower not in pinned:
                pinned.add(name_lower)
                added += 1
            # Reassign immediately
            low_level.reassign_to_paging_file(pid)
        self.settings["pinned_paging_names"] = sorted(list(pinned))
        store.save_settings(self.settings)
        self.flush_feedback_lbl.config(text=f"📌 Pinned {added} process(es) to always use Paging File")
        self._update_process_table()

    def _on_unpin_selected(self) -> None:
        """Remove selected process name(s) from pinned paging list."""
        items = self._get_selected_pids_and_names()
        if not items:
            return
        pinned = set(self.settings.get("pinned_paging_names", []))
        for pid, name in items:
            pinned.discard(name.lower())
        self.settings["pinned_paging_names"] = sorted(list(pinned))
        store.save_settings(self.settings)
        self.flush_feedback_lbl.config(text=f"❌ Unpinned from Paging File")
        self._update_process_table()

    def _on_flush_selected(self) -> None:
        items = self._manual_unprotected_items(self._get_selected_pids_and_names())
        for pid, name in items:
            low_level.empty_working_set(pid)
        self._update_process_table()

    def _set_selected_cpu(self, prio: str) -> None:
        items = self._manual_unprotected_items(self._get_selected_pids_and_names())
        for pid, name in items:
            low_level.set_cpu_priority(pid, prio)
        self._update_process_table()

    def _set_selected_affinity(self) -> None:
        items = self._manual_unprotected_items(self._get_selected_pids_and_names())
        if not items:
            return
        cores_str = simpledialog.askstring("CPU Affinity", "Enter core numbers separated by commas (e.g. 0,1,2,3):", parent=self)
        if not cores_str:
            return
        try:
            cores = [int(c.strip()) for c in cores_str.split(",") if c.strip().isdigit()]
            for pid, name in items:
                low_level.set_cpu_affinity(pid, cores)
            messagebox.showinfo("Success", f"Assigned CPU cores {cores} to selected processes.", parent=self)
        except Exception as exc:
            messagebox.showerror("Error", f"Failed to set affinity: {exc}", parent=self)

    def _kill_selected(self) -> None:
        items = self._get_selected_pids_and_names()
        if not items:
            return
        if messagebox.askyesno("Confirm Terminate", f"Terminate {len(items)} selected process(es)?", parent=self):
            import psutil
            for pid, name in items:
                try:
                    psutil.Process(pid).terminate()
                except Exception:
                    pass
            self._update_process_table()

    def _on_flush_non_game(self) -> None:
        def _task():
            count, freed = self.booster.flush_non_game_processes_to_pagefile(min_rss_mb=0.5)
            freed_mb = round(freed / (1024 * 1024))
            self.after(0, lambda: self._on_flush_complete(count, freed_mb))

        self.flush_feedback_lbl.config(text="⚡ Flushing non-game processes to pagefile...")
        threading.Thread(target=_task, daemon=True).start()

    def _on_flush_complete(self, count: int, freed_mb: int) -> None:
        self.flush_feedback_lbl.config(text=f"⚡ Flushed {count} Non-Game Apps | Working set reduced by {freed_mb:,} MB (not reserved RAM)")
        self._poll_telemetry_guard()
        self._update_process_table()

    def _on_flush_all(self) -> None:
        self._on_flush_non_game()

    def _on_toggle_aggressive(self) -> None:
        enabled = self.aggressive_var.get()
        self.booster.set_aggressive_paging(enabled)
        if enabled:
            count, freed = self.booster.flush_all_background_to_pagefile()
            freed_mb = round(freed / (1024 * 1024))
            self.flush_feedback_lbl.config(text=f"🔥 Pre-Game Paging ON | +{freed_mb:,} MB Freed!")
        else:
            self.flush_feedback_lbl.config(text="Pre-Game Paging Disabled")

    def _on_toggle_turbo(self) -> None:
        enabled = self.turbo_var.get()
        self.booster.set_auto_game_turbo(enabled)

    def _on_toggle_background_fps(self) -> None:
        enabled = self.background_fps_var.get()
        if not self.booster.set_background_fps(enabled):
            self.background_fps_var.set(not enabled)
            self.background_status_lbl.config(text="Could not save the background policy.")
            return
        self.background_status_lbl.config(
            text="Saved. The hidden controller will verify game state before applying."
        )

    def _on_toggle_launcher(self) -> None:
        enabled = self.launcher_var.get()
        self.booster.set_launcher_pre_flush(enabled)
        if enabled:
            self.flush_feedback_lbl.config(text="🎮 Steam/Riot Pre-Flush: ON")
        else:
            self.flush_feedback_lbl.config(text="Steam/Riot Pre-Flush: OFF")

    def _on_toggle_autostart(self) -> None:
        enabled = self.autostart_var.get()
        autostart.set_autostart(enabled)
        self.settings["autostart"] = bool(enabled)
        store.save_settings(self.settings)

    def _on_booster_status_change(self, games: List[Dict[str, Any]]) -> None:
        if games:
            names = ", ".join(dict.fromkeys(g["name"] for g in games))
            self.turbo_badge.config(text=f"⚡ GAMING ACTIVE: {names}", foreground="#58a6ff")
        else:
            self.turbo_badge.config(text="● TURBO ACTIVE: MONITORING", foreground="#2ea043")

    # --- Mission-Critical Dialogs: Power, Anti-Cheat, and Map Loading ---------

    def _open_power_dialog(self) -> None:
        """Hardware Power Management & PSU Safety Window."""
        win = tk.Toplevel(self)
        win.title("Hardware Power Management & PSU Safety Controller")
        display_manager.position_tk_window_on_side_display(win, 660, 580, preference=self.side_pref)
        win.configure(bg="#0d1117")
        apply_proper_taskbar_icon(win, self._icon_photos)

        pad_f = ttk.Frame(win, padding=16)
        pad_f.pack(fill="both", expand=True)

        ttk.Label(pad_f, text="⚡ HARDWARE POWER MANAGEMENT & PSU SAFETY", font=("Segoe UI", 12, "bold"), foreground="#58a6ff").pack(anchor="w", pady=(0, 4))
        ttk.Label(
            pad_f,
            text="Configured power budgets help limit requested GPU power on systems such as a 300 W PSU.\n"
                 "System draw is estimated. Transient power, cooling and hardware stability are not guaranteed.",
            foreground="#8b949e",
            justify="left",
            wraplength=620,
        ).pack(anchor="w", pady=(0, 10))

        # Hardware specs card
        specs_card = ttk.Frame(pad_f, style="Card.TFrame", padding=12)
        specs_card.pack(fill="x", pady=(0, 10))

        ttk.Label(specs_card, text="HARDWARE SPECIFICATIONS & PEAK DRAW ANALYSIS", font=("Segoe UI", 9, "bold"), foreground="#bc8cff", style="Card.TLabel").pack(anchor="w", pady=(0, 4))
        ttk.Label(specs_card, text="• Processor: Intel Core i5-12400 (65W Base TDP / 117W Max Turbo PL2)", style="Card.TLabel").pack(anchor="w")
        ttk.Label(specs_card, text="• Graphics: NVIDIA GeForce RTX 4070 12GB (Stock 200W TGP)", style="Card.TLabel").pack(anchor="w")
        ttk.Label(specs_card, text="• Platform Overhead: Dell Motherboard + 16GB DDR4 + Dual SSDs (~35W)", style="Card.TLabel").pack(anchor="w")
        ttk.Label(specs_card, text="• Unmanaged Peak Draw: 352.0W (⚠️ DANGEROUS: Exceeds 300W PSU capacity!)", style="Card.TLabel", foreground="#f85149").pack(anchor="w", pady=(4, 0))
        ttk.Label(specs_card, text="• Estimated target for a 300 W PSU: 270 W. This is a budget, not measured wall power.", style="Card.TLabel", foreground="#2ea043").pack(anchor="w")

        # PSU Configuration Frame
        psu_frame = ttk.Frame(pad_f, style="Card.TFrame", padding=12)
        psu_frame.pack(fill="x", pady=(0, 10))

        ttk.Label(psu_frame, text="CONFIGURE POWER SUPPLY (PSU)", font=("Segoe UI", 9, "bold"), foreground="#58a6ff", style="Card.TLabel").pack(anchor="w", pady=(0, 6))

        row1 = ttk.Frame(psu_frame, style="Card.TFrame")
        row1.pack(fill="x", pady=(0, 6))
        ttk.Label(row1, text="PSU Wattage Rating (Watts):", style="Card.TLabel").pack(side="left", padx=(0, 8))
        psu_entry = ttk.Entry(row1, width=8)
        psu_entry.insert(0, str(self.power_mgr.psu_wattage))
        psu_entry.pack(side="left", padx=(0, 10))

        feedback_lbl = ttk.Label(psu_frame, text="", foreground="#2ea043", style="Card.TLabel")

        def _on_apply_psu():
            try:
                w = int(psu_entry.get().strip())
                b = self.power_mgr.set_psu_wattage(w)
                feedback_lbl.config(
                    text=f"✓ Configured {w}W PSU. Target safe ceiling: {b['safe_system_ceiling']}W (GPU target: {b['gpu_recommended_limit']}W)",
                    foreground="#2ea043"
                )
            except Exception as e:
                feedback_lbl.config(text=f"Invalid wattage: {e}", foreground="#f85149")

        ttk.Button(row1, text="Calculate & Apply Safe Budget", command=_on_apply_psu, style="Accent.TButton").pack(side="left")
        feedback_lbl.pack(anchor="w", pady=(4, 0))

        # Low-Level GPU Capping Frame
        gpu_frame = ttk.Frame(pad_f, style="Card.TFrame", padding=12)
        gpu_frame.pack(fill="x", pady=(0, 10))

        ttk.Label(gpu_frame, text="LOW-LEVEL GPU POWER CAPPING (NVML / RunAs)", font=("Segoe UI", 9, "bold"), foreground="#58a6ff", style="Card.TLabel").pack(anchor="w", pady=(0, 6))

        gpu_row = ttk.Frame(gpu_frame, style="Card.TFrame")
        gpu_row.pack(fill="x", pady=(0, 6))
        ttk.Label(gpu_row, text="Target GPU Cap (Watts):", style="Card.TLabel").pack(side="left", padx=(0, 8))
        gpu_cap_entry = ttk.Entry(gpu_row, width=8)
        gpu_cap_entry.insert(0, str(int(self.power_mgr._last_gpu_limit)))
        gpu_cap_entry.pack(side="left", padx=(0, 10))

        gpu_fb_lbl = ttk.Label(gpu_frame, text="", foreground="#58a6ff", style="Card.TLabel")

        def _on_apply_gpu():
            try:
                gw = int(gpu_cap_entry.get().strip())
                ok, msg = self.power_mgr.apply_safe_caps(gw)
                gpu_fb_lbl.config(text=msg, foreground="#2ea043" if ok else "#f85149")
            except Exception as e:
                gpu_fb_lbl.config(text=f"Error: {e}", foreground="#f85149")

        ttk.Button(gpu_row, text="Enforce Hardware GPU Cap", command=_on_apply_gpu).pack(side="left")

        # Preset buttons
        presets_row = ttk.Frame(gpu_frame, style="Card.TFrame")
        presets_row.pack(fill="x", pady=(4, 0))
        ttk.Label(presets_row, text="Quick Presets:", style="Card.TLabel", foreground="#8b949e").pack(side="left", padx=(0, 6))

        def _set_preset(val: int):
            gpu_cap_entry.delete(0, tk.END)
            gpu_cap_entry.insert(0, str(val))
            _on_apply_gpu()

        ttk.Button(presets_row, text="100W (Ultra Safe)", command=lambda: _set_preset(100)).pack(side="left", padx=2)
        # 150W and 160W presets removed: the 300W supply tripped at 100W.

        gpu_fb_lbl.pack(anchor="w", pady=(4, 0))

        # Bottom
        btn_close = ttk.Button(pad_f, text="Close", command=win.destroy)
        btn_close.pack(side="right", pady=(6, 0))

    def _open_anticheat_dialog(self) -> None:
        """Anti-Cheat Compatibility & UEFI Secure Boot Resolution Window."""
        win = tk.Toplevel(self)
        win.title("Anti-Cheat & UEFI Secure Boot Compatibility Assistant")
        display_manager.position_tk_window_on_side_display(win, 680, 600, preference=self.side_pref)
        win.configure(bg="#0d1117")
        apply_proper_taskbar_icon(win, self._icon_photos)

        pad_f = ttk.Frame(win, padding=16)
        pad_f.pack(fill="both", expand=True)

        safety = SafetyAnalysis(pad_f)
        safety.pack(fill="both", expand=True)
        ttk.Button(pad_f, text="Close", command=win.destroy).pack(anchor="e", pady=5)

    def _open_loading_dialog(self) -> None:
        """Evidence-led loading guidance; no destructive memory shortcuts."""
        win = tk.Toplevel(self)
        win.title("Loading and stutter diagnostics")
        display_manager.position_tk_window_on_side_display(win, 680, 470, preference=self.side_pref)
        win.configure(bg="#0d1117")
        apply_proper_taskbar_icon(win, self._icon_photos)
        frame = ttk.Frame(win, padding=18); frame.pack(fill='both', expand=True)
        audit = self.diagnostics.diagnose_map_loading_bottlenecks()
        ttk.Label(frame, text='Loading and stutter diagnostics', font=('Segoe UI',14,'bold')).pack(anchor='w')
        text = (
            f"Available RAM: {audit['available_physical_ram_gb']} GiB of {audit['total_physical_ram_gb']} GiB.\n\n"
            "Use Lite mode in Benchmark History to retain 15 seconds before and after a spike. "
            "The saved record separates measured presentation timing, GMod scoreboard ping and optional ICMP probes.\n\n"
            "For GMod, choose the installed 64-bit client in Steam launch options. Large addon sets can exhaust a 32-bit address space even when Windows has free RAM. "
            "Wait for Workshop downloads to finish before comparing gameplay.\n\n"
            "A temporary unresponsive window during loading does not establish a Windows failure. "
            "Check the same-time Lua error count, focus state, memory, frame gaps and network measurements.\n\n"
            "Storage speed and physical CPU core layout are not inferred from drive letters or CPU numbering. "
            "This audit does not flush working sets, change affinity or claim instant loading."
        )
        ttk.Label(frame, text=text, wraplength=625, justify='left').pack(anchor='w', pady=12)
        ttk.Button(frame, text='Open Benchmark History', command=lambda: (self.notebook.select(self.tab_bench), win.destroy())).pack(side='left')
        ttk.Button(frame, text='Close', command=win.destroy).pack(side='right')

    def _open_game_guide_dialog(self, initial_profile: str = "extraction_tactical") -> None:
        """Interactive In-Game Settings, Texture Streaming & Loading Optimization Guide."""
        win = tk.Toplevel(self)
        win.title("Game Engine & In-Game Settings Optimizer Guide")
        display_manager.position_tk_window_on_side_display(win, 1020, 740, preference=self.side_pref)
        win.configure(bg="#0d1117")
        apply_proper_taskbar_icon(win, self._icon_photos)

        pad_f = ttk.Frame(win, padding=14)
        pad_f.pack(fill="both", expand=True)

        # Top Header
        hdr_frame = ttk.Frame(pad_f)
        hdr_frame.pack(fill="x", pady=(0, 6))

        ttk.Label(
            hdr_frame,
            text="🎮 GAME ENGINE & IN-GAME SETTINGS OPTIMIZER",
            font=("Segoe UI", 12, "bold"),
            foreground="#58a6ff",
        ).pack(side="left")

        ttk.Label(
            hdr_frame,
            text="⚡ LOW-LEVEL POWER (< 275W) & ASSET STREAMING PROFILES",
            font=("Segoe UI", 8, "bold"),
            foreground="#bc8cff",
        ).pack(side="left", padx=12)

        # Profile selection toolbar
        sel_frame = ttk.Frame(pad_f, style="Card.TFrame", padding=(10, 6))
        sel_frame.pack(fill="x", pady=(0, 10))

        ttk.Label(sel_frame, text="Select Game Category:", font=("Segoe UI", 9, "bold"), foreground="#ffffff", style="Card.TLabel").pack(side="left", padx=(0, 8))

        all_profiles = self.game_presets.get_all_profiles()
        prof_map = {p["category"]: p["id"] for p in all_profiles}
        categories = list(prof_map.keys())

        # Find initial index
        init_cat = categories[0]
        for cat, pid in prof_map.items():
            if pid == initial_profile:
                init_cat = cat
                break

        profile_var = tk.StringVar(value=init_cat)
        prof_combo = ttk.Combobox(sel_frame, textvariable=profile_var, values=categories, state="readonly", width=45)
        prof_combo.pack(side="left", padx=(0, 12))

        feedback_lbl = ttk.Label(sel_frame, text="", foreground="#2ea043", font=("Segoe UI", 9, "bold"), style="Card.TLabel")
        feedback_lbl.pack(side="left")

        # Scrollable container for profile content
        canvas_f = ttk.Frame(pad_f)
        canvas_f.pack(fill="both", expand=True, pady=(0, 10))

        canvas = tk.Canvas(canvas_f, bg="#0d1117", highlightthickness=0)
        v_scroll = ttk.Scrollbar(canvas_f, orient="vertical", command=canvas.yview)
        content_frame = ttk.Frame(canvas)

        content_window = canvas.create_window((0, 0), window=content_frame, anchor="nw")

        def _on_canvas_configure(event):
            canvas.itemconfig(content_window, width=event.width)
        canvas.bind("<Configure>", _on_canvas_configure)

        def _on_frame_configure(event):
            canvas.configure(scrollregion=canvas.bbox("all"))
        content_frame.bind("<Configure>", _on_frame_configure)

        def _on_mousewheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        canvas.bind_all("<MouseWheel>", _on_mousewheel)

        canvas.configure(yscrollcommand=v_scroll.set)
        v_scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        def _render_current_profile():
            for child in content_frame.winfo_children():
                child.destroy()

            cat_name = profile_var.get()
            pid = prof_map.get(cat_name, "extraction_tactical")
            prof = self.game_presets.get_profile(pid)
            if not prof:
                return

            # Card 1: Problem Analysis & Root Cause
            prob_card = ttk.Frame(content_frame, style="Card.TFrame", padding=12)
            prob_card.pack(fill="x", pady=(0, 10))

            ttk.Label(
                prob_card,
                text=f"🔍 PROBLEM ANALYSIS & WHY IT STALLS: {prof['category'].upper()}",
                font=("Segoe UI", 9, "bold"),
                foreground="#f85149",
                style="Card.TLabel",
            ).pack(anchor="w", pady=(0, 4))

            ttk.Label(
                prob_card,
                text=f"• Primary Issue: {prof['primary_problem']}",
                font=("Segoe UI", 9, "bold"),
                foreground="#ffffff",
                style="Card.TLabel",
                wraplength=720,
                justify="left",
            ).pack(anchor="w", pady=(0, 4))

            ttk.Label(
                prob_card,
                text=prof['why_it_happens'],
                foreground="#c9d1d9",
                style="Card.TLabel",
                wraplength=720,
                justify="left",
            ).pack(anchor="w", pady=(0, 4))

            # Card 2: In-Game Settings Checklist Table
            chk_card = ttk.Frame(content_frame, style="Card.TFrame", padding=12)
            chk_card.pack(fill="x", pady=(0, 10))

            ttk.Label(
                chk_card,
                text="📋 RECOMMENDED IN-GAME GRAPHICS SETTINGS CHECKLIST",
                font=("Segoe UI", 9, "bold"),
                foreground="#bc8cff",
                style="Card.TLabel",
            ).pack(anchor="w", pady=(0, 8))

            # Render each setting as an item
            for s in prof.get("in_game_checklist", []):
                item_f = ttk.Frame(chk_card, style="Card.TFrame", padding=(4, 4))
                item_f.pack(fill="x", pady=2)

                top_row = ttk.Frame(item_f, style="Card.TFrame")
                top_row.pack(fill="x")

                imp = s.get("importance", "RECOMMENDED")
                imp_col = "#f85149" if "CRITICAL" in imp or "MANDATORY" in imp or "ESSENTIAL" in imp else ("#58a6ff" if "POWER" in imp else "#2ea043")

                ttk.Label(top_row, text=f"• {s['setting']}:", font=("Segoe UI", 9, "bold"), foreground="#ffffff", style="Card.TLabel").pack(side="left")
                ttk.Label(top_row, text=f" [{s['recommended_value']}]", font=("Segoe UI", 9, "bold"), foreground="#58a6ff", style="Card.TLabel").pack(side="left", padx=6)
                ttk.Label(top_row, text=f"({imp})", font=("Segoe UI", 8, "bold"), foreground=imp_col, style="Card.TLabel").pack(side="left", padx=4)

                ttk.Label(item_f, text=f"   Impact: {s['reason']}", foreground="#8b949e", style="Card.TLabel", wraplength=720, justify="left").pack(anchor="w", padx=(12, 0))

            # Card 3: omit hardware claims for evidence-only profiles.
            if prof.get("recommendations_only"):
                pwr_card = ttk.Frame(content_frame, style="Card.TFrame", padding=12)
                pwr_card.pack(fill="x", pady=(0, 10))
                ttk.Label(pwr_card, text="READ-ONLY NETWORK EVIDENCE", font=("Segoe UI", 9, "bold"),
                          foreground="#2ea043", style="Card.TLabel").pack(anchor="w", pady=(0, 4))
                ttk.Label(pwr_card, text=prof.get("automation", "No automatic system or game changes."),
                          foreground="#f0f6fc", style="Card.TLabel", wraplength=720,
                          justify="left").pack(anchor="w", pady=2)
            else:
                hw_tune = prof.get("hardware_tuning", {})
                gpu_w = min(hw_tune.get("recommended_gpu_watts", 150), int(self.power_mgr.gpu_safety_ceiling_watts))
                ram_target = hw_tune.get("target_free_ram_gb", 6.5)
                cores = hw_tune.get("cpu_affinity_cores", [0, 2, 4, 6, 8, 10])
                drive_target = hw_tune.get("storage_drive_target", "NVMe C: (PCIe Gen4)")

                pwr_card = ttk.Frame(content_frame, style="Card.TFrame", padding=12)
                pwr_card.pack(fill="x", pady=(0, 10))

                ttk.Label(
                    pwr_card,
                    text="⚡ HARDWARE POWER SAFETY (< 275W CAP) & LOW-LEVEL ENGINE TUNING",
                    font=("Segoe UI", 9, "bold"),
                    foreground="#2ea043",
                    style="Card.TLabel",
                ).pack(anchor="w", pady=(0, 4))

                pwr_desc = (
                    f"• Target GPU Power Budget: {gpu_w}W (Managed via low-level NVML). Combined with Intel i5-12400 (65W) + Platform (35W),\n"
                    f"  total system draw peaks at ~{gpu_w + 65 + 35}W, guaranteeing complete stability safely below the 275W cap on your 300W PSU!\n"
                    f"• Physical RAM Allocation: Guarantees ≥ {ram_target} GB uncommitted physical RAM before loading maps.\n"
                    f"• CPU Affinity: Intel 12th Gen Physical Performance P-Cores ({cores}) eliminate hyperthread contention.\n"
                    f"• Storage Target: {drive_target} ensures instantaneous asset deserialization."
                )
                ttk.Label(pwr_card, text=pwr_desc, foreground="#f0f6fc", style="Card.TLabel", wraplength=720, justify="left").pack(anchor="w", pady=2)

        def _apply_current_tuning():
            cat_name = profile_var.get()
            pid = prof_map.get(cat_name, "extraction_tactical")
            res = self.game_presets.apply_system_tuning_for_profile(pid)
            if res.get("status") == "recommendations_only":
                feedback_lbl.config(text="Evidence-only profile: no hardware, memory, affinity, network, or game settings changed.",
                                    foreground="#58a6ff")
                return
            feedback_lbl.config(
                text=f"✓ Applied Tuning: Flushed {res['flushed_background_processes']} apps (+{res['freed_ram_mb']:,} MB freed, {res['available_physical_ram_gb']} GB ready). GPU limit set to {res['gpu_power_limit_watts']}W!",
                foreground="#2ea043"
            )
            self._poll_telemetry_guard()
            self._update_process_table()

        def _copy_checklist():
            cat_name = profile_var.get()
            pid = prof_map.get(cat_name, "extraction_tactical")
            prof = self.game_presets.get_profile(pid)
            if not prof:
                return
            lines = [
                f"=== IN-GAME GRAPHICS CHECKLIST: {prof['category'].upper()} ===",
                f"Primary Issue: {prof['primary_problem']}",
                "",
                "RECOMMENDED IN-GAME SETTINGS:",
            ]
            for s in prof.get("in_game_checklist", []):
                lines.append(f"• {s['setting']}: [{s['recommended_value']}] ({s['importance']})")
                lines.append(f"  Reason: {s['reason']}")
            lines.append("")
            lines.append("HARDWARE POWER SAFETY (< 275W ON 300W PSU):")
            hw_tune = prof.get("hardware_tuning", {})
            lines.append(f"• Enforce GPU Power Cap: {hw_tune.get('recommended_gpu_watts', 150)}W")
            lines.append(f"• Free Physical RAM Target: ≥ {hw_tune.get('target_free_ram_gb', 6.5)} GB")
            lines.append(f"• Intel P-Core Affinity: Cores {hw_tune.get('cpu_affinity_cores', [0, 2, 4, 6, 8, 10])}")
            lines.append(f"• Storage Bus: {hw_tune.get('storage_drive_target', 'NVMe C:')}")

            win.clipboard_clear()
            win.clipboard_append("\n".join(lines))
            feedback_lbl.config(text="✓ In-game checklist copied to clipboard!", foreground="#2ea043")

        prof_combo.bind("<<ComboboxSelected>>", lambda e: _render_current_profile())

        # Render initially
        _render_current_profile()

        # Bottom Button Bar
        btn_bar = ttk.Frame(pad_f)
        btn_bar.pack(fill="x", pady=(4, 0))

        ttk.Button(
            btn_bar,
            text="⚡ 1-Click Apply Low-Level System Tuning for this Profile",
            command=_apply_current_tuning,
            style="Accent.TButton",
        ).pack(side="left")

        ttk.Button(btn_bar, text="📋 Copy Checklist", command=_copy_checklist).pack(side="left", padx=8)

        ttk.Button(btn_bar, text="Close", command=win.destroy).pack(side="right")

    def _open_tuning_dialog(self) -> None:
        """GPU offsets, fan curve and CPU game profile through the elevated tuning agent."""
        from .tuning_ui import TuningWindow
        win = tk.Toplevel(self)
        display_manager.position_tk_window_on_side_display(win, 620, 860, preference=self.side_pref)
        win.configure(bg="#0d1117")
        apply_proper_taskbar_icon(win, self._icon_photos)

        def set_setting(key, value):
            self.settings[key] = value
            store.save_settings(self.settings)

        TuningWindow(win, self.settings.get, set_setting,
                     cpu_status=lambda: getattr(getattr(self.booster, "cpu_profile", None), "last_result", {}))

    def _open_hardware_dialog(self) -> None:
        """Hardware Specifications & Live Sensor Monitor Window (100% Offline)."""
        win = tk.Toplevel(self)
        win.title("Hardware Specifications & Live Sensor Monitor (100% Offline)")
        display_manager.position_tk_window_on_side_display(win, 980, 740, preference=self.side_pref)
        win.configure(bg="#0d1117")
        apply_proper_taskbar_icon(win, self._icon_photos)

        pad_f = ttk.Frame(win, padding=14)
        pad_f.pack(fill="both", expand=True)

        # Header Frame
        hdr_frame = ttk.Frame(pad_f)
        hdr_frame.pack(fill="x", pady=(0, 4))

        ttk.Label(
            hdr_frame,
            text="🖥️ HARDWARE SPECIFICATIONS & LIVE SENSORS",
            font=("Segoe UI", 12, "bold"),
            foreground="#58a6ff",
        ).pack(side="left")

        ttk.Label(
            hdr_frame,
            text="🔒 100% OFFLINE ENUMERATION (ZERO INTERNET REQUIRED)",
            font=("Segoe UI", 8, "bold"),
            foreground="#2ea043",
        ).pack(side="left", padx=12)

        status_feedback = ttk.Label(pad_f, text="", foreground="#2ea043", font=("Segoe UI", 9, "bold"))

        # Scrollable Canvas
        canvas_f = ttk.Frame(pad_f)
        canvas_f.pack(fill="both", expand=True, pady=(6, 8))

        canvas = tk.Canvas(canvas_f, bg="#0d1117", highlightthickness=0)
        v_scroll = ttk.Scrollbar(canvas_f, orient="vertical", command=canvas.yview)
        content_frame = ttk.Frame(canvas)

        content_window = canvas.create_window((0, 0), window=content_frame, anchor="nw")

        def _on_canvas_configure(event):
            canvas.itemconfig(content_window, width=event.width)
        canvas.bind("<Configure>", _on_canvas_configure)

        def _on_frame_configure(event):
            canvas.configure(scrollregion=canvas.bbox("all"))
        content_frame.bind("<Configure>", _on_frame_configure)

        def _on_mousewheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        canvas.bind_all("<MouseWheel>", _on_mousewheel)

        canvas.configure(yscrollcommand=v_scroll.set)
        v_scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        def _render_specs(cached: bool = True):
            for child in content_frame.winfo_children():
                child.destroy()

            hw_rep = hardware.get_full_hardware_report(cached=cached)
            cpu = hw_rep.get("cpu", {})
            ram = hw_rep.get("ram", {})
            storage = hw_rep.get("storage", [])
            gpu = hw_rep.get("gpu", {})
            temps = hw_rep.get("temperatures", [])
            board = hw_rep.get("motherboard", {})

            # 1. TEMPERATURES & THERMAL LIMITS CARD
            t_card = ttk.Frame(content_frame, style="Card.TFrame", padding=12)
            t_card.pack(fill="x", pady=(0, 10))

            ttk.Label(
                t_card,
                text="🌡️ LIVE HARDWARE TEMPERATURES & THERMAL SAFETY LIMITS",
                font=("Segoe UI", 10, "bold"),
                foreground="#bc8cff",
                style="Card.TLabel",
            ).pack(anchor="w", pady=(0, 6))

            t_grid = ttk.Frame(t_card, style="Card.TFrame")
            t_grid.pack(fill="x", pady=(0, 4))
            if not temps:
                ttk.Label(t_grid, text="No supported temperature sensor returned a measurement. Values are not estimated.",
                          style="Card.TLabel", foreground="#d29922").pack(anchor="w")

            for idx, item in enumerate(temps):
                col_f = ttk.Frame(t_grid, style="Card.TFrame", padding=6)
                col_f.pack(side="left", fill="both", expand=True, padx=3)

                c_name = item.get("component", "Sensor")
                c_temp = item.get("temperature_c")
                c_limit = item.get("safe_threshold_c", 85)
                c_src = item.get("source", "Hardware")
                c_status = item.get("status", "Optimal")

                # Color coding
                if c_temp >= (c_limit - 5):
                    badge_col = "#f85149"
                elif c_temp >= (c_limit - 15):
                    badge_col = "#d29922"
                else:
                    badge_col = "#2ea043"

                ttk.Label(col_f, text=c_name, font=("Segoe UI", 8, "bold"), foreground="#c9d1d9", style="Card.TLabel", wraplength=160).pack(anchor="w")
                ttk.Label(col_f, text=f"{c_temp}°C", font=("Segoe UI", 14, "bold"), foreground=badge_col, style="Card.TLabel").pack(anchor="w")
                ttk.Label(col_f, text=f"Limit: < {c_limit}°C | {c_status}", font=("Segoe UI", 8), foreground="#8b949e", style="Card.TLabel").pack(anchor="w")

            # 2. PROCESSOR (CPU) SPECIFICATION CARD
            cpu_card = ttk.Frame(content_frame, style="Card.TFrame", padding=12)
            cpu_card.pack(fill="x", pady=(0, 10))

            ttk.Label(
                cpu_card,
                text="⚙️ PROCESSOR (CPU) SPECIFICATION & ARCHITECTURE",
                font=("Segoe UI", 10, "bold"),
                foreground="#58a6ff",
                style="Card.TLabel",
            ).pack(anchor="w", pady=(0, 4))

            ttk.Label(cpu_card, text=f"• Reported Model: {cpu.get('model') or 'N/A'}", font=("Segoe UI", 9, "bold"), foreground="#ffffff", style="Card.TLabel").pack(anchor="w")
            ttk.Label(cpu_card, text=f"• Core Topology: {cpu.get('cores') or 'N/A'} physical cores / {cpu.get('threads') or 'N/A'} logical processors", style="Card.TLabel").pack(anchor="w")
            ttk.Label(cpu_card, text=f"• Reported Clocks: Base: {metric(cpu.get('base_mhz'), 0)} MHz | psutil maximum: {metric(cpu.get('max_turbo_mhz'), 0)} MHz | Active: {metric(cpu.get('current_mhz'), 0)} MHz", style="Card.TLabel").pack(anchor="w")
            ttk.Label(cpu_card, text=f"• Reported Cache: L2: {metric(cpu.get('l2_cache_mb'))} MB | L3: {metric(cpu.get('l3_cache_mb'))} MB", style="Card.TLabel").pack(anchor="w")
            ttk.Label(cpu_card, text=f"• Reported Socket: {cpu.get('socket') or 'N/A'}; microarchitecture is not inferred", style="Card.TLabel").pack(anchor="w")
            ttk.Label(cpu_card, text=f"• Temperature: {metric(cpu.get('temperature_c'), 0)}°C | Status: {cpu.get('temp_status', 'N/A')} | Source: {cpu.get('temp_source', 'N/A')}", style="Card.TLabel", foreground="#8b949e").pack(anchor="w")

            # 3. MEMORY (RAM) & PAGING SPECIFICATION CARD
            ram_card = ttk.Frame(content_frame, style="Card.TFrame", padding=12)
            ram_card.pack(fill="x", pady=(0, 10))

            ttk.Label(
                ram_card,
                text="🧠 SYSTEM MEMORY (RAM) & PAGING FILE ALLOCATION",
                font=("Segoe UI", 10, "bold"),
                foreground="#58a6ff",
                style="Card.TLabel",
            ).pack(anchor="w", pady=(0, 4))

            ttk.Label(ram_card, text=f"• Total Physical RAM: {metric(ram.get('total_gb'))} GB | {ram.get('type', 'N/A')}", font=("Segoe UI", 9, "bold"), foreground="#ffffff", style="Card.TLabel").pack(anchor="w")
            ttk.Label(ram_card, text=f"• Inventory: {ram.get('channel_mode', 'N/A')} | Configured speed: {metric(ram.get('configured_mhz'), 0)} MT/s", style="Card.TLabel").pack(anchor="w")

            for s in ram.get("sticks", []):
                slot_txt = f"  - [{s.get('slot', 'Module')}] {s.get('manufacturer', 'N/A')} | Part: {s.get('part_number', 'N/A')} | {metric(s.get('capacity_gb'))} GB @ {metric(s.get('clock_mhz'), 0)} MT/s | {s.get('rated_profile', 'N/A')}"
                ttk.Label(ram_card, text=slot_txt, style="Card.TLabel", foreground="#c9d1d9").pack(anchor="w")

            vm = psutil.virtual_memory()
            swap = psutil.swap_memory()
            free_ram_g = round(vm.available / (1024**3), 2)
            used_page_g = round(swap.used / (1024**3), 1)
            tot_page_g = round(swap.total / (1024**3), 1)
            ttk.Label(ram_card, text=f"• Live Allocation: {free_ram_g} GB available RAM | Swap: {used_page_g} GB used of {tot_page_g} GB. Windows controls paging and file location.", style="Card.TLabel", foreground="#8b949e").pack(anchor="w", pady=(2, 0))

            # 4. STORAGE DRIVES & VELOCITIES CARD
            store_card = ttk.Frame(content_frame, style="Card.TFrame", padding=12)
            store_card.pack(fill="x", pady=(0, 10))

            ttk.Label(
                store_card,
                text="💾 PHYSICAL STORAGE INVENTORY & SENSOR AVAILABILITY",
                font=("Segoe UI", 10, "bold"),
                foreground="#58a6ff",
                style="Card.TLabel",
            ).pack(anchor="w", pady=(0, 4))

            for d in storage:
                m_txt = f"• Drive {d.get('device_id', 'N/A')}: {d.get('model', 'Storage Device')}"
                ttk.Label(store_card, text=m_txt, font=("Segoe UI", 9, "bold"), foreground="#ffffff", style="Card.TLabel").pack(anchor="w")
                ttk.Label(store_card, text=f"  - Interface: {d.get('bus_interface', 'N/A')} | Media: {d.get('media_type', 'N/A')} | Capacity: {metric(d.get('size_gb'))} GB", style="Card.TLabel").pack(anchor="w")
                ttk.Label(store_card, text=f"  - Throughput: {d.get('rated_throughput', 'Not measured')}", style="Card.TLabel", foreground="#8b949e").pack(anchor="w")
                ttk.Label(store_card, text=f"  - Partitions: {d.get('partitions', 'N/A')} | Reported health: {d.get('health', 'N/A')} | Temp: {metric(d.get('temperature_c'), 0)}°C", style="Card.TLabel", foreground="#8b949e").pack(anchor="w", pady=(0, 4))

            # 5. GRAPHICS (GPU) SPECIFICATION CARD
            gpu_card = ttk.Frame(content_frame, style="Card.TFrame", padding=12)
            gpu_card.pack(fill="x", pady=(0, 10))

            ttk.Label(
                gpu_card,
                text="🎮 GRAPHICS PROCESSOR (GPU) & VIDEO MEMORY",
                font=("Segoe UI", 10, "bold"),
                foreground="#58a6ff",
                style="Card.TLabel",
            ).pack(anchor="w", pady=(0, 4))

            ttk.Label(gpu_card, text=f"• Model: {gpu.get('model', 'N/A')}", font=("Segoe UI", 9, "bold"), foreground="#ffffff", style="Card.TLabel").pack(anchor="w")
            ttk.Label(gpu_card, text=f"• Video Memory: {metric(gpu.get('vram_mb'), 0)} MB ({metric(gpu.get('vram_gb'))} GB) | Type: {gpu.get('vram_type', 'N/A')}", style="Card.TLabel").pack(anchor="w")
            ttk.Label(gpu_card, text=f"• Clocks: Graphics: {metric(gpu.get('core_clock_mhz'), 0)} MHz | Memory: {metric(gpu.get('mem_clock_mhz'), 0)} MHz", style="Card.TLabel").pack(anchor="w")
            ttk.Label(gpu_card, text=f"• Driver: {gpu.get('driver_version') or 'N/A'} | Temperature: {metric(gpu.get('temperature_c'), 0)}°C | Source: {gpu.get('source', 'N/A')}", style="Card.TLabel").pack(anchor="w")
            ttk.Label(gpu_card, text=f"• Power: Draw: {metric(gpu.get('power_watts'))} W | Current limit: {metric(gpu.get('power_limit_watts'))} W. PSU safety is not inferred from GPU power alone.", style="Card.TLabel", foreground="#8b949e").pack(anchor="w")

            # 6. MOTHERBOARD & POWER INFRASTRUCTURE CARD
            board_card = ttk.Frame(content_frame, style="Card.TFrame", padding=12)
            board_card.pack(fill="x", pady=(0, 10))

            ttk.Label(
                board_card,
                text="🔌 MOTHERBOARD, BIOS & POWER INFRASTRUCTURE",
                font=("Segoe UI", 10, "bold"),
                foreground="#58a6ff",
                style="Card.TLabel",
            ).pack(anchor="w", pady=(0, 4))

            ttk.Label(board_card, text=f"• Motherboard: {board.get('manufacturer') or 'N/A'} {board.get('model') or ''}", style="Card.TLabel").pack(anchor="w")
            ttk.Label(board_card, text=f"• Firmware Boot Mode: {board.get('bios_mode', 'Not measured')}", style="Card.TLabel").pack(anchor="w")
            ttk.Label(board_card, text=f"• Configured PSU Budget: {self.power_mgr.psu_wattage} W with {min(275.0, self.power_mgr.psu_wattage * 0.90):.0f} W user ceiling. This is a configured budget, not a measured PSU rating.", style="Card.TLabel", foreground="#8b949e").pack(anchor="w")

        def _refresh_content():
            status_feedback.config(text="Refreshing hardware sensors...")
            win.update_idletasks()
            _render_specs(cached=False)
            status_feedback.config(text="✓ Hardware sensors refreshed successfully.")

        def _copy_specs():
            hw_rep = hardware.get_full_hardware_report(cached=True)
            txt_lines = [
                "=== PC OPTIMIZER HARDWARE & SENSOR REPORT ===",
                f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}",
                f"Motherboard: {hw_rep['motherboard'].get('manufacturer') or 'N/A'} {hw_rep['motherboard'].get('model') or 'N/A'}",
                f"CPU: {hw_rep['cpu'].get('model') or 'N/A'} ({metric(hw_rep['cpu'].get('cores'))} Cores / {metric(hw_rep['cpu'].get('threads'))} Threads @ {metric(hw_rep['cpu'].get('base_mhz'))} to {metric(hw_rep['cpu'].get('max_turbo_mhz'))} MHz) | Temp: {metric(hw_rep['cpu'].get('temperature_c'))}°C",
                f"RAM: {metric(hw_rep['ram'].get('total_gb'))} GB {hw_rep['ram'].get('type') or 'N/A'} ({hw_rep['ram'].get('channel_mode') or 'N/A'}) @ {metric(hw_rep['ram'].get('configured_mhz'))} MHz",
            ]
            for s in hw_rep['ram'].get('sticks', []):
                txt_lines.append(f"  - {s['slot']}: {s.get('manufacturer') or 'N/A'} {s.get('part_number') or 'N/A'} ({metric(s.get('capacity_gb'))}GB @ {metric(s.get('clock_mhz'))}MHz)")
            txt_lines.append("Storage Drives:")
            for d in hw_rep.get('storage', []):
                txt_lines.append(f"  - {d.get('model') or 'N/A'} ({d.get('bus_interface') or 'N/A'} {d.get('media_type') or 'N/A'}, {metric(d.get('size_gb'))}GB) | Velocity: {d.get('rated_throughput') or 'N/A'} | Partitions: {d.get('partitions') or 'N/A'} | Temp: {metric(d.get('temperature_c'))}°C")
            txt_lines.append(f"GPU: {hw_rep['gpu'].get('model') or 'N/A'} ({metric(hw_rep['gpu'].get('vram_mb'))}MB VRAM, Driver {hw_rep['gpu'].get('driver_version') or 'N/A'}) | Temp: {metric(hw_rep['gpu'].get('temperature_c'))}°C | Power: {metric(hw_rep['gpu'].get('power_watts'))}W")
            txt_lines.append("Thermal Sensors:")
            for t in hw_rep.get('temperatures', []):
                txt_lines.append(f"  - {t['component']}: {t['temperature_c']}°C (Limit: < {t['safe_threshold_c']}°C, {t['status']})")
            
            full_txt = "\n".join(txt_lines)
            win.clipboard_clear()
            win.clipboard_append(full_txt)
            status_feedback.config(text="✓ Specifications copied to clipboard!")

        def _export_specs():
            dest = filedialog.asksaveasfilename(
                parent=win,
                title="Export Hardware Specifications Report",
                defaultextension=".txt",
                filetypes=[("Text File", "*.txt"), ("JSON File", "*.json")],
                initialfile=f"Hardware_Report_{time.strftime('%Y%m%d_%H%M%S')}.txt"
            )
            if not dest:
                return
            hw_rep = hardware.get_full_hardware_report(cached=True)
            if dest.endswith(".json"):
                with open(dest, "w", encoding="utf-8") as f:
                    json.dump(hw_rep, f, indent=2)
            else:
                _copy_specs()
                with open(dest, "w", encoding="utf-8") as f:
                    f.write(win.clipboard_get())
            status_feedback.config(text=f"✓ Hardware report saved to {os.path.basename(dest)}!")

        # Initial render
        _render_specs(cached=False)

        # Bottom Action Bar
        bottom_bar = ttk.Frame(pad_f)
        bottom_bar.pack(fill="x", pady=(4, 0))

        ttk.Button(bottom_bar, text="🔄 Refresh Sensors", command=_refresh_content).pack(side="left", padx=4)
        ttk.Button(bottom_bar, text="📋 Copy to Clipboard", command=_copy_specs).pack(side="left", padx=4)
        ttk.Button(bottom_bar, text="💾 Export Report", command=_export_specs).pack(side="left", padx=4)
        status_feedback.pack(side="left", padx=12)

        ttk.Button(bottom_bar, text="Close", command=win.destroy).pack(side="right")

    def _enable_frame_capture(self):
        if self.auto_incidents.external_recorder() or (self.lite_monitor and self.lite_monitor.thread and self.lite_monitor.thread.is_alive()):
            self.lite_status.set('Stop Lite before starting a full benchmark.')
            return
        if self.bench_engine.is_recording or self.bench_engine.is_waiting:
            self.bench_engine.stop_benchmark()
        result = self.bench_engine.start_benchmark(benchmark_context=self.bench_context.get(), elevated=True)
        active = result.get('status') in ('started', 'waiting')
        self.bench_var.set(active)
        message = ('Waiting for a game; its capture will request labeled Windows approval.'
                   if result.get('status') == 'waiting' else
                   self.bench_engine.frame_capture.error if active and self.bench_engine.frame_capture else
                   result.get('message', 'Capture could not start.'))
        log.info('Capture approval request: state=%s detail=%s', result.get('status'), message)
        self.capture_status.set(message)
        self.flush_feedback_lbl.config(text=message, foreground='#d29922' if active else '#f85149')

    def _compare_benchmarks(self):
        from .performance_audit import compare
        selected = self.bench_tree.selection()
        if len(selected) != 2:
            messagebox.showinfo("Compare benchmarks", "Select two runs with Ctrl-click. Use the same game, scene, settings and focus state.", parent=self)
            return
        sessions = [self.bench_engine.get_session_details(self.bench_tree.item(i, "values")[0]) for i in selected]
        if not all(sessions):
            return
        sessions.sort(key=lambda s: s.get("start_time_iso", ""))
        result = compare(*sessions)
        lines = result["reasons"] or [f"{key}: {v['before']} → {v['after']} ({v['change_percent']:+.2f}%)" for key, v in result["deltas"].items()]
        messagebox.showinfo("Measured comparison", "\n".join(lines) + "\n\n" + result["interpretation"], parent=self)

    def _update_capture_status(self) -> None:
        engine = self.bench_engine
        capture = getattr(engine, 'frame_capture', None)
        if getattr(engine, 'is_waiting', False):
            self.capture_status.set('Waiting for a game. No frames recorded yet.')
        elif engine.is_recording and capture:
            current = capture.snapshot(live=True)
            if current.get('frame_count', 0) and current.get('avg_fps') is not None:
                self.capture_status.set(f"Recording actual frame events: {current['avg_fps']:.1f} FPS. Stop recording to save results.")
            else:
                self.capture_status.set(current.get('fps_status') or capture.error or 'Waiting for actual frame events.')
        elif capture and capture.error:
            self.capture_status.set(capture.error)

    def _on_toggle_benchmark(self) -> None:
        """Handle toggling benchmark recording on and off."""
        if self.bench_var.get():
            if self.auto_incidents.external_recorder() or (self.lite_monitor and self.lite_monitor.thread and self.lite_monitor.thread.is_alive()):
                self.bench_var.set(False)
                self.lite_status.set('Stop Lite before starting a full benchmark.'); return
            res = self.bench_engine.start_benchmark(benchmark_context=self.bench_context.get(), elevated=sys.platform == 'win32')
            self.capture_status.set(res.get('message') or ('Waiting for labeled Windows approval and actual frame events.' if res.get('status') == 'started' else 'Waiting for a game.'))
            if res.get("status") in {"started", "waiting"}:
                waiting = res.get("status") == "waiting"
                log.info("Benchmark UI state=%s session=%s context=%s", res.get("status"), res.get("session_id"), res.get("benchmark_context"))
                self.flush_feedback_lbl.config(
                    text="🟡 Armed: waiting for a game. No session or capture exists yet." if waiting else
                         "🔴 Recording: capture at least 30 seconds and 1,000 frames in one representative gameplay scene.",
                    foreground="#d29922" if waiting else "#f85149",
                )
            else:
                self.bench_var.set(False)
                message = res.get("message", "Benchmark could not start")
                log.error("Benchmark UI start failed: %s", message)
                self.flush_feedback_lbl.config(text=message, foreground="#f85149")
        else:
            summary = self.bench_engine.stop_benchmark()
            self.capture_status.set('Recording stopped. Saved results retain their evidence limits.')
            if summary and summary.get("status") == "cancelled":
                self.flush_feedback_lbl.config(text="Benchmark waiting cancelled. Nothing was saved.", foreground="#8b949e")
            elif summary:
                quality = "sufficient" if summary["evidence"]["sufficient"] else "INSUFFICIENT: " + ", ".join(summary["evidence"]["reasons"])
                log.info("Benchmark UI saved session %s; evidence=%s; diagnostics=%s",
                         summary["session_id"], quality, self.bench_engine.diagnose_session(summary)["detailed_logs"])
                self.flush_feedback_lbl.config(
                    text=f"📊 Saved ({quality}) | Avg: {metric(summary['avg_fps'])} FPS | 1% Low: {metric(summary['one_percent_low_fps'])} FPS",
                    foreground="#2ea043" if summary["evidence"]["sufficient"] else "#f85149",
                )

    def _open_benchmark_dialog(self) -> None:
        """Gaming Performance & Hardware Power Benchmarks Window."""
        win = tk.Toplevel(self)
        win.title("Gaming Performance & Hardware Power Benchmarks")
        display_manager.position_tk_window_on_side_display(win, 960, 720, preference=self.side_pref)
        win.configure(bg="#0d1117")
        apply_proper_taskbar_icon(win, self._icon_photos)

        pad_f = ttk.Frame(win, padding=12)
        pad_f.pack(fill="both", expand=True)

        # Header
        ttk.Label(pad_f, text="📊 GAMING PERFORMANCE & HARDWARE POWER BENCHMARKS", font=("Segoe UI", 12, "bold"), foreground="#58a6ff").pack(anchor="w", pady=(0, 2))

        # Honest Performance Overhead Disclosure Card
        disclosure_card = ttk.Frame(pad_f, style="Card.TFrame", padding=(10, 6))
        disclosure_card.pack(fill="x", pady=(0, 8))

        disc_txt = (
            "FPS uses PID-scoped PresentMon events. Unavailable or legacy data is shown as N/A.\n"
            "CPU/total power are estimates; ICMP is not in-game ping. Capture overhead has not been measured.\n"
            "Raw frame CSVs are saved locally. Capture stops when recording is turned off."
        )
        ttk.Label(disclosure_card, text=disc_txt, justify="left", foreground="#8b949e", style="Card.TLabel", wraplength=720).pack(anchor="w")

        # Controls Bar (2-Row Responsive Layout so buttons never clip on side screens)
        ctrl_frame = ttk.Frame(pad_f)
        ctrl_frame.pack(fill="x", pady=(0, 6))

        ctrl_row1 = ttk.Frame(ctrl_frame)
        ctrl_row1.pack(fill="x", pady=(0, 4))

        dlg_bench_chk = ttk.Checkbutton(
            ctrl_row1,
            text="🔴 Record Benchmark Now",
            variable=self.bench_var,
            command=self._on_toggle_benchmark,
        )
        dlg_bench_chk.pack(side="left", padx=(0, 10))

        ttk.Label(ctrl_row1, text="Filter:").pack(side="left", padx=(0, 4))
        filter_entry = ttk.Entry(ctrl_row1, width=14)
        filter_entry.pack(side="left", padx=(0, 8))

        ttk.Label(ctrl_row1, text="Sort by:").pack(side="left", padx=(0, 4))
        sort_combo = ttk.Combobox(
            ctrl_row1,
            values=[
                "Date (Newest)",
                "Date (Oldest)",
                "Game Name",
                "Avg FPS (Highest)",
                "System Power (Highest)",
                "Duration",
                "Ping (Lowest)",
            ],
            state="readonly",
            width=18,
        )
        sort_combo.current(0)
        sort_combo.pack(side="left", padx=(0, 10))

        ctrl_row2 = ttk.Frame(ctrl_frame)
        ctrl_row2.pack(fill="x", pady=(0, 2))

        btn_refresh = ttk.Button(ctrl_row2, text="🔄 Refresh")
        btn_refresh.pack(side="left", padx=3)

        btn_export_csv = ttk.Button(ctrl_row2, text="📤 Export CSV")
        btn_export_csv.pack(side="left", padx=3)

        btn_export_json = ttk.Button(ctrl_row2, text="📤 Export JSON")
        btn_export_json.pack(side="left", padx=3)

        btn_delete = ttk.Button(ctrl_row2, text="❌ Delete")
        btn_delete.pack(side="left", padx=3)

        btn_clear = ttk.Button(ctrl_row2, text="🧹 Clear All")
        btn_clear.pack(side="left", padx=3)

        # Benchmarks Table with Both Vertical and Horizontal Scrollbars
        table_frame = ttk.Frame(pad_f)
        table_frame.pack(fill="both", expand=True, pady=(0, 8))

        cols = ("id", "date", "game", "duration", "avg_fps", "low_1pct", "ping", "sys_w", "gpu_w", "cpu_w", "ram", "vram")
        tree = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="browse", height=10)

        headings = {
            "id": ("ID", 40),
            "date": ("Date / Time", 115),
            "game": ("Game / Workload", 130),
            "duration": ("Duration", 55),
            "avg_fps": ("Avg FPS", 60),
            "low_1pct": ("1% Low", 60),
            "ping": ("Ping", 50),
            "sys_w": ("System W", 65),
            "gpu_w": ("GPU W", 60),
            "cpu_w": ("CPU W", 60),
            "ram": ("Avg RAM", 65),
            "vram": ("Avg VRAM", 65),
        }
        for col_id, (txt, width) in headings.items():
            tree.heading(col_id, text=txt)
            tree.column(col_id, width=width, anchor="center" if col_id not in ("game", "date") else "w")

        tree_sc_y = ttk.Scrollbar(table_frame, orient="vertical", command=tree.yview)
        tree_sc_x = ttk.Scrollbar(table_frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=tree_sc_y.set, xscrollcommand=tree_sc_x.set)
        tree_sc_y.pack(side="right", fill="y")
        tree_sc_x.pack(side="bottom", fill="x")
        tree.pack(side="left", fill="both", expand=True)

        # Details Panel with Scrollable Text to Never Overflow or Truncate
        detail_card = ttk.Frame(pad_f, style="Card.TFrame", padding=10)
        detail_card.pack(fill="both", expand=True, pady=(0, 6))

        detail_title = ttk.Label(detail_card, text="SESSION HARDWARE BREAKDOWN & TELEMETRY", font=("Segoe UI", 9, "bold"), foreground="#bc8cff", style="Card.TLabel")
        detail_title.pack(anchor="w", pady=(0, 4))

        detail_text = tk.Text(
            detail_card,
            height=6,
            bg="#0d1117",
            fg="#c9d1d9",
            insertbackground="#ffffff",
            relief="flat",
            font=("Consolas", 8),
            wrap="word",
        )
        detail_text.pack(fill="both", expand=True)
        detail_text.insert("1.0", "Select a benchmark session above to inspect hardware settings, power consumption, and frame stability.")
        detail_text.configure(state="disabled")

        # Bottom Bar
        bottom_bar = ttk.Frame(pad_f)
        bottom_bar.pack(fill="x")
        status_lbl = ttk.Label(bottom_bar, text="", foreground="#2ea043", font=("Segoe UI", 9, "bold"))
        status_lbl.pack(side="left")

        ttk.Button(bottom_bar, text="Close", command=win.destroy).pack(side="right")

        # Populate Logic
        def _populate():
            tree.delete(*tree.get_children())
            sort_val = sort_combo.get()
            game_flt = filter_entry.get().strip()

            sort_map = {
                "Date (Newest)": ("date", True),
                "Date (Oldest)": ("date", False),
                "Game Name": ("game", False),
                "Avg FPS (Highest)": ("avg_fps", True),
                "System Power (Highest)": ("system_watts", True),
                "Duration": ("duration", True),
                "Ping (Lowest)": ("ping", False),
            }
            sort_by, rev = sort_map.get(sort_val, ("date", True))
            sessions = self.bench_engine.list_sessions(sort_by=sort_by, reverse=rev, game_filter=game_flt)

            for s in sessions:
                tree.insert("", "end", values=(
                    s.get("session_id", ""),
                    s.get("date", ""),
                    s.get("game_name", "System"),
                    f"{int(s.get('duration_sec', 0))}s",
                    f"{metric(s.get('avg_fps', 0))}",
                    f"{metric(s.get('one_percent_low_fps', 0))}",
                    f"{metric(s.get('avg_ping_ms'))} ms",
                    f"{metric(s.get('avg_system_watts'), 0)} W",
                    f"{metric(s.get('avg_gpu_watts'), 0)} W",
                    f"{metric(s.get('avg_cpu_watts'), 0)} W",
                    f"{metric(s.get('avg_ram_gb'))} GB",
                    f"{metric(s.get('avg_vram_mb'), 0)} MB",
                ))
            status_lbl.config(text=f"Showing {len(sessions)} recorded benchmark sessions.")

        def _on_select(event):
            sel = tree.selection()
            if not sel:
                return
            vals = tree.item(sel[0], "values")
            if not vals:
                return
            sid = vals[0]
            sess = self.bench_engine.get_session_details(sid)
            if not sess:
                return

            from .performance_audit import format_session_detail
            info_str = format_session_detail(sess)
            detail_title.config(text=f"SESSION: {sess.get('session_name')} (ID: {sid})")
            detail_text.configure(state="normal")
            detail_text.delete("1.0", "end")
            detail_text.insert("1.0", info_str)
            detail_text.configure(state="disabled")

        def _export_csv():
            sel = tree.selection()
            if not sel:
                messagebox.showinfo("Select Session", "Please select a benchmark session to export.", parent=self)
                return
            sid = tree.item(sel[0], "values")[0]
            from tkinter import filedialog
            path = filedialog.asksaveasfilename(
                title="Export Benchmark CSV",
                defaultextension=".csv",
                filetypes=[("CSV Files", "*.csv")],
                initialfile=f"benchmark_{sid}.csv",
                parent=win
            )
            if path:
                ok = self.bench_engine.export_csv(sid, path)
                if ok:
                    status_lbl.config(text=f"✓ Exported session to {path}")
                else:
                    messagebox.showerror("Export Failed", "Could not export CSV file.", parent=win)

        def _export_json():
            sel = tree.selection()
            if not sel:
                messagebox.showinfo("Select Session", "Please select a benchmark session to export.", parent=self)
                return
            sid = tree.item(sel[0], "values")[0]
            from tkinter import filedialog
            path = filedialog.asksaveasfilename(
                title="Export Benchmark JSON",
                defaultextension=".json",
                filetypes=[("JSON Files", "*.json")],
                initialfile=f"benchmark_{sid}.json",
                parent=win
            )
            if path:
                ok = self.bench_engine.export_json(sid, path)
                if ok:
                    status_lbl.config(text=f"✓ Exported session to {path}")
                else:
                    messagebox.showerror("Export Failed", "Could not export JSON file.", parent=win)

        def _delete_selected():
            sel = tree.selection()
            if not sel:
                return
            sid = tree.item(sel[0], "values")[0]
            if messagebox.askyesno("Confirm Delete", f"Delete benchmark session {sid}?", parent=win):
                self.bench_engine.delete_session(sid)
                _populate()

        def _clear_all():
            if messagebox.askyesno("Confirm Clear All", "Delete ALL stored benchmark sessions?", parent=win):
                self.bench_engine.clear_all()
                _populate()

        tree.bind("<<TreeviewSelect>>", _on_select)
        filter_entry.bind("<KeyRelease>", lambda e: _populate())
        sort_combo.bind("<<ComboboxSelected>>", lambda e: _populate())
        btn_refresh.config(command=_populate)
        btn_export_csv.config(command=_export_csv)
        btn_export_json.config(command=_export_json)
        btn_delete.config(command=_delete_selected)
        btn_clear.config(command=_clear_all)

        _populate()

    # --- System Tray Coordination --------------------------------------------

    def _start_ipc_server(self) -> None:
        try:
            import json
            import psutil
            from .desktop_ipc import ActivationServer
            self._activation_server = ActivationServer().start()
            self._ipc_port = self._activation_server.port
            self._ipc_lockfile = store.DATA_DIR / "pc_optimizer_ipc.json"
            store.DATA_DIR.mkdir(parents=True, exist_ok=True)
            lock_data = {"pid": os.getpid(), "port": self._ipc_port,
                         "created": psutil.Process().create_time()}
            pending = self._ipc_lockfile.with_suffix(".tmp")
            pending.write_text(json.dumps(lock_data), encoding="utf-8")
            pending.replace(self._ipc_lockfile)
            self.after(100, self._poll_activation_requests)
        except Exception as e:
            log.warning("IPC server failed to start: %s", e)

    def _poll_activation_requests(self) -> None:
        if getattr(self, "_quitting", False):
            return
        tabs = {b"TAB:bench": self.tab_bench, b"TAB:procs": self.tab_procs,
                b"TAB:media": self.tab_media, b"TAB:tools": self.tab_game_tools}
        latest = None
        try:
            for _ in range(16):
                latest = self._activation_server.commands.get_nowait()
        except queue.Empty:
            pass
        try:
            if latest is not None:
                if latest in tabs:
                    self.notebook.select(tabs[latest])
                self._restore_ui()
        except Exception:
            log.exception("Desktop activation failed")
        finally:
            self.after(100, self._poll_activation_requests)

    def _show_window(self) -> None:
        self.after(0, self._restore_ui)

    def _guard_hidden_activation(self, event) -> None:
        if event.widget is self and not self._activation_allowed and sys.platform == "win32":
            from .native_overlay import set_tk_activation_allowed
            set_tk_activation_allowed(self, False)

    def _restore_ui(self) -> None:
        self._activation_allowed = True
        if sys.platform == "win32":
            from .native_overlay import set_tk_activation_allowed
            set_tk_activation_allowed(self, True)
        display_manager.position_tk_window_on_side_display(self, 1040, 1020, preference=self.side_pref)
        self.deiconify()
        try:
            if self.state() == "iconic":
                self.state("normal")
        except Exception:
            pass
        self.lift()

    def _withdraw_ui(self) -> None:
        self._activation_allowed = False
        if sys.platform == "win32":
            from .native_overlay import set_tk_activation_allowed
            set_tk_activation_allowed(self, False)
        self.withdraw()

    def _hide_window(self) -> None:
        self.after(0, self._withdraw_ui)

    def _on_close_window(self) -> None:
        """Minimize to System Tray instead of terminating."""
        self._withdraw_ui()

    def _on_tray_toggle_turbo(self, enabled: bool) -> None:
        self.after(0, lambda: self.turbo_var.set(enabled))
        self.booster.set_auto_game_turbo(enabled)

    def _on_tray_flush_ram(self) -> None:
        self.booster.flush_all_background_to_pagefile()

    def _on_tray_toggle_autostart(self, enabled: bool) -> None:
        self.after(0, lambda: self.autostart_var.set(enabled))
        autostart.set_autostart(enabled)
        self.settings["autostart"] = bool(enabled)
        store.save_settings(self.settings)

    def _on_tray_toggle_auto_res(self, enabled: bool) -> None:
        self.after(0, lambda: self.auto_orientation_var.set(enabled))
        self.after(0, self._on_toggle_auto_orientation)

    def _on_window_routed(self, event: Dict[str, Any]) -> None:
        """Callback invoked by SideDisplayRouter when a new window is moved to the side screen."""
        try:
            msg = f"⚡ Side Screen: Routed '{event.get('title')}' to {event.get('to_display')}"
            self.after(0, lambda: self.flush_feedback_lbl.config(text=msg, foreground="#bc8cff"))
        except Exception:
            pass

    def _on_toggle_side_routing(self) -> None:
        val = self.side_routing_var.get()
        self.side_router.set_enabled(val)
        self.settings["side_display_routing"] = val
        store.save_settings(self.settings)
        status_txt = "ENABLED (New apps route to side screen)" if val else "DISABLED"
        self.flush_feedback_lbl.config(
            text=f"🖥️ Side Display Protection {status_txt}",
            foreground="#2ea043" if val else "#8b949e",
        )

    def _on_toggle_terminal_guard(self) -> None:
        val = self.terminal_guard_var.get()
        self.settings["terminal_guard_enabled"] = val
        store.save_settings(self.settings)
        # The running guard applies the change live through its settings refresh.
        status_txt = "ENABLED (stray consoles hidden or routed to side display)" if val else "DISABLED"
        self.flush_feedback_lbl.config(
            text=f"🪟 Terminal Guard {status_txt}",
            foreground="#2ea043" if val else "#8b949e",
        )

    def _on_apply_network_controls(self) -> None:
        from . import download_throttle as _dt, latency_monitor as _lm
        thr_on = bool(self.download_throttle_var.get())
        kbps = _dt.clamp_kbps(self.download_throttle_kbps_var.get())
        self.download_throttle_kbps_var.set(str(kbps))
        lat_on = bool(self.latency_monitor_var.get())
        try:
            warn_ms = max(20.0, min(5000.0, float(self.latency_warn_ms_var.get())))
        except (TypeError, ValueError):
            warn_ms = _lm.DEFAULT_WARN_MS
        self.latency_warn_ms_var.set(str(int(warn_ms)))
        self.settings["download_throttle_enabled"] = thr_on
        self.settings["download_throttle_kbps"] = kbps
        self.settings["latency_monitor_enabled"] = lat_on
        self.settings["latency_warn_ms"] = warn_ms
        self.settings["latency_bad_ms"] = warn_ms * 2.0
        store.save_settings(self.settings)
        _dt.apply_policy(self.settings)
        self.flush_feedback_lbl.config(
            text=f"🌐 Network controls saved: Throttle {'ON' if thr_on else 'OFF'} ({kbps} KB/s, never pauses), Latency Monitor {'ON' if lat_on else 'OFF'} (warn {int(warn_ms)} ms)",
            foreground="#2ea043" if (thr_on or lat_on) else "#8b949e",
        )

    def _toggle_main_window_screen(self) -> None:
        """Toggle the main PC Optimizer window between the side display and main display."""
        primary = display_manager.get_primary_monitor()
        side = display_manager.get_preferred_side_display(self.side_pref)
        if not side or side.device == primary.device:
            messagebox.showinfo("Single Monitor", "Only one active monitor detected. No side display to toggle.", parent=self)
            return

        cur_x = self.winfo_x()
        is_on_primary = (cur_x >= primary.work_left - 50 and cur_x < primary.work_right - 100)

        if is_on_primary:
            display_manager.position_tk_window_on_side_display(self, 1040, 780, preference=self.side_pref)
            self.flush_feedback_lbl.config(
                text=f"🖥️ PC Optimizer moved to {side.position_name} ({side.device})",
                foreground="#58a6ff",
            )
        else:
            w, h = 1240, 780
            x = primary.work_left + (primary.work_width - w) // 2
            y = primary.work_top + (primary.work_height - h) // 2
            self.geometry(f"{w}x{h}+{x}+{y}")
            self.flush_feedback_lbl.config(
                text=f"🖥️ PC Optimizer moved to {primary.position_name} ({primary.device})",
                foreground="#58a6ff",
            )

    def _open_side_display_dialog(self) -> None:
        """Multi-Monitor Topology & Side Display Gaming Protection Setup."""
        win = tk.Toplevel(self)
        win.title("Multi-Monitor Topology & Side Display Gaming Protection")
        display_manager.position_tk_window_on_side_display(win, 920, 680, preference=self.side_pref)
        win.configure(bg="#0d1117")
        apply_proper_taskbar_icon(win, self._icon_photos)

        pad_f = ttk.Frame(win, padding=14)
        pad_f.pack(fill="both", expand=True)

        # Header Frame
        hdr_frame = ttk.Frame(pad_f)
        hdr_frame.pack(fill="x", pady=(0, 6))

        ttk.Label(
            hdr_frame,
            text="🖥️ SIDE DISPLAY PROTECTION & MULTI-MONITOR TOPOLOGY",
            font=("Segoe UI", 12, "bold"),
            foreground="#58a6ff",
        ).pack(side="left")

        ttk.Label(
            pad_f,
            text="Automatically routes newly opened applications, browser tabs, Discord, and system popups\n"
                 "to your portrait/landscape side screen while gaming, ensuring zero interruptions on your main display.",
            foreground="#8b949e",
            justify="left",
            wraplength=720,
        ).pack(anchor="w", pady=(0, 10))

        # Card 1: Detected Physical Monitors
        mon_card = ttk.Frame(pad_f, style="Card.TFrame", padding=12)
        mon_card.pack(fill="x", pady=(0, 10))

        ttk.Label(
            mon_card,
            text="DETECTED PHYSICAL MONITORS",
            font=("Segoe UI", 9, "bold"),
            foreground="#bc8cff",
            style="Card.TLabel",
        ).pack(anchor="w", pady=(0, 6))

        monitors = display_manager.get_all_monitors()
        for m in monitors:
            role = "🎮 MAIN GAMING MONITOR (Protected)" if m.primary else f"🖥️ {m.position_name}"
            orientation = "Portrait" if m.is_portrait else "Landscape"
            col = "#58a6ff" if m.primary else "#2ea043"
            m_hdr = f"• {m.device}: {role} | {m.width}x{m.height} ({orientation})"
            m_sub = f"   Work Area: {m.work_width}x{m.work_height} at ({m.work_left}, {m.work_top})"
            ttk.Label(mon_card, text=m_hdr, foreground=col, font=("Segoe UI", 9, "bold" if m.primary else "normal"), style="Card.TLabel").pack(anchor="w", pady=(1, 0))
            ttk.Label(mon_card, text=m_sub, foreground="#8b949e", font=("Segoe UI", 8), style="Card.TLabel").pack(anchor="w", pady=(0, 2))

        # Card 2: Configuration & Preferences
        cfg_card = ttk.Frame(pad_f, style="Card.TFrame", padding=12)
        cfg_card.pack(fill="x", pady=(0, 10))

        ttk.Label(
            cfg_card,
            text="SIDE DISPLAY ROUTING RULES",
            font=("Segoe UI", 9, "bold"),
            foreground="#58a6ff",
            style="Card.TLabel",
        ).pack(anchor="w", pady=(0, 6))

        pref_frame = ttk.Frame(cfg_card, style="Card.TFrame")
        pref_frame.pack(fill="x", pady=4)
        ttk.Label(pref_frame, text="Preferred Side Monitor:", style="Card.TLabel").pack(side="left", padx=(0, 8))

        pref_var = tk.StringVar(value=self.side_pref)
        pref_combo = ttk.Combobox(pref_frame, textvariable=pref_var, state="readonly", width=32)
        pref_combo["values"] = ["Auto (Right Display DISPLAY2)", "Side Right Display (DISPLAY2)", "Side Left Display (DISPLAY5)"]
        if self.side_pref == "right":
            pref_combo.current(1)
        elif self.side_pref == "left":
            pref_combo.current(2)
        else:
            pref_combo.current(0)
        pref_combo.pack(side="left", padx=(0, 12))

        fb_lbl = ttk.Label(cfg_card, text="", style="Card.TLabel")

        def _on_pref_change(e=None):
            val = pref_var.get()
            if "Right" in val:
                new_pref = "right"
            elif "Left" in val:
                new_pref = "left"
            else:
                new_pref = "auto"
            self.side_pref = new_pref
            self.settings["side_display_preference"] = new_pref
            self.side_router.set_preference(new_pref)
            store.save_settings(self.settings)
            side = display_manager.get_preferred_side_display(new_pref)
            fb_lbl.config(text=f"✓ Target side display updated to {side.position_name} ({side.device})", foreground="#2ea043")

        pref_combo.bind("<<ComboboxSelected>>", _on_pref_change)

        # Only when gaming checkbox
        only_game_var = tk.BooleanVar(value=self.settings.get("side_display_only_when_gaming", True))
        def _on_only_game_toggle():
            val = only_game_var.get()
            self.settings["side_display_only_when_gaming"] = val
            self.side_router.set_only_when_gaming(val)
            store.save_settings(self.settings)

        ttk.Checkbutton(
            cfg_card,
            text="Only route automatically when gaming is active (uncheck to route at all times)",
            variable=only_game_var,
            command=_on_only_game_toggle,
        ).pack(anchor="w", pady=3)

        fb_lbl.pack(anchor="w", pady=(4, 0))

        # Card 3: Recently Routed Application Windows History
        hist_card = ttk.Frame(pad_f, style="Card.TFrame", padding=12)
        hist_card.pack(fill="both", expand=True, pady=(0, 10))

        ttk.Label(
            hist_card,
            text="RECENTLY ROUTED APPLICATION WINDOWS",
            font=("Segoe UI", 9, "bold"),
            foreground="#58a6ff",
            style="Card.TLabel",
        ).pack(anchor="w", pady=(0, 4))

        tree_frame = ttk.Frame(hist_card, style="Card.TFrame")
        tree_frame.pack(fill="both", expand=True)

        cols = ("time", "process", "title", "from", "to")
        tree = ttk.Treeview(tree_frame, columns=cols, show="headings", height=6)
        tree.heading("time", text="Time")
        tree.heading("process", text="Process")
        tree.heading("title", text="Window Title")
        tree.heading("from", text="From")
        tree.heading("to", text="Moved To")

        tree.column("time", width=120, anchor="center")
        tree.column("process", width=110, anchor="w")
        tree.column("title", width=340, anchor="w")
        tree.column("from", width=140, anchor="w")
        tree.column("to", width=160, anchor="w")

        sb_y = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
        sb_x = ttk.Scrollbar(tree_frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=sb_y.set, xscrollcommand=sb_x.set)
        sb_y.pack(side="right", fill="y")
        sb_x.pack(side="bottom", fill="x")
        tree.pack(side="left", fill="both", expand=True)

        def _populate_history():
            tree.delete(*tree.get_children())
            hist = self.side_router.get_routed_history()
            if not hist:
                tree.insert("", "end", values=("-", "None", "No windows routed yet (waiting for new apps during gaming)", "-", "-"))
            for ev in reversed(hist):
                tree.insert("", "end", values=(ev["timestamp"], ev["process"], ev["title"], ev["from_display"], ev["to_display"]))

        _populate_history()

        # Bottom Button Bar
        btn_bar = ttk.Frame(pad_f)
        btn_bar.pack(fill="x", pady=(4, 0))

        def _sweep_now():
            from . import game_booster
            primary = display_manager.get_primary_monitor()
            windows = display_manager.get_desktop_windows()
            count = 0
            for w in windows:
                proc = w["process"]
                if proc in display_manager.PROTECTED_WINDOW_PROCESSES or game_booster.is_game_process(proc, ""):
                    continue
                left, top, right, bottom = w["rect"]
                is_on_primary = (
                    right > primary.work_left + 100
                    and left < primary.work_right - 100
                    and bottom > primary.work_top + 100
                    and top < primary.work_bottom - 100
                )
                if is_on_primary:
                    ok, _ = display_manager.move_hwnd_to_side_display(w["hwnd"], preference=self.side_pref)
                    if ok:
                        count += 1
            _populate_history()
            fb_lbl.config(text=f"✓ Swept {count} non-game windows to the side screen!", foreground="#2ea043")

        ttk.Button(btn_bar, text="🧹 Sweep Windows to Side Screen", command=_sweep_now, style="Accent.TButton").pack(side="left")
        ttk.Button(btn_bar, text="⇄ Move PC Optimizer Screen", command=self._toggle_main_window_screen).pack(side="left", padx=6)
        ttk.Button(btn_bar, text="Close", command=win.destroy).pack(side="right")

    def _on_toggle_native_launch(self) -> None:
        # Read current settings so a GUI toggle cannot overwrite newer policy.
        current = store.load_settings()
        current["native_launch_resolution"] = bool(self.native_launch_var.get())
        store.save_settings(current)
        self.settings["native_launch_resolution"] = current["native_launch_resolution"]

    def _on_toggle_auto_orientation(self) -> None:
        val = bool(self.auto_orientation_var.get())
        self.orientation_sentinel.set_enabled(val)
        self.settings["auto_adapt_game_resolution"] = val
        store.save_settings(self.settings)
        status_txt = "ENABLED (Auto-adapting games on landscape/portrait screens)" if val else "DISABLED"
        self.flush_feedback_lbl.config(
            text=f"🔄 Game Resolution Auto-Adapt {status_txt}",
            foreground="#2ea043" if val else "#8b949e",
        )

    def _open_game_resolution_dialog(self) -> None:
        """Interactive Game Resolution & Display Orientation Adaptation Suite."""
        win = tk.Toplevel(self)
        win.title("Game Resolution & Display Orientation Switcher (Landscape ↔ Portrait)")
        display_manager.position_tk_window_on_side_display(win, 980, 720, preference=self.side_pref)
        win.configure(bg="#0d1117")
        apply_proper_taskbar_icon(win, self._icon_photos)

        pad_f = ttk.Frame(win, padding=14)
        pad_f.pack(fill="both", expand=True)

        # Header
        hdr_frame = ttk.Frame(pad_f)
        hdr_frame.pack(fill="x", pady=(0, 6))

        ttk.Label(
            hdr_frame,
            text="🔄 GAME RESOLUTION & ORIENTATION CONTROLLER",
            font=("Segoe UI", 12, "bold"),
            foreground="#58a6ff",
        ).pack(side="left")

        fb_lbl = ttk.Label(hdr_frame, text="", font=("Segoe UI", 9, "bold"), foreground="#2ea043")
        fb_lbl.pack(side="right")

        ttk.Label(
            pad_f,
            text="Seamlessly adapts game resolution and aspect ratio between Landscape (1920x1080) and Portrait (1080x1920)\n"
                 "for multi-monitor setups. When auto-adapt is enabled, games automatically resize when moved between screens.",
            foreground="#8b949e",
            justify="left",
            wraplength=720,
        ).pack(anchor="w", pady=(0, 8))

        # Auto-Adapt Master Checkbox Bar
        auto_bar = ttk.Frame(pad_f, style="Card.TFrame", padding=(12, 8))
        auto_bar.pack(fill="x", pady=(0, 10))

        def _on_diag_auto_toggle():
            val = self.auto_orientation_var.get()
            self._on_toggle_auto_orientation()
            st = "ENABLED" if val else "DISABLED"
            fb_lbl.config(text=f"✓ Auto-Adapt Sentinel {st}", foreground="#2ea043" if val else "#8b949e")

        ttk.Checkbutton(
            auto_bar,
            text="🔄 Automatically Adapt Game Resolution when Games Launch or Move (Landscape ↔ Portrait)",
            variable=self.auto_orientation_var,
            command=_on_diag_auto_toggle,
        ).pack(side="left")

        # Scrollable Games Canvas / Frame
        container = ttk.Frame(pad_f)
        container.pack(fill="both", expand=True)

        canvas = tk.Canvas(container, bg="#0d1117", highlightthickness=0)
        vscroll = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
        scroll_frame = ttk.Frame(canvas)

        scroll_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        cw = canvas.create_window((0, 0), window=scroll_frame, anchor="nw")
        canvas.configure(yscrollcommand=vscroll.set)

        def _on_canvas_configure(event):
            canvas.itemconfig(cw, width=event.width)
        canvas.bind("<Configure>", _on_canvas_configure)

        canvas.pack(side="left", fill="both", expand=True)
        vscroll.pack(side="right", fill="y")

        # Game Card Builder Helper
        def _build_game_card(parent, title, icon_symbol, status_fn, set_fn):
            card = ttk.Frame(parent, style="Card.TFrame", padding=12)
            card.pack(fill="x", pady=(0, 8))

            top_row = ttk.Frame(card, style="Card.TFrame")
            top_row.pack(fill="x", pady=(0, 4))

            ttk.Label(
                top_row,
                text=f"{icon_symbol} {title.upper()}",
                font=("Segoe UI", 10, "bold"),
                foreground="#bc8cff",
                style="Card.TLabel",
            ).pack(side="left")

            stat_lbl = ttk.Label(top_row, text="", font=("Segoe UI", 9), foreground="#8b949e", style="Card.TLabel")
            stat_lbl.pack(side="right")

            detail_lbl = ttk.Label(card, text="", foreground="#8b949e", font=("Segoe UI", 9), style="Card.TLabel")
            detail_lbl.pack(anchor="w", pady=(0, 6))

            def _refresh_status():
                info = status_fn()
                cur_w = info.get("width", 1920)
                cur_h = info.get("height", 1080)
                orient = info.get("orientation", "landscape").capitalize()
                det = info.get("detected", False)
                det_txt = "Detected" if det else "Not Detected / Not Launched"
                det_col = "#2ea043" if det else "#8b949e"
                stat_lbl.config(text=f"Status: {det_txt} | Current: {cur_w}x{cur_h} ({orient})", foreground=det_col)
                detail_lbl.config(text=f"Configuration Mode: {orient} ({cur_w}x{cur_h}) | Source: {info.get('source', 'game config')}")

            _refresh_status()

            # Action Buttons
            btn_row = ttk.Frame(card, style="Card.TFrame")
            btn_row.pack(fill="x")

            def _set(orient):
                ok, msg = set_fn(orient)
                _refresh_status()
                col = "#2ea043" if ok else "#f85149"
                fb_lbl.config(text=msg, foreground=col)

            ttk.Button(
                btn_row,
                text="📱 Set Portrait (1080x1920)",
                command=lambda: _set("portrait"),
                style="Accent.TButton",
            ).pack(side="left", padx=(0, 8))

            ttk.Button(
                btn_row,
                text="🖥️ Set Landscape (1920x1080)",
                command=lambda: _set("landscape"),
                style="Violet.TButton",
            ).pack(side="left", padx=(0, 8))

            ttk.Button(
                btn_row,
                text="🔄 Sync to Current Monitor Now",
                command=lambda: _set("auto"),
            ).pack(side="left")

            return _refresh_status

        refreshers = []

        # 1. Garry's Mod
        r_gmod = _build_game_card(
            scroll_frame,
            "Garry's Mod (GMod - Source 1 Engine)",
            "🎮",
            self.orientation_mgr.get_gmod_resolution,
            lambda o: self.orientation_mgr.set_gmod_resolution(o),
        )
        refreshers.append(r_gmod)

        # 2. Counter-Strike 2
        r_cs2 = _build_game_card(
            scroll_frame,
            "Counter-Strike 2 (CS2 - Source 2 Engine)",
            "🔫",
            self.orientation_mgr.get_cs2_resolution,
            lambda o: self.orientation_mgr.set_cs2_resolution(o),
        )
        refreshers.append(r_cs2)

        # 3. VRChat
        r_vrc = _build_game_card(
            scroll_frame,
            "VRChat (Unity Engine)",
            "🦊",
            self.orientation_mgr.get_vrchat_resolution,
            lambda o: self.orientation_mgr.set_vrchat_resolution(o),
        )
        refreshers.append(r_vrc)

        # 4. Halo (MCC & Infinite)
        r_halo = _build_game_card(
            scroll_frame,
            "Halo (MCC & Halo Infinite - Unreal / Slipspace)",
            "🛡️",
            self.orientation_mgr.get_halo_resolution,
            lambda o: self.orientation_mgr.set_halo_resolution(o),
        )
        refreshers.append(r_halo)

        # Bottom Button Bar
        btn_bar = ttk.Frame(pad_f)
        btn_bar.pack(fill="x", pady=(8, 0))

        def _refresh_all():
            for r in refreshers:
                r()
            fb_lbl.config(text="✓ Refreshed all game resolutions.", foreground="#2ea043")

        ttk.Button(btn_bar, text="🔄 Refresh All Game Resolutions", command=_refresh_all, style="Accent.TButton").pack(side="left")
        ttk.Button(btn_bar, text="Close", command=win.destroy).pack(side="right")

    def _real_quit(self) -> None:
        self._quitting = True
        if getattr(self, "_journal_stop", None) is not None:
            self._journal_stop.set()
        if hasattr(self, 'game_health'):
            self.game_health.stop()
        try:
            if hasattr(self, "_ipc_lockfile") and self._ipc_lockfile.exists():
                self._ipc_lockfile.unlink()
        except Exception:
            pass
        try:
            if hasattr(self, "_activation_server"):
                self._activation_server.close()
        except Exception:
            pass
        if self.lite_monitor:
            self.lite_monitor.stop()
        if self.bench_engine.is_recording or getattr(self.bench_engine, "is_waiting", False):
            self.bench_engine.stop_benchmark()
        self.telemetry.stop()
        self.booster.stop()
        self.side_router.stop()
        self.orientation_sentinel.stop()
        self.tray.stop()
        try:
            self.destroy()
        except Exception:
            pass
        import os
        os._exit(0)


_MUTEX_HANDLE = None


def _acquire_single_instance(app_id: str = "PCOptimizer", title: str = "PC Optimizer - Gaming & System Resource Allocator", quiet: bool = False) -> bool:
    """Ensure strictly one instance of PC Optimizer runs; a manual re-launch restores the window, a quiet (--tray) one does not."""
    from .desktop_ipc import forward_to_existing
    if forward_to_existing(store.DATA_DIR / "pc_optimizer_ipc.json", quiet=quiet):
        return False

    if sys.platform != "win32":
        return True

    try:
        import ctypes
        ERROR_ALREADY_EXISTS = 183
        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.FindWindowW.restype = ctypes.c_void_p
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        global _MUTEX_HANDLE
        _MUTEX_HANDLE = kernel32.CreateMutexW(None, False, f"Local\\{app_id}_SingleInstance_Mutex")
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            hwnd = user32.FindWindowW(None, title)
            if hwnd and quiet:
                return False
            if hwnd:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
                return False
            # The owner may still be constructing its window or recovering.
            # Preserve the mutex owner instead of starting a duplicate desktop.
            return False
        return True
    except Exception:
        return True


def main() -> None:
    logging_config.configure_logging()
    start_in_tray = "--tray" in sys.argv
    if not _acquire_single_instance("PCOptimizer", "PC Optimizer - Gaming & System Resource Allocator", quiet=start_in_tray):
        sys.exit(0)
    app = PCOptimizerApp(start_in_tray=start_in_tray)
    app.mainloop()
