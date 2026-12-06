"""Bulk download throttling and deprioritization while gaming (never pauses).

When a game is running, bulk launchers and cloud sync agents (Steam, OneDrive,
Epic, Battle.net, rclone) can saturate both disk I/O and uplink bandwidth,
causing bufferbloat ping spikes and frame hitches. This module keeps those
transfers running at a bounded pace rather than pausing them:

1. Lowers CPU and Windows I/O priority (BELOW_NORMAL + IOPRIO_VERYLOW) on
   active bulk downloaders while a game runs, and restores original priorities
   when toggled off or when the game exits. Requires no elevation.
2. Persists a positive Steam ``DownloadThrottleKbps`` rate (minimum 250 KB/s,
   never paused) so Steam keeps downloading smoothly without drowning game
   traffic.
3. All settings are user toggleable and adjustable via ``settings.json``, CLI
   (``download-throttle``), the desktop GUI, and the Command Core sidebar page.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None

from . import store

SETTING_ENABLED = "download_throttle_enabled"
SETTING_KBPS = "download_throttle_kbps"
SETTING_PRIORITIZE_BULK = "download_throttle_deprioritize_bulk"

DEFAULT_KBPS = 2000       # 2 MB/s (~16 Mbps): keeps downloads moving without bufferbloat
MIN_KBPS = 250            # Never pause (always >= 250 KB/s)
MAX_KBPS = 100000         # 100 MB/s cap

BULK_DOWNLOAD_EXES = (
    "steam.exe",
    "steamwebhelper.exe",
    "onedrive.exe",
    "onedrive.sync.service.exe",
    "epicgameslauncher.exe",
    "battle.net.exe",
    "ubisoftconnect.exe",
    "eadesktop.exe",
    "rclone.exe",
)

STATE_PATH = store.DATA_DIR / "download-throttle-state.json"

_VDF_THROTTLE_RE = re.compile(r'("DownloadThrottleKbps"\s+")(\d+)(")')


def clamp_kbps(value) -> int:
    """Clamp throttle rate to a positive KB/s range (never 0 / never paused)."""
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return DEFAULT_KBPS
    return max(MIN_KBPS, min(MAX_KBPS, n))


def read_config(settings: dict | None) -> dict:
    """Resolve user toggle and adjustable throttle settings. Pure; no I/O."""
    s = settings if isinstance(settings, dict) else {}
    return {
        "enabled": bool(s.get(SETTING_ENABLED, True)),
        "throttle_kbps": clamp_kbps(s.get(SETTING_KBPS, DEFAULT_KBPS)),
        "deprioritize_bulk": bool(s.get(SETTING_PRIORITIZE_BULK, True)),
        "never_pause": True,
    }


def patch_steam_vdf_text(text: str, kbps: int) -> tuple[str, int | None]:
    """Return (updated_vdf_text, previous_kbps) with DownloadThrottleKbps set.

    Pure helper used both by tests and live Steam config updates. Only modifies
    the existing ``DownloadThrottleKbps`` value so VDF structure stays intact.
    """
    rate = clamp_kbps(kbps)
    m = _VDF_THROTTLE_RE.search(text or "")
    if not m:
        return text, None
    prev = int(m.group(2))
    updated = _VDF_THROTTLE_RE.sub(rf'\g<1>{rate}\g<3>', text, count=1)
    return updated, prev


def _steam_config_vdf() -> Path | None:
    candidates = [
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Steam" / "config" / "config.vdf",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Steam" / "config" / "config.vdf",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def read_steam_throttle_kbps() -> int | None:
    path = _steam_config_vdf()
    if not path:
        return None
    try:
        m = _VDF_THROTTLE_RE.search(path.read_text(encoding="utf-8", errors="replace"))
        return int(m.group(2)) if m else None
    except OSError:
        return None


def apply_steam_throttle_kbps(kbps: int) -> dict:
    """Update Steam's DownloadThrottleKbps in config.vdf (positive rate, never paused)."""
    rate = clamp_kbps(kbps)
    path = _steam_config_vdf()
    if not path:
        return {"updated": False, "reason": "Steam config.vdf not found"}
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
        updated, prev = patch_steam_vdf_text(raw, rate)
        if prev is None:
            return {"updated": False, "reason": "DownloadThrottleKbps key not present in config.vdf"}
        if prev != rate:
            tmp = path.with_suffix(".vdf.pcopt.tmp")
            tmp.write_text(updated, encoding="utf-8")
            tmp.replace(path)
        return {"updated": True, "previous_kbps": prev, "throttle_kbps": rate, "path": str(path)}
    except OSError as exc:
        return {"updated": False, "reason": str(exc)}


def _load_state() -> dict:
    try:
        if STATE_PATH.is_file():
            data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {"originals": {}, "steam_original_kbps": None, "active": False}


def _save_state(state: dict) -> None:
    try:
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except OSError:
        pass


def deprioritize_bulk_processes(targets=BULK_DOWNLOAD_EXES) -> dict:
    """Lower CPU and I/O priority of active bulk downloaders without pausing them."""
    if psutil is None or os.name != "nt":
        return {"applied": [], "skipped": True}
    wanted = {t.lower() for t in targets}
    state = _load_state()
    originals = state.setdefault("originals", {})
    applied = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name not in wanted:
                continue
            pid_key = str(proc.pid)
            if pid_key not in originals:
                orig_nice = proc.nice()
                try:
                    orig_io = int(proc.ionice())
                except Exception:
                    orig_io = None
                originals[pid_key] = {"name": name, "nice": orig_nice, "ionice": orig_io}
            proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
            try:
                proc.ionice(psutil.IOPRIO_VERYLOW)
            except Exception:
                pass
            applied.append({"pid": proc.pid, "name": name})
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    state["active"] = True
    state["updated_epoch"] = time.time()
    _save_state(state)
    return {"applied": applied, "count": len(applied)}


def restore_bulk_processes() -> dict:
    """Restore original CPU and I/O priorities for previously deprioritized apps."""
    if psutil is None or os.name != "nt":
        return {"restored": 0}
    state = _load_state()
    originals = state.get("originals") or {}
    restored = 0
    for pid_key, info in list(originals.items()):
        try:
            p = psutil.Process(int(pid_key))
            if p.name().lower() == str(info.get("name") or "").lower():
                if info.get("nice") is not None:
                    p.nice(info["nice"])
                if info.get("ionice") is not None:
                    try:
                        p.ionice(info["ionice"])
                    except Exception:
                        pass
                restored += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError, OSError):
            pass
    state["originals"] = {}
    state["active"] = False
    state["updated_epoch"] = time.time()
    _save_state(state)
    return {"restored": restored}


def apply_policy(settings: dict | None = None, update_steam: bool = True) -> dict:
    """Apply bulk download throttling according to current settings (never pauses)."""
    s = settings if settings is not None else store.load_settings()
    cfg = read_config(s)
    if not cfg["enabled"]:
        restored = restore_bulk_processes()
        return {"enabled": False, "config": cfg, "restored": restored}
    bulk = deprioritize_bulk_processes() if cfg["deprioritize_bulk"] else {"applied": [], "count": 0}
    steam = apply_steam_throttle_kbps(cfg["throttle_kbps"]) if update_steam else {"updated": False}
    if steam.get("updated") and steam.get("previous_kbps") is not None:
        st = _load_state()
        if st.get("steam_original_kbps") is None:
            st["steam_original_kbps"] = steam["previous_kbps"]
            _save_state(st)
    return {"enabled": True, "config": cfg, "bulk": bulk, "steam": steam}


def status() -> dict:
    s = store.load_settings()
    cfg = read_config(s)
    st = _load_state()
    return {
        "config": cfg,
        "active": bool(st.get("active", False)),
        "deprioritized_count": len(st.get("originals") or {}),
        "steam_throttle_kbps": read_steam_throttle_kbps(),
        "steam_original_kbps": st.get("steam_original_kbps"),
    }


def set_config(enabled: bool | None = None, throttle_kbps: int | None = None) -> dict:
    s = store.load_settings()
    if enabled is not None:
        s[SETTING_ENABLED] = bool(enabled)
    if throttle_kbps is not None:
        s[SETTING_KBPS] = clamp_kbps(throttle_kbps)
    store.save_settings(s)
    return read_config(s)
