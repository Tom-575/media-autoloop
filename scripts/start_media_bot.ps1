$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Py = "E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe"
$Uvicorn = "E:\project\OPC\ai_media\services\easel\.venv\Scripts\uvicorn.exe"

Set-Location $RepoRoot
Write-Host "[1/3] Checking Bilibili cookie health..."
& $Py -m media_op.autopilot patrol

Write-Host "[2/3] Checking Feishu Long-Connection endpoint..."
& $Py -m media_op.feishu_ws --check

Write-Host "[3/3] Ensuring Easel Boss Dashboard (18999)..."
$listening = Get-NetTCPConnection -LocalPort 18999 -State Listen -ErrorAction SilentlyContinue
if (-not $listening) {
    Start-Process -FilePath $Uvicorn -ArgumentList "web.app:app --app-dir E:\project\OPC\ai_media\services\easel\src --host 127.0.0.1 --port 18999" -WindowStyle Hidden
    Write-Host "Started Easel Dashboard on http://127.0.0.1:18999/"
} else {
    Write-Host "Easel Dashboard already running on http://127.0.0.1:18999/"
}
