<#
.SYNOPSIS
  PC Optimizer Tuning Agent: applies approved GPU profiles as SYSTEM, reverts on any sign of trouble.

.DESCRIPTION
  Runs from "C:\Program Files\PCOptimizer\TuningAgent" (writable by administrators only) as a SYSTEM
  scheduled task. The unelevated app writes a profile NAME to its request file and signals the
  named event Global\PCOptimizerTuningRequest. The agent:

    * accepts only "stock" or a profile listed in the admin-owned approved.json;
    * clamps every value to the hard bounds below, whatever approved.json says;
    * never writes the power limit or locked clocks (MoonlightCrew-GpuPowerCap owns those);
    * journals every change with the values before and after;
    * while a profile is active, checks every 2 s and reverts to stock on temperature at or over the
      backoff point, hardware or thermal slowdown reasons, a rising PCIe replay counter, or any new
      WHEA-Logger or Kernel-Power 41 event since the profile was applied (then refuses non-stock
      profiles until stock is requested again);
    * starts at stock, so nothing it changed survives a reboot.

  -SelfTest checks request validation and clamping without touching the GPU (no admin needed).
#>
[CmdletBinding()]
param([switch] $SelfTest, [switch] $ReadOnlyProbe, [switch] $ResetStock,
      # For Test-TuningOffsets.ps1 (elevated): apply clamped offsets once and exit.
      [switch] $ApplyOffsets, [int] $GraphicsMhz = 0, [int] $MemoryMhz = 0)

$ErrorActionPreference = 'Stop'
$Root = Join-Path $env:ProgramData 'PCOptimizer\Tuning'
$Hard = @{ GraphicsMin = -300; GraphicsMax = 200; MemoryMin = -500; MemoryMax = 1000; FanMin = 30; FanMax = 100
           BackoffTempC = 83; MaxRequestBytes = 4096 }
$TickMs = 2000
$EventCheckEvery = 5   # ticks

function Get-ClampedProfile {
    param([hashtable] $Spec)
    $p = @{ graphics_offset_mhz = 0; memory_offset_mhz = 0; fan_curve = $null; backoff_temp_c = $Hard.BackoffTempC }
    if ($Spec.ContainsKey('graphics_offset_mhz')) {
        $p.graphics_offset_mhz = [Math]::Max($Hard.GraphicsMin, [Math]::Min($Hard.GraphicsMax, [int] $Spec.graphics_offset_mhz)) }
    if ($Spec.ContainsKey('memory_offset_mhz')) {
        $p.memory_offset_mhz = [Math]::Max($Hard.MemoryMin, [Math]::Min($Hard.MemoryMax, [int] $Spec.memory_offset_mhz)) }
    if ($Spec.ContainsKey('backoff_temp_c')) {
        $p.backoff_temp_c = [Math]::Min($Hard.BackoffTempC, [int] $Spec.backoff_temp_c) }
    if ($Spec.ContainsKey('fan_curve') -and $Spec.fan_curve) {
        # [[tempC, pct], ...] sorted by temperature, pct clamped, never lower than an earlier point.
        $points = @(); $floor = $Hard.FanMin
        foreach ($pt in @($Spec.fan_curve | Sort-Object { [int] $_[0] })) {
            $pct = [Math]::Max($floor, [Math]::Min($Hard.FanMax, [int] $pt[1])); $floor = $pct
            $points += ,@([int] $pt[0], $pct)
        }
        if ($points.Count -ge 2) { $p.fan_curve = $points }
    }
    $p
}

function Get-FanTarget {
    param($Curve, [int] $TempC)
    if ($TempC -le $Curve[0][0]) { return [int] $Curve[0][1] }
    for ($i = 1; $i -lt $Curve.Count; $i++) {
        $a = $Curve[$i - 1]; $b = $Curve[$i]
        if ($TempC -le $b[0]) { return [int] ($a[1] + ($b[1] - $a[1]) * ($TempC - $a[0]) / [double] ($b[0] - $a[0])) }
    }
    [int] $Curve[-1][1]
}

function ConvertTo-Hashtable {
    param($Object)
    if ($null -eq $Object) { return $null }
    if ($Object -is [System.Management.Automation.PSCustomObject]) {
        $h = @{}; foreach ($prop in $Object.PSObject.Properties) { $h[$prop.Name] = ConvertTo-Hashtable $prop.Value }; return $h }
    if ($Object -is [System.Collections.IEnumerable] -and $Object -isnot [string]) { return ,@($Object | ForEach-Object { ConvertTo-Hashtable $_ }) }
    $Object
}

function Read-Approved {
    $path = Join-Path $Root 'approved.json'
    if (-not (Test-Path -LiteralPath $path)) { return @{} }
    $data = ConvertTo-Hashtable (Get-Content -LiteralPath $path -Raw | ConvertFrom-Json)
    if ($data.profiles) { return $data.profiles } else { return @{} }
}

function Read-Request {
    # Returns @{ name; graphics; memory } (offsets $null when absent) or $null when invalid.
    param([string] $Path)
    $file = Get-Item -LiteralPath $Path -ErrorAction SilentlyContinue
    if (-not $file -or $file.Length -gt $Hard.MaxRequestBytes) { return $null }
    $data = Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
    $name = $data.profile
    if ($name -isnot [string] -or $name -notmatch '^[A-Za-z0-9_-]{1,40}$') { return $null }
    $req = @{ name = $name; graphics = $null; memory = $null }
    foreach ($k in 'graphics', 'memory') {
        $v = $data."$($k)_offset_mhz"
        if ($null -ne $v) { if ($v -isnot [int] -and $v -isnot [long]) { return $null }; $req[$k] = [int] $v }
    }
    $req
}

function Limit-Override {
    # A user override may pick any value between 0 and the approved (tested) value, never beyond.
    param($Requested, [int] $Approved)
    if ($null -eq $Requested) { return $Approved }
    $lo = [Math]::Min(0, $Approved); $hi = [Math]::Max(0, $Approved)
    [Math]::Max($lo, [Math]::Min($hi, [int] $Requested))
}

function Read-RequestName { param([string] $Path) $r = Read-Request $Path; if ($r) { $r.name } }

if ($SelfTest) {
    $c = Get-ClampedProfile @{ graphics_offset_mhz = 5000; memory_offset_mhz = -9000; backoff_temp_c = 99
                               fan_curve = @(@(80, 20), @(40, 50), @(90, 300)) }
    $ok = $c.graphics_offset_mhz -eq 200 -and $c.memory_offset_mhz -eq -500 -and $c.backoff_temp_c -eq 83 -and
          $c.fan_curve[0][0] -eq 40 -and $c.fan_curve[0][1] -eq 50 -and $c.fan_curve[1][1] -eq 50 -and $c.fan_curve[2][1] -eq 100
    $mid = Get-FanTarget @(@(40, 30), @(80, 70)) 60
    $tmp = [IO.Path]::GetTempFileName()
    '{"profile":"game; rm -r C:\\"}' | Set-Content -LiteralPath $tmp
    $bad = Read-RequestName $tmp
    '{"profile":"game"}' | Set-Content -LiteralPath $tmp
    $good = Read-RequestName $tmp
    '{"profile":"game","memory_offset_mhz":"500; x"}' | Set-Content -LiteralPath $tmp
    $badOverride = Read-Request $tmp
    Remove-Item -LiteralPath $tmp
    $limits = (Limit-Override 9999 500) -eq 500 -and (Limit-Override -50 500) -eq 0 -and (Limit-Override 200 500) -eq 200 -and
              (Limit-Override $null 300) -eq 300 -and (Limit-Override -400 -100) -eq -100
    $result = [ordered]@{ clamp = $ok; fan_interpolation = ($mid -eq 50); rejects_bad_name = ($null -eq $bad); accepts_name = ($good -eq 'game')
                          rejects_bad_override = ($null -eq $badOverride); override_within_tested = $limits }
    $result | ConvertTo-Json -Compress
    if ($result.Values -contains $false) { exit 1 } else { exit 0 }
}

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class Nvml {
    [StructLayout(LayoutKind.Sequential)]
    public struct ClockOffset { public uint version, type, pstate; public int offset, min, max; }
    const string Dll = "nvml.dll";
    [DllImport(Dll)] public static extern int nvmlInit_v2();
    [DllImport(Dll)] public static extern int nvmlShutdown();
    [DllImport(Dll)] static extern int nvmlDeviceGetHandleByIndex_v2(uint index, out IntPtr device);
    [DllImport(Dll)] static extern int nvmlDeviceGetClockOffsets(IntPtr device, ref ClockOffset info);
    [DllImport(Dll)] static extern int nvmlDeviceSetClockOffsets(IntPtr device, ref ClockOffset info);
    [DllImport(Dll)] static extern int nvmlDeviceGetTemperature(IntPtr device, int sensor, out uint temp);
    [DllImport(Dll)] static extern int nvmlDeviceGetCurrentClocksEventReasons(IntPtr device, out ulong reasons);
    [DllImport(Dll)] static extern int nvmlDeviceGetPcieReplayCounter(IntPtr device, out uint value);
    [DllImport(Dll)] static extern int nvmlDeviceSetFanSpeed_v2(IntPtr device, uint fan, uint speed);
    [DllImport(Dll)] static extern int nvmlDeviceSetDefaultFanSpeed_v2(IntPtr device, uint fan);
    [DllImport(Dll)] static extern int nvmlDeviceGetNumFans(IntPtr device, out uint count);
    static IntPtr dev;
    static void Check(int rc, string call) { if (rc != 0) throw new Exception(call + " failed: NVML " + rc); }
    public static void Open() { Check(nvmlInit_v2(), "nvmlInit_v2"); Check(nvmlDeviceGetHandleByIndex_v2(0, out dev), "GetHandle"); }
    static ClockOffset Make(uint type, int mhz) {
        var o = new ClockOffset(); o.version = (uint)(Marshal.SizeOf(typeof(ClockOffset)) | (1 << 24)); o.type = type; o.pstate = 0; o.offset = mhz; return o; }
    public static int GetOffset(uint type) { var o = Make(type, 0); Check(nvmlDeviceGetClockOffsets(dev, ref o), "GetClockOffsets"); return o.offset; }
    public static void SetOffset(uint type, int mhz) { var o = Make(type, mhz); Check(nvmlDeviceSetClockOffsets(dev, ref o), "SetClockOffsets"); }
    public static uint Temperature() { uint t; Check(nvmlDeviceGetTemperature(dev, 0, out t), "GetTemperature"); return t; }
    public static ulong Reasons() { ulong r; Check(nvmlDeviceGetCurrentClocksEventReasons(dev, out r), "GetClocksEventReasons"); return r; }
    public static uint Replays() { uint r; return nvmlDeviceGetPcieReplayCounter(dev, out r) == 0 ? r : 0; }
    public static uint Fans() { uint n; return nvmlDeviceGetNumFans(dev, out n) == 0 ? n : 0; }
    public static void SetFan(uint pct) { for (uint i = 0; i < Fans(); i++) Check(nvmlDeviceSetFanSpeed_v2(dev, i, pct), "SetFanSpeed_v2"); }
    public static void FanAuto() { for (uint i = 0; i < Fans(); i++) Check(nvmlDeviceSetDefaultFanSpeed_v2(dev, i), "SetDefaultFanSpeed_v2"); }
}
'@

if ($ReadOnlyProbe) {
    [Nvml]::Open()
    [ordered]@{ temperature_c = [Nvml]::Temperature(); reasons = ('0x{0:x}' -f [Nvml]::Reasons()); replays = [Nvml]::Replays()
                graphics_offset = [Nvml]::GetOffset(0); memory_offset = [Nvml]::GetOffset(2); fans = [Nvml]::Fans() } | ConvertTo-Json -Compress
    [void] [Nvml]::nvmlShutdown()
    exit 0
}

if ($ApplyOffsets) {
    $p = Get-ClampedProfile @{ graphics_offset_mhz = $GraphicsMhz; memory_offset_mhz = $MemoryMhz }
    [Nvml]::Open(); [Nvml]::SetOffset(0, $p.graphics_offset_mhz); [Nvml]::SetOffset(2, $p.memory_offset_mhz)
    @{ graphics = [Nvml]::GetOffset(0); memory = [Nvml]::GetOffset(2) } | ConvertTo-Json -Compress
    [void] [Nvml]::nvmlShutdown()
    exit 0
}

if ($ResetStock) {
    # Used by uninstall and by the revert button's elevated fallback: offsets 0, fan automatic.
    [Nvml]::Open(); [Nvml]::SetOffset(0, 0); [Nvml]::SetOffset(2, 0); [Nvml]::FanAuto(); [void] [Nvml]::nvmlShutdown()
    exit 0
}

$DangerReasons = 0x8 -bor 0x20 -bor 0x40 -bor 0x80
$State = @{ Profile = 'stock'; Spec = $null; AppliedAt = $null; Replays = 0; LockedOut = $false; Tick = 0; LastFan = -1 }

function Write-Journal {
    param([string] $Action, [hashtable] $Data)
    $row = [ordered]@{ time = (Get-Date).ToString('o'); action = $Action } + $Data
    Add-Content -LiteralPath (Join-Path $Root 'journal.jsonl') -Value ($row | ConvertTo-Json -Compress -Depth 5) -Encoding UTF8
}

function Write-Status {
    param([string] $Note = '')
    [ordered]@{ state = 'running'; pid = $PID; profile = $State.Profile; locked_out = $State.LockedOut; note = $Note
                applied_at = $State.AppliedAt; heartbeat = (Get-Date).ToString('o') } |
        ConvertTo-Json -Compress | Set-Content -LiteralPath (Join-Path $Root 'status.json') -Encoding UTF8
}

function Set-Stock {
    param([string] $Why)
    $before = @{ graphics = [Nvml]::GetOffset(0); memory = [Nvml]::GetOffset(2) }
    [Nvml]::SetOffset(0, 0); [Nvml]::SetOffset(2, 0); [Nvml]::FanAuto()
    $State.Profile = 'stock'; $State.Spec = $null; $State.AppliedAt = $null; $State.LastFan = -1
    Write-Journal 'stock' @{ reason = $Why; before = $before; after = @{ graphics = [Nvml]::GetOffset(0); memory = [Nvml]::GetOffset(2); fan = 'auto' } }
    Write-Status $Why
}

function Set-Profile {
    param([string] $Name, [hashtable] $Spec, $Request = $null)
    $p = Get-ClampedProfile $Spec
    if ($Request) {
        $p.graphics_offset_mhz = Limit-Override $Request.graphics $p.graphics_offset_mhz
        $p.memory_offset_mhz = Limit-Override $Request.memory $p.memory_offset_mhz
    }
    $before = @{ graphics = [Nvml]::GetOffset(0); memory = [Nvml]::GetOffset(2) }
    [Nvml]::SetOffset(0, $p.graphics_offset_mhz); [Nvml]::SetOffset(2, $p.memory_offset_mhz)
    $State.Profile = $Name; $State.Spec = $p; $State.AppliedAt = (Get-Date); $State.Replays = [Nvml]::Replays(); $State.LastFan = -1
    Write-Journal 'apply' @{ profile = $Name; before = $before; after = @{ graphics = [Nvml]::GetOffset(0); memory = [Nvml]::GetOffset(2) }
                             fan_curve = $p.fan_curve; backoff_temp_c = $p.backoff_temp_c }
    Write-Status "applied $Name"
}

function Test-NewHardwareEvents {
    $since = $State.AppliedAt.ToUniversalTime().ToString('o')
    $query = "*[System[(Provider[@Name='Microsoft-Windows-WHEA-Logger'] or (Provider[@Name='Microsoft-Windows-Kernel-Power'] and EventID=41)) and TimeCreated[@SystemTime>='$since']]]"
    $reader = [System.Diagnostics.Eventing.Reader.EventLogReader]::new([System.Diagnostics.Eventing.Reader.EventLogQuery]::new('System', 'LogName', $query))
    try { return $null -ne $reader.ReadEvent() } finally { $reader.Dispose() }
}

function Invoke-Watch {
    if ($State.Profile -eq 'stock') { return }
    $temp = [int] [Nvml]::Temperature(); $reasons = [Nvml]::Reasons(); $replays = [Nvml]::Replays()
    $why = $null
    if ($temp -ge $State.Spec.backoff_temp_c) { $why = "temperature $temp C" }
    elseif ($reasons -band $DangerReasons) { $why = ('clock event reasons 0x{0:x}' -f $reasons) }
    elseif ($replays -gt $State.Replays) { $why = "PCIe replay counter rose to $replays" }
    elseif (($State.Tick % $EventCheckEvery) -eq 0 -and (Test-NewHardwareEvents)) { $why = 'new WHEA or Kernel-Power event' }
    if ($why) {
        $State.LockedOut = $true
        Set-Stock "backed off: $why"
        return
    }
    if ($State.Spec.fan_curve) {
        $target = Get-FanTarget $State.Spec.fan_curve $temp
        if ([Math]::Abs($target - $State.LastFan) -ge 2) { [Nvml]::SetFan([uint32] $target); $State.LastFan = $target }
    }
}

# --- main -----------------------------------------------------------------------------------------
[System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = 'BelowNormal'
$config = ConvertTo-Hashtable (Get-Content -LiteralPath (Join-Path $Root 'config.json') -Raw | ConvertFrom-Json)
$requestFile = [string] $config.request_file

$security = [System.Security.AccessControl.EventWaitHandleSecurity]::new()
$rights = [System.Security.AccessControl.EventWaitHandleRights]
$security.AddAccessRule([System.Security.AccessControl.EventWaitHandleAccessRule]::new(
    [System.Security.Principal.SecurityIdentifier]::new('S-1-5-18'), $rights::FullControl, 'Allow'))
$security.AddAccessRule([System.Security.AccessControl.EventWaitHandleAccessRule]::new(
    [System.Security.Principal.SecurityIdentifier]::new('S-1-5-11'), ($rights::Modify -bor $rights::Synchronize), 'Allow'))
$created = $false
$signal = [System.Threading.EventWaitHandle]::new($false, 'AutoReset', 'Global\PCOptimizerTuningRequest', [ref] $created, $security)

[Nvml]::Open()
Set-Stock 'agent start (nothing persists across reboots)'
while ($true) {
    $timeout = if ($State.Profile -eq 'stock') { [System.Threading.Timeout]::Infinite } else { $TickMs }
    $signalled = $signal.WaitOne($timeout)
    try {
        if ($signalled) {
            $request = Read-Request $requestFile
            $name = if ($request) { $request.name } else { $null }
            $approved = Read-Approved
            if (-not $name) { Write-Journal 'rejected' @{ reason = 'unreadable request' } }
            elseif ($name -eq 'stock') { $State.LockedOut = $false; if ($State.Profile -ne 'stock') { Set-Stock 'requested' } else { Write-Status 'stock' } }
            elseif ($State.LockedOut) { Write-Journal 'rejected' @{ profile = $name; reason = 'locked out after a back-off; request stock first' }; Write-Status 'locked out' }
            elseif (-not $approved.ContainsKey($name)) { Write-Journal 'rejected' @{ profile = $name; reason = 'not approved' } }
            else { Set-Profile $name $approved[$name] $request }
        } else {
            $State.Tick++
            Invoke-Watch
        }
    } catch {
        Write-Journal 'error' @{ message = $_.Exception.Message }
        try { Set-Stock "error: $($_.Exception.Message)" } catch { }
    }
}
