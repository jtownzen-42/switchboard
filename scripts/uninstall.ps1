<#
.SYNOPSIS
  Removes Switchboard's two scheduled tasks. Leaves the board, config, key, logs and backups alone.

      powershell -NoProfile -ExecutionPolicy Bypass -File scripts\uninstall.ps1
#>
$ErrorActionPreference = "Stop"
foreach ($name in "Switchboard Bridge", "Switchboard Daily") {
    $task = Get-ScheduledTask -TaskPath "\Switchboard\" -TaskName $name -ErrorAction SilentlyContinue
    if ($task) {
        Stop-ScheduledTask -TaskPath "\Switchboard\" -TaskName $name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskPath "\Switchboard\" -TaskName $name -Confirm:$false
        Write-Output "Removed $name"
    } else {
        Write-Output "$name was not installed"
    }
}
Write-Output "Your board, config, Beacon key, logs and backups were not touched."
