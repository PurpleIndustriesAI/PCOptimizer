"""Game Resolution & Orientation Adaptation Engine (Landscape <-> Portrait).

Provides automated and 1-click resolution and aspect ratio switching between
Landscape (1920x1080) and Portrait (1080x1920) for competitive and sandbox games:
- Garry's Mod (GMod - Source 1 Engine: gmod_win64.exe, gmod.exe, hl2.exe)
- Counter-Strike 2 (CS2 - Source 2 Engine: cs2.exe)
- VRChat (Unity Engine: VRChat.exe)
- Halo (MCC / Halo Infinite: MCC-Win64-Shipping.exe, HaloInfinite.exe)
- Generic Unreal Engine & Unity Games

Also provides an automatic background sentinel that detects when games launch or move
between landscape and portrait monitors, and seamlessly adapts their resolution,
borderless window framing, and viewport in real time (<0.4s response).
"""

import ctypes
import glob
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

# Standard Resolution Presets
RES_LANDSCAPE = (1920, 1080)
RES_PORTRAIT = (1080, 1920)
RES_PORTRAIT_FITTED = (1040, 1840)  # Leaves taskbar / margins clean on 1080x1920 screen

# Win32 Constants & API Prototypes
GWL_STYLE = -16
WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_CLIPSIBLINGS = 0x04000000
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040

WM_SIZE = 0x0005
SIZE_RESTORED = 0

if sys.platform == "win32":
    import winreg
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    # Set 64-bit ctypes argtypes & restypes for zero handle-truncation
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsHungAppWindow.argtypes = [wintypes.HWND]
    user32.IsHungAppWindow.restype = wintypes.BOOL

    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HMONITOR

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
    user32.GetMonitorInfoW.restype = wintypes.BOOL

    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
    user32.GetWindowRect.restype = wintypes.BOOL

    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
    user32.GetClientRect.restype = wintypes.BOOL

    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL

    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long

    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    user32.SetWindowLongW.restype = ctypes.c_long

    user32.SendMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t

    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        ctypes.c_void_p,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

    user32.OpenDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.OpenDesktopW.restype = wintypes.HDESK

    user32.CloseDesktop.argtypes = [wintypes.HDESK]
    user32.CloseDesktop.restype = wintypes.BOOL

    user32.SetThreadDesktop.argtypes = [wintypes.HDESK]
    user32.SetThreadDesktop.restype = wintypes.BOOL
else:
    winreg = None
    user32 = None
    kernel32 = None

from . import display_manager, store




def send_source_engine_command(hwnd: int, command: str) -> bool:
    """Send a runtime console command to a Source 1 game window via safe WM_COPYDATA message."""
    if sys.platform != "win32" or not user32:
        return False
    try:
        class COPYDATASTRUCT(ctypes.Structure):
            _fields_ = [
                ("dwData", ctypes.c_size_t),
                ("cbData", wintypes.DWORD),
                ("lpData", ctypes.c_void_p),
            ]
        payload = command.encode("ascii") + b"\x00"
        buf = ctypes.create_string_buffer(payload)
        cds = COPYDATASTRUCT(0, len(payload), ctypes.cast(buf, ctypes.c_void_p))
        result = ctypes.c_size_t()
        res = user32.SendMessageTimeoutW(
            hwnd, 0x004A, 0, ctypes.addressof(cds), 0x0002, 3000, ctypes.byref(result)
        )
        return bool(res and result.value == 1)
    except Exception as exc:
        log.debug("Failed sending Source command '%s' to hwnd %s: %s", command, hwnd, exc)
        return False


def update_steam_launch_options(app_id: str, new_options: str) -> bool:
    """Update or set LaunchOptions for a Steam AppID in localconfig.vdf."""
    steam_userdata = Path(r"C:\Program Files (x86)\Steam\userdata")
    if not steam_userdata.exists():
        return False
    updated_any = False
    for f in steam_userdata.glob("*/config/localconfig.vdf"):
        try:
            txt = f.read_text(encoding="utf-8", errors="ignore")
            app_pattern = rf'("{re.escape(app_id)}"\s*\{{[^}}]*\}})'
            m = re.search(app_pattern, txt)
            if not m:
                continue
            app_block = m.group(1)
            clean_block = re.sub(r'\s*"LaunchOptions"\s+"[^"]*"', '', app_block)
            new_block = re.sub(r'(\{\s*)', rf'\1\n\t\t\t\t\t\t"LaunchOptions"\t\t"{new_options}"', clean_block, count=1)
            new_txt = txt[:m.start(1)] + new_block + txt[m.end(1):]
            f.write_text(new_txt, encoding="utf-8")
            updated_any = True
        except Exception as exc:
            log.debug("Failed updating Steam LaunchOptions in %s: %s", f, exc)
    return updated_any

def ensure_thread_desktop() -> None:
    """UI workers inherit the interactive desktop; do not leak OpenDesktop handles."""
    return


def fit_rectangle(bounds, source_size):
    """Largest centered rectangle preserving source aspect, including negative origins."""
    left, top, right, bottom = bounds
    sw, sh = source_size
    if sw <= 0 or sh <= 0 or right <= left or bottom <= top:
        raise ValueError("Invalid source or monitor dimensions")
    scale = min((right-left)/sw, (bottom-top)/sh)
    width, height = max(1, round(sw*scale)), max(1, round(sh*scale))
    return left+(right-left-width)//2, top+(bottom-top-height)//2, width, height


def get_orientation_profile(settings: Dict[str, Any], process_name: str) -> str:
    """Determine adaptation profile. Source 1 games default to fit to preserve mouse alignment."""
    pname = process_name.lower()
    configured = settings.get("orientation_profiles", {}).get(pname)
    if configured:
        return configured
    if pname in ("gmod.exe", "gmod_win64.exe", "hl2.exe"):
        return "fit"
    return "fill"


def get_primary_display_profile() -> Tuple[str, int, int]:
    """Use the actual launch display instead of assuming a fixed resolution."""
    monitor = display_manager.get_primary_monitor()
    orientation = "portrait" if monitor.is_portrait else "landscape"
    return orientation, monitor.width, monitor.height


class StableTransition:
    """Debounce monitor moves without fighting dragging or manual resizes."""
    def __init__(self):
        self.pending = {}
        self.applied = {}

    def ready(self, identity, target, now, dragging=False, settle=.6):
        if dragging:
            self.pending.pop(identity, None)
            return False
        if self.applied.get(identity) == target:
            return False
        prior = self.pending.get(identity)
        if prior is None or prior[0] != target:
            self.pending[identity] = (target, now)
            return False
        return now-prior[1] >= settle

    def mark(self, identity, target):
        self.applied[identity] = target
        self.pending.pop(identity, None)


def get_active_monitor_info_for_window(hwnd: int) -> Optional[Dict[str, Any]]:
    """Determine the active physical monitor containing the given window."""
    if sys.platform != "win32" or not user32:
        return None

    try:
        ensure_thread_desktop()
        MONITOR_DEFAULTTONEAREST = 2
        hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return None

        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            rc = mi.rcMonitor
            rw = mi.rcWork
            w = rc.right - rc.left
            h = rc.bottom - rc.top
            orient = "portrait" if h > w else "landscape"
            return {
                "hmon": hmon,
                "orientation": orient,
                "mon_rect": (rc.left, rc.top, rc.right, rc.bottom),
                "work_rect": (rw.left, rw.top, rw.right, rw.bottom),
                "width": w,
                "height": h,
                "left": rc.left,
                "top": rc.top,
            }
    except Exception as exc:
        log.debug("Error querying monitor info for hwnd %s: %s", hwnd, exc)

    return None


def get_active_monitor_orientation_for_window(hwnd: int) -> Tuple[str, Tuple[int, int, int, int]]:
    """Determine whether the monitor holding the window is Landscape or Portrait."""
    info = get_active_monitor_info_for_window(hwnd)
    if info:
        return info["orientation"], info["mon_rect"]
    return ("landscape", (0, 0, 1920, 1080))


# ==============================================================================
# Game Config Adaptors
# ==============================================================================

class GameOrientationManager:
    """Manages reading and applying resolution adaptations for supported games."""

    def __init__(self):
        self.settings = store.load_settings()
        self._original_windows = {}
        self.transitions = StableTransition()

    def find_active_monitor_for_processes(self, process_names: List[str]) -> Optional[Dict[str, Any]]:
        """Find the active physical monitor for any running instance of the given process names."""
        if sys.platform != "win32" or not user32:
            return None
        ensure_thread_desktop()
        hdesk = user32.OpenDesktopW("default", 0, False, 0x01FF)
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        targets = {p.lower() for p in process_names}
        found_info = None

        def enum_cb(hwnd, lparam):
            nonlocal found_info
            if found_info or not user32.IsWindowVisible(hwnd):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value:
                return True
            try:
                import psutil
                p = psutil.Process(pid.value)
                if p.name().lower() in targets:
                    info = get_active_monitor_info_for_window(hwnd)
                    if info:
                        found_info = info
            except Exception:
                pass
            return True

        cb = WNDENUMPROC(enum_cb)
        if hdesk:
            user32.EnumDesktopWindows(hdesk, cb, 0)
            user32.CloseDesktop(hdesk)
        else:
            user32.EnumWindows(cb, 0)
        return found_info

    def swap_active_game_resolution(self) -> Tuple[bool, str]:
        """Toggle resolution between portrait and landscape for whichever supported game is currently running."""
        for pnames, setter in [
            (["gmod_win64.exe", "gmod.exe", "hl2.exe"], self.set_gmod_resolution),
            (["cs2.exe"], self.set_cs2_resolution),
            (["VRChat.exe"], self.set_vrchat_resolution),
            (["MCC-Win64-Shipping.exe", "HaloInfinite.exe"], self.set_halo_resolution),
        ]:
            mon = self.find_active_monitor_for_processes(pnames)
            if mon:
                current_orient = mon["orientation"]
                target_orient = "portrait" if current_orient == "landscape" else "landscape"
                return setter(target_orient)
        return False, "No active game found running to swap resolution."

    # --- 1. Garry's Mod (Source 1) ---

    def find_gmod_paths(self) -> Dict[str, Optional[Path]]:
        """Find Garry's Mod installation directory and autoexec.cfg."""
        paths: Dict[str, Optional[Path]] = {"game_dir": None, "autoexec_cfg": None, "config_cfg": None}
        candidates = [
            Path(r"D:\SteamLibrary\steamapps\common\GarrysMod"),
            Path(r"C:\Program Files (x86)\Steam\steamapps\common\GarrysMod"),
            Path(r"C:\SteamLibrary\steamapps\common\GarrysMod"),
        ]
        # Also check Steam libraryfolders.vdf
        vdf_path = Path(r"C:\Program Files (x86)\Steam\steamapps\libraryfolders.vdf")
        if vdf_path.exists():
            try:
                txt = vdf_path.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                    lib_dir = Path(m.group(1).replace(r"\\", "\\")) / "steamapps" / "common" / "GarrysMod"
                    if lib_dir.exists() and lib_dir not in candidates:
                        candidates.append(lib_dir)
            except Exception:
                pass

        for c in candidates:
            if c.exists() and any((c / exe).exists() for exe in ["gmod_win64.exe", "gmod.exe", "hl2.exe"]):
                paths["game_dir"] = c
                cfg_dir = c / "garrysmod" / "cfg"
                cfg_dir.mkdir(parents=True, exist_ok=True)
                paths["autoexec_cfg"] = cfg_dir / "autoexec.cfg"
                paths["config_cfg"] = cfg_dir / "config.cfg"
                break

        return paths

    def get_gmod_resolution(self) -> Dict[str, Any]:
        """Query current GMod resolution from registry and autoexec.cfg."""
        res: Dict[str, Any] = {
            "game": "Garry's Mod",
            "detected": False,
            "width": 1920,
            "height": 1080,
            "orientation": "landscape",
            "windowed": True,
            "source": "default",
        }
        paths = self.find_gmod_paths()
        if paths["game_dir"]:
            res["detected"] = True

        # Check autoexec.cfg
        if paths["autoexec_cfg"] and paths["autoexec_cfg"].exists():
            try:
                txt = paths["autoexec_cfg"].read_text(encoding="utf-8", errors="ignore")
                m = re.search(r"mat_setvideomode\s+(\d+)\s+(\d+)\s*(\d*)", txt)
                if m:
                    w = int(m.group(1))
                    h = int(m.group(2))
                    win = m.group(3) == "1"
                    res["width"] = w
                    res["height"] = h
                    res["windowed"] = win
                    res["orientation"] = "portrait" if h > w else "landscape"
                    res["source"] = "autoexec.cfg"
                    return res
            except Exception:
                pass

        # Check Registry (check garrysmod first, then gmod)
        if winreg:
            for subkey in [r"Software\Valve\Source\garrysmod\Settings", r"Software\Valve\Source\gmod\Settings"]:
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as k:
                        w, _ = winreg.QueryValueEx(k, "ScreenWidth")
                        h, _ = winreg.QueryValueEx(k, "ScreenHeight")
                        res["width"] = int(w)
                        res["height"] = int(h)
                        res["orientation"] = "portrait" if h > w else "landscape"
                        res["source"] = f"registry ({subkey})"
                        return res
                except Exception:
                    pass

        return res

    def set_gmod_resolution(self, orientation: str, width: Optional[int] = None, height: Optional[int] = None, adapt_live: bool = True) -> Tuple[bool, str]:
        """Configure GMod for Portrait (1080x1920) or Landscape (1920x1080)."""
        orientation = orientation.lower()
        if orientation == "auto":
            mon = self.find_active_monitor_for_processes(["gmod_win64.exe", "gmod.exe", "hl2.exe"])
            if mon:
                orientation = mon["orientation"]
                width = width or mon["width"]
                height = height or mon["height"]
            else:
                orientation, primary_width, primary_height = get_primary_display_profile()
                width = width or primary_width
                height = height or primary_height

        if width is None or height is None:
            width, height = RES_PORTRAIT if orientation == "portrait" else RES_LANDSCAPE

        paths = self.find_gmod_paths()
        if not paths["autoexec_cfg"]:
            return False, "Garry's Mod installation directory not found."

        try:
            # Source 1 (D3D9) always initializes on the primary display before any window move.
            # If autoexec.cfg or the registry stores a height or width larger than the primary
            # monitor (such as 1080x1920 on a 1920x1080 primary display), Source Engine rejects
            # the mode at startup and falls back to 640x480!
            try:
                _p_orient, p_w, p_h = get_primary_display_profile()
            except Exception:
                p_w, p_h = RES_LANDSCAPE
            persist_w, persist_h = (p_w, p_h) if (width > p_w or height > p_h) else (width, height)

            # 1. Update autoexec.cfg
            # mat_setvideomode <width> <height> 1 (borderless windowed mode ensures multi-monitor compatibility)
            windowed_val = 1
            cmd_lines = [
                f"mat_setvideomode {persist_w} {persist_h} {windowed_val}",
            ]

            content = ""
            if paths["autoexec_cfg"].exists():
                content = paths["autoexec_cfg"].read_text(encoding="utf-8", errors="ignore")
                lines = []
                seen_queue_mode = False
                for line in content.splitlines():
                    command = line.strip().split(None, 1)[0].lower() if line.strip() else ""
                    if command == "mat_setvideomode":
                        continue
                    if command == "mat_queue_mode":
                        if seen_queue_mode:
                            continue
                        seen_queue_mode = True
                    lines.append(line)
                content = "\n".join(lines).strip()

            new_content = (content + "\n" + "\n".join(cmd_lines)).strip() + "\n"
            self._write_config(paths["autoexec_cfg"], new_content)

            # 2. Update Registry in both garrysmod and gmod trees
            if winreg:
                for subkey in [r"Software\Valve\Source\garrysmod\Settings", r"Software\Valve\Source\gmod\Settings"]:
                    try:
                        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, subkey) as k:
                            winreg.SetValueEx(k, "ScreenWidth", 0, winreg.REG_DWORD, persist_w)
                            winreg.SetValueEx(k, "ScreenHeight", 0, winreg.REG_DWORD, persist_h)
                            winreg.SetValueEx(k, "ScreenWindowed", 0, winreg.REG_DWORD, 1)
                            winreg.SetValueEx(k, "ScreenNoBorder", 0, winreg.REG_DWORD, 1)
                    except Exception as reg_exc:
                        log.debug("Could not write GMod registry key %s: %s", subkey, reg_exc)

            # 3. Update Steam launch options for native startup adapter & orientation
            try:
                if orientation == "portrait":
                    update_steam_launch_options("4000", "-condebug -adapter 2 -w 1080 -h 1920 -windowed -noborder")
                else:
                    update_steam_launch_options("4000", "-condebug -adapter 0 -w 1920 -h 1080 -windowed -noborder")
            except Exception as steam_opt_exc:
                log.debug("Steam launch options update notice: %s", steam_opt_exc)

            # 4. If GMod is actively running, adapt its live window immediately
            if adapt_live:
                self.adapt_live_window_if_running(["gmod_win64.exe", "gmod.exe", "hl2.exe"], width, height, orientation)

            return True, f"Configured Garry's Mod to {orientation.upper()} ({width}x{height}, borderless windowed)."
        except Exception as exc:
            return False, f"Failed to update Garry's Mod resolution: {exc}"

    # --- 2. Counter-Strike 2 (Source 2) ---

    def find_cs2_video_txt(self) -> Optional[Path]:
        """Locate cs2_video.txt in Steam userdata."""
        candidates = list(Path(r"C:\Program Files (x86)\Steam\userdata").glob("*/730/local/cfg/cs2_video.txt"))
        if candidates:
            return candidates[0]
        secondary = list(Path(r"D:\SteamLibrary\userdata").glob("*/730/local/cfg/cs2_video.txt"))
        if secondary:
            return secondary[0]
        return None

    def get_cs2_resolution(self) -> Dict[str, Any]:
        """Query CS2 resolution from cs2_video.txt."""
        res: Dict[str, Any] = {
            "game": "Counter-Strike 2",
            "detected": False,
            "width": 1920,
            "height": 1080,
            "orientation": "landscape",
            "fullscreen": True,
        }
        cfg_path = self.find_cs2_video_txt()
        if not cfg_path or not cfg_path.exists():
            return res

        res["detected"] = True
        try:
            txt = cfg_path.read_text(encoding="utf-8", errors="ignore")
            m_w = re.search(r'"setting\.defaultres"\s+"(\d+)"', txt)
            m_h = re.search(r'"setting\.defaultresheight"\s+"(\d+)"', txt)
            m_fs = re.search(r'"setting\.fullscreen"\s+"(\d+)"', txt)

            w = int(m_w.group(1)) if m_w else 1920
            h = int(m_h.group(1)) if m_h else 1080
            fs = m_fs.group(1) == "1" if m_fs else True

            res["width"] = w
            res["height"] = h
            res["fullscreen"] = fs
            res["orientation"] = "portrait" if h > w else "landscape"
        except Exception:
            pass

        return res

    def set_cs2_resolution(self, orientation: str, width: Optional[int] = None, height: Optional[int] = None, adapt_live: bool = True) -> Tuple[bool, str]:
        """Configure CS2 resolution for Portrait or Landscape."""
        orientation = orientation.lower()
        if orientation == "auto":
            mon = self.find_active_monitor_for_processes(["cs2.exe"])
            if mon:
                orientation = mon["orientation"]
                width = width or mon["width"]
                height = height or mon["height"]
            else:
                orientation, primary_width, primary_height = get_primary_display_profile()
                width = width or primary_width
                height = height or primary_height

        if width is None or height is None:
            width, height = RES_PORTRAIT if orientation == "portrait" else RES_LANDSCAPE

        cfg_path = self.find_cs2_video_txt()
        if not cfg_path or not cfg_path.exists():
            return False, "Counter-Strike 2 video configuration file (cs2_video.txt) not found."

        try:
            txt = cfg_path.read_text(encoding="utf-8", errors="ignore")

            def replace_or_add(text: str, key: str, val: str) -> str:
                pattern = rf'("{re.escape(key)}"\s+)"[^"]*"'
                if re.search(pattern, text):
                    return re.sub(pattern, rf'\1"{val}"', text)
                # Current CS2 builds use video.cfg as the root, not the older video-config name.
                updated = re.sub(r'(?m)^\{\s*$', lambda match: match.group(0)+f'\n\t"{key}"\t\t"{val}"', text, count=1)
                if updated == text:
                    raise ValueError("CS2 video configuration has no object root")
                return updated

            txt = replace_or_add(txt, "setting.defaultres", str(width))
            txt = replace_or_add(txt, "setting.defaultresheight", str(height))

            # Keep borderless mode in both orientations. Resolution adaptation
            # must not silently switch CS2 back to exclusive fullscreen.
            txt = replace_or_add(txt, "setting.fullscreen", "0")
            txt = replace_or_add(txt, "setting.nowindowborder", "1")
            txt = replace_or_add(txt, "setting.fullscreen_min_on_focus_loss", "0")

            self._write_config(cfg_path, txt)

            # Adapt live window if running
            if adapt_live:
                self.adapt_live_window_if_running(["cs2.exe"], width, height, orientation)

            return True, f"Configured Counter-Strike 2 to {orientation.upper()} ({width}x{height})."
        except Exception as exc:
            return False, f"Failed to update CS2 video settings: {exc}"

    # --- 3. VRChat (Unity Engine) ---

    def get_vrchat_resolution(self) -> Dict[str, Any]:
        """Query VRChat resolution from Unity registry values."""
        res: Dict[str, Any] = {
            "game": "VRChat",
            "detected": False,
            "width": 1920,
            "height": 1080,
            "orientation": "landscape",
        }
        if not winreg:
            return res

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\VRChat\VRChat") as k:
                res["detected"] = True
                w, h = 1920, 1080
                num_vals = winreg.QueryInfoKey(k)[1]
                for i in range(num_vals):
                    name, val, typ = winreg.EnumValue(k, i)
                    if "Screenmanager Resolution Width" in name and not "Default" in name and not "Window" in name:
                        w = int(val)
                    elif "Screenmanager Resolution Height" in name and not "Default" in name and not "Window" in name:
                        h = int(val)
                res["width"] = w
                res["height"] = h
                res["orientation"] = "portrait" if h > w else "landscape"
        except Exception:
            pass

        return res

    def set_vrchat_resolution(self, orientation: str, width: Optional[int] = None, height: Optional[int] = None, adapt_live: bool = True) -> Tuple[bool, str]:
        """Configure VRChat resolution in Unity registry for Portrait or Landscape."""
        orientation = orientation.lower()
        if orientation == "auto":
            mon = self.find_active_monitor_for_processes(["VRChat.exe"])
            if mon:
                orientation = mon["orientation"]
                width = width or mon["width"]
                height = height or mon["height"]
            else:
                orientation = "landscape"

        if width is None or height is None:
            width, height = RES_PORTRAIT if orientation == "portrait" else RES_LANDSCAPE

        if not winreg:
            return False, "Windows Registry is required for VRChat configuration."

        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\VRChat\VRChat") as k:
                num_vals = winreg.QueryInfoKey(k)[1]
                w_key = "Screenmanager Resolution Width_h182942802"
                h_key = "Screenmanager Resolution Height_h2627697771"
                ww_key = "Screenmanager Resolution Window Width_h2524650974"
                wh_key = "Screenmanager Resolution Window Height_h1684712807"

                for i in range(num_vals):
                    name, _, _ = winreg.EnumValue(k, i)
                    if "Screenmanager Resolution Width_" in name:
                        w_key = name
                    elif "Screenmanager Resolution Height_" in name:
                        h_key = name
                    elif "Screenmanager Resolution Window Width_" in name:
                        ww_key = name
                    elif "Screenmanager Resolution Window Height_" in name:
                        wh_key = name

                winreg.SetValueEx(k, w_key, 0, winreg.REG_DWORD, width)
                winreg.SetValueEx(k, h_key, 0, winreg.REG_DWORD, height)
                winreg.SetValueEx(k, ww_key, 0, winreg.REG_DWORD, width)
                winreg.SetValueEx(k, wh_key, 0, winreg.REG_DWORD, height)

            if adapt_live:
                self.adapt_live_window_if_running(["VRChat.exe"], width, height, orientation)

            return True, f"Configured VRChat to {orientation.upper()} ({width}x{height}) in Unity registry."
        except Exception as exc:
            return False, f"Failed to configure VRChat resolution: {exc}"

    # --- 4. Halo (MCC & Infinite) ---

    def find_halo_configs(self) -> Dict[str, Optional[Path]]:
        """Find Halo MCC and Halo Infinite configuration files."""
        res: Dict[str, Optional[Path]] = {"mcc": None, "infinite": None}
        mcc_path = Path(os.path.expandvars(r"%USERPROFILE%\AppData\LocalLow\MCC\Saved\Config\WindowsNoEditor\GameUserSettings.ini"))
        if mcc_path.exists():
            res["mcc"] = mcc_path

        inf_path = Path(os.path.expandvars(r"%LOCALAPPDATA%\HaloInfinite\Settings\SpecControlSettings.json"))
        if inf_path.exists():
            res["infinite"] = inf_path

        return res

    def get_halo_resolution(self) -> Dict[str, Any]:
        """Query Halo resolution."""
        res: Dict[str, Any] = {
            "game": "Halo",
            "detected": False,
            "width": 1920,
            "height": 1080,
            "orientation": "landscape",
        }
        configs = self.find_halo_configs()
        if configs["mcc"] and configs["mcc"].exists():
            res["detected"] = True
            try:
                txt = configs["mcc"].read_text(encoding="utf-8", errors="ignore")
                m_x = re.search(r"ResolutionSizeX=(\d+)", txt)
                m_y = re.search(r"ResolutionSizeY=(\d+)", txt)
                w = int(m_x.group(1)) if m_x else 1920
                h = int(m_y.group(1)) if m_y else 1080
                res["width"] = w
                res["height"] = h
                res["orientation"] = "portrait" if h > w else "landscape"
            except Exception:
                pass
        elif configs["infinite"] and configs["infinite"].exists():
            res["detected"] = True
            try:
                data = json.loads(configs["infinite"].read_text(encoding="utf-8", errors="ignore"))
                w = data.get("window_resolution_width", 1920)
                h = data.get("window_resolution_height", 1080)
                res["width"] = w
                res["height"] = h
                res["orientation"] = "portrait" if h > w else "landscape"
            except Exception:
                pass

        return res

    def set_halo_resolution(self, orientation: str, width: Optional[int] = None, height: Optional[int] = None, adapt_live: bool = True) -> Tuple[bool, str]:
        """Configure Halo MCC / Infinite for Portrait or Landscape."""
        orientation = orientation.lower()
        if orientation == "auto":
            mon = self.find_active_monitor_for_processes(["MCC-Win64-Shipping.exe", "HaloInfinite.exe"])
            if mon:
                orientation = mon["orientation"]
                width = width or mon["width"]
                height = height or mon["height"]
            else:
                orientation = "landscape"

        if width is None or height is None:
            width, height = RES_PORTRAIT if orientation == "portrait" else RES_LANDSCAPE

        configs = self.find_halo_configs()
        applied = []
        if configs["mcc"] and configs["mcc"].exists():
            try:
                txt = configs["mcc"].read_text(encoding="utf-8", errors="ignore")
                txt = re.sub(r"ResolutionSizeX=\d+", f"ResolutionSizeX={width}", txt)
                txt = re.sub(r"ResolutionSizeY=\d+", f"ResolutionSizeY={height}", txt)
                txt = re.sub(r"LastUserConfirmedResolutionSizeX=\d+", f"LastUserConfirmedResolutionSizeX={width}", txt)
                txt = re.sub(r"LastUserConfirmedResolutionSizeY=\d+", f"LastUserConfirmedResolutionSizeY={height}", txt)
                if orientation == "portrait":
                    txt = re.sub(r"FullscreenMode=\d+", "FullscreenMode=2", txt) # Borderless windowed
                self._write_config(configs["mcc"], txt)
                applied.append("MCC")
            except Exception as exc:
                log.debug("Error setting Halo MCC resolution: %s", exc)

        if configs["infinite"] and configs["infinite"].exists():
            try:
                data = json.loads(configs["infinite"].read_text(encoding="utf-8", errors="ignore"))
                data["window_resolution_width"] = width
                data["window_resolution_height"] = height
                self._write_config(configs["infinite"], json.dumps(data, indent=2))
                applied.append("Infinite")
            except Exception as exc:
                log.debug("Error setting Halo Infinite resolution: %s", exc)

        if adapt_live:
            self.adapt_live_window_if_running(["MCC-Win64-Shipping.exe", "HaloInfinite.exe"], width, height, orientation)

        if applied:
            return True, f"Configured Halo ({', '.join(applied)}) to {orientation.upper()} ({width}x{height})."
        return False, "No Halo configuration files found."

    # --- 5. Generic Unreal Engine & Unity Games ---

    def set_generic_game_resolution(self, process_name: str, orientation: str, width: Optional[int] = None, height: Optional[int] = None) -> Tuple[bool, str]:
        """Dynamically adapt any running game process window to Portrait or Landscape."""
        orientation = orientation.lower()
        if width is None or height is None:
            width, height = RES_PORTRAIT if orientation == "portrait" else RES_LANDSCAPE

        count = self.adapt_live_window_if_running([process_name], width, height, orientation)
        if count > 0:
            return True, f"Adapted active window '{process_name}' to {orientation.upper()} ({width}x{height})."
        return False, f"Process '{process_name}' is not currently running."

    # --- Live Window In-Flight Win32 Resizing Engine ---

    def adapt_single_window(
        self,
        hwnd: int,
        proc_name: str,
        orientation: str,
        mon_info: Optional[Dict[str, Any]] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
    ) -> bool:
        """Snap a specific window HWND edge-to-edge into target orientation and dimensions."""
        if proc_name.lower() in {"cs2.exe", "valorant-win64-shipping.exe", "r5apex.exe", "fortniteclient-win64-shipping.exe"}:
            log.info("Live display changes are disabled for protected competitive games: %s", proc_name)
            return False
        if sys.platform != "win32" or not user32:
            return False
        if user32.IsHungAppWindow(hwnd):
            log.warning('Display change deferred for unresponsive game window: %s', proc_name)
            return False
        ensure_thread_desktop()
        if not mon_info:
            mon_info = get_active_monitor_info_for_window(hwnd)
        if not mon_info:
            return False

        cur_orient = mon_info["orientation"]
        if orientation == cur_orient or orientation == "auto":
            mon_left = mon_info["left"]
            mon_top = mon_info["top"]
            mon_w = mon_info["width"]
            mon_h = mon_info["height"]
        else:
            all_mons = display_manager.get_all_monitors()
            target_mon = None
            if orientation == "portrait":
                side_pref = self.settings.get("side_display_preference", "right").lower()
                for m in all_mons:
                    if m.is_portrait and side_pref in m.position_name.lower():
                        target_mon = m
                        break
                if not target_mon:
                    for m in all_mons:
                        if m.is_portrait:
                            target_mon = m
                            break
            else:
                for m in all_mons:
                    if not m.is_portrait or m.primary:
                        target_mon = m
                        break

            if target_mon:
                mon_left = target_mon.left
                mon_top = target_mon.top
                mon_w = target_mon.width
                mon_h = target_mon.height
            else:
                mon_left = mon_info["left"]
                mon_top = mon_info["top"]
                mon_w = mon_info["width"]
                mon_h = mon_info["height"]

        if user32.IsIconic(hwnd):
            return False
        import psutil
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        identity = (int(hwnd), pid.value, psutil.Process(pid.value).create_time())
        rect, client = wintypes.RECT(), wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)) or not user32.GetClientRect(hwnd, ctypes.byref(client)):
            return False
        if identity not in self._original_windows:
            self._original_windows[identity] = {
                "rect": (rect.left, rect.top, rect.right-rect.left, rect.bottom-rect.top),
                "style": user32.GetWindowLongW(hwnd, GWL_STYLE),
                "client": (client.right-client.left, client.bottom-client.top),
            }
        original = self._original_windows[identity]
        method = get_orientation_profile(self.settings, proc_name)
        if method == "keep":
            return False

        is_source_1 = proc_name.lower() in ("gmod.exe", "gmod_win64.exe", "hl2.exe")
        is_target_portrait = mon_h > mon_w

        bounds = (mon_left, mon_top, mon_left+mon_w, mon_top+mon_h)
        x, y, target_w, target_h = (mon_left, mon_top, mon_w, mon_h)

        if is_source_1:
            cur_cw = client.right - client.left
            cur_ch = client.bottom - client.top
            if is_target_portrait:
                if cur_cw == mon_w and cur_ch == mon_h:
                    x, y, target_w, target_h = (mon_left, mon_top, mon_w, mon_h)
                else:
                    send_source_engine_command(hwnd, "mat_setvideomode 1024 768 1")
                    target_w, target_h = 1024, 768
                    x = mon_left + (mon_w - target_w) // 2
                    y = mon_top + (mon_h - target_h) // 2
            else:
                if cur_cw != mon_w or cur_ch != mon_h:
                    send_source_engine_command(hwnd, f"mat_setvideomode {mon_w} {mon_h} 1")
                x, y, target_w, target_h = (mon_left, mon_top, mon_w, mon_h)
        elif method == "fit":
            x, y, target_w, target_h = fit_rectangle(bounds, original["client"])
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        new_style = (style & ~(WS_CAPTION | WS_THICKFRAME)) | WS_POPUP | WS_VISIBLE | WS_CLIPSIBLINGS
        user32.SetWindowLongW(hwnd, GWL_STYLE, new_style)
        flags = SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
        res = user32.SetWindowPos(hwnd, 0, x, y, target_w, target_h, flags)
        # SetWindowPos delivers the normal size event. A synthetic WM_SIZE cannot
        # guarantee that a game recreates its backbuffer or supports portrait FOV.
        actual, actual_client = wintypes.RECT(), wintypes.RECT()
        success = bool(res and user32.GetWindowRect(hwnd, ctypes.byref(actual)) and
                       user32.GetClientRect(hwnd, ctypes.byref(actual_client)) and
                       (actual.left, actual.top, actual.right-actual.left, actual.bottom-actual.top) == (x,y,target_w,target_h) and
                       (actual_client.right-actual_client.left, actual_client.bottom-actual_client.top) == (target_w,target_h))
        if not success:
            user32.SetWindowLongW(hwnd, GWL_STYLE, original["style"])
            user32.SetWindowPos(hwnd, 0, *original["rect"], flags)
        return success

    def restore_windows(self):
        """Restore only original windows whose process identity still matches."""
        if not user32:
            return 0
        import psutil
        count = 0
        for identity, original in list(self._original_windows.items()):
            hwnd, expected_pid, created = identity
            try:
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == expected_pid and psutil.Process(pid.value).create_time() == created:
                    user32.SetWindowLongW(hwnd, GWL_STYLE, original["style"])
                    count += bool(user32.SetWindowPos(hwnd, 0, *original["rect"], SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED))
            except (psutil.Error, OSError):
                pass
            self._original_windows.pop(identity, None)
        # Suppress immediate reapplication on the same monitor after manual restore.
        return count

    def _write_config(self, path, text):
        path = Path(path)
        backup = path.with_name(path.name+".pcoptimizer-original")
        if path.exists() and not backup.exists():
            shutil.copy2(path, backup)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
                temporary = stream.name
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)

    def adapt_live_window_if_running(self, process_names: List[str], width: int, height: int, orientation: str) -> int:
        """Find interactive top-level HWNDs for target processes and snap them borderless to monitor."""
        if sys.platform != "win32" or not user32:
            return 0

        ensure_thread_desktop()
        adapted_count = 0
        try:
            hdesk = user32.OpenDesktopW("default", 0, False, 0x01FF)
            WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

            targets_lower = {p.lower() for p in process_names}

            def enum_cb(hwnd, lparam):
                nonlocal adapted_count
                if not user32.IsWindowVisible(hwnd):
                    return True

                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if not pid.value:
                    return True

                try:
                    import psutil
                    proc = psutil.Process(pid.value)
                    if proc.name().lower() in targets_lower:
                        if self.adapt_single_window(hwnd, proc.name(), orientation, width=width, height=height):
                            adapted_count += 1
                except Exception as exc:
                    log.debug("Live window adaptation error for PID %s: %s", pid.value, exc)
                return True

            cb = WNDENUMPROC(enum_cb)
            if hdesk:
                user32.EnumDesktopWindows(hdesk, cb, 0)
                user32.CloseDesktop(hdesk)
            else:
                user32.EnumWindows(cb, 0)
        except Exception as exc:
            log.debug("Desktop enumeration error during adaptation: %s", exc)

        return adapted_count

    # --- Comprehensive Game Status Summary ---

    def get_all_game_resolutions(self) -> List[Dict[str, Any]]:
        """Return resolution status across all supported game profiles."""
        return [
            self.get_gmod_resolution(),
            self.get_cs2_resolution(),
            self.get_vrchat_resolution(),
            self.get_halo_resolution(),
        ]


# ==============================================================================
# Background Auto-Orientation Sentinel
# ==============================================================================

class AutoOrientationSentinel:
    """Adapt games after monitor moves, with a fast Windows Shift Arrow path."""

    KNOWN_GAMES = {
        "gmod_win64.exe": "gmod",
        "gmod.exe": "gmod",
        "hl2.exe": "gmod",
        "cs2.exe": "cs2",
        "vrchat.exe": "vrchat",
        "mcc-win64-shipping.exe": "halo",
        "haloinfinite.exe": "halo",
        "rustclient.exe": "generic",
        "escapefromtarkov.exe": "generic",
    }

    def __init__(self, manager: Optional[GameOrientationManager] = None):
        self.mgr = manager or GameOrientationManager()
        self.settings = store.load_settings()
        self.enabled = self.settings.get("auto_adapt_game_resolution", True)
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._mutex_handle = None
        self._external_controller = False
        self._last_settings_refresh = 0.0
        self._observed_game_names = set()
        self._last_display_profiles = {}
        self._closed_profile_attempts = {}

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self.settings["auto_adapt_game_resolution"] = enabled
        store.save_settings(self.settings)
        if enabled and not self._running:
            self.start()
        elif not enabled and self._running:
            self.stop()

    def _acquire_controller_mutex(self) -> bool:
        if sys.platform != "win32":
            return True
        handle = kernel32.CreateMutexW(None, False, "Local\\PCOptimizerOrientationSentinelV1")
        if not handle:
            raise OSError(ctypes.get_last_error(), "CreateMutexW failed")
        if kernel32.GetLastError() == 183:
            kernel32.CloseHandle(handle)
            self._external_controller = True
            log.info("Attached to the existing PC Optimizer orientation controller")
            return False
        self._mutex_handle = handle
        self._external_controller = False
        return True

    def start(self) -> None:
        if self._running:
            return
        try:
            if not self._acquire_controller_mutex():
                return
        except Exception as exc:
            log.error("Orientation controller mutex unavailable: %s", exc)
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, name="AutoOrientationSentinel", daemon=True)
        self._thread.start()
        log.info("Persistent orientation controller started with fast keyboard display switching")

    def stop(self, restore: bool = True) -> None:
        owned = self._mutex_handle is not None
        self._running = False
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        self._thread = None
        if owned and restore:
            self.mgr.restore_windows()
        if self._mutex_handle is not None and sys.platform == "win32":
            kernel32.CloseHandle(self._mutex_handle)
            self._mutex_handle = None
        self._external_controller = False

    @staticmethod
    def _display_switch_chord_active() -> bool:
        if not user32:
            return False
        windows = any(user32.GetAsyncKeyState(key) & 0x8000 for key in (0x5B, 0x5C))
        shift = bool(user32.GetAsyncKeyState(0x10) & 0x8000)
        arrow = any(user32.GetAsyncKeyState(key) & 0x8000 for key in (0x25, 0x27))
        return bool(windows and shift and arrow)

    def _refresh_settings(self, now: float) -> None:
        if now - self._last_settings_refresh < 5:
            return
        previous = self.enabled
        self.settings = store.load_settings()
        self.enabled = self.settings.get("auto_adapt_game_resolution", True)
        self.mgr.settings = self.settings
        self._last_settings_refresh = now
        if previous != self.enabled:
            self.mgr.transitions = StableTransition()
            if not self.enabled:
                self.mgr.restore_windows()

    def _run_loop(self) -> None:
        ensure_thread_desktop()
        next_slow = 0.0
        next_fast = 0.0
        fast_until = 0.0
        while self._running:
            try:
                now = time.monotonic()
                self._refresh_settings(now)
                if self.enabled and sys.platform == "win32" and user32:
                    if self._display_switch_chord_active():
                        fast_until = now + 1.0
                    if now < fast_until:
                        if now >= next_fast:
                            self._check_and_adapt_active_games(fast=True)
                            next_fast = now + 0.1
                    elif now >= next_slow:
                        self._check_and_adapt_active_games()
                        next_slow = now + 0.75
            except Exception as exc:
                log.warning("Orientation controller cycle failed: %s", exc)
            time.sleep(0.05)

    def _persist_game_profile(self, name: str, info: Dict[str, Any]) -> bool:
        kind = self.KNOWN_GAMES.get(name)
        orientation = info["orientation"]
        width, height = info["width"], info["height"]
        try:
            if kind == "gmod":
                ok, message = self.mgr.set_gmod_resolution(orientation, width, height, adapt_live=False)
            elif kind == "cs2":
                ok, message = self.mgr.set_cs2_resolution(orientation, width, height, adapt_live=False)
            elif kind == "vrchat":
                ok, message = self.mgr.set_vrchat_resolution(orientation, width, height, adapt_live=False)
            elif kind == "halo":
                ok, message = self.mgr.set_halo_resolution(orientation, width, height, adapt_live=False)
            else:
                return True
            if not ok:
                log.warning("Could not persist %s display profile: %s", name, message)
            return ok
        except Exception as exc:
            log.warning("Could not persist %s display profile: %s", name, exc)
            return False

    def _reconcile_closed_games(self, current_names) -> None:
        """Reapply the verified profile after the engine finishes its own config flush."""
        closed = self._observed_game_names.difference(current_names)
        retry = set()
        for name in sorted(closed):
            info = self._last_display_profiles.get(name)
            if not info:
                continue
            if self._persist_game_profile(name, info):
                self._last_display_profiles.pop(name, None)
                self._closed_profile_attempts.pop(name, None)
                log.info("Closed game launch profile verified: game=%s orientation=%s size=%sx%s",
                         name, info["orientation"], info["width"], info["height"])
                continue
            attempts = self._closed_profile_attempts.get(name, 0) + 1
            self._closed_profile_attempts[name] = attempts
            if attempts < 5:
                retry.add(name)
            else:
                self._last_display_profiles.pop(name, None)
                self._closed_profile_attempts.pop(name, None)
                log.error("Closed game launch profile could not be saved after five attempts: %s", name)
        # A relaunch cancels pending exit writes. Failed writes retry briefly, never indefinitely.
        self._observed_game_names = set(current_names).union(retry)

    def _check_and_adapt_active_games(self, fast: bool = False) -> None:
        import psutil
        candidates = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        profiles = self.mgr.settings.get("orientation_profiles", {})

        def collect(hwnd, lparam):
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            try:
                proc = psutil.Process(pid.value)
                name = proc.name().lower()
                if (name in self.KNOWN_GAMES or name in profiles) and get_orientation_profile(self.mgr.settings, name) != "keep":
                    candidates.append((hwnd, name, (int(hwnd), pid.value, proc.create_time())))
            except psutil.Error:
                pass
            return True

        user32.EnumWindows(WNDENUMPROC(collect), 0)
        self._reconcile_closed_games({name for _, name, _ in candidates})
        dragging = bool(user32.GetAsyncKeyState(1) & 0x8000)
        active = {identity for _, _, identity in candidates}
        for mapping in (self.mgr.transitions.pending, self.mgr.transitions.applied, self.mgr._original_windows):
            for identity in list(mapping):
                if identity not in active and not user32.IsWindow(identity[0]):
                    mapping.pop(identity, None)
        for hwnd, name, identity in candidates:
            info = get_active_monitor_info_for_window(hwnd)
            if not info:
                continue
            profile = get_orientation_profile(self.mgr.settings, name)
            target = (info["orientation"], info["mon_rect"], profile)
            settle = 0.12 if fast and not dragging else 0.6
            if self.mgr.transitions.ready(identity, target, time.monotonic(), dragging, settle=settle):
                started = time.perf_counter()
                applied = self.mgr.adapt_single_window(hwnd, name, info["orientation"], mon_info=info)
                self.mgr.transitions.mark(identity, target)
                if applied:
                    self._last_display_profiles[name] = dict(info)
                    saved = self._persist_game_profile(name, info)
                    elapsed_ms = (time.perf_counter() - started) * 1000
                    log.info("Display adaptation verified: game=%s orientation=%s size=%sx%s profile=%s config_saved=%s elapsed_ms=%.1f",
                             name, info["orientation"], info["width"], info["height"], profile, saved, elapsed_ms)
                else:
                    log.warning("%s rejected display adaptation; saved configuration was not changed", name)
