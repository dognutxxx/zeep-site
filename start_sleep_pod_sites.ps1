# Start (or restart) all five ZEEP sleep-pod consoles, detached from this terminal, then health-check them.
#   .\start_sleep_pod_sites.ps1            # demo (simulated people)
#   .\start_sleep_pod_sites.ps1 -NoDemo    # real site: no simulated people, revenue starts at 0
#   .\start_sleep_pod_sites.ps1 -Stop      # stop all five
# Logs: run\logs\<port>.log. Processes are created through WMI, so closing VS Code or a Claude session
# does not take them down (child processes of an editor terminal die with it).
[CmdletBinding()]
param([switch]$NoDemo, [switch]$Stop)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$logDir = Join-Path $root "run\logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$python = (Get-Command python -ErrorAction Stop).Source
$sites = @(
    @{ Port = 8780; Profile = "airport" },
    @{ Port = 8781; Profile = "corporate_nap" },
    @{ Port = 8782; Profile = "security_shift" },
    @{ Port = 8783; Profile = "beauty_clinic" },
    @{ Port = 8784; Profile = "home" }
)

# stop whatever is listening on our ports (only python sleep_pod_server processes)
foreach ($s in $sites) {
    Get-NetTCPConnection -LocalPort $s.Port -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$($_.OwningProcess)"
        if ($p -and $p.CommandLine -like "*sleep_pod_server.py*") {
            Stop-Process -Id $p.ProcessId -Force
            Write-Host "stopped $($s.Port) (pid $($p.ProcessId))"
        }
    }
}
if ($Stop) { return }
Start-Sleep -Seconds 1

$extra = if ($NoDemo) { " --no-demo" } else { "" }
foreach ($s in $sites) {
    $log = Join-Path $logDir "$($s.Port).log"
    $cmd = "cmd.exe /c `"`"$python`" -u sleep_pod_server.py --host 127.0.0.1 --port $($s.Port) --profile $($s.Profile)$extra >> `"$log`" 2>&1`""
    $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd; CurrentDirectory = $root }
    if ($r.ReturnValue -ne 0) { throw "could not start $($s.Profile) (WMI rc $($r.ReturnValue))" }
}

$failed = 0
foreach ($s in $sites) {
    $ok = $false
    for ($i = 0; $i -lt 30 -and -not $ok; $i++) {
        Start-Sleep -Milliseconds 500
        try { $st = Invoke-RestMethod "http://127.0.0.1:$($s.Port)/api/fleet/state" -TimeoutSec 3; $ok = $true } catch {}
    }
    if ($ok) { Write-Host ("OK   {0} {1,-15} pods={2} demo={3}" -f $s.Port, $s.Profile, $st.pods.Count, $st.demo) -ForegroundColor Green }
    else { $failed++; Write-Host "FAIL $($s.Port) $($s.Profile) - see $logDir\$($s.Port).log" -ForegroundColor Red }
}
if ($failed) { exit 1 }
