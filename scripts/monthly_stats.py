"""
Statistik BULANAN daripada hasil backtest.

  # Saham (CSV dari scripts/stock_backtest.py)
  python scripts/monthly_stats.py results/stock_trades_5min_ote.csv

  # Crypto: beri folder hasil Freqtrade -> ambil keputusan TERKINI bagi setiap strategi+timeframe
  python scripts/monthly_stats.py user_data/backtest_results --by pair
  # (boleh tapis: --only FibOTE_BE)

Lajur output setiap bulan:
  trades, win%    : bilangan trade & % trade yang untung (trade ditutup dalam bulan tu)
  total_R / profit: jumlah keuntungan bulan tu (saham: R; crypto: % modal permulaan)
  bulan_untung    : True jika jumlah bulan tu positif
"""

import argparse
import json
import sys
from pathlib import Path

import pandas as pd


def load(path: Path) -> tuple[pd.DataFrame, str]:
    if path.suffix == ".csv":
        t = pd.read_csv(path, parse_dates=["exit_time"])
        t["month"] = t["exit_time"].dt.to_period("M")
        t["win"] = t["r"] > 0
        t["pnl"] = t["r"]
        t["group"] = t["ticker"]
        return t, "R"
    from freqtrade.data.btanalysis import load_backtest_data, load_backtest_stats

    t = load_backtest_data(path)
    stats = load_backtest_stats(path)
    strat = next(iter(stats["strategy"].values()))
    start_bal = strat.get("starting_balance") or 1000
    t["month"] = pd.to_datetime(t["close_date"]).dt.tz_localize(None).dt.to_period("M")
    t["win"] = t["profit_abs"] > 0
    t["pnl"] = 100 * t["profit_abs"] / start_bal
    t["group"] = t["pair"]
    return t, "% modal"


def expand(paths: list[Path], only: list[str] | None) -> list[tuple[Path, str]]:
    """Folder Freqtrade -> [(zip, 'Strategi_TF')] terkini bagi setiap strategi+timeframe."""
    out: list[tuple[Path, str]] = []
    for p in paths:
        if not p.is_dir():
            out.append((p, p.stem))
            continue
        latest: dict[str, Path] = {}
        for meta in sorted(p.glob("backtest-result-*.meta.json")):  # nama ikut masa -> terakhir menang
            for strat, info in json.loads(meta.read_text()).items():
                if only and strat not in only:
                    continue
                z = meta.with_name(meta.name.replace(".meta.json", ".zip"))
                if z.exists():
                    latest[f"{strat}_{info.get('timeframe')}"] = z
        out += [(z, label) for label, z in sorted(latest.items())]
    return out


def monthly(t: pd.DataFrame) -> pd.DataFrame:
    m = t.groupby("month").agg(trades=("win", "size"), wins=("win", "sum"), pnl=("pnl", "sum"))
    m["win%"] = (100 * m["wins"] / m["trades"]).round(1)
    m["pnl"] = m["pnl"].round(2)
    m["bulan_untung"] = m["pnl"] > 0
    return m.drop(columns="wins")


def report(t: pd.DataFrame, unit: str, label: str, show_table: bool) -> dict:
    m = monthly(t)
    if show_table:
        print(f"\n=== {label}: setiap bulan (pnl dalam {unit}) ===")
        print(m.to_string())
    return {
        "kumpulan": label,
        "bulan": len(m),
        "trade/bulan": round(m["trades"].mean(), 1),
        "purata win%/bulan": round(m["win%"].mean(), 1),
        "median win%/bulan": round(m["win%"].median(), 1),
        "% bulan untung": round(100 * m["bulan_untung"].mean(), 1),
        f"purata pnl/bulan ({unit})": round(m["pnl"].mean(), 2),
        f"bulan terbaik ({unit})": m["pnl"].max(),
        f"bulan terburuk ({unit})": m["pnl"].min(),
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("--by", choices=["none", "pair", "side"], default="none",
                   help="Pecahan tambahan: ikut pair/ticker atau long/short")
    p.add_argument("--since", help="Hanya trade selepas tarikh ni, cth 2020-01-01")
    p.add_argument("--table", action="store_true", help="Tunjuk jadual setiap bulan")
    p.add_argument("--only", nargs="*", help="Hanya strategi ini (untuk folder Freqtrade)")
    a = p.parse_args()

    rows = []
    for f, label in expand(a.files, a.only):
        if not f.exists():
            print(f"Tiada fail: {f}", file=sys.stderr)
            continue
        t, unit = load(f)
        if a.since:
            t = t[t["month"] >= pd.Period(a.since, "M")]
        rows.append(report(t, unit, label, a.table))
        if a.by != "none":
            col = "group" if a.by == "pair" else ("side" if "side" in t else "is_short")
            for g, sub in t.groupby(col):
                rows.append(report(sub, unit, f"  {label} [{g}]", False))
    print(pd.DataFrame(rows).to_string(index=False))


if __name__ == "__main__":
    main()
