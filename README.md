# AI Trading – Freqtrade + Strategi Fibonacci

Bot crypto untuk **spot** dan **futures** guna [Freqtrade](https://www.freqtrade.io) (di atas CCXT).
Exchange default ialah **OKX**, sebab Binance dan Bybit disekat oleh ISP di Malaysia (DNS dialih).

> Untuk belajar dan backtest sahaja, bukan nasihat pelaburan. Futures dengan leverage boleh habiskan modal.

## Struktur

```
config.spot.json                      # spot, dry-run, strategi FibStrategySpot (long sahaja)
config.futures.json                   # futures USDT perpetual, isolated, dry-run, FibStrategy (long + short)
config.okx-demo.json                  # sama macam futures, tapi order ke OKX Demo Trading (sandbox)
config.private.json                   # login FreqUI / API server (rahsia, tak masuk git)
config.fiboniq-{3m,5m,15m}.json       # bot Fiboniq (port 8082 / 8081 / 8083)
start-fiboniq.ps1                     # hidupkan semua bot dalam tetingkap sendiri
dashboard/positions.html              # Fiboniq Desk: paparan posisi gaya exchange
docker-compose.yml, docker/            # 4 bot dalam Docker (Raspberry Pi / server)
scripts/deploy-pi.ps1                 # hantar dan hidupkan bot di Pi melalui Tailscale
scripts/convert_csv.py                # tukar CSV sendiri ke format Freqtrade
user_data/strategies/FibStrategy.py   # strategi Fibonacci
user_data/data/okx/                   # data hasil convert (spot di sini, futures di ./futures)
.venv/                                # Python virtualenv (Freqtrade 2026.11)
```

## 1. Aktifkan environment

```powershell
.\.venv\Scripts\Activate.ps1
```

## 2. Masukkan data sendiri

Letak CSV dalam folder `data/` (contohnya `data/BTCUSDT_1h.csv`). Kolum yang diperlukan: masa, open, high, low, close dan volume.
Format masa boleh epoch (s/ms/us) atau string tarikh.

```powershell
# Spot
python scripts\convert_csv.py data\BTCUSDT_1h.csv --pair BTC/USDT --timeframe 1h

# Futures
python scripts\convert_csv.py data\BTCUSDT_1h.csv --pair BTC/USDT:USDT --timeframe 1h --trading-mode futures

# (Futures, pilihan tapi disyorkan) funding rate dan mark price
python scripts\convert_csv.py data\BTC_funding.csv --pair BTC/USDT:USDT --timeframe 1h --candle-type funding_rate
python scripts\convert_csv.py data\BTC_mark_1h.csv --pair BTC/USDT:USDT --timeframe 1h --candle-type mark
```

Tanpa data funding, backtest futures anggap funding = 0 dan akan keluarkan amaran `No history for ..., funding_rate`.

## 3. Backtest

```powershell
freqtrade backtesting -c config.spot.json --timerange 20240101-20251231 --fee 0.001
freqtrade backtesting -c config.futures.json --timerange 20240101-20251231 --fee 0.0005
```

Tukar senarai pair dalam `pair_whitelist` (dalam config) supaya sama dengan data awak, atau guna `--pairs BTC/USDT:USDT`.

## 4. Semak bias (WAJIB sebelum percaya keputusan)

```powershell
freqtrade lookahead-analysis -c config.futures.json --timerange 20240101-20250601
freqtrade recursive-analysis -c config.futures.json --timerange 20240101-20250601
```

## 5. Optimize parameter (hati-hati overfitting)

```powershell
freqtrade hyperopt -c config.futures.json --hyperopt-loss SharpeHyperOptLoss --spaces buy sell -e 300 --timerange 20240101-20250101
```

Kemudian uji keputusan tu pada **tempoh lain** (out-of-sample), contohnya `--timerange 20250101-`.

## 6. Dry-run (paper trade, harga live dan duit palsu)

```powershell
freqtrade trade -c config.futures.json
```

`dry_run: true` sudah ditetapkan dalam config. Untuk dry-run, API key tidak diperlukan.

### Dashboard FreqUI (rasa macam akaun demo)

```powershell
freqtrade trade -c config.futures.json -c config.private.json
```

Lepas bot jalan, buka http://127.0.0.1:8080, klik **Login**, dan isi:
- **API Url:** `http://127.0.0.1:8080`
- **Username** dan **password:** ambil dari `config.private.json`

Dashboard tunjuk baki palsu, posisi terbuka, P&L, sejarah trade dan carta.
`config.private.json` simpan login API dan ada dalam `.gitignore`. Jangan kongsi fail ni.
UI cuma dibuka pada `127.0.0.1`, jadi hanya PC ini yang boleh akses.
Untuk pasang semula UI: `freqtrade install-ui`.

`config.private.json` juga hidupkan `force_entry_enable`, jadi awak boleh buka posisi manual dari UI (Trade, kemudian Force entry) untuk test.
Strategi tetap tentukan saiz posisi ikut risiko 1% dan SL Fibonacci semasa, jadi stake yang awak isi mungkin diubah.

**SL/TP sendiri:** isi Entry tag dengan `manual sl=46766.06 tp=55849.41`. Bot akan guna SL/TP tu, dan saiz posisi dikira supaya rugi di SL = 1% baki.
Kalau SL/TP salah arah (contohnya SL di atas harga untuk long), tag tu diabaikan dan bot guna level Fib strategi.

### Fiboniq: setup Fib pengguna, auto-trade 3m / 5m / 15m

Strategi `Fiboniq` (dalam `FibOTE.py`) bertindak bila nampak **breakout structure (BOS)**. Tiada penapis EMA200.
1. Tarik Fib dari swing: level 1 = swing low/high, level 0 = breakout high/low.
2. Terus letak **limit entry di 0.62**, untuk long atau short. Order ni kekal selagi setup masih sah. Ia dibatalkan kalau harga buat high/low baru atau level berubah.
3. **DCA:** tambah layer di **0.705** dan **0.79** bila harga sampai, dengan saiz sama.
4. **SL** di level 1 (+ buffer 0.1×ATR). **TP:** 1/3 di **0**, 1/3 di **−0.27**, baki di **−1**.
5. Saiz: kalau ketiga-tiga layer fill dan kena SL, rugi ~1% baki. Leverage 10x.

```powershell
.\start-fiboniq.ps1                        # semua bot, setiap satu dalam tetingkap sendiri
.\start-fiboniq.ps1 -Only fiboniq-5m       # bot tertentu sahaja
```

| Bot | Timeframe | Port | Config |
|---|---|---|---|
| swing-1h | 1h (FibStrategy) | 8080 | `config.futures.json` |
| fiboniq-5m | 5m | 8081 | `config.fiboniq-5m.json` |
| fiboniq-3m | 3m | 8082 | `config.fiboniq-3m.json` |
| fiboniq-15m | 15m | 8083 | `config.fiboniq-15m.json` |

Setiap bot ada baki palsu 1000 USDT dan database sendiri. Log disimpan dalam `user_data/logs/<nama-bot>.log`.
Kalau skrip disekat oleh execution policy: `powershell -ExecutionPolicy Bypass -File .\start-fiboniq.ps1`.

**Entry manual ikut Fib sendiri:** dalam Force entry, isi Entry tag dengan `manual f1=<level 1> f0=<level 0>`, contohnya `manual f1=61.46 f0=59.51` untuk short.
Order manual kekal sampai 12 jam.

`custom_price_max_distance_ratio: 0.15` diperlukan. Default Freqtrade (2%) akan alihkan harga limit 0.62 yang jauh dari harga semasa.

### Fiboniq Desk: paparan posisi gaya app exchange

Buka **http://127.0.0.1:8080/positions.html** dan log masuk dengan username/password dari `config.private.json`.
- **Positions:** Unrealized PNL, ROE, Size, Margin, Entry/Mark/Liq. Price, SL, TP1–TP3 (yang dah kena dipotong), dan status DCA. Ada butang Close Position.
- **Open Orders:** limit yang belum fill, dengan butang Cancel Order.
- **History:** trade yang dah ditutup, dari semua bot.
- **Carta:** candle live dari OKX (1m/3m/5m/15m/1h/4h), dengan garis Entry, SL, TP, Limit/DCA, Liq., MA20 dan MA50.

Kod sumber ada dalam `dashboard/positions.html`. `start-fiboniq.ps1` salin fail ni ke folder FreqUI setiap kali bot dihidupkan.
CORS untuk `127.0.0.1:8080` dah dibuka dalam `config.private.json` supaya halaman ni (dan FreqUI) boleh baca bot 8081 hingga 8083.

### Saiz trade: 100 USDT setiap trade

`config.futures.json` ada `"trade_margin_usdt": 100`. Setiap trade (semua bot) guna margin 100 USDT.
- **Fiboniq (3 layer DCA):** 33.3 USDT setiap layer, jadi 100 USDT bila ketiga-tiga layer fill. Pada 10x, nilai posisi penuh = 1,000 USDT.
- **swing-1h:** 100 USDT sekali masuk (2x).
- Tag manual `stake=...` masih boleh override. Buang `trade_margin_usdt` untuk kembali ke saiz ikut risiko 1%.

### Jalan 24 jam di Raspberry Pi (Docker + Tailscale)

Keperluan: Pi 4 / Pi 400 / Pi 5 dengan **Raspberry Pi OS 64-bit** (imej Freqtrade cuma ada arm64, bukan 32-bit),
Tailscale aktif di Pi dan PC ni. SSD melalui USB lebih tahan daripada SD card.

Kali pertama (matikan bot di PC, pindah semua trade dan order yang sedang jalan ke Pi):
```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy-pi.ps1 -PiHost <nama-pi> -User <user-pi> -WithDb
```
Kemas kini strategi/config/dashboard kemudian (trade di Pi kekal):
```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy-pi.ps1 -PiHost <nama-pi> -User <user-pi>
```
Skrip ni:
1. (`-WithDb`) matikan bot di PC, salin db ke `user_data/db/` (swing-1h, fiboniq-5m/3m/15m).
2. Jana `config.server.json` (listen 0.0.0.0 + CORS untuk nama/IP Tailscale Pi).
3. Hantar pakej ke `~/fiboniq` di Pi dengan scp/ssh (akan minta password Pi).
4. Jalankan `docker/pi-setup.sh` di Pi: pasang Docker jika belum ada, bina imej, hidupkan 4 bekas (`restart: unless-stopped`, jadi hidup semula lepas Pi reboot).

Selepas tu buka dari mana-mana peranti dalam Tailscale:
- Fiboniq Desk: `http://raspberrypi:8080/positions.html`
- FreqUI: `http://raspberrypi:8080` (tambah bot `http://raspberrypi:8081`, `:8082`, `:8083`)

Arahan berguna di Pi (dalam `~/fiboniq`): `docker compose ps`, `docker compose logs -f fiboniq-5m`,
`docker compose restart`, `docker compose down`. Log bot juga ada dalam `user_data/logs/`.
Port dibuka pada semua interface Pi (LAN rumah + Tailscale), dilindungi password API. Jangan forward port ni di router.
Untuk Tailscale sahaja, letak `BIND_IP=<IP Tailscale Pi>` dalam `~/fiboniq/.env`.

## 7. Live (bila dah yakin sahaja)

1. Buat API key OKX dengan kebenaran **Trade sahaja**: tiada Withdraw, dan aktifkan IP whitelist.
2. Jangan tulis key dalam config. Guna environment variable:
   ```powershell
   $env:FREQTRADE__EXCHANGE__KEY = "..."
   $env:FREQTRADE__EXCHANGE__SECRET = "..."
   $env:FREQTRADE__EXCHANGE__PASSWORD = "..."   # passphrase OKX
   ```
3. Tukar `"dry_run": false` dan mula dengan modal kecil.

## Cara strategi berfungsi

| Langkah | Logik |
|---|---|
| Pivot | Pivot high/low disahkan selepas `pivot_right` (5) candle, jadi tiada lookahead |
| Swing | Upswing (low dahulu, kemudian high) untuk long. Downswing untuk short |
| Entry | Sentuhan **pertama** ke level 0.618, candle tutup semula melepasi level (bounce), swing belum tembus 0.786, dan sama arah dengan EMA200 |
| Stoploss | Level 0.786, campur/tolak 0.25×ATR (disimpan semasa entry) |
| Take profit | Swing high/low (boleh tambah extension 0.272 / 0.618) |
| Saiz posisi | Rugi di SL ≈ 1% baki akaun (`risk_per_trade`) |
| Leverage | Maks 2x (`max_leverage`) |

Parameter yang boleh di-hyperopt: `entry_level`, `sl_level`, `tp_extension`, `min_swing_pct`, `atr_buffer`.
Tetapan pivot (`pivot_left`, `pivot_right`) diubah terus dalam fail strategi.
