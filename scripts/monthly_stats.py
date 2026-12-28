"""
MONTHLY statistics from backtest results.

  # Stocks (CSV from scripts/stock_backtest.py)
  python scripts/monthly_stats.py results/stock_trades_5min_ote.csv

  # Crypto: pass the Freqtrade results folder -> uses the LATEST result for each strategy+timeframe
  python scripts/monthly_stats.py user_data/backtest_results --by pair
  # (can be filtered: --only FibOTE_BE)

Output columns for each month:
  trades, win%    : number of trades & % of winning trades (trades closed in that month)
  pnl             : total profit for the month (stocks: R; crypto: % of starting capital)
  profitable      : True if the month's total is positive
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
    return t, "% capital"


def expand(paths: list[Path], only: list[str] | None) -> list[tuple[Path, str]]:
    """Freqtrade folder -> [(zip, 'Strategy_TF')] latest for each strategy+timeframe."""
    out: list[tuple[Path, str]] = []
    for p in paths:
        if not p.is_dir():
            out.append((p, p.stem))
            continue
        latest: dict[str, Path] = {}
        for meta in sorted(p.glob("backtest-result-*.meta.json")):  # names sort by time -> last one wins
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
    m["profitable"] = m["pnl"] > 0
    return m.drop(columns="wins")


def report(t: pd.DataFrame, unit: str, label: str, show_table: bool) -> dict:
    m = monthly(t)
    if show_table:
        print(f"\n=== {label}: every month (pnl in {unit}) ===")
        print(m.to_string())
    return {
        "group": label,
        "months": len(m),
        "trades/month": round(m["trades"].mean(), 1),
        "avg win%/month": round(m["win%"].mean(), 1),
        "median win%/month": round(m["win%"].median(), 1),
        "% profitable months": round(100 * m["profitable"].mean(), 1),
        f"avg pnl/month ({unit})": round(m["pnl"].mean(), 2),
        f"best month ({unit})": m["pnl"].max(),
        f"worst month ({unit})": m["pnl"].min(),
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("--by", choices=["none", "pair", "side"], default="none",
                   help="Extra breakdown: by pair/ticker or long/short")
    p.add_argument("--since", help="Only trades after this date, e.g. 2020-01-01")
    p.add_argument("--table", action="store_true", help="Show the table for every month")
    p.add_argument("--only", nargs="*", help="Only these strategies (for a Freqtrade folder)")
    a = p.parse_args()

    rows = []
    for f, label in expand(a.files, a.only):
        if not f.exists():
            print(f"File not found: {f}", file=sys.stderr)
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
