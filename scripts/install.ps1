<#
.SYNOPSIS
  Installs Switchboard for the current Windows user. No admin needed.

.DESCRIPTION
  1. Checks Python 3.9+ is installed.
  2. Runs "switchboard.py setup" (config, board folders, local folder, Beacon key, docs).
  3. Creates two scheduled tasks under \Switchboard\ in Task Scheduler, for this user only:
       Switchboard Bridge  - starts at logon, watches the board, rings Agent Beacon
       Switchboard Daily   - every day at 12:45 PM, audit, tidy, then backup
     Both run hidden with pythonw. Logs: %LOCALAPPDATA%\Switchboard\logs\switchboard.log

  Run from the repo folder:
      powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1
  or double-click scripts\install.cmd. Remove with scripts\uninstall.ps1.
#>
param([string]$DailyTime = "12:45")

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$script = Join-Path $repo "switchboard.py"
$taskPath = "\Switchboard\"

$python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
$pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $python -or -not $pythonw) {
    throw "Python 3 not found. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then run this again."
}
& $python -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)"
if ($LASTEXITCODE -ne 0) { throw "Switchboard needs Python 3.9 or newer." }

# The python/pythonw found on PATH is often a WindowsApps alias (Microsoft Store or Python
# install manager). That stub starts the real interpreter as a second process, which looks like
# two bridges. Ask Python where it really lives and use that pythonw.exe for the tasks.
$real = (& $python -c "import sys; print(sys.executable)").Trim()
if ($real -and (Test-Path $real)) {
    $python = $real
    $realw = Join-Path (Split-Path $real -Parent) "pythonw.exe"
    if (Test-Path $realw) { $pythonw = $realw }
}
Write-Output "Using Python at $python"

# Time zone names like America/Chicago need the free tzdata package on Windows (it has no
# time zone database of its own). Install or update it every time so the configured zone works.
Write-Output "Installing the free tzdata package (time zone names for Windows)..."
& $python -m pip install --user --upgrade --quiet --disable-pip-version-check tzdata
& $python -c "import tzdata" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Warning "tzdata could not be installed, so Switchboard will use this PC's clock instead of the configured time zone. Try: $python -m pip install --user tzdata"
}

& $python $script setup
if ($LASTEXITCODE -ne 0) {
    Write-Output "Finish the config file named above, then run this installer again."
    exit 1
}

$me = "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited

$bridgeAction = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`" bridge" -WorkingDirectory $repo
$bridgeTrigger = New-ScheduledTaskTrigger -AtLogOn -User $me
$bridgeSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskPath $taskPath -TaskName "Switchboard Bridge" -Action $bridgeAction `
    -Trigger $bridgeTrigger -Settings $bridgeSettings -Principal $principal -Force `
    -Description "Watches the Switchboard board and rings Agent Beacon for notes to the owner." | Out-Null

$dailyAction = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`" daily" -WorkingDirectory $repo
$dailyTrigger = New-ScheduledTaskTrigger -Daily -At $DailyTime
$dailySettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskPath $taskPath -TaskName "Switchboard Daily" -Action $dailyAction `
    -Trigger $dailyTrigger -Settings $dailySettings -Principal $principal -Force `
    -Description "Switchboard audit, tidy and backup." | Out-Null

Start-ScheduledTask -TaskPath $taskPath -TaskName "Switchboard Bridge"
Write-Output ""
Write-Output "Installed. Two tasks are in Task Scheduler under \Switchboard\:"
Write-Output "  Switchboard Bridge  runs now and at every logon"
Write-Output "  Switchboard Daily   audit + tidy + backup every day at $DailyTime (catches up if the PC was off)"
Write-Output "Check it any time with: python `"$script`" status"
