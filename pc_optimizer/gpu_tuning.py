"""GPU readouts and tuning requests (the unelevated half of GPU tuning).

Reads go straight to nvml.dll through ctypes and need no rights: clocks, offsets
with their supported range, power and its limit, temperature, fan, clock event
(throttle) reasons and the PCIe replay counter.

Writes need administrator rights, so this process never makes them. It asks the
PC Optimizer Tuning Agent, a SYSTEM task installed under Program Files, to switch
to a named profile. The agent only knows profiles from an admin-owned allowlist,
re-checks every value against hard bounds, journals each change, never touches
the power limit or the clock lock (owned by the MoonlightCrew-GpuPowerCap task),
and reverts on heat, throttling, PCIe replays or new WHEA / Kernel-Power events.
A user process can therefore pick "stock" or an approved profile, nothing else.
"""
import ctypes
import json
import logging
import os
import sys
import time
from ctypes import byref, c_char_p, c_int, c_uint, c_ulonglong
from pathlib import Path
from typing import Dict, Optional

from . import store

log = logging.getLogger(__name__)

NVML_PATH = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvml.dll"
PROGRAM_DATA = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "PCOptimizer" / "Tuning"
APPROVED_FILE = PROGRAM_DATA / "approved.json"
AGENT_STATUS_FILE = PROGRAM_DATA / "status.json"
AGENT_JOURNAL = PROGRAM_DATA / "journal.jsonl"
REQUEST_FILE = store.DATA_DIR / "tuning-request.json"
REQUEST_EVENT = "Global\\PCOptimizerTuningRequest"
EVENT_MODIFY_STATE = 0x0002

CLOCK_GRAPHICS, CLOCK_MEMORY = 0, 2
# nvmlClocksEventReasons bits
CLOCK_EVENT_REASONS = {
    0x1: "idle", 0x2: "application_clocks", 0x4: "software_power_cap", 0x8: "hardware_slowdown",
    0x10: "sync_boost", 0x20: "software_thermal", 0x40: "hardware_thermal", 0x80: "hardware_power_brake",
    0x100: "display_clocks",
}
DANGER_REASONS = 0x8 | 0x20 | 0x40 | 0x80


class _ClockOffset(ctypes.Structure):
    _fields_ = [("version", c_uint), ("type", c_uint), ("pstate", c_uint),
                ("clockOffsetMHz", c_int), ("minClockOffsetMHz", c_int), ("maxClockOffsetMHz", c_int)]


def decode_reasons(mask: int):
    return [name for bit, name in CLOCK_EVENT_REASONS.items() if mask & bit]


class NvmlReader:
    """Read-only NVML session for GPU 0."""

    def __init__(self, path: Path = NVML_PATH):
        self.nv = ctypes.WinDLL(str(path))
        self.nv.nvmlErrorString.restype = c_char_p
        self._check(self.nv.nvmlInit_v2(), "nvmlInit_v2")
        self.handle = ctypes.c_void_p()
        self._check(self.nv.nvmlDeviceGetHandleByIndex_v2(0, byref(self.handle)), "GetHandleByIndex")

    def _check(self, rc: int, call: str) -> None:
        if rc != 0:
            raise OSError(rc, f"{call}: {self.nv.nvmlErrorString(rc).decode()}")

    def _uint(self, fn: str, *args) -> Optional[int]:
        value = c_uint()
        rc = getattr(self.nv, fn)(self.handle, *args, byref(value))
        return value.value if rc == 0 else None

    def offset(self, clock_type: int) -> Optional[Dict[str, int]]:
        o = _ClockOffset(version=ctypes.sizeof(_ClockOffset) | (1 << 24), type=clock_type, pstate=0)
        if self.nv.nvmlDeviceGetClockOffsets(self.handle, byref(o)) != 0:
            return None
        return {"mhz": o.clockOffsetMHz, "min": o.minClockOffsetMHz, "max": o.maxClockOffsetMHz}

    def snapshot(self) -> Dict:
        reasons = c_ulonglong()
        rc = self.nv.nvmlDeviceGetCurrentClocksEventReasons(self.handle, byref(reasons))
        mask = reasons.value if rc == 0 else None
        power = self._uint("nvmlDeviceGetPowerUsage")
        limit = self._uint("nvmlDeviceGetEnforcedPowerLimit")
        policy = c_uint()
        policy_rc = self.nv.nvmlDeviceGetFanControlPolicy_v2(self.handle, 0, byref(policy))
        return {
            "time": time.time(),
            "graphics_mhz": self._uint("nvmlDeviceGetClockInfo", CLOCK_GRAPHICS),
            "memory_mhz": self._uint("nvmlDeviceGetClockInfo", CLOCK_MEMORY),
            "graphics_offset": self.offset(CLOCK_GRAPHICS),
            "memory_offset": self.offset(CLOCK_MEMORY),
            "power_w": round(power / 1000, 1) if power is not None else None,
            "power_limit_w": round(limit / 1000, 1) if limit is not None else None,
            "temperature_c": self._uint("nvmlDeviceGetTemperature", 0),
            "fan_pct": self._uint("nvmlDeviceGetFanSpeed_v2", 0),
            "fan_target_pct": self._uint("nvmlDeviceGetTargetFanSpeed", 0),
            "fan_manual": bool(policy.value) if policy_rc == 0 else None,
            "utilization_pct": self._utilization(),
            "clock_event_mask": mask,
            "clock_events": decode_reasons(mask) if mask is not None else None,
            "danger": bool(mask & DANGER_REASONS) if mask is not None else None,
            "pcie_replays": self._uint("nvmlDeviceGetPcieReplayCounter"),
        }

    def _utilization(self) -> Optional[int]:
        class Util(ctypes.Structure):
            _fields_ = [("gpu", c_uint), ("memory", c_uint)]
        u = Util()
        return u.gpu if self.nv.nvmlDeviceGetUtilizationRates(self.handle, byref(u)) == 0 else None

    def close(self) -> None:
        self.nv.nvmlShutdown()


def read_snapshot() -> Dict:
    """One-shot reading; returns {"error": ...} instead of raising."""
    if sys.platform != "win32" or not NVML_PATH.exists():
        return {"error": "NVML is not available"}
    try:
        reader = NvmlReader()
        try:
            return reader.snapshot()
        finally:
            reader.close()
    except OSError as exc:
        return {"error": str(exc)}


# --- requests to the SYSTEM agent ---------------------------------------------------------------

def approved_profiles() -> Dict:
    try:
        return json.loads(APPROVED_FILE.read_text(encoding="utf-8")).get("profiles", {})
    except (OSError, ValueError):
        return {}


def agent_status() -> Dict:
    try:
        return json.loads(AGENT_STATUS_FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {"state": "not_installed"}
    except (OSError, ValueError) as exc:
        return {"state": "unreadable", "reason": str(exc)}


def request_profile(name: str, reason: str = "", graphics_offset_mhz: Optional[int] = None,
                    memory_offset_mhz: Optional[int] = None) -> Dict:
    """Ask the agent to switch profile. Offsets are optional slider values; the agent keeps them
    between 0 and the profile's stability-tested value, so they can only dial a profile down."""
    if name != "stock" and name not in approved_profiles():
        return {"status": "rejected", "reason": f"profile {name!r} is not approved"}
    request = {"profile": name, "reason": reason[:200], "requested_at": time.time(), "pid": os.getpid()}
    for key, value in (("graphics_offset_mhz", graphics_offset_mhz), ("memory_offset_mhz", memory_offset_mhz)):
        if value is not None:
            request[key] = int(value)
    store._atomic_write(REQUEST_FILE, request)
    return {"status": "requested", "profile": name, "signalled": _signal_agent()}


def _signal_agent() -> bool:
    if sys.platform != "win32":
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenEventW.restype = ctypes.c_void_p
    kernel32.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.SetEvent.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, REQUEST_EVENT)
    if not handle:
        return False
    try:
        return bool(kernel32.SetEvent(handle))
    finally:
        kernel32.CloseHandle(handle)


class TuningGovernor:
    """Game start -> the game's approved profile; last game exit -> stock. Requests only on change."""

    def __init__(self, request=request_profile, approved=approved_profiles,
                 enabled=lambda: True, status=agent_status):
        self.request, self.approved, self.enabled, self.status = request, approved, enabled, status
        self.current: Optional[str] = None
        self.last_result: Dict = {"status": "inactive"}

    def profile_for(self, game_names) -> str:
        profiles = self.approved()
        for name in game_names:
            key = (name or "").lower()
            for profile, spec in profiles.items():
                if key in [g.lower() for g in spec.get("games", [])]:
                    return profile
        return "game" if "game" in profiles else "stock"

    def sync(self, game_names) -> Dict:
        if self.status().get("state") in ("not_installed", "unreadable"):
            return {"status": "agent_unavailable"}
        target = self.profile_for(game_names) if (game_names and self.enabled()) else "stock"
        if target != self.current:
            self.last_result = self.request(target, reason=f"games={list(game_names)[:4]}")
            if self.last_result.get("status") == "requested":
                self.current = target
                log.info("Tuning profile requested: %s", target)
        return self.last_result
