param(
    [ValidateSet('Start', 'Stop', 'Status', 'Check')]
    [string]$Action = 'Status',
    [ValidateRange(1, 65535)]
    [int]$Port = 8766,
    [string]$Database,
    [ValidatePattern('^[A-Za-z0-9/:,._-]*$')]
    [string]$Symbols,
    [switch]$NoNotifications
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$RuntimeDir = Join-Path $Root '.setup\local-runtime'
$StateFile = Join-Path $RuntimeDir 'state.json'
$ControlFile = Join-Path $RuntimeDir 'control.txt'

function Read-State {
    if (Test-Path -LiteralPath $StateFile) {
        return Get-Content -LiteralPath $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json
    }
    return $null
}

function Get-OwnedProcess($State) {
    if ($null -eq $State) { return $null }
    $child = Get-Process -Id $State.pid -ErrorAction SilentlyContinue
    if ($null -eq $child) { return $null }
    $recordedStart = [DateTime]::Parse($State.start_time_utc).ToUniversalTime()
    if ($child.StartTime.ToUniversalTime().Ticks -ne $recordedStart.Ticks) { return $null }
    return $child
}

function Get-WebHealth($State) {
    try {
        return Invoke-RestMethod -Uri ($State.url + '/api/v1/health') -TimeoutSec 2
    }
    catch { return $null }
}

function Show-Status($State) {
    $child = Get-OwnedProcess $State
    $health = if ($null -ne $child) { Get-WebHealth $State } else { $null }
    [PSCustomObject]@{
        Running = ($null -ne $child)
        PID = if ($null -ne $child) { $child.Id } else { $null }
        URL = if ($null -ne $State) { $State.url } else { $null }
        WebDatabaseHealth = if ($null -ne $health) { $health.status } else { 'unavailable' }
        Version = if ($null -ne $health) { $health.app_version } else { $null }
        ScannerProgress = 'not verified by this status check'
        NotificationsSuppressed = if (($null -ne $State) -and ($null -ne $State.PSObject.Properties['no_notifications'])) {
            $State.no_notifications
        } else { $null }
        StdoutLog = if ($null -ne $State) { $State.stdout_log } else { $null }
        StderrLog = if ($null -ne $State) { $State.stderr_log } else { $null }
    } | Format-List
}

function Start-System {
    $state = Read-State
    if ($null -ne (Get-OwnedProcess $state)) {
        Write-Output '[OK] System is already running.'
        Show-Status $state
        return
    }
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
    try { $listener.Start() } finally { $listener.Stop() }
    New-Item -ItemType Directory -Path $RuntimeDir -Force | Out-Null
    Set-Content -LiteralPath $ControlFile -Value 'run' -Encoding UTF8
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $stdoutLog = Join-Path $RuntimeDir ("stdout-$stamp.log")
    $stderrLog = Join-Path $RuntimeDir ("stderr-$stamp.log")
    $launchArguments = @('-X', 'utf8', '-u', '-m', 'ops.local_system', '--port', "$Port",
        '--control-file', ('"' + $ControlFile + '"'),
        '--stdout-log', ('"' + $stdoutLog + '"'), '--stderr-log', ('"' + $stderrLog + '"'))
    if ($Symbols) { $launchArguments += @('--symbols', $Symbols) }
    $child = Start-Process -FilePath $Python -WorkingDirectory $Root -WindowStyle Hidden `
        -ArgumentList $launchArguments -PassThru
    $child.Refresh()
    if ($child.HasExited) { throw "Child exited before startup. Inspect $stderrLog" }
    $state = [PSCustomObject]@{
        pid = $child.Id
        start_time_utc = $child.StartTime.ToUniversalTime().ToString('o')
        url = "http://127.0.0.1:$Port"
        stdout_log = $stdoutLog
        stderr_log = $stderrLog
        no_notifications = ($env:NTFY_ENABLED -eq 'false')
        symbols = $Symbols
    }
    $state | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $StateFile -Encoding UTF8
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ($null -eq (Get-OwnedProcess $state)) { throw "Startup failed. Inspect $stderrLog" }
        $health = Get-WebHealth $state
        if (($null -ne $health) -and ($health.status -eq 'ok')) {
            Write-Output '[OK] System started with the configuration inherited by this process.'
            Show-Status $state
            return
        }
        Start-Sleep -Seconds 1
    }
    throw "Process is running but dashboard startup has not been verified. Inspect $stderrLog"
}

function Stop-System {
    $state = Read-State
    if ($null -eq (Get-OwnedProcess $state)) {
        Write-Output '[OK] No managed process is running.'
        return
    }
    Set-Content -LiteralPath $ControlFile -Value 'stop' -Encoding UTF8
    $deadline = [DateTime]::UtcNow.AddSeconds(120)
    while (($null -ne (Get-OwnedProcess $state)) -and ([DateTime]::UtcNow -lt $deadline)) {
        Start-Sleep -Seconds 1
    }
    if ($null -ne (Get-OwnedProcess $state)) {
        throw 'Cooperative shutdown timed out; process retained. Inspect the logs.'
    }
    Write-Output '[OK] System stopped.'
}

function Check-System {
    & $Python -X utf8 -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'Installed dependency check failed.' }
    $code = @'
import importlib, json, os
for name in ('ccxt.async_support', 'aiohttp', 'numpy', 'pandas', 'pandas_ta_classic', 'lightgbm', 'xgboost', 'sklearn', 'dotenv', 'loguru', 'packaging'):
    importlib.import_module(name)
from app_version import APP_VERSION
from config import LEARNING, LIVE_PRICES, PAPER_PORTFOLIO
from config.execution import EXECUTION
from config.observability import DERIVATIVE_OBSERVER, TAPE
from config.performance import PERFORMANCE
print(json.dumps(dict(version=APP_VERSION, database=LEARNING.database_path, trading_mode=EXECUTION.trading_mode, paper_enabled=PAPER_PORTFOLIO.enabled, live_prices=LIVE_PRICES.enabled, derivative_observer=DERIVATIVE_OBSERVER.enabled, execution_tape=TAPE.enabled, quote_max_age_ms=EXECUTION.quote_max_age_ms, exit_quote_max_age_ms=EXECUTION.exit_quote_max_age_ms, ta_workers=PERFORMANCE.ta_workers, training_threads=PERFORMANCE.training_threads), indent=2))
'@
    & $Python -X utf8 -c $code
    if ($LASTEXITCODE -ne 0) { throw 'Configuration or dependency import check failed.' }
}

$savedDatabase = $env:LEARNING_DB_PATH
$savedNotifications = $env:NTFY_ENABLED
Push-Location -LiteralPath $Root
try {
    if (($Action -in @('Start', 'Check')) -and (-not (Test-Path -LiteralPath $Python))) {
        throw 'Missing .venv. Install requirements first.'
    }
    if ($Database) {
        $databasePath = if ([System.IO.Path]::IsPathRooted($Database)) { $Database } else { Join-Path $Root $Database }
        $env:LEARNING_DB_PATH = [System.IO.Path]::GetFullPath($databasePath)
    }
    if ($NoNotifications) { $env:NTFY_ENABLED = 'false' }
    switch ($Action) {
        'Start' { Start-System }
        'Stop' { Stop-System }
        'Status' { Show-Status (Read-State) }
        'Check' { Check-System }
    }
}
catch {
    Write-Error -Message $_.Exception.Message -ErrorAction Continue
    exit 1
}
finally {
    $env:LEARNING_DB_PATH = $savedDatabase
    $env:NTFY_ENABLED = $savedNotifications
    Pop-Location
}
