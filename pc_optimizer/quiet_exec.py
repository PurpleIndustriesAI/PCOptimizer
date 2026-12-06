"""Centralized hidden subprocess execution.

Every console child process PC Optimizer spawns (powershell, cmd, powercfg,
schtasks, wmic, reg, netsh, nvidia-smi, ping, and friends) must run without
flashing a console window and stealing focus from the main display. Routing
subprocess calls through these wrappers applies CREATE_NO_WINDOW plus a hidden
STARTUPINFO on Windows, and is a no-op passthrough on other platforms.

Use these in place of subprocess.run / Popen / check_output / call / check_call
for any command that could allocate a console.
"""
from __future__ import annotations

import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _startupinfo():
    if sys.platform != "win32":
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    return si


def _hidden(kwargs: dict) -> dict:
    if sys.platform == "win32":
        kwargs["creationflags"] = int(kwargs.get("creationflags", 0)) | CREATE_NO_WINDOW
        if kwargs.get("startupinfo") is None:
            kwargs["startupinfo"] = _startupinfo()
    return kwargs


def run(*args, **kwargs):
    return subprocess.run(*args, **_hidden(kwargs))


def Popen(*args, **kwargs):
    return subprocess.Popen(*args, **_hidden(kwargs))


def check_output(*args, **kwargs):
    return subprocess.check_output(*args, **_hidden(kwargs))


def call(*args, **kwargs):
    return subprocess.call(*args, **_hidden(kwargs))


def check_call(*args, **kwargs):
    return subprocess.check_call(*args, **_hidden(kwargs))
