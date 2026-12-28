# Hidupkan semua bot dry-run, setiap satu dalam tetingkap PowerShell sendiri.
#   swing-1h     : FibStrategy 1h           -> http://127.0.0.1:8080
#   fiboniq-5m   : Fiboniq (DCA 3 layer) 5m -> http://127.0.0.1:8081
#   fiboniq-3m   : Fiboniq 3m               -> http://127.0.0.1:8082
#   fiboniq-15m  : Fiboniq 15m              -> http://127.0.0.1:8083
# Untuk hentikan bot: tutup tetingkapnya (atau Ctrl+C di dalamnya).
# Posisi dan order disimpan dalam fail .sqlite, jadi semuanya kekal bila bot dihidupkan semula.

param(
    # Pilihan: hidupkan bot tertentu sahaja, contoh: .\start-fiboniq.ps1 -Only fiboniq-5m,fiboniq-15m
    [string[]]$Only
)

$Only = @($Only | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
$root = $PSScriptRoot
$ft = Join-Path $root ".venv\Scripts\freqtrade.exe"

# Pasang halaman "Fiboniq Desk" ke folder FreqUI -> http://127.0.0.1:8080/positions.html
$uiDir = Join-Path $root ".venv\Lib\site-packages\freqtrade\rpc\api_server\ui\installed"
if (Test-Path $uiDir) { Copy-Item (Join-Path $root "dashboard\positions.html") $uiDir -Force }

$bots = @(
    @{ Name = "swing-1h";    Configs = @("config.futures.json", "config.private.json") },
    @{ Name = "fiboniq-5m";  Configs = @("config.futures.json", "config.private.json", "config.fiboniq-5m.json") },
    @{ Name = "fiboniq-3m";  Configs = @("config.futures.json", "config.private.json", "config.fiboniq-3m.json") },
    @{ Name = "fiboniq-15m"; Configs = @("config.futures.json", "config.private.json", "config.fiboniq-15m.json") }
)

foreach ($bot in $bots) {
    if ($Only -and ($Only -notcontains $bot.Name)) { continue }
    $cfgArgs = ($bot.Configs | ForEach-Object { "-c '$_'" }) -join " "
    $cmd = "`$host.UI.RawUI.WindowTitle = '$($bot.Name)'; " +
           "& '$ft' trade $cfgArgs --logfile 'user_data/logs/$($bot.Name).log'"
    Start-Process powershell -WorkingDirectory $root -ArgumentList "-NoExit", "-NoProfile", "-Command", $cmd
    Write-Host "Mula $($bot.Name)"
    Start-Sleep -Seconds 3
}

Write-Host ""
Write-Host "FreqUI: http://127.0.0.1:8080 (tambah bot 8081, 8082, 8083 melalui Login)"
