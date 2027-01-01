#requires -Version 5.1
# Shared state for the three local workbench services.
$stateDir = Join-Path $PSScriptRoot '_runtime\workbench'
$logDir = Join-Path $stateDir 'logs'
$frontendDir = Join-Path $PSScriptRoot 'an\frontend'
$services = @(
    @{ Name = 'audit'; Port = 8002; Module = 'secmind'; App = 'secmind.api:app'; Probe = '/health/live' }
    @{ Name = 'api'; Port = 8001; Module = 'an'; App = 'security_agent.api:app'; Probe = '/health' }
    @{ Name = 'frontend'; Port = 5173; Probe = '/' }
)

function Enter-WorkbenchLock {
    [void][IO.Directory]::CreateDirectory($stateDir)
    try {
        return [IO.File]::Open((Join-Path $stateDir 'operation.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    } catch [IO.IOException] {
        throw 'Another workbench operation is in progress. Retry when it finishes.'
    }
}

function Install-WorkbenchDependencies([bool]$withPython, [bool]$withFrontend) {
    if ($withPython) {
        $uv = (Get-Command uv.exe -ErrorAction SilentlyContinue).Source
        if (-not $uv) { $uv = Join-Path $env:USERPROFILE '.local\bin\uv.exe' }
        if (-not (Test-Path -LiteralPath $uv)) { throw 'Install uv as described in README.md.' }
        & $uv python install 3.13 --no-bin --no-registry
        if ($LASTEXITCODE -ne 0) { throw 'uv could not prepare Python 3.13.' }
        $interpreter = & $uv python find --no-project --managed-python 3.13
        if ($LASTEXITCODE -ne 0 -or !$interpreter) { throw 'The managed Python 3.13 interpreter is unavailable.' }
        $previousEnvironment = $env:UV_PROJECT_ENVIRONMENT
        try {
            foreach ($service in $services | Where-Object { $_.Module }) {
                $env:UV_PROJECT_ENVIRONMENT = Join-Path $stateDir "envs\$($service.Module)"
                & $uv sync --project (Join-Path $PSScriptRoot $service.Module) --python $interpreter --locked
                if ($LASTEXITCODE -ne 0) { throw "uv sync failed for $($service.Module) (exit $LASTEXITCODE)." }
            }
        } finally {
            $env:UV_PROJECT_ENVIRONMENT = $previousEnvironment
        }
    }
    if ($withFrontend) {
        $node = (Get-Command node.exe -ErrorAction Stop).Source
        $npm = (Get-Command npm.cmd -ErrorAction Stop).Source
        $version = [version]((& $node --version).TrimStart('v'))
        if (!(($version.Major -eq 20 -and $version.Minor -ge 19) -or $version -ge [version]'22.12')) {
            throw "Node $version cannot run this Vite version. Install Node.js 22.12+."
        }
        $stamp = Join-Path $stateDir 'frontend-dependencies.txt'
        $fingerprint = @($version.ToString(); foreach ($name in 'package.json','package-lock.json') {
            (Get-FileHash -LiteralPath (Join-Path $frontendDir $name)).Hash
        }) -join '|'
        $vite = Join-Path $frontendDir 'node_modules\vite\bin\vite.js'
        if ((Test-Path $vite) -and (Test-Path $stamp) -and ((Get-Content $stamp -Raw).Trim() -eq $fingerprint)) { return }
        Push-Location -LiteralPath $frontendDir
        try {
            & $npm ci --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw "npm ci failed (exit $LASTEXITCODE)." }
            Set-Content -LiteralPath $stamp -Value $fingerprint -Encoding ASCII
        } finally { Pop-Location }
    }
}

function Get-RecordPath($service) { Join-Path $stateDir "$($service.Name).json" }

function Get-OwnedProcess($service) {
    $path = Get-RecordPath $service
    if (!(Test-Path -LiteralPath $path)) { return }
    $record = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
    $process = Get-Process -Id $record.id -ErrorAction SilentlyContinue
    if ($process -and $process.StartTime.ToUniversalTime().Ticks.ToString() -eq $record.started) { return $process }
}

function Stop-OwnedService($service) {
    $process = Get-OwnedProcess $service
    if ($process) {
        # Python's Windows venv launcher and Vite may have child processes.
        & taskkill.exe /PID $process.Id /T /F | Out-Null
        if ($LASTEXITCODE -ne 0 -and !( $process.HasExited )) { throw "Could not stop $($service.Name)." }
    }
    $path = Get-RecordPath $service
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path }
}

function Test-ServiceHealth($service) {
    try {
        $response = Invoke-WebRequest "http://127.0.0.1:$($service.Port)$($service.Probe)" -UseBasicParsing -TimeoutSec 3
        if ($service.Name -eq 'frontend') { return ($response.Content -match 'id="root"') }
        return (($response.Content | ConvertFrom-Json).status -eq 'ok')
    } catch { return $false }
}
