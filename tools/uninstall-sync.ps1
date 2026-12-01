<#
  T212 Reports - remove the automatic sync set up by install-sync.ps1.
  Run:
    powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\Desktop\T212-Reports\tools\uninstall-sync.ps1"
  The reports folder itself is not touched.
#>
$lnkPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'T212-Reports-Sync.lnk'
if (Test-Path -LiteralPath $lnkPath) {
  Remove-Item -LiteralPath $lnkPath -Force
  Write-Host "Startup shortcut removed: $lnkPath"
} else {
  Write-Host 'No startup shortcut found'
}

$running = Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" |
  Where-Object { $_.CommandLine -like '*T212Sync*sync-loop.ps1*' }
foreach ($p in $running) {
  Stop-Process -Id $p.ProcessId -Force
  Write-Host "Stopped background sync (process $($p.ProcessId))"
}
Write-Host 'Automatic sync removed. The reports folder itself is untouched.'
