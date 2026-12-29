"""
Pre-deploy checks, run by GitHub Actions inside the bot image. Also works locally:
    .venv\\Scripts\\python.exe scripts\\ci_check.py

For every deployed bot: merge its configs the way docker-compose.yml does, validate them,
require dry_run, load the strategy and run its signals on made-up candles.
"""

import json
import logging
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from freqtrade.configuration import Configuration
from freqtrade.configuration.config_validation import validate_config_consistency
from freqtrade.enums import RunMode
from freqtrade.resolvers import StrategyResolver

ROOT = Path(__file__).resolve().parent.parent
BOTS = {
    "swing-1h": [],
    "fiboniq-5m": ["config.fiboniq-5m.json"],
    "fiboniq-3m": ["config.fiboniq-3m.json"],
    "fiboniq-15m": ["config.fiboniq-15m.json"],
}
# Stand-in for config.private.json, which is never in git.
PRIVATE = {
    "api_server": {
        "enabled": True,
        "listen_ip_address": "127.0.0.1",
        "listen_port": 8080,
        "jwt_secret_key": "ci-only-placeholder-ci-only-placeholder",
        "username": "ci",
        "password": "ci",
    }
}


def fake_candles(n: int = 1500) -> pd.DataFrame:
    rng = np.random.default_rng(1)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.005, n)))
    open_ = np.r_[100, close[:-1]]
    wick = np.abs(rng.normal(0, 0.002, (2, n)))
    return pd.DataFrame(
        {
            "date": pd.date_range("2025-01-01", periods=n, freq="5min", tz="UTC"),
            "open": open_,
            "high": np.maximum(open_, close) * (1 + wick[0]),
            "low": np.minimum(open_, close) * (1 - wick[1]),
            "close": close,
            "volume": rng.uniform(1, 100, n),
        }
    )


def check(extra: list[str], private: Path) -> str:
    files = [ROOT / "config.futures.json", private, *(ROOT / f for f in extra)]
    args = {"config": [str(f) for f in files], "user_data_dir": str(ROOT / "user_data")}
    config = Configuration(args, RunMode.DRY_RUN).get_config()
    if config["dry_run"] is not True:
        raise ValueError("dry_run is not true: automatic deploys are for paper trading only")

    strategy = StrategyResolver.load_strategy(config)  # also fills in the timeframe
    validate_config_consistency(config)
    meta = {"pair": config["exchange"]["pair_whitelist"][0]}
    df = strategy.advise_indicators(fake_candles(), meta)
    df = strategy.advise_exit(strategy.advise_entry(df, meta), meta)
    signals = int(df[[c for c in ("enter_long", "enter_short") if c in df]].fillna(0).sum().sum())
    return f"{strategy.get_strategy_name()} {strategy.timeframe}, {signals} test signals"


def main() -> int:
    logging.disable(logging.WARNING)
    failed = False
    with tempfile.TemporaryDirectory() as tmp:
        private = Path(tmp) / "private.json"
        private.write_text(json.dumps(PRIVATE))
        for bot, extra in BOTS.items():
            try:
                print(f"OK    {bot}: {check(extra, private)}")
            except Exception as e:
                failed = True
                print(f"FAIL  {bot}: {type(e).__name__}: {e}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
