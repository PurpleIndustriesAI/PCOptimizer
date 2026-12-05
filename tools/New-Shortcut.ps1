param(
    [string]$ShortcutPath = "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\PC Optimizer.lnk"
)
$projectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$script = Join-Path $projectDir "PC Optimizer.pyw"
$icon = Join-Path $projectDir "assets\pc-optimizer.ico"

$pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pythonw -or -not (Test-Path $pythonw)) {
    $pythonw = (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\pythonw.exe")
}
if (-not (Test-Path $pythonw)) {
    $pythonw = (Get-Command python.exe).Source
}

$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut($ShortcutPath)
$lnk.TargetPath = $pythonw
$lnk.Arguments = "`"$script`""
$lnk.WorkingDirectory = $projectDir
$lnk.IconLocation = "$icon,0"
$lnk.Description = "PC Optimizer - Gaming & System Resource Allocator"
$lnk.WindowStyle = 1
$lnk.Save()
Write-Output "Created shortcut: $ShortcutPath"
