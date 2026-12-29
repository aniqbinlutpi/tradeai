# TradeAI – Freqtrade bots with Fibonacci strategies

Crypto trading bots for **spot** and **futures**, built on [Freqtrade](https://www.freqtrade.io) (which uses CCXT).
The default exchange is **OKX**, because Binance and Bybit are blocked by ISPs in Malaysia (DNS redirection).

> For learning and backtesting only. This is not investment advice. Leveraged futures can wipe out your capital.

## Screenshots

**Fiboniq Desk**: open positions from every bot, with entry, SL, TP and DCA levels drawn on the chart.

![Fiboniq Desk showing open positions and a candlestick chart](docs/images/dashboard-positions.png)

**History**: closed trades from every bot.

![Fiboniq Desk showing closed trades](docs/images/dashboard-history.png)

*The candles are real OKX market data. The positions, trades and balances are made-up sample data, not trading results.*

## Project structure

```
config.spot.json                      # spot, dry-run, FibStrategySpot (long only)
config.futures.json                   # USDT perpetual futures, isolated, dry-run, FibStrategy (long + short)
config.okx-demo.json                  # like futures, but sends orders to OKX Demo Trading (sandbox)
config.private.json                   # FreqUI / API server login (secret, not in git; you create it)
config.fiboniq-{3m,5m,15m}.json       # Fiboniq bots (ports 8082 / 8081 / 8083)
start-fiboniq.ps1                     # starts every bot in its own window
dashboard/positions.html              # Fiboniq Desk: exchange-style positions page
docker-compose.yml, docker/           # the 4 bots in Docker (Raspberry Pi / server)
scripts/deploy-pi.ps1                 # deploys and starts the bots on a Pi over Tailscale
.github/workflows/ci-cd.yml           # tests every push and deploys main to the server
scripts/ci_check.py                   # pre-deploy config and strategy checks
scripts/convert_csv.py                # converts your own CSV files to Freqtrade format
scripts/crypto_backtest.py            # fast backtest on crypto data downloaded by Freqtrade
scripts/stock_backtest.py             # the same strategies on intraday stock data
scripts/monthly_stats.py              # monthly statistics from backtest results
user_data/strategies/FibStrategy.py   # Fibonacci swing strategy
user_data/strategies/FibOTE.py        # OTE strategies, including Fiboniq
```

Market data (`data/`, `user_data/data/`), results, databases and `.venv/` are not in the repo.

## 1. Set up the environment

The commands below are for Windows PowerShell. The project uses Freqtrade 2026.11.

```powershell
git clone https://github.com/aniqbinlutpi/tradeai.git
cd tradeai
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install freqtrade==2026.11
freqtrade install-ui
```

If the install fails, see the [Freqtrade installation guide](https://www.freqtrade.io/en/stable/installation/).

### Create `config.private.json`

FreqUI, Fiboniq Desk, `start-fiboniq.ps1` and the Docker setup all need this file. Create it in the project root and replace every `CHANGE_ME` with your own value:

```json
{
  "api_server": {
    "enabled": true,
    "listen_ip_address": "127.0.0.1",
    "listen_port": 8080,
    "verbosity": "error",
    "enable_openapi": false,
    "jwt_secret_key": "CHANGE_ME",
    "ws_token": "CHANGE_ME",
    "CORS_origins": ["http://127.0.0.1:8080"],
    "username": "CHANGE_ME",
    "password": "CHANGE_ME"
  },
  "force_entry_enable": true
}
```

Generate a random value for each secret with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
The file is listed in `.gitignore`. Never share or commit it.

## 2. Add your own data

Put CSV files in `data/` (for example `data/BTCUSDT_1h.csv`). Required columns: time, open, high, low, close and volume.
Time can be an epoch value (s/ms/us) or a date string.

```powershell
# Spot
python scripts\convert_csv.py data\BTCUSDT_1h.csv --pair BTC/USDT --timeframe 1h

# Futures
python scripts\convert_csv.py data\BTCUSDT_1h.csv --pair BTC/USDT:USDT --timeframe 1h --trading-mode futures

# (Futures, optional but recommended) funding rate and mark price
python scripts\convert_csv.py data\BTC_funding.csv --pair BTC/USDT:USDT --timeframe 1h --candle-type funding_rate
python scripts\convert_csv.py data\BTC_mark_1h.csv --pair BTC/USDT:USDT --timeframe 1h --candle-type mark
```

Without funding data, futures backtests assume funding = 0 and print the warning `No history for ..., funding_rate`.

## 3. Backtest

```powershell
freqtrade backtesting -c config.spot.json --timerange 20240101-20251231 --fee 0.001
freqtrade backtesting -c config.futures.json --timerange 20240101-20251231 --fee 0.0005
```

Change `pair_whitelist` in the config to match your data, or pass `--pairs BTC/USDT:USDT`.

## 4. Check for bias (do this before trusting any result)

```powershell
freqtrade lookahead-analysis -c config.futures.json --timerange 20240101-20250601
freqtrade recursive-analysis -c config.futures.json --timerange 20240101-20250601
```

## 5. Optimise parameters (beware of overfitting)

```powershell
freqtrade hyperopt -c config.futures.json --hyperopt-loss SharpeHyperOptLoss --spaces buy sell -e 300 --timerange 20240101-20250101
```

Then test the result on a **different period** (out-of-sample), for example `--timerange 20250101-`.

## 6. Dry-run (paper trading with live prices and fake money)

```powershell
freqtrade trade -c config.futures.json
```

`dry_run: true` is already set in the config. Dry-run does not need an API key.

### FreqUI dashboard

```powershell
freqtrade trade -c config.futures.json -c config.private.json
```

Once the bot is running, open http://127.0.0.1:8080, click **Login** and enter:
- **API Url:** `http://127.0.0.1:8080`
- **Username** and **password:** the ones in your `config.private.json`

The dashboard shows the simulated balance, open positions, P&L, trade history and charts.
It only listens on `127.0.0.1`, so only your own PC can reach it.

`config.private.json` also turns on `force_entry_enable`, so you can open test positions by hand from the UI (Trade, then Force entry).
The strategy still sets the position size, so the stake you enter may be changed.

**Your own SL/TP:** set the Entry tag to `manual sl=46766.06 tp=55849.41`. The bot uses those levels.
If they are on the wrong side (for example, an SL above the price on a long), the tag is ignored and the strategy's Fib levels are used.

### Fiboniq: automated Fib setups on 3m / 5m / 15m

The `Fiboniq` strategy (in `FibOTE.py`) acts on a **break of structure (BOS)**. It has no EMA200 filter.
1. Draw the Fib from the swing: level 1 = swing low/high, level 0 = breakout high/low.
2. Place a **limit entry at 0.62**, long or short. The order stays while the setup is valid, and is cancelled if price makes a new high/low or the levels change.
3. **DCA:** add equal-sized layers at **0.705** and **0.79** when price reaches them.
4. **SL** at level 1 (plus a 0.1×ATR buffer). **TP:** 1/3 at **0**, 1/3 at **−0.27**, the rest at **−1**.
5. Leverage is 10x. See [Trade size](#trade-size-100-usdt-per-trade) for sizing.

```powershell
.\start-fiboniq.ps1                        # every bot, each in its own window
.\start-fiboniq.ps1 -Only fiboniq-5m       # selected bots only
```

| Bot | Timeframe | Port | Config |
|---|---|---|---|
| swing-1h | 1h (FibStrategy) | 8080 | `config.futures.json` |
| fiboniq-5m | 5m | 8081 | `config.fiboniq-5m.json` |
| fiboniq-3m | 3m | 8082 | `config.fiboniq-3m.json` |
| fiboniq-15m | 15m | 8083 | `config.fiboniq-15m.json` |

Each bot has its own 1000 USDT simulated balance and its own database. Logs go to `user_data/logs/<bot-name>.log`.
If the execution policy blocks the script: `powershell -ExecutionPolicy Bypass -File .\start-fiboniq.ps1`.

**Manual entry with your own Fib:** in Force entry, set the Entry tag to `manual f1=<level 1> f0=<level 0>`, for example `manual f1=61.46 f0=59.51` for a short.
Manual orders stay open for up to 12 hours.

`custom_price_max_distance_ratio: 0.15` is required. Freqtrade's default (2%) would move a 0.62 limit price that is far from the current price.

### Fiboniq Desk: exchange-style positions page

Open **http://127.0.0.1:8080/positions.html** and log in with the username and password from `config.private.json`.
- **Positions:** unrealized PNL, ROE, size, margin, entry/mark/liquidation price, SL, TP1–TP3 (struck through once hit) and DCA status, with a Close Position button.
- **Open Orders:** unfilled limit orders, with a Cancel Order button.
- **History:** closed trades from every bot.
- **Chart:** live OKX candles (1m/3m/5m/15m/1h/4h) with entry, SL, TP, limit/DCA, liquidation, MA20 and MA50 lines.

The **Winrate** button opens a monthly calendar (`/positions.html#winrate`):
- Each day shows its winrate, trades won out of trades closed, and PNL. Trades count on the day they close, in your device's time zone.
- The top row sums up the month: winrate, closed trades, won/lost, net PNL and profitable days.
- Use the arrows for earlier months and the chips to see one bot. All history comes from the bots' own databases.

The source is `dashboard/positions.html`. `start-fiboniq.ps1` copies it to the FreqUI folder each time it starts the bots.
The `CORS_origins` entry in `config.private.json` lets this page (and FreqUI) read the bots on ports 8081 to 8083.

### Trade size: 100 USDT per trade

`config.futures.json` contains `"trade_margin_usdt": 100`, so every trade on every bot uses 100 USDT of margin.
- **Fiboniq (3 DCA layers):** 33.3 USDT per layer, so 100 USDT once all three fill. At 10x, the full position is worth 1,000 USDT.
- **swing-1h:** 100 USDT in a single entry (2x).
- A manual `stake=...` tag still overrides this. Remove `trade_margin_usdt` to go back to sizing by 1% risk.

### Run 24/7 on a Raspberry Pi (Docker + Tailscale)

Requirements: a Pi 4 / Pi 400 / Pi 5 with **64-bit Raspberry Pi OS** (the Freqtrade image has no 32-bit build),
and Tailscale running on both the Pi and your PC. A USB SSD lasts longer than an SD card.

First deployment (stops the bots on the PC, then moves all trades and open orders to the Pi, **overwriting any database already there**):
```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy-pi.ps1 -PiHost <pi-name> -User <pi-user> -WithDb
```
Later strategy/config/dashboard updates (trades on the Pi are kept):
```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy-pi.ps1 -PiHost <pi-name> -User <pi-user>
```
The script:
1. (`-WithDb`) stops the bots on the PC and copies their databases to `user_data/db/`.
2. Generates `config.server.json` (listens on 0.0.0.0, with CORS for the Pi's Tailscale name and IP).
3. Sends the package to `~/fiboniq` on the Pi with scp/ssh (it asks for the Pi's password).
4. Runs `docker/pi-setup.sh` on the Pi: installs Docker if missing, builds the image and starts 4 containers (`restart: unless-stopped`, so they come back after a reboot).

Then, from any device on your Tailscale network (replace `raspberrypi` with your Pi's name):
- Fiboniq Desk: `http://raspberrypi:8080/positions.html`
- FreqUI: `http://raspberrypi:8080` (add the bots at `http://raspberrypi:8081`, `:8082`, `:8083`)

Useful commands on the Pi (in `~/fiboniq`): `docker compose ps`, `docker compose logs -f fiboniq-5m`,
`docker compose restart`, `docker compose down`. Bot logs are also in `user_data/logs/`.

The ports are open on all of the Pi's interfaces (home LAN + Tailscale) and protected by the API password. Do not forward them on your router.
For Tailscale only, put `BIND_IP=<Pi's Tailscale IP>` in `~/fiboniq/.env`.

### Automatic deploy: `git push` updates the server (GitHub Actions)

`.github/workflows/ci-cd.yml` runs on every push to `main`:
1. **Test:** builds the bot image, validates each bot's config, requires `dry_run: true`, and runs each strategy on test candles.
2. **Deploy** (only if the tests pass): joins Tailscale, sends the tracked files to `~/fiboniq`, rebuilds and restarts the 4 bots, then waits until each one answers.

Databases, `.env`, `config.private.json` and `config.server.json` on the server are not touched. If you change `config.private.json`, run `deploy-pi.ps1` again.
Changes to docs only do not restart the bots. Pull requests are tested but never deployed. To undo a bad deploy: `git revert <commit>`, then `git push`.

**One-time setup** (the server must already have been set up once with `deploy-pi.ps1`):

1. In the [Tailscale access controls](https://login.tailscale.com/admin/acls), add the tag. If your policy is not the default "allow all", also let `tag:ci` reach the server on port 22.
   ```json
   "tagOwners": { "tag:ci": ["autogroup:admin"] }
   ```
2. In Tailscale, open **Settings > Trust credentials**, add an **OpenID Connect** credential with issuer **GitHub**, scope **Auth Keys: write**, tag `tag:ci`, and this subject (only `main` of this repo can use it):
   ```
   repo:aniqbinlutpi@184796886/tradeai@1514855554:ref:refs/heads/main
   ```
   Keep the client ID and audience it shows for step 4.
3. Create an SSH key only for deploys (press Enter twice for no passphrase) and allow it on the server:
   ```powershell
   ssh-keygen -t ed25519 -C github-deploy -f "$HOME\.ssh\tradeai_deploy"
   ```
   ```powershell
   Get-Content "$HOME\.ssh\tradeai_deploy.pub" | ssh <user>@<server> "mkdir -p ~/.ssh && chmod 700 ~/.ssh && tr -d '\r' >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
   ```
4. Save the secrets. `gh` asks for each value (`DEPLOY_HOST` is the server's Tailscale IP):
   ```powershell
   gh secret set TS_OAUTH_CLIENT_ID
   gh secret set TS_AUDIENCE
   gh secret set DEPLOY_HOST
   gh secret set DEPLOY_USER
   cmd /c "gh secret set DEPLOY_SSH_KEY < %USERPROFILE%\.ssh\tradeai_deploy"
   ```
5. Turn deploys on, then start the first one. Until this variable is set, only the tests run.
   ```powershell
   gh variable set DEPLOY_ENABLED --body true
   gh workflow run ci-cd.yml
   ```

The deploy user must be able to run `docker` without a sudo password.

## 7. Going live (only once you are confident)

1. Create an OKX API key with **Trade permission only**: no Withdraw, and with an IP whitelist.
2. Do not write keys in a config file. Use environment variables:
   ```powershell
   $env:FREQTRADE__EXCHANGE__KEY = "..."
   $env:FREQTRADE__EXCHANGE__SECRET = "..."
   $env:FREQTRADE__EXCHANGE__PASSWORD = "..."   # OKX passphrase
   ```
3. Set `"dry_run": false` and start with a small amount of capital.

## How FibStrategy works

| Step | Logic |
|---|---|
| Pivot | A pivot high/low is confirmed after `pivot_right` (5) candles, so there is no lookahead |
| Swing | Upswing (low first, then high) for longs. Downswing for shorts |
| Entry | **First** touch of the 0.618 level, candle closes back beyond it (bounce), the swing has not broken 0.786, and the trade follows the EMA200 direction |
| Stoploss | 0.786 level, plus/minus 0.25×ATR (stored at entry) |
| Take profit | Swing high/low (optional 0.272 / 0.618 extension) |
| Position size | Loss at SL ≈ 1% of the account balance (`risk_per_trade`), unless `trade_margin_usdt` is set |
| Leverage | Up to 2x (`max_leverage`) |

Parameters you can hyperopt: `entry_level`, `sl_level`, `tp_extension`, `min_swing_pct`, `atr_buffer`.
Pivot settings (`pivot_left`, `pivot_right`) are changed directly in the strategy file.
