[CmdletBinding()]
param(
    [string]$Port = "COM4",
    [switch]$OpenBrowser
)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$observability = Join-Path $root "observability"
$envFile = Join-Path $observability ".env"
$logDir = Join-Path $root "run"
$stdoutLog = Join-Path $logDir "unified_bridge.out.log"
$stderrLog = Join-Path $logDir "unified_bridge.err.log"
$bridgePath = Join-Path $root "unified_bridge.py"

if (-not (Test-Path -LiteralPath $envFile)) {
    throw "Missing $envFile. Copy observability/.env.example to observability/.env and fill its values."
}

$docker = Get-Command docker -ErrorAction Stop
$python = Get-Command python -ErrorAction Stop

Push-Location $observability
try {
    & $docker.Source compose --env-file .env -f docker-compose.yml up -d
    if ($LASTEXITCODE -ne 0) {
        throw "Docker Compose did not start successfully."
    }
}
finally {
    Pop-Location
}

# Telegram allows one getUpdates poller per bot. Stop only old local copies of
# this exact bridge before creating one fresh process.
$oldBridges = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Where-Object { $_.CommandLine -match [regex]::Escape($bridgePath) }
foreach ($bridge in $oldBridges) {
    Stop-Process -Id $bridge.ProcessId -Force
}

New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$cfg = Get-Content -LiteralPath $envFile | ConvertFrom-StringData
$arguments = @(
    "`"$(Join-Path $root 'unified_bridge.py')`"",
    "--port", $Port,
    "--http-port", "8765",
    "--influx-url", "http://127.0.0.1:8086",
    "--influx-token", $cfg.INFLUX_TOKEN,
    "--influx-org", $cfg.INFLUX_ORG,
    "--influx-bucket", $cfg.INFLUX_BUCKET,
    # Supplying connection settings alone does not start the optional writer.
    "--influx-enabled"
)

$bridge = Start-Process -FilePath $python.Source -ArgumentList $arguments -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog -PassThru
$startup = [System.Diagnostics.Stopwatch]::StartNew()
$ready = $false
$lastFailure = "Waiting for a live board state."
while ($startup.Elapsed.TotalSeconds -lt 20) {
    $bridge.Refresh()
    if ($bridge.HasExited) {
        throw "Bridge exited with code $($bridge.ExitCode). Check $stderrLog."
    }
    try {
        $state = Invoke-RestMethod -TimeoutSec 2 "http://127.0.0.1:8765/api/state"
        if ($state.on_device -and $state.samples -gt 0) {
            $ready = $true
            break
        }
    }
    catch {
        $lastFailure = $_.Exception.Message
    }
    Start-Sleep -Milliseconds 250
}
if (-not $ready) {
    throw "Bridge PID $($bridge.Id) did not provide a live board state within 20 s. Check $stderrLog. $lastFailure"
}

Write-Host "System ready: ESP32 bridge PID $($bridge.Id)"
Write-Host "Dashboard: http://127.0.0.1:8765"
Write-Host "Grafana:   http://127.0.0.1:3000"
Write-Host "Bridge log: $stdoutLog"

if ($OpenBrowser) {
    Start-Process "http://127.0.0.1:8765"
    Start-Process "http://127.0.0.1:3000"
}
