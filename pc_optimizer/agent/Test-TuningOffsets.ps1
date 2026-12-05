<#
.SYNOPSIS
  Step-by-step GPU offset stability and performance test. Run elevated through
  Invoke-LabeledElevation.ps1 with no game running.

.DESCRIPTION
  Workload: Windows' own WinSAT Direct3D assessment (Microsoft signed), whose window is moved to a
  secondary display. For every step it records frames per second, GPU power, temperature, clock event
  reasons, PCIe replays and any new WHEA-Logger or Kernel-Power 41 event.

  Memory offsets are tried first (+250 MHz steps up to the agent's hard bound), then graphics offsets
  (+50 MHz steps). A step passes only when it is clean (no event, no replay, no hardware or thermal
  slowdown, under the backoff temperature) AND helps: higher FPS than the best so far by more than run
  to run noise, or the same FPS for at least 3 % less power. The first failing step ends that axis.
  The approved value is one step below the best passing step, as a margin.

  Result: C:\ProgramData\PCOptimizer\Tuning\stability-<time>.json, and on success a "game" profile in
  approved.json (fan curve of the "cool" profile plus the tested offsets). The GPU is put back to stock
  at the end, whatever happens.
#>
param(
    [string] $RequestedBy = 'unlabeled',
    [int] $RunSeconds = 20,
    [int] $RunsPerStep = 2,
    [double] $NoisePct = 1.5,
    [switch] $DryRun
)
$ErrorActionPreference = 'Stop'
$Data = Join-Path $env:ProgramData 'PCOptimizer\Tuning'
$Agent = Join-Path $env:ProgramFiles 'PCOptimizer\TuningAgent\TuningAgent.ps1'
$PowerShell = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
Add-Content -LiteralPath (Join-Path $Data 'install.log') -Value "$(Get-Date -Format o) stability test requested-by: $RequestedBy"

$games = 'gmod', 'hl2', 'cs2', 'VALORANT-Win64-Shipping'
if (Get-Process -Name $games -ErrorAction SilentlyContinue) { throw 'A game is running; close it before the stability test.' }

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class Win {
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
}
'@

function Get-Gpu {
    $line = & nvidia-smi --query-gpu=power.draw.instant,temperature.gpu,clocks_event_reasons.active --format=csv,noheader,nounits
    $p = $line -split ',\s*'
    [pscustomobject]@{ power_w = [double] $p[0]; temp_c = [int] $p[1]; reasons = [Convert]::ToInt64($p[2].Trim(), 16) }
}

function Get-Replays { [int] ((& $PowerShell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $Agent -ReadOnlyProbe | ConvertFrom-Json).replays) }

function Test-HardwareEvents([datetime] $Since) {
    $s = $Since.ToUniversalTime().ToString('o')
    $q = "*[System[(Provider[@Name='Microsoft-Windows-WHEA-Logger'] or (Provider[@Name='Microsoft-Windows-Kernel-Power'] and EventID=41)) and TimeCreated[@SystemTime>='$s']]]"
    $r = [System.Diagnostics.Eventing.Reader.EventLogReader]::new([System.Diagnostics.Eventing.Reader.EventLogQuery]::new('System', 'LogName', $q))
    try { $null -ne $r.ReadEvent() } finally { $r.Dispose() }
}

function Invoke-Workload {
    # One WinSAT D3D run; returns FPS plus the worst GPU readings seen while it ran.
    $out = Join-Path $env:TEMP "winsat-$([guid]::NewGuid()).txt"
    $proc = Start-Process -FilePath "$env:SystemRoot\System32\WinSAT.exe" -ArgumentList "d3d -dx10 -time $RunSeconds -v" `
        -RedirectStandardOutput $out -PassThru -WindowStyle Hidden
    $peak = @{ power_w = 0.0; temp_c = 0; reasons = 0L }; $powers = @(); $moved = $false
    while (-not $proc.HasExited) {
        Start-Sleep -Milliseconds 500
        if (-not $moved) {
            $w = Get-Process -Id $proc.Id -ErrorAction SilentlyContinue
            if ($w -and $w.MainWindowHandle -ne 0) {
                # SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE: right portrait display, never the primary.
                [void] [Win]::SetWindowPos($w.MainWindowHandle, [IntPtr]::Zero, 1960, 40, 0, 0, 0x0001 -bor 0x0004 -bor 0x0010)
                $moved = $true
            }
        }
        $g = Get-Gpu; $powers += $g.power_w
        $peak.power_w = [Math]::Max($peak.power_w, $g.power_w); $peak.temp_c = [Math]::Max($peak.temp_c, $g.temp_c)
        $peak.reasons = $peak.reasons -bor $g.reasons
    }
    $text = Get-Content -LiteralPath $out -Raw; Remove-Item -LiteralPath $out -ErrorAction SilentlyContinue
    $fps = ([regex]::Matches($text, '([\d.]+)\s*F/s') | ForEach-Object { [double] $_.Groups[1].Value } | Measure-Object -Maximum).Maximum
    [pscustomobject]@{ fps = $fps; avg_power_w = [Math]::Round(($powers | Measure-Object -Average).Average, 1)
                       peak_power_w = $peak.power_w; peak_temp_c = $peak.temp_c; reasons = $peak.reasons }
}

function Measure-Step([int] $Graphics, [int] $Memory) {
    if (-not $DryRun) { & $PowerShell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $Agent -ApplyOffsets -GraphicsMhz $Graphics -MemoryMhz $Memory | Out-Null }
    $since = Get-Date; $replays = Get-Replays
    $runs = 1..$RunsPerStep | ForEach-Object { Invoke-Workload }
    $danger = ($runs | ForEach-Object { $_.reasons }) | Where-Object { $_ -band (0x8 -bor 0x20 -bor 0x40 -bor 0x80) }
    [pscustomobject]@{
        graphics = $Graphics; memory = $Memory
        fps = [Math]::Round((($runs | Measure-Object fps -Average).Average), 2)
        avg_power_w = [Math]::Round((($runs | Measure-Object avg_power_w -Average).Average), 1)
        peak_power_w = ($runs | Measure-Object peak_power_w -Maximum).Maximum
        peak_temp_c = ($runs | Measure-Object peak_temp_c -Maximum).Maximum
        hardware_event = (Test-HardwareEvents $since); pcie_replays_added = (Get-Replays) - $replays
        slowdown = [bool] $danger
    }
}

function Test-Better($Step, $Best) {
    $clean = -not $Step.hardware_event -and $Step.pcie_replays_added -eq 0 -and -not $Step.slowdown -and $Step.peak_temp_c -lt 83
    $faster = $Step.fps -gt $Best.fps * (1 + $NoisePct / 100)
    $leaner = $Step.fps -ge $Best.fps * (1 - $NoisePct / 100) -and $Step.avg_power_w -le $Best.avg_power_w * 0.97
    @{ clean = $clean; helps = ($faster -or $leaner) }
}

$report = [ordered]@{ started = (Get-Date).ToString('o'); requested_by = $RequestedBy; run_seconds = $RunSeconds; steps = @() }
try {
    $baseline = Measure-Step 0 0
    $report.baseline = $baseline; $best = $baseline; $bestMem = 0; $prevMem = 0
    foreach ($mem in 250, 500, 750, 1000) {
        $s = Measure-Step 0 $mem; $v = Test-Better $s $best
        $report.steps += [ordered]@{ step = $s; verdict = $v }
        if (-not $v.clean) { break }
        if ($v.helps) { $prevMem = $bestMem; $bestMem = $mem; $best = $s }
    }
    $approvedMem = $prevMem
    $bestGfx = 0; $prevGfx = 0
    foreach ($gfx in 50, 100, 150, 200) {
        $s = Measure-Step $gfx $approvedMem; $v = Test-Better $s $best
        $report.steps += [ordered]@{ step = $s; verdict = $v }
        if (-not $v.clean) { break }
        if ($v.helps) { $prevGfx = $bestGfx; $bestGfx = $gfx; $best = $s }
    }
    $report.best_measured = $best
    $report.approved = @{ graphics_offset_mhz = $prevGfx; memory_offset_mhz = $approvedMem }
} finally {
    if (-not $DryRun) { & $PowerShell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $Agent -ResetStock | Out-Null }
    $report.finished = (Get-Date).ToString('o')
    $file = Join-Path $Data "stability-$(Get-Date -Format yyyyMMdd-HHmmss).json"
    $report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $file -Encoding UTF8
}

if (-not $DryRun -and ($report.approved.graphics_offset_mhz -ne 0 -or $report.approved.memory_offset_mhz -ne 0)) {
    $path = Join-Path $Data 'approved.json'
    $approved = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
    $cool = $approved.profiles.cool
    $game = [ordered]@{ description = "Stability tested $(Get-Date -Format yyyy-MM-dd); see $(Split-Path $file -Leaf)"
                        graphics_offset_mhz = $report.approved.graphics_offset_mhz; memory_offset_mhz = $report.approved.memory_offset_mhz
                        fan_curve = $cool.fan_curve; backoff_temp_c = 83; tested = $report.best_measured }
    $approved.profiles | Add-Member -NotePropertyName game -NotePropertyValue $game -Force
    $approved | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $path -Encoding UTF8
}
