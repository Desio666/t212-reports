<#
  T212 Reports - background auto-sync.

  Started hidden at every Windows logon by the Startup shortcut that install-sync.ps1 creates.
  It updates the reports folder from GitHub right away, then every 20 minutes while the PC is on,
  and again within about a minute after the PC wakes up from sleep.
  If the network is not ready yet (just after logon), it retries after 2, 4, 6 ... minutes.

  Log file: %LOCALAPPDATA%\T212Sync\sync-log.txt

  Usage:
    sync-loop.ps1 -Repo "C:\path\to\T212-Reports"          (run forever, used by the Startup shortcut)
    sync-loop.ps1 -Repo "C:\path\to\T212-Reports" -Once    (sync once, print the result, exit)
#>
param(
  [Parameter(Mandatory = $true)][string]$Repo,
  [switch]$Once
)

$ErrorActionPreference = 'Continue'
$IntervalMinutes = 20
$LogDir = Join-Path $env:LOCALAPPDATA 'T212Sync'
$LogFile = Join-Path $LogDir 'sync-log.txt'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

function Write-Log([string]$Message) {
  $line = '{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
  Add-Content -Path $LogFile -Value $line -Encoding UTF8
  if ($Once) { Write-Host $line }
  if ((Get-Item -LiteralPath $LogFile).Length -gt 200KB) {
    $keep = Get-Content -LiteralPath $LogFile -Tail 300
    Set-Content -LiteralPath $LogFile -Value $keep -Encoding UTF8
  }
}

function Find-Git {
  $cmd = Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($cmd) { return $cmd.Source }
  $candidates = @(
    "$env:ProgramFiles\Git\cmd\git.exe",
    "${env:ProgramFiles(x86)}\Git\cmd\git.exe",
    "$env:LOCALAPPDATA\Programs\Git\cmd\git.exe"
  )
  foreach ($c in $candidates) {
    if (Test-Path -LiteralPath $c) { return $c }
  }
  # Git that ships inside GitHub Desktop (its folder name changes with every app update)
  $bundled = Get-ChildItem -Path "$env:LOCALAPPDATA\GitHubDesktop\app-*\resources\app\git\cmd\git.exe" -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
  if ($bundled) { return $bundled.FullName }
  return $null
}

function Invoke-Git([string]$GitExe, [string[]]$GitArgs) {
  $lines = & $GitExe -C $Repo @GitArgs 2>&1 | ForEach-Object {
    if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { "$_" }
  }
  $text = $lines -join ' '
  return [pscustomobject]@{ Code = $LASTEXITCODE; Text = ($text -replace '\s+', ' ').Trim() }
}

function Sync-Once {
  $git = Find-Git
  if (-not $git) {
    Write-Log 'FAIL  git.exe not found. Install Git for Windows (winget install --id Git.Git -e) or GitHub Desktop.'
    return $false
  }
  if (-not (Test-Path -LiteralPath (Join-Path $Repo '.git'))) {
    Write-Log "FAIL  not a git folder: $Repo"
    return $false
  }

  $r = Invoke-Git $git @('fetch', '--quiet', 'origin')
  if ($r.Code -ne 0) {
    Write-Log "FAIL  fetch from GitHub: $($r.Text)"
    return $false
  }

  $before = (Invoke-Git $git @('rev-parse', '--short', 'HEAD')).Text
  $r = Invoke-Git $git @('merge', '--ff-only', 'origin/main')
  if ($r.Code -ne 0) {
    # A file in the folder was edited by hand. Park those edits in "git stash" (nothing is lost), then retry.
    $s = Invoke-Git $git @('stash', 'push', '-m', ('auto-sync ' + (Get-Date -Format 'yyyy-MM-dd HH:mm')))
    $r = Invoke-Git $git @('merge', '--ff-only', 'origin/main')
    if ($r.Code -ne 0) {
      Write-Log "FAIL  update: $($r.Text)"
      return $false
    }
    Write-Log "NOTE  hand edits were saved with git stash before updating: $($s.Text)"
  }

  $after = (Invoke-Git $git @('rev-parse', '--short', 'HEAD')).Text
  if ($before -eq $after) {
    Write-Log "OK    already up to date ($after)"
  } else {
    $files = (Invoke-Git $git @('-c', 'core.quotepath=false', 'diff', '--name-only', $before, $after)).Text
    Write-Log "OK    updated $before -> $after : $files"
  }
  return $true
}

if ($Once) {
  if (Sync-Once) { exit 0 } else { exit 1 }
}

# Background mode: never wait for a hidden password prompt, and run only one copy at a time.
$env:GIT_TERMINAL_PROMPT = '0'
$createdNew = $false
$mutex = [System.Threading.Mutex]::new($false, 'Local\T212ReportsSync', [ref]$createdNew)
if (-not $createdNew) { exit 0 }

Write-Log "START background sync for $Repo (every $IntervalMinutes minutes)"
$failures = 0
$nextRun = Get-Date
while ($true) {
  if ((Get-Date) -ge $nextRun) {
    $ok = $false
    try { $ok = Sync-Once } catch { Write-Log "FAIL  $($_.Exception.Message)" }
    if ($ok) {
      $failures = 0
      $nextRun = (Get-Date).AddMinutes($IntervalMinutes)
    } else {
      $failures++
      $nextRun = (Get-Date).AddMinutes([Math]::Min(2 * $failures, $IntervalMinutes))
    }
  }
  Start-Sleep -Seconds 60
}
