<#
  T212 Reports - one-time setup for automatic syncing.

  Run it once from PowerShell (adjust the path if your folder is somewhere else):
    powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\Desktop\T212-Reports\tools\install-sync.ps1"

  What it does:
    1. Copies sync-loop.ps1 to %LOCALAPPDATA%\T212Sync, so later changes in this repository never run on your PC by themselves.
    2. Removes the "T212-Reports-Sync" Task Scheduler job from the earlier setup, if it exists.
    3. Puts a shortcut in your Startup folder, so the sync starts every time you log in to Windows.
    4. Syncs once now in this window (so you can see the result), then starts the background sync without a restart.

  To remove it later, run tools\uninstall-sync.ps1 the same way.
#>
$ErrorActionPreference = 'Stop'

$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if (-not (Test-Path -LiteralPath (Join-Path $repo '.git'))) {
  throw "This script must stay inside the T212-Reports folder (not a git folder: $repo)"
}

$appDir = Join-Path $env:LOCALAPPDATA 'T212Sync'
$loop = Join-Path $appDir 'sync-loop.ps1'
New-Item -ItemType Directory -Force -Path $appDir | Out-Null
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'sync-loop.ps1') -Destination $loop -Force
Write-Host "[1/4] Sync script copied to $loop"

try {
  Unregister-ScheduledTask -TaskName 'T212-Reports-Sync' -Confirm:$false -ErrorAction Stop
  Write-Host '[2/4] Old scheduled task removed'
} catch {
  Write-Host '[2/4] No old scheduled task to remove'
}

$psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$loopArgs = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" -Repo "{1}"' -f $loop, $repo
$lnkPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'T212-Reports-Sync.lnk'
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut($lnkPath)
$lnk.TargetPath = $psExe
$lnk.Arguments = $loopArgs
$lnk.WindowStyle = 7
$lnk.Description = 'Keep the T212 reports folder in sync with GitHub'
$lnk.Save()
Write-Host "[3/4] Startup shortcut created: $lnkPath"

Write-Host '[4/4] Syncing once now...'
& $psExe -NoProfile -ExecutionPolicy Bypass -File $loop -Repo $repo -Once
$firstSyncOk = ($LASTEXITCODE -eq 0)
Start-Process -FilePath $psExe -ArgumentList $loopArgs -WindowStyle Hidden

Write-Host ''
if ($firstSyncOk) {
  Write-Host 'DONE. The reports folder is up to date and will now sync by itself:' -ForegroundColor Green
} else {
  Write-Host 'Setup finished, but the first sync FAILED (see the FAIL line above). Please send a screenshot of this window.' -ForegroundColor Yellow
}
Write-Host '  - right after every Windows logon, then every 20 minutes while the PC is on'
Write-Host '  - within about a minute after the PC wakes up from sleep'
Write-Host "  - log file: $(Join-Path $appDir 'sync-log.txt')"
