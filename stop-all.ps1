#requires -Version 5.1
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'workbench-common.ps1')
$lock = $null
try {
    $lock = Enter-WorkbenchLock
    [array]::Reverse($services)
    foreach ($service in $services) { Stop-OwnedService $service }
    Write-Host 'Workbench stopped.'
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
} finally { if ($lock) { $lock.Dispose() } }
