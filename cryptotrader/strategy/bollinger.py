"""Bollinger band breakout with optional trend filter and stop-loss.

Buys when a candle closes above the upper band; sells when one closes below the
middle band. That shape is worth understanding before trusting it: entries are
by definition at a local high and exits below the middle, so a full round trip
in a directionless market costs roughly one standard deviation plus fees. It
earns its keep in trends, not ranges.

`min_band_width_pct` suppresses breakouts in quiet markets, and the
higher-timeframe trend filter suppresses those bought into a falling market.
`stop_loss_pct` is the only exit that can realize a loss — the small-profit gate
blocks the others — so leaving it at zero means holding losers indefinitely.
"""

from __future__ import annotations

import logging

from cryptotrader.candles import CandleBuilder
from cryptotrader.config import CurrencyConfig
from cryptotrader.db import database
from cryptotrader.models import PriceTick, Side, Signal
from cryptotrader.strategy._indicators import bollinger_bands, ema
from cryptotrader.strategy.base import Strategy

logger = logging.getLogger(__name__)


class BollingerStrategy(Strategy):
    # Entry price rides with the position flag: a refused SELL must restore both,
    # or the stop-loss has nothing left to measure against.
    """Breakout above the upper band, exit below the middle band.

    Entries are by construction at a local high and exits below the middle, so
    a complete round trip in a directionless market costs roughly one standard
    deviation plus fees. This earns its keep in trends, not ranges.
    """
    POSITION_ATTRS = ("_in_position", "_entry_price")

    @property
    def name(self) -> str:
        """Identifier written to the trade log, and the key used in config."""
        return "bollinger"

    def __init__(self, config: CurrencyConfig) -> None:
        """Args:
        config: Per-pair settings; strategy parameters are read from the
        matching sub-table.
        """
        p = config.bollinger
        self._period = p.period
        self._std_dev = p.std_dev
        self._min_bw_pct = p.min_band_width_pct
        self._fee_pct = p.fee_pct
        self._stop_loss_pct = p.stop_loss_pct
        self._stop_on_tick = p.stop_on_tick
        self._candles = CandleBuilder(timeframe_minutes=60)
        self._trend_filter = p.trend_filter_enabled
        self._trend_period = p.trend_ema_period
        self._trend_tf = p.trend_timeframe_minutes
        self._trend_candles = (
            CandleBuilder(timeframe_minutes=self._trend_tf) if self._trend_filter else None
        )
        self._in_position = False
        self._entry_price: float | None = None
        self._db_path: str | None = None
        self._pair: str | None = None
        self._mode: str | None = None
        # (entry price, entry fee per unit) for the open position, read from the
        # trade log. Keyed on the price so a rollback or a new entry invalidates it.
        self._entry_fee: tuple[float, float] | None = None
        self.last_band_width: float | None = None

    def restore(self, db_path: str, pair: str, *, mode: str) -> None:
        """Rebuild indicator history and position state from the database.

        Called once at startup. Without it a strategy would need hours of live
        ticks before its indicators were usable, and would have forgotten whether
        it holds a position.
        """
        self._db_path = db_path
        self._pair = pair
        self._mode = mode
        candles = database.query_candles(db_path, pair, 60, self._period + 10)
        if candles:
            self._candles.load(candles)
        if self._trend_candles is not None:
            trend_candles = database.query_candles(
                db_path, pair, self._trend_tf, self._trend_period + 10
            )
            if trend_candles:
                self._trend_candles.load(trend_candles)
        trades = database.query_trades(db_path, pair=pair, mode=mode, strategy=self.name)
        if trades and trades[-1].side == Side.BUY:
            self._in_position = True
            self._entry_price = trades[-1].price

    def _entry_fee_per_unit(self, entry_price: float) -> float:
        """Entry fee per unit of the open position.

        Read from the recorded buy, so a maker-filled entry is charged its real
        0.40% rather than the taker rate the exit pays (#42). Falls back to
        `fee_pct` while no fee is recorded: before the fill lands, or on a row
        from before fees were tracked. The fallback is not cached, so the
        recorded fee is picked up once it appears.
        """
        if self._entry_fee is not None and self._entry_fee[0] == entry_price:
            return self._entry_fee[1]
        fallback = entry_price * self._fee_pct / 100
        if self._db_path is None or self._pair is None or self._mode is None:
            return fallback
        trades = database.query_trades(self._db_path, pair=self._pair, mode=self._mode,
                                       strategy=self.name)
        last = trades[-1] if trades else None
        if last is None or last.side != Side.BUY or last.fee is None or last.quantity <= 0:
            return fallback
        per_unit = last.fee / last.quantity
        self._entry_fee = (entry_price, per_unit)
        return per_unit

    def _trend_is_up(self) -> bool:
        """True when the higher-timeframe trend EMA is rising. Conservative during warmup."""
        if self._trend_candles is None:
            return True
        closes = [c.close for c in self._trend_candles.candles]
        trend = ema(closes, self._trend_period)
        if len(trend) < 2:
            return False
        return trend[-1] > trend[-2]

    def evaluate(self, tick: PriceTick) -> Signal | None:
        """Decide on a completed candle.

        Entry requires a close above the upper band, widening bands, a minimum
        band width, and a rising higher-timeframe trend if that filter is on.
        Exit is the stop-loss first, then a close below the middle band — but
        the small-profit gate blocks that second path when the move would not
        clear two legs of fees, which is why a zero stop means holding losers.

        Returns:
        A signal to propose, or None. Most ticks return None — a decision is
        only made when a candle completes.
        """
        completed = self._candles.add_tick(tick)
        if completed is not None and self._db_path is not None:
            database.insert_candle(self._db_path, completed)
        if self._trend_candles is not None:
            trend_completed = self._trend_candles.add_tick(tick)
            if trend_completed is not None and self._db_path is not None:
                database.insert_candle(self._db_path, trend_completed)
        if (
            self._stop_on_tick
            and self._in_position
            and self._stop_loss_pct > 0
            and self._entry_price is not None
            and tick.last <= self._entry_price * (1 - self._stop_loss_pct / 100)
        ):
            self._arm_rollback()
            self._in_position = False
            self._entry_price = None
            return Signal.SELL
        if completed is None:
            return None
        candles = self._candles.candles
        if len(candles) < self._period + 2:
            return None
        closes = [c.close for c in candles]
        curr = bollinger_bands(closes, self._period, self._std_dev)
        prev = bollinger_bands(closes[:-1], self._period, self._std_dev)
        if curr is None or prev is None:
            return None
        curr_upper, curr_mid, curr_lower = curr
        prev_upper, _, prev_lower = prev
        curr_width = curr_upper - curr_lower
        prev_width = prev_upper - prev_lower
        curr_bw_pct = curr_width / curr_mid * 100 if self._min_bw_pct else 0.0
        last_close = candles[-1].close
        if not self._in_position:
            if last_close > curr_upper:
                # A close above the band that does not become a trade is the near-miss
                # a trade drought is made of. Name why, so a quiet market and a bug
                # can be told apart from the logs (#17).
                blocked = []
                if curr_width <= prev_width:
                    blocked.append(f"bands not widening ({curr_width:.2f} <= {prev_width:.2f})")
                if curr_bw_pct < self._min_bw_pct:
                    blocked.append(f"band width {curr_bw_pct:.2f}% < {self._min_bw_pct:.2f}%")
                if not self._trend_is_up():
                    blocked.append(f"{self._trend_tf}m trend not rising")
                if blocked:
                    logger.info("Breakout suppressed %s close=%.2f upper=%.2f: %s",
                                tick.pair, last_close, curr_upper, "; ".join(blocked))
            if (
                last_close > curr_upper
                and curr_width > prev_width
                and curr_bw_pct >= self._min_bw_pct
                and self._trend_is_up()
            ):
                self._arm_rollback()
                self._in_position = True
                self._entry_price = last_close
                self.last_band_width = round(curr_width, 4)
                return Signal.BUY
        else:
            # Stop-loss: cut a losing position regardless of the small-profit gate below.
            # Without this, the gate blocks every loss-making exit and bags are held forever.
            if (
                self._stop_loss_pct > 0
                and self._entry_price is not None
                and last_close <= self._entry_price * (1 - self._stop_loss_pct / 100)
            ):
                self._arm_rollback()
                self._in_position = False
                self._entry_price = None
                self.last_band_width = round(curr_width, 4)
                return Signal.SELL
            if last_close < curr_mid:
                # Fees are a percentage of each leg's notional, so position size
                # cancels out: the move itself must beat both legs' fee (#25). The
                # exit is a market order at `fee_pct`; the entry pays what it was
                # recorded as paying (#42).
                if (
                    self._fee_pct > 0
                    and self._entry_price is not None
                    and last_close - self._entry_price
                    < self._entry_fee_per_unit(self._entry_price)
                    + last_close * self._fee_pct / 100
                ):
                    return None
                self._arm_rollback()
                self._in_position = False
                self._entry_price = None
                self.last_band_width = round(curr_width, 4)
                return Signal.SELL
        return None
