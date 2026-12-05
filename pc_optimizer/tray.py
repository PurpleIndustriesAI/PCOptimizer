"""Cross-platform System Tray Manager for PC Optimizer.

Provides:
- Dynamic status icon rendering (Idle, Gaming Turbo Active, Flushing)
- Live hover tooltip with real-time RAM / VRAM status
- Context menu with toggles (Auto Game Turbo, Flush to Pagefile, Start on Boot, Show/Hide)
- Safe background daemon thread operation across Windows, macOS, and Linux
"""

import logging
import threading
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)

try:
    import pystray
    from PIL import Image, ImageDraw
    HAS_TRAY = True
except ImportError:
    HAS_TRAY = False


class TrayIconManager:
    """Manages the OS notification area (System Tray) icon and context menu."""

    def __init__(
        self,
        on_show: Callable[[], None],
        on_hide: Callable[[], None],
        on_toggle_turbo: Optional[Callable[[bool], None]] = None,
        on_flush_ram: Optional[Callable[[], None]] = None,
        on_toggle_autostart: Optional[Callable[[bool], None]] = None,
        on_quit: Optional[Callable[[], None]] = None,
        is_turbo_fn: Optional[Callable[[], bool]] = None,
        is_autostart_fn: Optional[Callable[[], bool]] = None,
        on_toggle_auto_res: Optional[Callable[[bool], None]] = None,
        is_auto_res_fn: Optional[Callable[[], bool]] = None,
        on_open_res_dialog: Optional[Callable[[], None]] = None,
    ):
        self.on_show = on_show
        self.on_hide = on_hide
        self.on_toggle_turbo = on_toggle_turbo
        self.on_flush_ram = on_flush_ram
        self.on_toggle_autostart = on_toggle_autostart
        self.on_quit = on_quit
        self.is_turbo_fn = is_turbo_fn or (lambda: True)
        self.is_autostart_fn = is_autostart_fn or (lambda: False)
        self.on_toggle_auto_res = on_toggle_auto_res
        self.is_auto_res_fn = is_auto_res_fn or (lambda: False)
        self.on_open_res_dialog = on_open_res_dialog

        self._icon: Optional[pystray.Icon] = None
        self._thread: Optional[threading.Thread] = None
        self._state = "idle"
        self._tooltip = "PC Optimizer: Active"

    def _create_icon_image(self, state: str = "idle") -> "Image.Image":
        """Render a crisp 64x64 icon matching the current application state."""
        # Use official brand icon if available
        png_path = Path(__file__).resolve().parent / "assets" / "pc-optimizer.png"
        if png_path.exists():
            try:
                base = Image.open(png_path).convert("RGBA").resize((64, 64), getattr(Image, "Resampling", Image).LANCZOS)
                draw = ImageDraw.Draw(base)
                if state == "gaming":
                    draw.ellipse([42, 42, 60, 60], fill="#2ea043", outline="#ffffff", width=2)
                elif state == "flushing":
                    draw.ellipse([42, 42, 60, 60], fill="#58a6ff", outline="#ffffff", width=2)
                return base
            except Exception:
                pass

        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Base circle
        draw.ellipse([4, 4, 60, 60], fill="#161b22", outline="#30363d", width=2)

        if state == "gaming":
            # Lightning bolt / Turbo badge in vibrant green
            accent = "#2ea043"
            draw.polygon([(34, 12), (20, 34), (32, 34), (28, 52), (44, 28), (32, 28)], fill=accent)
        elif state == "flushing":
            # Cyan circular broom/flush indicator
            accent = "#58a6ff"
            draw.ellipse([18, 18, 46, 46], outline=accent, width=4)
            draw.line([(32, 22), (32, 32), (40, 36)], fill=accent, width=3)
        else:
            # Idle clean monitor badge (violet/blue)
            accent = "#bc8cff"
            draw.rectangle([18, 20, 46, 38], outline=accent, width=2)
            draw.line([(24, 44), (40, 44)], fill=accent, width=2)
            draw.line([(32, 38), (32, 44)], fill=accent, width=2)

        return img

    def start(self) -> None:
        """Launch the system tray icon on a daemon thread."""
        if not HAS_TRAY:
            log.warning("pystray or PIL not available; running without system tray.")
            return

        def _run():
            menu_items = [
                pystray.MenuItem("Open Dashboard", lambda icon, item: self.on_show(), default=True),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    "⚡ Auto-Game Turbo",
                    self._on_menu_toggle_turbo,
                    checked=lambda item: self.is_turbo_fn(),
                ),
                pystray.MenuItem("🧹 Flush Background RAM to Pagefile", self._on_menu_flush_ram),
            ]

            if self.on_toggle_auto_res:
                menu_items.append(
                    pystray.MenuItem(
                        "🔄 Auto-Adapt Game Resolution",
                        self._on_menu_toggle_auto_res,
                        checked=lambda item: self.is_auto_res_fn(),
                    )
                )
            if self.on_open_res_dialog:
                menu_items.append(
                    pystray.MenuItem("🎮 Game Resolution Settings...", lambda icon, item: self.on_open_res_dialog())
                )

            menu_items.extend([
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    "🚀 Start with Windows",
                    self._on_menu_toggle_autostart,
                    checked=lambda item: self.is_autostart_fn(),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Exit PC Optimizer", self._on_menu_quit),
            ])

            menu = pystray.Menu(*menu_items)

            self._icon = pystray.Icon(
                "PCOptimizer",
                self._create_icon_image("idle"),
                self._tooltip,
                menu=menu,
            )
            try:
                self._icon.run()
            except Exception as exc:
                log.debug("Tray icon loop terminated: %s", exc)

        self._thread = threading.Thread(target=_run, daemon=True, name="TrayThread")
        self._thread.start()

    def _on_menu_toggle_auto_res(self, icon: "pystray.Icon", item: "pystray.MenuItem") -> None:
        if self.on_toggle_auto_res:
            self.on_toggle_auto_res(not self.is_auto_res_fn())

    def update_state(self, state: str, tooltip: str = "") -> None:
        """Update the tray icon image and tooltip."""
        changed = self._state != state
        self._state = state
        if tooltip:
            self._tooltip = tooltip
        if self._icon and HAS_TRAY:
            try:
                if changed:
                    self._icon.icon = self._create_icon_image(state)
                self._icon.title = self._tooltip[:128]
            except Exception:
                pass

    def stop(self) -> None:
        """Stop and remove the tray icon."""
        if self._icon:
            try:
                self._icon.stop()
            except Exception:
                pass
        self._icon = None

    def _on_menu_toggle_turbo(self, icon, item):
        new_val = not self.is_turbo_fn()
        if self.on_toggle_turbo:
            self.on_toggle_turbo(new_val)

    def _on_menu_flush_ram(self, icon, item):
        if self.on_flush_ram:
            self.on_flush_ram()

    def _on_menu_toggle_autostart(self, icon, item):
        new_val = not self.is_autostart_fn()
        if self.on_toggle_autostart:
            self.on_toggle_autostart(new_val)

    def _on_menu_quit(self, icon, item):
        if self.on_quit:
            self.on_quit()
        else:
            self.stop()
