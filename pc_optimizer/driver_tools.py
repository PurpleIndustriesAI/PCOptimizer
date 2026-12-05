"""Driver tools need Windows folder variables even when launched by an agent."""
import os
from pathlib import Path
import sys


def driver_environment(source=None):
    """Repair only missing Windows folder values for this child process.

    NVML returns Unknown Error when both ProgramFiles and ProgramW6432 are
    absent. Agent launchers can remove these variables. Read the registered
    Windows path instead of guessing a drive or changing global settings.
    """
    env = dict(os.environ if source is None else source)
    if sys.platform != "win32":
        return env
    normalized = {key.upper(): value for key, value in env.items()}
    if normalized.get("PROGRAMFILES") or normalized.get("PROGRAMW6432"):
        return env
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion",
                            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            folder = winreg.QueryValueEx(key, "ProgramFilesDir")[0]
        if isinstance(folder, str) and Path(folder).is_dir():
            env["ProgramW6432"] = folder
            env["ProgramFiles"] = folder
    except OSError:
        pass
    return env


def nvidia_executable():
    if sys.platform == "win32":
        candidate = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
        if candidate.is_file():
            return str(candidate)
    return "nvidia-smi"
