"""Bounded local security observations, without changing Windows security."""
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from . import hardware


def _registry_flag(path, name):
    if sys.platform != "win32":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ) as key:
            value = winreg.QueryValueEx(key, name)[0]
        return bool(value) if value in (0, 1) else None
    except OSError:
        return None


def collect():
    """Unknown and permission denied observations never become readiness passes."""
    secure_boot = _registry_flag(r"SYSTEM\CurrentControlSet\Control\SecureBoot\State", "UEFISecureBootEnabled")
    payload = hardware._run_ps_json(
        "$ErrorActionPreference='Stop'; $t=Get-Tpm; "
        "$s=Get-CimInstance -Namespace root/cimv2/security/microsofttpm -ClassName Win32_Tpm; "
        "[pscustomobject]@{Present=$t.TpmPresent;Ready=$t.TpmReady;SpecVersion=$s.SpecVersion} | ConvertTo-Json", timeout=4)
    tpm = None
    if isinstance(payload, dict) and isinstance(payload.get("Ready"), bool):
        version = str(payload.get("SpecVersion") or "")
        if version:
            tpm = payload.get("Present") is True and payload["Ready"] and bool(re.search(r"\b2\.0\b", version))
    device_guard = hardware._run_ps_json(
        "Get-CimInstance -Namespace root/Microsoft/Windows/DeviceGuard -ClassName Win32_DeviceGuard "
        "-ErrorAction Stop | Select-Object SecurityServicesRunning | ConvertTo-Json", timeout=4)
    hvci = None
    if isinstance(device_guard, dict) and device_guard.get("SecurityServicesRunning") is not None:
        services = device_guard["SecurityServicesRunning"]
        services = services if isinstance(services, list) else [services]
        hvci = 2 in services
    boot_flags = {"test_signing": None, "kernel_debugging": None}
    if sys.platform == "win32":
        try:
            result = subprocess.run([os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "bcdedit.exe"),
                "/enum", "{current}"], capture_output=True, text=True, timeout=3, creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode == 0:
                for field, key in (("testsigning", "test_signing"), ("debug", "kernel_debugging")):
                    match = re.search(r"(?im)^\s*" + field + r"\s+(Yes|No)\s*$", result.stdout)
                    if match:
                        boot_flags[key] = match.group(1).lower() == "yes"
        except (OSError, subprocess.SubprocessError):
            pass
    checks = [
        {"name": "Secure Boot", "value": secure_boot, "desired": True, "source": "Windows Secure Boot state"},
        {"name": "TPM 2.0 ready", "value": tpm, "desired": True, "source": "Windows TPM readiness and specification"},
        {"name": "Memory Integrity running", "value": hvci, "desired": True, "source": "Device Guard running services"},
        {"name": "Test signing", "value": boot_flags["test_signing"], "desired": False, "source": "Readable current boot entry"},
        {"name": "Kernel debugging", "value": boot_flags["kernel_debugging"], "desired": False, "source": "Readable current boot entry"},
    ]
    for row in checks:
        row["status"] = "UNAVAILABLE" if row["value"] is None else "OBSERVED" if row["value"] == row["desired"] else "REVIEW"
    return {"checked_at": datetime.now(timezone.utc).isoformat(), "checks": checks,
            "uefi_secure_boot": secure_boot, "tpm_2_0_ready": tpm, "hvci_memory_integrity": hvci,
            **boot_flags, "status": "REVIEW" if any(row["status"] == "REVIEW" for row in checks)
            else "INCOMPLETE" if any(row["status"] == "UNAVAILABLE" for row in checks) else "OBSERVED",
            "limits": "These observations are not anti cheat certification. Unavailable fields require supported Windows or vendor diagnostics. No boot, firmware, service, firewall, or security setting was changed."}
