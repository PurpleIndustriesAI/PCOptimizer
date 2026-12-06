"""Central hidden-exec helper injects window suppression and preserves kwargs."""
import sys

from pc_optimizer import quiet_exec as qe


def _capture(monkeypatch, attr):
    captured = {}

    def fake(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return "ok"

    monkeypatch.setattr(qe.subprocess, attr, fake)
    return captured


def test_run_injects_no_window_on_windows(monkeypatch):
    captured = _capture(monkeypatch, "run")
    qe.run(["powershell", "-Command", "Get-Date"], timeout=5)
    assert captured["kwargs"]["timeout"] == 5          # caller kwargs preserved
    if sys.platform == "win32":
        assert captured["kwargs"]["creationflags"] & qe.CREATE_NO_WINDOW
        assert captured["kwargs"]["startupinfo"] is not None
    else:
        assert qe.CREATE_NO_WINDOW == 0                 # no-op passthrough off Windows


def test_preserves_existing_creationflags(monkeypatch):
    captured = _capture(monkeypatch, "Popen")
    qe.Popen(["cmd"], creationflags=0x00000010)         # CREATE_NEW_CONSOLE-style flag kept
    if sys.platform == "win32":
        assert captured["kwargs"]["creationflags"] & 0x00000010
        assert captured["kwargs"]["creationflags"] & qe.CREATE_NO_WINDOW


def test_check_output_and_call_wrappers_exist(monkeypatch):
    c1 = _capture(monkeypatch, "check_output")
    qe.check_output(["ipconfig"])
    c2 = _capture(monkeypatch, "call")
    qe.call(["whoami"])
    assert c1["args"] and c2["args"]
