"""Audited disk requests through the existing AuthSentinel reporting helper."""
import json
import os
from pathlib import Path
import subprocess
import time
import uuid

from . import store
HELPER = Path.home() / '.local/bin/Invoke-LabeledElevation.ps1'


class _LockedFile:
    """Keep the exact elevated script readable but not writable or replaceable."""
    def __init__(self, path):
        import ctypes
        from ctypes import wintypes
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.CreateFileW.restype = wintypes.HANDLE
        self.kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        self.handle = self.kernel.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x80, None)
        if self.handle in (None, wintypes.HANDLE(-1).value):
            self.handle = None
            raise OSError(ctypes.get_last_error(), 'Could not lock the elevation script')

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def run_action(body, reason, *, directory=None, session='PC Optimizer Disk Safety', app='PC Optimizer', runner=None):
    wrapper = HELPER
    if not wrapper.is_file():
        return {'status': 'blocked', 'detail': 'AuthSentinel reporting helper is missing. Elevation was not attempted.'}
    root = Path(directory) if directory else store.DATA_DIR / 'disk-requests'
    work = root / uuid.uuid4().hex
    work.mkdir(parents=True, exist_ok=False)
    script, log, result = work / 'request.ps1', work / 'request.log', work / 'result.json'
    body = ('param([string]$RequestedBy)\n'
            f'$RequestedBy | Out-File -LiteralPath {quote(log)} -Encoding utf8\n'
            "$ErrorActionPreference='Stop'\n"
            "$admin=([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)\n"
            "try { if (-not $admin) { throw 'Worker did not receive an administrator token' }\n" + body + '\n'
            "} catch { $outcome=@{status='failed';detail=$_.Exception.Message;error_id=$_.FullyQualifiedErrorId} }\n"
            "if (-not $outcome) { $outcome=@{status='unconfirmed';detail='No result was recorded'} }\n"
            '$outcome.requested_by=$RequestedBy\n'
            '$outcome.administrator_token=$admin\n'
            '$outcome.finished_at=[DateTime]::UtcNow.ToString("o")\n'
            f'$outcome | ConvertTo-Json -Depth 6 | Out-File -LiteralPath {quote(result)} -Encoding utf8\n'
            f'$outcome.status | Out-File -LiteralPath {quote(log)} -Append -Encoding utf8\n')
    script.write_text(body, encoding='utf-8-sig')
    pending = {'status': 'awaiting_result', 'reason': reason, 'session': session,
               'request_dir': str(work), 'started_at': time.time()}
    store._atomic_write(work / 'request.json', pending)
    lock = None
    try:
        lock = _LockedFile(script)
        if script.read_text(encoding='utf-8-sig') != body:
            raise OSError('Request script changed before elevation')
        exe = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        command = [str(exe), '-NoLogo', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden',
                   '-File', str(wrapper), '-App', app, '-Session', session,
                   '-Reason', reason, '-Script', str(script), '-Wait']
        completed = (runner or subprocess.run)(command, capture_output=True, text=True,
                                               timeout=660, creationflags=0x08000000)
        if result.is_file():
            outcome = json.loads(result.read_text(encoding='utf-8-sig'))
            if not isinstance(outcome, dict) or not isinstance(outcome.get('status'), str):
                raise ValueError('Worker result has an invalid shape')
        else:
            outcome = {'status': 'cancelled_or_failed',
                       'detail': 'No action result exists. Approval may have been declined or AuthSentinel reporting failed.',
                       'helper_exit_code': completed.returncode}
    except subprocess.TimeoutExpired:
        outcome = {'status': 'unconfirmed', 'detail': 'The request timed out. The worker may still be running. Check its result before retrying.'}
    except (OSError, ValueError) as exc:
        outcome = {'status': 'failed', 'detail': str(exc)}
    finally:
        if lock:
            lock.close()
    outcome['request_dir'] = str(work)
    outcome['result_file'] = str(result)
    store._atomic_write(work / 'observed.json', outcome)
    return outcome


def chkdsk_body(drive, *, repair=False, volume_id=None):
    from .disk_tools import _validate_drive
    drive = _validate_drive(drive)
    guard = ''
    if repair:
        if not volume_id:
            raise ValueError('A current volume identity is required')
        guard = (f'$volume=Get-Volume -DriveLetter {drive[0]}\n'
                 f'if ($volume.UniqueId -ne {quote(volume_id)}) {{ throw "Volume identity changed" }}\n'
                 f'if ($env:SystemDrive -eq {quote(drive)}) {{ throw "System volume requires offline maintenance" }}\n'
                 f'if (@(Get-CimInstance Win32_PageFileUsage | Where-Object {{ $_.Name.StartsWith({quote(drive)}, [StringComparison]::OrdinalIgnoreCase) }}).Count) {{ throw "Active pagefile blocks repair" }}\n')
    # Plain CHKDSK deliberately uses no /scan: /scan is NTFS only and can repair online.
    arguments = drive + (' /f' if repair else '')
    return guard + (
        "$info=[Diagnostics.ProcessStartInfo]::new()\n"
        "$info.FileName=Join-Path $env:SystemRoot 'System32\\chkdsk.exe'\n"
        '$info.WorkingDirectory=Split-Path $PSCommandPath\n'
        f'$info.Arguments={quote(arguments)}\n'
        '$info.UseShellExecute=$false;$info.CreateNoWindow=$true\n'
        '$info.RedirectStandardOutput=$true;$info.RedirectStandardError=$true;$info.RedirectStandardInput=$true\n'
        '$child=[Diagnostics.Process]::Start($info)\n'
        '$stdout=$child.StandardOutput.ReadToEndAsync();$stderr=$child.StandardError.ReadToEndAsync()\n'
        # Never approve a forced dismount, reboot schedule, or discarded orphan chains.
        '$child.StandardInput.Close()\n'
        # A repair may still be changing filesystem metadata. Never terminate it
        # on a timer. The caller can report unconfirmed while this worker waits.
        + ('$child.WaitForExit()\n' if repair else
           'if (-not $child.WaitForExit(600000)) { $child.Kill();throw "CHKDSK timed out. Inspect the log before retrying." }\n') +
        '$code=$child.ExitCode\n'
        f'$report=Join-Path (Split-Path $PSCommandPath) {quote("chkdsk-" + drive[0] + ".txt")}\n'
        '[IO.File]::WriteAllText($report,$stdout.Result+$stderr.Result,[Text.Encoding]::UTF8)\n'
        f"$outcome=@{{status=$(if ($code -eq 0) {{'completed'}} else {{'attention'}});exit_code=$code;drive={quote(drive)};report=$report;repair_requested=${str(repair).lower()};detail='CHKDSK finished. Review its output and volume health before declaring repair successful.'}}\n")
