"""
Backtest pantas strategi Fibonacci pada data crypto yang dimuat turun Freqtrade
(user_data/data/okx), guna simulator SAMA seperti scripts/stock_backtest.py.
Jauh lebih laju dari `freqtrade backtesting` untuk timeframe kecil (5m), dan
keputusan boleh dibanding terus dengan saham (unit R).

Contoh:
  python scripts/crypto_backtest.py --timeframe 5m --strategy FibOTE --tag ote
  python scripts/crypto_backtest.py --timeframe 30m --strategy FibOTE --tag ote_be --set be_after_tp1=true
  python scripts/crypto_backtest.py --timeframe 5m --mode spot --long-only

Model kos: --cost-bps setiap sisi (default 5 = fee taker OKX futures ~0.05%).
Funding rate dan leverage TIDAK dimasukkan (keputusan dalam R / % harga).
"""

import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import stock_backtest as sb  # noqa: E402
from freqtrade.data.history import load_pair_history  # noqa: E402
from freqtrade.enums import CandleType  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--pairs", nargs="*", default=["BTC", "ETH", "SOL"], help="Simbol asas, cth BTC ETH SOL")
    p.add_argument("--timeframe", required=True, help="5m, 30m, 1h ... (timeframe data yang dimuat turun)")
    p.add_argument("--resample", help="Gabung candle ke timeframe lebih besar, cth 4h atau 1d")
    p.add_argument("--mode", choices=["futures", "spot"], default="futures")
    p.add_argument("--exchange", default="okx")
    p.add_argument("--strategy", default="FibOTE")
    p.add_argument("--set", nargs="*", default=[], metavar="NAMA=NILAI")
    p.add_argument("--long-only", action="store_true")
    p.add_argument("--start", help="cth 2025-01-01")
    p.add_argument("--cost-bps", type=float, default=5.0)
    p.add_argument("--max-bars", type=int)
    p.add_argument("--tag", default="")
    p.add_argument("--out", type=Path, default=ROOT / "results")
    a = p.parse_args()

    datadir = ROOT / "user_data" / "data" / a.exchange
    ctype = CandleType.FUTURES if a.mode == "futures" else CandleType.SPOT
    opt = {
        "strategy": a.strategy,
        "long_only": a.long_only,
        "overrides": tuple(tuple(kv.split("=", 1)) for kv in a.set),
    }

    all_trades = []
    for base in a.pairs:
        pair = f"{base}/USDT:USDT" if a.mode == "futures" else f"{base}/USDT"
        df = load_pair_history(pair=pair, timeframe=a.timeframe, datadir=datadir, candle_type=ctype)
        if df.empty:
            print(f"Tiada data {pair} {a.timeframe} dalam {datadir}")
            continue
        df["date"] = df["date"].dt.tz_localize(None)
        if a.resample:
            df = (
                df.set_index("date")
                .resample(a.resample.replace("m", "min"), label="left", closed="left")
                .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
                .dropna()
                .reset_index()
            )
        if a.start:
            df = df[df["date"] >= pd.Timestamp(a.start)].reset_index(drop=True)
        d, plan = sb.signals(df, opt)
        trades = sb.simulate(d, a.cost_bps, a.max_bars, plan)
        for t in trades:
            t["ticker"] = base
        print(f"{pair} {a.resample or a.timeframe}: {len(df)} candle, {len(trades)} trade")
        all_trades += trades

    if not all_trades:
        sys.exit("Tiada trade.")
    t = pd.DataFrame(all_trades)
    t["year"] = pd.to_datetime(t["entry_time"]).dt.year
    tf_name = a.resample or a.timeframe
    name = f"crypto_trades_{a.mode}_{tf_name}" + (f"_{a.tag}" if a.tag else "")
    a.out.mkdir(parents=True, exist_ok=True)
    t.to_csv(a.out / f"{name}.csv", index=False)

    rows = [sb.summarize(t, "SEMUA")]
    rows += [sb.summarize(g, f"pair={k}") for k, g in t.groupby("ticker")]
    rows += [sb.summarize(g, f"side={k}") for k, g in t.groupby("side")]
    print(pd.DataFrame(rows).to_string(index=False))
    print(f"Fail: {a.out / (name + '.csv')}")


if __name__ == "__main__":
    main()
