"""Measured hardware specifications and sensor availability.

Every value comes from the operating system, a vendor sensor, or psutil.
Unsupported measurements remain None. No model, temperature, capacity, health,
or throughput is invented for a machine that did not report it.
"""
from __future__ import annotations

import json
import logging
import math
import os
import platform
import re
import subprocess
import sys
import threading
import time
from typing import Any, Optional

from .driver_tools import driver_environment, nvidia_executable

import psutil

log = logging.getLogger(__name__)
_STATIC_SPECS_CACHE: Optional[dict[str, Any]] = None
_CACHE_LOCK = threading.Lock()


def _number(value: Any) -> Optional[float]:
    """Convert a real numeric sensor value while rejecting placeholders."""
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _integer(value: Any) -> Optional[int]:
    number = _number(value)
    return int(round(number)) if number is not None else None


def _run_ps_json(command: str, timeout: float = 4.0) -> Optional[Any]:
    """Run a fixed read only PowerShell query and decode its JSON result."""
    if sys.platform != "win32":
        return None
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )
        output = result.stdout.strip()
        return json.loads(output) if result.returncode == 0 and output else None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.debug("Hardware query unavailable: %s", exc)
        return None


def _rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        return [payload]
    return [row for row in payload or [] if isinstance(row, dict)]


def _get_cpu_temperature() -> tuple[Optional[int], str]:
    """Return a measured CPU temperature or an explicit unavailable state."""
    if sys.platform.startswith("linux"):
        try:
            sensors = psutil.sensors_temperatures()
            for name in ("coretemp", "k10temp", "cpu_thermal"):
                for sensor in sensors.get(name, []):
                    value = _number(getattr(sensor, "current", None))
                    if value is not None and 0 < value <= 110:
                        return int(round(value)), f"Linux hwmon {name}"
        except (AttributeError, OSError):
            pass
        for index in range(8):
            path = f"/sys/class/thermal/thermal_zone{index}/temp"
            try:
                with open(f"/sys/class/thermal/thermal_zone{index}/type", encoding="utf-8") as stream:
                    if stream.read().strip() not in ("x86_pkg_temp", "cpu_thermal"):
                        continue
                with open(path, encoding="utf-8") as stream:
                    value = float(stream.read().strip())
                value = value / 1000 if value > 1000 else value
                if 0 < value <= 110:
                    return int(round(value)), "Linux thermal zone"
            except (OSError, ValueError):
                continue

    # ACPI thermal zones do not identify the CPU package. Never label them as CPU.
    return None, "CPU temperature unavailable: no supported sensor returned a measurement"


def get_cpu_specs() -> dict[str, Any]:
    """Return actual CPU identity, topology, clocks, and sensor availability."""
    frequency = psutil.cpu_freq()
    cpu: dict[str, Any] = {
        "model": platform.processor().strip() or "Unknown CPU",
        "cores": psutil.cpu_count(logical=False),
        "threads": psutil.cpu_count(logical=True),
        "base_mhz": None,
        "max_turbo_mhz": _integer(frequency.max) if frequency else None,
        "current_mhz": _integer(frequency.current) if frequency else None,
        "l2_cache_mb": None,
        "l3_cache_mb": None,
        "socket": None,
        "temperature_c": None,
        "temp_status": "Sensor unavailable",
        "temp_source": "Not measured",
    }
    payload = _run_ps_json(
        "Get-CimInstance Win32_Processor | Select-Object -First 1 Name,NumberOfCores,"
        "NumberOfLogicalProcessors,MaxClockSpeed,L2CacheSize,L3CacheSize,SocketDesignation | ConvertTo-Json"
    )
    if isinstance(payload, dict):
        if payload.get("Name"):
            cpu["model"] = re.sub(r"\s+", " ", str(payload["Name"])).strip()
        cpu["cores"] = _integer(payload.get("NumberOfCores")) or cpu["cores"]
        cpu["threads"] = _integer(payload.get("NumberOfLogicalProcessors")) or cpu["threads"]
        cpu["base_mhz"] = _integer(payload.get("MaxClockSpeed"))
        cpu["socket"] = str(payload.get("SocketDesignation") or "").strip() or None
        for key, source in (("l2_cache_mb", "L2CacheSize"), ("l3_cache_mb", "L3CacheSize")):
            size = _number(payload.get(source))
            cpu[key] = round(size / 1024, 1) if size is not None else None

    temperature, source = _get_cpu_temperature()
    cpu["temperature_c"] = temperature
    cpu["temp_source"] = source
    if temperature is not None:
        cpu["temp_status"] = "High" if temperature >= 85 else "Warm" if temperature >= 70 else "Measured"
    return cpu


# SMBIOS memory form factors (Win32_PhysicalMemory.FormFactor). SODIMM is a
# laptop-size module; seeing one on a desktop board means a SODIMM-to-DIMM adapter.
_FORM_FACTORS = {
    0: "Unknown", 1: "Other", 7: "SIMM", 8: "DIMM", 9: "TSOP",
    11: "RIMM", 12: "SODIMM", 13: "SRIMM", 21: "BGA",
}


def _assess_memory_watch(sticks: list[dict[str, Any]]) -> dict[str, Any]:
    """Flag memory conditions that affect stability and speed from measured modules.

    Nothing here is invented: every flag derives from the reported form factor,
    capacity, rated speed, and configured speed of the installed modules. This is
    what lets the optimizer watch out for SODIMM-adapter and mixed-memory issues.
    """
    advisories: list[str] = []
    codes = [s.get("form_factor_code") for s in sticks]
    form_names = sorted({s["form_factor"] for s in sticks if s.get("form_factor")})
    sodimm_slots = [s["slot"] for s in sticks if s.get("form_factor_code") == 12]
    sodimm_present = bool(sodimm_slots)
    # A SODIMM alongside a true DIMM/RIMM on the same system means a desktop board
    # running a laptop module through an adapter.
    adapter_likely = sodimm_present and any(c in (8, 11) for c in codes)
    mixed_form_factor = len({c for c in codes if c is not None}) > 1
    caps = [s["capacity_gb"] for s in sticks if s.get("capacity_gb")]
    asymmetric_capacity = len(sticks) > 1 and len(set(caps)) > 1
    configured = [s["clock_mhz"] for s in sticks if s.get("clock_mhz")]
    rated = [s["rated_mhz"] for s in sticks if s.get("rated_mhz")]
    downclocked = bool(rated and configured and max(rated) > min(configured))

    if adapter_likely:
        advisories.append(
            "SODIMM module(s) in " + ", ".join(sodimm_slots)
            + " are laptop-form memory running through a SODIMM-to-DIMM adapter on this desktop board. "
            "Adapters add signal path and commonly cap stable speed and can cause intermittent memory errors. "
            "If instability or hitching appears, reseat the adapter and keep the rated speed conservative in BIOS."
        )
    elif sodimm_present:
        advisories.append(
            "SODIMM module(s) in " + ", ".join(sodimm_slots)
            + " installed; confirm whether an adapter is in use, as adapters can cap speed and add errors."
        )
    if mixed_form_factor:
        advisories.append(
            "Mixed module form factors installed (" + ", ".join(form_names)
            + "); mixed modules are more prone to memory training and stability issues than a matched kit."
        )
    if asymmetric_capacity:
        advisories.append(
            "Asymmetric module capacities (" + ", ".join(f"{c:g} GB" for c in caps)
            + ") run the surplus capacity in flex or single-channel mode, which lowers memory bandwidth and can feel slower."
        )
    if downclocked:
        advisories.append(
            f"A module rated {max(rated)} MT/s is running at {min(configured)} MT/s to match the slowest module; "
            "the system is held to the lowest common speed."
        )
    return {
        "level": "watch" if advisories else "nominal",
        "sodimm_present": sodimm_present,
        "sodimm_slots": sodimm_slots,
        "sodimm_adapter_likely": adapter_likely,
        "mixed_form_factor": mixed_form_factor,
        "asymmetric_capacity": asymmetric_capacity,
        "downclocked_to_match": downclocked,
        "advisories": advisories,
        "basis": "Measured from Win32_PhysicalMemory FormFactor, Capacity, Speed, and ConfiguredClockSpeed",
    }


def get_ram_specs() -> dict[str, Any]:
    """Return installed memory modules without fabricating module identities."""
    memory: dict[str, Any] = {
        "total_gb": round(psutil.virtual_memory().total / 1024**3, 1),
        "type": "Unknown memory type",
        "channel_mode": "Not measured",
        "configured_mhz": None,
        "form_factors": [],
        "sticks": [],
        "memory_watch": {"level": "nominal", "advisories": [],
                         "basis": "No physical module inventory was returned"},
        "source": "Windows physical memory inventory" if sys.platform == "win32" else "psutil total capacity",
    }
    payload = _run_ps_json(
        "Get-CimInstance Win32_PhysicalMemory | Select-Object Manufacturer,PartNumber,Capacity,"
        "Speed,ConfiguredClockSpeed,DeviceLocator,SMBIOSMemoryType,FormFactor | ConvertTo-Json"
    )
    for index, row in enumerate(_rows(payload), 1):
        capacity = _number(row.get("Capacity"))
        configured = _integer(row.get("ConfiguredClockSpeed"))
        rated = _integer(row.get("Speed"))
        memory_type = {24: "DDR3", 26: "DDR4", 34: "DDR5", 35: "DDR5"}.get(
            _integer(row.get("SMBIOSMemoryType")), "Unknown memory type"
        )
        form_code = _integer(row.get("FormFactor"))
        memory["sticks"].append({
            "slot": str(row.get("DeviceLocator") or f"Module {index}").strip(),
            "part_number": str(row.get("PartNumber") or "").strip() or "Not reported",
            "manufacturer": str(row.get("Manufacturer") or "").strip() or "Not reported",
            "capacity_gb": round(capacity / 1024**3, 1) if capacity else None,
            "clock_mhz": configured,
            "rated_mhz": rated,
            "rated_profile": f"Reported device speed {rated} MT/s" if rated else "Not reported",
            "memory_type": memory_type,
            "form_factor_code": form_code,
            "form_factor": _FORM_FACTORS.get(form_code, "Not reported") if form_code is not None else "Not reported",
        })
    if memory["sticks"]:
        memory["type"] = memory["sticks"][0]["memory_type"]
        speeds = [row["clock_mhz"] for row in memory["sticks"] if row["clock_mhz"]]
        memory["configured_mhz"] = min(speeds) if speeds else None
        memory["form_factors"] = sorted({s["form_factor"] for s in memory["sticks"] if s.get("form_factor")})
        count = len(memory["sticks"])
        memory["channel_mode"] = f"{count} installed modules; channel mode is not exposed by this inventory"
        memory["memory_watch"] = _assess_memory_watch(memory["sticks"])
    return memory


def get_storage_specs() -> list[dict[str, Any]]:
    """Return physical storage inventory and any exposed reliability sensors."""
    partition_map: dict[int, list[str]] = {}
    for row in _rows(_run_ps_json(
        "Get-Partition | Where-Object { $_.DriveLetter } | Select-Object DiskNumber,DriveLetter,Size | ConvertTo-Json"
    )):
        disk = _integer(row.get("DiskNumber"))
        letter = str(row.get("DriveLetter") or "").strip()
        if disk is None or not letter:
            continue
        try:
            usage = psutil.disk_usage(f"{letter}:\\")
            label = f"{letter}: {usage.free / 1024**3:.0f} GiB free of {usage.total / 1024**3:.0f} GiB"
        except OSError:
            label = f"{letter}:"
        partition_map.setdefault(disk, []).append(label)

    reliability: dict[str, dict[str, Any]] = {}
    reliability_payload = _run_ps_json(
        "Get-PhysicalDisk | ForEach-Object { $disk=$_; $counter=$_ | "
        "Get-StorageReliabilityCounter -ErrorAction SilentlyContinue; [pscustomobject]@{"
        "DeviceId=[string]$disk.DeviceId;Temperature=$counter.Temperature;Wear=$counter.Wear;"
        "PowerOnHours=$counter.PowerOnHours} } | ConvertTo-Json",
        timeout=6.0,
    )
    for row in _rows(reliability_payload):
        reliability[str(row.get("DeviceId"))] = row

    drives: list[dict[str, Any]] = []
    payload = _run_ps_json(
        "Get-PhysicalDisk | Select-Object DeviceId,FriendlyName,MediaType,BusType,Size,"
        "OperationalStatus,HealthStatus | ConvertTo-Json"
    )
    for row in _rows(payload):
        device = str(row.get("DeviceId") or "")
        size = _number(row.get("Size"))
        sensor = reliability.get(device, {})
        health = str(row.get("HealthStatus") or "").strip() or "Not reported"
        drives.append({
            "device_id": _integer(device),
            "model": str(row.get("FriendlyName") or "Unknown storage device").strip(),
            "bus_interface": str(row.get("BusType") or "Not reported"),
            "media_type": str(row.get("MediaType") or "Not reported"),
            "size_gb": round(size / 1024**3, 1) if size else None,
            "rated_throughput": "Not measured by this inventory",
            "partitions": ", ".join(partition_map.get(_integer(device), [])) or "Unassigned or not reported",
            "health": health,
            "temperature_c": _integer(sensor.get("Temperature")),
            "temperature_source": "Windows storage reliability counter" if sensor.get("Temperature") is not None else "Sensor unavailable",
            "wear_percent": _number(sensor.get("Wear")),
            "power_on_hours": _integer(sensor.get("PowerOnHours")),
        })

    if not drives:
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            drives.append({
                "device_id": None,
                "model": f"Mounted volume {part.mountpoint}",
                "bus_interface": "Not reported",
                "media_type": "Not reported",
                "size_gb": round(usage.total / 1024**3, 1),
                "rated_throughput": "Not measured by this inventory",
                "partitions": part.mountpoint,
                "health": "Physical health not measured",
                "temperature_c": None,
                "temperature_source": "Sensor unavailable",
                "wear_percent": None,
                "power_on_hours": None,
            })
    return drives


def get_gpu_specs() -> dict[str, Any]:
    """Return NVIDIA sensor data or basic operating system adapter identity."""
    gpu: dict[str, Any] = {
        "model": "GPU identity unavailable",
        "vram_mb": None,
        "vram_gb": None,
        "vram_type": "Not reported",
        "driver_version": None,
        "temperature_c": None,
        "power_watts": None,
        "power_limit_watts": None,
        "core_clock_mhz": None,
        "mem_clock_mhz": None,
        "utilization_pct": None,
        "status": "Not measured",
        "source": "No supported GPU sensor returned a measurement",
    }
    try:
        output = subprocess.check_output([
            nvidia_executable(),
            "--query-gpu=name,driver_version,memory.total,temperature.gpu,power.draw,power.limit,"
            "power.min_limit,power.max_limit,power.default_limit,clocks.current.graphics,"
            "clocks.current.memory,utilization.gpu",
            "--format=csv,noheader,nounits",
        ], text=True, timeout=3, env=driver_environment(), stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0).strip()
        parts = [part.strip() for part in output.splitlines()[0].split(",")]
        if len(parts) >= 12:
            gpu.update({
                "model": parts[0] or gpu["model"],
                "driver_version": parts[1] or None,
                "vram_mb": _integer(parts[2]),
                "temperature_c": _integer(parts[3]),
                "power_watts": _number(parts[4]),
                "power_limit_watts": _number(parts[5]),
                "power_min_limit_watts": _number(parts[6]),
                "power_max_limit_watts": _number(parts[7]),
                "power_default_limit_watts": _number(parts[8]),
                "core_clock_mhz": _integer(parts[9]),
                "mem_clock_mhz": _integer(parts[10]),
                "utilization_pct": _integer(parts[11]),
                "status": "Measured",
                "source": "NVIDIA NVML through nvidia-smi",
            })
            gpu["vram_gb"] = round(gpu["vram_mb"] / 1024, 1) if gpu["vram_mb"] else None
            return gpu
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as exc:
        log.debug("NVIDIA sensor query unavailable: %s", exc)

    adapters = _rows(_run_ps_json(
        "Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion,PNPDeviceID | ConvertTo-Json"
    ))
    physical = [row for row in adapters if not any(token in str(row.get("Name", "")).lower()
                for token in ("virtual", "remote", "basic display", "basic render"))]
    selected = next((row for row in physical if "nvidia" in str(row.get("Name", "")).lower()),
                    physical[0] if physical else adapters[0] if adapters else None)
    if selected:
        gpu.update({
            "model": str(selected.get("Name") or gpu["model"]),
            "driver_version": str(selected.get("DriverVersion") or "") or None,
            "status": "Identity only; live NVIDIA sensors unavailable",
            "source": "Windows video controller inventory; AdapterRAM is intentionally not used as VRAM capacity",
        })
    return gpu


def get_all_temperatures() -> list[dict[str, Any]]:
    """Keep unavailable CPU and GPU sensors visible without inventing temperatures."""
    temperatures: list[dict[str, Any]] = []
    gpu = get_gpu_specs()
    gpu_temp = gpu.get('temperature_c')
    temperatures.append({
        'component': f"GPU {gpu['model']}", 'temperature_c': gpu_temp,
        'source': gpu['source'], 'safe_threshold_c': 83,
        'status': 'Unavailable' if gpu_temp is None else 'Warm' if gpu_temp >= 75 else 'Measured',
    })
    temperature, source = _get_cpu_temperature()
    temperatures.append({
        'component': 'CPU package', 'temperature_c': temperature, 'source': source,
        'safe_threshold_c': 85,
        'status': 'Unavailable' if temperature is None else 'High' if temperature >= 85 else 'Warm' if temperature >= 70 else 'Measured',
    })
    for drive in get_storage_specs():
        if drive.get("temperature_c") is not None:
            temperatures.append({
                "component": f"Storage {drive['model']}",
                "temperature_c": drive["temperature_c"],
                "source": drive["temperature_source"],
                "safe_threshold_c": 70,
                "status": "Warm" if drive["temperature_c"] >= 60 else "Measured",
            })
    return temperatures


def get_full_hardware_report(cached: bool = True) -> dict[str, Any]:
    """Return a measured hardware report with explicit collection coverage."""
    global _STATIC_SPECS_CACHE
    with _CACHE_LOCK:
        cpu = get_cpu_specs()
        gpu = get_gpu_specs()
        temperatures = get_all_temperatures()
        if cached and _STATIC_SPECS_CACHE is not None:
            report = dict(_STATIC_SPECS_CACHE)
            report.update(cpu=cpu, gpu=gpu, temperatures=temperatures, timestamp=time.time())
        else:
            board: dict[str, Any] = {"manufacturer": None, "model": None, "bios_mode": "Not measured"}
            payload = _run_ps_json(
                "Get-CimInstance Win32_BaseBoard | Select-Object Manufacturer,Product,Version | ConvertTo-Json"
            )
            if isinstance(payload, dict):
                board["manufacturer"] = str(payload.get("Manufacturer") or "") or None
                board["model"] = str(payload.get("Product") or "") or None
            report = {
                "timestamp": time.time(),
                "motherboard": board,
                "ram": get_ram_specs(),
                "storage": get_storage_specs(),
                "cpu": cpu,
                "gpu": gpu,
                "temperatures": temperatures,
            }
            _STATIC_SPECS_CACHE = dict(report)
        report["coverage"] = {
            "temperature_sensors": sum(row.get("temperature_c") is not None for row in temperatures),
            "gpu_live_sensors": gpu.get("status") == "Measured",
            "storage_temperature_sensors": sum(row.get("temperature_c") is not None for row in report.get("storage", [])),
            "missing_values": "Unavailable values are null in JSON and N/A in the interface",
        }
        return report


def format_value(value, suffix='', pattern='{}'):
    return 'unavailable' if _number(value) is None else pattern.format(value) + suffix


def format_temp(value):
    return format_value(value, '\u00b0C', '{:.0f}')
