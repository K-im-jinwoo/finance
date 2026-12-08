param([Parameter(Mandatory=$true)][string]$Python)
$ErrorActionPreference = 'Stop'
$versionOutput = & $Python -c 'import sys; print(sys.version.split()[0]); raise SystemExit(0 if sys.version_info >= (3, 12) else 1)'
if ($LASTEXITCODE -ne 0) { throw "Python 3.12+ is required. Found: $versionOutput" }

$isWindowsHost = $PSVersionTable.PSEdition -eq 'Desktop' -or $IsWindows
$powerShellCommand = if ($isWindowsHost) { 'powershell.exe' } else { 'pwsh' }
$npmCommand = if ($isWindowsHost) { 'npm.cmd' } else { 'npm' }
$vitePath = if ($isWindowsHost) { 'node_modules/.bin/vite.cmd' } else { 'node_modules/.bin/vite' }
$taskRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $taskRoot
$taskPreviousBytecode = $env:PYTHONDONTWRITEBYTECODE
$taskPreviousStockPython = $env:STOCK_PYTHON
try {
    $env:PYTHONDONTWRITEBYTECODE = '1'
    Push-Location -LiteralPath (Join-Path $taskRoot 'dashboard')
    try {
        if (-not (Test-Path -LiteralPath $vitePath)) {
            & $npmCommand ci --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw 'Dashboard dependency installation failed.' }
        }
        & $npmCommand run typecheck
        if ($LASTEXITCODE -ne 0) { throw 'Dashboard TypeScript validation failed.' }
        & $npmCommand test
        if ($LASTEXITCODE -ne 0) { throw 'Dashboard Vitest verification failed.' }
        & $npmCommand run build
        if ($LASTEXITCODE -ne 0) { throw 'Dashboard Vite build failed.' }
    }
    finally {
        Pop-Location
    }
    & $Python scripts/verify_engine_integration.py
    if ($LASTEXITCODE -ne 0) { throw 'Canonical engine comparison failed.' }
    & $Python scripts/verify_local.py
    if ($LASTEXITCODE -ne 0) { throw 'Local Python verification failed.' }
    & $powerShellCommand -NoProfile -ExecutionPolicy Bypass -File scripts/verify-auth-input.ps1 -Python $Python
    if ($LASTEXITCODE -ne 0) { throw 'PowerShell credential input verification failed.' }
    & node --check web/app.js
    if ($LASTEXITCODE -ne 0) { throw 'Dashboard JavaScript syntax failed.' }
    & node --check web/live.js
    if ($LASTEXITCODE -ne 0) { throw 'Hermes dashboard JavaScript syntax failed.' }
    $env:STOCK_PYTHON = $Python
    & $powerShellCommand -NoProfile -ExecutionPolicy Bypass -File engine/scripts/verify.ps1
    if ($LASTEXITCODE -ne 0) { throw 'Stock engine verification failed.' }
    & git -c "safe.directory=$taskRoot" diff --check
    if ($LASTEXITCODE -ne 0) { throw 'Git whitespace check failed.' }
    Write-Output 'Finance verification passed: dashboard and canonical stock engine. Actual three-year dataset, external mobile access and Telegram delivery are unverified.'
}
finally {
    $env:PYTHONDONTWRITEBYTECODE = $taskPreviousBytecode
    $env:STOCK_PYTHON = $taskPreviousStockPython
    Pop-Location
}

