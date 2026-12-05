"""Gaming System Diagnostics & Anti-Cheat Compatibility Engine.

Diagnoses and resolves:
1. Anti-Cheat UEFI & Secure Boot Requirements (VAN9003 / Vanguard / TPM 2.0 / HVCI Core Isolation).
2. Heavy Map Asset Streaming & Long Loading Stalls in hardcore extraction and survival shooters.
"""

import logging
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

import psutil

from . import low_level

log = logging.getLogger(__name__)


class SystemDiagnostics:
    """Diagnostic suite for anti-cheat environments, UEFI firmware, and asset loading pipelines."""

    def __init__(self):
        self.motherboard_info = self._get_motherboard_info()

    def check_anti_cheat_and_uefi(self) -> Dict[str, Any]:
        """Diagnose system readiness for competitive kernel-level anti-cheat engines (e.g. VAN9003)."""
        from .security_posture import collect
        report = collect()
        report.update(motherboard=self.motherboard_info, partition_scheme="Not inspected",
                      issues=[dict(component=row["name"], severity=row["status"],
                                   description="Review the game vendor requirements and the observed Windows state.")
                              for row in report["checks"] if row["status"] != "OBSERVED"],
                      van9003_detected=None)
        return report

    def _get_motherboard_info(self) -> str:
        """Query motherboard model for manufacturer-specific BIOS key guidance."""
        try:
            cmd = ["powershell.exe", "-NoProfile", "-Command", "(Get-CimInstance Win32_BaseBoard).Manufacturer + ' ' + (Get-CimInstance Win32_BaseBoard).Product"]
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            return subprocess.check_output(cmd, text=True, creationflags=flags, timeout=4).strip()
        except Exception:
            return "Motherboard identity unavailable"

    def _get_dell_secure_boot_guide(self) -> List[str]:
        """Specific step-by-step firmware guide for Dell Inspiron 3910 / Dell OEM motherboards."""
        return [
            "1. Save your open work. Click 'Reboot Directly to UEFI Firmware Setup' (or restart computer and press F2 repeatedly at the Dell logo).",
            "2. In Dell BIOS Setup, select 'Boot Configuration' (or 'Secure Boot') in the left pane.",
            "3. Locate 'Secure Boot Enable' -> Switch toggle from [OFF] to [ON].",
            "4. Verify 'Secure Boot Mode' is set to [Deployed Mode] (Default).",
            "5. Under 'Security' -> ensure 'Intel PTT' (Platform Trust Technology / TPM 2.0) is [ON / Enabled].",
            "6. Click 'Apply Changes' at the bottom right, then click 'Exit'. Windows will restart in native Secure Boot mode with anti-cheat operational.",
        ]

    def reboot_to_uefi_firmware(self, delay_seconds: int = 3) -> Tuple[bool, str]:
        """Trigger an immediate reboot directly into the UEFI BIOS settings screen."""
        if sys.platform != "win32":
            return False, "UEFI firmware reboot is only supported on Windows."

        # 1. First attempt standard direct shutdown /r /fw /t {delay_seconds}
        try:
            cmd = ["shutdown.exe", "/r", "/fw", "/t", str(delay_seconds)]
            flags = subprocess.CREATE_NO_WINDOW
            subprocess.run(cmd, check=True, creationflags=flags)
            return True, f"Rebooting system directly into UEFI Firmware Setup in {delay_seconds} seconds..."
        except (subprocess.CalledProcessError, PermissionError):
            pass

        # 2. Elevated UAC execution via PowerShell Start-Process -Verb RunAs
        try:
            ps_cmd = f"Start-Process shutdown.exe -ArgumentList '/r /fw /t {delay_seconds}' -Verb RunAs"
            flags = subprocess.CREATE_NO_WINDOW
            subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps_cmd], check=True, creationflags=flags)
            return True, f"Elevated reboot initiated: transitioning directly into UEFI Firmware Setup in {delay_seconds} seconds..."
        except Exception:
            pass

        # 3. Fallback to Windows Recovery Environment / Advanced Boot UI (/r /o)
        try:
            ps_cmd_fallback = f"Start-Process shutdown.exe -ArgumentList '/r /o /t {delay_seconds}' -Verb RunAs"
            flags = subprocess.CREATE_NO_WINDOW
            subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps_cmd_fallback], check=True, creationflags=flags)
            return True, f"Restarting to Advanced Startup Menu in {delay_seconds} seconds (Select Troubleshoot -> Advanced Options -> UEFI Firmware Settings)..."
        except Exception as exc:
            return False, f"Could not reboot to firmware: {exc}. Please restart and press F2 repeatedly at the Dell logo."

    def diagnose_map_loading_bottlenecks(self, target_game_pid=None):
        """Report available evidence without inferring disk speed or CPU topology."""
        vm = psutil.virtual_memory()
        observations = []
        if vm.available < 1024**3:
            observations.append({
                "factor": "Low available RAM", "severity": "WARNING",
                "impact": "Less than 1 GiB is available. This alone does not establish the cause of a stall.",
                "remedy": "Check incident memory and paging evidence; save and close unneeded work if appropriate.",
            })
        return {
            "available_physical_ram_gb": round(vm.available / 1024**3, 2),
            "total_physical_ram_gb": round(vm.total / 1024**3, 1),
            "ram_ready_for_heavy_maps": None,
            "drives": [], "bottlenecks": observations, "optimal_p_cores": None,
            "assessment": "A memory snapshot cannot predict loading performance. Use a timestamped Lite incident and compare the same scene.",
        }

    def accelerate_loading_pipeline(self, target_pid=None):
        """Compatibility entry point: inspect only; no forced paging or guessed affinity."""
        audit = self.diagnose_map_loading_bottlenecks(target_pid)
        return {
            "status": "inspection_only", "freed_mb": 0, "flushed_processes": 0,
            "available_ram_gb": audit["available_physical_ram_gb"],
            "optimized_pid": None, "affinity_assigned": None,
            "summary": audit["assessment"],
        }
