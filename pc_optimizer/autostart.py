"""Cross-platform Startup Launch Management for PC Optimizer.

Enables or disables automatic launch on system startup across:
- Windows: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
- macOS:   ~/Library/LaunchAgents/io.github.purpleindustriesai.pcoptimizer.plist
- Linux:   ~/.config/autostart/pc-optimizer.desktop
"""

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger(__name__)

APP_KEY = "PCOptimizer"


def _get_launch_command() -> str:
    """Return command string to launch PC Optimizer quietly in the system tray."""
    root_dir = Path(__file__).resolve().parent.parent
    pyw_script = root_dir / "PC Optimizer.pyw"

    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --tray'

    pythonw = Path(sys.executable).parent / ("pythonw.exe" if sys.platform == "win32" else "python3")
    if not pythonw.exists():
        pythonw = Path(sys.executable)

    if pyw_script.is_file():
        return f'"{pythonw}" "{pyw_script}" --tray'
    # Wheel installations contain the package but not the portable source entry
    # point. Module execution keeps startup valid without a missing script path.
    return f'"{pythonw}" -m pc_optimizer --tray'


def is_autostart_enabled() -> bool:
    """Check if autostart is currently enabled for PC Optimizer."""
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_READ,
            ) as key:
                val, _ = winreg.QueryValueEx(key, APP_KEY)
                return bool(val)
        except OSError:
            return False
    elif sys.platform == "darwin":
        plist = Path.home() / "Library" / "LaunchAgents" / "io.github.purpleindustriesai.pcoptimizer.plist"
        return plist.exists()
    else:
        desktop = Path.home() / ".config" / "autostart" / "pc-optimizer.desktop"
        return desktop.exists()


def enable_autostart() -> bool:
    """Enable launch on system startup."""
    cmd = _get_launch_command()
    try:
        if sys.platform == "win32":
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                winreg.SetValueEx(key, APP_KEY, 0, winreg.REG_SZ, cmd)
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run",
                    0,
                    winreg.KEY_SET_VALUE,
                ) as approved_key:
                    winreg.SetValueEx(
                        approved_key,
                        APP_KEY,
                        0,
                        winreg.REG_BINARY,
                        b"\x02\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00",
                    )
            except OSError:
                pass
            try:
                from . import store
                settings = store.load_settings()
                if settings.get("autostart") is not True:
                    settings["autostart"] = True
                    store.save_settings(settings)
            except Exception:
                pass
            log.info("Enabled Windows Run autostart: %s", cmd)
            return True
        elif sys.platform == "darwin":
            agent_dir = Path.home() / "Library" / "LaunchAgents"
            agent_dir.mkdir(parents=True, exist_ok=True)
            plist = agent_dir / "io.github.purpleindustriesai.pcoptimizer.plist"
            content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>io.github.purpleindustriesai.pcoptimizer</string>
    <key>ProgramArguments</key>
    <array>
        <string>{sys.executable}</string>
        <string>{Path(__file__).resolve().parent.parent / "PC Optimizer.pyw"}</string>
        <string>--tray</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
</dict>
</plist>"""
            plist.write_text(content, encoding="utf-8")
            return True
        else:
            auto_dir = Path.home() / ".config" / "autostart"
            auto_dir.mkdir(parents=True, exist_ok=True)
            desktop = auto_dir / "pc-optimizer.desktop"
            content = f"""[Desktop Entry]
Type=Application
Exec={cmd}
Hidden=false
NoDisplay=false
X-GNOME-Autostart-enabled=true
Name=PC Optimizer
Comment=Advanced Gaming & System Resource Allocator
"""
            desktop.write_text(content, encoding="utf-8")
            return True
    except Exception as exc:
        log.warning("Could not enable autostart: %s", exc)
        return False


def disable_autostart() -> bool:
    """Disable launch on system startup."""
    try:
        if sys.platform == "win32":
            import winreg
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run",
                    0,
                    winreg.KEY_SET_VALUE,
                ) as key:
                    winreg.DeleteValue(key, APP_KEY)
                log.info("Disabled Windows Run autostart")
            except FileNotFoundError:
                pass
            try:
                from . import store
                settings = store.load_settings()
                if settings.get("autostart") is not False:
                    settings["autostart"] = False
                    store.save_settings(settings)
            except Exception:
                pass
            return True
        elif sys.platform == "darwin":
            plist = Path.home() / "Library" / "LaunchAgents" / "io.github.purpleindustriesai.pcoptimizer.plist"
            plist.unlink(missing_ok=True)
            return True
        else:
            desktop = Path.home() / ".config" / "autostart" / "pc-optimizer.desktop"
            desktop.unlink(missing_ok=True)
            return True
    except Exception as exc:
        log.warning("Could not disable autostart: %s", exc)
        return False


def set_autostart(enabled: bool) -> bool:
    """Toggle autostart on or off."""
    return enable_autostart() if enabled else disable_autostart()
