<#
Hantar bot ke Raspberry Pi (atau mana-mana server Linux) melalui Tailscale, kemudian
hidupkan dengan Docker.

Kali pertama (pindah trade yang sedang jalan dari PC ni):
  powershell -ExecutionPolicy Bypass -File scripts\deploy-pi.ps1 -PiHost <nama-pi> -User <user-pi> -WithDb

Kemas kini strategi/config/dashboard sahaja (db di Pi tak disentuh):
  powershell -ExecutionPolicy Bypass -File scripts\deploy-pi.ps1 -PiHost <nama-pi> -User <user-pi>

-WithDb  : matikan bot di PC ni, salin trade (sqlite) ke Pi. Db sedia ada di Pi DITIMPA.
-StageOnly : sediakan fail sahaja (tiada ssh), untuk semakan.
ssh/scp akan minta password Pi (kecuali Tailscale SSH atau kunci SSH dah diset).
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
if (-not $StageOnly -and -not $User) { throw "Beri -User <nama user di Pi>" }

# --- 1. Matikan bot di PC (hanya bila pindah db, supaya trade tak berjalan di dua tempat)
if ($WithDb -and -not $StageOnly) {
    $procs = Get-CimInstance Win32_Process -Filter "Name='freqtrade.exe'" |
        Where-Object { $_.CommandLine -match ' trade ' -and $_.CommandLine -match 'config\.futures\.json' }
    foreach ($p in $procs) {
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)"
        Stop-Process -Id $p.ProcessId -Force -Confirm:$false
        if ($parent -and $parent.Name -eq 'powershell.exe' -and $parent.CommandLine -match '(fiboniq-|swing-1h)') {
            Stop-Process -Id $parent.ProcessId -Force -Confirm:$false
        }
        Write-Host "Bot PC dimatikan (PID $($p.ProcessId))"
    }
    Start-Sleep -Seconds 2
}

# --- 2. Sediakan fail
$stage = Join-Path $env:TEMP "fiboniq-deploy"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force -Confirm:$false }
$dirs = "docker", "dashboard", "user_data\strategies", "user_data\db"
foreach ($d in $dirs) { New-Item -ItemType Directory -Force (Join-Path $stage $d) | Out-Null }

$files = "docker-compose.yml", ".dockerignore", "docker\Dockerfile", "docker\pi-setup.sh",
         "dashboard\positions.html", "config.futures.json", "config.private.json",
         "config.fiboniq-3m.json", "config.fiboniq-5m.json", "config.fiboniq-15m.json"
foreach ($f in $files) { Copy-Item (Join-Path $root $f) (Join-Path $stage $f) }
Copy-Item (Join-Path $root "user_data\strategies\*.py") (Join-Path $stage "user_data\strategies")

# CORS: alamat yang browser guna untuk buka http://<Pi>:8080
$origins = @("http://${PiHost}:8080")
try {
    $ts = & tailscale status --json | ConvertFrom-Json
    foreach ($peer in $ts.Peer.PSObject.Properties.Value) {
        if ($peer.HostName -eq $PiHost) {
            $origins += "http://$($peer.DNSName.TrimEnd('.')):8080"
            foreach ($ip in $peer.TailscaleIPs) { if ($ip -notmatch ':') { $origins += "http://${ip}:8080" } }
        }
    }
} catch { Write-Host "tailscale tiada; CORS guna nama host sahaja" }
# Config khusus server: dengar semua interface dalam bekas + CORS. Port ikut config bot (port 8080 untuk swing-1h).
$serverCfg = [ordered]@{ api_server = [ordered]@{ listen_ip_address = "0.0.0.0"; CORS_origins = @($origins | Select-Object -Unique) } }
[IO.File]::WriteAllText((Join-Path $stage "config.server.json"), ($serverCfg | ConvertTo-Json -Depth 4) + "`n")

if ($WithDb) {
    # Salin db melalui sqlite backup (termasuk data dalam fail -wal).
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
if ($LASTEXITCODE -ne 0) { throw "tar gagal" }
Write-Host "Pakej siap: $tgz"
if ($StageOnly) { Write-Host "Folder: $stage"; return }

# --- 3. Hantar dan hidupkan di Pi
$target = "$User@$PiHost"
& scp $tgz "${target}:fiboniq-deploy.tgz"
if ($LASTEXITCODE -ne 0) { throw "scp gagal" }
# Bila db ditimpa, hentikan bot di Pi dulu supaya fail sqlite tak sedang dibuka.
$stop = ""
if ($WithDb) { $stop = "if [ -f $RemoteDir/docker-compose.yml ]; then (cd $RemoteDir && (docker compose stop 2>/dev/null || sudo docker compose stop)); fi; " }
& ssh -t $target "$stop mkdir -p $RemoteDir && tar -xzf fiboniq-deploy.tgz -C $RemoteDir && rm fiboniq-deploy.tgz && bash $RemoteDir/docker/pi-setup.sh"
if ($LASTEXITCODE -ne 0) { throw "Setup di Pi gagal (lihat output di atas)" }

Write-Host ""
Write-Host "Siap. Buka: http://${PiHost}:8080/positions.html  (FreqUI: http://${PiHost}:8080)"
