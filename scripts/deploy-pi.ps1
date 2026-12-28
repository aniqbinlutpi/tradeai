<#
Deploy the bots to a Raspberry Pi (or any Linux server) over Tailscale, then
start them with Docker.

First time (moves running trades from this PC):
  powershell -ExecutionPolicy Bypass -File scripts\deploy-pi.ps1 -PiHost <pi-name> -User <pi-user> -WithDb

Strategy/config/dashboard updates only (the databases on the Pi are not touched):
  powershell -ExecutionPolicy Bypass -File scripts\deploy-pi.ps1 -PiHost <pi-name> -User <pi-user>

-WithDb  : stop the bots on this PC and copy the trades (sqlite) to the Pi. Existing databases on the Pi are OVERWRITTEN.
-StageOnly : only prepare the files (no ssh), for inspection.
ssh/scp will ask for the Pi's password (unless Tailscale SSH or an SSH key is set up).
#>
param(
    [string]$PiHost = "raspberrypi",
    [string]$User,
    [string]$RemoteDir = "fiboniq",
    [switch]$WithDb,
    [switch]$StageOnly
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $StageOnly -and -not $User) { throw "Pass -User <user name on the Pi>" }

# --- 1. Stop the bots on the PC (only when moving databases, so trades do not run in two places)
if ($WithDb -and -not $StageOnly) {
    $procs = Get-CimInstance Win32_Process -Filter "Name='freqtrade.exe'" |
        Where-Object { $_.CommandLine -match ' trade ' -and $_.CommandLine -match 'config\.futures\.json' }
    foreach ($p in $procs) {
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)"
        Stop-Process -Id $p.ProcessId -Force -Confirm:$false
        if ($parent -and $parent.Name -eq 'powershell.exe' -and $parent.CommandLine -match '(fiboniq-|swing-1h)') {
            Stop-Process -Id $parent.ProcessId -Force -Confirm:$false
        }
        Write-Host "PC bot stopped (PID $($p.ProcessId))"
    }
    Start-Sleep -Seconds 2
}

# --- 2. Prepare the files
$stage = Join-Path $env:TEMP "fiboniq-deploy"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force -Confirm:$false }
$dirs = "docker", "dashboard", "user_data\strategies", "user_data\db"
foreach ($d in $dirs) { New-Item -ItemType Directory -Force (Join-Path $stage $d) | Out-Null }

$files = "docker-compose.yml", ".dockerignore", "docker\Dockerfile", "docker\pi-setup.sh",
         "dashboard\positions.html", "config.futures.json", "config.private.json",
         "config.fiboniq-3m.json", "config.fiboniq-5m.json", "config.fiboniq-15m.json"
foreach ($f in $files) { Copy-Item (Join-Path $root $f) (Join-Path $stage $f) }
Copy-Item (Join-Path $root "user_data\strategies\*.py") (Join-Path $stage "user_data\strategies")

# CORS: addresses the browser uses to open http://<Pi>:8080
$origins = @("http://${PiHost}:8080")
try {
    $ts = & tailscale status --json | ConvertFrom-Json
    foreach ($peer in $ts.Peer.PSObject.Properties.Value) {
        if ($peer.HostName -eq $PiHost) {
            $origins += "http://$($peer.DNSName.TrimEnd('.')):8080"
            foreach ($ip in $peer.TailscaleIPs) { if ($ip -notmatch ':') { $origins += "http://${ip}:8080" } }
        }
    }
} catch { Write-Host "tailscale not available; CORS uses the host name only" }
# Server-only config: listen on all interfaces inside the container + CORS. Ports come from each bot's config (8080 for swing-1h).
$serverCfg = [ordered]@{ api_server = [ordered]@{ listen_ip_address = "0.0.0.0"; CORS_origins = @($origins | Select-Object -Unique) } }
[IO.File]::WriteAllText((Join-Path $stage "config.server.json"), ($serverCfg | ConvertTo-Json -Depth 4) + "`n")

if ($WithDb) {
    # Copy databases with sqlite backup (includes data in the -wal files).
    $map = [ordered]@{
        "tradesv3.dryrun.sqlite"            = "swing-1h.sqlite"
        "tradesv3.dca5m.dryrun.sqlite"      = "fiboniq-5m.sqlite"
        "tradesv3.fiboniq3m.dryrun.sqlite"  = "fiboniq-3m.sqlite"
        "tradesv3.fiboniq15m.dryrun.sqlite" = "fiboniq-15m.sqlite"
    }
    $py = Join-Path $root ".venv\Scripts\python.exe"
    foreach ($k in $map.Keys) {
        $src = Join-Path $root $k
        if (-not (Test-Path $src)) { continue }
        $dst = Join-Path $stage ("user_data\db\" + $map[$k])
        & $py -I -c "import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()" $src $dst
        Write-Host "db: $k -> $($map[$k])"
    }
}

$tgz = Join-Path $env:TEMP "fiboniq-deploy.tgz"
if (Test-Path $tgz) { Remove-Item $tgz -Force -Confirm:$false }
& "$env:SystemRoot\System32\tar.exe" -czf $tgz -C $stage .
if ($LASTEXITCODE -ne 0) { throw "tar failed" }
Write-Host "Package ready: $tgz"
if ($StageOnly) { Write-Host "Folder: $stage"; return }

# --- 3. Send to the Pi and start
$target = "$User@$PiHost"
& scp $tgz "${target}:fiboniq-deploy.tgz"
if ($LASTEXITCODE -ne 0) { throw "scp failed" }
# When overwriting databases, stop the bots on the Pi first so the sqlite files are not open.
$stop = ""
if ($WithDb) { $stop = "if [ -f $RemoteDir/docker-compose.yml ]; then (cd $RemoteDir && (docker compose stop 2>/dev/null || sudo docker compose stop)); fi; " }
& ssh -t $target "$stop mkdir -p $RemoteDir && tar -xzf fiboniq-deploy.tgz -C $RemoteDir && rm fiboniq-deploy.tgz && bash $RemoteDir/docker/pi-setup.sh"
if ($LASTEXITCODE -ne 0) { throw "Setup on the Pi failed (see the output above)" }

Write-Host ""
Write-Host "Done. Open: http://${PiHost}:8080/positions.html  (FreqUI: http://${PiHost}:8080)"
