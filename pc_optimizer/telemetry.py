"""Hardware and System Telemetry Engine.

Provides real-time cross-platform metrics for:
- GPU VRAM (Used, Total, Free, Util %, Temp) via nvidia-smi / NVML / WMI / sysfs
- Physical RAM & Paging File / Swap Usage
- CPU Usage (Total, per-core breakdown, clock frequency)
- Drive I/O (Read/Write MB/s) & Storage capacity per mounted volume
- Network Bandwidth (Upload/Download MB/s)
- Process Table with live RAM, Virtual Memory, CPU, and Priority status
"""

import ctypes
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .driver_tools import driver_environment, nvidia_executable

import psutil

from . import hardware, low_level

log = logging.getLogger(__name__)


def format_speed(bytes_per_sec: float) -> str:
    """Format bandwidth rate into human-readable string supporting high-speed Gbps/TBps."""
    if bytes_per_sec < 1024:
        return f"{bytes_per_sec:.0f} B/s"
    elif bytes_per_sec < 1024**2:
        return f"{bytes_per_sec / 1024:.1f} KB/s"
    elif bytes_per_sec < 1024**3:
        return f"{bytes_per_sec / (1024**2):.1f} MB/s"
    elif bytes_per_sec < 1024**4:
        return f"{bytes_per_sec / (1024**3):.2f} GB/s"
    else:
        return f"{bytes_per_sec / (1024**4):.2f} TB/s"


def format_bytes(total_bytes: float) -> str:
    """Format storage size into human-readable string supporting TB and PB scales."""
    if total_bytes < 1024:
        return f"{total_bytes:.0f} B"
    elif total_bytes < 1024**2:
        return f"{total_bytes / 1024:.1f} KB"
    elif total_bytes < 1024**3:
        return f"{total_bytes / (1024**2):.1f} MB"
    elif total_bytes < 1024**4:
        return f"{total_bytes / (1024**3):.2f} GB"
    elif total_bytes < 1024**5:
        return f"{total_bytes / (1024**4):.2f} TB"
    else:
        return f"{total_bytes / (1024**5):.2f} PB"


class TelemetryCollector:
    """Thread-safe background telemetry collector with non-blocking caching."""

    def __init__(self, interval: float = 1.0):
        self.interval = interval
        self._lock = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None

        # Cached metrics
        self._last_metrics: Dict[str, Any] = self._empty_metrics()
        self._last_disk_io = psutil.disk_io_counters()
        self._last_net_io = psutil.net_io_counters()
        self._last_io_time = time.time()
        self._cpu_model = "CPU"
        self._memory_specs = {}
        self._storage_specs = []
        self._sensor_thread = None
        self._sensor_refresh_at = 0.0
        self._temperature_value = (None, "CPU temperature sensor has not reported")
        self._nvml_session = None

        # Prime psutil cpu counters
        psutil.cpu_percent(interval=None)
        psutil.cpu_percent(interval=None, percpu=True)

    def _empty_metrics(self) -> Dict[str, Any]:
        return {
            "vram": {
                "total_mb": None, "used_mb": None, "free_mb": None, "percent": None,
                "gpu_util": None, "temp_c": None, "name": "GPU",
                "power_watts": None, "clock_graphics_mhz": None, "clock_mem_mhz": None,
                "source": "Waiting for the first GPU measurement",
            },
            "ram": {"total_mb": 0, "used_mb": 0, "available_mb": 0, "percent": 0.0},
            "swap": {"total_mb": 0, "used_mb": 0, "free_mb": 0, "percent": 0.0},
            "cpu": {"percent": 0.0, "cores": [], "freq_mhz": 0},
            "disk_io": {"read_mb_s": 0.0, "write_mb_s": 0.0},
            "drives": [],
            "network": {"down_mb_s": 0.0, "up_mb_s": 0.0},
            "timestamp": time.time(),
        }

    def start(self) -> None:
        """Start the background metrics sampling daemon."""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="TelemetryCollector")
        self._thread.start()

    def stop(self) -> None:
        """Stop background sampling."""
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def get_latest_metrics(self) -> Dict[str, Any]:
        """Fetch the most recent cached snapshot without blocking the caller."""
        with self._lock:
            return dict(self._last_metrics)

    def _run_loop(self) -> None:
        while self._running:
            try:
                metrics = self._sample_all()
                with self._lock:
                    self._last_metrics = metrics
            except Exception as exc:
                log.debug("Telemetry sampling error: %s", exc)
            time.sleep(self.interval)

    def _sample_all(self) -> Dict[str, Any]:
        now = time.time()
        dt = max(0.1, now - self._last_io_time)

        # 1. RAM & Swap / Paging File
        vm = psutil.virtual_memory()
        ram_data = {
            "total_mb": round(vm.total / (1024 * 1024)),
            "used_mb": round(vm.used / (1024 * 1024)),
            "available_mb": round(vm.available / (1024 * 1024)),
            "percent": vm.percent,
        }

        swap = psutil.swap_memory()
        swap_data = {
            "total_mb": round(swap.total / (1024 * 1024)),
            "used_mb": round(swap.used / (1024 * 1024)),
            "free_mb": round(swap.free / (1024 * 1024)),
            "percent": swap.percent,
        }

        # 2. CPU (differentiating physical cores vs logical threads, clamped 0..100%)
        cpu_total = round(min(100.0, max(0.0, float(psutil.cpu_percent(interval=None) or 0.0))), 1)
        raw_threads = psutil.cpu_percent(interval=None, percpu=True) or []
        cpu_threads = [round(min(100.0, max(0.0, float(v or 0.0))), 1) for v in raw_threads]
        phys_count = max(1, int(psutil.cpu_count(logical=False) or 0) or max(1, len(cpu_threads) // 2 or 6))
        thread_count = max(phys_count, int(psutil.cpu_count(logical=True) or 0) or len(cpu_threads) or 12)
        t_per_c = max(1, round(len(cpu_threads) / phys_count)) if cpu_threads else max(1, thread_count // phys_count)
        physical_cores = []
        for idx in range(phys_count):
            chunk = cpu_threads[idx * t_per_c : (idx + 1) * t_per_c]
            if chunk:
                physical_cores.append(round(min(100.0, max(0.0, sum(chunk) / len(chunk))), 1))
        cpu_freq = psutil.cpu_freq()
        self._schedule_sensor_refresh(now)
        cpu_temp, cpu_temp_src = self._temperature_value
        cpu_data = {
            "percent": cpu_total,
            "cores": cpu_threads,
            "logical_threads": cpu_threads,
            "physical_cores": physical_cores,
            "physical_cores_count": phys_count,
            "logical_threads_count": thread_count,
            "freq_mhz": round(cpu_freq.current) if cpu_freq else None,
            "temp_c": cpu_temp,
            "temp_source": cpu_temp_src,
            "model": self._cpu_model,
        }

        # 3. Disk I/O & Drives
        io_time = time.monotonic()
        dt = max(.1, io_time - getattr(self, '_counter_time', io_time - dt))
        curr_disk_io = psutil.disk_io_counters()
        read_bytes_s = 0.0
        write_bytes_s = 0.0
        if curr_disk_io and self._last_disk_io:
            read_bytes = curr_disk_io.read_bytes - self._last_disk_io.read_bytes
            write_bytes = curr_disk_io.write_bytes - self._last_disk_io.write_bytes
            read_bytes_s = max(0.0, read_bytes / dt)
            write_bytes_s = max(0.0, write_bytes / dt)
        self._last_disk_io = curr_disk_io

        drives_data = []
        for part in psutil.disk_partitions(all=False):
            # Skip optical or pseudo mountpoints
            if sys.platform == "win32" and "cdrom" in part.opts:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
                drives_data.append({
                    "device": part.device,
                    "mountpoint": part.mountpoint,
                    "fstype": part.fstype,
                    "total_bytes": usage.total,
                    "free_bytes": usage.free,
                    "total_formatted": format_bytes(usage.total),
                    "free_formatted": format_bytes(usage.free),
                    "total_gb": round(usage.total / (1024**3), 1),
                    "free_gb": round(usage.free / (1024**3), 1),
                    "used_gb": round(usage.used / (1024**3), 1),
                    "percent": usage.percent,
                })
            except Exception:
                pass

        # 4. Network
        curr_net_io = psutil.net_io_counters()
        down_bytes_s = 0.0
        up_bytes_s = 0.0
        if curr_net_io and self._last_net_io:
            recv_bytes = curr_net_io.bytes_recv - self._last_net_io.bytes_recv
            sent_bytes = curr_net_io.bytes_sent - self._last_net_io.bytes_sent
            down_bytes_s = max(0.0, recv_bytes / dt)
            up_bytes_s = max(0.0, sent_bytes / dt)
        self._last_net_io = curr_net_io
        self._counter_time = io_time
        self._last_io_time = now

        # 5. GPU VRAM
        vram_data = self._query_vram()

        return {
            "vram": vram_data,
            "ram": ram_data,
            "swap": swap_data,
            "cpu": cpu_data,
            "disk_io": {
                "read_mb_s": round(read_bytes_s / (1024**2), 2),
                "write_mb_s": round(write_bytes_s / (1024**2), 2),
                "read_speed": format_speed(read_bytes_s),
                "write_speed": format_speed(write_bytes_s),
            },
            "drives": drives_data,
            "storage_sensors": self._storage_specs,
            "memory_specs": self._memory_specs,
            "network": {
                "down_mb_s": round(down_bytes_s / (1024**2), 2),
                "up_mb_s": round(up_bytes_s / (1024**2), 2),
                "down_speed_bps": down_bytes_s,
                "up_speed_bps": up_bytes_s,
                "down_speed": format_speed(down_bytes_s),
                "up_speed": format_speed(up_bytes_s),
            },
            "timestamp": now,
        }

    def _schedule_sensor_refresh(self, now):
        # Slow CIM inventory must not stall the live frame and hardware sampler, and static hardware specs do not change every minute.
        if (self._sensor_refresh_at > 0 and now - self._sensor_refresh_at < 3600) or (self._sensor_thread and self._sensor_thread.is_alive()):
            return
        try:
            from . import gmod_watch
            if self._sensor_refresh_at > 0 and gmod_watch.possible_game_running():
                return
        except Exception:
            pass
        self._sensor_refresh_at = now
        def collect():
            try:
                cpu = hardware.get_cpu_specs()
                self._cpu_model = cpu.get("model") or "CPU"
                self._temperature_value = (cpu.get("temperature_c"), cpu.get("temp_source"))
                self._memory_specs = hardware.get_ram_specs()
                self._storage_specs = hardware.get_storage_specs()
            except Exception:
                log.exception("Background hardware inventory unavailable")
        self._sensor_thread = threading.Thread(target=collect, daemon=True, name="HardwareInventory")
        self._sensor_thread.start()

    def _query_nvml_inproc(self) -> Optional[Dict[str, Any]]:
        """Read VRAM, utilization, temperature, power, and clocks via nvml.dll with zero subprocesses."""
        if sys.platform != "win32":
            return None
        nvml_path = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvml.dll"
        if not nvml_path.exists():
            return None
        try:
            if self._nvml_session is None:
                nv = ctypes.WinDLL(str(nvml_path))
                if nv.nvmlInit_v2() != 0:
                    return None
                handle = ctypes.c_void_p()
                if nv.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0:
                    return None
                buf = ctypes.create_string_buffer(96)
                name = "NVIDIA GPU"
                if nv.nvmlDeviceGetName(handle, buf, 96) == 0 and buf.value:
                    name = buf.value.decode("utf-8", errors="replace").strip() or "NVIDIA GPU"
                self._nvml_session = (nv, handle, name)

            nv, handle, name = self._nvml_session

            class _NvmlMemory(ctypes.Structure):
                _fields_ = [
                    ("total", ctypes.c_ulonglong),
                    ("free", ctypes.c_ulonglong),
                    ("used", ctypes.c_ulonglong),
                ]

            class _NvmlUtil(ctypes.Structure):
                _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

            mem = _NvmlMemory()
            if nv.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)) != 0 or mem.total == 0:
                return None
            total = int(mem.total // (1024 * 1024))
            used = int(mem.used // (1024 * 1024))
            free = int(mem.free // (1024 * 1024))
            pct = round((used / total) * 100, 1) if total else None

            util = _NvmlUtil()
            gpu_util = int(util.gpu) if nv.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(util)) == 0 else None

            temp_val = ctypes.c_uint()
            temp_c = int(temp_val.value) if nv.nvmlDeviceGetTemperature(handle, 0, ctypes.byref(temp_val)) == 0 else None

            pwr_mw = ctypes.c_uint()
            power_watts = round(pwr_mw.value / 1000.0, 1) if nv.nvmlDeviceGetPowerUsage(handle, ctypes.byref(pwr_mw)) == 0 else None

            clk_gr = ctypes.c_uint()
            clock_graphics_mhz = int(clk_gr.value) if nv.nvmlDeviceGetClockInfo(handle, 0, ctypes.byref(clk_gr)) == 0 else None

            clk_mem = ctypes.c_uint()
            clock_mem_mhz = int(clk_mem.value) if nv.nvmlDeviceGetClockInfo(handle, 2, ctypes.byref(clk_mem)) == 0 else None

            if getattr(self, "_gpu_failure", None):
                log.info("NVIDIA telemetry recovered (NVML): %s", name)
                self._gpu_failure = None

            return {
                "total_mb": total, "used_mb": used, "free_mb": free, "percent": pct,
                "gpu_util": gpu_util, "temp_c": temp_c, "name": name,
                "power_watts": power_watts, "clock_graphics_mhz": clock_graphics_mhz,
                "clock_mem_mhz": clock_mem_mhz, "source": "NVIDIA NVML (in-process)",
            }
        except Exception as exc:
            log.debug("In-process NVML query unavailable, falling back: %s", exc)
            self._nvml_session = None
            return None

    def _query_vram(self) -> Dict[str, Any]:
        """Query measured VRAM, preserving unavailable values instead of inventing zeroes."""
        nvml_data = self._query_nvml_inproc()
        if nvml_data is not None:
            return nvml_data
        try:
            cmd = [
                nvidia_executable(),
                "--query-gpu=memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,name,power.draw,clocks.current.graphics,clocks.current.memory",
                "--format=csv,noheader,nounits",
            ]
            res = subprocess.run(
                cmd, capture_output=True, text=True, timeout=3.0, env=driver_environment(),
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            if res.returncode == 0 and res.stdout.strip():
                parts = [p.strip() for p in res.stdout.strip().split("\n")[0].split(",")]
                if len(parts) >= 5:
                    def number(index: int, integer: bool = False):
                        try:
                            value = float(parts[index])
                            if not math.isfinite(value) or value < 0:
                                return None
                            return int(value) if integer else value
                        except (IndexError, TypeError, ValueError, OverflowError):
                            return None

                    total = number(0, True)
                    used = number(1, True)
                    free = number(2, True)
                    if getattr(self, '_gpu_failure', None):
                        log.info("NVIDIA telemetry recovered: %s", parts[5] if len(parts) > 5 else "NVIDIA GPU")
                        self._gpu_failure = None
                    pct = round((used / total) * 100, 1) if used is not None and total else None
                    return {
                        "total_mb": total, "used_mb": used, "free_mb": free, "percent": pct,
                        "gpu_util": number(3, True), "temp_c": number(4, True),
                        "name": parts[5] if len(parts) > 5 and parts[5] else "NVIDIA GPU",
                        "power_watts": number(6), "clock_graphics_mhz": number(7, True),
                        "clock_mem_mhz": number(8, True), "source": "NVIDIA NVML",
                    }
            reason = (res.stderr or res.stdout or f"Exit {res.returncode}").strip()[:200]
            if getattr(self, '_gpu_failure', None) != reason:
                log.warning("NVIDIA telemetry failed; using explicit fallback: %s", reason)
                self._gpu_failure = reason
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            log.warning("NVIDIA VRAM query unavailable: %s", exc)

        if sys.platform == "win32":
            windows_data = self._query_windows_vram()
            if windows_data is not None:
                return windows_data

        if sys.platform.startswith("linux"):
            for card in range(4):
                used_path = f"/sys/class/drm/card{card}/device/mem_info_vram_used"
                total_path = f"/sys/class/drm/card{card}/device/mem_info_vram_total"
                if os.path.exists(used_path) and os.path.exists(total_path):
                    try:
                        with open(used_path) as fu, open(total_path) as ft:
                            used = int(fu.read().strip()) // (1024 * 1024)
                            total = int(ft.read().strip()) // (1024 * 1024)
                            return {
                                "total_mb": total, "used_mb": used, "free_mb": max(0, total - used),
                                "percent": round((used / total) * 100, 1) if total > 0 else None,
                                "gpu_util": None, "temp_c": None, "name": f"card{card}",
                                "power_watts": None, "clock_graphics_mhz": None, "clock_mem_mhz": None,
                                "source": "Linux DRM VRAM counters",
                            }
                    except (OSError, ValueError):
                        pass

        return {
            "total_mb": None, "used_mb": None, "free_mb": None, "percent": None,
            "gpu_util": None, "temp_c": None, "name": "GPU telemetry unavailable",
            "power_watts": None, "clock_graphics_mhz": None, "clock_mem_mhz": None,
            "source": "No supported GPU memory sensor returned a measurement",
        }

    def _query_windows_vram(self) -> Optional[Dict[str, Any]]:
        """Read dedicated GPU usage without treating truncated AdapterRAM as capacity."""
        script = (
            "$c=@(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory "
            "| Select-Object Name,DedicatedUsage,DedicatedLimit,SharedUsage,TotalCommitted); "
            "$e=@(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine "
            "| Select-Object Name,UtilizationPercentage); "
            "$a=@(Get-CimInstance Win32_VideoController | Select-Object Name,PNPDeviceID); "
            "[pscustomobject]@{Counters=$c;Engines=$e;Adapters=$a} | ConvertTo-Json -Depth 3 -Compress"
        )
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, text=True, timeout=3.0, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if result.returncode != 0 or not result.stdout.strip():
                return None
            payload = json.loads(result.stdout)
            counters = payload.get("Counters") or []
            if isinstance(counters, dict):
                counters = [counters]
            valid = [row for row in counters if isinstance(row.get("DedicatedUsage"), (int, float))
                     and not isinstance(row.get("DedicatedUsage"), bool) and row["DedicatedUsage"] >= 0]
            if not valid:
                return None
            counter = max(valid, key=lambda row: row["DedicatedUsage"])
            used = int(counter["DedicatedUsage"] / (1024 * 1024))
            limit = counter.get("DedicatedLimit")
            total = int(limit / (1024 * 1024)) if isinstance(limit, (int, float)) and not isinstance(limit, bool) and limit > 0 else None

            counter_name = str(counter.get("Name") or "")
            luid = counter_name.split("luid_", 1)[1].split("_phys", 1)[0] if "luid_" in counter_name else ""
            engines = payload.get("Engines") or []
            if isinstance(engines, dict):
                engines = [engines]
            engine_totals = {}
            for row in engines:
                name = str(row.get("Name") or "")
                value = row.get("UtilizationPercentage")
                if (luid and luid in name.split("_phys", 1)[0] and "_eng_" in name
                        and isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 100):
                    engine = name.split("_eng_", 1)[1]
                    engine_totals[engine] = engine_totals.get(engine, 0.0) + value
            gpu_util = round(min(100.0, max(engine_totals.values())), 1) if engine_totals else None

            adapters = payload.get("Adapters") or []
            if isinstance(adapters, dict):
                adapters = [adapters]
            names = [str(row.get("Name") or "") for row in adapters]
            physical = [name for name in names if name and not any(token in name.lower()
                        for token in ("basic render", "basic display", "virtual", "remote"))]
            name = physical[0] if len(physical) == 1 else "Windows GPU; adapters: " + ", ".join(physical)
            return {
                "total_mb": total, "used_mb": used,
                "free_mb": max(0, total - used) if total is not None else None,
                "percent": round(used / total * 100, 1) if total else None,
                "gpu_util": gpu_util, "temp_c": None, "name": name,
                "power_watts": None, "clock_graphics_mhz": None, "clock_mem_mhz": None,
                "source": "Windows dedicated memory and engine counters; highest memory adapter",
            }
        except (OSError, ValueError, TypeError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
            log.debug("Windows VRAM query unavailable: %s", exc)
            return None


def get_process_snapshot(filter_text: str = "") -> List[Dict[str, Any]]:
    """Capture live process table with RAM, Pagefile commit, CPU %, and Priority.
    
    Includes Memory Priority (1-5) and CPU Priority Class.
    """
    results = []
    filter_lower = filter_text.strip().lower()

    from .process_metrics import readable_memory
    logical_threads = max(1, int(psutil.cpu_count(logical=True) or 12))
    for p in psutil.process_iter(["pid", "name"]):
        try:
            info = p.info
            pid = info["pid"]
            name = info["name"] or "Unknown"

            if filter_lower and filter_lower not in name.lower() and str(pid) != filter_lower:
                continue

            mem = readable_memory(p)
            if mem is None:
                continue  # Protected/exited process; do not invoke an expensive fallback.
            ws_mb = round(mem.rss / (1024 * 1024), 1) if mem else 0.0
            private = getattr(mem,'private',None)
            priv_mb = round(private/(1024*1024),1) if private is not None else None
            raw_cpu = float(p.cpu_percent() or 0.0)
            cpu_pct = round(min(100.0, max(0.0, raw_cpu / logical_threads)), 1)

            # Memory and CPU priorities
            mem_prio = low_level.get_memory_priority(pid)
            cpu_prio = low_level.get_cpu_priority(pid)

            results.append({
                "pid": pid,
                "name": name,
                "ws_mb": ws_mb,
                "priv_mb": priv_mb,
                "cpu_percent": cpu_pct,
                "memory_priority": mem_prio,
                "cpu_priority": cpu_prio,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    # Sort primarily by Working Set (Real RAM) descending
    results.sort(key=lambda x: x["ws_mb"], reverse=True)
    return results
