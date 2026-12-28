# Called after loading the host's configuration, before importing any app code.
function Select-DashboardRuntime {
    param([string]$Root, [string]$Interpreter)
    $store = Join-Path $Root ".dashboard-releases"
    if (-not (Test-Path -LiteralPath (Join-Path $store "active.json"))) {
        return $Root
    }
    $version = & $Interpreter -I -B (Join-Path $Root "scripts\dashboard_release.py") resolve
    if ($LASTEXITCODE -ne 0 -or $version -notmatch '^[a-f0-9]{20}$') {
        throw "Dashboard package verification failed. Check the manifest or select the previous release."
    }
    $env:DASHBOARD_RELEASE_ID = $version
    $env:DASHBOARD_STATE_ROOT = $Root
    if (-not $env:DASHBOARD_USAGE_DB_PATH) {
        $env:DASHBOARD_USAGE_DB_PATH = Join-Path $Root "data\page_usage.sqlite3"
    }
    $env:PYTHONDONTWRITEBYTECODE = "1"
    $env:PYTHONNOUSERSITE = "1"
    $env:PYTHONPATH = ""
    return (Join-Path $store $version)
}

# A test worktree or another application may already own a port. Only the
# same project's uvicorn instance is eligible for replacement.
function Stop-DashboardListener {
    param([int]$Port, [string]$Interpreter)
    $listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    $owners = @()
    foreach ($listener in $listeners) {
        $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
        $exe = [regex]::Escape($Interpreter)
        $pattern = '^\s*"?' + $exe + '"?\s+-m\s+uvicorn\s+app\.main:app\s+.*--port\s+' + $Port + '(\s|$)'
        if (-not [System.IO.Path]::IsPathRooted($Interpreter) -or $owner.CommandLine -notmatch $pattern) {
            throw "Port $Port is in use by another service. No process was stopped."
        }
        $owners += $listener.OwningProcess
    }
    foreach ($processId in ($owners | Select-Object -Unique)) {
        Stop-Process -Id $processId -Force
    }
}
