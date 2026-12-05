"""CPU relief presets for Unreal Engine games, applied to GameUserSettings.ini while the game is closed.

Unreal rewrites GameUserSettings.ini when the game exits, so edits made while it runs are lost.
The optimizer applies a preset only when the game is not running, keeps the original file next to
it (<name>.pcoptimizer-backup), records exactly which keys it changed, and restore() puts the
original back.

The Mound: Omen of Cthulhu (30 Oct 2026, measured): the game used 6 to 9.7 of 12 threads, the CPU
package sat at its 65 W limit, and the GPU had headroom (74 % busy, 61 W of 100 W). Every scalability
group was at Epic (3). Shadows, view distance and foliage are the groups that cost CPU in Unreal
(draw calls and shadow passes), so they step down to High (2); everything else stays as chosen.
The frame rate limit matches the 60 Hz displays, which keeps menus and loading from spinning the CPU.
"""
import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Dict, Optional

from . import store

log = logging.getLogger(__name__)

LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
STATE_FILE = store.DATA_DIR / "ue-presets.json"
BACKUP_SUFFIX = ".pcoptimizer-backup"

PRESETS: Dict[str, Dict] = {
    "themound-win64-shipping.exe": {
        "title": "The Mound: Omen of Cthulhu",
        "config": LOCAL / "TheMound" / "Saved" / "Config" / "Windows" / "GameUserSettings.ini",
        "settings": {
            "ScalabilityGroups": {"sg.ShadowQuality": "2", "sg.ViewDistanceQuality": "2", "sg.FoliageQuality": "2"},
            "*": {"FrameRateLimit": "60.000000"},
        },
    },
}


def _set_key(text: str, section: Optional[str], key: str, value: str) -> (str, Optional[str]):
    """Replace key=value inside [section] (or anywhere for "*"); returns new text and the old value."""
    lines = text.splitlines(keepends=True)
    current, old = None, None
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=(.*?)\r?$")
    for i, line in enumerate(lines):
        header = re.match(r"^\s*\[(.+?)\]\s*$", line)
        if header:
            current = header.group(1)
            continue
        if section not in ("*", None) and current != section:
            continue
        m = pattern.match(line.rstrip("\n"))
        if m:
            old = m.group(1).strip()
            newline = "\r\n" if line.endswith("\r\n") else "\n"
            lines[i] = f"{key}={value}{newline}"
            return "".join(lines), old
    return text, None


class UePresets:
    def __init__(self, presets: Dict = PRESETS, state_file: Path = STATE_FILE):
        self.presets = presets
        self.state_file = Path(state_file)
        self.last_result: Dict = {"status": "inactive"}

    def _state(self) -> Dict:
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, state: Dict) -> None:
        store._atomic_write(self.state_file, state)

    def sync(self, running_names, enabled: bool = True) -> Dict:
        """Apply each known preset once, while its game is closed. Re-applies if the game reset it."""
        running = {(n or "").lower() for n in running_names}
        results = {}
        for exe, preset in self.presets.items():
            if exe in running or not enabled:
                continue
            path = Path(preset["config"])
            if not path.exists():
                continue
            results[exe] = self.apply(exe)
        if results:
            self.last_result = {"status": "checked", "games": results}
        return self.last_result

    def apply(self, exe: str) -> Dict:
        preset = self.presets[exe]
        path = Path(preset["config"])
        text = path.read_text(encoding="utf-8-sig")
        changed, new = {}, text
        for section, values in preset["settings"].items():
            for key, value in values.items():
                new, old = _set_key(new, section, key, value)
                if old is not None and old != value:
                    changed[key] = old
        if not changed:
            return {"status": "already_applied"}
        backup = path.with_name(path.name + BACKUP_SUFFIX)
        if not backup.exists():
            shutil.copy2(path, backup)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(new, encoding="utf-8")
        os.replace(tmp, path)
        state = self._state()
        entry = state.setdefault(exe, {"originals": {}})
        for key, old in changed.items():
            entry["originals"].setdefault(key, old)
        entry["backup"] = str(backup)
        self._save(state)
        log.info("Unreal preset applied for %s: %s (was %s)", preset["title"],
                 {k: v for s in preset["settings"].values() for k, v in s.items()}, changed)
        return {"status": "applied", "changed_from": changed}

    def restore(self, exe: str) -> Dict:
        preset = self.presets[exe]
        path = Path(preset["config"])
        backup = path.with_name(path.name + BACKUP_SUFFIX)
        if not backup.exists():
            return {"status": "no_backup"}
        shutil.copy2(backup, path)
        backup.unlink()
        state = self._state()
        state.pop(exe, None)
        self._save(state)
        log.info("Unreal preset restored for %s", preset["title"])
        return {"status": "restored"}
