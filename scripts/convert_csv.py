"""
Convert your own CSV data to Freqtrade format (feather), ready for backtesting.

Examples:
  # Spot
  python scripts/convert_csv.py data/BTCUSDT_1h.csv --pair BTC/USDT --timeframe 1h

  # Futures (USDT-M perpetual)
  python scripts/convert_csv.py data/BTCUSDT_1h.csv --pair BTC/USDT:USDT --timeframe 1h --trading-mode futures

  # Futures funding rate (CSV: timestamp, funding_rate). Use the timeframe Freqtrade
  # asks for in the warning "No history for ..., funding_rate, <tf>" during a backtest.
  python scripts/convert_csv.py data/BTC_funding.csv --pair BTC/USDT:USDT --timeframe 1h --candle-type funding_rate

Recognised columns (case-insensitive):
  time   : timestamp, date, datetime, time, open_time, opentime
  price  : open, high, low, close (or o, h, l, c)
  volume : volume, vol, v  (filled with 0 if missing -- a warning is shown)
  funding: funding_rate, fundingrate, rate  (for --candle-type funding_rate)
Time can be an epoch in seconds / milliseconds / microseconds, or a date string (assumed UTC).
"""

import argparse
import sys
from pathlib import Path

import pandas as pd

from freqtrade.data.history import get_datahandler
from freqtrade.enums import CandleType
from freqtrade.exchange import timeframe_to_seconds

TIME_COLS = ["timestamp", "date", "datetime", "time", "open_time", "opentime"]
ALIASES = {
    "open": ["open", "o"],
    "high": ["high", "h"],
    "low": ["low", "l"],
    "close": ["close", "c"],
    "volume": ["volume", "vol", "v", "base_volume"],
    "funding_rate": ["funding_rate", "fundingrate", "rate", "funding"],
}


def find_col(cols: dict[str, str], names: list[str]) -> str | None:
    for n in names:
        if n in cols:
            return cols[n]
    return None


def parse_time(s: pd.Series) -> pd.Series:
    if pd.api.types.is_numeric_dtype(s):
        m = s.dropna().abs().median()
        unit = "s" if m < 1e11 else "ms" if m < 1e14 else "us"
        return pd.to_datetime(s, unit=unit, utc=True)
    return pd.to_datetime(s, utc=True)


def load_csv(path: Path, candle_type: CandleType) -> pd.DataFrame:
    raw = pd.read_csv(path)
    cols = {c.strip().lower(): c for c in raw.columns}

    tcol = find_col(cols, TIME_COLS)
    if tcol is None:
        sys.exit(f"No time column found. Available columns: {list(raw.columns)}")

    out = pd.DataFrame({"date": parse_time(raw[tcol])})

    if candle_type == CandleType.FUNDING_RATE:
        fcol = find_col(cols, ALIASES["funding_rate"])
        if fcol is None:
            sys.exit(f"No funding rate column found. Available columns: {list(raw.columns)}")
        out["funding_rate"] = raw[fcol].astype(float)
        return out

    for key in ("open", "high", "low", "close"):
        c = find_col(cols, ALIASES[key])
        if c is None:
            sys.exit(f"Column '{key}' not found. Available columns: {list(raw.columns)}")
        out[key] = raw[c].astype(float)

    vcol = find_col(cols, ALIASES["volume"])
    if vcol is None:
        print("WARNING: no volume column, filled with 0 (strategies that filter on volume>0 will not trade).")
        out["volume"] = 0.0
    else:
        out["volume"] = raw[vcol].astype(float)
    return out


def clean(df: pd.DataFrame, timeframe: str, strict_spacing: bool = True) -> pd.DataFrame:
    before = len(df)
    df = df.dropna(subset=[c for c in ("date", "open", "high", "low", "close", "funding_rate") if c in df])
    df = df.sort_values("date").drop_duplicates(subset="date", keep="last")
    df = df.reset_index(drop=True)
    dropped = before - len(df)
    if dropped:
        print(f"Dropped {dropped} rows (empty/duplicate).")

    step = pd.Timedelta(seconds=timeframe_to_seconds(timeframe))
    diffs = df["date"].diff().dropna()
    if len(diffs) and strict_spacing:
        common = diffs.mode().iloc[0]
        if common != step:
            sys.exit(
                f"The usual candle spacing in the file is {common}, but --timeframe {timeframe} = {step}. "
                "Check the timeframe."
            )
        gaps = int((diffs > step).sum())
        if gaps:
            print(f"WARNING: {gaps} gaps in the data. Freqtrade will fill in empty candles during backtests.")

    if "high" not in df:
        return df
    bad = (df["high"] < df[["open", "close"]].max(axis=1)) | (
        df["low"] > df[["open", "close"]].min(axis=1)
    )
    if bad.any():
        print(f"WARNING: {int(bad.sum())} candles with inconsistent high/low.")
    return df


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("csv", type=Path, help="Input CSV file")
    p.add_argument("--pair", required=True, help="Example: BTC/USDT (spot) or BTC/USDT:USDT (futures)")
    p.add_argument("--timeframe", required=True, help="Example: 1m, 5m, 15m, 1h, 4h, 1d")
    p.add_argument("--exchange", default="okx", help="Exchange folder name (default: okx)")
    p.add_argument("--trading-mode", choices=["spot", "futures"], default="spot")
    p.add_argument(
        "--candle-type",
        choices=["auto", "mark", "funding_rate"],
        default="auto",
        help="auto = spot/futures according to --trading-mode",
    )
    p.add_argument("--datadir", type=Path, default=Path("user_data/data"))
    p.add_argument("--format", default="feather", choices=["feather", "json", "jsongz", "parquet"])
    args = p.parse_args()

    if args.candle_type == "auto":
        candle_type = CandleType.FUTURES if args.trading_mode == "futures" else CandleType.SPOT
    else:
        candle_type = CandleType(args.candle_type)
    if candle_type != CandleType.SPOT and ":" not in args.pair:
        sys.exit("Futures pairs must include the settle currency, for example BTC/USDT:USDT")

    # Funding is paid every 1h/4h/8h depending on the pair, so its spacing may not match
    # the timeframe of the file Freqtrade looks for (see the warning during backtests).
    strict = candle_type != CandleType.FUNDING_RATE
    df = clean(load_csv(args.csv, candle_type), args.timeframe, strict_spacing=strict)

    datadir = args.datadir / args.exchange
    datadir.mkdir(parents=True, exist_ok=True)
    handler = get_datahandler(datadir, args.format)
    handler.ohlcv_store(args.pair, args.timeframe, df, candle_type)

    print(
        f"OK: {len(df)} candles {args.pair} {args.timeframe} ({candle_type.value}) "
        f"{df['date'].iloc[0]} -> {df['date'].iloc[-1]}"
    )
    print(f"Saved in: {datadir}")


if __name__ == "__main__":
    main()
