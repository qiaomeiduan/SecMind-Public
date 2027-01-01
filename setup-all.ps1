#requires -Version 5.1
[CmdletBinding()]
param([switch]$SkipVenv, [switch]$SkipFrontend, [switch]$Quiet)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'workbench-common.ps1')
$lock = $null
try {
    $lock = Enter-WorkbenchLock
    Install-WorkbenchDependencies -withPython (!$SkipVenv) -withFrontend (!$SkipFrontend)
    if (!$Quiet) { Write-Host 'Workbench dependency check completed.' }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
} finally { if ($lock) { $lock.Dispose() } }
