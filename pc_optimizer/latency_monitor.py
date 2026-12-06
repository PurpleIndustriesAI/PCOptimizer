"""Always-on, user-toggleable internet latency monitor.

Continuously samples round-trip latency, jitter and loss to a neutral target
(1.1.1.1 by default) and logs each cycle to
``%LOCALAPPDATA%/PCOptimizer/latency.jsonl`` so the user can see data, internet
speed and ping trends over time, not just a one-off benchmark.

Everything is user adjustable through settings, so the monitor is a real toggle
and metric rather than a fixed probe:

* ``latency_monitor_enabled``  -- on/off toggle (default on)
* ``latency_target``           -- IP to probe (default 1.1.1.1)
* ``latency_warn_ms``          -- adjustable warn threshold in ms (default 120)
* ``latency_bad_ms``           -- adjustable bad threshold in ms (default warn*2)
* ``latency_interval_s``       -- seconds between sample bursts (default 15)
* ``latency_samples``          -- pings per burst (default 5)

It reuses ``netmetrics`` for the actual probing (hidden ICMP, no route change)
and its ``stats`` for median/p95/jitter/loss, so it adds a monitor, not a second
network stack. Probing is a handful of ICMP echoes per cycle, so it stays light
enough to run during a game, where ping data matters most.

Note on scope: this measures and warns on *our* path to a neutral endpoint. A
huge ping to a specific distant game server (for example 1576 ms to a Los
Angeles server) is dominated by that server's distance and load, which no local
setting can fix; local tuning (QoS, DNS, bufferbloat) mainly helps jitter and
loss. The monitor makes that distinction visible instead of implying a local fix.
"""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time

from . import store

LOG_PATH = store.DATA_DIR / "latency.jsonl"
LOG_MAX_BYTES = 512 * 1024
KEEP_LINES = 2000

SETTING_ENABLED = "latency_monitor_enabled"
SETTING_TARGET = "latency_target"
SETTING_WARN_MS = "latency_warn_ms"
SETTING_BAD_MS = "latency_bad_ms"
SETTING_INTERVAL = "latency_interval_s"
SETTING_SAMPLES = "latency_samples"

DEFAULT_TARGET = "1.1.1.1"
DEFAULT_WARN_MS = 120.0
DEFAULT_INTERVAL_S = 15.0
DEFAULT_SAMPLES = 5
TIMEOUT_MS = 1000
GAP_S = 0.2


# --------------------------------------------------------------------------- #
# Pure logic (platform independent, unit tested).
# --------------------------------------------------------------------------- #
def classify(st: dict, warn_ms: float, bad_ms: float | None = None) -> str:
    """Status for one latency stats dict against adjustable thresholds.

    ``down`` no replies; ``bad`` heavy loss or over bad_ms; ``warn`` any loss or
    over warn_ms; ``ok`` otherwise. Jitter and loss are weighted because games
    feel spikes and drops more than steady latency.
    """
    if not st or not st.get("received"):
        return "down"
    bad_ms = bad_ms if bad_ms is not None else warn_ms * 2
    marker = st.get("p95_ms") or st.get("median_ms") or 0.0
    loss = st.get("loss_pct", 0.0) or 0.0
    if loss >= 10.0 or marker >= bad_ms:
        return "bad"
    if loss > 0.0 or marker >= warn_ms:
        return "warn"
    return "ok"


def read_config(settings: dict) -> dict:
    """Resolve the adjustable monitor settings from a settings dict, with the
    documented defaults applied. Pure; no I/O."""
    def _num(key, default, lo, hi):
        try:
            return max(lo, min(hi, float(settings.get(key, default))))
        except (TypeError, ValueError):
            return default

    warn = _num(SETTING_WARN_MS, DEFAULT_WARN_MS, 1.0, 5000.0)
    bad = _num(SETTING_BAD_MS, warn * 2, 1.0, 10000.0)
    return {
        "enabled": bool(settings.get(SETTING_ENABLED, True)),
        "target": str(settings.get(SETTING_TARGET, DEFAULT_TARGET) or DEFAULT_TARGET),
        "warn_ms": warn,
        "bad_ms": bad,
        "interval_s": _num(SETTING_INTERVAL, DEFAULT_INTERVAL_S, 2.0, 3600.0),
        "samples": int(_num(SETTING_SAMPLES, DEFAULT_SAMPLES, 1, 30)),
    }


# --------------------------------------------------------------------------- #
# Probing.
# --------------------------------------------------------------------------- #
def _source_ip() -> str:
    """Local source address for the default route (no traffic is sent)."""
    import socket

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("1.1.1.1", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return "127.0.0.1"


def measure(target: str = DEFAULT_TARGET, samples: int = DEFAULT_SAMPLES,
            warn_ms: float = DEFAULT_WARN_MS, bad_ms: float | None = None) -> dict:
    """One burst of pings to ``target``; returns netmetrics stats plus target and
    status. Safe to call on demand (CLI) or from the monitor loop."""
    from . import netmetrics

    src = _source_ip()
    collected = []
    for i in range(max(1, int(samples))):
        collected.append(netmetrics.ping_from(src, target, TIMEOUT_MS))
        if i < samples - 1:
            time.sleep(GAP_S)
    st = netmetrics.stats(collected)
    st["target"] = target
    st["source"] = src
    st["status"] = classify(st, warn_ms, bad_ms)
    return st


# --------------------------------------------------------------------------- #
# Always-on monitor.
# --------------------------------------------------------------------------- #
class LatencyMonitor:
    """Background latency monitor. Same start/stop lifecycle as the other
    PC Optimizer watches, single-instance via a named mutex."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._running = False
        self._thread = None
        self._mutex = None
        self._log_lock = threading.Lock()
        self.last = None
        self.stats = {"bursts": 0, "warns": 0}

    def start(self):
        if self._running or os.name != "nt":
            return self
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        from ctypes import wintypes as wt
        k.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
        k.CreateMutexW.restype = wt.HANDLE
        handle = k.CreateMutexW(None, False, "Local\\PCOptimizerLatencyMonitor")
        if not handle or ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return self
        self._mutex = (k, handle)
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="LatencyMonitor")
        self._thread.start()
        return self

    def stop(self):
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(3)
        if self._mutex:
            try:
                self._mutex[0].CloseHandle(self._mutex[1])
            except Exception:
                pass
            self._mutex = None

    def is_alive(self):
        return bool(self._running and self._thread and self._thread.is_alive())

    def _run(self):
        try:
            ctypes.windll.kernel32.SetThreadPriority(
                ctypes.windll.kernel32.GetCurrentThread(), -1)
        except Exception:
            pass
        while self._running:
            cfg = self._config()
            interval = cfg["interval_s"]
            if cfg["enabled"]:
                try:
                    st = measure(cfg["target"], cfg["samples"], cfg["warn_ms"], cfg["bad_ms"])
                    self._emit(st)
                    self.last = st
                    self.stats["bursts"] += 1
                    if st.get("status") in ("warn", "bad", "down"):
                        self.stats["warns"] += 1
                except Exception:
                    pass
            # Sleep in short slices so stop() is responsive.
            waited = 0.0
            while self._running and waited < interval:
                time.sleep(min(1.0, interval - waited))
                waited += 1.0

    def _config(self):
        try:
            return read_config(store.load_settings())
        except (OSError, ValueError):
            return read_config({})

    def _emit(self, st):
        record = {"epoch": time.time(), "target": st.get("target"),
                  "status": st.get("status"), "median_ms": st.get("median_ms"),
                  "p95_ms": st.get("p95_ms"), "jitter_ms": st.get("jitter_ms"),
                  "loss_pct": st.get("loss_pct"), "sent": st.get("sent"),
                  "received": st.get("received")}
        with self._log_lock:
            try:
                store.DATA_DIR.mkdir(parents=True, exist_ok=True)
                if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
                    tail = LOG_PATH.read_text(encoding="utf-8").splitlines()[-KEEP_LINES:]
                    LOG_PATH.write_text("\n".join(tail) + "\n", encoding="utf-8")
                with LOG_PATH.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError:
                pass


def recent(limit: int = 30):
    """Most recent logged latency samples."""
    try:
        lines = LOG_PATH.read_text(encoding="utf-8").splitlines()[-int(limit):]
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


def get_config() -> dict:
    try:
        return read_config(store.load_settings())
    except (OSError, ValueError):
        return read_config({})


def set_config(enabled=None, target=None, warn_ms=None, bad_ms=None,
               interval_s=None, samples=None) -> bool:
    """Persist any of the adjustable fields the user passes; the running monitor
    picks them up on its next cycle."""
    try:
        s = store.load_settings()
        if enabled is not None:
            s[SETTING_ENABLED] = bool(enabled)
        if target is not None:
            s[SETTING_TARGET] = str(target)
        if warn_ms is not None:
            s[SETTING_WARN_MS] = float(warn_ms)
        if bad_ms is not None:
            s[SETTING_BAD_MS] = float(bad_ms)
        if interval_s is not None:
            s[SETTING_INTERVAL] = float(interval_s)
        if samples is not None:
            s[SETTING_SAMPLES] = int(samples)
        return store.save_settings(s)
    except (OSError, ValueError):
        return False
