import json
import socket

import psutil
import pytest

from pc_optimizer.desktop_ipc import ActivationServer, desktop_owner, forward_to_existing


@pytest.fixture
def server():
    server = ActivationServer(client_timeout=0.08).start()
    yield server
    server.close()
    server.thread.join(timeout=1)
    assert not server.thread.is_alive()


def request(server, payload=b"SHOW\n"):
    with socket.create_connection(("127.0.0.1", server.port), timeout=1) as conn:
        conn.sendall(payload)
        return conn.recv(64).strip()


def test_idle_client_cannot_block_future_launches(server):
    with socket.create_connection(("127.0.0.1", server.port), timeout=1):
        assert request(server) == b"OK"
    assert server.commands.get(timeout=1) == b"SHOW"


def test_disconnected_client_and_invalid_command_do_not_kill_listener(server):
    conn = socket.create_connection(("127.0.0.1", server.port), timeout=1)
    conn.close()
    assert request(server, b"INVALID\n") == b"INVALID"
    assert request(server, b"TAB:bench\n") == b"OK"
    assert server.thread.is_alive()


def test_busy_ui_acknowledges_without_waiting_for_tk(server):
    for _ in range(16):
        assert request(server) == b"OK"
    assert request(server) == b"BUSY"
    server.commands.get_nowait()
    assert request(server) == b"OK"


class Process:
    def __init__(self, pid): self.pid = pid
    def create_time(self): return 2.0
    def name(self): return "pythonw.exe"
    def cmdline(self): return ["pythonw.exe", "-m", "pc_optimizer", "--tray"]


def test_reused_pid_is_rejected():
    assert desktop_owner({"pid": 12, "port": 1234, "created": 1}, Process) == "stale"


def test_other_python_and_controller_are_rejected():
    class Other(Process):
        def cmdline(self): return ["pythonw.exe", "-m", "pc_optimizer.cli", "monitor"]
    assert desktop_owner({"pid": 12, "port": 1234}, Other) == "stale"


def test_unresponsive_valid_owner_is_never_terminated(tmp_path):
    lock = tmp_path / "ipc.json"
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
    lock.write_text(json.dumps({"pid": 12, "port": port, "created": 2}))
    assert forward_to_existing(lock, process_factory=Process)
    assert lock.exists()


def test_old_lock_removed_without_touching_reused_process(tmp_path):
    lock = tmp_path / "ipc.json"
    lock.write_text(json.dumps({"pid": 12, "port": 1234, "created": 1}))
    assert not forward_to_existing(lock, process_factory=Process)
    assert not lock.exists()


def test_access_denied_preserves_owner(tmp_path):
    def denied(pid): raise psutil.AccessDenied(pid)
    lock = tmp_path / "ipc.json"
    lock.write_text(json.dumps({"pid": 12, "port": 1234}))
    assert forward_to_existing(lock, process_factory=denied)
    assert lock.exists()


def test_quiet_launch_does_not_show_window(tmp_path, server):
    lock = tmp_path / "ipc.json"
    lock.write_text(json.dumps({"pid": 12, "port": server.port, "created": 2}))
    assert forward_to_existing(lock, quiet=True, process_factory=Process)
    assert server.commands.empty()
    assert forward_to_existing(lock, process_factory=Process)
    assert server.commands.get(timeout=1) == b"SHOW"
