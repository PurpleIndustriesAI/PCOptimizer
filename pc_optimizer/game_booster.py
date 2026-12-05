"""Game-aware scheduling with reversible priorities and security boundaries.

Games receive AboveNormal CPU scheduling and normal memory priority 5;
only eligible AI workers receive BelowNormal CPU scheduling and priority 2.
UAC, security, streaming, remote-access and Windows processes are never demoted.
Windows controls page residency. Working-set relief is bounded and logged.
"""

import ctypes
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import psutil

from . import __version__, low_level, store
from . import interactive_apps
from .background_performance import BackgroundPerformanceManager
from .launcher_warmup import LauncherWarmup
from .network_priority import NetworkPriorityManager
from .cpu_game_profile import CpuGameProfile
from .game_cpu_policy import GMOD_IMAGES, is_game_browser_helper, game_first_priorities, capped_background_priority
from .game_core_guard import GameCoreGuard
from .gpu_tuning import TuningGovernor
from .ue_presets import UePresets
from .optimization_ledger import OptimizationLedger

log = logging.getLogger(__name__)

# Known game executable names across Steam, Riot, Epic, Xbox, and standalone titles
KNOWN_GAME_NAMES = {
    "rustclient.exe", "rust.exe",
    "cs2.exe", "csgo.exe", "csgo_legacy_app.exe",
    "valorant-win64-shipping.exe", "valorant.exe",
    "league of legends.exe", "tftclient-win64-shipping.exe",
    "htgame.exe", "nteglobalgame.exe",
    "abioticfactor-win64-shipping.exe",
    "enginefall-win64-shipping.exe", "themound-win64-shipping.exe",
    "gmod.exe", "gmod_win64.exe", "hl2.exe", "vrchat.exe",
    "overwatch.exe", "r5apex.exe",
    "fortniteclient-win64-shipping.exe", "deadlock.exe", "dota2.exe",
    "destiny2.exe", "rainbowsix.exe", "rainbowsix_vulkan.exe", "rocketleague.exe", "gta5.exe",
    "start_protected_game.exe",
    "escapefromtarkov.exe", "escapefromtarkov_be.exe", "eft.exe",
    "reach renaissance.exe", "project-reclaimer-client-v0.9.23.exe", "project-reclaimer-client-v0.10.1.exe", "mcc-win64-shipping.exe",
}

# General patterns matching modern game engines and versioned Project Reclaimer clients
GAME_NAME_PATTERN = re.compile(r"^(?:[a-z0-9_-]+-win(64|32)-shipping|project-reclaimer-client[a-z0-9._-]*)\.exe$", re.IGNORECASE)

# Game library directory prefixes
GAME_DIRECTORY_ROOTS = [
    r"D:\SteamLibrary\steamapps\common",
    r"F:\SteamLibrary\steamapps\common",
    r"C:\Program Files (x86)\Steam\steamapps\common",
    r"C:\SteamLibrary\steamapps\common",
    r"D:\Riot Games",
    r"C:\Riot Games",
    r"G:\Riot Games",
    r"D:\Neverness To Everness",
    r"D:\XboxGames",
    r"C:\XboxGames",
    r"D:\Epic Games",
    r"C:\Program Files\Epic Games",
    r"C:\Battlestate Games",
    r"D:\Battlestate Games",
    r"E:\Battlestate Games",
    r"C:\BsgLauncher",
    r"D:\BsgLauncher",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\ReachRenaissance"),
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\ProjectReclaimer"),
    r"D:\GameData",
    r"C:\GameData",
    r"D:\Games",
    r"C:\Games",
]

# Essential OS kernel processes that must NEVER be touched (Windows kernel crashes or rejects)
# Empty background working sets at game start only when RAM is genuinely short.
START_RELIEF_CRITICAL_FREE_GB = 1.5

KERNEL_CRITICAL = {
    "system", "system idle process", "idle", "registry", "memory compression", "memcompression",
    "csrss.exe", "smss.exe", "wininit.exe", "services.exe", "svchost.exe",
    "winlogon.exe", "lsass.exe", "audiodg.exe", "defendersessionhelper.exe",
    "mpdefendercoreservice.exe", "nissrv.exe", "defenderaiplatformhost.exe",
}

# Game launchers & CEF web helpers that are NOT games themselves (must be flushed to pagefile)
LAUNCHER_NAMES = {
    "steam.exe", "steamwebhelper.exe", "steamservice.exe",
    "riotclientservices.exe", "riotclientux.exe", "riotclientcrashhandler.exe",
    "epicgameslauncher.exe", "epicwebhelper.exe",
    "galaxyclient.exe", "battle.net.exe", "agent.exe",
    "bsglauncher.exe", "battlestategames.exe", "bsg.exe", "bsglauncher.service.exe",
}

# Processes a running game calls synchronously. Steam Voice reads the mic through steam.exe every frame,
# so steam.exe runs at the game's priority while a game runs (priority inversion fix, 29 Oct 2026).
GAME_IPC_PARTNERS = {"steam.exe", "menu-overlay.exe", "rr-voice.exe", "rr-browser.exe", "rr-master.exe", "host-probe.exe"}

# Launchers whose user interaction triggers pre-game paging clearance
LAUNCHER_INTERACTION_NAMES = {
    "steam.exe", "steamwebhelper.exe",
    "riotclientservices.exe", "riotclientux.exe",
    "epicgameslauncher.exe", "epicwebhelper.exe",
    "battle.net.exe", "galaxyclient.exe", "eadesktop.exe", "origin.exe",
    "bsglauncher.exe", "battlestategames.exe", "bsg.exe",
}


_PRIVATE_USER32 = None
_PRIVATE_KERNEL32 = None


def _get_private_user32():
    global _PRIVATE_USER32
    if _PRIVATE_USER32 is None and sys.platform == "win32":
        from ctypes import wintypes as wt
        dll = ctypes.WinDLL("user32", use_last_error=True)
        dll.GetForegroundWindow.argtypes = []
        dll.GetForegroundWindow.restype = wt.HWND
        dll.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        dll.GetWindowThreadProcessId.restype = wt.DWORD
        dll.IsWindowVisible.argtypes = [wt.HWND]
        dll.IsWindowVisible.restype = wt.BOOL
        dll.EnumWindows.argtypes = [ctypes.c_void_p, wt.LPARAM]
        dll.EnumWindows.restype = wt.BOOL
        dll.SendMessageTimeoutW.argtypes = [
            wt.HWND, wt.UINT, wt.WPARAM, ctypes.c_wchar_p, wt.UINT, wt.UINT, ctypes.POINTER(wt.DWORD)
        ]
        dll.SendMessageTimeoutW.restype = ctypes.c_ssize_t
        _PRIVATE_USER32 = dll
    return _PRIVATE_USER32


def _get_private_kernel32():
    global _PRIVATE_KERNEL32
    if _PRIVATE_KERNEL32 is None and sys.platform == "win32":
        from ctypes import wintypes as wt
        dll = ctypes.WinDLL("kernel32", use_last_error=True)
        dll.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
        dll.CreateMutexW.restype = wt.HANDLE
        dll.CloseHandle.argtypes = [wt.HANDLE]
        dll.CloseHandle.restype = wt.BOOL
        dll.GetLastError.argtypes = []
        dll.GetLastError.restype = wt.DWORD
        _PRIVATE_KERNEL32 = dll
    return _PRIVATE_KERNEL32


def get_foreground_process_name() -> str:
    """Safely query the process name owning the current foreground window."""
    if sys.platform != "win32":
        return ""
    try:
        from ctypes import wintypes as wt
        user32 = _get_private_user32()
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        return psutil.Process(pid.value).name().lower()
    except Exception:
        return ""

# Interactive agents and their helper trees stay responsive, including while a game runs.
# AboveNormal (not High) avoids starving the game or synchronous audio/input work.
AGENT_RELIABILITY_NAMES = {
    "kimi.exe", "kimi-desktop.exe", "kimi-webbridge.exe",
    "claude.exe", "claude code.exe", "codex.exe",
    "antigravity.exe", "agy.exe",
}
AGENT_RELIABILITY_PATH_MARKERS = (
    "\\programs\\kimi\\", "\\kimi-desktop\\", "\\openai\\codex\\",
    "\\programs\\claude\\", "\\anthropic\\claude\\", "\\antigravity\\",
)

SINGLE_INSTANCE_GAME_PREFIXES = (
    "project-reclaimer-client",
    "reach renaissance",
    "gmod",
    "hl2",
    "mcc-win64-shipping",
    "cs2",
    "valorant",
)


def _single_instance_group_key(name: str) -> Optional[str]:
    stem = Path(name or "").stem.lower()
    for prefix in SINGLE_INSTANCE_GAME_PREFIXES:
        if stem.startswith(prefix):
            return prefix
    return None


def _get_window_visibility_pids() -> Tuple[int, Set[int]]:
    """Return (foreground_pid, set of PIDs owning visible top-level windows)."""
    if sys.platform != "win32":
        return 0, set()
    visible_pids: Set[int] = set()
    fg_pid = 0
    try:
        from ctypes import wintypes as wt
        from .cursor_guard import _attach_thread_to_default_desktop
        _attach_thread_to_default_desktop()
        user32 = _get_private_user32()
        fg_hwnd = user32.GetForegroundWindow()
        if fg_hwnd:
            fpid = wt.DWORD()
            user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(fpid))
            fg_pid = int(fpid.value or 0)
        cb_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def _enum_cb(hwnd, _lparam):
            if user32.IsWindowVisible(hwnd):
                owner = wt.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
                if owner.value:
                    visible_pids.add(int(owner.value))
            return True

        cb = cb_type(_enum_cb)
        user32.EnumWindows(ctypes.cast(cb, ctypes.c_void_p), 0)
    except Exception:
        pass
    return fg_pid, visible_pids


def ensure_defender_game_exclusions() -> bool:
    """Performance tuning must never add antivirus exclusions automatically."""
    log.info("Automatic Defender exclusions are disabled; existing security policy is preserved")
    return False


def is_agent_reliability_process(name: str, exe_path: Optional[str] = None) -> bool:
    """Recognize an agent executable without trusting generic Node/Python names."""
    lower = (name or "").lower()
    if lower in AGENT_RELIABILITY_NAMES:
        return True
    if exe_path and "\0" not in exe_path:
        normalized = "\\" + os.path.normpath(exe_path).lower().lstrip("\\")
        return any(marker in normalized for marker in AGENT_RELIABILITY_PATH_MARKERS)
    return False


def collect_agent_reliability_pids(
        process_rows: List[Tuple[int, str, str, Optional[int]]]) -> Set[int]:
    """Return direct agent PIDs plus every descendant, including helpers spawned later."""
    protected = {pid for pid, name, exe, _ppid in process_rows
                 if is_agent_reliability_process(name, exe)}
    changed = True
    while changed:
        changed = False
        for pid, _name, _exe, ppid in process_rows:
            if pid not in protected and ppid in protected:
                protected.add(pid)
                changed = True
    return protected


# UAC, security, streaming, remote-access tools and agents must never be trimmed or demoted.
PROTECTED_NAMES = AGENT_RELIABILITY_NAMES | {
    "dwm.exe", "explorer.exe", "audiodg.exe", "csrss.exe", "winlogon.exe", "lsass.exe",
    "msmpeng.exe", "mssense.exe", "securityhealthservice.exe", "securityhealthsystray.exe",
    "securityhealthui.exe", "securityhealthhost.exe", "consent.exe", "smartscreen.exe",
    "credentialuibroker.exe", "logonui.exe", "lockapp.exe", "systemsettings.exe",
    "systemsettingsadminflows.exe", "useroobebroker.exe", "taskmgr.exe", "taskmanager.exe",
    "system", "idle", "sppsvc.exe", "remote-access-crew.exe", "remoteaccesscoreclient.exe", "rac.exe", "usbipd.exe",
    "moonlight.exe", "sunshine.exe", "parsec.exe", "parsecd.exe",
    "sihost.exe", "applicationframehost.exe", "searchhost.exe", "searchapp.exe",
    "startmenuexperiencehost.exe", "shellexperiencehost.exe", "textinputhost.exe",
    "runtimebroker.exe",
}
PROTECTED_PATTERN = re.compile(
    r"^(steam(?!webhelper)|gameoverlay|easyanticheat|battleye|beservice|vgc|vgtray|faceit|riotclient|securityhealth|remote-access-crew|rac|usbipd)",
    re.IGNORECASE,
)


def is_protected_process(name: str, exe_path: Optional[str] = None) -> bool:
    """Fail closed for unidentified processes and protect every Windows executable."""
    if not name:
        return True
    lower = name.lower()
    if (lower in KERNEL_CRITICAL or lower in PROTECTED_NAMES or PROTECTED_PATTERN.match(lower)
            or is_agent_reliability_process(lower, exe_path)):
        return True
    if exe_path:
        if "\0" in exe_path:
            return True
        try:
            norm_exe = os.path.abspath(exe_path)
            windows_root = os.path.abspath(os.environ.get("SystemRoot", r"C:\Windows"))
        except (OSError, ValueError):
            return True
        try:
            if os.path.commonpath((norm_exe, windows_root)).lower() == windows_root.lower():
                return True
        except ValueError:
            # Different drive letters are ordinary user apps, not malformed paths.
            pass
    return False


OS_CORE_EXTRA_NAMES = {
    "dwm.exe", "explorer.exe", "ctfmon.exe", "fontdrvhost.exe", "sihost.exe",
    "conhost.exe", "taskhostw.exe", "spoolsv.exe", "wlanext.exe",
}


def is_os_core_allowed_process(pid: int, name: str, exe_path: Optional[str] = None) -> bool:
    """Return True only for Windows OS, kernel, and anti-cheat processes allowed on CPU core 0."""
    if pid <= 4:
        return True
    if not name:
        return True
    lower = name.lower()
    if lower in KERNEL_CRITICAL or lower in OS_CORE_EXTRA_NAMES:
        return True
    if re.match(r"^(easyanticheat|battleye|beservice|vgc|vgk|vgtray|faceit|securityhealth)", lower):
        return True
    if exe_path:
        if "\0" in exe_path:
            return True
        try:
            norm_exe = os.path.abspath(exe_path)
            windows_root = os.path.abspath(os.environ.get("SystemRoot", r"C:\Windows"))
            if os.path.commonpath((norm_exe, windows_root)).lower() == windows_root.lower():
                return True
        except (OSError, ValueError):
            return True
    return False

# Known AI / Background resource hogs that can aggressively use the Paging File
AI_NAMES = {
    "chatgpt.exe", "chatgpt classic.exe", "codex.exe", "claude.exe", "claude code.exe",
    "ollama.exe", "ollama app.exe", "ollama_llama_server.exe", "llama-server.exe", "llama-cli.exe",
    "lm studio.exe", "lmstudio.exe", "lms.exe", "kimi.exe", "kimi-desktop.exe", "kimi-webbridge.exe",
    "gemini.exe", "geminiapp.exe", "perplexity.exe", "cursor.exe", "kiro.exe",
    "amazon quick.exe", "quickwork-agent.exe", "quickwork-sandbox.exe", "opencode.exe",
    "quick-look.exe", "rclone.exe", "agy.exe",
}
GENERIC_AI_WORKERS = {"python.exe", "pythonw.exe", "node.exe", "node_repl.exe"}
BACKGROUND_THROTTLE_NAMES = {
    "brave.exe", "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "vivaldi.exe",
    "epicwebhelper.exe", "riotclientuxrender.exe",
    "onedrive.exe", "onedrive.sync.service.exe", "filecoauth.exe",
    "spotify.exe", "slack.exe", "teams.exe", "ms-teams.exe",
    "searchindexer.exe", "searchprotocolhost.exe",
    "phoneexperiencehost.exe", "yourphone.exe", "gamebar.exe", "gamebarftserver.exe",
    "widgets.exe", "widgetservice.exe",
    "remoteaccesscoreclient.exe", "kdeconnectd.exe", "logioptionsplus_agent.exe",
}
# Owner request 26 Nov 2026: Discord runs on the reserved logical CPU 3 (game_core_guard pins
# it there) instead of being throttled as background work during gameplay.
from .game_core_guard import PINNED_APPS as _PINNED_APPS
PINNED_APP_PROCESS_NAMES = {f"{n}.exe" for n in _PINNED_APPS}


def is_game_process(proc_name: str, exe_path: Optional[str] = None) -> bool:
    """Determine if a process is a recognized game title, never a protected component."""
    name_lower = proc_name.lower()
    if name_lower in LAUNCHER_NAMES or name_lower in BACKGROUND_THROTTLE_NAMES or is_protected_process(name_lower, exe_path):
        return False
    if name_lower in KNOWN_GAME_NAMES:
        return True
    if GAME_NAME_PATTERN.match(name_lower):
        return True
    if exe_path:
        norm_exe = os.path.normpath(exe_path).lower()
        if "riot client" in norm_exe or "steam\\bin" in norm_exe:
            return False
        for root in GAME_DIRECTORY_ROOTS:
            if norm_exe.startswith(os.path.normpath(root).lower()):
                return True
    return False


def build_desired_priorities(
        all_procs: List[Tuple[int, str, str, bool, float]],
        protected_agent_pids: Optional[Set[int]] = None, game_first: bool = True,
        helper_pids: Optional[Set[int]] = None,
        extra_throttle_names: Optional[Set[str]] = None,
        responsive_pids: Optional[Set[int]] = None) -> Dict[int, Tuple[str, str, int]]:
    """Keep agent trees responsive; automatically throttle background apps during gaming."""
    from .game_core_guard import _is_optimizer
    desired = {}
    agents = protected_agent_pids or set()
    extra = {str(n).lower() for n in (extra_throttle_names or ())}
    gaming = any(is_game for _pid, _name, _exe, is_game, _ws in all_procs)
    for pid, name, exe, is_game, _ws_mb in all_procs:
        lower = name.lower()
        if pid in agents:
            desired[pid] = (name, "AboveNormal", 5)
        elif gaming and lower in GAME_IPC_PARTNERS:
            # The game waits on this process every frame (Steam Voice, overlay, input): never let it starve.
            desired[pid] = (name, "AboveNormal", 5)
        elif pid <= 4 or pid == os.getpid() or is_protected_process(lower, exe):
            continue
        elif is_game:
            desired[pid] = (name, "AboveNormal", 5)
        elif gaming and lower in PINNED_APP_PROCESS_NAMES:
            # Pinned apps keep Normal CPU and memory priority; the core guard pins
            # their affinity to the reserved logical CPU during gameplay.
            desired[pid] = (name, "Normal", 5)
        elif gaming and (lower in AI_NAMES or lower in GENERIC_AI_WORKERS or lower in BACKGROUND_THROTTLE_NAMES or lower in extra):
            if lower in ("python.exe", "pythonw.exe") and _is_optimizer(pid):
                continue
            desired[pid] = (name, "BelowNormal", 2)
    result = game_first_priorities(desired, all_procs, agents, helper_pids, game_first)
    return interactive_apps.override_priorities(
        result, all_procs, responsive_pids or set(), gaming=bool(game_first and gaming))


GMOD_FIX_INTERVAL_S = 120


def _gmod_fixes():
    """Keep GMod's multicore block, VMT shims, and Voice Chat auto-accept in place."""
    from . import gmod_multicore, gmod_repair, gmod_voice_permission
    return dict(
        multicore=gmod_multicore.apply()['status'],
        voice_permission=gmod_voice_permission.apply()['status'],
        vmt_fallbacks=gmod_repair.ensure_citizen_vmt_fallbacks()['status'],
    )


def ensure_hung_app_timeout(timeout_ms: int = 60000) -> bool:
    """Prevent Windows ghosting dialogs from interrupting games during heavy loading."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        timeout_str = str(timeout_ms)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop", 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "HungAppTimeout", 0, winreg.REG_SZ, timeout_str)
            winreg.SetValueEx(key, "WaitToKillAppTimeout", 0, winreg.REG_SZ, timeout_str)
            winreg.SetValueEx(key, "AutoEndTasks", 0, winreg.REG_SZ, "0")

        # Disable Windows Error Reporting prompt UI for application hangs
        wer_path = r"Software\Microsoft\Windows\Windows Error Reporting"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, wer_path) as key:
            winreg.SetValueEx(key, "DontShowUI", 0, winreg.REG_DWORD, 1)

        hangs_path = r"Software\Microsoft\Windows\Windows Error Reporting\Hangs"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, hangs_path) as key:
            winreg.SetValueEx(key, "Disable", 0, winreg.REG_DWORD, 1)

        # Broadcast WM_SETTINGCHANGE so CSRSS and User32 reload desktop parameters immediately
        try:
            from ctypes import wintypes
            user32 = _get_private_user32()
            HWND_BROADCAST = 0xFFFF
            WM_SETTINGCHANGE = 0x001A
            SMTO_ABORTIFHUNG = 0x0002
            res = wintypes.DWORD()
            user32.SendMessageTimeoutW(
                wintypes.HWND(HWND_BROADCAST),
                wintypes.UINT(WM_SETTINGCHANGE),
                wintypes.WPARAM(0),
                "Control Panel\\Desktop",
                wintypes.UINT(SMTO_ABORTIFHUNG),
                wintypes.UINT(2000),
                ctypes.byref(res),
            )
        except Exception:
            pass

        return True
    except OSError:
        return False


class GameBooster:
    """Autonomous Game Turbo & Pre-Game Memory Allocator."""

    def __init__(self, check_interval: float = 5.0, on_status_change: Optional[Callable] = None):
        self.check_interval = check_interval
        self.on_status_change = on_status_change

        # Prevent Windows ghosting hang popups during asset loads
        ensure_hung_app_timeout(60000)

        # Load persisted settings
        self.settings = store.load_settings()
        self.enabled = self.settings.get("auto_game_turbo", True)
        self.aggressive_paging = self.settings.get("aggressive_paging", False)
        self.launcher_pre_flush = self.settings.get("launcher_pre_flush", False)
        self.target_free_ram_gb = self.settings.get("target_free_ram_gb", 5.0)
        self.sustain_background_fps = self.settings.get("sustain_background_fps", False)

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._mutex_handle = None
        self._timer_started = False
        self.external_controller = False
        self._last_state_write = 0.0

        self.active_games: List[Dict[str, Any]] = []
        self._demoted_pids: Dict[int, Dict[str, Any]] = {}
        self._first_core_reserved_pids: Dict[int, bool] = {}
        self._first_core_last_verify: float = 0.0
        self.last_core0_reservation: Dict[str, Any] = {}
        self._dedup_recorded_pids: Set[int] = set()
        self._svchost_cache: Set[int] = set()
        self._svchost_cache_at: float = 0.0
        self._throttled_svchost_pids: Dict[int, Dict[str, Any]] = {}
        self._last_relief_time = 0.0
        # Pages background apps out while a launcher is open or the game idles, never during a load.
        self.warmup = LauncherWarmup(is_game_process)
        self._last_gmod_fix = 0.0
        self.last_gmod_fix = None
        self.last_warmup = None
        self.last_system_flush: Dict[str, bool] = {}
        self._last_launcher_flush = 0.0
        self.launcher_interacting = False
        self.active_launcher_name = ""
        self.network = NetworkPriorityManager()
        self.core_guard = GameCoreGuard(
            is_protected=lambda name: is_protected_process(name + ".exe"),
            # Owner opt-in: agents keep AboveNormal/Normal but share background cores during gaming.
            agent_may_share_last_core=lambda name: bool(self.settings.get("guard_agents_in_many_core_games", True))
            and (name.lower() + ".exe") in AGENT_RELIABILITY_NAMES,
            agent_may_use_background_cores=lambda name: bool(self.settings.get("guard_agents_while_gaming", True))
            and (name.lower() + ".exe") in AGENT_RELIABILITY_NAMES)
        self.ue_presets = UePresets()
        self.tuning = TuningGovernor(enabled=lambda: bool(self.settings.get("gpu_tuning_governor", True)))
        self.cpu_profile = CpuGameProfile(enabled=lambda: bool(self.settings.get("cpu_game_profile", True)))
        self.background_performance = BackgroundPerformanceManager()
        self.optimization_ledger = OptimizationLedger()
        from .cursor_guard import GameCursorGuard
        self.cursor_guard = GameCursorGuard(ledger=self.optimization_ledger)
        self._last_background_status: Optional[str] = None
        self.last_enforcement: Dict[str, Any] = {"status": "inactive", "applied": [], "failed": []}

    def _reload_settings(self) -> None:
        """Pick up GUI changes in the independent hidden controller process."""
        self.settings = store.load_settings()
        self.enabled = self.settings.get("auto_game_turbo", True)
        self.aggressive_paging = self.settings.get("aggressive_paging", False)
        self.launcher_pre_flush = self.settings.get("launcher_pre_flush", False)
        self.target_free_ram_gb = self.settings.get("target_free_ram_gb", 5.0)
        self.sustain_background_fps = self.settings.get("sustain_background_fps", False)

    def _acquire_controller_mutex(self) -> bool:
        """Allow only one live controller; other app instances read its state file."""
        if sys.platform != "win32":
            return True
        try:
            kernel32 = _get_private_kernel32()
            handle = kernel32.CreateMutexW(None, False, "Local\\PCOptimizerGameBoosterV1")
            if not handle:
                raise OSError(ctypes.get_last_error(), "CreateMutexW failed")
            if ctypes.get_last_error() == 183 or kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                kernel32.CloseHandle(handle)
                self.external_controller = True
                log.info("Attached to the existing PC Optimizer game controller")
                return False
            self._mutex_handle = handle
            return True
        except Exception as exc:
            log.error("Controller mutex unavailable; refusing competing enforcement: %s", exc)
            self.external_controller = True
            return False

    def start(self) -> None:
        if self._running or self.external_controller:
            return
        if not self._acquire_controller_mutex():
            return
        self._running = True
        try:
            self.cpu_profile.recover()
        except Exception as exc:
            log.warning("CPU game profile recovery skipped: %s", exc)
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.winmm.timeBeginPeriod(1)
                self._timer_started = True
            except Exception as exc:
                log.warning("Could not request 1 ms timer resolution: %s", exc)
        self._thread = threading.Thread(target=self._monitor_loop, daemon=True, name="GameBooster")
        self._thread.start()
        try:
            self.cursor_guard.start()
        except Exception as exc:
            log.warning("Could not start game cursor guard: %s", exc)

    def stop(self) -> None:
        was_controller = self._mutex_handle is not None
        self._running = False
        try:
            self.cursor_guard.stop()
        except Exception as exc:
            log.warning("Could not stop game cursor guard: %s", exc)
        if self._timer_started and sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.winmm.timeEndPeriod(1)
            except Exception as exc:
                log.warning("Could not restore timer resolution: %s", exc)
            self._timer_started = False
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=self.check_interval + 2)
        if was_controller:
            try:
                self.warmup.restore()
            except Exception as exc:
                log.warning("Could not restore warm-up memory priorities: %s", exc)
            self._throttle_noisy_user_svchost(False, time.time())
            self.restore_all_demoted()
            if hasattr(self, "_first_core_policy"):
                self._first_core_policy.reconcile([], False, is_os_core_allowed_process)
            self.network.restore()
            try:
                self.core_guard.release_all()
            except Exception as exc:
                log.warning("Could not release confined background processes: %s", exc)
            try:
                self.tuning.sync([])
            except Exception as exc:
                log.warning("Could not return GPU tuning to stock: %s", exc)
            try:
                self.cpu_profile.restore()
            except Exception as exc:
                log.warning("Could not restore the CPU power plan values: %s", exc)
            self.active_games = []
            self._write_game_state(force=True)
        if self._mutex_handle is not None and sys.platform == "win32":
            _get_private_kernel32().CloseHandle(self._mutex_handle)
            self._mutex_handle = None

    def _enforce_game_network_priority(self, gaming_active: bool) -> Dict[str, Any]:
        if not gaming_active:
            return self.network.restore()
        foreground = get_foreground_process_name().lower()
        game = next((g for g in self.active_games
                     if g.get("exe") and g.get("name", "").lower() == foreground), None)
        if game is None:
            game = next((g for g in self.active_games if g.get("exe")), None)
        if not game:
            result = {"status": "failed", "qos_applied": False,
                      "reason": "No accessible game executable path; cannot create a scoped QoS policy."}
            self.network.last_result = result
            log.error("Game network priority unavailable: %s", result["reason"])
            return result
        if self.network.active_policy == f"PCOptimizer Game {game['pid']}":
            result = self.network.verify()
            # The network manager bounds retries when a backup starts later.
            result["rclone"] = self.network._set_rclone_limit("250k")
            self.network.last_result = result
            return result
        return self.network.apply(game["pid"], game["exe"])

    def _write_game_state(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_state_write < 10:
            return
        # This is a cross-process coordination contract, not an unbounded process dump.
        # Keep it below Drive Uploader's 64 KiB defensive input limit even on busy PCs.
        public_enforcement = {
            key: value for key, value in self.last_enforcement.items()
            if key not in {"applied", "failed"}
        }
        public_enforcement.update({
            "applied_count": len(self.last_enforcement.get("applied", [])),
            "failed_count": len(self.last_enforcement.get("failed", [])),
            "games": [row for row in self.last_enforcement.get("applied", []) if row.get("role") == "game"],
            "failures": [
                {**row, "reason": str(row.get("reason", ""))[:240]}
                for row in self.last_enforcement.get("failed", [])[:32]
            ],
        })
        state = {
            "schema_version": 1,
            "controller_version": __version__,
            "controller_pid": os.getpid(),
            "heartbeat_epoch": now,
            "heartbeat": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
            "game_active": bool(self.active_games and self.enabled),
            "games": [{key: game.get(key) for key in ("pid", "name", "foreground")} for game in self.active_games],
            "enabled": self.enabled,
            "enforcement": public_enforcement,
            "network": self.network.last_result,
        }
        try:
            store._atomic_write(store.GAME_STATE_FILE, state)
            self._last_state_write = now
        except Exception as exc:
            log.error("Could not publish game state for backup coordination: %s", exc)

    def get_enforcement_status(self) -> Dict[str, Any]:
        """Return the last verified cycle for UI, CLI, and autonomous diagnostics."""
        if self.external_controller:
            try:
                state = json.loads(store.GAME_STATE_FILE.read_text(encoding="utf-8"))
                return {**state.get("enforcement", {}), "network": state.get("network", {}),
                        "active_games": state.get("games", []), "external_controller": True,
                        "heartbeat_epoch": state.get("heartbeat_epoch")}
            except Exception as exc:
                return {"status": "controller_unavailable", "external_controller": True, "reason": str(exc)}
        return {**self.last_enforcement, "network": self.network.last_result,
                "active_games": list(self.active_games)}

    def set_aggressive_paging(self, enabled: bool) -> None:
        """Toggle aggressive pre-game paging on or off."""
        self.aggressive_paging = enabled
        self.settings["aggressive_paging"] = enabled
        store.save_settings(self.settings)


    def set_launcher_pre_flush(self, enabled: bool) -> None:
        """Toggle launcher interaction pre-flush on or off."""
        self.launcher_pre_flush = enabled
        self.settings["launcher_pre_flush"] = enabled
        store.save_settings(self.settings)


    def set_auto_game_turbo(self, enabled: bool) -> None:
        """Toggle auto game turbo on or off."""
        self.enabled = enabled
        self.settings["auto_game_turbo"] = enabled
        store.save_settings(self.settings)
        if not enabled and not self.aggressive_paging:
            self.restore_all_demoted()

    def set_background_fps(self, enabled: bool) -> bool:
        """Persist the optional engine policy without racing another settings writer."""
        latest = store.load_settings()
        latest["sustain_background_fps"] = bool(enabled)
        if not store.save_settings(latest):
            return False
        self.settings = latest
        self.sustain_background_fps = bool(enabled)
        return True

    def _monitor_loop(self) -> None:
        while self._running:
            try:
                self._cycle()
            except Exception:
                log.exception("GameBooster cycle failed")
            self._stop_wait = getattr(self, "_stop_wait", threading.Event())
            self._stop_wait.wait(self.check_interval)

    def _ensure_gmod_fixes(self):
        """Re-apply the GMod fixes at most every 10 minutes; a failure is logged, never raised."""
        now = time.time()
        if now - self._last_gmod_fix < GMOD_FIX_INTERVAL_S and self._last_gmod_fix:
            return self.last_gmod_fix
        self._last_gmod_fix = now
        try:
            self.last_gmod_fix = _gmod_fixes()
            if any(v == 'applied' for v in self.last_gmod_fix.values()):
                log.info("GMod fixes re-applied: %s", self.last_gmod_fix)
        except Exception as exc:
            log.warning("GMod fixes skipped: %s", exc)
            self.last_gmod_fix = None
        return self.last_gmod_fix

    def _deduplicate_single_instance_games(
            self, live_games: List[Dict[str, Any]], now: float) -> Tuple[List[Dict[str, Any]], Set[int]]:
        """Observe multiple instances without terminating or demoting any game.

        A second process may be a valid separate profile, a diagnostic run or a
        launcher child. Name, foreground state and age do not prove redundancy.
        """
        grouped = {}
        for game in live_games:
            key = _single_instance_group_key(game.get("name", ""))
            if key:
                grouped.setdefault(key, []).append(game)
        for key, games in grouped.items():
            if len(games) > 1:
                identity = tuple(sorted(g['pid'] for g in games))
                if identity not in self._dedup_recorded_pids:
                    self._dedup_recorded_pids.add(identity)
                    if len(self._dedup_recorded_pids) > 100:
                        self._dedup_recorded_pids = {identity}
                    log.warning("Multiple %s instances observed: %s. All preserved.", key, identity)
        return list(live_games), set()

    def _discover_noisy_user_svchost_pids(self, now: float) -> Set[int]:
        """Find user-session notification/connected-device svchost PIDs (cached for 60s)."""
        if now - self._svchost_cache_at < 60.0 and self._svchost_cache_at > 0.0:
            return set(self._svchost_cache)
        pids: Set[int] = set()
        if sys.platform == "win32" and hasattr(psutil, "win_service_iter"):
            prefixes = ("wpnuserservice", "cdpusersvc", "cbdhsvc")
            try:
                for svc in psutil.win_service_iter():
                    sname = (svc.name() or "").lower()
                    if any(sname.startswith(p) for p in prefixes):
                        try:
                            if svc.status() == "running":
                                spid = svc.pid()
                                if isinstance(spid, int) and spid > 4:
                                    pids.add(spid)
                        except (psutil.Error, OSError):
                            continue
            except Exception as exc:
                log.debug("User svchost service enumeration skipped: %s", exc)
        self._svchost_cache = pids
        self._svchost_cache_at = now
        return set(pids)

    def _throttle_noisy_user_svchost(self, gaming_active: bool, now: float) -> None:
        """Throttle WpnUserService, CDPUserSvc, and cbdhsvc user-session svchost PIDs while gaming."""
        if sys.platform != "win32":
            return
        try:
            api = self.core_guard._win()
        except Exception:
            return
        if not gaming_active:
            for pid, data in list(self._throttled_svchost_pids.items()):
                self._throttled_svchost_pids.pop(pid, None)
                try:
                    proc = psutil.Process(pid)
                    if proc.create_time() != data.get("created"):
                        continue
                    orig_cpu = data.get("orig_cpu")
                    low_level.set_cpu_priority(pid, orig_cpu if orig_cpu and orig_cpu != "Unknown" else "Normal")
                    orig_mem = data.get("orig_mem", 5)
                    low_level.set_memory_priority(pid, orig_mem if isinstance(orig_mem, int) and orig_mem > 0 else 5)
                    h = api.open(pid)
                    if h:
                        try:
                            api.set_cpu_sets(h, None)
                            api.set_eco_qos(h, False)
                            api.set_io_priority(h, 2)
                        finally:
                            api.close(h)
                except (psutil.Error, OSError):
                    continue
            return

        target_pids = self._discover_noisy_user_svchost_pids(now)
        try:
            bg_sets = api.background_cpu_set(False)
        except Exception:
            bg_sets = None
        for pid in target_pids:
            try:
                proc = psutil.Process(pid)
                created = proc.create_time()
                old = self._throttled_svchost_pids.get(pid)
                if old and old.get("created") != created:
                    self._throttled_svchost_pids.pop(pid, None)
                    old = None
                if old is None:
                    self._throttled_svchost_pids[pid] = {
                        "created": created,
                        "orig_cpu": low_level.get_cpu_priority(pid),
                        "orig_mem": low_level.get_memory_priority(pid),
                    }
                if low_level.get_cpu_priority(pid) != "BelowNormal":
                    low_level.set_cpu_priority(pid, "BelowNormal")
                if low_level.get_memory_priority(pid) != 2:
                    low_level.set_memory_priority(pid, 2)
                h = api.open(pid)
                if h:
                    try:
                        if bg_sets:
                            api.set_cpu_sets(h, bg_sets)
                        api.set_eco_qos(h, True)
                        api.set_io_priority(h, 0)
                    finally:
                        api.close(h)
            except (psutil.Error, OSError):
                self._throttled_svchost_pids.pop(pid, None)

    def _cycle(self) -> None:
        self._reload_settings()
        live_games, all_procs, process_rows = [], [], []
        game_helper_pids = set()
        for p in psutil.process_iter(["pid", "name", "exe", "ppid"]):
            try:
                name = p.info["name"] or ""
                exe = p.info.get("exe") or ""
                pid = p.info["pid"]
                is_game = is_game_process(name, exe)
                if is_game and name.lower() in GMOD_IMAGES:
                    try:
                        cmdline = p.cmdline() if hasattr(p, "cmdline") else (p.info.get("cmdline") or ())
                    except (psutil.Error, OSError, AttributeError):
                        cmdline = ()
                    if is_game_browser_helper(name, cmdline):
                        is_game = False
                        game_helper_pids.add(pid)
                from .process_metrics import readable_memory
                mem = readable_memory(p) if is_game else None
                ws_mb = round(mem.rss / (1024 * 1024), 1) if mem else 0
                all_procs.append((pid, name, exe, is_game, ws_mb))
                process_rows.append((pid, name, exe, p.info.get("ppid")))
                if is_game:
                    live_games.append({"pid": pid, "name": name, "exe": exe, "ws_mb": ws_mb})
            except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
                log.debug("Process inspection skipped: %s", exc)
        now = time.time()
        live_games, dup_demoted_pids = self._deduplicate_single_instance_games(live_games, now)
        if dup_demoted_pids:
            all_procs = [
                (pid, name, exe, False if pid in dup_demoted_pids else is_game, ws_mb)
                for pid, name, exe, is_game, ws_mb in all_procs
            ]
        protected_agent_pids = collect_agent_reliability_pids(process_rows)

        responsive_pids = interactive_apps.selected_pids(process_rows, self.settings)
        protected_agent_pids.update(responsive_pids)

        previous_pids = {g["pid"] for g in self.active_games}
        current_pids = {g["pid"] for g in live_games}
        state_changed = previous_pids != current_pids
        game_session_started = bool(current_pids) and not previous_pids
        self.active_games = live_games
        try:
            self.cursor_guard.sync_active_games(live_games)
        except Exception as exc:
            log.debug("Cursor guard game sync skipped: %s", exc)
        has_games = bool(live_games)
        if has_games:
            ensure_hung_app_timeout(60000)
        available_gb = psutil.virtual_memory().available / (1024**3)
        fg_proc = get_foreground_process_name().lower()
        for game in live_games:
            game["foreground"] = game["name"].lower() == fg_proc
        background_status = self.background_performance.reconcile(
            self.sustain_background_fps, {game["name"] for game in live_games})
        for game, row in background_status.get("games", {}).items():
            if game == "cs2":
                row["foreground"] = fg_proc == "cs2.exe"
            elif game == "gmod":
                row["foreground"] = fg_proc in {"gmod.exe", "gmod_win64.exe", "hl2.exe"}
        if background_status["status"] != self._last_background_status:
            log.info("Background performance policy: %s", background_status)
            self._last_background_status = background_status["status"]

        active_launcher_name = ""
        is_launcher_open = False
        for pid, name, exe, is_game, ws_mb in all_procs:
            n_low = name.lower()
            if n_low in LAUNCHER_INTERACTION_NAMES:
                is_launcher_open = True
                active_launcher_name = name
                break
        self.launcher_interacting = fg_proc in LAUNCHER_INTERACTION_NAMES or is_launcher_open
        self.active_launcher_name = active_launcher_name

        memory_relief = None
        if game_session_started and self.enabled:
            # Eviction at launch competes with loading and makes active apps fault again.
            memory_relief = {"processes_trimmed": 0, "working_set_freed_mb": 0.0,
                             "available_gb": round(available_gb, 2),
                             "reason": "skipped_while_game_active"}

        self._ensure_gmod_fixes()
        self.last_warmup = None
        if self.enabled and self.aggressive_paging and self.launcher_pre_flush and not has_games:
            try:
                self.last_warmup = self.warmup.tick()
                if self.last_warmup.get('action') in ('trimmed', 'restored'):
                    log.info("Launcher warm-up: %s", self.last_warmup)
            except Exception as exc:
                # The warm-up is an optimisation; it must never stop enforcement.
                log.warning("Launcher warm-up skipped: %s", exc)
        elif has_games:
            self.last_warmup = {"state": "playing_protected", "action": "skipped_while_game_active"}

        self._enforce_game_network_priority(has_games and self.enabled)
        try:
            self.cpu_profile.sync(has_games and self.enabled)
        except Exception as exc:
            # A responsiveness tweak must never stop enforcement.
            log.warning("CPU game profile sync failed: %s", exc)
        game_names = [g.get("name", "") for g in self.active_games] if has_games and self.enabled else []
        try:
            from . import perf_journal
            guard_on = bool(self.settings.get("game_core_guard", True))
            live_pids = {pid for pid, *_ in all_procs}
            sample = perf_journal.latest_sample()
            if isinstance(sample, dict) and "proc_usage" in sample:
                sample = {
                    **sample,
                    "proc_usage": [r for r in sample.get("proc_usage") or () if r.get("pid") in live_pids],
                }
            guard_protected = None if self.settings.get("guard_agents_while_gaming", True) else protected_agent_pids
            guard_protected = set(guard_protected or ()) | responsive_pids
            self.core_guard.sync(bool(game_names) and guard_on, game_names, sample,
                                 protected_pids=guard_protected)
            self._throttle_noisy_user_svchost(has_games and self.enabled, now)
        except Exception as exc:
            log.warning("Game core guard failed: %s", exc)
        try:
            # Unreal rewrites its settings on exit, so presets go in only while the game is closed.
            self.ue_presets.sync([g.get("name", "") for g in self.active_games],
                                 enabled=bool(self.settings.get("ue_cpu_presets", True)))
        except Exception as exc:
            log.warning("Unreal preset sync failed: %s", exc)
        try:
            self.tuning.sync(game_names)
        except Exception as exc:
            log.warning("GPU tuning governor failed: %s", exc)

        game_first = bool(self.settings.get("game_first_scheduling", True))
        extra_throttle = {str(n).lower() for n in self.settings.get("pinned_paging_names", [])}
        desired = (
            build_desired_priorities(all_procs, protected_agent_pids, game_first, game_helper_pids,
                                     extra_throttle, responsive_pids)
            if self.enabled else {}
        )
        if self.enabled and dup_demoted_pids:
            for pid, name, _exe, _is_game, _ws_mb in all_procs:
                if pid in dup_demoted_pids:
                    desired[pid] = (name, "BelowNormal", 2)
        for pid in list(self._demoted_pids):
            if pid not in desired:
                self._restore_one(pid)

        core0_summary = self._reserve_first_core_for_games_and_os(all_procs, has_games)

        applied, failed = [], []
        for pid, (name, cpu, memory) in desired.items():
            try:
                process = psutil.Process(pid)
                created = process.create_time()
                old = self._demoted_pids.get(pid)
                if old and old["created"] != created:
                    self._demoted_pids.pop(pid, None)
                    old = None
                previous_cpu = low_level.get_cpu_priority(pid)
                previous_memory = low_level.get_memory_priority(pid)
                if pid in current_pids and previous_cpu == "High":
                    # Preserve a game's self-elevated High priority class rather than demoting it.
                    cpu = "High"
                if (game_first and has_games and pid not in current_pids and pid not in responsive_pids
                        and pid in (protected_agent_pids | game_helper_pids)):
                    try:
                        cpu = capped_background_priority(previous_cpu)
                    except ValueError as exc:
                        raise OSError(str(exc)) from exc
                if old is None:
                    self._demoted_pids[pid] = dict(
                        name=name, created=created, orig_cpu=previous_cpu, orig_mem=previous_memory,
                        cpu_sets_applied=False, eco_qos_applied=False)
                if previous_cpu != cpu and not low_level.set_cpu_priority(pid, cpu):
                    if pid not in current_pids:
                        raise OSError("SetPriorityClass returned false")
                if previous_memory != memory and not low_level.set_memory_priority(pid, memory):
                    raise OSError("SetProcessInformation(MemoryPriority) returned false")
                actual_cpu = low_level.get_cpu_priority(pid)
                actual_memory = low_level.get_memory_priority(pid)
                cpu_ok = (actual_cpu == cpu) or (
                    pid in current_pids and actual_cpu in ("High", "AboveNormal")
                )
                if not cpu_ok or actual_memory != memory:
                    raise OSError(f"verification readback was CPU={actual_cpu}, memory={actual_memory}")
                role = (
                    "game" if pid in current_pids
                    else "interactive_app" if pid in responsive_pids
                    else "game_helper" if pid in game_helper_pids
                    else "agent" if pid in protected_agent_pids
                    else "ipc_partner" if name.lower() in GAME_IPC_PARTNERS
                    else "background"
                )
                if has_games and sys.platform == "win32":
                    try:
                        api = self.core_guard._win()
                        h = api.open(pid)
                        if h:
                            try:
                                if role == "game":
                                    api.set_cpu_sets(h, None)
                                    api.set_eco_qos(h, False)
                                elif role == "background":
                                    if api.set_cpu_sets(h, api.background_cpu_set(False)):
                                        self._demoted_pids[pid]["cpu_sets_applied"] = True
                                    if api.set_eco_qos(h, True):
                                        self._demoted_pids[pid]["eco_qos_applied"] = True
                                elif role in ("agent", "game_helper", "ipc_partner"):
                                    if api.set_cpu_sets(h, api.background_cpu_set(False)):
                                        self._demoted_pids[pid]["cpu_sets_applied"] = True
                            finally:
                                api.close(h)
                    except Exception:
                        pass
                if pid in responsive_pids:
                    interactive_apps.apply_native(pid)
                if role in ("agent", "interactive_app") and (previous_cpu != actual_cpu or previous_memory != actual_memory):
                    log.info("Agent reliability: %s (PID %s) CPU %s -> %s, memory %s -> %s",
                             name, pid, previous_cpu, actual_cpu, previous_memory, actual_memory)
                applied.append({"pid": pid, "name": name, "cpu_priority": actual_cpu,
                                "memory_priority": actual_memory, "role": role})
            except psutil.NoSuchProcess:
                self._demoted_pids.pop(pid, None)
            except (psutil.AccessDenied, OSError) as exc:
                failed.append({"pid": pid, "name": name, "reason": str(exc)})
                log.warning("Priority enforcement failed for %s (PID %s): %s", name, pid, exc)

        self.last_enforcement = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "status": "degraded" if failed or background_status["status"] == "error" else "enforced" if desired else "inactive",
            "enabled": self.enabled, "aggressive_paging": self.aggressive_paging,
            "available_ram_gb": round(available_gb, 2), "target_free_ram_gb": self.target_free_ram_gb,
            "memory_relief": memory_relief, "launcher_warmup": self.last_warmup, "applied": applied, "failed": failed,
            "background_performance": background_status,
            "first_core_reservation": core0_summary,
            "responsive_apps": {"selected": len(responsive_pids),
                                "verified": sum(r["role"] == "interactive_app" for r in applied),
                                "excluded_logical_cpus": [0, 1],
                                "expected_cpu": "Normal" if game_first and has_games else "AboveNormal",
                                "policy_revision": "20261119.1"},
            "game_first_scheduling": {
                "enabled": game_first, "active": bool(game_first and has_games and self.enabled),
                "agents_at_normal_or_lower": sum(r["role"] == "agent" and r["cpu_priority"] in ("Normal", "BelowNormal", "Idle") for r in applied),
                "helpers_at_normal_or_lower": sum(r["role"] == "game_helper" and r["cpu_priority"] in ("Normal", "BelowNormal", "Idle") for r in applied),
                "failures": len(failed),
            },
            "limits": "Memory priority biases eviction; EmptyWorkingSet trims pages. Neither reserves RAM or guarantees ping.",
        }
        try:
            self.optimization_ledger.record_cycle(
                self.last_enforcement, self.network.last_result, self.active_games)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            # Diagnostics must never interrupt enforcement or game restoration.
            log.warning("Could not update optimization ledger: %s", exc)
        self._write_game_state(force=state_changed)
        if state_changed:
            log.info("Game priority cycle: status=%s games=%s applied=%s failed=%s",
                     self.last_enforcement["status"], sorted(current_pids), len(applied), len(failed))
        if state_changed and self.on_status_change:
            try:
                self.on_status_change(self.active_games)
            except Exception:
                log.exception("Game status callback failed")

    def _reserve_first_core_for_games_and_os(self, all_procs, has_games):
        """Keep optional background affinity changes reversible and game scoped."""
        if sys.platform != "win32":
            return {"status": "unsupported"}
        from .core_reservation import FirstCoreReservation
        if not hasattr(self, '_first_core_policy'):
            self._first_core_policy = FirstCoreReservation()
        active = bool(has_games and self.enabled and self.settings.get('game_core_guard', True))
        self.last_core0_reservation = self._first_core_policy.reconcile(
            all_procs, active, is_os_core_allowed_process)
        return self.last_core0_reservation

    def _restore_one(self, pid):
        data = self._demoted_pids.pop(pid, None)
        if not data:
            return
        try:
            if psutil.Process(pid).create_time() != data['created']:
                return
            if data.get('orig_cpu') and data['orig_cpu'] != 'Unknown':
                low_level.set_cpu_priority(pid, data['orig_cpu'])
            if data.get('orig_mem', -1) >= 0:
                low_level.set_memory_priority(pid, data['orig_mem'])
            if sys.platform == "win32" and (data.get("cpu_sets_applied") or data.get("eco_qos_applied")):
                try:
                    api = self.core_guard._win()
                    h = api.open(pid)
                    if h:
                        try:
                            if data.get("cpu_sets_applied"):
                                api.set_cpu_sets(h, data.get("original_cpu_sets"))
                            if data.get("eco_qos_applied"):
                                api.set_eco_qos(h, False)
                        finally:
                            api.close(h)
                except Exception:
                    pass
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    def restore_all_demoted(self) -> None:
        """Restore priorities only for the same process lifetime."""
        for pid in list(self._demoted_pids):
            self._restore_one(pid)

    def flush_non_game_processes_to_pagefile(self, min_rss_mb: float = 0.5) -> Tuple[int, int]:
        """Trim only eligible AI and owner-selected paging apps, never protected components.

        Windows decides which trimmed pages enter the pagefile or standby; this method
        never claims that all bytes were written to pagefile.sys.
        """
        count = freed = 0
        results = []
        min_bytes = int(min_rss_mb * 1024 * 1024)
        my_pid = os.getpid()
        pinned_names = {str(name).lower() for name in self.settings.get("pinned_paging_names", [])}
        pinned_pids = {int(pid) for pid in self.settings.get("pinned_paging_pids", [])}
        processes = list(psutil.process_iter(["pid", "name", "exe", "ppid", "memory_info"]))
        process_rows = [(p.info.get("pid", -1), p.info.get("name") or "",
                         p.info.get("exe") or "", p.info.get("ppid")) for p in processes]
        protected_agent_pids = collect_agent_reliability_pids(process_rows)
        protected_agent_pids.update(interactive_apps.selected_pids(process_rows, self.settings))
        for p in processes:
            pid = p.info.get("pid", -1)
            name = (p.info.get("name") or "").lower()
            try:
                exe = p.info.get("exe") or ""
                if (pid <= 4 or pid == my_pid or pid in protected_agent_pids
                        or is_protected_process(name, exe)):
                    continue
                if is_game_process(name, exe):
                    if not low_level.set_cpu_priority(pid, "AboveNormal") or not low_level.set_memory_priority(pid, 5):
                        raise OSError("Game priority call returned false")
                    results.append({"pid": pid, "name": name, "role": "game", "status": "prioritized"})
                    continue
                eligible = name in AI_NAMES or name in GENERIC_AI_WORKERS or name in pinned_names or pid in pinned_pids
                if not eligible:
                    continue
                mem = p.info.get("memory_info")
                if not mem or mem.rss < min_bytes:
                    continue
                if not low_level.set_memory_priority(pid, 2):
                    raise OSError("Memory priority 2 was rejected")
                if not low_level.empty_working_set(pid):
                    raise OSError("EmptyWorkingSet was rejected")
                count += 1
                after = psutil.Process(pid).memory_info().rss
                released = max(0, mem.rss - after)
                freed += released
                results.append({"pid": pid, "name": name, "role": "background", "status": "trimmed",
                                "working_set_before_mb": round(mem.rss / 1024**2, 1),
                                "working_set_after_mb": round(after / 1024**2, 1),
                                "working_set_released_mb": round(released / 1024**2, 1)})
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError) as exc:
                results.append({"pid": pid, "name": name, "status": "failed", "reason": str(exc)})
                log.warning("Memory enforcement failed for %s (PID %s): %s", name, pid, exc)
        self.last_memory_relief = {"trimmed": count, "working_set_released_bytes": freed, "results": results}
        log.info("Memory relief completed: trimmed=%s released=%.1f MiB failures=%s",
                 count, freed / 1024**2, sum(r["status"] == "failed" for r in results))
        return count, freed

    def flush_all_background_to_pagefile(self) -> Tuple[int, int]:
        """Manual Action: Flush all non-game processes out of real RAM into Paging File."""
        return self.flush_non_game_processes_to_pagefile(min_rss_mb=0.5)
