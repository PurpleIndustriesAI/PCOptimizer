"""Prefer the native ``pcopt-watch`` sidecar over the Python watcher threads.

The native binary (``pcopt-watch.exe``, built from ``native/PcOptWatch``) performs
the terminal-flash guard and the device/system-sound logging in a few hundred KB
of native code, hiding a console flash before a frame can leak. It shares the
Python watchers' named mutexes (``Local\\PCOptimizerTerminalGuard``,
``Local\\PCOptimizerSoundEvents``, ``Local\\PCOptimizerBeepWatch``), so whoever
starts first owns each watcher and the other quietly no-ops.

When the binary is present we launch it (hidden, Idle priority, deduped by the
mutex) and let the Python ``TerminalGuardWatch`` / ``SoundEventWatch`` stay idle,
so there is exactly one owner of each hook by design instead of by a start-order
race. The ``app_hang`` and ``latency`` watchers are not covered by the native
binary and keep running in Python regardless.
"""
from __future__ import annotations

import os
import sys
import subprocess
from pathlib import Path

from . import store

# Candidate locations for the deployed binary, most-preferred first.
_BIN_NAME = "pcopt-watch.exe"


def binary_path() -> Path | None:
    """Return the first existing native binary path, or ``None``."""
    candidates = [
        store.DATA_DIR / "bin" / _BIN_NAME,              # deployed location
        Path(__file__).resolve().parent.parent / "native" / "PcOptWatch"
        / "target" / "release" / _BIN_NAME,              # dev build tree
    ]
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def start_native_watch() -> bool:
    """Launch the native sidecar if available.

    Returns ``True`` when the native binary owns the terminal-guard and
    sound watchers (so the caller should skip its Python equivalents), and
    ``False`` when no binary is present (caller falls back to Python).

    Launching is safe to call repeatedly: a redundant instance exits
    immediately because it cannot acquire the shared mutexes.
    """
    if sys.platform != "win32":
        return False
    path = binary_path()
    if path is None:
        return False
    try:
        # CREATE_NO_WINDOW keeps it invisible; IDLE_PRIORITY_CLASS keeps it
        # off the game's back. DETACHED so it outlives this launcher cleanly.
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "IDLE_PRIORITY_CLASS", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
        )
        subprocess.Popen(
            [str(path)],
            cwd=str(path.parent),
            creationflags=creationflags,
            close_fds=True,
        )
    except OSError:
        return False
    return True
