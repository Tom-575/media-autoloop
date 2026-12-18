$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Py = "E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe"
$Uvicorn = "E:\project\OPC\ai_media\services\easel\.venv\Scripts\uvicorn.exe"

Set-Location $RepoRoot
Write-Host "[1/4] Checking Bilibili cookie health..."
& $Py -m media_op.autopilot patrol

Write-Host "[2/4] Checking Feishu Long-Connection endpoint..."
& $Py -m media_op.feishu_ws --check

Write-Host "[3/4] Ensuring Easel Boss Dashboard (18999)..."
$listening = Get-NetTCPConnection -LocalPort 18999 -State Listen -ErrorAction SilentlyContinue
if (-not $listening) {
    Start-Process -FilePath $Uvicorn -ArgumentList "web.app:app --app-dir E:\project\OPC\ai_media\services\easel\src --host 127.0.0.1 --port 18999" -WindowStyle Hidden
    Write-Host "Started Easel Dashboard on http://127.0.0.1:18999/"
} else {
    Write-Host "Easel Dashboard already running on http://127.0.0.1:18999/"
}

Write-Host "[4/5] Ensuring Feishu card callback daemon (18765)..."
$cardListener = Get-NetTCPConnection -LocalPort 18765 -State Listen -ErrorAction SilentlyContinue
if (-not $cardListener) {
    Start-Process -FilePath $Py -ArgumentList "-m","media_op.feishu_daemon","--env",".env" -WorkingDirectory $RepoRoot -WindowStyle Hidden
    Write-Host "Started Feishu card callback daemon on http://127.0.0.1:18765/"
} else {
    Write-Host "Feishu card callback daemon already running on 18765"
}

Write-Host "[5/5] Ensuring login state watcher..."
$loginWatcher = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*media_op.easel_login watch*" }
if (-not $loginWatcher) {
    Start-Process -FilePath $Py -ArgumentList "-m","media_op.easel_login","--env",".env","watch","--interval","3" -WorkingDirectory $RepoRoot -WindowStyle Hidden
    Write-Host "Started login state watcher (DSbot unified reporting)."
} else {
    Write-Host "Login state watcher already running."
}
