$ErrorActionPreference = "Stop"

. "$PSScriptRoot\dashboard_env.ps1"

# Keep the test server off the application port. A local override may change
# the host, database, or port after the shared environment has loaded.
. "$PSScriptRoot\dashboard_runtime.ps1"
$ApplicationPort = [int]$env:DASHBOARD_PORT
$env:DASHBOARD_RELEASE_ID = ""
$env:DASHBOARD_STATE_ROOT = ""
$env:DASHBOARD_USAGE_DB_PATH = Join-Path (Get-DashboardProjectRoot) "data\page_usage_test.sqlite3"
$env:DASHBOARD_PORT = "8001"
$TestEnvScript = Join-Path $PSScriptRoot "dashboard_env.test.ps1"
if (Test-Path -LiteralPath $TestEnvScript) {
    . $TestEnvScript
}

$ProjectRoot = Get-DashboardProjectRoot
$PythonExe = Get-DashboardPython
$HostAddress = $env:DASHBOARD_HOST
$Port = [int]$env:DASHBOARD_PORT

if ($Port -eq $ApplicationPort) {
    throw "The test server cannot use the application port $ApplicationPort."
}
Set-Location $ProjectRoot

Stop-DashboardListener -Port $Port -Interpreter $PythonExe

Write-Host "Starting TEST dashboard web server on http://$HostAddress`:$Port"
Write-Host "Project root: $ProjectRoot"
& $PythonExe -m uvicorn app.main:app --host $HostAddress --port $Port
