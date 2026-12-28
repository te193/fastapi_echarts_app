$ErrorActionPreference = "Stop"

. "$PSScriptRoot\dashboard_env.ps1"

$ProjectRoot = Get-DashboardProjectRoot
$PythonExe = Get-DashboardPython
. "$PSScriptRoot\dashboard_runtime.ps1"
$ProjectRoot = Select-DashboardRuntime -Root $ProjectRoot -Interpreter $PythonExe
$HostAddress = $env:DASHBOARD_HOST
$Port = [int]$env:DASHBOARD_PORT

Set-Location $ProjectRoot
if ($env:DASHBOARD_RELEASE_ID) {
    & $PythonExe -B -c "from app.main import app"
    if ($LASTEXITCODE -ne 0) { throw "Dashboard startup check failed. No process was stopped." }
}

Stop-DashboardListener -Port $Port -Interpreter $PythonExe

Write-Host "Starting dashboard web server on http://$HostAddress`:$Port"
& $PythonExe -m uvicorn app.main:app --host $HostAddress --port $Port
