"""Derived views over the trade log: P&L, win rate, and open positions.

`open_position_quantity` is the authority on what is currently held, and floors
the running total at zero on each sell so a historical over-sell cannot carry a
negative balance forward and swallow the next buy. Anything else computing
holdings should match it.

P&L is FIFO-matched on the closing leg and **net of fees** on both legs, so
the daily loss limit sees what a round trip actually cost (#41). Rows recorded
before fees were tracked carry no fee and are charged at the historic taker
rate: every trade before maker entries was a market order.

A sell closes only the quantity its open lots hold (#29). Before 2026-08-26 sells
were sized from the static config lot, not the position, so some disposed of
coin the trade log never bought. That excess earns no P&L here, and the stored
`pnl` column is recomputed from the log on every bot start
(`recompute_recorded_pnl`), so it always follows this convention.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

from cryptotrader.config import get_settings
from cryptotrader.db import database
from cryptotrader.models import Side, StatsResult, Trade

#: Rate charged to legs recorded before `fee` was stored. All of them were
#: market orders at the account's taker tier.
HISTORIC_TAKER_FEE_PCT = 0.80


def leg_fee(trade: Trade) -> float:
    """USD fee paid on one leg: the recorded fee, else the historic taker rate."""
    if trade.fee is not None:
        return trade.fee
    return trade.price * trade.quantity * HISTORIC_TAKER_FEE_PCT / 100


#: Quantities are rounded to 8 dp, so smaller remainders are dust, not a lot.
_QTY_EPS = 1e-8


def _close(lots: list[list], sell_price: float, sell_quantity: float,
           sell_fee: float) -> float | None:
    """Close a sell FIFO against open `lots` ([buy, qty_left], oldest first; mutated).

    Each lot closed bears its share of its own entry fee. Quantity beyond what
    the lots hold is not matched, and its share of the sell fee is left out with
    it. None when no lot was open.
    """
    if not lots or sell_quantity <= 0:
        return None
    remaining, closed, pnl = sell_quantity, 0.0, 0.0
    while lots and remaining > _QTY_EPS:
        buy, left = lots[0]
        q = min(left, remaining)
        share = q / buy.quantity if buy.quantity > 0 else 1.0
        pnl += (sell_price - buy.price) * q - leg_fee(buy) * share
        closed += q
        remaining -= q
        if left - q <= _QTY_EPS:
            lots.pop(0)
        else:
            lots[0][1] = left - q
    return pnl - sell_fee * (closed / sell_quantity)


def realized(trades: list[Trade]) -> list[tuple[Trade, float | None]]:
    """Each sell in `trades` (oldest first) with its realized P&L, None if unbacked.

    Lots are kept per (pair, strategy): test mode runs every strategy on every
    pair, and the executor sizes and prices a sell within its own strategy.
    """
    return _replay(trades)[0]


def open_lots(trades: list[Trade]) -> dict[tuple[str, str], list[list]]:
    """Lots still open after `trades` (oldest first), keyed by (pair, strategy).

    Each lot is [buy, qty_left], oldest first: the same matching `realized()`
    uses, so unrealised P&L on these lots and realized P&L on their eventual
    sells add up. Fully closed keys are dropped.
    """
    return {k: v for k, v in _replay(trades)[1].items() if v}


def _replay(trades: list[Trade]) -> tuple[list[tuple[Trade, float | None]],
                                           dict[tuple[str, str], list[list]]]:
    lots: dict[tuple[str, str], list[list]] = {}
    out: list[tuple[Trade, float | None]] = []
    for t in trades:
        key = (t.pair, t.strategy)
        if t.side == Side.BUY:
            lots.setdefault(key, []).append([t, t.quantity])
        else:
            out.append((t, _close(lots.get(key, []), t.price, t.quantity, leg_fee(t))))
    return out, lots


def recompute_recorded_pnl(db_path: str, apply: bool = True,
                           tolerance: float = 0.005) -> list[tuple[Trade, float | None]]:
    """Bring every stored sell `pnl` in line with `realized()`, all modes.

    Returns the sells whose stored value differed (before any write), each with
    its recomputed P&L. Idempotent: a log already in line is left untouched.
    """
    changed: list[tuple[Trade, float | None]] = []
    for mode in {t.mode for t in database.query_trades(db_path)}:
        for sell, pnl in realized(database.query_trades(db_path, mode=mode)):
            old = sell.pnl
            same = (old is None and pnl is None) or (
                old is not None and pnl is not None and abs(old - pnl) <= tolerance)
            if not same:
                changed.append((sell, pnl))
    if apply and changed:
        database.update_trade_pnl(db_path, [(t.id, p) for t, p in changed])
    return changed


def _aware(ts: datetime) -> datetime:
    """Timestamps are stored in UTC; older rows and CLI dates may lack the zone."""
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


def compute(pair: str | None = None, mode: str = "test",
            strategy: str | None = None,
            since: datetime | None = None,
            until: datetime | None = None,
            db_path: str | None = None) -> StatsResult:
    """Aggregate realized performance over the trade log.

    Round trips are FIFO-matched: each sell closes the oldest open buy. P&L is
    **net of fees** on both legs (see `leg_fee`).

    Args:
    mode: Which trade set to measure — 'production' or 'test'.
    strategy: Restrict to one strategy, or None for all.
    pair: Restrict to one pair, or None for all.
    since: Only count trades at or after this time. A sell in the window is
        matched against buys from before it, so a position opened yesterday and
        closed today realizes today: the daily loss limit depends on that.
    db_path: Database to read; defaults to the configured path.
    """
    path = db_path if db_path is not None else get_settings().database.path
    since = _aware(since) if since is not None else None
    history = database.query_trades(
        path, pair=pair, mode=mode, strategy=strategy, until=until,
    )
    trades = [t for t in history if since is None or _aware(t.timestamp) >= since]
    if not trades:
        return StatsResult(total_trades=0, win_rate=0.0, total_pnl=0.0,
                           avg_gain=0.0, avg_loss=0.0, pair=pair, strategy=strategy)
    gains: list[float] = []
    losses: list[float] = []
    buys = sum(1 for t in trades if t.side == Side.BUY)
    sells = len(trades) - buys
    for sell, pnl in realized(history):
        if since is not None and _aware(sell.timestamp) < since:
            continue
        if pnl is not None:
            (gains if pnl >= 0 else losses).append(pnl)
    completed = len(gains) + len(losses)
    win_rate = (len(gains) / completed * 100) if completed > 0 else 0.0
    return StatsResult(
        total_trades=completed, win_rate=win_rate,
        total_pnl=sum(gains) + sum(losses),
        avg_gain=sum(gains) / len(gains) if gains else 0.0,
        avg_loss=sum(losses) / len(losses) if losses else 0.0,
        buys=buys, sells=sells,
        pair=pair, strategy=strategy,
    )


def realized_pnl_for_sell(
    pair: str,
    mode: str,
    sell_price: float,
    sell_quantity: float,
    strategy: str | None = None,
    db_path: str | None = None,
    sell_fee: float | None = None,
) -> float | None:
    """Realized P&L for a sell about to be recorded.

    FIFO-matched against the oldest still-open buy for this pair/mode(/strategy),
    using the same convention as compute(): net of both legs' fees. `sell_fee`
    defaults to the historic taker rate on the sell notional. Returns None when
    there is no open buy to close (so the caller stores NULL rather than a bogus 0.0).
    """
    path = db_path if db_path is not None else get_settings().database.path
    prior = database.query_trades(path, pair=pair, mode=mode, strategy=strategy)
    lots: list[list] = []
    for t in prior:
        if t.side == Side.BUY:
            lots.append([t, t.quantity])
        else:
            _close(lots, t.price, t.quantity, leg_fee(t))
    if sell_fee is None:
        sell_fee = sell_price * sell_quantity * HISTORIC_TAKER_FEE_PCT / 100
    return _close(lots, sell_price, sell_quantity, sell_fee)


def open_position_quantity(
    pair: str,
    mode: str,
    strategy: str | None = None,
    db_path: str | None = None,
) -> float:
    """Quantity of `pair` currently held according to the trade log.

    Walks the trades in order: buys add, sells subtract. The running total is
    floored at zero on each sell so that a historical over-sell — the sizing bug
    that let sells use the static config lot while buys used `budget_usd` — does
    not carry a negative balance forward and silently swallow the next buy.

    Rounded down to 8 dp so float drift can never ask the exchange to sell a
    hair more than is actually held.
    """
    path = db_path if db_path is not None else get_settings().database.path
    prior = database.query_trades(path, pair=pair, mode=mode, strategy=strategy)
    qty = 0.0
    for t in prior:
        if t.side == Side.BUY:
            qty += t.quantity
        else:
            qty = max(0.0, qty - t.quantity)
    return math.floor(qty * 1e8) / 1e8


def daily_pnl(mode: str = "test", db_path: str | None = None) -> float:
    """Return realized P&L for completed round-trips since UTC midnight today."""
    today_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return compute(mode=mode, since=today_start, db_path=db_path).total_pnl


def all_strategies(mode: str = "test") -> list[str]:
    """Distinct strategy names appearing in the trade log for `mode`."""
    settings = get_settings()
    trades = database.query_trades(settings.database.path, mode=mode)
    return sorted({t.strategy for t in trades})
