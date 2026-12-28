"""
FibStrategy - Fibonacci retracement strategy for Freqtrade (spot + futures).

How it works
------------
1. Find CONFIRMED pivot highs / pivot lows (no lookahead):
   a pivot at candle i is only known once `pivot_right` candles have passed.
2. Determine the swing direction:
   - Upswing  : pivot low comes FIRST, then pivot high  -> look for LONG
   - Downswing: pivot high comes FIRST, then pivot low  -> look for SHORT
3. Calculate the Fibonacci levels of that swing (0.382, 0.5, 0.618, 0.786).
4. Enter LONG when price retraces to the entry level (default 0.618) for the
   FIRST time, the candle closes back above it (bounce), the swing is not
   invalidated (0.786 not broken), and the main trend is up (close > EMA200).
   SHORT is the mirror image of this logic.
5. Stoploss  = level `sl_level` (default 0.786) minus/plus an ATR buffer.
   Take profit = swing high/low + `tp_extension` (default 0 = swing retest).
6. Risk-based position size: loss at the stoploss ~= `risk_per_trade` x account balance.

Note: this is an example for learning/backtesting, NOT investment advice.
"""

from datetime import datetime

import numpy as np
import pandas as pd
import talib.abstract as ta
from pandas import DataFrame

from freqtrade.persistence import Order, Trade
from freqtrade.strategy import (
    CategoricalParameter,
    DecimalParameter,
    IStrategy,
    stoploss_from_absolute,
)


def _extreme_since(values: np.ndarray, start_pos: np.ndarray, use_min: bool):
    """
    For each candle i, compute the min (or max) from candle `start_pos[i]`
    to i. Also return the same value EXCLUDING candle i
    (for the "first touch" check). Uses past data only.
    """
    n = len(values)
    incl = np.full(n, np.nan)
    excl = np.full(n, np.nan)
    pick = min if use_min else max
    neutral = np.inf if use_min else -np.inf
    cur_start, cur = -1, neutral
    for i in range(n):
        s = start_pos[i]
        if np.isnan(s):
            continue
        s = int(s)
        if s != cur_start:
            cur_start = s
            window = values[s:i]
            cur = (window.min() if use_min else window.max()) if len(window) else neutral
        excl[i] = cur
        cur = pick(cur, values[i])
        incl[i] = cur
    return incl, excl


class FibStrategy(IStrategy):
    INTERFACE_VERSION = 3

    timeframe = "1h"
    can_short = True  # futures. For spot use FibStrategySpot (below).

    # The hard stoploss is only a safety net; the real stoploss is set by
    # custom_stoploss at the Fibonacci level right after the fill.
    stoploss = -0.25
    use_custom_stoploss = True

    # Exit through custom_exit (Fib take profit) and the stoploss, not ROI.
    minimal_roi = {"0": 100}
    use_exit_signal = True  # must be True so that custom_exit (TP) is called

    process_only_new_candles = True
    startup_candle_count = 250

    # --- Pivot settings (used in populate_indicators, not hyperoptable) ---
    pivot_left = 10   # candles to the left of the pivot
    pivot_right = 5   # candles to the right of the pivot = confirmation delay
    ema_trend = 200

    # --- Hyperoptable parameters ---
    entry_level = CategoricalParameter([0.5, 0.618], default=0.618, space="buy")
    sl_level = CategoricalParameter([0.786, 1.0], default=0.786, space="buy")
    tp_extension = CategoricalParameter([0.0, 0.272, 0.618], default=0.0, space="sell")
    min_swing_pct = DecimalParameter(0.01, 0.08, default=0.03, decimals=3, space="buy")
    atr_buffer = DecimalParameter(0.0, 1.0, default=0.25, decimals=2, space="buy")

    # --- Risk management ---
    risk_per_trade = 0.01  # 1% of the account balance risked per trade
    max_leverage = 2.0

    # ------------------------------------------------------------------ #
    # Indicators
    # ------------------------------------------------------------------ #
    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        L, R = self.pivot_left, self.pivot_right
        win = L + R + 1

        # A pivot is confirmed at candle t if candle (t - R) is the highest high /
        # lowest low in the window [t-R-L, t]. Only uses data <= t.
        cand_high = df["high"].shift(R)
        cand_low = df["low"].shift(R)
        ph_confirmed = cand_high == df["high"].rolling(win).max()
        pl_confirmed = cand_low == df["low"].rolling(win).min()

        pos = pd.Series(np.arange(len(df), dtype=float), index=df.index)
        df["ph"] = cand_high.where(ph_confirmed).ffill()
        df["ph_pos"] = (pos - R).where(ph_confirmed).ffill()
        df["pl"] = cand_low.where(pl_confirmed).ffill()
        df["pl_pos"] = (pos - R).where(pl_confirmed).ffill()

        df["swing_range"] = df["ph"] - df["pl"]
        df["swing_pct"] = df["swing_range"] / df["ph"]
        df["up_swing"] = (df["pl_pos"] < df["ph_pos"]) & (df["swing_range"] > 0)
        df["down_swing"] = (df["ph_pos"] < df["pl_pos"]) & (df["swing_range"] > 0)

        # Lowest low since the pivot high (for upswings) and highest high
        # since the pivot low (for downswings).
        df["min_since_ph"], df["min_since_ph_prev"] = _extreme_since(
            df["low"].to_numpy(), df["ph_pos"].to_numpy(), use_min=True
        )
        df["max_since_pl"], df["max_since_pl_prev"] = _extreme_since(
            df["high"].to_numpy(), df["pl_pos"].to_numpy(), use_min=False
        )

        df["ema_trend"] = ta.EMA(df, timeperiod=self.ema_trend)
        df["atr"] = ta.ATR(df, timeperiod=14)
        return df

    @staticmethod
    def _fib_up(df: DataFrame, r: float) -> pd.Series:
        """Retracement level for an upswing (measured down from the swing high)."""
        return df["ph"] - r * df["swing_range"]

    @staticmethod
    def _fib_down(df: DataFrame, r: float) -> pd.Series:
        """Retracement level for a downswing (measured up from the swing low)."""
        return df["pl"] + r * df["swing_range"]

    # ------------------------------------------------------------------ #
    # Entry signals
    # ------------------------------------------------------------------ #
    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        e, s, tp = self.entry_level.value, self.sl_level.value, self.tp_extension.value
        buf = self.atr_buffer.value * df["atr"]
        big_enough = df["swing_pct"] >= self.min_swing_pct.value

        # ---------- LONG ----------
        up_entry = self._fib_up(df, e)
        up_invalid = self._fib_up(df, 0.786)
        df["long_sl"] = self._fib_up(df, s) - buf
        df["long_tp"] = df["ph"] + tp * df["swing_range"]

        long_cond = (
            df["up_swing"]
            & big_enough
            & (df["close"] > df["ema_trend"])
            & (df["min_since_ph_prev"] > up_entry)   # first touch of the zone
            & (df["low"] <= up_entry)                # touches the entry level
            & (df["close"] > up_entry)               # closes back above it (bounce)
            & (df["close"] > df["open"])             # bullish candle
            & (df["min_since_ph"] > up_invalid)      # 0.786 not broken yet
            & (df["close"] < df["long_tp"])
            & (df["volume"] > 0)
        )
        df.loc[long_cond, ["enter_long", "enter_tag"]] = (1, f"fib_{e}_long")

        # ---------- SHORT ----------
        dn_entry = self._fib_down(df, e)
        dn_invalid = self._fib_down(df, 0.786)
        df["short_sl"] = self._fib_down(df, s) + buf
        df["short_tp"] = df["pl"] - tp * df["swing_range"]

        short_cond = (
            df["down_swing"]
            & big_enough
            & (df["close"] < df["ema_trend"])
            & (df["max_since_pl_prev"] < dn_entry)
            & (df["high"] >= dn_entry)
            & (df["close"] < dn_entry)
            & (df["close"] < df["open"])
            & (df["max_since_pl"] < dn_invalid)
            & (df["close"] > df["short_tp"])
            & (df["volume"] > 0)
        )
        df.loc[short_cond, ["enter_short", "enter_tag"]] = (1, f"fib_{e}_short")

        # Manual bot (for example a scalping bot): no automatic entries, force entry only.
        if self.config.get("manual_only", False):
            df["enter_long"] = 0
            df["enter_short"] = 0
        return df

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        # Exits are handled by custom_exit (TP) and custom_stoploss (SL).
        return dataframe

    # ------------------------------------------------------------------ #
    # Callbacks: store SL/TP at entry, then use them for the whole trade
    # ------------------------------------------------------------------ #
    def _last_candle(self, pair: str):
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if df is None or df.empty:
            return None
        return df.iloc[-1]

    @staticmethod
    def _tag_values(tag: str | None) -> dict:
        """Read "key=number" values from an entry tag that starts with "manual"."""
        vals: dict[str, float] = {}
        if not tag or not tag.lower().startswith("manual"):
            return vals
        for part in tag.replace(",", " ").split():
            key, sep, val = part.partition("=")
            if sep:
                try:
                    vals[key.lower()] = float(val)
                except ValueError:
                    pass
        return vals

    @classmethod
    def _manual_levels(cls, tag: str | None, side: str, price: float | None = None):
        """
        Manual entry (force entry) with your own SL/TP through the entry tag,
        for example: "manual sl=46766.06 tp=55849.41" (optional: "stake=100" for
        a fixed margin in USDT instead of risk-based sizing).
        Returns (sl, tp) if valid for direction `side`, otherwise (None, None).
        """
        vals = cls._tag_values(tag)
        sl, tp = vals.get("sl"), vals.get("tp")
        if sl is None or tp is None:
            return None, None
        if side == "long" and not sl < tp:
            return None, None
        if side == "short" and not sl > tp:
            return None, None
        if price is not None and not (min(sl, tp) < price < max(sl, tp)):
            return None, None
        return sl, tp

    def order_filled(
        self, pair: str, trade: Trade, order: Order, current_time: datetime, **kwargs
    ) -> None:
        if order.ft_order_side != trade.entry_side or trade.get_custom_data("sl"):
            return
        side = "short" if trade.is_short else "long"
        sl, tp = self._manual_levels(trade.enter_tag, side, trade.open_rate)
        if sl is not None:
            trade.set_custom_data("sl", sl)
            trade.set_custom_data("tp", tp)
            return
        candle = self._last_candle(pair)
        if candle is None:
            return
        side = "short" if trade.is_short else "long"
        sl, tp = candle.get(f"{side}_sl"), candle.get(f"{side}_tp")
        if pd.notna(sl) and pd.notna(tp):
            trade.set_custom_data("sl", float(sl))
            trade.set_custom_data("tp", float(tp))

    def custom_stoploss(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        after_fill: bool,
        **kwargs,
    ) -> float | None:
        sl = trade.get_custom_data("sl")
        if not sl:
            return None  # keep the existing stoploss
        return stoploss_from_absolute(
            sl, current_rate, is_short=trade.is_short, leverage=trade.leverage
        )

    def custom_exit(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        **kwargs,
    ) -> str | bool | None:
        tp = trade.get_custom_data("tp")
        if not tp:
            return None
        if (not trade.is_short and current_rate >= tp) or (
            trade.is_short and current_rate <= tp
        ):
            return "fib_take_profit"
        return None

    def custom_stake_amount(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_stake: float,
        min_stake: float | None,
        max_stake: float,
        leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        """Size the position so that the loss at the stoploss ~= risk_per_trade x balance."""
        fixed = self._tag_values(entry_tag).get("stake")
        if fixed and fixed > 0:
            stake = min(fixed, max_stake)
            if min_stake is not None and stake < min_stake:
                return 0
            return stake
        margin = self.config.get("trade_margin_usdt")
        if margin and margin > 0:
            # Fixed margin per trade (config "trade_margin_usdt").
            stake = min(float(margin), max_stake)
            if min_stake is not None and stake < min_stake:
                return 0
            return stake
        sl, _ = self._manual_levels(entry_tag, side, current_rate)
        if sl is None:
            candle = self._last_candle(pair)
            if candle is None:
                return proposed_stake
            sl = candle.get(f"{side}_sl")
        if pd.isna(sl) or current_rate <= 0:
            return proposed_stake
        sl_dist = abs(current_rate - sl) / current_rate
        if sl_dist <= 0:
            return proposed_stake
        wallet = self.wallets.get_total_stake_amount()
        stake = wallet * self.risk_per_trade / (sl_dist * leverage)
        stake = min(stake, max_stake)
        if min_stake is not None and stake < min_stake:
            return 0  # position too small, skip the trade
        return stake

    def leverage(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_leverage: float,
        max_leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        return min(self.max_leverage, max_leverage)


class FibStrategySpot(FibStrategy):
    """Spot version: long only, no leverage."""

    can_short = False
