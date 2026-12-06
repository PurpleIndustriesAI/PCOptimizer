"""Windows device and error sound event logger.

Captures two classes of unexplained audio dings without requiring third party
packages:

1. Device arrival and removal events (WM_DEVICECHANGE) that play Windows
   hardware insert and remove sounds.
2. Live WASAPI audio session bursts (native ctypes COM against
   IAudioSessionManager2 and IAudioMeterInformation), specifically catching
   Windows System Sounds (MessageBeep, Critical Stop, Exclamation, Default
   Beep) and sudden bursts from background applications such as remote desktop
   clients or launchers while a game is running.

Events are written to %LOCALAPPDATA%/PCOptimizer/sound-events.jsonl with the
source process, peak level, and active foreground window so every unexpected
ding can be traced immediately.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import json
import os
import threading
import time

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None
try:
    import win32gui
    import win32api
    import win32process
except Exception:  # pragma: no cover - pywin32 only on Windows
    win32gui = None

from . import store

LOG_PATH = store.DATA_DIR / "sound-events.jsonl"
LOG_MAX_BYTES = 512 * 1024

WM_DEVICECHANGE = 0x0219
WM_QUIT = 0x0012
DBT_DEVICEARRIVAL = 0x8000
DBT_DEVICEREMOVECOMPLETE = 0x8004
DBT_DEVNODES_CHANGED = 0x0007

_EVENT_NAMES = {
    DBT_DEVICEARRIVAL: "device_arrived",
    DBT_DEVICEREMOVECOMPLETE: "device_removed",
    DBT_DEVNODES_CHANGED: "device_nodes_changed",
}

AUDIO_POLL_SECONDS = 0.25
AUDIO_PEAK_THRESHOLD = 0.005
AUDIO_COOLDOWN_SECONDS = 2.0


def classify_device_event(wparam):
    """Map a WM_DEVICECHANGE wParam to a readable event name, or None."""
    return _EVENT_NAMES.get(int(wparam) & 0xFFFFFFFF)


def classify_audio_burst(
    is_system_sound: bool,
    process_name: str,
    peak: float,
    was_active: bool,
    foreground_process: str = "",
) -> str | None:
    """Pure classifier deciding whether a WASAPI peak transition is a notable ding.

    Returns ``"system_sound"`` for Windows System Sounds spikes (MessageBeep,
    error dings, notification chimes), ``"background_audio_burst"`` when a
    non-foreground background app suddenly starts emitting audio (for example
    a remote desktop client forwarding a remote Windows error sound), or
    ``None`` for steady audio or foreground game/media playback.
    """
    if peak < AUDIO_PEAK_THRESHOLD or was_active:
        return None
    if is_system_sound:
        return "system_sound"
    proc = (process_name or "").strip().lower()
    fg = (foreground_process or "").strip().lower()
    if proc and fg and proc == fg:
        return None
    if proc:
        return "background_audio_burst"
    return None


# --------------------------------------------------------------------------- #
# Minimal native COM/WASAPI ctypes helpers (Windows only, zero extra deps).
# --------------------------------------------------------------------------- #
class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(text: str) -> _GUID:
    import uuid
    u = uuid.UUID(text)
    g = _GUID()
    g.Data1 = u.time_low
    g.Data2 = u.time_mid
    g.Data3 = u.time_hi_version
    b = u.bytes[8:]
    for i in range(8):
        g.Data4[i] = b[i]
    return g


if os.name == "nt":
    _CLSID_MMDeviceEnumerator = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
    _IID_IMMDeviceEnumerator = _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
    _IID_IAudioSessionManager2 = _guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
    _IID_IAudioSessionControl2 = _guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
    _IID_IAudioMeterInformation = _guid("C02216F6-8C67-4B5B-9D00-D008E73E0064")

    _VT_QI = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))
    _VT_RELEASE = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    _VT_GET_DEFAULT_EP = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))
    _VT_ACTIVATE = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID), wt.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    _VT_GET_SESS_ENUM = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    _VT_GET_COUNT = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))
    _VT_GET_SESSION = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))
    _VT_GET_STATE = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))
    _VT_GET_PID = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wt.DWORD))
    _VT_IS_SYS = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
    _VT_GET_PEAK = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float))


def _vtable(ptr: ctypes.c_void_p, index: int, proto):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return proto(vtbl[index])


def _com_release(ptr):
    if ptr:
        try:
            _vtable(ptr, 2, _VT_RELEASE)(ptr)
        except Exception:
            pass


def sample_audio_sessions() -> list[dict]:
    """Snapshot active WASAPI audio sessions with PID, system flag, and peak."""
    if os.name != "nt":
        return []
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wt.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID), ctypes.c_void_p, wt.DWORD,
        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long

    hr_init = ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
    enum_ptr = ctypes.c_void_p()
    dev_ptr = ctypes.c_void_p()
    mgr_ptr = ctypes.c_void_p()
    se_ptr = ctypes.c_void_p()
    results = []
    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(_CLSID_MMDeviceEnumerator), None, 23,
            ctypes.byref(_IID_IMMDeviceEnumerator), ctypes.byref(enum_ptr),
        )
        if hr != 0 or not enum_ptr.value:
            return []
        # IMMDeviceEnumerator::GetDefaultAudioEndpoint = vtable index 4 (eRender=0, eMultimedia=1)
        if _vtable(enum_ptr, 4, _VT_GET_DEFAULT_EP)(enum_ptr, 0, 1, ctypes.byref(dev_ptr)) != 0 or not dev_ptr.value:
            return []
        # IMMDevice::Activate = vtable index 3
        if _vtable(dev_ptr, 3, _VT_ACTIVATE)(dev_ptr, ctypes.byref(_IID_IAudioSessionManager2), 23, None, ctypes.byref(mgr_ptr)) != 0 or not mgr_ptr.value:
            return []
        # IAudioSessionManager2::GetSessionEnumerator = vtable index 5
        if _vtable(mgr_ptr, 5, _VT_GET_SESS_ENUM)(mgr_ptr, ctypes.byref(se_ptr)) != 0 or not se_ptr.value:
            return []
        count = ctypes.c_int(0)
        if _vtable(se_ptr, 3, _VT_GET_COUNT)(se_ptr, ctypes.byref(count)) != 0:
            return []
        for idx in range(count.value):
            sc_ptr = ctypes.c_void_p()
            sc2_ptr = ctypes.c_void_p()
            meter_ptr = ctypes.c_void_p()
            try:
                if _vtable(se_ptr, 4, _VT_GET_SESSION)(se_ptr, idx, ctypes.byref(sc_ptr)) != 0 or not sc_ptr.value:
                    continue
                if _vtable(sc_ptr, 0, _VT_QI)(sc_ptr, ctypes.byref(_IID_IAudioSessionControl2), ctypes.byref(sc2_ptr)) != 0 or not sc2_ptr.value:
                    continue
                state = ctypes.c_int(0)
                _vtable(sc2_ptr, 3, _VT_GET_STATE)(sc2_ptr, ctypes.byref(state))
                pid = wt.DWORD(0)
                # IAudioSessionControl2: GetSessionIdentifier=12, GetSessionInstanceIdentifier=13, GetProcessId=14, IsSystemSoundsSession=15
                _vtable(sc2_ptr, 14, _VT_GET_PID)(sc2_ptr, ctypes.byref(pid))
                is_sys = (_vtable(sc2_ptr, 15, _VT_IS_SYS)(sc2_ptr) == 0)
                peak_val = 0.0
                if _vtable(sc_ptr, 0, _VT_QI)(sc_ptr, ctypes.byref(_IID_IAudioMeterInformation), ctypes.byref(meter_ptr)) == 0 and meter_ptr.value:
                    pv = ctypes.c_float(0.0)
                    if _vtable(meter_ptr, 3, _VT_GET_PEAK)(meter_ptr, ctypes.byref(pv)) == 0:
                        peak_val = float(pv.value)
                pname = ""
                if psutil is not None and pid.value:
                    try:
                        pname = psutil.Process(int(pid.value)).name()
                    except Exception:
                        pass
                results.append({
                    "pid": int(pid.value),
                    "process": pname,
                    "state": int(state.value),
                    "is_system_sound": bool(is_sys),
                    "peak": round(peak_val, 4),
                })
            finally:
                _com_release(meter_ptr)
                _com_release(sc2_ptr)
                _com_release(sc_ptr)
    finally:
        _com_release(se_ptr)
        _com_release(mgr_ptr)
        _com_release(dev_ptr)
        _com_release(enum_ptr)
        if hr_init in (0, 1):
            try:
                ole32.CoUninitialize()
            except Exception:
                pass
    return results


class SoundEventWatch:
    """Background watcher that logs device change sounds and WASAPI error dings.

    Uses the same start/stop lifecycle and named singleton mutex as the other
    PC Optimizer background watches.
    """

    def __init__(self):
        self._running = False
        self._thread = None
        self._audio_thread = None
        self._thread_id = None
        self._hwnd = None
        self._mutex = None
        self._log_lock = threading.Lock()
        self.stats = {"logged": 0, "device_events": 0, "audio_events": 0}

    def start(self):
        if self._running or win32gui is None:
            return self
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
        k.CreateMutexW.restype = wt.HANDLE
        h = k.CreateMutexW(None, False, "Local\\PCOptimizerSoundEvents")
        if not h or ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return self
        self._mutex = (k, h)
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="SoundEventWatch")
        self._thread.start()
        self._audio_thread = threading.Thread(target=self._audio_loop, daemon=True, name="SoundAudioWatch")
        self._audio_thread.start()
        return self

    def _run(self):
        self._thread_id = win32api.GetCurrentThreadId()
        wc = win32gui.WNDCLASS()
        wc.lpszClassName = "PCOptSoundEventWatch"
        wc.lpfnWndProc = {WM_DEVICECHANGE: self._on_device_change}
        try:
            atom = win32gui.RegisterClass(wc)
        except Exception:
            atom = wc.lpszClassName  # already registered
        self._hwnd = win32gui.CreateWindow(atom, "PCOptSoundEventWatch", 0,
                                           0, 0, 0, 0, 0, 0, 0, None)
        win32gui.PumpMessages()

    def _audio_loop(self):
        # Lower thread priority so audio polling never competes with games.
        try:
            ctypes.windll.kernel32.SetThreadPriority(
                ctypes.windll.kernel32.GetCurrentThread(), -2  # THREAD_PRIORITY_LOWEST
            )
        except Exception:
            pass
        active_state: dict[tuple[int, bool], bool] = {}
        last_logged: dict[tuple[int, bool], float] = {}
        while self._running:
            try:
                sessions = sample_audio_sessions()
                now = time.time()
                fg_title, fg_proc = self._foreground()
                seen_keys = set()
                for sess in sessions:
                    key = (sess["pid"], sess["is_system_sound"])
                    seen_keys.add(key)
                    peak = sess["peak"]
                    is_now_active = peak >= AUDIO_PEAK_THRESHOLD
                    was_active = active_state.get(key, False)
                    active_state[key] = is_now_active
                    kind = classify_audio_burst(
                        sess["is_system_sound"],
                        sess["process"],
                        peak,
                        was_active,
                        fg_proc,
                    )
                    if kind and (now - last_logged.get(key, 0.0) >= AUDIO_COOLDOWN_SECONDS):
                        last_logged[key] = now
                        self._log(
                            kind,
                            extra={
                                "source_pid": sess["pid"],
                                "source_process": sess["process"] or ("SystemSounds" if sess["is_system_sound"] else ""),
                                "is_system_sound": sess["is_system_sound"],
                                "peak": peak,
                            },
                            fg=(fg_title, fg_proc),
                        )
                        self.stats["audio_events"] += 1
                for stale in list(active_state):
                    if stale not in seen_keys:
                        active_state.pop(stale, None)
            except Exception:
                pass
            time.sleep(AUDIO_POLL_SECONDS)

    def _on_device_change(self, hwnd, msg, wparam, lparam):
        name = classify_device_event(wparam)
        if name:
            self._log(name)
            self.stats["device_events"] += 1
        return True

    def _foreground(self):
        try:
            fh = win32gui.GetForegroundWindow()
            title = win32gui.GetWindowText(fh) if fh else ""
            proc = ""
            if psutil is not None and fh:
                _, pid = win32process.GetWindowThreadProcessId(fh)
                try:
                    proc = psutil.Process(pid).name()
                except Exception:
                    pass
            return title, proc
        except Exception:
            return "", ""

    def _log(self, event, extra=None, fg=None):
        title, proc = fg if fg is not None else self._foreground()
        rec = {"epoch": time.time(), "event": event,
               "foreground_title": title, "foreground_process": proc}
        if extra:
            rec.update(extra)
        with self._log_lock:
            try:
                store.DATA_DIR.mkdir(parents=True, exist_ok=True)
                if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
                    tail = LOG_PATH.read_text(encoding="utf-8").splitlines()[-2000:]
                    LOG_PATH.write_text("\n".join(tail) + "\n", encoding="utf-8")
                with LOG_PATH.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                self.stats["logged"] += 1
            except OSError:
                pass

    def is_alive(self):
        return bool(self._running and self._thread and self._thread.is_alive())

    def stop(self):
        self._running = False
        if self._thread_id:
            try:
                win32api.PostThreadMessage(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(2)
        if self._audio_thread and self._audio_thread.is_alive():
            self._audio_thread.join(2)
        if self._mutex:
            try:
                self._mutex[0].CloseHandle(self._mutex[1])
            except Exception:
                pass
            self._mutex = None


def recent_events(limit: int = 30):
    """Return the most recent logged device and sound events."""
    try:
        lines = LOG_PATH.read_text(encoding="utf-8").splitlines()[-int(limit):]
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
        return out
    except OSError:
        return []
