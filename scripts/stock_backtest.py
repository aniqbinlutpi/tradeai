"""
Backtest strategi Fibonacci (logik SAMA seperti user_data/strategies/FibStrategy.py)
ke atas data saham intraday dalam fail zip (format: datetime,open,high,low,close,volume,
satu fail .txt per ticker, tanpa header, waktu New York).

Data dibaca terus dari zip (tak perlu extract 34 GB).

Contoh:
  # 30 ticker pertama dalam zip huruf A, 30min, long + short
  python scripts/stock_backtest.py --data data/30min --letters A --max-tickers 30

  # Ticker tertentu, 5min, long sahaja, dari 2020
  python scripts/stock_backtest.py --data data/5min --tickers AAPL MSFT NVDA --long-only --start 2020-01-01

  # Setup OTE pengguna (entry 0.705, SL 1, TP 1/3 di 0, -0.27, -1)
  python scripts/stock_backtest.py --data data/5min --strategy FibOTE --tag ote
  # Variasi: entry 0.79, SL ke breakeven selepas TP1
  python scripts/stock_backtest.py --data data/5min --strategy FibOTE --tag ote79_be --set entry_level=0.79 be_after_tp1=true

Model pelaksanaan (konservatif):
  - Entry pada OPEN candle selepas signal.
  - Kalau candle gap melepasi SL/TP, isi pada harga OPEN (gap risk saham semalaman).
  - Kalau SL dan TP kedua-duanya dalam candle yang sama, anggap SL kena dulu.
  - Kos = komisen + slippage (bps) setiap sisi.
Keputusan dilaporkan dalam R (1R = jarak entry ke stoploss), jadi boleh banding merentas ticker.
"""

import argparse
import importlib
import io
import re
import sys
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))

FILE_RE = re.compile(r"stock_([A-Z])_full_(\w+?)_(adjsplitdiv|adjsplit)_\w+\.zip$")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
def find_zips(data_dir: Path, adjust: str, letters: set[str] | None) -> dict[str, Path]:
    """Pulangkan {huruf: zip} untuk jenis adjust yang dipilih (abaikan fail '(1)' berganda)."""
    out: dict[str, Path] = {}
    for p in sorted(data_dir.rglob("*.zip")):
        m = FILE_RE.search(p.name)
        if not m or m.group(3) != adjust or "(" in p.name:
            continue
        letter = m.group(1)
        if letters and letter not in letters:
            continue
        out.setdefault(letter, p)
    return out


def ticker_of(member: str) -> str:
    return Path(member).name.split("_full_")[0]


def read_member(zip_path: Path, member: str) -> pd.DataFrame:
    with zipfile.ZipFile(zip_path) as z, z.open(member) as f:
        df = pd.read_csv(
            io.TextIOWrapper(f, encoding="utf8", errors="replace"),
            header=None,
            names=["date", "open", "high", "low", "close", "volume"],
            usecols=range(6),
        )
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["date", "open", "high", "low", "close"])
    return df.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)


# ---------------------------------------------------------------------------
# Strategi (guna kelas Freqtrade terus supaya logik sentiasa sama)
# ---------------------------------------------------------------------------
_STRAT_CACHE: dict = {}


def _parse(v: str):
    low = v.lower()
    if low in ("true", "false"):
        return low == "true"
    try:
        return float(v) if "." in v else int(v)
    except ValueError:
        return v


def get_strategy(name: str, long_only: bool, overrides: tuple):
    key = (name, long_only, overrides)
    if key not in _STRAT_CACHE:
        mod = importlib.import_module(name)
        cls = getattr(mod, f"{name}Spot") if long_only else getattr(mod, name)
        s = cls({"timeframe": "30m", "stake_currency": "USD"})
        for k, v in overrides:
            attr = getattr(s, k)
            if hasattr(attr, "value"):
                attr.value = _parse(v)
            else:
                setattr(s, k, _parse(v))
        _STRAT_CACHE[key] = s
    return _STRAT_CACHE[key]


def signals(df: pd.DataFrame, opt: dict) -> pd.DataFrame:
    s = get_strategy(opt["strategy"], opt["long_only"], opt["overrides"])
    meta = {"pair": "STOCK"}
    d = s.populate_indicators(df.copy(), meta)
    for col in ("enter_long", "enter_short"):
        d[col] = 0
    d["enter_tag"] = None
    d = s.populate_entry_trend(d, meta)
    if opt["long_only"]:
        d["enter_short"] = 0  # Freqtrade abaikan short bila can_short=False; buat sama di sini
    mode = getattr(getattr(s, "exit_mode", None), "value", "full")
    be = bool(getattr(getattr(s, "be_after_tp1", None), "value", False))
    return d, {"mode": mode, "be": be}


# ---------------------------------------------------------------------------
# Simulasi
# ---------------------------------------------------------------------------
def simulate(d: pd.DataFrame, cost_bps: float, max_bars: int | None, plan: dict | None = None) -> list[dict]:
    """
    Market mode (tiada kolum *_entry): masuk pada OPEN candle selepas signal.
    Limit mode (ada kolum *_entry, cth FibOTE): limit order sah untuk 1 candle selepas
    signal; diisi jika harga sampai. Pada candle fill, hanya SL disemak (konservatif).
    plan["mode"] == "thirds" (perlu kolum *_tp1, *_tp2): 1/3 di tp1, 1/3 di tp2, 1/3 di tp.
    plan["be"]: alih SL ke harga entry selepas TP1.
    """
    o, h, l, c = (d[k].to_numpy() for k in ("open", "high", "low", "close"))
    dates = d["date"].to_numpy()
    n = len(d)
    cost = cost_bps / 1e4
    limit_mode = "long_entry" in d.columns
    plan = plan or {"mode": "full", "be": False}
    thirds = plan["mode"] == "thirds" and "long_tp2" in d.columns
    trades: list[dict] = []
    busy_until = -1

    def scan(start, end, sl, tp, is_short, tp_on_first):
        lo, hi = l[start:end], h[start:end]
        hit_sl = (hi >= sl) if is_short else (lo <= sl)
        hit_tp = (lo <= tp) if is_short else (hi >= tp)
        if not tp_on_first and len(hit_tp):
            hit_tp = hit_tp.copy()
            hit_tp[0] = False
        k_sl = int(np.argmax(hit_sl)) if hit_sl.any() else None
        k_tp = int(np.argmax(hit_tp)) if hit_tp.any() else None
        if k_sl is not None and (k_tp is None or k_sl <= k_tp):
            x = start + k_sl
            return x, (max(o[x], sl) if is_short else min(o[x], sl)), "stop_loss"
        if k_tp is not None:
            x = start + k_tp
            return x, (min(o[x], tp) if is_short else max(o[x], tp)), "take_profit"
        x = end - 1
        return x, c[x], ("time_exit" if max_bars is not None and end < n else "end_of_data")

    long_sig = (d["enter_long"] == 1).to_numpy()
    short_sig = (d["enter_short"] == 1).to_numpy()
    for i in np.flatnonzero(long_sig | short_sig):
        e = i + 1
        if e >= n or e <= busy_until:
            continue
        is_short = bool(short_sig[i] and not long_sig[i])
        side = "short" if is_short else "long"
        sl, tp = d[f"{side}_sl"].iat[i], d[f"{side}_tp"].iat[i]
        if not (np.isfinite(sl) and np.isfinite(tp)):
            continue

        if limit_mode:
            lim = d[f"{side}_entry"].iat[i]
            if not np.isfinite(lim):
                continue
            if is_short:
                if h[e] < lim:
                    continue  # limit tak diisi
                entry = max(o[e], lim)
            else:
                if l[e] > lim:
                    continue
                entry = min(o[e], lim)
            risk = abs(lim - sl)  # 1R ikut pelan
            tp_on_first = False
        else:
            entry = o[e]
            risk = (sl - entry) if is_short else (entry - sl)
            if risk <= 0 or (is_short and entry <= tp) or (not is_short and entry >= tp):
                continue  # gap pada open dah langgar setup
            tp_on_first = True
        if risk <= 0:
            continue

        end = n if max_bars is None else min(n, e + max_bars)
        sign = -1.0 if is_short else 1.0
        if thirds:
            targets = [(d[f"{side}_tp1"].iat[i], 1 / 3), (d[f"{side}_tp2"].iat[i], 1 / 3), (tp, 1 / 3)]
        else:
            targets = [(tp, 1.0)]
        cur_sl, start, first, left = sl, e, tp_on_first, 1.0
        fills, reasons = [], []
        x = e
        for k, (target, frac) in enumerate(targets):
            if start >= end:  # data habis selepas TP sebelumnya
                fills.append((left, c[end - 1]))
                reasons.append("end_of_data")
                x = end - 1
                break
            x, px_k, r = scan(start, end, cur_sl, target, is_short, first)
            if r == "take_profit":
                fills.append((frac, px_k))
                left -= frac
                reasons.append(f"tp{k + 1}" if k < len(targets) - 1 else "take_profit")
                if k == 0 and plan["be"]:
                    cur_sl = entry
                start, first = x + 1, True
                continue
            fills.append((left, px_k))  # SL / data habis: tutup semua baki
            reasons.append(r)
            break
        gross = sign * sum(f * (pxv - entry) for f, pxv in fills)
        fees = cost * (entry + sum(f * pxv for f, pxv in fills))
        px = fills[-1][1]
        reason = "+".join(reasons)
        pnl = gross - fees
        trades.append(
            {
                "side": side,
                "entry_time": dates[e],
                "exit_time": dates[x],
                "entry": entry,
                "exit": px,
                "sl": sl,
                "tp": tp,
                "bars": x - e + 1,
                "reason": reason,
                "ret_pct": 100 * pnl / entry,
                "r": pnl / risk,
            }
        )
        busy_until = x
    return trades


def process_ticker(args) -> tuple[str, list[dict] | None, str]:
    zip_path, member, opt = args
    tk = ticker_of(member)
    try:
        df = read_member(zip_path, member)
        if opt["rth_only"]:
            t = df["date"].dt.hour * 60 + df["date"].dt.minute
            df = df[(t >= 9 * 60 + 30) & (t < 16 * 60)].reset_index(drop=True)
        if opt["start"]:
            df = df[df["date"] >= opt["start"]].reset_index(drop=True)
        if opt["end"]:
            df = df[df["date"] < opt["end"]].reset_index(drop=True)
        if len(df) < opt["min_bars"]:
            return tk, None, "data sikit"
        tail = df.tail(2000)
        if tail["close"].median() < opt["min_price"]:
            return tk, None, "harga rendah"
        if (tail["close"] * tail["volume"]).median() < opt["min_dollar_vol"]:
            return tk, None, "tak liquid"
        d, plan = signals(df, opt)
        trades = simulate(d, opt["cost_bps"], opt["max_bars"], plan)
        for t_ in trades:
            t_["ticker"] = tk
        return tk, trades, "ok"
    except Exception as ex:  # data rosak dsb.
        return tk, None, f"ralat: {ex.__class__.__name__}: {ex}"


# ---------------------------------------------------------------------------
# Laporan
# ---------------------------------------------------------------------------
def summarize(t: pd.DataFrame, label: str) -> dict:
    if t.empty:
        return {"group": label, "trades": 0}
    wins, losses = t[t["r"] > 0], t[t["r"] <= 0]
    pf = wins["r"].sum() / abs(losses["r"].sum()) if len(losses) and losses["r"].sum() else np.inf
    return {
        "group": label,
        "trades": len(t),
        "win%": round(100 * len(wins) / len(t), 1),
        "avg_R": round(t["r"].mean(), 3),
        "median_R": round(t["r"].median(), 3),
        "total_R": round(t["r"].sum(), 1),
        "profit_factor": round(pf, 2),
        "avg_ret%": round(t["ret_pct"].mean(), 3),
        "avg_bars": round(t["bars"].mean(), 1),
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data", type=Path, required=True, help="Folder zip, cth data/30min atau data/5min")
    p.add_argument("--adjust", choices=["adjsplit", "adjsplitdiv"], default="adjsplit")
    p.add_argument("--letters", nargs="*", help="Huruf zip untuk diproses, cth A B C (default: semua)")
    p.add_argument("--tickers", nargs="*", help="Ticker tertentu, cth AAPL MSFT")
    p.add_argument("--max-tickers", type=int, help="Had bilangan ticker (untuk ujian cepat)")
    p.add_argument("--strategy", default="FibStrategy", help="Nama strategi dalam user_data/strategies (cth FibOTE)")
    p.add_argument("--set", nargs="*", default=[], metavar="NAMA=NILAI",
                   help="Ubah parameter strategi, cth entry_level=0.79 be_after_tp1=true")
    p.add_argument("--long-only", action="store_true")
    p.add_argument("--start", help="Tarikh mula, cth 2020-01-01")
    p.add_argument("--end", help="Tarikh akhir (eksklusif)")
    p.add_argument("--all-hours", dest="rth_only", action="store_false", help="Termasuk pre/after market")
    p.add_argument("--cost-bps", type=float, default=5.0, help="Komisen+slippage setiap sisi (bps)")
    p.add_argument("--max-bars", type=int, help="Tutup trade selepas N candle (default: tiada had)")
    p.add_argument("--min-bars", type=int, default=3000)
    p.add_argument("--min-price", type=float, default=5.0)
    p.add_argument("--min-dollar-vol", type=float, default=200_000, help="Median nilai dagangan per candle")
    p.add_argument("--workers", type=int, default=None)
    p.add_argument("--out", type=Path, default=ROOT / "results")
    p.add_argument("--tag", default="", help="Akhiran nama fail hasil, cth ote")
    a = p.parse_args()

    letters = set(a.letters) if a.letters else None
    if a.tickers:
        letters = (letters or set()) | {tk[0].upper() for tk in a.tickers}
    zips = find_zips(a.data, a.adjust, letters)
    if not zips:
        sys.exit(f"Tiada zip '{a.adjust}' dijumpai dalam {a.data}")

    wanted = {tk.upper() for tk in a.tickers} if a.tickers else None
    jobs = []
    for letter, zp in zips.items():
        with zipfile.ZipFile(zp) as z:
            for m in z.namelist():
                if not m.endswith(".txt"):
                    continue
                if wanted and ticker_of(m).upper() not in wanted:
                    continue
                jobs.append((zp, m))
    if a.max_tickers:
        jobs = jobs[: a.max_tickers]
    if not jobs:
        sys.exit("Tiada ticker sepadan.")

    opt = {
        "rth_only": a.rth_only,
        "start": pd.Timestamp(a.start) if a.start else None,
        "end": pd.Timestamp(a.end) if a.end else None,
        "min_bars": a.min_bars,
        "min_price": a.min_price,
        "min_dollar_vol": a.min_dollar_vol,
        "long_only": a.long_only,
        "strategy": a.strategy,
        "overrides": tuple(tuple(kv.split("=", 1)) for kv in a.set),
        "cost_bps": a.cost_bps,
        "max_bars": a.max_bars,
    }
    print(f"{len(jobs)} ticker dari {len(zips)} zip ({a.data}, {a.adjust}). Memproses...")
    t0 = time.time()
    all_trades: list[dict] = []
    skipped: dict[str, int] = {}
    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        futs = [ex.submit(process_ticker, (zp, m, opt)) for zp, m in jobs]
        for k, f in enumerate(as_completed(futs), 1):
            tk, trades, status = f.result()
            if trades is None:
                key = status.split(":")[0]
                skipped[key] = skipped.get(key, 0) + 1
            else:
                all_trades.extend(trades)
            if k % 100 == 0 or k == len(futs):
                print(f"  {k}/{len(futs)} ticker, {len(all_trades)} trade, {time.time() - t0:.0f}s")

    if skipped:
        print("Dilangkau:", ", ".join(f"{k}={v}" for k, v in skipped.items()))
    if not all_trades:
        sys.exit("Tiada trade.")

    t = pd.DataFrame(all_trades)
    t["year"] = pd.to_datetime(t["entry_time"]).dt.year
    tf = a.data.name if not a.tag else f"{a.data.name}_{a.tag}"
    a.out.mkdir(parents=True, exist_ok=True)
    trades_csv = a.out / f"stock_trades_{tf}.csv"
    t.to_csv(trades_csv, index=False)

    rows = [summarize(t, "SEMUA")]
    rows += [summarize(g, f"side={s}") for s, g in t.groupby("side")]
    rows += [summarize(g, f"exit={s}") for s, g in t.groupby("reason")]
    print("\n=== RINGKASAN ===")
    print(pd.DataFrame(rows).to_string(index=False))

    print("\n=== IKUT TAHUN ===")
    print(pd.DataFrame([summarize(g, str(y)) for y, g in t.groupby("year")]).to_string(index=False))

    per_tk = pd.DataFrame([summarize(g, tk) for tk, g in t.groupby("ticker")]).sort_values("total_R")
    per_tk.to_csv(a.out / f"stock_per_ticker_{tf}.csv", index=False)
    pos = (per_tk["total_R"] > 0).mean() * 100
    print(f"\nTicker dengan total_R > 0: {pos:.1f}% daripada {len(per_tk)}")
    print(f"Fail: {trades_csv}  dan  {a.out / f'stock_per_ticker_{tf}.csv'}")


if __name__ == "__main__":
    main()
