#requires -Version 5.1
[CmdletBinding()]
param([switch]$SkipDispatcher)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'workbench-common.ps1')

function Start-WorkbenchService($service) {
    $name = $service.Name
    $port = $service.Port
    $work = Join-Path $stateDir $name
    [void][IO.Directory]::CreateDirectory($work)
    if ($name -eq 'frontend') {
        $work = $frontendDir
        $exe = (Get-Command node.exe).Source
        $arguments = @('node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', "$port", '--strictPort')
    } else {
        $exe = Join-Path $stateDir "envs\$($service.Module)\Scripts\python.exe"
        $arguments = @('-m', 'uvicorn', $service.App, '--host', '127.0.0.1', '--port', "$port")
    }
    $process = Start-Process -FilePath $exe -ArgumentList $arguments -WorkingDirectory $work -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logDir "$name.out.log") -RedirectStandardError (Join-Path $logDir "$name.err.log")
    try {
        $record = @{ id = $process.Id; started = $process.StartTime.ToUniversalTime().Ticks.ToString() }
        $path = Get-RecordPath $service
        $record | ConvertTo-Json | Set-Content -LiteralPath "$path.tmp" -Encoding ASCII
        Move-Item -LiteralPath "$path.tmp" -Destination $path -Force
    } catch {
        if (!$process.HasExited) { & taskkill.exe /PID $process.Id /T /F | Out-Null }
        throw
    }
    Write-Host "Starting $name on 127.0.0.1:$port ..."
    return $process
}

$lock = $null
$started = @()
$saved = @{}
$childSettings = @{}
try {
    $lock = Enter-WorkbenchLock
    $missing = @()
    $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    foreach ($service in $services) {
        if (Get-OwnedProcess $service) {
            if (!(Test-ServiceHealth $service)) { throw "$($service.Name) is already running but unhealthy. Check $logDir and use stop-all.cmd before retrying." }
        } elseif ($listeners.Port -contains $service.Port) {
            throw "Port $($service.Port) is already in use. Its owner was left running."
        } else { $missing += $service }
    }
    if ($missing.Count) {
        Install-WorkbenchDependencies -withPython ([bool]($missing | Where-Object { $_.Module })) -withFrontend ([bool]($missing | Where-Object { $_.Name -eq 'frontend' }))
        [void][IO.Directory]::CreateDirectory($logDir)
        # Each API starts in its own data directory, without the delivery's .env or historical tasks.
        $childSettings = @{
            SECURITY_AGENT_DEMO_MODE = 'true'
            SECURITY_AGENT_PENETRATION_BASE_URL = 'http://127.0.0.1:0'
            SECMIND_MODEL_MODE = 'offline'
            SECMIND_RUNTIME_PROFILE = 'offline-ci'
            SECMIND_UNSAFE_DEVELOPMENT_TOOLS = 'true'
            VITE_DEV_BACKEND_TARGET = 'http://127.0.0.1:8001'
        }
        foreach ($item in @(Get-ChildItem Env: | Where-Object { $_.Name -match '^(SECURITY_AGENT_|SECMIND_)' -or $childSettings.ContainsKey($_.Name) })) {
            $saved[$item.Name] = $item.Value
            [Environment]::SetEnvironmentVariable($item.Name, $null, 'Process')
        }
        foreach ($key in $childSettings.Keys) { [Environment]::SetEnvironmentVariable($key, $childSettings[$key], 'Process') }
        foreach ($service in $missing) {
            $process = Start-WorkbenchService $service
            $started += $service
            $deadline = [DateTime]::UtcNow.AddSeconds(150)
            do {
                if ($process.HasExited) { throw "$($service.Name) exited ($($process.ExitCode)). See $logDir\$($service.Name).err.log" }
                if (Test-ServiceHealth $service) { break }
                if ([DateTime]::UtcNow -ge $deadline) { throw "$($service.Name) did not become healthy. See $logDir\$($service.Name).err.log" }
                Start-Sleep -Milliseconds 500
            } while ($true)
        }
    }
    $proxy = Invoke-RestMethod 'http://127.0.0.1:5173/health' -TimeoutSec 5
    if ($proxy.status -ne 'ok' -or $null -eq $proxy.demo_mode) { throw 'Frontend proxy did not reach the platform API.' }
    Write-Host 'Workbench ready: http://127.0.0.1:5173/' -ForegroundColor Green
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    [array]::Reverse($started)
    foreach ($service in $started) { Stop-OwnedService $service }
    exit 1
} finally {
    if ($childSettings -is [hashtable]) {
        foreach ($key in $childSettings.Keys) { [Environment]::SetEnvironmentVariable($key, $null, 'Process') }
    }
    foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key], 'Process') }
    if ($lock) { $lock.Dispose() }
}
