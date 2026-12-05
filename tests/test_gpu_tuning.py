"""GPU tuning: unelevated readouts, profile requests and the automatic governor."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from pc_optimizer import gpu_tuning as gt

# Source tree: <repo>/agent; installed package: pc_optimizer/agent.
AGENT = next((p for p in (Path(__file__).resolve().parent.parent / "agent" / "TuningAgent.ps1",
                          Path(gt.__file__).resolve().parent / "agent" / "TuningAgent.ps1") if p.exists()),
             Path("TuningAgent.ps1"))


@pytest.fixture
def approved(tmp_path, monkeypatch):
    path = tmp_path / "approved.json"
    path.write_text(json.dumps({"profiles": {
        "cool": {"fan_curve": [[40, 30], [80, 100]]},
        "game": {"graphics_offset_mhz": 100, "memory_offset_mhz": 500},
        "cs2": {"memory_offset_mhz": 250, "games": ["cs2.exe"]},
    }}), encoding="utf-8")
    monkeypatch.setattr(gt, "APPROVED_FILE", path)
    monkeypatch.setattr(gt, "REQUEST_FILE", tmp_path / "request.json")
    monkeypatch.setattr(gt, "_signal_agent", lambda: True)
    return tmp_path


def test_decode_reasons_names_bits():
    assert gt.decode_reasons(0x1 | 0x40) == ["idle", "hardware_thermal"]
    assert gt.DANGER_REASONS & 0x40 and not gt.DANGER_REASONS & 0x1


def test_unapproved_profile_is_rejected_without_writing(approved):
    assert gt.request_profile("turbo9000")["status"] == "rejected"
    assert not (approved / "request.json").exists()


def test_request_carries_only_name_and_optional_offsets(approved):
    assert gt.request_profile("game", "test", memory_offset_mhz=250)["status"] == "requested"
    req = json.loads((approved / "request.json").read_text(encoding="utf-8"))
    assert req["profile"] == "game" and req["memory_offset_mhz"] == 250 and "graphics_offset_mhz" not in req


def test_governor_requests_on_transitions_only(approved):
    calls = []
    gov = gt.TuningGovernor(request=lambda name, reason="": calls.append(name) or {"status": "requested"},
                            status=lambda: {"state": "running"})
    gov.sync(["gmod.exe"]); gov.sync(["gmod.exe"]); gov.sync(["cs2.exe"]); gov.sync([])
    assert calls == ["game", "cs2", "stock"]


def test_governor_disabled_or_agent_missing_does_nothing(approved):
    calls = []
    req = lambda name, reason="": calls.append(name) or {"status": "requested"}
    gt.TuningGovernor(request=req, status=lambda: {"state": "not_installed"}).sync(["gmod.exe"])
    off = gt.TuningGovernor(request=req, status=lambda: {"state": "running"}, enabled=lambda: False)
    off.sync(["gmod.exe"])
    assert calls == ["stock"]


@pytest.mark.skipif(sys.platform != "win32", reason="NVML on Windows")
def test_live_snapshot_reads_without_admin():
    snap = gt.read_snapshot()
    if "error" in snap:
        pytest.skip(snap["error"])
    assert snap["power_limit_w"] and snap["graphics_offset"]["min"] < 0 < snap["graphics_offset"]["max"]


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell agent")
def test_agent_self_test_validates_and_clamps():
    done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-File", str(AGENT), "-SelfTest"], capture_output=True, text=True, timeout=60,
                          creationflags=0x08000000)
    assert done.returncode == 0, done.stdout + done.stderr
    assert all(json.loads(done.stdout.strip().splitlines()[-1]).values())
