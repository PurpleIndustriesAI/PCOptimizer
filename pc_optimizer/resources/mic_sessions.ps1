param([int]$Seconds = 180, [string]$Out)
# Logs every microphone (capture) audio session state change per process, polled every 50 ms through
# the Windows Core Audio session API (IAudioSessionManager2). Read only; no admin needed.
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices; using System.Collections.Generic;
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorCo {}
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("A95664D2-9614-4F35-A746-DE8DB63617E6")]
interface IMMDeviceEnumerator { int EnumAudioEndpoints(int flow, int mask, out IMMDeviceCollection c); }
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E")]
interface IMMDeviceCollection { int GetCount(out int n); int Item(int i, out IMMDevice d); }
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("D666063F-1587-4E43-81F1-B948E807363F")]
interface IMMDevice { int Activate(ref Guid iid, int ctx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o);
  int OpenPropertyStore(int a, out IntPtr s); int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id); }
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")]
interface IAudioSessionManager2 { int GetAudioSessionControl(IntPtr a, int b, out IntPtr c); int GetSimpleAudioVolume(IntPtr a, int b, out IntPtr c);
  int GetSessionEnumerator(out IAudioSessionEnumerator e); }
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8")]
interface IAudioSessionEnumerator { int GetCount(out int n); int GetSession(int i, out IAudioSessionControl2 s); }
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d")]
interface IAudioSessionControl2 { int GetState(out int s); int GetDisplayName(out IntPtr n); int SetDisplayName(string n, IntPtr g);
  int GetIconPath(out IntPtr p); int SetIconPath(string p, IntPtr g); int GetGroupingParam(out Guid g); int SetGroupingParam(ref Guid g, IntPtr c);
  int RegisterAudioSessionNotification(IntPtr n); int UnregisterAudioSessionNotification(IntPtr n);
  int GetSessionIdentifier(out IntPtr s); int GetSessionInstanceIdentifier(out IntPtr s); int GetProcessId(out uint pid); }
public static class MicSessions {
  public static List<string> Snapshot() {
    var result = new List<string>();
    var en = (IMMDeviceEnumerator)new MMDeviceEnumeratorCo();
    IMMDeviceCollection col; en.EnumAudioEndpoints(1, 1, out col);
    int n; col.GetCount(out n);
    Guid iid = new Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F");
    for (int i = 0; i < n; i++) {
      IMMDevice d; col.Item(i, out d); string id; d.GetId(out id);
      object o; d.Activate(ref iid, 23, IntPtr.Zero, out o);
      var mgr = (IAudioSessionManager2)o; IAudioSessionEnumerator se; mgr.GetSessionEnumerator(out se);
      int c; se.GetCount(out c);
      for (int k = 0; k < c; k++) { IAudioSessionControl2 s; se.GetSession(k, out s); int st; s.GetState(out st); uint pid; s.GetProcessId(out pid);
        result.Add(id.Substring(id.Length - 37, 36) + "|" + pid + "|" + st); }
    }
    return result;
  }
}
'@
$names = @{}
Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture' | ForEach-Object {
    $p = Get-ItemProperty "$($_.PSPath)\Properties" -ErrorAction SilentlyContinue
    $names[$_.PSChildName.Trim('{}')] = "$($p.'{b3f8fa53-0004-438e-9003-51a46e139bfc},6')"
}
"time,device,pid,process,state" | Out-File -LiteralPath $Out -Encoding utf8
$last = @{}
$end = (Get-Date).AddSeconds($Seconds)
while ((Get-Date) -lt $end) {
    $now = Get-Date
    $seen = @{}
    foreach ($row in [MicSessions]::Snapshot()) {
        $dev, $procId, $state = $row.Split('|')
        $key = "$dev|$procId"; $seen[$key] = $true
        if ($last[$key] -ne $state) {
            $name = (Get-Process -Id $procId -ErrorAction SilentlyContinue).ProcessName
            $label = @('inactive', 'active', 'expired')[[int]$state]
            "{0},{1},{2},{3},{4}" -f $now.ToString('yyyy-MM-dd HH:mm:ss.fff'), $names[$dev], $procId, $name, $label | Out-File -LiteralPath $Out -Append -Encoding utf8
            $last[$key] = $state
        }
    }
    Start-Sleep -Milliseconds 50
}
