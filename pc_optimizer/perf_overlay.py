"""Efficient, secure, click-through 70% opacity red warning overlay and logger.

Displays a non-activating, click-through (WS_EX_TRANSPARENT | WS_EX_NOACTIVATE |
WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED) 70% opacity red text warning in
the lower-right corner of the gaming display whenever FPS drops, frame-time spikes,
window freezes, or network latency/loss spikes occur, explaining WHY the degradation
happened based on live system/game telemetry and logging every incident to disk.

Security & Performance Guarantees:
- Zero game process injection, zero DLL hooks, zero game memory reads.
- Never steals keyboard or mouse focus (WS_EX_NOACTIVATE + SW_SHOWNOACTIVATE).
- 100% mouse click-through (WS_EX_TRANSPARENT) so aiming/clicking in the corner is unaffected.
- Automatic log archiving when warning logs exceed 5 MB.
"""
from __future__ import annotations

from collections import deque
from ctypes import wintypes
from datetime import datetime
import ctypes
import json
import logging
import math
import os
from pathlib import Path
import re
import statistics
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from . import display_manager, screen_protection, store

log = logging.getLogger(__name__)

OVERLAY_ALPHA = 0.38
HOLD_SECONDS = 8.0
LOG_COOLDOWN_SECONDS = 10.0
MAX_LOG_BYTES = 5 * 1024 * 1024

STATE_FILE = store.DATA_DIR / "perf-warning-state.json"
JSONL_LOG_FILE = store.DATA_DIR / "perf-warnings.jsonl"
TEXT_LOG_FILE = store.DATA_DIR / "perf-warnings.log"

GAME_PROCESS_NAMES = {
    "gmod", "gmod.exe", "gmod_win64.exe", "hl2.exe",
    "cs2", "cs2.exe", "mcc-win64-shipping.exe", "mcc-win64-shipping",
    "haloinfinite.exe", "haloinfinite", "vrchat.exe", "vrchat",
    "project-reclaimer-client", "s&box.exe", "sbox.exe",
}


def _finite(val: Any, maximum: float = 100000.0) -> bool:
    return type(val) in (int, float) and math.isfinite(val) and 0 <= val <= maximum


def _archive_if_oversized(path: Path) -> None:
    """Move oversized log files into %LOCALAPPDATA%\\PCOptimizer\\archive."""
    try:
        if not path.is_file() or path.stat().st_size < MAX_LOG_BYTES:
            return
        archive_dir = store.DATA_DIR / "archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = archive_dir / f"{path.stem}-{stamp}{path.suffix}"
        path.replace(dest)
    except OSError:
        pass


def _read_gmod_cpu_status() -> Dict[str, Any]:
    try:
        p = store.DATA_DIR / "gmod-cpu" / "status.json"
        if p.is_file() and time.time() - p.stat().st_mtime <= 15.0:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def _normalize_total_cpu_pct(pct_one_core: float, logical_cpus: Optional[int] = None) -> float:
    """Convert summed single-core CPU percentage (0..N*100%) to normalized system CPU (0..100%)."""
    cpus = max(1, int(logical_cpus or os.cpu_count() or 1))
    return max(0.0, min(100.0, float(pct_one_core or 0.0) / float(cpus)))


def diagnose_why(sample: Dict[str, Any], prior: List[Dict[str, Any]]) -> List[str]:
    """Summarize measured conditions; correlation alone does not establish a cause."""
    causes: List[str] = []
    sys_ctx = sample.get("system_context") or {}
    # A separate GMod status file is not evidence about this game process.

    # 1. Window Not Responding / Freeze attribution
    if sample.get("not_responding") is True:
        game_cpu = float(sample.get("game_cpu_percent_one_core") or 0.0)
        if game_cpu < 20.0:
            causes.append("Window not responding with low game CPU; cause undetermined")
        else:
            game_cpu_total = max(1.0, _normalize_total_cpu_pct(game_cpu))
            causes.append(f"Window not responding; game CPU {game_cpu_total:.0f}% total")

    # 2. Competing background CPU processes
    top_cpu = sys_ctx.get("top_cpu") or []
    opt_cpu = float(sample.get("optimizer_process_cpu_percent_one_core") or 0.0)
    bg_hogs = []
    from . import game_booster
    for row in top_cpu:
        name = str(row.get("name") or "").strip()
        pct = float(row.get("cpu_pct_one_core") or 0.0)
        if not name or game_booster.is_game_process(name) or name.lower() in GAME_PROCESS_NAMES or name.lower().startswith("project-reclaimer"):
            continue
        if name.lower() in ("system idle process", "idle"):
            continue
        if name.lower() == "pythonw" and opt_cpu > 0:
            pct = max(0.0, pct - opt_cpu)
        if pct >= 35:
            total_pct = max(1.0, _normalize_total_cpu_pct(pct))
            bg_hogs.append(f"{name} ({total_pct:.0f}% CPU)")
    if bg_hogs:
        causes.append("Background CPU use: " + ", ".join(bg_hogs[:2]))

    # 3. Single-core / Main thread saturation in game
    busy_thread = sample.get("busiest_thread_cpu_pct")
    game_core_pct = sample.get("game_cpu_percent_one_core")
    if _finite(busy_thread) and busy_thread >= 88.0:
        clamped_busy = min(100.0, max(0.0, float(busy_thread)))
        causes.append(f"Game busiest thread {clamped_busy:.0f}% of one logical processor")
    elif _finite(game_core_pct) and game_core_pct >= 95.0 and not bg_hogs:
        game_total_pct = max(1.0, _normalize_total_cpu_pct(float(game_core_pct)))
        causes.append(f"Game CPU {game_total_pct:.0f}% total")

    if sample.get('reclaimer_audio_counts', {}).get('audio_device_error'):
        causes.append('Reclaimer audio output error recorded')
    if any(sample.get('reclaimer_audio_counts', {}).get(key) for key in ('missing_sound_bank', 'missing_sound')):
        causes.append('Reclaimer missing sound assets recorded; total audio failure not established')

    # 4. Engine console errors (missing VMT/models/textures or Lua errors)
    err_counts = sample.get("console_error_counts") or {}
    lua_errs = sample.get("lua_error_lines") or err_counts.get("lua_error", 0)
    asset_errs = (
        err_counts.get("missing_model_or_material", 0)
        + err_counts.get("missing_texture", 0)
        + err_counts.get("sound_error", 0)
    )
    if lua_errs > 0:
        causes.append(f"Addon Lua errors ({lua_errs} lines)")
    if asset_errs > 0:
        causes.append(f"Missing asset lookups ({asset_errs} errors)")

    # 5. Network / Server Latency & Packet Loss attribution
    game_ping = sample.get("game_ping_ms")
    icmp_ping = sample.get("icmp_ms")
    server_ep = sample.get("server_endpoint") or sample.get("icmp_target") or "game server"
    if sample.get("server_probe_status") == "no_reply":
        if sample.get("icmp_status") == "reply" and _finite(icmp_ping) and icmp_ping < 80:
            causes.append(f"Server {server_ep} UDP timeout (internet OK at {icmp_ping:.0f}ms)")
        else:
            causes.append(f"No reply from probe to {server_ep}; game packet loss unknown")
    elif _finite(game_ping) and game_ping >= 100.0:
        if _finite(icmp_ping) and icmp_ping < 55.0:
            causes.append(f"Server {server_ep} high ping ({game_ping:.0f}ms, internet {icmp_ping:.0f}ms)")
        else:
            causes.append(f"High network latency ({game_ping:.0f}ms to {server_ep})")
    elif _finite(icmp_ping) and icmp_ping >= 100.0:
        causes.append(f"Internet path latency spike ({icmp_ping:.0f}ms)")
    loss_in = sample.get("packet_loss_in_pct")
    if _finite(loss_in) and loss_in >= 4.0:
        causes.append(f"In-game inbound packet loss ({loss_in:.1f}%)")

    # 6. Memory / Paging / Disk I/O bottlenecks
    hard_faults = sys_ctx.get("hard_fault_reads_s") or 0.0
    page_faults = sample.get("game_page_faults_per_sec") or sys_ctx.get("page_faults_s") or 0.0
    ram_free = sample.get("ram_free_mb")
    if not _finite(ram_free):
        ram_free = sys_ctx.get("ram_available_mb")
    disk_r = sample.get("disk_read_mb_s") or 0.0
    disk_w = sample.get("disk_write_mb_s") or 0.0
    if hard_faults >= 150.0:
        causes.append(f"Memory reads from disk ({hard_faults:.0f} reads/s; file or pagefile source unknown)")
    if _finite(ram_free) and ram_free < 1400:
        causes.append(f"Low free RAM ({ram_free:.0f} MB available)")
    elif (disk_r + disk_w) >= 60.0:
        causes.append(f"Heavy disk I/O ({disk_r + disk_w:.0f} MB/s)")
    elif page_faults >= 15000.0:
        causes.append(f"Memory page churn ({page_faults:.0f} faults/s)")

    # 7. CPU / GPU power or thermal throttling
    cpu_limit = sys_ctx.get("cpu_perf_limit_pct")
    if _finite(cpu_limit) and cpu_limit < 95.0:
        causes.append(f"CPU power/thermal limit ({cpu_limit:.0f}%)")
    gpu_info = sys_ctx.get("gpu") or {}
    gpu_reasons = set(gpu_info.get("throttle_reasons") or []) - {"gpu_idle"}
    if gpu_reasons & {"sw_thermal_slowdown", "hw_thermal_slowdown", "hw_slowdown", "hw_power_brake_slowdown"}:
        causes.append("GPU thermal/hardware slowdown")

    if not causes:
        causes.append("Cause not determined from measured telemetry")

    return causes


class PerfWarningEvaluator:
    """Evaluates per-second gameplay telemetry, updates overlay state, and logs incidents."""

    def __init__(self, target_fps: float = 60.0):
        self.target_fps = store.validate_target_fps(target_fps)
        self.history: deque = deque(maxlen=30)
        self.active_until: float = 0.0
        self.last_logged_at: float = 0.0
        self.last_logged_key: Tuple[str, ...] = ()
        self.active_warning: Optional[Dict[str, Any]] = None

    def evaluate(self, sample: Dict[str, Any], game_name: str = "gmod.exe", game_pid: int = 0) -> Dict[str, Any]:
        now = time.time()
        existing = read_warning_state()
        if existing and existing.get("manual_test") and existing.get("active") and now < float(existing.get("expires_epoch") or 0.0):
            self.active_warning = existing
            self.active_until = float(existing.get("expires_epoch") or 0.0)
            return existing
        mono = sample.get("monotonic") or time.monotonic()
        prior = [x for x in self.history if mono - (x.get("monotonic") or mono) <= 15.0]
        self.history.append(sample)

        avg_fps = sample.get("avg_fps")
        one_low = sample.get("one_percent_low_fps")
        p99_ms = sample.get("frame_time_p99_ms")
        max_ms = sample.get("max_frame_time_ms")
        game_ping = sample.get("game_ping_ms")
        icmp_ping = sample.get("icmp_ms")
        ping_ms = game_ping if _finite(game_ping) else icmp_ping if _finite(icmp_ping) else None
        fg = sample.get("foreground", True)

        triggers: List[str] = []
        badges: List[str] = []

        # 1. Window Hung
        if sample.get("not_responding") is True:
            triggers.append("window_not_responding")
            badges.append("FREEZE (Not Responding)")

        # 2. FPS & Frame Time checks (when foreground or when sustain_background_fps is active and severely low)
        if fg is True or (_finite(avg_fps) and avg_fps < 25.0):
            fps_floor = max(35.0, self.target_fps * 0.65) if fg is True else 25.0
            if _finite(avg_fps) and avg_fps < fps_floor:
                triggers.append("bad_fps")
                low_txt = f" (1% Low {one_low:.0f})" if _finite(one_low) else ""
                badges.append(f"LOW FPS: {avg_fps:.0f}{low_txt}")
            else:
                fps_base = [x["avg_fps"] for x in prior if x.get("foreground") is True and _finite(x.get("avg_fps"))]
                if len(fps_base) >= 4 and _finite(avg_fps):
                    med_fps = statistics.median(fps_base)
                    if med_fps >= 45.0 and avg_fps < med_fps * 0.55:
                        triggers.append("fps_drop")
                        badges.append(f"FPS DROP: {avg_fps:.0f} (from {med_fps:.0f})")

            if _finite(p99_ms) and p99_ms >= 38.0:
                triggers.append("frame_time_spike")
                badges.append(f"P99 SPIKE: {p99_ms:.0f}ms")
            elif _finite(max_ms) and max_ms >= 75.0 and (_finite(avg_fps) and avg_fps < 95.0):
                triggers.append("frame_time_spike")
                badges.append(f"FRAME SPIKE: {max_ms:.0f}ms")

        # 3. Network latency & packet loss checks
        if sample.get("server_probe_status") == "no_reply":
            recent_timeouts = sum(1 for x in prior[-2:] if x.get("server_probe_status") == "no_reply")
            if recent_timeouts >= 1:
                triggers.append("server_probe_timeout")
                badges.append("NET TIMEOUT")
        elif _finite(ping_ms):
            ping_field = "game_ping_ms" if _finite(game_ping) else "icmp_ms"
            prev_pings = [x[ping_field] for x in prior if _finite(x.get(ping_field))]
            base_ping = statistics.median(prev_pings) if len(prev_pings) >= 4 else None
            if len(prev_pings) >= 4 and base_ping is not None:
                if ping_ms >= max(base_ping + 35.0, base_ping * 1.45, 115.0):
                    triggers.append("ping_spike")
                    badges.append(f"{'GAME PING' if _finite(game_ping) else 'ICMP'} SPIKE: {ping_ms:.0f}ms")
            elif ping_ms >= 115.0:
                triggers.append("high_ping")
                badges.append(f"{'GAME PING' if _finite(game_ping) else 'ICMP'}: {ping_ms:.0f}ms")

        if triggers:
            why_causes = diagnose_why(sample, prior)
            metric_tail = []
            if _finite(avg_fps) and not any("FPS" in b for b in badges):
                metric_tail.append(f"{avg_fps:.0f} FPS")
            if _finite(p99_ms) and not any("SPIKE" in b for b in badges):
                metric_tail.append(f"P99 {p99_ms:.0f}ms")
            if _finite(ping_ms) and not any("PING" in b or "ICMP" in b for b in badges):
                metric_tail.append(f"{'Game ping' if _finite(game_ping) else 'Internet ICMP'} {ping_ms:.0f}ms")

            all_badges = badges + metric_tail[:2]
            headline = "[!] PERF WARNING: " + " | ".join(all_badges[:3])
            why_line = "Observed: " + " + ".join(why_causes[:2])

            self.active_until = now + HOLD_SECONDS
            state = {
                "active": True,
                "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
                "updated_epoch": now,
                "expires_epoch": self.active_until,
                "game_name": game_name,
                "game_pid": game_pid,
                "triggers": triggers,
                "headline": headline,
                "why_line": why_line,
                "why_causes": why_causes,
                "metrics": {
                    "avg_fps": round(avg_fps, 1) if _finite(avg_fps) else None,
                    "one_percent_low_fps": round(one_low, 1) if _finite(one_low) else None,
                    "frame_time_p99_ms": round(p99_ms, 1) if _finite(p99_ms) else None,
                    "max_frame_time_ms": round(max_ms, 1) if _finite(max_ms) else None,
                    "ping_ms": round(ping_ms, 1) if _finite(ping_ms) else None,
                    "ping_source": sample.get("game_ping_source") if _finite(game_ping) else "ICMP",
                    "server_endpoint": sample.get("server_endpoint"),
                    "ram_free_mb": sample.get("ram_free_mb"),
                    "game_cpu_pct": (
                        round(_normalize_total_cpu_pct(float(sample.get("game_cpu_percent_one_core") or 0.0)), 1)
                        if _finite(sample.get("game_cpu_percent_one_core"))
                        else None
                    ),
                },
            }
            self.active_warning = state
            self._persist_state(state)
            self._log_warning_if_needed(state)
            return state

        # Hold active warning on screen until HOLD_SECONDS expires so brief spikes remain readable
        if self.active_warning and now < self.active_until:
            return self.active_warning

        inactive = {
            "active": False,
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
            "updated_epoch": now,
            "expires_epoch": 0.0,
            "game_name": game_name,
            "game_pid": game_pid,
            "triggers": [],
            "headline": "",
            "why_line": "",
            "why_causes": [],
            "metrics": {
                "avg_fps": round(avg_fps, 1) if _finite(avg_fps) else None,
                "frame_time_p99_ms": round(p99_ms, 1) if _finite(p99_ms) else None,
                "ping_ms": round(ping_ms, 1) if _finite(ping_ms) else None,
            },
        }
        if self.active_warning is None or self.active_warning.get("active") is True or now - self.active_warning.get("updated_epoch", 0) >= 5.0:
            self.active_warning = inactive
            self._persist_state(inactive)
        return inactive

    def clear(self) -> None:
        now = time.time()
        inactive = {
            "active": False,
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
            "updated_epoch": now,
            "expires_epoch": 0.0,
            "headline": "",
            "why_line": "",
            "triggers": [],
            "why_causes": [],
        }
        self.active_warning = inactive
        self._persist_state(inactive)

    @staticmethod
    def _persist_state(state: Dict[str, Any]) -> None:
        try:
            store._atomic_write(STATE_FILE, state)
        except OSError:
            pass

    def _log_warning_if_needed(self, state: Dict[str, Any]) -> None:
        now = time.time()
        key = tuple(sorted(state.get("triggers") or [])) + tuple((state.get("why_causes") or [])[:1])
        if key == self.last_logged_key and (now - self.last_logged_at) < LOG_COOLDOWN_SECONDS:
            return
        self.last_logged_key = key
        self.last_logged_at = now
        try:
            store.DATA_DIR.mkdir(parents=True, exist_ok=True)
            _archive_if_oversized(JSONL_LOG_FILE)
            _archive_if_oversized(TEXT_LOG_FILE)
            with JSONL_LOG_FILE.open("a", encoding="utf-8") as jf:
                jf.write(json.dumps(state, ensure_ascii=False) + "\n")
            m = state.get("metrics") or {}
            line = (
                f"[{state['timestamp']}] {state.get('game_name')} (PID {state.get('game_pid')}) | "
                f"{state['headline']} | {state['why_line']} | "
                f"FPS={m.get('avg_fps')} P99={m.get('frame_time_p99_ms')}ms Max={m.get('max_frame_time_ms')}ms "
                f"Ping={m.get('ping_ms')}ms ({m.get('ping_source')}) RAM_Free={m.get('ram_free_mb')}MB\n"
            )
            with TEXT_LOG_FILE.open("a", encoding="utf-8") as tf:
                tf.write(line)
        except OSError:
            pass


def _sanitize_warning_text(text: str) -> str:
    """Normalize legacy >100% core or CPU values in persisted warning strings."""
    if not text:
        return ""

    def _repl_core(match: re.Match) -> str:
        val = float(match.group(1))
        if val > 100.0:
            return f"{max(1.0, _normalize_total_cpu_pct(val)):.0f}% CPU"
        return f"{val:.0f}% of one logical processor"

    def _repl_pct(match: re.Match) -> str:
        val = float(match.group(1))
        label = match.group(2)
        if val <= 100.0:
            return match.group(0)
        if label.lower() == "of one logical processor":
            return "100% of one logical processor"
        return f"{max(1.0, _normalize_total_cpu_pct(val)):.0f}% {label}"

    cleaned = re.sub(r"(\d+(?:\.\d+)?)%\s+(?:of\s+(?:a|one)\s+)?core\b", _repl_core, str(text))
    cleaned = re.sub(r"(\d+(?:\.\d+)?)%\s+(CPU|total|across cores|of one logical processor)\b", _repl_pct, cleaned)
    return cleaned


def _sanitize_warning_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of a warning state/log dict with all CPU percentages <= 100%."""
    if not isinstance(record, dict):
        return {}
    out = dict(record)
    if "why_line" in out and out["why_line"] is not None:
        out["why_line"] = _sanitize_warning_text(str(out["why_line"]))
    if isinstance(out.get("why_causes"), list):
        out["why_causes"] = [_sanitize_warning_text(str(c)) for c in out["why_causes"]]
    metrics = out.get("metrics")
    if isinstance(metrics, dict):
        m_copy = dict(metrics)
        g_cpu = m_copy.get("game_cpu_pct")
        if _finite(g_cpu) and float(g_cpu) > 100.0:
            m_copy["game_cpu_pct"] = round(_normalize_total_cpu_pct(float(g_cpu)), 1)
        out["metrics"] = m_copy
    return out


def _empty_warning_state() -> Dict[str, Any]:
    return {
        "active": False,
        "headline": "",
        "why_line": "",
        "triggers": [],
        "why_causes": [],
    }


def read_warning_state(max_age_seconds: float = 12.0) -> Dict[str, Any]:
    """Read the current warning state file if fresh, returning a normalized dict."""
    try:
        if not STATE_FILE.is_file():
            return _empty_warning_state()
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _empty_warning_state()
        now = time.time()
        if data.get("active") and now < float(data.get("expires_epoch") or 0.0):
            return _sanitize_warning_record(data)
        if now - float(data.get("updated_epoch") or 0.0) <= max_age_seconds:
            return _sanitize_warning_record(data)
    except (OSError, ValueError, TypeError):
        pass
    return _empty_warning_state()


def tail_warnings(limit: int = 25) -> List[Dict[str, Any]]:
    """Read up to the last `limit` persisted warning records, normalized to <= 100%."""
    count = max(1, int(limit or 25))
    try:
        if not JSONL_LOG_FILE.is_file():
            return []
        recent: deque = deque(maxlen=count)
        with JSONL_LOG_FILE.open("r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    recent.append(_sanitize_warning_record(obj))
        return list(recent)
    except OSError:
        return []


def trigger_test_warning(duration_seconds: float = 6.0) -> Dict[str, Any]:
    """Persist a temporary manual test warning for verifying the 70% red overlay."""
    now = time.time()
    dur = max(1.0, float(duration_seconds or 6.0))
    phys_cores = max(1, int(os.cpu_count() or 12) // 2 or 6)
    log_threads = max(1, int(os.cpu_count() or 12))
    state = _sanitize_warning_record({
        "active": True,
        "manual_test": True,
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "updated_epoch": now,
        "expires_epoch": now + dur,
        "game_name": "test-overlay",
        "game_pid": os.getpid(),
        "triggers": ["manual_test"],
        "headline": "[!] PERF WARNING: TEST OVERLAY (70% Opacity Click-Through)",
        "why_line": f"Observed: Manual overlay verification ({phys_cores} physical cores / {log_threads} logical threads, Core 0 reserved)",
        "why_causes": [f"Manual overlay verification ({phys_cores} physical cores / {log_threads} logical threads)"],
        "metrics": {},
    })
    try:
        store._atomic_write(STATE_FILE, state)
    except OSError:
        pass
    return state


def recording_hud_state(recorder, now=None):
    """Build a status display from fresh measured values, never invent game ping."""
    now = time.time() if now is None else now
    if not isinstance(recorder, dict) or not recorder.get("active"):
        return None
    try:
        age = now - datetime.fromisoformat(recorder["time"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return None
    if not 0 <= age < 12:
        return None
    fps = recorder.get("avg_fps")
    frame_age = recorder.get("last_frame_age_seconds")
    fps_text = f"{fps:.0f}" if _finite(fps) and _finite(frame_age) and frame_age < 3 else "unavailable"
    game_ping = recorder.get("game_ping_ms")
    icmp = recorder.get("icmp_ms")
    if _finite(game_ping):
        ping_text = f"{game_ping:.0f} ms ({recorder.get('game_ping_source') or 'unknown source'})"
    elif _finite(icmp):
        ping_text = f"Internet ICMP {icmp:.0f} ms; game ping unavailable"
    else:
        ping_text = "Ping unavailable"
    count = recorder.get("saved_count")
    count = int(count) if _finite(count) else 0
    p99 = recorder.get("frame_time_p99_ms")
    p99_text = f" | P99 {p99:.0f} ms" if _finite(p99) and fps_text != "unavailable" else ""
    return {"active": True, "recording_hud": True, "expires_epoch": now + 2,
            "headline": f"REC {recorder.get('game_name', 'Game')} | FPS {fps_text}{p99_text}",
            "why_line": f"{ping_text}\n{count} saved spikes this session | 15s before and after", "alpha": OVERLAY_ALPHA}


def read_recording_hud():
    try:
        settings = store.load_settings()
        if not settings.get("persistent_performance_hud", False):
            return None
        recorder = json.loads((store.DATA_DIR / "game-incident-recorder.json").read_text(encoding="utf-8"))
        return recording_hud_state(recorder)
    except (OSError, ValueError, TypeError):
        return None


_PRIVATE_USER32 = None


def _get_user32():
    """Return a private User32 WinDLL instance with fixed 64-bit safe signatures."""
    global _PRIVATE_USER32
    if _PRIVATE_USER32 is None and sys.platform == "win32":
        dll = ctypes.WinDLL("user32", use_last_error=True)
        dll.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        dll.GetWindowLongW.restype = ctypes.c_long
        dll.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        dll.SetWindowLongW.restype = ctypes.c_long
        if hasattr(dll, "GetWindowLongPtrW"):
            dll.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            dll.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        if hasattr(dll, "SetWindowLongPtrW"):
            dll.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            dll.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        dll.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        dll.GetAncestor.restype = wintypes.HWND
        dll.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD]
        dll.SetLayeredWindowAttributes.restype = wintypes.BOOL
        dll.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        dll.ShowWindow.restype = wintypes.BOOL
        dll.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        dll.SetWindowPos.restype = wintypes.BOOL
        dll.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        dll.OpenInputDesktop.restype = wintypes.HANDLE
        dll.SetThreadDesktop.argtypes = [wintypes.HANDLE]
        dll.SetThreadDesktop.restype = wintypes.BOOL
        dll.CloseDesktop.argtypes = [wintypes.HANDLE]
        dll.CloseDesktop.restype = wintypes.BOOL
        _PRIVATE_USER32 = dll
    return _PRIVATE_USER32


def apply_overlay_win32_styles(hwnd: int, alpha: float = OVERLAY_ALPHA) -> None:
    """Apply click-through, no-activate, topmost, toolwindow, and 70% opacity layered attributes."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        user32 = _get_user32()
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_TOPMOST = 0x00000008
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000
        LWA_ALPHA = 0x00000002

        get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)

        targets = {int(hwnd)}
        for anc in (1, 2):
            parent = user32.GetAncestor(wintypes.HWND(int(hwnd)), anc)
            if parent:
                targets.add(int(parent))

        flags = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        GWL_STYLE = -16
        WS_DISABLED = 0x08000000
        alpha_byte = max(30, min(255, int(round(255 * alpha))))
        for target in targets:
            cur = get_long(wintypes.HWND(target), GWL_EXSTYLE)
            set_long(wintypes.HWND(target), GWL_EXSTYLE, cur | flags)
            cur_st = get_long(wintypes.HWND(target), GWL_STYLE)
            set_long(wintypes.HWND(target), GWL_STYLE, cur_st | WS_DISABLED)
            user32.SetLayeredWindowAttributes(wintypes.HWND(target), 0, alpha_byte, LWA_ALPHA)
    except Exception as exc:
        log.debug("Overlay Win32 style setup error: %s", exc)


class PerfWarningOverlay:
    """Lower-right 70% opacity red text warning overlay attached to a Tkinter master."""

    def __init__(self, master: Any):
        import tkinter as tk
        self.master = master
        self._tk = tk
        self.win: Optional[tk.Toplevel] = None
        self.lbl_headline: Optional[tk.Label] = None
        self.lbl_why: Optional[tk.Label] = None
        self._visible = False
        self._last_text = ("", "")
        self._last_rect: Optional[Tuple[int, int, int, int]] = None
        self._last_alpha: Optional[float] = None
        self._styles_applied = False

    def _ensure_window(self) -> None:
        if self.win is not None and self.win.winfo_exists():
            return
        tk = self._tk
        win = tk.Toplevel(self.master)
        win.withdraw()
        win.title("PCOptimizer PerfWarningOverlay")
        win.overrideredirect(True)
        try:
            win.attributes("-topmost", True)
            win.attributes("-alpha", OVERLAY_ALPHA)
        except Exception:
            pass
        win.configure(bg="#140303", highlightbackground="#8a1c1c", highlightthickness=1)

        frame = tk.Frame(win, bg="#140303", padx=10, pady=6)
        frame.pack(fill="both", expand=True)

        self.lbl_headline = tk.Label(
            frame,
            text="",
            bg="#0a0404",
            fg="#d45555",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            justify="left",
        )
        self.lbl_headline.pack(fill="x", anchor="w")

        self.lbl_why = tk.Label(
            frame,
            text="",
            bg="#0a0404",
            fg="#c88282",
            font=("Segoe UI", 8, "bold"),
            anchor="w",
            justify="left",
            wraplength=265,
        )
        self.lbl_why.pack(fill="x", anchor="w", pady=(1, 0))

        # Apply no activation styles before Tk processes any idle mapping work.
        if sys.platform == "win32":
            apply_overlay_win32_styles(int(win.winfo_id()), OVERLAY_ALPHA)
        win.update_idletasks()
        win.withdraw()
        self._last_rect = None
        self._last_alpha = None
        self._styles_applied = False
        if sys.platform == "win32":
            user32 = _get_user32()
            hwnd = int(win.winfo_id())
            apply_overlay_win32_styles(hwnd, OVERLAY_ALPHA)
            self._styles_applied = True
            self._last_alpha = OVERLAY_ALPHA
            user32.ShowWindow(wintypes.HWND(hwnd), 0)
            ga2 = user32.GetAncestor(wintypes.HWND(hwnd), 2)
            if ga2:
                user32.ShowWindow(wintypes.HWND(int(ga2)), 0)
        self.win = win

    def _position_lower_right(self):
        from .screen_protection import overlay_rect, NativeWindows, active_game_ids
        games=active_game_ids()
        try:
            blocked=[w["rect"] for w in NativeWindows().windows() if w["pid"] in games]
        except Exception:
            return None
        settings=store.load_settings()
        default_w = int(settings.get("overlay_width", 285) or 285)
        default_h = int(settings.get("overlay_height", 84) or 84)
        width,height=max(220,min(560,default_w)),max(48,min(140,default_h))
        if self.win is not None:
            self.win.update_idletasks()
            width=max(220,min(width,self.win.winfo_reqwidth()))
            height=max(48,min(height,self.win.winfo_reqheight()))
        align = settings.get("overlay_alignment", "left")
        return overlay_rect(
            display_manager.get_all_monitors(),
            settings.get("side_display_preference", "auto"),
            width,
            height,
            blocked,
            alignment=align,
        )

    def update_from_state(self, state: Optional[Dict[str, Any]] = None) -> None:
        """Show, update, or hide the lower-right warning overlay without stealing focus."""
        if state is None:
            state = read_warning_state()
        if not state or not state.get("active"):
            state = read_recording_hud()
            if not state:
                self.hide()
                return
        expires_epoch = float(state.get("expires_epoch") or 0.0)
        if expires_epoch > 0.0 and time.time() >= expires_epoch:
            self.hide()
            return

        headline = str(state.get("headline") or "").strip()
        why_line = str(state.get("why_line") or "").strip()
        if not headline:
            self.hide()
            return

        settings = store.load_settings()
        cfg_alpha = settings.get("overlay_alpha")
        raw_alpha = cfg_alpha if cfg_alpha is not None else state.get("alpha")
        alpha = float(raw_alpha) if _finite(raw_alpha, 1.0) and 0.15 <= float(raw_alpha) <= 0.95 else OVERLAY_ALPHA

        if self._position_lower_right() is None:
            self.hide()
            store._atomic_write(store.DATA_DIR / "perf-overlay-ui.json", {
                "visible": False, "updated_epoch": time.time(),
                "reason": "No safe secondary display; diagnostic logging continues",
                "placement_revision": screen_protection.REVISION})
            return
        if sys.platform == "win32":
            from .native_overlay import NativeWarningWindow
            position = self._position_lower_right()
            if position is None:
                self.hide()
                return
            native = getattr(self, "_native_overlay", None)
            if native is None:
                native = self._native_overlay = NativeWarningWindow()
                self.master.bind("<Destroy>", lambda event: native.close() if event.widget is self.master else None, add="+")
            try:
                result = native.show(headline, why_line, position, alpha)
                self._visible = result["visible"]
                store._atomic_write(store.DATA_DIR / "perf-overlay-ui.json", {
                    **result, "updated_epoch": time.time(), "placement_revision": screen_protection.REVISION,
                    "alpha": alpha, "headline": headline, "why_line": why_line})
            except Exception as exc:
                native.hide()
                store._atomic_write(store.DATA_DIR / "perf-overlay-ui.json", {
                    "visible": False, "updated_epoch": time.time(), "reason": str(exc),
                    "placement_revision": screen_protection.REVISION})
            return
        self._ensure_window()
        if self._last_alpha != alpha:
            try:
                self.win.attributes("-alpha", alpha)
            except Exception:
                pass
        text_changed = (headline, why_line) != self._last_text
        if text_changed:
            self._last_text = (headline, why_line)
            self.lbl_headline.configure(text=headline)
            self.lbl_why.configure(text=why_line)

        position = self._position_lower_right()
        if position is None:
            self.hide()
            return
        x, y, w, h = position
        rect = (x, y, w, h)
        rect_changed = rect != self._last_rect

        if sys.platform == "win32":
            try:
                user32 = _get_user32()
                hwnd = int(self.win.winfo_id())
                if not self._styles_applied or not self._visible or self._last_alpha != alpha:
                    apply_overlay_win32_styles(hwnd, alpha)
                    self._styles_applied = True
                    self._last_alpha = alpha
                target_hwnd = int(user32.GetAncestor(wintypes.HWND(hwnd), 2) or hwnd)
                if not self._visible or rect_changed:
                    # Update Tk geometry and reveal via Win32 no-activate APIs without calling deiconify().
                    if rect_changed:
                        self.win.geometry(f"{w}x{h}+{x}+{y}")
                        apply_overlay_win32_styles(hwnd, alpha)
                    # SW_SHOWNOACTIVATE = 4, HWND_TOPMOST = -1,
                    # SWP_NOACTIVATE (0x0010) | SWP_SHOWWINDOW (0x0040) | SWP_NOOWNERZORDER (0x0200)
                    moved = user32.SetWindowPos(
                        wintypes.HWND(target_hwnd),
                        wintypes.HWND(-1),
                        x, y, w, h,
                        0x0010 | 0x0200,
                    )
                    actual = wintypes.RECT()
                    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
                    user32.GetWindowRect.restype = wintypes.BOOL
                    if not moved or not user32.GetWindowRect(target_hwnd, ctypes.byref(actual)) or (actual.left,actual.top,actual.right-actual.left,actual.bottom-actual.top) != rect:
                        self.hide()
                        return
                    # Position is verified while hidden, before nonactivating reveal.
                    user32.ShowWindow(wintypes.HWND(target_hwnd), 4)
                    self._visible = True
                    self._last_rect = rect
                actual = wintypes.RECT()
                user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
                user32.GetWindowRect.restype = wintypes.BOOL
                verified = bool(user32.GetWindowRect(target_hwnd, ctypes.byref(actual)))
                measured = (actual.left,actual.top,actual.right-actual.left,actual.bottom-actual.top)
                if not verified or measured != rect:
                    self.hide()
                    return
                store._atomic_write(store.DATA_DIR / "perf-overlay-ui.json", {
                    "visible": self._visible, "updated_epoch": time.time(), "hwnd": target_hwnd,
                    "rect": list(measured), "placement_verified": True,
                    "placement_revision": screen_protection.REVISION, "alpha": alpha,
                    "headline": headline, "why_line": why_line})
            except Exception as exc:
                log.debug("Win32 overlay reveal skipped: %s", exc)
            return

        if not self._visible or rect_changed:
            self.win.geometry(f"{w}x{h}+{x}+{y}")
            if not self._visible:
                self.win.deiconify()
                self.win.update_idletasks()
                self._visible = True
            self._last_rect = rect

    def hide(self) -> None:
        native = getattr(self, "_native_overlay", None)
        if native is not None:
            native.hide()
            self._visible = False
            store._atomic_write(store.DATA_DIR / "perf-overlay-ui.json", {
                "visible": False, "updated_epoch": time.time(), "placement_revision": screen_protection.REVISION})
            return
        if self.win is not None and self.win.winfo_exists():
            was_visible = self._visible or bool(self.win.winfo_ismapped())
            self._visible = False
            self._last_text = ("", "")
            self._last_rect = None
            try:
                self.win.withdraw()
                if sys.platform == "win32":
                    user32 = _get_user32()
                    hwnd = int(self.win.winfo_id())
                    user32.ShowWindow(wintypes.HWND(hwnd), 0)
                    ga2 = user32.GetAncestor(wintypes.HWND(hwnd), 2)
                    if ga2:
                        user32.ShowWindow(wintypes.HWND(int(ga2)), 0)
                if was_visible:
                    store._atomic_write(store.DATA_DIR / "perf-overlay-ui.json", {
                        "visible": False,
                        "updated_epoch": time.time(),
                    })
            except Exception:
                pass


def _is_gui_app_alive() -> bool:
    """Return True if the main PC Optimizer GUI/Tray process is alive and hosting the overlay."""
    try:
        import psutil
        lock_file = store.DATA_DIR / "pc_optimizer_ipc.json"
        if not lock_file.is_file():
            return False
        data = json.loads(lock_file.read_text(encoding="utf-8"))
        pid = int(data.get("pid") or 0)
        return bool(pid and pid != os.getpid() and psutil.pid_exists(pid))
    except Exception:
        return False


class StandaloneOverlayDaemon:
    """Fallback Tk overlay loop for headless monitor when the GUI/Tray app is not running."""

    def __init__(self):
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> "StandaloneOverlayDaemon":
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="PerfWarningOverlayDaemon")
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        if sys.platform == "win32":
            try:
                user32 = _get_user32()
                hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
                if hdesk:
                    user32.SetThreadDesktop(hdesk)
                    user32.CloseDesktop(hdesk)
            except Exception:
                pass
        try:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            if sys.platform == "win32":
                from .native_overlay import set_tk_activation_allowed
                set_tk_activation_allowed(root, False)
            overlay = PerfWarningOverlay(root)

            def _tick() -> None:
                if self._stop.is_set():
                    overlay.hide()
                    root.destroy()
                    return
                if _is_gui_app_alive():
                    overlay.hide()
                else:
                    overlay.update_from_state()
                root.after(1000, _tick)

            root.after(500, _tick)
            root.mainloop()
        except Exception as exc:
            log.debug("Standalone overlay daemon exited: %s", exc)

