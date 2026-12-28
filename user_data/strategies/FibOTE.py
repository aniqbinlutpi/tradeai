"""
FibOTE - custom Fibonacci (TradingView) setup for Freqtrade spot + futures.

Fib levels (same as the TradingView tool):
    1      = swing low  (long)  / swing high (short)  -> stoploss
    0.79   = bottom of the OTE zone
    0.705  = top of the OTE zone                       -> entry (limit order)
    0.62, 0.5                                          -> reference
    0      = swing high (long)  / swing low  (short)
   -0.27   = extension                                 -> partial TP (optional)
   -1      = extension (0 + 1x swing range)            -> take profit

Flow (LONG; SHORT is the mirror image):
  1. Upswing confirmed: pivot low FIRST, then pivot high (no lookahead:
     a pivot is only known `pivot_right` candles later).
  2. Optional BOS: the pivot high must be higher than the previous pivot high.
  3. Swing is large enough: range >= `min_swing_atr` x ATR.
  4. While price has not touched 0.705 and has not made a new high beyond level 0,
     the setup is "armed": a BUY limit is placed at 0.705 for the next candle
     (cancelled after 1 candle and placed again if still armed).
  5. SL = level 1 - ATR buffer.
     exit_mode "thirds" (default): 1/3 at level 0, 1/3 at -0.27, the rest at -1.
     exit_mode "full": everything at -1.
     Option `be_after_tp1`: move SL to the entry price after TP1.
  6. Position size: loss at SL ~= `risk_per_trade` x account balance.

For learning/backtesting only, NOT investment advice.
"""

from datetime import datetime

import numpy as np
import pandas as pd
import talib.abstract as ta
from pandas import DataFrame

from freqtrade.exchange import timeframe_to_seconds
from freqtrade.persistence import Order, Trade
from freqtrade.strategy import (
    BooleanParameter,
    CategoricalParameter,
    DecimalParameter,
    IStrategy,
    stoploss_from_absolute,
)


def _extreme_since(values: np.ndarray, start_pos: np.ndarray, use_min: bool) -> np.ndarray:
    """Min/max of `values` from candle start_pos[i] to i (inclusive). Past data only."""
    n = len(values)
    out = np.full(n, np.nan)
    pick = min if use_min else max
    cur_start, cur = -1, np.nan
    for i in range(n):
        s = start_pos[i]
        if np.isnan(s):
            continue
        s = int(s)
        if s != cur_start:
            cur_start = s
            w = values[s : i + 1]
            cur = w.min() if use_min else w.max()
        else:
            cur = pick(cur, values[i])
        out[i] = cur
    return out


def _prev_pivot(pivot_vals: pd.Series) -> pd.Series:
    """Value of the pivot BEFORE the latest one (for the BOS check), forward-filled."""
    confirmed = pivot_vals.dropna()
    return confirmed.shift(1).reindex(pivot_vals.index).ffill()


class FibOTE(IStrategy):
    INTERFACE_VERSION = 3

    timeframe = "30m"
    can_short = True  # futures; for spot use FibOTESpot

    stoploss = -0.30  # safety net; the real SL = level 1 (custom_stoploss)
    use_custom_stoploss = True
    use_exit_signal = True  # must be True so that custom_exit is called
    minimal_roi = {"0": 100}
    position_adjustment_enable = True  # for partial TPs (exit_mode "thirds")
    max_entry_position_adjustment = 0  # no DCA / adding to positions

    process_only_new_candles = True
    startup_candle_count = 250

    pivot_left = 10
    pivot_right = 5

    # --- Fib levels (default = the TradingView setup) ---
    entry_level = CategoricalParameter([0.62, 0.705, 0.79], default=0.705, space="buy")
    sl_level = CategoricalParameter([0.79, 1.0], default=1.0, space="buy")
    sl_atr_buffer = DecimalParameter(0.0, 0.5, default=0.1, decimals=2, space="buy")
    tp1_ext = CategoricalParameter([0.0, 0.27], default=0.0, space="sell")    # level 0
    tp2_ext = CategoricalParameter([0.27, 0.618], default=0.27, space="sell")  # level -0.27
    tp_ext = CategoricalParameter([0.27, 0.618, 1.0], default=1.0, space="sell")  # level -1
    exit_mode = CategoricalParameter(["thirds", "full"], default="thirds", space="sell")
    be_after_tp1 = BooleanParameter(default=False, space="sell")

    # --- Swing filters ---
    min_swing_atr = DecimalParameter(1.0, 8.0, default=3.0, decimals=1, space="buy")
    # Minimum entry->SL distance (% of price). On small swings, fees eat a large part of R.
    min_risk_pct = DecimalParameter(0.0, 0.02, default=0.0, decimals=4, space="buy")
    require_bos = BooleanParameter(default=True, space="buy")
    use_trend_filter = BooleanParameter(default=False, space="buy")

    # --- Risk ---
    risk_per_trade = 0.01
    max_leverage = 2.0

    # ------------------------------------------------------------------ #
    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        L, R = self.pivot_left, self.pivot_right
        win = L + R + 1
        cand_high, cand_low = df["high"].shift(R), df["low"].shift(R)
        ph_ok = cand_high == df["high"].rolling(win).max()
        pl_ok = cand_low == df["low"].rolling(win).min()
        pos = pd.Series(np.arange(len(df), dtype=float), index=df.index)

        ph_vals = cand_high.where(ph_ok)
        pl_vals = cand_low.where(pl_ok)
        df["ph"] = ph_vals.ffill()
        df["pl"] = pl_vals.ffill()
        df["ph_pos"] = (pos - R).where(ph_ok).ffill()
        df["pl_pos"] = (pos - R).where(pl_ok).ffill()
        df["prev_ph"] = _prev_pivot(ph_vals)
        df["prev_pl"] = _prev_pivot(pl_vals)

        df["swing_range"] = df["ph"] - df["pl"]
        df["up_swing"] = (df["pl_pos"] < df["ph_pos"]) & (df["swing_range"] > 0)
        df["down_swing"] = (df["ph_pos"] < df["pl_pos"]) & (df["swing_range"] > 0)

        lo, hi = df["low"].to_numpy(), df["high"].to_numpy()
        df["min_since_ph"] = _extreme_since(lo, df["ph_pos"].to_numpy(), use_min=True)
        df["max_since_ph"] = _extreme_since(hi, df["ph_pos"].to_numpy(), use_min=False)
        df["max_since_pl"] = _extreme_since(hi, df["pl_pos"].to_numpy(), use_min=False)
        df["min_since_pl"] = _extreme_since(lo, df["pl_pos"].to_numpy(), use_min=True)

        df["ema_trend"] = ta.EMA(df, timeperiod=200)
        df["atr"] = ta.ATR(df, timeperiod=14)
        return df

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        e, s = self.entry_level.value, self.sl_level.value
        rng, buf = df["swing_range"], self.sl_atr_buffer.value * df["atr"]
        big = rng >= self.min_swing_atr.value * df["atr"]
        trend = self.use_trend_filter.value
        bos = self.require_bos.value

        # ---------- LONG: levels measured down from swing high (0) to swing low (1) ----------
        df["long_entry"] = df["ph"] - e * rng
        df["long_sl"] = df["ph"] - s * rng - buf
        df["long_tp"] = df["ph"] + self.tp_ext.value * rng
        df["long_tp1"] = df["ph"] + self.tp1_ext.value * rng
        df["long_tp2"] = df["ph"] + self.tp2_ext.value * rng
        min_risk = self.min_risk_pct.value
        long_armed = (
            df["up_swing"]
            & ((df["long_entry"] - df["long_sl"]) >= min_risk * df["long_entry"])
            & big
            & ((df["ph"] > df["prev_ph"]) if bos else True)
            & (df["max_since_ph"] <= df["ph"])          # no new high yet
            & (df["min_since_ph"] > df["long_entry"])   # OTE zone not touched yet
            & ((df["close"] > df["ema_trend"]) if trend else True)
            & (df["volume"] > 0)
        )
        df.loc[long_armed, ["enter_long", "enter_tag"]] = (1, f"ote_{e}_long")

        # ---------- SHORT: mirror ----------
        df["short_entry"] = df["pl"] + e * rng
        df["short_sl"] = df["pl"] + s * rng + buf
        df["short_tp"] = df["pl"] - self.tp_ext.value * rng
        df["short_tp1"] = df["pl"] - self.tp1_ext.value * rng
        df["short_tp2"] = df["pl"] - self.tp2_ext.value * rng
        short_armed = (
            df["down_swing"]
            & ((df["short_sl"] - df["short_entry"]) >= min_risk * df["short_entry"])
            & big
            & ((df["pl"] < df["prev_pl"]) if bos else True)
            & (df["min_since_pl"] >= df["pl"])
            & (df["max_since_pl"] < df["short_entry"])
            & ((df["close"] < df["ema_trend"]) if trend else True)
            & (df["volume"] > 0)
        )
        df.loc[short_armed, ["enter_short", "enter_tag"]] = (1, f"ote_{e}_short")
        return df

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return dataframe

    # ------------------------------------------------------------------ #
    def _last_candle(self, pair: str):
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        return None if df is None or df.empty else df.iloc[-1]

    def custom_entry_price(
        self,
        pair: str,
        trade: Trade | None,
        current_time: datetime,
        proposed_rate: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        c = self._last_candle(pair)
        px = None if c is None else c.get(f"{side}_entry")
        return float(px) if px is not None and pd.notna(px) else proposed_rate

    def check_entry_timeout(
        self, pair: str, trade: Trade, order: Order, current_time: datetime, **kwargs
    ) -> bool:
        # The limit is valid for 1 candle only; it is placed again on the next one if still armed.
        age = (current_time - order.order_date_utc).total_seconds()
        return age >= timeframe_to_seconds(self.timeframe)

    def order_filled(
        self, pair: str, trade: Trade, order: Order, current_time: datetime, **kwargs
    ) -> None:
        if order.ft_order_side != trade.entry_side or trade.get_custom_data("sl"):
            return
        c = self._last_candle(pair)
        if c is None:
            return
        side = "short" if trade.is_short else "long"
        vals = {k: c.get(f"{side}_{k}") for k in ("sl", "tp", "tp1", "tp2")}
        if all(pd.notna(v) for v in vals.values()):
            for k, v in vals.items():
                trade.set_custom_data(k, float(v))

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
            return None
        if self.be_after_tp1.value and trade.nr_of_successful_exits >= 1:
            sl = min(sl, trade.open_rate) if trade.is_short else max(sl, trade.open_rate)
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
        if tp and ((trade.is_short and current_rate <= tp) or (not trade.is_short and current_rate >= tp)):
            return "fib_tp_-1"
        return None

    def adjust_trade_position(
        self,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        min_stake: float | None,
        max_stake: float,
        current_entry_rate: float,
        current_exit_rate: float,
        current_entry_profit: float,
        current_exit_profit: float,
        **kwargs,
    ):
        # exit_mode "thirds": 1/3 at level 0, 1/3 at -0.27 (last 1/3 at -1 via custom_exit)
        if self.exit_mode.value != "thirds" or trade.has_open_orders:
            return None
        n = trade.nr_of_successful_exits
        if n > 1:
            return None
        key, frac, tag = ("tp1", 1 / 3, "fib_tp1_0") if n == 0 else ("tp2", 1 / 2, "fib_tp2_-0.27")
        lvl = trade.get_custom_data(key)
        if not lvl:
            return None
        hit = current_rate <= lvl if trade.is_short else current_rate >= lvl
        if not hit:
            # Freqtrade backtests call this function with the OPEN price only; also check
            # whether the last closed candle (after entry) already touched the level.
            c = self._last_candle(trade.pair)
            if c is not None and c["date"] >= trade.open_date_utc:
                hit = c["low"] <= lvl if trade.is_short else c["high"] >= lvl
        # trade.stake_amount = remaining position; 1/2 of the remaining 2/3 = 1/3 of the original
        return (-(trade.stake_amount * frac), tag) if hit else None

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
        margin = self.config.get("trade_margin_usdt")
        if margin and margin > 0:
            stake = min(float(margin), max_stake)
            return 0 if (min_stake is not None and stake < min_stake) else stake
        c = self._last_candle(pair)
        if c is None:
            return proposed_stake
        entry, sl = c.get(f"{side}_entry"), c.get(f"{side}_sl")
        if pd.isna(entry) or pd.isna(sl) or entry <= 0:
            return proposed_stake
        dist = abs(entry - sl) / entry
        if dist <= 0:
            return proposed_stake
        stake = min(self.wallets.get_total_stake_amount() * self.risk_per_trade / (dist * leverage), max_stake)
        if min_stake is not None and stake < min_stake:
            return 0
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


class FibOTESpot(FibOTE):
    can_short = False


# --- Variants for backtest comparison (Freqtrade selects by class name) ---
class FibOTE_BE(FibOTE):
    """SL moves to breakeven after TP1 (level 0)."""

    be_after_tp1 = BooleanParameter(default=True, space="sell")


class FibOTE_E62(FibOTE):
    """Entry at 0.62."""

    entry_level = CategoricalParameter([0.62, 0.705, 0.79], default=0.62, space="buy")


class FibOTE_E79(FibOTE):
    """Entry at 0.79."""

    entry_level = CategoricalParameter([0.62, 0.705, 0.79], default=0.79, space="buy")


class FibOTE_Full(FibOTE):
    """Close everything at -1 (no partial TP)."""

    exit_mode = CategoricalParameter(["thirds", "full"], default="full", space="sell")


class FibOTE_DCA(FibOTE):
    """
    3-layer DCA scalp based on the Fib setup (1m / 5m, timeframe from the config).

    - Condition: break of structure (BOS) only, no EMA200 filter.
    - 3 equal-sized entry layers: 0.62 (first limit), then 0.705 and 0.79
      added when price reaches them (as long as no TP has been hit).
    - SL = level 1 (swing low/high) - ATR buffer, for all layers.
    - "thirds" exit: 1/3 at level 0, 1/3 at -0.27, the rest at -1.
    - Size: if ALL THREE layers fill and SL is hit, loss ~= risk_per_trade x balance.
    - Maximum leverage: "strategy_max_leverage" in the config (default 10).
    """

    entry_level = CategoricalParameter([0.62, 0.705, 0.79], default=0.62, space="buy")
    use_trend_filter = BooleanParameter(default=False, space="buy")
    require_bos = BooleanParameter(default=True, space="buy")
    max_entry_position_adjustment = 2  # 2 extra layers
    dca_levels = (0.62, 0.705, 0.79)

    def _manual_fib(self, tag: str | None, side: str) -> dict | None:
        """
        Manual entry from your own Fib: tag "manual f1=61.46 f0=59.51".
        f1 = level 1 (swing low for long / swing high for short), f0 = level 0.
        Returns all levels (l1, l2, l3, sl, tp1, tp2, tp) or None.
        """
        if not tag or not tag.lower().startswith("manual"):
            return None
        vals = {}
        for part in tag.replace(",", " ").split():
            k, sep, v = part.partition("=")
            if sep:
                try:
                    vals[k.lower()] = float(v)
                except ValueError:
                    pass
        f1, f0 = vals.get("f1"), vals.get("f0")
        if f1 is None or f0 is None:
            return None
        if side == "long" and not f1 < f0:
            return None
        if side == "short" and not f1 > f0:
            return None
        rng = f0 - f1  # positive for long, negative for short

        def lvl(x: float) -> float:
            return f0 - x * rng

        l1, l2, l3 = self.dca_levels
        return {
            "l1": lvl(l1),
            "l2": lvl(l2),
            "l3": lvl(l3),
            "sl": f1,
            "tp1": lvl(-self.tp1_ext.value),
            "tp2": lvl(-self.tp2_ext.value),
            "tp": lvl(-self.tp_ext.value),
        }

    def check_entry_timeout(
        self, pair: str, trade: Trade, order: Order, current_time: datetime, **kwargs
    ) -> bool:
        # Manual orders stay until unfilledtimeout (config); automatic ones = 1 candle.
        if self._manual_fib(trade.enter_tag, "short" if trade.is_short else "long"):
            return False
        return super().check_entry_timeout(pair, trade, order, current_time, **kwargs)

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = super().populate_entry_trend(dataframe, metadata)
        rng = df["swing_range"]
        l1, l2, l3 = self.dca_levels
        df["long_l2"], df["long_l3"] = df["ph"] - l2 * rng, df["ph"] - l3 * rng
        df["short_l2"], df["short_l3"] = df["pl"] + l2 * rng, df["pl"] + l3 * rng
        return df

    def _layer_prices(self, c, side: str):
        return [c.get(f"{side}_entry"), c.get(f"{side}_l2"), c.get(f"{side}_l3")]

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
        """Stake for ONE layer (1/3 of the full risk)."""
        margin = self.config.get("trade_margin_usdt")
        if margin and margin > 0:
            # Fixed margin per trade, split equally across all DCA layers.
            stake = min(float(margin) / len(self.dca_levels), max_stake)
            return 0 if (min_stake is not None and stake < min_stake) else stake
        m = self._manual_fib(entry_tag, side)
        if m:
            sl, prices = m["sl"], [m["l1"], m["l2"], m["l3"]]
        else:
            c = self._last_candle(pair)
            if c is None:
                return proposed_stake
            sl = c.get(f"{side}_sl")
            prices = self._layer_prices(c, side)
        if pd.isna(sl) or any(pd.isna(p) or p <= 0 for p in prices):
            return proposed_stake
        dist_sum = sum(abs(p - sl) / p for p in prices)
        if dist_sum <= 0:
            return proposed_stake
        wallet = self.wallets.get_total_stake_amount()
        stake = min(wallet * self.risk_per_trade / (leverage * dist_sum), max_stake)
        if min_stake is not None and stake < min_stake:
            return 0
        return stake

    def custom_entry_price(
        self,
        pair: str,
        trade: Trade | None,
        current_time: datetime,
        proposed_rate: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        if trade is None:
            m = self._manual_fib(entry_tag, side)
            if m:
                return m["l1"]
            return super().custom_entry_price(
                pair, trade, current_time, proposed_rate, entry_tag, side, **kwargs
            )
        # Extra layers: limit at the layer's level, or the current price if already past it.
        key = "l2" if trade.nr_of_successful_entries <= 1 else "l3"
        lvl = trade.get_custom_data(key)
        if not lvl:
            return proposed_rate
        return max(lvl, proposed_rate) if trade.is_short else min(lvl, proposed_rate)

    def order_filled(
        self, pair: str, trade: Trade, order: Order, current_time: datetime, **kwargs
    ) -> None:
        if order.ft_order_side != trade.entry_side or trade.get_custom_data("sl"):
            return
        side = "short" if trade.is_short else "long"
        m = self._manual_fib(trade.enter_tag, side)
        if m:
            for k in ("sl", "tp", "tp1", "tp2", "l2", "l3"):
                trade.set_custom_data(k, float(m[k]))
            trade.set_custom_data("layer_stake", float(trade.stake_amount))
            return
        c = self._last_candle(pair)
        if c is None:
            return
        vals = {k: c.get(f"{side}_{k}") for k in ("sl", "tp", "tp1", "tp2", "l2", "l3")}
        if all(pd.notna(v) for v in vals.values()):
            for k, v in vals.items():
                trade.set_custom_data(k, float(v))
            trade.set_custom_data("layer_stake", float(trade.stake_amount))

    def adjust_trade_position(
        self,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        min_stake: float | None,
        max_stake: float,
        current_entry_rate: float,
        current_exit_rate: float,
        current_entry_profit: float,
        current_exit_profit: float,
        **kwargs,
    ):
        if trade.has_open_orders:
            return None
        n_ent = trade.nr_of_successful_entries
        if trade.nr_of_successful_exits == 0 and 1 <= n_ent < len(self.dca_levels):
            lvl = trade.get_custom_data("l2" if n_ent == 1 else "l3")
            sl = trade.get_custom_data("sl")
            stake = trade.get_custom_data("layer_stake")
            if lvl and sl and stake:
                short = trade.is_short
                hit = current_rate >= lvl if short else current_rate <= lvl
                if not hit:
                    # Backtest: also check the last closed candle after entry.
                    c = self._last_candle(trade.pair)
                    if c is not None and c["date"] >= trade.open_date_utc:
                        hit = c["high"] >= lvl if short else c["low"] <= lvl
                alive = current_rate < sl if short else current_rate > sl
                if hit and alive:
                    tag = f"dca_{self.dca_levels[n_ent]}"
                    return min(stake, max_stake), tag
        return super().adjust_trade_position(
            trade,
            current_time,
            current_rate,
            current_profit,
            min_stake,
            max_stake,
            current_entry_rate,
            current_exit_rate,
            current_entry_profit,
            current_exit_profit,
            **kwargs,
        )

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
        return min(float(self.config.get("strategy_max_leverage", 10)), max_leverage)


class Fiboniq(FibOTE_DCA):
    """
    "Fiboniq" setup. On a break of structure (BOS), draw the Fib right away
    and place a limit entry at 0.62 (long or short), with SL at level 1 and
    TP at 0 / -0.27 / -1. DCA layers at 0.705 and 0.79 are added when price gets there.

    Difference from FibOTE_DCA: the limit entry STAYS while the setup is valid
    (same levels, not invalidated) instead of being cancelled every candle.
    """

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = super().populate_entry_trend(dataframe, metadata)
        df.loc[df["enter_long"] == 1, "enter_tag"] = "fiboniq_long"
        df.loc[df["enter_short"] == 1, "enter_tag"] = "fiboniq_short"
        return df

    def check_entry_timeout(
        self, pair: str, trade: Trade, order: Order, current_time: datetime, **kwargs
    ) -> bool:
        side = "short" if trade.is_short else "long"
        if self._manual_fib(trade.enter_tag, side):
            return False  # manual: follow unfilledtimeout in the config
        if trade.nr_of_successful_entries >= 1:
            # DCA layer: keep the original rule (1 candle)
            return super().check_entry_timeout(pair, trade, order, current_time, **kwargs)
        c = self._last_candle(pair)
        if c is None:
            return False
        entry = c.get(f"{side}_entry")
        armed = c.get(f"enter_{side}") == 1
        if not armed or entry is None or pd.isna(entry):
            return True  # setup no longer valid (new high/low, or the zone was touched)
        px = order.safe_price
        return abs(entry - px) > 1e-4 * px  # level changed: cancel, then place again
