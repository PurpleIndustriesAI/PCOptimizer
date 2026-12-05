"""Bounded desktop activation requests without calling Tk from a socket thread."""
import json
import logging
import queue
import socket
import threading

import psutil

log = logging.getLogger(__name__)
COMMANDS = frozenset((b"SHOW", b"TAB:bench", b"TAB:procs", b"TAB:media", b"TAB:tools"))


class ActivationServer:
    def __init__(self, client_timeout=0.75):
        self.commands = queue.Queue(maxsize=16)
        self.client_timeout = client_timeout
        self.stopped = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.25)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._listen, daemon=True, name="PCOptimizer_IPC")

    def start(self):
        self.thread.start()
        return self

    def _listen(self):
        while not self.stopped.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            # A stalled or disconnected client must not end the listener.
            with conn:
                try:
                    conn.settimeout(self.client_timeout)
                    data = b""
                    while len(data) < 64:
                        part = conn.recv(64 - len(data))
                        if not part:
                            break
                        data += part
                        if b"\n" in data or data.strip() in COMMANDS:
                            break
                    command = data.strip()
                    if command not in COMMANDS:
                        conn.sendall(b"INVALID\n")
                        continue
                    try:
                        self.commands.put_nowait(command)
                    except queue.Full:
                        conn.sendall(b"BUSY\n")
                    else:
                        # Acknowledges queued delivery, not a window already painted.
                        conn.sendall(b"OK\n")
                except OSError:
                    continue

    def close(self):
        self.stopped.set()
        self.sock.close()


def desktop_owner(data, process_factory=psutil.Process):
    """Return valid, stale or unknown, without changing any process."""
    try:
        pid = data["pid"]
        port = data["port"]
        if type(pid) is not int or pid <= 0 or type(port) is not int or not 0 < port < 65536:
            return "stale"
        proc = process_factory(pid)
        created = proc.create_time()
        if "created" in data and abs(created - float(data["created"])) > 0.01:
            return "stale"
        args = proc.cmdline()
        name = proc.name().lower()
        if name == "pc_optimizer.exe":
            return "valid" if all(a in ("--tray", "--gui", "gui") for a in args[1:]) else "stale"
        if name not in ("python.exe", "pythonw.exe"):
            return "stale"
        # Do not confuse the elevated monitor, another Python program or PID reuse
        # with the desktop application.
        if len(args) < 3 or args[1:3] != ["-m", "pc_optimizer"]:
            return "stale"
        return "valid" if all(a in ("--tray", "--gui", "gui") for a in args[3:]) else "stale"
    except psutil.AccessDenied:
        return "unknown"
    except (psutil.NoSuchProcess, psutil.ZombieProcess, KeyError, TypeError, ValueError):
        return "stale"


def forward_to_existing(lock_file, quiet=False, process_factory=psutil.Process):
    """True means keep the existing desktop; never terminate it on an IPC timeout."""
    try:
        original = lock_file.read_text(encoding="utf-8-sig")
        data = json.loads(original)
        state = desktop_owner(data, process_factory)
    except (OSError, ValueError):
        return False
    if state == "stale":
        try:
            if lock_file.read_text(encoding="utf-8-sig") == original:
                lock_file.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    if state == "unknown":
        log.warning("Desktop owner identity unavailable; preserving the existing process.")
        return True
    if quiet:
        return True
    try:
        with socket.create_connection(("127.0.0.1", data["port"]), timeout=2.0) as conn:
            conn.sendall(b"SHOW\n")
            reply = conn.recv(64).strip()
            if reply == b"OK":
                log.info("Desktop activation queued for PID %s.", data["pid"])
            else:
                log.warning("Desktop activation response: %r", reply)
    except OSError as exc:
        log.warning("Desktop activation unavailable; preserving PID %s: %s", data["pid"], exc)
    return True
