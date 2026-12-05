<#
.SYNOPSIS
  Installs (or with -Uninstall removes) the PC Optimizer Tuning Agent. Run elevated through
  Invoke-LabeledElevation.ps1, which passes -RequestedBy.

.DESCRIPTION
  * Copies TuningAgent.ps1 to "C:\Program Files\PCOptimizer\TuningAgent" (administrators-only write,
    so the SYSTEM task never runs code a normal process could edit).
  * Creates C:\ProgramData\PCOptimizer\Tuning: SYSTEM and Administrators full control, Users read.
  * Writes approved.json with only safe profiles: "stock" is implicit, "cool" is a fan curve with no
    clock offsets. Offsets are added later, only by Test-TuningOffsets.ps1 after a stability pass.
  * Registers the task "PC Optimizer Tuning Agent" (SYSTEM, at startup, hidden, restarts on failure)
    and starts it. Nothing it applies persists across a reboot: the agent starts at stock.
#>
param(
    [string] $RequestedBy = 'unlabeled',
    [string] $SourceDir = $PSScriptRoot,
    [string] $RequestFile = (Join-Path $env:LOCALAPPDATA 'PCOptimizer\tuning-request.json'),
    [switch] $Uninstall
)
$ErrorActionPreference = 'Stop'
$TaskName = 'PC Optimizer Tuning Agent'
$Install = Join-Path $env:ProgramFiles 'PCOptimizer\TuningAgent'
$Data = Join-Path $env:ProgramData 'PCOptimizer\Tuning'
New-Item -ItemType Directory -Force -Path $Data | Out-Null
$log = Join-Path $Data 'install.log'
Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) requested-by: $RequestedBy uninstall=$Uninstall"

if ($Uninstall) {
    Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | ForEach-Object {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    # Stopping the task does not reset the GPU; do it here so uninstall always returns to stock.
    $agentCopy = Join-Path $Install 'TuningAgent.ps1'
    if (Test-Path -LiteralPath $agentCopy) {
        & "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $agentCopy -ResetStock
    }
    Remove-Item -LiteralPath $Install -Recurse -Force -ErrorAction SilentlyContinue
    Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) uninstalled"
    return
}

New-Item -ItemType Directory -Force -Path $Install | Out-Null
Copy-Item -LiteralPath (Join-Path $SourceDir 'TuningAgent.ps1') -Destination $Install -Force

function Set-AdminOnlyAcl([string] $Path) {
    # SYSTEM and Administrators full control, Users read; inherited (possibly user-writable) entries dropped.
    $acl = Get-Acl -LiteralPath $Path
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($rule in @(@('S-1-5-18', 'FullControl'), @('S-1-5-32-544', 'FullControl'), @('S-1-5-32-545', 'ReadAndExecute'))) {
        $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
            [System.Security.Principal.SecurityIdentifier]::new($rule[0]), $rule[1], 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
}
Set-AdminOnlyAcl $Install
Set-AdminOnlyAcl $Data

@{ request_file = $RequestFile } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $Data 'config.json') -Encoding UTF8
$approved = Join-Path $Data 'approved.json'
if (-not (Test-Path -LiteralPath $approved)) {
    @{ profiles = @{
        cool = @{ description = 'Fan curve only, no clock offsets'; graphics_offset_mhz = 0; memory_offset_mhz = 0
                  fan_curve = @(@(40, 30), @(60, 45), @(70, 60), @(78, 80), @(83, 100)); backoff_temp_c = 83 }
    } } | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $approved -Encoding UTF8
}

$agent = Join-Path $Install 'TuningAgent.ps1'
$action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$agent`""
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -Priority 7 -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description 'Applies admin-approved GPU tuning profiles for PC Optimizer and reverts on heat, throttling or hardware errors.' -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Add-Content -LiteralPath $log -Value "$(Get-Date -Format o) installed to $Install; request file $RequestFile"
