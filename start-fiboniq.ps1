# Start all dry-run bots, each in its own PowerShell window.
#   swing-1h     : FibStrategy 1h           -> http://127.0.0.1:8080
#   fiboniq-5m   : Fiboniq (DCA 3 layer) 5m -> http://127.0.0.1:8081
#   fiboniq-3m   : Fiboniq 3m               -> http://127.0.0.1:8082
#   fiboniq-15m  : Fiboniq 15m              -> http://127.0.0.1:8083
# To stop a bot: close its window (or press Ctrl+C in it).
# Positions and orders are stored in .sqlite files, so they survive a restart.

param(
    # Optional: start selected bots only, for example: .\start-fiboniq.ps1 -Only fiboniq-5m,fiboniq-15m
    [string[]]$Only
)

$Only = @($Only | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
$root = $PSScriptRoot
$ft = Join-Path $root ".venv\Scripts\freqtrade.exe"

# Install the "Fiboniq Desk" page into the FreqUI folder -> http://127.0.0.1:8080/positions.html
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
    Write-Host "Started $($bot.Name)"
    Start-Sleep -Seconds 3
}

Write-Host ""
Write-Host "FreqUI: http://127.0.0.1:8080 (add bots 8081, 8082, 8083 through Login)"
