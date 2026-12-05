"""Comprehensive Hardware & Gaming Performance Benchmarking Engine.

Records real-time gaming statistics, average FPS, 1% low FPS, network ping,
per-device hardware power consumption (GPU, CPU, Platform, Total System),
hardware settings (PSU capacity, GPU limit caps, CPU/Memory priorities),
and comprehensive system loads (RAM, Pagefile, VRAM, Disk I/O, Network).

Provides persistent session logging, sorting/filtering by game and date,
and honest overhead disclosure.
"""

import csv
import ctypes
import json
import logging
import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .driver_tools import driver_environment, nvidia_executable

import psutil

from . import game_booster, hardware, network_path, network_sensing, power, store, telemetry, low_level, performance_audit
from .adaptive_performance import AdaptiveParameters, AdaptivePerformanceEngine
from .frame_capture import FrameCapture, SOURCE, metric, normalize_session
from .game_state import GameStateSampler, summarize_game_states
from .rea_evidence import collect_build_evidence

log = logging.getLogger(__name__)


def _sampled_clock(value):
    """Preserve a valid sampled clock without launching another sensor query."""
    return value if type(value) in (int, float) and math.isfinite(value) and value > 0 else None


def get_display_refresh_rate() -> int:
    """Query primary monitor refresh rate in Hz via Win32 EnumDisplaySettingsW."""
    if sys.platform != "win32":
        return 60
    try:
        class DEVMODEW(ctypes.Structure):
            _fields_ = [
                ("dmDeviceName", wintypes.WCHAR * 32),
                ("dmSpecVersion", wintypes.WORD),
                ("dmDriverVersion", wintypes.WORD),
                ("dmSize", wintypes.WORD),
                ("dmDriverExtra", wintypes.WORD),
                ("dmFields", wintypes.DWORD),
                ("dmOrientation", wintypes.SHORT),
                ("dmPaperSize", wintypes.SHORT),
                ("dmPaperLength", wintypes.SHORT),
                ("dmPaperWidth", wintypes.SHORT),
                ("dmScale", wintypes.SHORT),
                ("dmCopies", wintypes.SHORT),
                ("dmDefaultSource", wintypes.SHORT),
                ("dmPrintQuality", wintypes.SHORT),
                ("dmColor", wintypes.SHORT),
                ("dmDuplex", wintypes.SHORT),
                ("dmYResolution", wintypes.SHORT),
                ("dmTTOption", wintypes.SHORT),
                ("dmCollate", wintypes.SHORT),
                ("dmFormName", wintypes.WCHAR * 32),
                ("dmLogPixels", wintypes.WORD),
                ("dmBitsPerPel", wintypes.DWORD),
                ("dmPelsWidth", wintypes.DWORD),
                ("dmPelsHeight", wintypes.DWORD),
                ("dmDisplayFlags", wintypes.DWORD),
                ("dmDisplayFrequency", wintypes.DWORD),
                ("dmICMMethod", wintypes.DWORD),
                ("dmICMIntent", wintypes.DWORD),
                ("dmMediaType", wintypes.DWORD),
                ("dmDitherType", wintypes.DWORD),
                ("dmReserved1", wintypes.DWORD),
                ("dmReserved2", wintypes.DWORD),
                ("dmPanningWidth", wintypes.DWORD),
                ("dmPanningHeight", wintypes.DWORD),
            ]

        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if ctypes.windll.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):
            hz = int(dm.dmDisplayFrequency)
            if hz >= 30:
                return hz
    except Exception:
        pass
    return 60


def measure_ping(target_host: Optional[str] = None, timeout_ms: int = 1000) -> Optional[float]:
    """Measure round-trip network latency (ping) in milliseconds via non-blocking ICMP echo."""
    host = target_host or "8.8.8.8"
    try:
        if sys.platform == "win32":
            cmd = ["ping", "-n", "1", "-w", str(timeout_ms), host]
            flags = subprocess.CREATE_NO_WINDOW
            out = subprocess.check_output(cmd, text=True, creationflags=flags)
            m = re.search(r"time[=<](\d+)ms", out)
            if m:
                return float(m.group(1))
        else:
            cmd = ["ping", "-c", "1", "-W", str(max(1, timeout_ms // 1000)), host]
            out = subprocess.check_output(cmd, text=True)
            m = re.search(r"time=(\d+(\.\d+)?) ms", out)
            if m:
                return float(m.group(1))
    except Exception:
        pass
    return None


def find_game_server_endpoint(target_pid: Optional[int] = None) -> Optional[str]:
    """Inspect active TCP connections of game process to locate game server IP."""
    if not target_pid:
        return None
    try:
        p = psutil.Process(target_pid)
        for c in p.net_connections(kind="inet"):
            if c.status == "ESTABLISHED" and c.raddr:
                rip = c.raddr.ip
                if not rip.startswith("127.") and not rip.startswith("192.168.") and not rip.startswith("10."):
                    return rip
    except Exception:
        pass
    return None


@dataclass
class BenchmarkSample:
    """Snapshot of gaming performance, power draw, and system load for 1 second."""
    timestamp: str
    fps: Optional[float]
    frame_time_ms: Optional[float]
    ping_ms: float
    # Power per device
    total_system_watts: Optional[float]
    gpu_watts: Optional[float]
    cpu_watts: Optional[float]
    platform_watts: Optional[float]
    # Hardware settings & clocks
    gpu_clock_mhz: Optional[int]
    gpu_temp_c: Optional[float]
    gpu_limit_watts: Optional[float]
    cpu_freq_mhz: Optional[float]
    # System load
    gpu_util_pct: Optional[float]
    cpu_util_pct: float
    ram_used_mb: int
    ram_free_mb: int
    vram_used_mb: Optional[int]
    vram_total_mb: Optional[int]
    swap_used_mb: int
    disk_read_mb_s: float
    disk_write_mb_s: float
    net_down_kb_s: float
    net_up_kb_s: float
    diagnostic_tags: str = ""
    fps_source: str = "unavailable"
    frame_count: int = 0
    gateway_ping_ms: Optional[float] = None
    reference_ping_ms: Optional[float] = None
    gateway_status: str = "not_measured"
    reference_status: str = "not_measured"
    cpu_temp_c: Optional[int] = None
    cpu_peak_core_pct: Optional[float] = None
    ram_total_mb: Optional[int] = None
    render_latency_ms: Optional[float] = None
    render_latency_p99_ms: Optional[float] = None
    render_latency_sample_count: int = 0
    wifi_signal_percent: Optional[float] = None
    wifi_rssi_dbm: Optional[float] = None
    wifi_receive_mbps: Optional[float] = None
    wifi_transmit_mbps: Optional[float] = None
    candidate_ping_ms: Optional[float] = None
    candidate_status: str = "not_measured"


class BenchmarkEngine:
    """Manages recording, aggregation, persistence, and sorting of benchmark sessions."""

    def __init__(self, booster=None):
        self.booster = booster
        self.power_mgr = power.PowerManager()
        self.telemetry_collector = telemetry.TelemetryCollector()
        self.display_hz = get_display_refresh_rate()

        self.is_recording = False
        self.is_waiting = False
        self._wait_thread: Optional[threading.Thread] = None
        self._wait_stop_event = threading.Event()
        self._armed_target_pid: Optional[int] = None
        self._armed_session_name: Optional[str] = None
        self._armed_context = ""
        self._armed_elevated = False
        self.wait_error: Optional[str] = None
        self.session_id: Optional[str] = None
        self.session_name: str = ""
        self.benchmark_context = ""
        self.target_fps = 60
        self.game_name: str = "System"
        self.game_pid: Optional[int] = None
        self.server_ip: Optional[str] = None
        self.reference_ip = "1.1.1.1"
        self.gateway_ip = network_path.default_gateway()

        self.start_time: Optional[datetime] = None
        self.samples: List[BenchmarkSample] = []
        self.focus_context: Dict[str, Any] = {}
        self.focus_timeline: List[Dict[str, Any]] = []
        self.game_state_timeline: List[Dict[str, Any]] = []
        self.game_state_sampler = None
        self.build_evidence: Dict[str, Any] = {"status": "not_collected"}
        self.hardware_evidence: Dict[str, Any] = {"status": "not_collected"}
        self.adaptive_actions: List[Dict[str, Any]] = []
        self.adaptive_engine: Optional[AdaptivePerformanceEngine] = None
        self.adaptive_status = "Disabled"
        self.adaptive_parameters: Optional[AdaptiveParameters] = None
        self._evidence_thread: Optional[threading.Thread] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.RLock()
        self.frame_capture = None
        self.wireless_sensors = network_sensing.WirelessSensorCache(interval_seconds=15)
        self.endpoint_evidence: Dict[str, Any] = {"status": "not_collected", "candidates": []}
        self.candidate_probe_address: Optional[str] = None

    def get_overhead_disclosure(self) -> Dict[str, Any]:
        """Disclose transparent performance overhead metrics."""
        state = "RECORDING" if self.is_recording else "WAITING_FOR_GAME" if self.is_waiting else "OFF"
        return {
            "status": state,
            "overhead_cpu_pct": "Not measured" if self.is_recording else "Waiting for a game" if self.is_waiting else "Worker stopped",
            "overhead_ram_mb": "Depends on captured frame count",
            "overhead_disk": "Raw CSV per frame plus hardware samples after capture starts",
            "safety_profile": "External ETW capture; no game injection. Compatibility depends on the game.",
            "explanation": "FPS uses per-process PresentMon events. Game state uses external process and window APIs. Optional REA evidence inspects the executable on disk only. No frame source means N/A. CPU and total power are estimates; ping is ICMP, not in-game latency.",
        }

    def start_benchmark(self, session_name: Optional[str] = None, target_pid: Optional[int] = None, benchmark_context: str = "", elevated: bool = False) -> Dict[str, Any]:
        """Start capture now, or arm a waiter that creates no session before a game exists."""
        with self._lock:
            if self.is_recording or self.is_waiting:
                return {"status": "error", "message": "Benchmarking is already active or waiting.", "session_id": self.session_id}
            if self._worker_thread and self._worker_thread.is_alive():
                return {"status": "error", "message": "The previous capture worker is still stopping."}
            if self.adaptive_engine and self.adaptive_engine.last_requested_watts is not None:
                self.adaptive_engine.restore()
                if self.adaptive_engine.last_requested_watts is not None:
                    return {"status": "error", "message": "GPU power restoration is pending. Check the driver before starting another capture."}
            self.benchmark_context = benchmark_context.strip()[:1000]
            if not self.benchmark_context:
                log.info("Starting diagnostic recording without scene notes; controlled comparisons remain unavailable")

            detected_game, pid = self._detect_active_game(target_pid)
            if not pid and detected_game != "System Workload":
                self.is_waiting = True
                self.wait_error = None
                self._armed_target_pid = target_pid
                self._armed_session_name = session_name
                self._armed_context = self.benchmark_context
                self._armed_elevated = elevated
                self._wait_stop_event.clear()
                self._wait_thread = threading.Thread(target=self._wait_for_game, daemon=True, name="BenchmarkGameWaiter")
                self._wait_thread.start()
                log.info("Benchmark armed before game launch; no session or frame capture exists yet")
                return {"status": "waiting", "benchmark_context": self.benchmark_context,
                        "message": "Waiting for a game. Capture will start when a game is detected.",
                        "overhead": self.get_overhead_disclosure()}

            self.is_waiting = False
            self.wait_error = None
            self.session_id = str(uuid.uuid4())[:8]
            self.start_time = datetime.now()
            self.samples = []
            self.focus_timeline = []
            self.game_state_timeline = []
            self.game_state_sampler = None
            self.build_evidence = {"status": "not_collected"}
            self.hardware_evidence = {"status": "not_collected"}
            self.adaptive_actions = []
            self.adaptive_engine = None
            self.adaptive_status = "Disabled"
            self.adaptive_parameters = None
            self._evidence_thread = None
            self._stop_event.clear()
            self.game_name = detected_game
            self.game_pid = pid
            self.session_name = session_name or f"{self.game_name} - {self.start_time.strftime('%Y-%m-%d %H:%M')}"
            settings = store.load_settings()
            self.target_fps = settings['target_fps']
            if settings.get("adaptive_fps_power", False):
                self.adaptive_parameters = AdaptiveParameters.from_settings(settings)
                self.target_fps = self.adaptive_parameters.target_fps
                self.adaptive_engine = AdaptivePerformanceEngine(self.adaptive_parameters)
                self.adaptive_status = self.adaptive_engine.status
            self.focus_context = self._focus_snapshot()
            self.focus_context["sustain_background_fps"] = settings.get("sustain_background_fps", False)
            self.server_ip = None  # Reference ICMP is never presented as a game server measurement.
            self.endpoint_evidence = network_sensing.discover_endpoints(self.game_pid)
            candidate = settings.get("network_candidate_address") if settings.get("network_candidate_probe", False) else None
            self.candidate_probe_address = candidate if candidate and network_sensing.endpoint_scope(candidate) == "public" else None

            self.frame_capture = FrameCapture(self.game_pid)
            capture_started = self.frame_capture.start_elevated() if elevated else self.frame_capture.start()
            if not capture_started and self.game_pid is not None:
                message = self.frame_capture.error or "PresentMon capture could not start."
                log.error("Benchmark capture start failed for PID %s: %s", self.game_pid, message)
                return {"status": "error", "message": message, "game_pid": self.game_pid,
                        "action": "Install PresentMon or use Enable frame capture for the labeled elevated worker."}
            if capture_started:
                log.info("PresentMon capture started for game PID %s; raw file=%s", self.game_pid, self.frame_capture.raw_path)
            try:
                if self.game_pid:
                    self.game_state_sampler = GameStateSampler(self.game_pid)
            except (OSError, psutil.Error):
                log.info("Game state sampling unavailable for PID %s", self.game_pid)
            self.is_recording = True
            self._evidence_thread = threading.Thread(target=self._collect_static_evidence, daemon=True, name="BuildEvidenceWorker")
            self._evidence_thread.start()
            self._worker_thread = threading.Thread(target=self._record_loop, daemon=True, name="BenchmarkWorker")
            self._worker_thread.start()

            log.info("Started benchmark session '%s' (ID: %s)", self.session_name, self.session_id)
            return {
                "status": "started",
                "session_id": self.session_id,
                "session_name": self.session_name,
                "benchmark_context": self.benchmark_context,
                "game_name": self.game_name,
                "game_pid": self.game_pid,
                "display_refresh_hz": self.display_hz,
                "focus_context": self.focus_context,
                "overhead": self.get_overhead_disclosure(),
            }

    def _wait_for_game(self) -> None:
        """Poll without creating capture state, then start atomically unless cancelled."""
        while not self._wait_stop_event.is_set():
            detected_game, pid = self._detect_active_game(self._armed_target_pid)
            if pid:
                with self._lock:
                    if not self.is_waiting or self._wait_stop_event.is_set():
                        return
                    self.is_waiting = False
                    result = self.start_benchmark(
                        self._armed_session_name, pid, self._armed_context, self._armed_elevated)
                    if result.get("status") != "started":
                        self.wait_error = result.get("message", "Capture could not start after game detection.")
                        log.error("Deferred benchmark start failed: %s", self.wait_error)
                    return
            self._wait_stop_event.wait(1.0)

    def stop_benchmark(self) -> Optional[Dict[str, Any]]:
        """Cancel a waiter without persistence, or stop and save an active recording."""
        with self._lock:
            if self.is_waiting:
                self.is_waiting = False
                self._wait_stop_event.set()
                self._armed_target_pid = None
                self._armed_session_name = None
                self._armed_context = ""
                log.info("Deferred benchmark cancelled; no benchmark was saved")
                return {"status": "cancelled", "message": "Waiting cancelled. No benchmark was saved."}
            if not self.is_recording:
                return None

            self.is_recording = False
            self._stop_event.set()

        if self._worker_thread and self._worker_thread is not threading.current_thread() and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=15.0)
        if self.adaptive_engine:
            try:
                self.adaptive_engine.restore()
                self.adaptive_status = self.adaptive_engine.status
                self.adaptive_actions = list(self.adaptive_engine.actions)
                log.info("Adaptive control stopped; status=%s actions=%d", self.adaptive_status, len(self.adaptive_actions))
            except Exception as exc:
                self.adaptive_status = f"Restore failed: {exc}"
                log.error("Adaptive power restoration failed: %s", exc)
        if self._evidence_thread and self._evidence_thread.is_alive():
            # Static analysis is bounded separately and must never delay game capture shutdown.
            self._evidence_thread.join(timeout=2.0)

        if self.frame_capture:
            self.frame_capture.stop()
        end_time = datetime.now()
        duration_sec = round((end_time - (self.start_time or end_time)).total_seconds(), 1)

        summary = self._compute_session_summary(duration_sec, end_time)
        self._save_session(summary)
        log.info("Stopped benchmark session '%s' (%d samples, %s frames, %.3f captured seconds, sufficient=%s)",
                 self.session_name, len(self.samples), summary.get("frame_count", 0),
                 summary.get("captured_seconds", 0), summary["evidence"]["sufficient"])
        log.info("FULL RCA session=%s context=%s focus=%s evidence=%s enforcement=%s diagnostics=%s",
                 summary["session_id"], summary["benchmark_context"], summary["focus_context"], summary["evidence"],
                 summary["resource_enforcement"], self.diagnose_session(summary)["detailed_logs"])
        return summary

    def run_benchmark(self, duration_seconds: float = 30.0, repeats: int = 3,
                      session_name: Optional[str] = None, target_pid: Optional[int] = None,
                      benchmark_context: str = "", elevated: bool = False) -> Dict[str, Any]:
        """Run controlled captures in one process for optimizer/CLI automation."""
        if duration_seconds < performance_audit.MINIMUM_CAPTURE_SECONDS:
            raise ValueError(f"Duration must be at least {performance_audit.MINIMUM_CAPTURE_SECONDS:g} seconds.")
        if not 1 <= repeats <= 10:
            raise ValueError("Repeats must be from 1 to 10; use 3 for controlled comparisons.")
        runs = []
        for index in range(repeats):
            name = f"{session_name or 'Controlled gameplay'} run {index + 1}/{repeats}"
            started = self.start_benchmark(name, target_pid, benchmark_context, elevated=elevated)
            if started.get("status") != "started":
                return {"status": "error", "message": started.get("message"), "runs": runs}
            log.info("Controlled capture %s/%s started for %.1f seconds", index + 1, repeats, duration_seconds)
            self._stop_event.wait(duration_seconds)
            # ETW worker startup consumes wall time before frames arrive. Extend only
            # explicit controlled runs so captured frame time meets the same gate.
            extension_deadline = time.monotonic() + 15.0
            while time.monotonic() < extension_deadline:
                captured = self.frame_capture.snapshot().get("captured_seconds", 0) or 0
                if captured >= duration_seconds:
                    break
                self._stop_event.wait(0.25)
            summary = self.stop_benchmark()
            if summary is None:
                # The recorder may already have finalized after a PresentMon startup
                # or permission failure. Never pass a missing session to the auditor.
                return {
                    "status": "error",
                    "message": "Frame capture ended before a session could be finalized. Check capture status and permissions.",
                    "runs": runs,
                    "all_runs_sufficient": False,
                }
            runs.append(summary)
        readiness = performance_audit.comparison_readiness(runs)
        return {"status": "completed", "runs": runs, "readiness": readiness,
                "all_runs_sufficient": all(r["evidence"]["sufficient"] for r in runs)}

    def get_status(self) -> Dict[str, Any]:
        """Query real-time status of benchmark recording engine."""
        with self._lock:
            if self.is_waiting:
                return {
                    "is_recording": False, "is_waiting": True, "status": "waiting",
                    "benchmark_context": self._armed_context, "session_id": None,
                    "game_pid": None, "duration_seconds": 0.0, "samples_recorded": 0,
                    "overhead": self.get_overhead_disclosure(),
                    "total_saved_sessions": len(store.load_benchmarks()),
                }
            if not self.is_recording:
                return {
                    "is_recording": False, "is_waiting": False, "wait_error": self.wait_error,
                    "overhead": self.get_overhead_disclosure(),
                    "total_saved_sessions": len(store.load_benchmarks()),
                }

            duration = round((datetime.now() - (self.start_time or datetime.now())).total_seconds(), 1)
            sample_count = len(self.samples)
            latest = self.samples[-1] if self.samples else None

            # Current running averages and capture-quality progress.
            capture = self.frame_capture.snapshot() if self.frame_capture else {}
            avg_fps = capture.get("avg_fps")

            ping_vals = [s.ping_ms for s in self.samples if s.ping_ms > 0]
            avg_ping = round(sum(ping_vals) / len(ping_vals), 1) if ping_vals else 0.0

            sys_watts = [s.total_system_watts for s in self.samples if isinstance(s.total_system_watts, (int, float))]
            avg_w = round(sum(sys_watts) / len(sys_watts), 1) if sys_watts else None

            return {
                "is_recording": True, "is_waiting": False,
                "adaptive_status": self.adaptive_status,
                "adaptive_enabled": self.adaptive_engine is not None,
                "adaptive_actions": len(self.adaptive_actions),
                "session_id": self.session_id,
                "session_name": self.session_name,
                "benchmark_context": self.benchmark_context,
                "game_name": self.game_name,
                "game_pid": self.game_pid,
                "duration_seconds": duration,
                "samples_recorded": sample_count,
                "current_fps": latest.fps if latest else None,
                "avg_fps": avg_fps,
                "current_ping_ms": latest.ping_ms if latest else 0.0,
                "avg_ping_ms": avg_ping,
                "current_system_watts": latest.total_system_watts if latest else None,
                "avg_system_watts": avg_w,
                "frame_count": capture.get("frame_count", 0),
                "captured_seconds": capture.get("captured_seconds", 0),
                "capture_status": capture.get("fps_status", "unavailable"),
                "capture_ready_for_stop": bool(duration >= performance_audit.MINIMUM_CAPTURE_SECONDS and capture.get("frame_count", 0) >= performance_audit.MINIMUM_FRAMES),
                "minimum_duration_seconds": performance_audit.MINIMUM_CAPTURE_SECONDS,
                "minimum_frames": performance_audit.MINIMUM_FRAMES,
                "game_state": self.game_state_timeline[-1] if self.game_state_timeline else None,
                "build_evidence": self.build_evidence,
                "overhead": self.get_overhead_disclosure(),
            }

    def get_live_performance_hud(self) -> Dict[str, Any]:
        """Read existing capture only; the UI never starts hidden sampling."""
        frames = self.frame_capture.snapshot(live=True) if self.is_recording and self.frame_capture else {}
        latest = self.samples[-1] if self.is_recording and self.samples else None
        return {"fps": frames.get("avg_fps"), "low_1pct": frames.get("one_percent_low_fps"),
                "frame_time_ms": frames.get("frame_time_ms"), "render_latency_ms": frames.get("render_latency_ms"),
                "render_latency_p99_ms": frames.get("render_latency_p99_ms"),
                "ping_ms": latest.ping_ms if latest else None,
                "gpu_clock_mhz": latest.gpu_clock_mhz if latest else None,
                "game_state": self.game_state_timeline[-1] if self.game_state_timeline else None,
                "is_recording": self.is_recording, "is_waiting": self.is_waiting,
                "source": frames.get("fps_source", "unavailable"),
                "status": "Waiting for a game; no capture is running" if self.is_waiting else frames.get("fps_status", "Arm benchmarking before launch or start it during gameplay")}

    # --- Recording Worker ----------------------------------------------------

    def _focus_snapshot(self) -> Dict[str, Any]:
        foreground = game_booster.get_foreground_process_name().lower()
        return {
            "timestamp": datetime.now().isoformat(),
            "foreground_process": foreground or "unknown",
            "game_is_foreground": foreground == self.game_name.lower() if foreground else None,
        }

    def _collect_static_evidence(self) -> None:
        """Collect bounded build and hardware evidence outside the UI thread."""
        session_id = self.session_id
        evidence = collect_build_evidence(self.game_pid) if self.game_pid else {"status": "not_applicable"}
        try:
            hardware_evidence = hardware.get_full_hardware_report(cached=False)
            hardware_evidence["status"] = "collected"
        except Exception as exc:
            hardware_evidence = {"status": "unavailable", "detail": str(exc)}
        with self._lock:
            if session_id == self.session_id:
                self.build_evidence = evidence
                self.hardware_evidence = hardware_evidence

    def _record_loop(self) -> None:
        """Lightweight 1Hz sampling loop running on background worker."""
        while not self._stop_event.is_set():
            if self.frame_capture and self.game_pid is not None and not self.frame_capture.is_running():
                log.info("Frame capture ended; saving the session and restoring automatic power controls")
                self.stop_benchmark()
                return
            t0 = time.time()
            try:
                sample = self._sample_once()
                if self.adaptive_engine and self.frame_capture and not self._stop_event.is_set():
                    capture = self.frame_capture.snapshot(live=True)
                    decision = self.adaptive_engine.step(capture, sample.total_system_watts)
                    with self._lock:
                        self.adaptive_status = self.adaptive_engine.status
                        self.adaptive_actions = list(self.adaptive_engine.actions)
                    if decision.get("status") not in ("cooldown", "hold"):
                        log.info("Adaptive decision: %s", decision)
                focus = self._focus_snapshot()
                game_state = self.game_state_sampler.snapshot() if self.game_state_sampler else {
                    "timestamp": datetime.now().astimezone().isoformat(),
                    "game_pid": self.game_pid,
                    "process_status": "unavailable",
                }
                with self._lock:
                    if not self._stop_event.is_set():
                        self.samples.append(sample)
                        self.focus_timeline.append(focus)
                        self.game_state_timeline.append(game_state)
            except Exception as exc:
                log.debug("Benchmark sample error: %s", exc)

            elapsed = time.time() - t0
            sleep_time = max(0.1, 1.0 - elapsed)
            self._stop_event.wait(sleep_time)

    def _sample_once(self) -> BenchmarkSample:
        """Sample hardware power, clocks, ping, load, and frame presentation."""
        now_iso = datetime.now().isoformat()

        # 1. Power Telemetry
        metrics = self.telemetry_collector._sample_all()
        p_tel = self.power_mgr.get_power_telemetry(cpu_percent=metrics.get("cpu", {}).get("percent"))
        sys_w = p_tel.get("total_system_watts")
        gpu_info = p_tel.get("gpu", {})
        gpu_w = gpu_info.get("power_draw_watts")
        gpu_limit = gpu_info.get("current_limit_watts")
        gpu_temp = gpu_info.get("temperature_c")
        gpu_util = gpu_info.get("utilization_pct")

        cpu_info = p_tel.get("cpu", {})
        cpu_w = cpu_info.get("estimated_power_watts", 0.0)
        cpu_util = cpu_info.get("utilization_pct", 0.0)
        plat_w = p_tel.get("platform_overhead_watts", 35.0)

        # 2. Clocks & Memory Telemetry
        cpu_freq = _sampled_clock(metrics.get("cpu", {}).get("freq_mhz"))
        vram = metrics.get("vram", {})
        vram_used = vram.get("used_mb")
        vram_tot = vram.get("total_mb")
        gpu_util = vram.get("gpu_util") if vram.get("gpu_util") is not None else gpu_util
        gpu_temp = vram.get("temp_c") if vram.get("temp_c") is not None else gpu_temp

        vm = psutil.virtual_memory()
        ram_used_mb = int(vm.used / (1024 * 1024))
        ram_free_mb = int(vm.available / (1024 * 1024))

        swap = psutil.swap_memory()
        swap_used_mb = int(swap.used / (1024 * 1024))

        # Drive & Net speeds
        disk_io = metrics.get("disk_io", {})
        r_mb = disk_io.get("read_mb_s", 0.0)
        w_mb = disk_io.get("write_mb_s", 0.0)

        net = metrics.get("network", {})
        down_kb = net.get("down_speed_bps", 0.0) / 1024.0
        up_kb = net.get("up_speed_bps", 0.0) / 1024.0

        # Reuse the clock from the same telemetry sample, with no second driver query.
        gpu_clk = _sampled_clock(vram.get("clock_graphics_mhz"))

        # 3. Concurrent gateway/reference probes preserve separate failure and jitter evidence.
        path = network_path.probe_path(self.reference_ip, self.gateway_ip, measure_ping, timeout_ms=800)
        ping_val = path["reference_ping_ms"]
        candidate_ping = measure_ping(self.candidate_probe_address, timeout_ms=800) if self.candidate_probe_address else None
        wifi = self.wireless_sensors.snapshot()
        connected_wifi = next((row for row in wifi.get("interfaces", []) if row.get("connected")), {})

        # 4. Instantaneous FPS, frame time, and render latency from the same swap chain.
        frames = self.frame_capture.snapshot(live=True) if self.frame_capture else {}
        fps_val = frames.get("avg_fps")
        frame_time = frames.get("frame_time_ms")

        # Clocks at a sampled instant do not establish a bottleneck.
        diag_tags = []

        return BenchmarkSample(
            timestamp=now_iso,
            fps=fps_val,
            frame_time_ms=frame_time,
            ping_ms=round(ping_val, 1) if ping_val is not None else 0.0,
            total_system_watts=sys_w,
            gpu_watts=gpu_w,
            cpu_watts=cpu_w,
            platform_watts=plat_w,
            gpu_clock_mhz=gpu_clk,
            gpu_temp_c=gpu_temp,
            gpu_limit_watts=gpu_limit,
            cpu_freq_mhz=round(cpu_freq, 1) if cpu_freq is not None else None,
            gpu_util_pct=gpu_util,
            cpu_util_pct=round(cpu_util, 1),
            ram_used_mb=ram_used_mb,
            ram_free_mb=ram_free_mb,
            vram_used_mb=vram_used,
            vram_total_mb=vram_tot,
            swap_used_mb=swap_used_mb,
            disk_read_mb_s=round(r_mb, 2),
            disk_write_mb_s=round(w_mb, 2),
            net_down_kb_s=round(down_kb, 1),
            net_up_kb_s=round(up_kb, 1),
            diagnostic_tags=" | ".join(diag_tags),
            fps_source=frames.get("fps_source", "unavailable"),
            frame_count=frames.get("frame_count", 0),
            gateway_ping_ms=path["gateway_ping_ms"],
            reference_ping_ms=path["reference_ping_ms"],
            gateway_status=path["gateway_status"],
            reference_status=path["reference_status"],
            cpu_temp_c=metrics.get("cpu", {}).get("temp_c"),
            cpu_peak_core_pct=max(metrics.get("cpu", {}).get("cores") or [], default=None),
            ram_total_mb=metrics.get("ram", {}).get("total_mb"),
            render_latency_ms=frames.get("render_latency_ms"),
            render_latency_p99_ms=frames.get("render_latency_p99_ms"),
            render_latency_sample_count=frames.get("render_latency_sample_count", 0),
            wifi_signal_percent=connected_wifi.get("signal_percent"),
            wifi_rssi_dbm=connected_wifi.get("rssi_dbm"),
            wifi_receive_mbps=connected_wifi.get("receive_mbps"),
            wifi_transmit_mbps=connected_wifi.get("transmit_mbps"),
            candidate_ping_ms=candidate_ping,
            candidate_status="reply" if candidate_ping is not None else "no_reply" if self.candidate_probe_address else "not_enabled",
        )

    def _detect_active_game(self, target_pid: Optional[int] = None) -> Tuple[str, Optional[int]]:
        """Identify active game process or target PID."""
        if target_pid and psutil.pid_exists(target_pid):
            try:
                name = psutil.Process(target_pid).name()
                return name, target_pid
            except Exception:
                pass

        for p in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
            try:
                name = p.info["name"] or ""
                exe = p.info.get("exe") or ""
                if any(str(arg).startswith("--type=") for arg in p.info.get("cmdline") or []):
                    continue  # Chromium helpers share GMod's executable name.
                if game_booster.is_game_process(name, exe):
                    return name, p.info["pid"]
            except Exception:
                continue

        return "System Workload", None

    # --- Aggregates & Session Storage ----------------------------------------

    def _compute_session_summary(self, duration_sec: float, end_time: datetime) -> Dict[str, Any]:
        """Compute summary averages, 1% lows, and hardware stats for the session."""
        frames = self.frame_capture.snapshot() if self.frame_capture else {}
        avg_fps = frames.get("avg_fps")
        one_pct_low = frames.get("one_percent_low_fps")
        min_fps = frames.get("min_fps")
        max_fps = frames.get("max_fps")

        # Latency: preserve legacy reference averages and add separate path RCA.
        pings = [s.ping_ms for s in self.samples if s.ping_ms > 0]
        avg_ping = round(sum(pings) / len(pings), 1) if pings else 0.0
        min_ping = round(min(pings), 1) if pings else 0.0
        max_ping = round(max(pings), 1) if pings else 0.0
        path_summary = network_path.summarize(self.samples, self.reference_ip, self.gateway_ip)

        # Power
        sys_w = [s.total_system_watts for s in self.samples if isinstance(s.total_system_watts, (int, float))]
        gpu_w = [s.gpu_watts for s in self.samples if isinstance(s.gpu_watts, (int, float))]
        cpu_w = [s.cpu_watts for s in self.samples if isinstance(s.cpu_watts, (int, float))]

        avg_sys_w = round(sum(sys_w) / len(sys_w), 1) if sys_w else None
        peak_sys_w = round(max(sys_w), 1) if sys_w else None
        avg_gpu_w = round(sum(gpu_w) / len(gpu_w), 1) if gpu_w else None
        peak_gpu_w = round(max(gpu_w), 1) if gpu_w else None
        avg_cpu_w = round(sum(cpu_w) / len(cpu_w), 1) if cpu_w else None
        peak_cpu_w = round(max(cpu_w), 1) if cpu_w else None

        # RAM & VRAM
        rams = [s.ram_used_mb for s in self.samples]
        avg_ram_gb = round(sum(rams) / len(rams) / 1024.0, 2) if rams else 0.0
        vrams = [s.vram_used_mb for s in self.samples if isinstance(s.vram_used_mb, (int, float))]
        avg_vram_mb = int(sum(vrams) / len(vrams)) if vrams else None

        # Disk & Network throughput averages (kept separate)
        disk_reads = [s.disk_read_mb_s for s in self.samples]
        disk_writes = [s.disk_write_mb_s for s in self.samples]
        net_downs = [s.net_down_kb_s for s in self.samples]
        net_ups = [s.net_up_kb_s for s in self.samples]
        avg_disk_read = round(sum(disk_reads) / len(disk_reads), 2) if disk_reads else 0.0
        avg_disk_write = round(sum(disk_writes) / len(disk_writes), 2) if disk_writes else 0.0
        avg_net_down = round(sum(net_downs) / len(net_downs), 1) if net_downs else 0.0
        avg_net_up = round(sum(net_ups) / len(net_ups), 1) if net_ups else 0.0

        # Hardware settings snapshot
        hw_settings = {
            "psu_wattage": self.power_mgr.psu_wattage,
            "max_system_cap_watts": self.power_mgr.max_system_cap_watts,
            "gpu_limit_watts": self.samples[-1].gpu_limit_watts if self.samples else None,
            "monitor_refresh_hz": self.display_hz,
            "cpu_priority": low_level.get_cpu_priority(self.game_pid) if self.game_pid else None,
            "memory_priority": low_level.get_memory_priority(self.game_pid) if self.game_pid else None,
        }
        focus_states = [row.get("game_is_foreground") for row in self.focus_timeline]
        known_focus = {state for state in focus_states if isinstance(state, bool)}
        mixed_focus = known_focus == {True, False}
        focus_context = {
            **self.focus_context,
            "game_is_foreground": next(iter(known_focus)) if len(known_focus) == 1 else self.focus_context.get("game_is_foreground"),
            "foreground_samples": focus_states.count(True),
            "background_samples": focus_states.count(False),
            "unknown_focus_samples": focus_states.count(None),
            "mixed_focus": mixed_focus,
            "end": self._focus_snapshot(),
        }

        return {
            "session_id": self.session_id,
            "session_name": self.session_name,
            "benchmark_context": self.benchmark_context,
            "focus_context": focus_context,
            "focus_timeline": self.focus_timeline[:600],
            "game_state_summary": summarize_game_states(self.game_state_timeline),
            "game_state_timeline": self.game_state_timeline[:600],
            "game_state_truncated": len(self.game_state_timeline) > 600,
            "build_evidence": self.build_evidence,
            "hardware_evidence": self.hardware_evidence,
            "adaptive_actions": self.adaptive_actions,
            "adaptive_status": self.adaptive_status,
            "adaptive_parameters": asdict(self.adaptive_parameters) if self.adaptive_parameters else None,
            "network_endpoint_evidence": self.endpoint_evidence,
            "candidate_probe_address": self.candidate_probe_address,
            "candidate_probe_definition": "Optional ICMP to a user selected public socket candidate; not confirmed game server latency",
            "wifi_evidence": self.wireless_sensors.snapshot(),
            **performance_audit.telemetry_summary(self.samples),
            "target_fps": self.target_fps,
            "game_name": self.game_name,
            "game_pid": self.game_pid,
            "date": self.start_time.strftime("%Y-%m-%d %H:%M") if self.start_time else "",
            "start_time_iso": self.start_time.isoformat() if self.start_time else "",
            "end_time_iso": end_time.isoformat(),
            "duration_sec": duration_sec,
            "sample_count": len(self.samples),
            # FPS metrics
            **frames,
            "fps_source": frames.get("fps_source", "unavailable"),
            "ping_target": f"{self.reference_ip} (reference endpoint; not CS2 server latency)",
            "power_source": "GPU sensor + estimated CPU/platform power",
            "avg_fps": avg_fps,
            "one_percent_low_fps": one_pct_low,
            "min_fps": min_fps,
            "max_fps": max_fps,
            # Latency
            "avg_ping_ms": avg_ping,
            "min_ping_ms": min_ping,
            "max_ping_ms": max_ping,
            "network_path": path_summary,
            # Power consumption per device
            "avg_system_watts": avg_sys_w,
            "peak_system_watts": peak_sys_w,
            "avg_gpu_watts": avg_gpu_w,
            "peak_gpu_watts": peak_gpu_w,
            "avg_cpu_watts": avg_cpu_w,
            "peak_cpu_watts": peak_cpu_w,
            "platform_overhead_watts": 35.0,
            # Load averages
            "avg_ram_gb": avg_ram_gb,
            "avg_vram_mb": avg_vram_mb,
            "avg_disk_read_mb_s": avg_disk_read,
            "avg_disk_write_mb_s": avg_disk_write,
            "avg_net_down_kb_s": avg_net_down,
            "avg_net_up_kb_s": avg_net_up,
            "hardware_settings": hw_settings,
            "resource_enforcement": self.booster.get_enforcement_status() if self.booster else {"status": "not_attached"},
            "evidence": performance_audit.evidence_quality({**frames, "benchmark_context": self.benchmark_context, "focus_context": focus_context}),
            "samples_truncated": len(self.samples) > 600,
            "retained_sample_count": min(len(self.samples), 600),
            "samples": [asdict(s) for s in self.samples[:600]],
        }

    def diagnose_session(self, session_data: Dict[str, Any]) -> Dict[str, Any]:
        """Report measured candidates without presenting correlation as causation."""
        s = normalize_session(session_data)
        report = performance_audit.audit(s)
        sufficient = report["sufficient"]
        candidates = performance_audit.bottleneck_candidates(s)
        if not sufficient:
            primary = "Insufficient measured frame data or scene evidence"
        elif candidates:
            primary = candidates[0]["observation"]
        else:
            primary = "Sufficient frame timing; no supported bottleneck candidate crossed its evidence threshold"
        candidate_text = "\n".join(
            f"{row['subsystem']} {row['code']}: {row['observation']} {row['confidence']}" for row in candidates
        ) or "No bottleneck candidates met the configured observation thresholds."
        return {
            "primary_bottleneck": primary,
            "overall_status": "NEEDS_RCA" if s.get('ai_review_required') else "CANDIDATES_FOUND" if candidates else "MEASURED" if sufficient else "UNVERIFIED",
            "evidence": report["evidence"],
            "bottlenecks": candidates,
            "subsystem_summary": performance_audit.telemetry_summary(s.get("samples", [])),
            "detailed_logs": (
                f"{primary}\nSource: {s.get('fps_source')}\n"
                + report["frame_summary"] + "\n" + candidate_text + "\n" + "\n".join(report["warnings"]) + "\n" + report["limits"] + "\n" +
                f"Average application FPS: {metric(s.get('avg_fps'))} | 1% low: {metric(s.get('one_percent_low_fps'))}\n"
                f"Frames: {s.get('frame_count', 0)} | PID: {s.get('game_pid')}\n"
                f"Raw capture: {s.get('raw_frame_file', 'None')}\n"
                f"Network path RCA: {json.dumps(s.get('network_path', {'status': 'not_measured'}), sort_keys=True)}\n"
                f"Telemetry coverage: {json.dumps(s.get('telemetry_coverage', {}), sort_keys=True)}\n"
                "One percent low is the reciprocal of the mean slowest one percent of frame intervals.\n"
                "Power includes CPU and platform estimates. ICMP is not game latency.\n"
                "Candidates are observations, not proven root causes. Repeat the same scene three times."
            ),
        }

    def _save_session(self, session_data: Dict[str, Any]) -> None:
        """Persist session summary to disk."""
        store.append_benchmark(session_data)

    # --- Query, Sorting & Export API -----------------------------------------

    def list_sessions(self, sort_by: str = "date", reverse: bool = True, game_filter: str = "") -> List[Dict[str, Any]]:
        """List benchmark sessions sorted and filtered."""
        sessions = [normalize_session(s) for s in store.load_benchmarks()]

        for s in sessions:
            s["diagnostics"] = self.diagnose_session(s)

        if game_filter:
            flt = game_filter.lower().strip()
            sessions = [s for s in sessions if flt in s.get("game_name", "").lower() or flt in s.get("session_name", "").lower()]

        sort_key_map = {
            "date": lambda x: x.get("start_time_iso", x.get("date", "")),
            "game": lambda x: x.get("game_name", "").lower(),
            "avg_fps": lambda x: x.get("avg_fps") or -1,
            "system_watts": lambda x: x.get("peak_system_watts") if isinstance(x.get("peak_system_watts"), (int, float)) else -1,
            "duration": lambda x: x.get("duration_sec") or 0.0,
            "ping": lambda x: x.get("avg_ping_ms") if x.get("avg_ping_ms") is not None else float('inf'),
        }
        key_fn = sort_key_map.get(sort_by, sort_key_map["date"])
        sessions.sort(key=key_fn, reverse=reverse)
        return sessions

    def get_session_details(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get full session data including all second-by-second samples and attached diagnostics."""
        for s in store.load_benchmarks():
            if s.get("session_id") == session_id:
                s = normalize_session(s)
                if s.get('recording_mode') == 'lite_incident':
                    # Only our known incident directory/hex ID, never an arbitrary path from imported JSON.
                    sid = s.get('session_id', '')
                    if re.fullmatch(r'[0-9a-f]{8}', sid):
                        try:
                            path = store.SETTINGS_FILE.parent/'incidents'/(sid+'.json')
                            if path.stat().st_size <= 8*1024**2:
                                detail = json.loads(path.read_text(encoding='utf-8'))
                                if isinstance(detail, dict) and detail.get('session_id') == sid:
                                    s['frame_intervals'] = detail.get('frame_intervals', [])
                                    if isinstance(detail.get('samples'), list) and detail['samples']:
                                        s['samples'] = detail['samples']
                        except (OSError, ValueError):
                            s['detailed_evidence_status'] = 'Unavailable; retained summary only'
                s["diagnostics"] = self.diagnose_session(s)
                return s
        return None

    def delete_session(self, session_id: str) -> bool:
        """Delete a benchmark session by ID."""
        sessions = store.load_benchmarks()
        initial_len = len(sessions)
        filtered = [s for s in sessions if s.get("session_id") != session_id]
        if len(filtered) < initial_len:
            store.save_benchmarks(filtered)
            return True
        return False

    def clear_all(self) -> int:
        """Clear all stored benchmark sessions."""
        sessions = store.load_benchmarks()
        count = len(sessions)
        store.save_benchmarks([])
        return count

    def export_csv(self, session_id: str, dest_path: str) -> bool:
        """Export session samples to CSV format."""
        session = self.get_session_details(session_id)
        if not session or "samples" not in session:
            return False
        samples = session["samples"]
        if not samples:
            return False
        try:
            with open(dest_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=list(samples[0].keys()))
                writer.writeheader()
                for s in samples:
                    writer.writerow(s)
            return True
        except Exception as exc:
            log.warning("Export CSV failed: %s", exc)
            return False

    def export_json(self, session_id: str, dest_path: str) -> bool:
        """Export session data to JSON file."""
        session = self.get_session_details(session_id)
        if not session:
            return False
        try:
            with open(dest_path, "w", encoding="utf-8") as f:
                json.dump(session, f, indent=2)
            return True
        except Exception as exc:
            log.warning("Export JSON failed: %s", exc)
            return False
