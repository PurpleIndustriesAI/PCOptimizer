"""Estimated platform power and bounded NVIDIA power limit controls.

GPU values are measurements only when the driver returns them. CPU and platform
values are explicit estimates, never PSU or wall power measurements.
"""

import logging
import math
import subprocess
import sys
from typing import Any, Dict, Optional, Tuple

from .driver_tools import driver_environment, nvidia_executable

import psutil

from . import store

log = logging.getLogger(__name__)

BASE_PLATFORM_WATTS = 35.0
CPU_TDP_BASE = 65.0
CPU_TDP_MAX_TURBO = 117.0
GPU_TGP_STOCK = 200.0
GPU_MIN_LIMIT = 100.0
GPU_MAX_LIMIT = 200.0
# Proven limit, not a budget estimate: on 2026-10-22 the 300W supply lost power with the
# GPU already held at 100W. Nothing here may go above it unless the owner raises
# "gpu_safety_ceiling_watts" in settings themselves.
GPU_SAFETY_CEILING_WATTS = 100.0


def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


class PowerManager:
    """Report measured GPU data, estimated other power, and reversible controls."""

    def __init__(self):
        self.settings = store.load_settings()
        self.psu_wattage = int(self.settings.get("psu_wattage", 300))
        self.prevent_overclocking = bool(self.settings.get("prevent_overclocking", True))
        self.max_system_cap_watts = float(self.settings.get("max_system_cap_watts", 275.0))
        self.gpu_safety_ceiling_watts = float(
            self.settings.get("gpu_safety_ceiling_watts", GPU_SAFETY_CEILING_WATTS))
        self._last_gpu_limit: Optional[float] = None

    def calculate_power_budget(self, psu_watts: int) -> Dict[str, Any]:
        """Calculate a theoretical configuration budget, not measured draw."""
        safe_ceiling = min(275.0, round(psu_watts * 0.90, 1))
        cpu_safe_target = CPU_TDP_BASE
        raw_gpu_target = safe_ceiling - BASE_PLATFORM_WATTS - cpu_safe_target
        gpu_target = max(GPU_MIN_LIMIT, min(GPU_MAX_LIMIT, round(raw_gpu_target, 0)))
        gpu_target = min(gpu_target, self.gpu_safety_ceiling_watts)
        projected_peak = round(BASE_PLATFORM_WATTS + cpu_safe_target + gpu_target, 1)
        unmanaged_stock_peak = round(BASE_PLATFORM_WATTS + CPU_TDP_MAX_TURBO + GPU_TGP_STOCK, 1)
        return {
            "psu_wattage": psu_watts,
            "safe_system_ceiling": safe_ceiling,
            "platform_overhead_watts": BASE_PLATFORM_WATTS,
            "cpu_recommended_watts": cpu_safe_target,
            "gpu_recommended_limit": gpu_target,
            "projected_managed_peak": projected_peak,
            "unmanaged_stock_peak": unmanaged_stock_peak,
            "is_stock_dangerous": unmanaged_stock_peak > psu_watts,
            "basis": "Theoretical model only. Validate GPU driver limits and use wall measurement for PSU safety.",
            "hardware_specs": {
                "cpu": "Configured model: Intel Core i5-12400, 65 W base and 117 W turbo",
                "gpu": "Configured model: NVIDIA GeForce RTX 4070, 200 W nominal graphics power",
                "platform": "Fixed 35 W estimate, not a sensor measurement",
            },
        }

    def get_power_telemetry(self, cpu_percent=None) -> Dict[str, Any]:
        """Return measured GPU fields and explicit estimates with missing values intact."""
        gpu_watts, gpu_limit, gpu_temp, gpu_util = self._query_gpu_power()
        cpu_util = psutil.cpu_percent(interval=None) if cpu_percent is None else cpu_percent
        cpu_watts = self._estimate_cpu_power(cpu_util)
        measured_gpu = gpu_watts is not None
        total_system_watts = round(gpu_watts + cpu_watts + BASE_PLATFORM_WATTS, 1) if measured_gpu else None
        safe_ceiling = min(self.max_system_cap_watts, self.psu_wattage * 0.90)
        load_pct = round(total_system_watts / self.psu_wattage * 100, 1) if total_system_watts is not None and self.psu_wattage else None
        if total_system_watts is None:
            status = "INCOMPLETE_GPU_SENSOR"
        elif total_system_watts > self.max_system_cap_watts:
            status = "CRITICAL_OVER_BUDGET"
        elif total_system_watts > self.max_system_cap_watts * 0.85:
            status = "WARNING_HIGH_DRAW"
        else:
            status = "ESTIMATED_WITHIN_BUDGET"
        return {
            "total_system_watts": total_system_watts,
            "total_power_complete": measured_gpu,
            "power_basis": "Estimated CPU and platform plus measured GPU; not wall power" if measured_gpu else "GPU unavailable; complete system estimate unavailable",
            "psu_wattage": self.psu_wattage,
            "max_system_cap_watts": safe_ceiling,
            "load_percent": load_pct,
            "status": status,
            "gpu": {
                "power_draw_watts": gpu_watts,
                "current_limit_watts": gpu_limit,
                "temperature_c": gpu_temp,
                "utilization_pct": gpu_util,
            },
            "cpu": {
                "estimated_power_watts": cpu_watts,
                "base_tdp": CPU_TDP_BASE,
                "utilization_pct": cpu_util,
            },
            "platform_overhead_watts": BASE_PLATFORM_WATTS,
            "prevent_overclocking": self.prevent_overclocking,
        }

    def _query_gpu_power(self) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
        """Query NVIDIA without retaining fabricated values after a sensor failure."""
        try:
            result = subprocess.run([
                nvidia_executable(), "--query-gpu=power.draw,power.limit,temperature.gpu,utilization.gpu",
                "--format=csv,noheader,nounits",
            ], capture_output=True, text=True, env=driver_environment(), timeout=3, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
            if result.returncode != 0:
                return None, None, None, None
            parts = [part.strip() for part in result.stdout.splitlines()[0].split(",")]
            if len(parts) < 4:
                return None, None, None, None
            draw, limit, temp, util = (_number(part) for part in parts[:4])
            self._last_gpu_limit = limit
            return draw, limit, temp, util
        except (OSError, IndexError, subprocess.SubprocessError):
            return None, None, None, None

    def _estimate_cpu_power(self, cpu_percent=None) -> float:
        """Estimate CPU package power from load and frequency, never label it measured."""
        try:
            util = (psutil.cpu_percent(interval=None) if cpu_percent is None else cpu_percent) / 100.0
            freq = psutil.cpu_freq()
            freq_ratio = freq.current / freq.max if freq and freq.max else 1.0
            idle_w = 12.0
            active_w = (CPU_TDP_BASE - idle_w) * util * freq_ratio ** 1.5
            if util > 0.8:
                active_w += 20.0 * (util - 0.8)
            return round(min(CPU_TDP_MAX_TURBO, idle_w + active_w), 1)
        except Exception:
            return 12.0

    def set_psu_wattage(self, watts: int) -> Dict[str, Any]:
        """Update configured PSU capacity and its theoretical budget."""
        self.psu_wattage = max(200, min(1600, watts))
        self.settings["psu_wattage"] = self.psu_wattage
        budget = self.calculate_power_budget(self.psu_wattage)
        self.max_system_cap_watts = budget["safe_system_ceiling"]
        self.settings["max_system_cap_watts"] = self.max_system_cap_watts
        store.save_settings(self.settings)
        return budget

    def apply_safe_caps(self, target_gpu_watts: Optional[int] = None) -> Tuple[bool, str]:
        """Apply a driver validated limit without spawning hidden elevation."""
        _, current_limit, _, _ = self._query_gpu_power()
        bounds = self._query_gpu_limits()
        minimum, maximum = bounds
        if current_limit is None or minimum is None or maximum is None:
            return False, "GPU power controls are unavailable. No power setting was changed."
        if target_gpu_watts is None:
            target_gpu_watts = int(self.calculate_power_budget(self.psu_wattage)["gpu_recommended_limit"])
        if target_gpu_watts > self.gpu_safety_ceiling_watts:
            return False, (
                f"Refused {target_gpu_watts} W: this PC's GPU safety ceiling is "
                f"{int(self.gpu_safety_ceiling_watts)} W (the 300 W supply tripped at 100 W). "
                "Change gpu_safety_ceiling_watts in settings only if the power supply changes.")
        requested = max(int(math.ceil(minimum)), min(int(math.floor(maximum)), int(target_gpu_watts)))
        if abs(current_limit - requested) < 2.0:
            return True, f"GPU power limit is already {current_limit:.0f} W. No change was needed."
        try:
            result = subprocess.run([
                nvidia_executable(), "-i", "0", "-pl", str(requested),
            ], capture_output=True, text=True, env=driver_environment(), timeout=5, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
            detail = (result.stdout if result.returncode == 0 else result.stderr).strip()[:500]
            if result.returncode == 0:
                _, observed, _, _ = self._query_gpu_power()
                if observed is None or abs(observed - requested) >= .5:
                    log.error("GPU power request not verified: requested=%s observed=%s", requested, observed)
                    return False, f"GPU command returned success but readback did not confirm {requested} W. Observed: {observed}."
                self._last_gpu_limit = observed
                log.info("Applied validated GPU power limit: %d W", requested)
                return True, f"Applied GPU power limit {requested} W. {detail}"
            return False, f"GPU power limit was not changed. Administrator permission may be required. {detail}"
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"GPU power limit was not changed: {exc}"

    def _query_gpu_limits(self) -> Tuple[Optional[float], Optional[float]]:
        """Read driver bounds rather than assuming model specific limits."""
        try:
            result = subprocess.run([
                nvidia_executable(), "--query-gpu=power.min_limit,power.max_limit", "--format=csv,noheader,nounits",
            ], capture_output=True, text=True, env=driver_environment(), timeout=3, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
            if result.returncode != 0:
                return None, None
            parts = [part.strip() for part in result.stdout.splitlines()[0].split(",")]
            return (_number(parts[0]), _number(parts[1])) if len(parts) >= 2 else (None, None)
        except (OSError, IndexError, subprocess.SubprocessError):
            return None, None
