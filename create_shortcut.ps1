param(
    [string]$ShortcutName = "Antigravity (补丁校验启动).lnk"
)

$ErrorActionPreference = "Stop"
$launcherDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$batPath = Join-Path $launcherDir "launch.bat"
$desktop = [Environment]::GetFolderPath("Desktop")
$lnkPath = Join-Path $desktop $ShortcutName

$iconCandidates = @(
    (Join-Path $env:LOCALAPPDATA "Programs\antigravity\Antigravity.exe"),
    (Join-Path $env:ProgramFiles "antigravity\Antigravity.exe"),
    (Join-Path $env:ProgramFiles "Google Antigravity\Antigravity.exe")
)
$iconTarget = $iconCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1

$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($lnkPath)
$shortcut.TargetPath = $batPath
$shortcut.WorkingDirectory = $launcherDir
$shortcut.Description = "启动前自动检验解锁补丁与汉化补丁并启动 Antigravity"
if ($iconTarget) {
    $shortcut.IconLocation = "$iconTarget,0"
}
$shortcut.Save()

Write-Host "[+] 已创建桌面快捷方式: $lnkPath" -ForegroundColor Green
