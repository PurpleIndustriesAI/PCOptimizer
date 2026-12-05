"""Bounded Reach Renaissance crash-dialog recovery using public Windows APIs.

Only a visible Application Error dialog owned by a verified Reach host-probe.exe
is actionable. Dismissal is attempted before a restart. A restart is reserved for
a persistent dialog or a client that exits during that recovery. Steam, MCC,
gameplay input, server rejoining, game memory, and Reach binaries are untouched.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any, Optional

import psutil

from . import store

log = logging.getLogger(__name__)
LAUNCHER_NAME = "reach renaissance.exe"
HOST_NAME = "host-probe.exe"
OVERLAY_NAME = "menu-overlay.exe"
REACH_PROCESS_NAMES = {
    LAUNCHER_NAME, HOST_NAME, OVERLAY_NAME,
    "rr-browser.exe", "rr-master.exe", "rr-voice.exe",
}
INTERVAL_S = 2.0
DIALOG_GRACE_S = 6.0
RETRY_WINDOW_S = 600.0
MAX_RECOVERIES = 3
PAUSE_S = 600.0
RESTART_TIMEOUT_S = 45.0
LOG_TAIL_BYTES = 12 * 1024
INCIDENT_SLOTS = 20


def _normalized(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _inside(path: str, root: Path) -> bool:
    try:
        return os.path.commonpath((_normalized(path), _normalized(str(root)))) == _normalized(str(root))
    except (OSError, ValueError):
        return False


def verified_reach_root(process: dict[str, Any]) -> Optional[Path]:
    """Derive an installation root only from an exact shipped executable name."""
    name = str(process.get("name") or "").lower()
    executable = str(process.get("exe") or "")
    if name not in REACH_PROCESS_NAMES or not executable or "\0" in executable:
        return None
    try:
        image = Path(executable)
        root = image.parent if name == LAUNCHER_NAME else image.parent.parent
        if image.parent.name.lower() != "bin" and name != LAUNCHER_NAME:
            return None
        if not _inside(str(image), root):
            return None
        if not (root / "Reach Renaissance.exe").is_file() or not (root / "bin" / "host-probe.exe").is_file():
            return None
        version = (root / "VERSION.txt").read_text(encoding="utf-8", errors="replace")[:200]
        if not version.startswith("Reach Renaissance "):
            return None
        return root
    except (OSError, ValueError, TypeError):
        return None


def confirmed_crash_dialog(dialog: dict[str, Any], processes: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Require window class, title, owner name, and installation path to agree."""
    if dialog.get("class_name") != "#32770" or not dialog.get("visible", True):
        return None
    title = str(dialog.get("title") or "").lower()
    if "host-probe.exe" not in title or "application error" not in title:
        return None
    owner = next((row for row in processes if row.get("pid") == dialog.get("pid")), None)
    if not owner or str(owner.get("name") or "").lower() != HOST_NAME:
        return None
    root = verified_reach_root(owner)
    if root is None:
        return None
    return {"dialog": dialog, "process": owner, "root": root}


class WindowsReachApi:
    """Small Win32/psutil boundary, replaceable by deterministic tests."""

    def processes(self) -> list[dict[str, Any]]:
        rows = []
        if sys.platform != "win32":
            return rows
        for proc in psutil.process_iter(["pid", "name", "exe", "create_time"]):
            try:
                info = proc.info
                if str(info.get("name") or "").lower() not in REACH_PROCESS_NAMES:
                    continue
                row = {key: info.get(key) for key in ("pid", "name", "exe", "create_time")}
                if verified_reach_root(row) is not None:
                    rows.append(row)
            except (psutil.Error, OSError, ValueError, TypeError):
                continue
        return rows

    @staticmethod
    def _text(hwnd: int, limit: int = 4096) -> str:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        length = user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(min(max(length + 1, 2), limit + 1))
        user32.GetWindowTextW(hwnd, buffer, len(buffer))
        return buffer.value[:limit]

    def dialogs(self, processes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if sys.platform != "win32":
            return []
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        owners = {int(row["pid"]): row for row in processes if str(row.get("name") or "").lower() == HOST_NAME}
        found = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.EnumChildWindows.argtypes = [callback_type, wintypes.LPARAM]
        user32.EnumChildWindows.restype = wintypes.BOOL

        def visit(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                class_buffer = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, class_buffer, len(class_buffer))
                if class_buffer.value != "#32770":
                    return True
                title = self._text(hwnd, 512)
                if "host-probe.exe" not in title.lower() or "application error" not in title.lower():
                    return True
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if int(pid.value) not in owners:
                    return True
                static_text = []

                def visit_child(child, _child_lparam):
                    child_class = ctypes.create_unicode_buffer(256)
                    user32.GetClassNameW(child, child_class, len(child_class))
                    if child_class.value == "Static":
                        text = self._text(child, 4096)
                        if text:
                            static_text.append(text)
                    return True

                child_callback = callback_type(visit_child)
                user32.EnumChildWindows(hwnd, child_callback, 0)
                found.append({
                    "hwnd": int(hwnd), "pid": int(pid.value), "title": title,
                    "class_name": "#32770", "visible": True,
                    "text": "\n".join(static_text)[:4096],
                })
            except (OSError, ValueError, TypeError):
                pass
            return True

        callback = callback_type(visit)
        user32.EnumWindows(callback, 0)
        return found

    def close_dialog(self, dialog: dict[str, Any]) -> bool:
        if sys.platform != "win32":
            return False
        import ctypes
        from ctypes import wintypes
        try:
            # Asynchronous WM_CLOSE cannot block Optimizer behind a faulted process.
            user32 = ctypes.windll.user32
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.PostMessageW.restype = wintypes.BOOL
            return bool(user32.PostMessageW(int(dialog["hwnd"]), 0x0010, 0, 0))
        except (OSError, ValueError, TypeError, KeyError):
            return False

    def terminate(self, process: dict[str, Any], root: Path) -> bool:
        """Terminate only the same verified process lifetime; never a reused PID."""
        try:
            if verified_reach_root(process) != root:
                return False
            proc = psutil.Process(int(process["pid"]))
            if abs(proc.create_time() - float(process["create_time"])) > 0.01:
                return False
            current = {"pid": proc.pid, "name": proc.name(), "exe": proc.exe(), "create_time": proc.create_time()}
            if verified_reach_root(current) != root:
                return False
            proc.terminate()
            return True
        except psutil.NoSuchProcess:
            return True
        except (psutil.Error, OSError, ValueError, TypeError, KeyError):
            return False

    def launch(self, root: Path) -> None:
        launcher = root / "Reach Renaissance.exe"
        if verified_reach_root({"name": LAUNCHER_NAME, "exe": str(launcher)}) != root:
            raise OSError("Reach launcher path failed installation verification")
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if sys.platform == "win32" else 0
        subprocess.Popen(
            [str(launcher)], cwd=str(root), shell=False,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags,
        )


def _tail(path: Path, limit: int = LOG_TAIL_BYTES) -> dict[str, Any]:
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(max(0, size - limit))
            data = stream.read(limit)
        return {
            "path": path.name, "size_bytes": size, "truncated": size > limit,
            "tail": data.decode("utf-8", "replace"),
        }
    except OSError as exc:
        return {"path": path.name, "status": "unavailable", "reason": type(exc).__name__}


def latest_log_tails() -> list[dict[str, Any]]:
    """Capture only short operational logs, not settings, chat, or network data."""
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ReachRenaissance" / "runs"
    try:
        runs = [path for path in base.iterdir() if path.is_dir()]
        if not runs:
            return []
        newest = max(runs, key=lambda path: path.stat().st_mtime)
    except OSError:
        return []
    candidates = [newest / "overlay.txt", newest / "overlay.out", newest / "scene.txt"]
    try:
        candidates.extend(sorted((newest / "menu").glob("host_probe_*.log"), key=lambda path: path.stat().st_mtime)[-1:])
    except OSError:
        pass
    return [_tail(path) for path in candidates[:4] if path.is_file()]


class ReachHealthMonitor:
    """Single-writer, bounded recovery controller shared by GUI and headless modes."""

    def __init__(self, directory=None, api=None, settings_provider=None, clock=None,
                 wall_clock=None, wait=None, restart_timeout: float = RESTART_TIMEOUT_S):
        self.directory = Path(directory) if directory else store.DATA_DIR / "reach-health"
        self.api = api or WindowsReachApi()
        self.settings_provider = settings_provider or store.load_settings
        self.clock = clock or time.monotonic
        self.wall_clock = wall_clock or time.time
        self.restart_timeout = float(restart_timeout)
        self.stop_event = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self._wait = wait or self._interruptible_wait
        self._status_lock = threading.Lock()
        self._status = "Reach crash recovery ready"
        self._attempts: list[float] = []
        self._paused_until = 0.0
        self._pending: Optional[dict[str, Any]] = None
        self._last_status_write = 0.0
        self._last_signature = None

    @property
    def status(self) -> str:
        with self._status_lock:
            return self._status

    def _interruptible_wait(self, seconds: float) -> None:
        self.stop_event.wait(seconds)

    def _set_status(self, status: str) -> None:
        with self._status_lock:
            changed = self._status != status
            self._status = status
        self._write_status(force=changed)

    def _write_status(self, force: bool = False) -> None:
        now = self.clock()
        signature = (self.status, round(self._paused_until, 3), len(self._attempts),
                     self._pending is not None)
        if not force and signature == self._last_signature and now - self._last_status_write < 15:
            return
        self._last_signature = signature
        self._last_status_write = now
        report = {
            "epoch": self.wall_clock(),
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "status": self.status,
            "recovery_attempts_in_window": len(self._attempts),
            "retry_window_seconds": RETRY_WINDOW_S,
            "maximum_recovery_attempts": MAX_RECOVERIES,
            "paused": now < self._paused_until,
            "automatic_server_rejoin": False,
            "scope": "Confirmed Reach Application Error dialogs only. Upstream defect is not repaired by recovery.",
        }
        try:
            store._atomic_write(self.directory / "status.json", report)
        except OSError:
            log.debug("Could not write Reach recovery status", exc_info=True)

    def _save_incident(self, report: dict[str, Any]) -> None:
        report = dict(report)
        report["updated_at"] = datetime.now(timezone.utc).isoformat()
        if self._pending and self._pending.get("report") is report:
            self._pending["report"] = report
        try:
            store._atomic_write(self.directory / "latest.json", report)
            slot = (int(self.wall_clock()) // int(INTERVAL_S)) % INCIDENT_SLOTS
            store._atomic_write(self.directory / f"incident-{slot:02}.json", report)
        except OSError:
            log.exception("Could not save Reach crash evidence")

    def _allow_recovery(self, now: float) -> bool:
        self._attempts = [stamp for stamp in self._attempts if now - stamp < RETRY_WINDOW_S]
        if len(self._attempts) >= MAX_RECOVERIES:
            self._paused_until = now + PAUSE_S
            self._set_status("Reach recovery paused after 3 attempts in 10 minutes; attention required")
            return False
        self._attempts.append(now)
        return True

    @staticmethod
    def _owned(processes: list[dict[str, Any]], root: Path) -> list[dict[str, Any]]:
        return [row for row in processes if verified_reach_root(row) == root]

    @staticmethod
    def _identity(row: dict[str, Any]) -> tuple[int, float]:
        return int(row["pid"]), round(float(row.get("create_time") or 0), 3)

    def _restart(self, root: Path, report: dict[str, Any], reason: str) -> bool:
        """Escalate only after dialog dismissal failed or the client exited."""
        self._pending = None
        self._set_status("Reach crash recovery is restarting the client")
        report.update({"action": "bounded_client_restart", "restart_reason": reason})
        self._save_incident(report)
        try:
            for dialog in self.api.dialogs(self.api.processes()):
                match = confirmed_crash_dialog(dialog, self.api.processes())
                if match and match["root"] == root:
                    self.api.close_dialog(dialog)
            old = self._owned(self.api.processes(), root)
            old_identities = {self._identity(row) for row in old}
            for row in old:
                if not self.api.terminate(row, root):
                    raise OSError(f"Could not terminate verified Reach PID {row.get('pid')}")
            deadline = self.clock() + 5.0
            while self.clock() < deadline and not self.stop_event.is_set():
                remaining = [row for row in self._owned(self.api.processes(), root)
                             if self._identity(row) in old_identities]
                if not remaining:
                    break
                self._wait(0.25)
            remaining = [row for row in self._owned(self.api.processes(), root)
                         if self._identity(row) in old_identities]
            if remaining:
                raise OSError("Reach processes did not exit within the bounded stop timeout")
            if self.stop_event.is_set():
                raise OSError("Recovery interrupted by Optimizer shutdown")

            launched_at = self.wall_clock()
            self.api.launch(root)
            verify_deadline = self.clock() + self.restart_timeout
            stable_samples = 0
            while self.clock() < verify_deadline and not self.stop_event.is_set():
                processes = self._owned(self.api.processes(), root)
                fresh = [row for row in processes if self._identity(row) not in old_identities
                         and float(row.get("create_time") or 0) >= launched_at - 2.0]
                names = {str(row.get("name") or "").lower() for row in fresh}
                dialogs = [match for match in
                           (confirmed_crash_dialog(d, processes) for d in self.api.dialogs(processes))
                           if match and match["root"] == root]
                if dialogs:
                    raise OSError("The Reach Application Error dialog returned during restart verification")
                if HOST_NAME in names and OVERLAY_NAME in names:
                    stable_samples += 1
                    if stable_samples >= 2:
                        report.update({"result": "recovered_by_restart", "fresh_processes": [
                            {key: row.get(key) for key in ("pid", "name", "exe", "create_time")} for row in fresh
                        ]})
                        self._save_incident(report)
                        self._set_status("Reach recovered to the client; automatic server rejoin is off")
                        log.info("Reach recovery restarted and verified fresh menu processes")
                        return True
                else:
                    stable_samples = 0
                self._wait(1.0)
            raise OSError("Fresh Reach host and menu processes were not verified within 45 seconds")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            report.update({"result": "recovery_failed", "error": str(exc)[:500]})
            self._save_incident(report)
            self._paused_until = self.clock() + PAUSE_S
            self._set_status(f"Reach recovery needs attention: {str(exc)[:160]}")
            log.warning("Reach automatic recovery failed: %s", exc)
            return False

    def tick(self) -> None:
        now = self.clock()
        self._attempts = [stamp for stamp in self._attempts if now - stamp < RETRY_WINDOW_S]
        if not self.settings_provider().get("auto_recover_reach", True):
            self._set_status("Reach automatic crash recovery is disabled")
            return
        if now < self._paused_until:
            self._write_status()
            return
        if self._paused_until:
            self._paused_until = 0.0
            self._set_status("Reach crash recovery ready after the retry pause")

        processes = self.api.processes()
        dialogs = [match for match in
                   (confirmed_crash_dialog(dialog, processes) for dialog in self.api.dialogs(processes))
                   if match]

        if self._pending:
            pending = self._pending
            root = pending["root"]
            same_dialog = next((match for match in dialogs if match["root"] == root
                                and match["dialog"].get("hwnd") == pending.get("hwnd")
                                and match["dialog"].get("pid") == pending.get("pid")), None)
            if same_dialog:
                if now < pending["deadline"]:
                    self._write_status()
                    return
                self._restart(root, pending["report"], "crash_dialog_persisted_after_dismissal")
                return
            if any(match["root"] == root for match in dialogs):
                self._restart(root, pending["report"], "crash_dialog_reappeared_after_dismissal")
                return
            owned = self._owned(self.api.processes(), root)
            names = {str(row.get("name") or "").lower() for row in owned}
            if HOST_NAME in names and OVERLAY_NAME in names:
                report = dict(pending["report"])
                report["result"] = "recovered_by_dialog_dismissal"
                self._pending = None
                self._save_incident(report)
                self._set_status("Reach crash dialog dismissed; client left running")
                log.info("Reach crash dialog dismissed without terminating the client")
            else:
                self._restart(root, pending["report"], "reach_client_exited_after_crash_dialog")
            return

        if dialogs:
            match = dialogs[0]
            dialog, process, root = match["dialog"], match["process"], match["root"]
            report = {
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "event": "confirmed_reach_application_error",
                "dialog": dialog,
                "process": {key: process.get(key) for key in ("pid", "name", "exe", "create_time")},
                "installation_root": str(root),
                "processes": [{key: row.get(key) for key in ("pid", "name", "exe", "create_time")}
                              for row in self._owned(processes, root)],
                "log_tails": latest_log_tails(),
                "recovery_attempts_before_this_incident": len(self._attempts),
                "limits": "Recovery does not establish or repair the upstream memory defect. No server rejoin or gameplay input is attempted.",
            }
            self._save_incident(report)  # Evidence is durable before any window/process action.
            if not self._allow_recovery(now):
                report["result"] = "retry_ceiling_paused"
                self._save_incident(report)
                return
            close_requested = self.api.close_dialog(dialog)
            report.update({"action": "close_confirmed_dialog_first", "close_requested": close_requested})
            self._save_incident(report)
            self._pending = {"root": root, "hwnd": dialog.get("hwnd"), "pid": dialog.get("pid"),
                             "deadline": now + DIALOG_GRACE_S, "report": report}
            # A failed PostMessage can be a benign race with a dialog already closing.
            # Reobserve before escalating; only a persistent dialog justifies a restart.
            self._set_status("Reach crash dialog found; verifying dismissal before any restart")
            return

        roots = {verified_reach_root(row) for row in processes}
        roots.discard(None)
        healthy = False
        starting = False
        for root in roots:
            names = {str(row.get("name") or "").lower() for row in self._owned(processes, root)}
            healthy |= HOST_NAME in names and OVERLAY_NAME in names
            starting |= bool(names)
        if healthy:
            self._set_status("Reach crash recovery active; client running")
        elif starting:
            self._set_status("Reach crash recovery active; client starting")
        else:
            self._set_status("Reach crash recovery ready")
        self._write_status()

    def run(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "watch.lock").open("a+b") as guard:
            if os.name == "nt":
                import msvcrt
                if guard.seek(0, os.SEEK_END) == 0:
                    guard.write(b"0")
                    guard.flush()
                guard.seek(0)
                try:
                    msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    with self._status_lock:
                        self._status = "Reach recovery is handled by another Optimizer process"
                    return
            self._set_status("Reach crash recovery ready")
            while not self.stop_event.is_set():
                try:
                    self.tick()
                except Exception as exc:
                    self._set_status(f"Reach recovery observation unavailable: {type(exc).__name__}")
                    log.exception("Reach crash recovery observation failed; retrying next interval")
                self.stop_event.wait(INTERVAL_S)

    def start(self):
        if not hasattr(self.stop_event, "is_set"):
            return self
        if not self.thread or not self.thread.is_alive():
            self.stop_event.clear()
            self.thread = threading.Thread(target=self.run, daemon=True, name="ReachHealth")
            self.thread.start()
        return self

    def stop(self) -> None:
        if hasattr(self.stop_event, "set"):
            self.stop_event.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=3)
