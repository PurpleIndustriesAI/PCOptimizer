"""Reversible, verified engine policy for games rendering without focus.

Only a marked autoexec block is changed. Display mode, resolution, refresh rate,
input, network and graphics settings are outside this module's scope. Running
 games are never edited or injected; a pending change applies after they close.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from . import steam_library

log = logging.getLogger(__name__)

BEGIN = "// PC OPTIMIZER BACKGROUND PERFORMANCE BEGIN"
END = "// PC OPTIMIZER BACKGROUND PERFORMANCE END"
BLOCK_RE = re.compile(
    rf"^[ \t]*{re.escape(BEGIN)}[ \t]*\r?\n.*?"
    rf"^[ \t]*{re.escape(END)}[ \t]*(?:\r?\n|$)",
    re.MULTILINE | re.DOTALL,
)
LIMIT = (
    "Removes verified engine background throttles only. Foreground and background "
    "FPS can still differ because of game caps, DWM, GPU power, rendering and display pacing."
)

GAME_RULES = {
    "gmod": {
        "appid": "4000",
        "processes": {"gmod.exe", "gmod_win64.exe", "hl2.exe"},
        "config": ("garrysmod", "cfg", "autoexec.cfg"),
        "engines": (
            ("bin", "win64", "engine.dll"),
            ("garrysmod", "bin", "win64", "client.dll"),
            ("bin", "engine.dll"),
            ("garrysmod", "bin", "client.dll"),
        ),
        "convars": ("fps_max_nofocus", "engine_no_focus_sleep"),
    },
    "cs2": {
        "appid": "730",
        "processes": {"cs2.exe"},
        "config": ("game", "csgo", "cfg", "autoexec.cfg"),
        "engines": (("game", "bin", "win64", "engine2.dll"),),
        "convars": ("engine_no_focus_sleep",),
    },
}


def update_managed_config(text: str, convar: Optional[str], enabled: bool) -> Tuple[str, bool]:
    """Add, refresh or remove only the optimizer block, preserving other bytes."""
    stripped, removals = BLOCK_RE.subn("", text)
    if not enabled:
        return stripped, bool(removals)
    newline = "\r\n" if "\r\n" in stripped else "\n"
    base = stripped
    if base and not base.endswith(("\n", "\r")):
        base += newline
    block = f"{BEGIN}{newline}{convar} \"0\"{newline}{END}{newline}"
    updated = base + block
    return updated, updated != text


def _managed_block_matches(text: str, convar: str) -> bool:
    match = BLOCK_RE.search(text)
    return bool(match and re.search(rf'(?m)^{re.escape(convar)}\s+"0"[ \t]*\r?$', match.group(0).rstrip("\r\n")))


class BackgroundPerformanceManager:
    """Discover supported engines and reconcile small startup config files."""

    def __init__(self, installed_games_provider: Optional[Callable[[], Dict[str, Any]]] = None):
        self._installed_games = installed_games_provider or steam_library.installed_games
        self._layouts: Optional[Dict[str, Dict[str, Any]]] = None
        self._selected_convars: Dict[str, Optional[str]] = {}

    def _discover(self) -> Dict[str, Dict[str, Any]]:
        if self._layouts is not None:
            return self._layouts
        installed = self._installed_games()
        layouts: Dict[str, Dict[str, Any]] = {}
        for game, rule in GAME_RULES.items():
            entry = installed.get(rule["appid"])
            root = Path(entry["path"]) if entry and entry.get("path") else None
            layouts[game] = {
                "installed": root is not None,
                "config": root.joinpath(*rule["config"]) if root else None,
                "engines": [root.joinpath(*parts) for parts in rule["engines"]] if root else [],
            }
        self._layouts = layouts
        return layouts

    def _select_convar(self, game: str, engines: Iterable[Path]) -> Optional[str]:
        if game in self._selected_convars:
            return self._selected_convars[game]
        selected = None
        try:
            binaries = [(path, path.read_bytes()) for path in engines if path.is_file()]
            for convar in GAME_RULES[game]["convars"]:
                needle = convar.encode("ascii")
                if any(needle in data for _, data in binaries):
                    selected = convar
                    break
        except OSError as exc:
            log.warning("Could not verify %s background convar support: %s", game, exc)
        self._selected_convars[game] = selected
        return selected

    @staticmethod
    def _read_config(path: Path) -> str:
        if not path.exists():
            return ""
        if path.stat().st_size > 1024 * 1024:
            raise ValueError("Refusing to modify an autoexec larger than 1 MiB")
        return path.read_text(encoding="utf-8", errors="replace")

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="", dir=path.parent,
                prefix=path.name + ".", suffix=".optimizer-tmp", delete=False,
            ) as stream:
                temporary = Path(stream.name)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary and temporary.exists():
                temporary.unlink()

    def _write_with_backup(self, path: Path, content: str) -> Optional[str]:
        if path.is_symlink():
            raise ValueError("Refusing to replace a symbolic link")
        backup = path.with_name(path.name + ".optimizer-background.bak")
        if path.exists() and not backup.exists():
            shutil.copy2(path, backup)
        self._atomic_write(path, content)
        if self._read_config(path) != content:
            raise OSError("Configuration readback did not match the requested policy")
        return str(backup) if backup.exists() else None

    def reconcile(self, enabled: bool, running_names: Iterable[str]) -> Dict[str, Any]:
        """Return explicit per game outcomes and never edit a running game."""
        running = {name.lower() for name in running_names}
        results: Dict[str, Dict[str, Any]] = {}
        for game, rule in GAME_RULES.items():
            layout = self._discover()[game]
            path: Optional[Path] = layout["config"]
            is_running = bool(running.intersection(rule["processes"]))
            result: Dict[str, Any] = {
                "status": "unavailable" if path is None else "pending",
                "game_running": is_running,
                "config_path": str(path) if path else None,
                "requires_restart": False,
            }
            results[game] = result
            if path is None:
                result["reason"] = "Game installation not found"
                continue
            try:
                if path.is_symlink():
                    raise ValueError("Refusing to modify a symbolic link")
                original = self._read_config(path)
                convar = self._select_convar(game, layout["engines"]) if enabled else None
                if enabled and convar is None:
                    result.update(status="unsupported", reason="Installed engine does not expose a verified background FPS control")
                    continue
                result["convar"] = convar
                result["requested_value"] = "0" if enabled else None
                matches = bool(convar and _managed_block_matches(original, convar))
                if enabled and matches:
                    result["status"] = "active" if is_running else "applied"
                    result["requires_restart"] = not is_running
                    continue
                if not enabled and BEGIN not in original:
                    result["status"] = "disabled"
                    continue
                if is_running:
                    result.update(
                        status="deferred" if enabled else "restore_deferred",
                        requires_restart=True,
                        reason="Configuration is unchanged while the game is running",
                    )
                    continue
                updated, changed = update_managed_config(original, convar, enabled)
                if not changed:
                    result["status"] = "applied" if enabled else "disabled"
                    continue
                result["backup_path"] = self._write_with_backup(path, updated)
                result["status"] = "applied" if enabled else "restored"
                result["requires_restart"] = True
                log.info("Background performance %s for %s: %s", result["status"], game, path)
            except (OSError, ValueError) as exc:
                result.update(status="error", reason=str(exc)[:300])
                log.error("Background performance policy failed for %s: %s", game, exc)

        statuses = {row["status"] for row in results.values()}
        if "error" in statuses:
            status = "error"
        elif enabled and "deferred" in statuses or not enabled and "restore_deferred" in statuses:
            status = "deferred"
        elif enabled and statuses.intersection({"unsupported", "unavailable"}):
            status = "partial"
        elif enabled:
            status = "active" if "active" in statuses else "applied"
        else:
            status = "disabled"
        return {
            "enabled": bool(enabled),
            "status": status,
            "games": results,
            "limit": LIMIT,
            "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
