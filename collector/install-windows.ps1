# Installs the collector as a Windows scheduled task that starts at boot and
# restarts itself if it ever stops. Run in an *Administrator* PowerShell from this folder:
#     powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
param([ValidateNotNullOrEmpty()][string]$TaskName = "ESP32 Event Collector")

$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $dir

if (-not (Test-Path "$dir\collector.ini")) {
    throw "collector.ini not found. Copy collector.example.ini to collector.ini and fill it in first."
}

# 1. Private Python environment with the two dependencies
if (-not (Test-Path "$dir\.venv\Scripts\python.exe")) {
    py -3 -m venv "$dir\.venv"
}
& "$dir\.venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
& "$dir\.venv\Scripts\python.exe" -m pip install --quiet -r "$dir\requirements.txt"

# 2. One test poll so problems show up now rather than silently later
Write-Host "Running one test poll..."
& "$dir\.venv\Scripts\python.exe" "$dir\collector.py" --once

# 3. Scheduled task: at startup, as SYSTEM, restart every minute on failure, never time out
$action   = New-ScheduledTaskAction -Execute "$dir\.venv\Scripts\python.exe" `
              -Argument "`"$dir\collector.py`"" -WorkingDirectory $dir
$trigger  = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
              -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable `
              -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -RunLevel Highest
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

Write-Host "Installed and started. Log file: $dir\collector.log"
