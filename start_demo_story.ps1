# Demo server for the one-click "sleep-problem" story (demo_story.py).
# Port 8790, Dubai (airport_dxb) profile by default, a FRESH database every start (run\demo_story.db), time x30, real MedGemma + TTS.
# The five live sites (8780-8784) are not touched.
#   .\start_demo_story.ps1            # start (or restart) and open the browser
#   .\start_demo_story.ps1 -Stop      # stop it
[CmdletBinding()]
param([switch]$Stop, [switch]$NoBrowser, [string]$Profile = "airport_dxb")

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$port = 8790
$logDir = Join-Path $root "run\logs"
$db = Join-Path $root "run\demo_story.db"
New-Item -ItemType Directory -Force $logDir | Out-Null

Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$($_.OwningProcess)"
    if ($p -and $p.CommandLine -like "*sleep_pod_server.py*") { Stop-Process -Id $p.ProcessId -Force; Write-Host "stopped demo (pid $($p.ProcessId))" }
}
if ($Stop) { return }
Start-Sleep -Seconds 1
Remove-Item -LiteralPath $db -ErrorAction SilentlyContinue   # every demo starts from the same clean fleet

$python = (Get-Command python -ErrorAction Stop).Source
$log = Join-Path $logDir "$port.log"
$cmd = "cmd.exe /c `"`"$python`" -u sleep_pod_server.py --host 127.0.0.1 --port $port --profile $Profile --story --time-scale 30 --db `"$db`" >> `"$log`" 2>&1`""
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd; CurrentDirectory = $root }
if ($r.ReturnValue -ne 0) { throw "could not start the demo server (WMI rc $($r.ReturnValue))" }

for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 500
    try { $st = Invoke-RestMethod "http://127.0.0.1:$port/api/fleet/state" -TimeoutSec 3; break } catch {}
}
if (-not $st -or -not $st.story) { Write-Host "FAIL demo server did not start in story mode - see $log" -ForegroundColor Red; exit 1 }
Write-Host "OK   demo story at http://127.0.0.1:$port  (language TH/EN/ZH top-right, play button bottom-left; about 4 min)" -ForegroundColor Green
if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$port" }
