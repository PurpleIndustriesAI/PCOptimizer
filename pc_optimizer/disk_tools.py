"""Local disk health and explicitly confirmed disk maintenance tools.

Health and online scans are read-only. No command accepts a shell command or an
unchecked executable path. Physical disk repair and data recovery are not claimed:
filesystem repair and Windows File Recovery require separate user confirmation.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional


OFFICIAL_CRYSTALDISKINFO = "https://crystalmark.info/en/software/crystaldiskinfo/"
OFFICIAL_CRYSTALDISKMARK = "https://crystalmark.info/en/software/crystaldiskmark/"
OFFICIAL_RECOVERY = "https://support.microsoft.com/windows/windows-file-recovery"
DRIVE_PATTERN = re.compile(r"^[A-Z]:$")
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _powershell_json(script: str, timeout: int = 20) -> Any:
    command = [
        "powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
        "-Command", "$ErrorActionPreference='Stop';" + script,
    ]
    result = subprocess.run(command, capture_output=True, text=True, errors="replace",
                            timeout=timeout, check=False, creationflags=CREATE_NO_WINDOW)
    if result.returncode:
        raise OSError((result.stderr or result.stdout or "PowerShell query failed").strip()[:1000])
    text = result.stdout.strip()
    return json.loads(text) if text else []


def _rows(value: Any) -> List[Dict[str, Any]]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def storage_health() -> Dict[str, Any]:
    """Read Windows Storage health without changing storage or power settings."""
    physical = _rows(_powershell_json(
        "Get-PhysicalDisk | Select-Object FriendlyName,SerialNumber,MediaType,BusType,"
        "HealthStatus,OperationalStatus,Size | ConvertTo-Json -Compress"))
    volumes = _rows(_powershell_json(
        "Get-Volume | Where-Object DriveLetter | Sort-Object DriveLetter | "
        "Select-Object DriveLetter,FileSystemLabel,FileSystem,HealthStatus,OperationalStatus,"
        "Size,SizeRemaining | ConvertTo-Json -Compress"))
    for row in physical:
        if row.get("SerialNumber"):
            row["SerialNumber"] = str(row["SerialNumber"]).strip()
    return {
        "status": "ok",
        "source": "Windows Storage (read-only)",
        "physical_disks": physical,
        "volumes": volumes,
        "crystal_tools": find_crystal_tools(),
        "limits": "SMART support varies by USB, RAID, and controller. Health is not proof against sudden failure; keep backups.",
    }


def _candidate_paths(executable: str) -> List[Path]:
    roots = {
        os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
        os.environ.get("LOCALAPPDATA"),
    }
    paths = []
    for root in filter(None, roots):
        base = Path(root)
        if executable == "DiskInfo64.exe":
            paths.extend([base / "CrystalDiskInfo" / executable,
                          base / "Programs" / "CrystalDiskInfo" / executable,
                          base / "PCOptimizer" / "Tools" / "CrystalDiskInfo" / executable])
        else:
            paths.extend([base / "CrystalDiskMark8" / executable,
                          base / "Programs" / "CrystalDiskMark8" / executable,
                          base / "PCOptimizer" / "Tools" / "CrystalDiskMark" / executable])
    found = shutil.which(executable)
    if found:
        paths.append(Path(found))
    return paths


def _valid_crystal_signature(path: Path) -> bool:
    env = os.environ.copy()
    env["PCOPT_CRYSTAL_EXE"] = str(path)
    script = ("$s=Get-AuthenticodeSignature -LiteralPath $env:PCOPT_CRYSTAL_EXE;"
              "[pscustomobject]@{Status=[int]$s.Status;Signer=$s.SignerCertificate.Subject} | ConvertTo-Json -Compress")
    try:
        result = subprocess.run(["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, text=True, errors="replace", timeout=10,
                                check=False, env=env, creationflags=CREATE_NO_WINDOW)
        data = json.loads(result.stdout)
        return result.returncode == 0 and data.get("Status") == 0 and "CrystalMark Inc." in (data.get("Signer") or "")
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return False


def _trusted_crystal_path(executable: str) -> Optional[str]:
    for candidate in _candidate_paths(executable):
        try:
            if (candidate.is_file() and not candidate.is_symlink()
                    and candidate.name.lower() == executable.lower() and _valid_crystal_signature(candidate)):
                return str(candidate.resolve())
        except OSError:
            continue
    return None


def find_crystal_tools() -> Dict[str, Optional[str]]:
    return {
        "crystaldiskinfo": _trusted_crystal_path("DiskInfo64.exe"),
        "crystaldiskmark": _trusted_crystal_path("DiskMark64.exe"),
    }


def _crystal_action(tool, report_dir=None):
    from .disk_elevation import run_action, quote
    path = find_crystal_tools()[tool]
    if not path:
        return {"status": "not_installed", "detail": "Install the official Crystal tool, then refresh disk health."}
    args = "-ArgumentList '/CopyExit' " if report_dir else ""
    work = Path(report_dir) if report_dir else Path(path).parent
    work.mkdir(parents=True, exist_ok=True)
    body = (f"$exe={quote(path)}; $sig=Get-AuthenticodeSignature -LiteralPath $exe\n"
            "if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notlike '*CrystalMark Inc.*') { throw 'Vendor signature check failed' }\n"
            f"$p=Start-Process -FilePath $exe {args}-WorkingDirectory {quote(work)} -PassThru "
            + ("-Wait -WindowStyle Hidden\n" if report_dir else "\n")
            + "$outcome=@{status='launched';detail='Official Crystal application launched. This does not prove disk health.'}\n")
    return run_action(body, 'Open the verified Crystal disk tool for ' + ('a SMART report' if report_dir else tool))


def launch_crystal(tool: str, *, benchmark_confirmed: bool = False):
    if tool not in {'crystaldiskinfo', 'crystaldiskmark'}:
        raise ValueError('Unknown Crystal tool')
    if tool == 'crystaldiskmark':
        from .disk_maintenance import game_is_active
        if not benchmark_confirmed or game_is_active() is not False:
            return {'status': 'blocked', 'detail': 'Confirm the benchmark and close the game first. Unknown game activity blocks disk writes.'}
    return _crystal_action(tool)


def crystaldiskinfo_snapshot(report_dir: Path):
    import uuid
    folder = Path(report_dir) / uuid.uuid4().hex
    result = _crystal_action('crystaldiskinfo', folder)
    report = folder / 'DiskInfo.txt'
    if result['status'] != 'launched':
        return result
    if not report.is_file() or report.stat().st_size > 2 * 1024 * 1024:
        return dict(result, status='unconfirmed', detail='A bounded SMART report was not produced.')
    return dict(result, status='ok', path=str(report), text=report.read_text(encoding='utf-8-sig', errors='replace'))


def _validate_drive(drive: str) -> str:
    value = (drive or "").upper().strip()
    if not DRIVE_PATTERN.fullmatch(value):
        raise ValueError("Select a fixed drive letter such as C:")
    return value


def online_scan(drive: str) -> Dict[str, Any]:
    """Run a read-only scan; /scan is NTFS-only, plain chkdsk handles exFAT."""
    drive = _validate_drive(drive)
    volume = _powershell_json(
        f"Get-Volume -DriveLetter {drive[0]} | Select-Object FileSystem | ConvertTo-Json -Compress")
    filesystem = str((volume or {}).get("FileSystem") or "").upper()
    arguments = [drive]
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "chkdsk.exe"
    try:
        result = subprocess.run([str(exe), *arguments], capture_output=True, text=True,
                                errors="replace", timeout=180, check=False, creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return {'status': 'unconfirmed', 'drive': drive, 'detail': 'Scan timed out; inspect Windows health before retrying.'}
    except PermissionError:
        return {"status": "access_denied", "drive": drive, "filesystem": filesystem or "Unknown",
                "detail": "Windows denied launching CHKDSK. This alone does not establish why. Inspect the labeled request result; no repair switches were used."}
    return {"status": "completed" if result.returncode == 0 else "attention",
            "drive": drive, "filesystem": filesystem or "Unknown", "exit_code": result.returncode,
            "output": (result.stdout + "\n" + result.stderr).strip()[-12000:],
            "mode": "read-only online scan; no repair switches"}


def start_elevated_online_scan(drive: str, report_dir: Path, *, confirmed: bool):
    from .disk_elevation import run_action, chkdsk_body
    drive = _validate_drive(drive)
    if not confirmed:
        return {'status': 'confirmation_required'}
    return run_action(chkdsk_body(drive), 'Inspect filesystem ' + drive + ' without repair switches', directory=report_dir)


def wait_for_elevated_scan(report_path: Path, timeout: float = 600.0):
    # The request waits for its own result. Never consume an older scan result.
    report = Path(report_path)
    result = report.parent / 'result.json'
    try:
        outcome = json.loads(result.read_text(encoding='utf-8-sig'))
        with report.open('rb') as stream:
            stream.seek(0, 2); stream.seek(max(0, stream.tell() - 24000))
            outcome['output'] = stream.read(24000).decode('utf-8-sig', errors='replace')
        return outcome
    except (OSError, ValueError):
        return {'status': 'unconfirmed', 'detail': 'No matching scan result is available.'}


def start_filesystem_repair(drive: str, *, confirmed: bool, backup_verified=False):
    from . import disk_maintenance
    from .disk_elevation import run_action, chkdsk_body
    drive = _validate_drive(drive)
    if not confirmed:
        return {'status': 'confirmation_required'}
    snapshot = disk_maintenance.read_snapshot()
    plan = disk_maintenance.repair_plan(snapshot, drive, backup_verified=backup_verified,
                                        game_active=disk_maintenance.game_is_active())
    if plan['blockers']:
        return plan
    return run_action(chkdsk_body(drive, repair=True, volume_id=plan['volume_id']),
                      'Repair filesystem ' + drive + ' only if Windows can lock it without a forced dismount')


def launch_windows_file_recovery(*, confirmed: bool):
    # Opening documentation needs no administrator and cannot begin a recovery job.
    if not confirmed:
        return {'status': 'confirmation_required'}
    import webbrowser
    webbrowser.open(OFFICIAL_RECOVERY)
    return {'status': 'guide_opened', 'detail': 'Microsoft recovery instructions opened. No recovery job or UAC request was started.'}
