param(
    [switch]$Startup
)

$appDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$target = Join-Path $appDir "launch_widget.vbs"

$wsh = New-Object -ComObject WScript.Shell
$desktopPath = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktopPath "Token Meter.lnk"

$sc = $wsh.CreateShortcut($shortcutPath)
$sc.TargetPath = "wscript.exe"
$sc.Arguments = "`"$target`""
$sc.WorkingDirectory = $appDir
$icon = Join-Path $appDir "assets\token_meter.ico"
if (Test-Path $icon) {
    $sc.IconLocation = "$icon,0"
} else {
    $sc.IconLocation = "shell32.dll,21"
}
$sc.Description = "Claude, Codex, and Gemini CLI Token Meter"
$sc.Save()

Write-Host "Created Desktop shortcut: $shortcutPath"

if ($Startup) {
    $startupPath = [Environment]::GetFolderPath("Startup")
    $startupLink = Join-Path $startupPath "Token Meter.lnk"
    Copy-Item $shortcutPath $startupLink -Force
    Write-Host "Created Startup shortcut: $startupLink"
}
