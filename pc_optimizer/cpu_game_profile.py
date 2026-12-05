"""Game-time CPU responsiveness profile for the active Windows power plan.

While a game runs, the processor settings of the active scheme (AC only) are moved
to their most responsive values, and the user's own values come back when the
last game exits:

    energy performance preference   -> 0   (favour performance; Speed Shift / HWP)
    core parking minimum cores      -> 100 (no parked cores to wake)
    minimum processor state         -> 100 (no ramp up from idle clocks)
    boost mode                      -> 2   (aggressive)

None of these raise a power limit. Maximum processor state, the package power
limits (PL1/PL2) and the GPU caps are never written, so the peak a 300 W PSU
sees is unchanged; the CPU only reaches its existing turbo sooner and stays there
while frames are being produced.

The originals are saved to disk before anything is written, so a crash or power
loss mid-game is undone the next time the app starts. Everything goes through
powrprof.dll directly: no powercfg processes are spawned.
"""
import ctypes
import json
import logging
import sys
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Callable, Dict, Optional

from . import store

log = logging.getLogger(__name__)

SUB_PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"
# setting GUID -> (alias, value while gaming)
GAME_SETTINGS: Dict[str, tuple] = {
    "36687f9e-e3a5-4dbf-b1dc-15eb381c6863": ("PERFEPP", 0),
    "36687f9e-e3a5-4dbf-b1dc-15eb381c6864": ("PERFEPP1", 0),
    "0cc5b647-c1df-4637-891a-dec35c318583": ("CPMINCORES", 100),
    "893dee8e-2bef-41e0-89c6-b55d0929964c": ("PROCTHROTTLEMIN", 100),
    "be337238-0d82-4146-a960-4f3749d470c7": ("PERFBOOSTMODE", 2),
}
# Written by nothing in this module; listed so tests can prove it.
NEVER_WRITTEN = {
    "bc5038f7-23e0-4960-96da-33abaf5935ec": "PROCTHROTTLEMAX",
}
STATE_FILE = store.DATA_DIR / "cpu-game-profile.json"


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, text: str) -> "GUID":
        u = uuid.UUID(text)
        g = cls(u.time_low, u.time_mid, u.time_hi_version)
        g.Data4[:] = list(u.bytes[8:])
        return g

    def __str__(self) -> str:
        # The in-memory GUID layout is the little-endian UUID byte order.
        return str(uuid.UUID(bytes_le=ctypes.string_at(ctypes.addressof(self), 16)))


class PowrProf:
    """Typed powrprof.dll calls for one value index on the active scheme."""

    def __init__(self):
        dll = ctypes.WinDLL("powrprof")
        self._get_active = dll.PowerGetActiveScheme
        self._get_active.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.POINTER(GUID))]
        self._read = dll.PowerReadACValueIndex
        self._read.argtypes = [wintypes.HANDLE, ctypes.POINTER(GUID), ctypes.POINTER(GUID),
                               ctypes.POINTER(GUID), ctypes.POINTER(wintypes.DWORD)]
        self._write = dll.PowerWriteACValueIndex
        self._write.argtypes = [wintypes.HANDLE, ctypes.POINTER(GUID), ctypes.POINTER(GUID),
                                ctypes.POINTER(GUID), wintypes.DWORD]
        self._set_active = dll.PowerSetActiveScheme
        self._set_active.argtypes = [wintypes.HANDLE, ctypes.POINTER(GUID)]
        self._local_free = ctypes.WinDLL("kernel32").LocalFree
        self._local_free.argtypes = [wintypes.HLOCAL]

    def active_scheme(self) -> str:
        ptr = ctypes.POINTER(GUID)()
        _check(self._get_active(None, ctypes.byref(ptr)), "PowerGetActiveScheme")
        try:
            return str(ptr.contents)
        finally:
            self._local_free(ctypes.cast(ptr, ctypes.c_void_p))

    def read(self, scheme: str, setting: str) -> int:
        value = wintypes.DWORD()
        _check(self._read(None, ctypes.byref(GUID.parse(scheme)), ctypes.byref(GUID.parse(SUB_PROCESSOR)),
                          ctypes.byref(GUID.parse(setting)), ctypes.byref(value)), "PowerReadACValueIndex")
        return int(value.value)

    def write(self, scheme: str, setting: str, value: int) -> None:
        if setting in NEVER_WRITTEN:
            raise ValueError(f"{NEVER_WRITTEN[setting]} is never changed by the game profile")
        _check(self._write(None, ctypes.byref(GUID.parse(scheme)), ctypes.byref(GUID.parse(SUB_PROCESSOR)),
                           ctypes.byref(GUID.parse(setting)), value), "PowerWriteACValueIndex")

    def apply(self, scheme: str) -> None:
        # Re-activating the scheme makes the power manager pick up the new indexes.
        _check(self._set_active(None, ctypes.byref(GUID.parse(scheme))), "PowerSetActiveScheme")


def _check(rc: int, call: str) -> None:
    if rc != 0:
        raise OSError(rc, f"{call} failed with Win32 error {rc}")


class CpuGameProfile:
    """Apply on the first game, restore after the last; survives crashes through STATE_FILE."""

    def __init__(self, api: Optional[PowrProf] = None, state_file: Optional[Path] = None,
                 enabled: Callable[[], bool] = lambda: True):
        self.api = api
        self.state_file = Path(state_file) if state_file is not None else store.DATA_DIR / "cpu-game-profile.json"
        self.enabled = enabled
        self.active = False
        self.last_result: Dict = {"status": "inactive"}

    def _powrprof(self) -> PowrProf:
        if self.api is None:
            self.api = PowrProf()
        return self.api

    def recover(self) -> Dict:
        """Undo a profile left applied by a crash or power loss."""
        if self.state_file.exists():
            log.warning("CPU game profile was still applied at startup; restoring the saved values")
            return self.restore()
        return self.last_result

    def sync(self, gaming_active: bool) -> Dict:
        if sys.platform != "win32":
            return self.last_result
        want = gaming_active and self.enabled()
        if want and not self.active:
            return self.apply()
        if not want and (self.active or self.state_file.exists()):
            return self.restore()
        return self.last_result

    def apply(self) -> Dict:
        try:
            api = self._powrprof()
            scheme = api.active_scheme()
            originals = {guid: api.read(scheme, guid) for guid in GAME_SETTINGS}
            # Saved first: a crash after this point is restored on the next start.
            store._atomic_write(self.state_file, {"scheme": scheme, "originals": originals})
            if not all(originals.get(guid) == value for guid, (_, value) in GAME_SETTINGS.items()):
                for guid, (_, value) in GAME_SETTINGS.items():
                    api.write(scheme, guid, value)
                api.apply(scheme)
            readback = {GAME_SETTINGS[g][0]: api.read(scheme, g) for g in GAME_SETTINGS}
            ok = all(readback[alias] == value for alias, value in GAME_SETTINGS.values())
            self.active = True
            self.last_result = {"status": "applied" if ok else "readback_mismatch", "scheme": scheme,
                                "values": readback,
                                "originals": {GAME_SETTINGS[g][0]: v for g, v in originals.items()},
                                "limits": "Responsiveness only: no power limit or maximum state was changed."}
            log.info("CPU game profile applied: %s (was %s)", readback, self.last_result["originals"])
        except (OSError, ValueError) as exc:
            log.error("CPU game profile could not be applied: %s", exc)
            rollback = self.restore()
            self.last_result = {"status": "failed", "reason": str(exc), "rollback": rollback.get("status")}
        return self.last_result

    def restore(self) -> Dict:
        try:
            saved = json.loads(self.state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.active = False
            return self.last_result
        except ValueError as exc:
            log.error("CPU game profile state unreadable, leaving the plan as it is: %s", exc)
            self.state_file.unlink(missing_ok=True)
            self.active = False
            return {"status": "restore_failed", "reason": str(exc)}
        try:
            api = self._powrprof()
            scheme = saved["scheme"]
            for guid, value in saved["originals"].items():
                if guid in GAME_SETTINGS:
                    api.write(scheme, guid, int(value))
            api.apply(scheme)
            self.state_file.unlink(missing_ok=True)
            self.active = False
            self.last_result = {"status": "restored", "scheme": scheme,
                                "values": {GAME_SETTINGS[g][0]: int(v) for g, v in saved["originals"].items()
                                           if g in GAME_SETTINGS}}
            log.info("CPU game profile restored: %s", self.last_result["values"])
        except (OSError, KeyError, ValueError) as exc:
            # Keep the state file so the next start retries the restore.
            self.last_result = {"status": "restore_failed", "reason": str(exc)}
            log.error("CPU game profile restore failed (will retry): %s", exc)
        return self.last_result
