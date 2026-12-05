"""Prepare supported game configurations for the next launch without live resizing."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time

from . import display_manager, steam_library, store

SETTING = "native_launch_resolution"
STATUS_FILE = store.SETTINGS_FILE.with_name("launch-resolution-status.json")
PROCESSES = {"cs2": {"cs2.exe"}, "gmod": {"gmod.exe", "gmod_win64.exe", "hl2.exe"}}


def running_names():
    import psutil
    # A failed inventory must prevent writes, rather than imply that games closed.
    return {p.info["name"].lower() for p in psutil.process_iter(["name"]) if p.info["name"]}


def cs2_native_config(text, width, height):
    """Change only display fields in a flat Valve video configuration."""
    if text.count("{") != 1 or text.count("}") != 1:
        raise ValueError("Expected one video configuration object")
    fields = {"setting.defaultres": width, "setting.defaultresheight": height,
              "setting.fullscreen": 0, "setting.nowindowborder": 1,
              "setting.fullscreen_min_on_focus_loss": 0}
    for ratio, value in ((4 / 3, 0), (16 / 9, 1), (16 / 10, 2)):
        if abs(width / height - ratio) < .01:
            fields["setting.aspectratiomode"] = value
            break
    newline = "\r\n" if "\r\n" in text else "\n"
    for key, value in fields.items():
        pattern = rf'("{re.escape(key)}"\s+)"[^"\r\n]*"'
        matches = list(re.finditer(pattern, text))
        if len(matches) > 1:
            raise ValueError(f"Duplicate display field: {key}")
        if matches:
            text = re.sub(pattern, lambda m: f'{m[1]}"{value}"', text)
        else:
            pos = text.rfind("}")
            text = text[:pos] + f'\t"{key}"\t\t"{value}"{newline}' + text[pos:]
    return text


def gmod_native_config(text, width, height):
    newline = "\r\n" if "\r\n" in text else "\n"
    # Preserve user commands and comments. Source 1 reads autoexec during launch.
    text = re.sub(r"(?m)^[ \t]*mat_setvideomode\s+[^\r\n]*(?:\r?\n|$)", "", text)
    if text and not text.endswith(("\n", "\r")):
        text += newline
    return text + f"mat_setvideomode {width} {height} 1{newline}"


def active_cs2_config():
    for root in steam_library.steam_roots():
        user = 0
        if os.name == "nt":
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess") as key:
                    user = int(winreg.QueryValueEx(key, "ActiveUser")[0])
            except OSError:
                pass
        if user:
            path = root / "userdata" / str(user) / "730/local/cfg/cs2_video.txt"
            return path if path.is_file() else None
        candidates = list((root / "userdata").glob("*/730/local/cfg/cs2_video.txt"))
        if len(candidates) == 1:
            return candidates[0]
    return None


def config_paths():
    installed = steam_library.installed_games()
    gmod = installed.get("4000")
    return {"cs2": active_cs2_config(),
            "gmod": Path(gmod["path"]) / "garrysmod/cfg/autoexec.cfg" if gmod else None}


def verified_write(path, before, after, may_write):
    """Keep a content addressed backup and refuse concurrent changes."""
    if path.is_symlink() or path.stat().st_size > 1024 * 1024:
        raise ValueError("Configuration is not a small regular file")
    if path.read_bytes() != before or not may_write():
        raise RuntimeError("Game started or configuration changed; waiting for another cycle")
    digest = hashlib.sha256(before).hexdigest()[:16]
    backup = path.with_name(path.name + f".optimizer-native-{digest}.bak")
    if not backup.exists():
        with backup.open("xb") as stream:
            stream.write(before)
    if backup.read_bytes() != before:
        raise OSError("Backup verification failed")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(after)
            stream.flush()
            os.fsync(stream.fileno())
        if path.read_bytes() != before or not may_write():
            raise RuntimeError("Game started or configuration changed before replacement")
        os.replace(temporary, path)
        if path.read_bytes() != after:
            raise OSError("Saved display settings did not match")
    finally:
        if temporary and temporary.exists():
            temporary.unlink()
    return str(backup)


class LaunchResolutionPolicy:
    def __init__(self, paths=None, inventory=running_names, monitor_provider=None):
        self.paths = paths
        self.inventory = inventory
        self.monitors = monitor_provider or display_manager.get_all_monitors
        self.last_running = {}

    def reconcile(self, settings, now=None):
        now = time.monotonic() if now is None else now
        result = {"enabled": bool(settings.get(SETTING, False)), "time": time.time(), "games": {}}
        if not result["enabled"]:
            return result
        names = self.inventory()
        monitors = self.monitors()
        primary = next((m for m in monitors if m.primary), None)
        if primary is None:
            raise RuntimeError("No primary monitor was discovered")
        paths = config_paths() if self.paths is None else self.paths
        for game, processes in PROCESSES.items():
            path = paths.get(game)
            row = result["games"][game] = {"status": "unavailable"}
            if path is None or not path.is_file():
                continue
            if names & processes:
                self.last_running[game] = now
                row.update(status="waiting_for_game_exit")
                continue
            if now - self.last_running.get(game, float("-inf")) < 8:
                row.update(status="waiting_for_config_flush")
                continue
            # Source 1 initializes against the primary display. A portrait height
            # on a landscape primary can trigger the engine's 640x480 fallback.
            target = primary
            if game == "cs2":
                wanted = settings.get("native_launch_monitors", {}).get(game)
                if wanted:
                    target = next((m for m in monitors if m.device == wanted), None)
                    if target is None:
                        row.update(status="monitor_unavailable")
                        continue
            width, height = target.width, target.height
            if not (640 <= width <= 16384 and 480 <= height <= 16384):
                row.update(status="invalid_monitor_dimensions")
                continue
            row.update(width=width, height=height, monitor=target.device, path=str(path))
            try:
                if path.stat().st_size > 1024 * 1024:
                    raise ValueError("Configuration exceeds 1 MiB")
                before = path.read_bytes()
                bom = before.startswith(b"\xef\xbb\xbf")
                text = before.decode("utf-8-sig")
                transform = cs2_native_config if game == "cs2" else gmod_native_config
                after = transform(text, width, height).encode("utf-8")
                if bom:
                    after = b"\xef\xbb\xbf" + after
                if before == after:
                    row.update(status="ready_for_next_launch")
                    continue
                row["backup"] = verified_write(path, before, after, lambda: not (self.inventory() & processes))
                row.update(status="prepared_for_next_launch")
            except (OSError, ValueError, RuntimeError) as exc:
                row.update(status="error", reason=str(exc))
        return result


class LaunchResolutionWatch:
    def __init__(self):
        self.stop_event = threading.Event()
        self.thread = None
        self.handle = None

    def start(self):
        if self.thread:
            return self
        if os.name == "nt":
            kernel = ctypes.windll.kernel32
            kernel.CreateMutexW.restype = ctypes.c_void_p
            self.handle = kernel.CreateMutexW(None, False, "Local\\PCOptimizerNativeLaunchV1")
            if not self.handle:
                return self
            if kernel.GetLastError() == 183:
                kernel.CloseHandle(ctypes.c_void_p(self.handle))
                self.handle = None
                return self
        self.thread = threading.Thread(target=self._run, name="NativeLaunchResolution", daemon=True)
        self.thread.start()
        return self

    def _run(self):
        policy = LaunchResolutionPolicy()
        while not self.stop_event.is_set():
            try:
                state = policy.reconcile(store.load_settings())
            except Exception as exc:
                state = {"time": time.time(), "status": "error", "reason": str(exc)}
            store._atomic_write(STATUS_FILE, state)
            self.stop_event.wait(10)

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)
        if self.handle and (not self.thread or not self.thread.is_alive()):
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self.handle))
            self.handle = None


if __name__ == "__main__":
    # A bounded companion can attach to the already running GUI during an update.
    import argparse
    import psutil
    parser = argparse.ArgumentParser()
    parser.add_argument("--attach-pid", type=int, required=True)
    args = parser.parse_args()
    owner = psutil.Process(args.attach_pid)
    watcher = LaunchResolutionWatch().start()
    try:
        while watcher.thread and owner.is_running():
            time.sleep(2)
    finally:
        watcher.stop()
