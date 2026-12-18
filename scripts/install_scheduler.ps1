param(
    [string]$PythonExe = "",
    [string]$RepoDir = "E:\project\OPC\media_operation",
    [int]$IntervalMinutes = 15,
    [string]$TaskName = "MediaOpScheduler",
    [switch]$Unregister,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if ($Unregister) {
    schtasks /Delete /TN $TaskName /F
    exit $LASTEXITCODE
}

if (-not $PythonExe) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $PythonExe = $cmd.Source }
}
if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    $fallback = "E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe"
    if (Test-Path $fallback) { $PythonExe = $fallback }
}
if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    throw "Python executable not found; pass -PythonExe"
}

$logDir = Join-Path $RepoDir "test-artifacts\harvest\scheduler"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir "tick.log"
$runnerPath = Join-Path $RepoDir "scripts\run_scheduler_tick.cmd"
$runnerBody = @"
@echo off
cd /d "$RepoDir"
"$PythonExe" -m media_op.scheduler tick >> "$logFile" 2>&1
"@
if ($DryRun) {
    Write-Output "runner: $runnerPath"
    Write-Output $runnerBody
    Write-Output "schtasks /Create /TN `"$TaskName`" /TR `"$runnerPath`" /SC MINUTE /MO $IntervalMinutes /F"
    exit 0
}
Set-Content -Path $runnerPath -Value $runnerBody -Encoding ASCII
schtasks /Create /TN $TaskName /TR $runnerPath /SC MINUTE /MO $IntervalMinutes /F
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
schtasks /Query /TN $TaskName /FO LIST
exit $LASTEXITCODE
