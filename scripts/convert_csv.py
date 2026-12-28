"""
Tukar data CSV sendiri ke format Freqtrade (feather) supaya boleh terus backtest.

Contoh:
  # Spot
  python scripts/convert_csv.py data/BTCUSDT_1h.csv --pair BTC/USDT --timeframe 1h

  # Futures (USDT-M perpetual)
  python scripts/convert_csv.py data/BTCUSDT_1h.csv --pair BTC/USDT:USDT --timeframe 1h --trading-mode futures

  # Funding rate futures (CSV: timestamp, funding_rate). Guna timeframe yang Freqtrade
  # minta dalam amaran "No history for ..., funding_rate, <tf>" semasa backtest.
  python scripts/convert_csv.py data/BTC_funding.csv --pair BTC/USDT:USDT --timeframe 1h --candle-type funding_rate

Kolum yang dikenali (tak kira huruf besar/kecil):
  masa   : timestamp, date, datetime, time, open_time, opentime
  harga  : open, high, low, close (atau o, h, l, c)
  volume : volume, vol, v  (kalau tiada, diisi 0 -- ada amaran)
  funding: funding_rate, fundingrate, rate  (untuk --candle-type funding_rate)
Masa boleh dalam epoch saat / milisaat / mikrosaat, atau string tarikh (dianggap UTC).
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
        sys.exit(f"Tak jumpa kolum masa. Kolum yang ada: {list(raw.columns)}")

    out = pd.DataFrame({"date": parse_time(raw[tcol])})

    if candle_type == CandleType.FUNDING_RATE:
        fcol = find_col(cols, ALIASES["funding_rate"])
        if fcol is None:
            sys.exit(f"Tak jumpa kolum funding rate. Kolum yang ada: {list(raw.columns)}")
        out["funding_rate"] = raw[fcol].astype(float)
        return out

    for key in ("open", "high", "low", "close"):
        c = find_col(cols, ALIASES[key])
        if c is None:
            sys.exit(f"Tak jumpa kolum '{key}'. Kolum yang ada: {list(raw.columns)}")
        out[key] = raw[c].astype(float)

    vcol = find_col(cols, ALIASES["volume"])
    if vcol is None:
        print("AMARAN: tiada kolum volume, diisi 0 (strategi yang tapis volume>0 takkan trade).")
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
        print(f"Buang {dropped} baris (kosong/duplikat).")

    step = pd.Timedelta(seconds=timeframe_to_seconds(timeframe))
    diffs = df["date"].diff().dropna()
    if len(diffs) and strict_spacing:
        common = diffs.mode().iloc[0]
        if common != step:
            sys.exit(
                f"Jarak candle biasa dalam fail ialah {common}, tapi --timeframe {timeframe} = {step}. "
                "Semak timeframe."
            )
        gaps = int((diffs > step).sum())
        if gaps:
            print(f"AMARAN: {gaps} jurang (gap) dalam data. Freqtrade akan isi candle kosong semasa backtest.")

    if "high" not in df:
        return df
    bad = (df["high"] < df[["open", "close"]].max(axis=1)) | (
        df["low"] > df[["open", "close"]].min(axis=1)
    )
    if bad.any():
        print(f"AMARAN: {int(bad.sum())} candle dengan high/low tak konsisten.")
    return df


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("csv", type=Path, help="Fail CSV input")
    p.add_argument("--pair", required=True, help="Contoh: BTC/USDT (spot) atau BTC/USDT:USDT (futures)")
    p.add_argument("--timeframe", required=True, help="Contoh: 1m, 5m, 15m, 1h, 4h, 1d")
    p.add_argument("--exchange", default="okx", help="Nama folder exchange (default: okx)")
    p.add_argument("--trading-mode", choices=["spot", "futures"], default="spot")
    p.add_argument(
        "--candle-type",
        choices=["auto", "mark", "funding_rate"],
        default="auto",
        help="auto = spot/futures ikut --trading-mode",
    )
    p.add_argument("--datadir", type=Path, default=Path("user_data/data"))
    p.add_argument("--format", default="feather", choices=["feather", "json", "jsongz", "parquet"])
    args = p.parse_args()

    if args.candle_type == "auto":
        candle_type = CandleType.FUTURES if args.trading_mode == "futures" else CandleType.SPOT
    else:
        candle_type = CandleType(args.candle_type)
    if candle_type != CandleType.SPOT and ":" not in args.pair:
        sys.exit("Pair futures mesti ada settle currency, contoh BTC/USDT:USDT")

    # Funding rate dibayar tiap 1h/4h/8h ikut pair, jadi jaraknya tak semestinya
    # sama dengan timeframe fail yang Freqtrade cari (lihat amaran semasa backtest).
    strict = candle_type != CandleType.FUNDING_RATE
    df = clean(load_csv(args.csv, candle_type), args.timeframe, strict_spacing=strict)

    datadir = args.datadir / args.exchange
    datadir.mkdir(parents=True, exist_ok=True)
    handler = get_datahandler(datadir, args.format)
    handler.ohlcv_store(args.pair, args.timeframe, df, candle_type)

    print(
        f"OK: {len(df)} candle {args.pair} {args.timeframe} ({candle_type.value}) "
        f"{df['date'].iloc[0]} -> {df['date'].iloc[-1]}"
    )
    print(f"Disimpan dalam: {datadir}")


if __name__ == "__main__":
    main()
