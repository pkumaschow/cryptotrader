"""Stored pnl follows one convention: FIFO lots, held quantity only, net of fees (#29)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from cryptotrader import statistics
from cryptotrader.db import database
from cryptotrader.models import Side, Trade

T0 = datetime(2026, 5, 11, tzinfo=UTC)


def add(db, side, price, qty, hours, pair="BTC/USD", strategy="bollinger",
        mode="production", pnl=None, fee=None) -> int:
    return database.insert_trade(db, Trade(
        pair=pair, side=side, price=price, quantity=qty, mode=mode, strategy=strategy,
        timestamp=T0 + timedelta(hours=hours), pnl=pnl, fee=fee))


def stored(db, mode="production") -> dict[int, float | None]:
    return {t.id: t.pnl for t in database.query_trades(db, mode=mode) if t.side == Side.SELL}


def test_oversized_sell_earns_pnl_only_on_what_was_held(tmp_db):
    """A pre-2026-08-26 0.001 BTC sell against a 0.00060848 buy."""
    add(tmp_db, Side.BUY, 82_171.9, 0.00060848, 0)
    sid = add(tmp_db, Side.SELL, 64_451.2, 0.001, 1, pnl=-17.7207)

    statistics.recompute_recorded_pnl(tmp_db)

    gross = (64_451.2 - 82_171.9) * 0.00060848                # -10.78, as #29 states
    buy_fee = 82_171.9 * 0.00060848 * 0.008                   # whole lot closed
    sell_fee = 64_451.2 * 0.00060848 * 0.008                  # only the held share
    assert stored(tmp_db)[sid] == pytest.approx(gross - buy_fee - sell_fee)
    assert stored(tmp_db)[sid] == pytest.approx(-11.4964, abs=1e-4)


def test_unbacked_sell_stays_null(tmp_db):
    sid = add(tmp_db, Side.SELL, 77_372.1, 0.001, 0)
    assert statistics.recompute_recorded_pnl(tmp_db) == []
    assert stored(tmp_db)[sid] is None


def test_gross_values_are_replaced_with_net(tmp_db):
    add(tmp_db, Side.BUY, 75_769.9, 0.001, 0)
    sid = add(tmp_db, Side.SELL, 75_538.5, 0.001, 1, pnl=-0.2314)  # gross, as stored

    changed = statistics.recompute_recorded_pnl(tmp_db)

    assert [t.id for t, _ in changed] == [sid]
    assert stored(tmp_db)[sid] == pytest.approx(-1.4419, abs=1e-4)


def test_recompute_is_idempotent(tmp_db):
    add(tmp_db, Side.BUY, 50_000, 0.001, 0)
    add(tmp_db, Side.SELL, 60_000, 0.001, 1, pnl=1.0)
    assert len(statistics.recompute_recorded_pnl(tmp_db)) == 1
    assert statistics.recompute_recorded_pnl(tmp_db) == []


def test_dry_run_writes_nothing(tmp_db):
    add(tmp_db, Side.BUY, 50_000, 0.001, 0)
    sid = add(tmp_db, Side.SELL, 60_000, 0.001, 1, pnl=1.0)
    assert len(statistics.recompute_recorded_pnl(tmp_db, apply=False)) == 1
    assert stored(tmp_db)[sid] == 1.0


def test_what_the_executor_records_needs_no_repair(tmp_db):
    """New sells are priced by the same matcher, so a start never rewrites them."""
    add(tmp_db, Side.BUY, 50_000, 0.001, 0, fee=0.40)
    pnl = statistics.realized_pnl_for_sell("BTC/USD", "production", 60_000, 0.001,
                                           strategy="bollinger", db_path=tmp_db,
                                           sell_fee=0.48)
    add(tmp_db, Side.SELL, 60_000, 0.001, 1, pnl=pnl, fee=0.48)
    assert statistics.recompute_recorded_pnl(tmp_db) == []


def test_a_sell_spanning_two_lots_closes_both(tmp_db):
    add(tmp_db, Side.BUY, 100.0, 0.5, 0, pair="SOL/USD", fee=0.0)
    add(tmp_db, Side.BUY, 110.0, 0.5, 1, pair="SOL/USD", fee=0.0)
    sid = add(tmp_db, Side.SELL, 120.0, 1.0, 2, pair="SOL/USD", fee=0.0)

    statistics.recompute_recorded_pnl(tmp_db)

    assert stored(tmp_db)[sid] == pytest.approx(10.0 + 5.0)


def test_a_partial_sell_leaves_the_rest_of_the_lot_open(tmp_db):
    add(tmp_db, Side.BUY, 100.0, 1.0, 0, pair="SOL/USD", fee=1.0)
    first = add(tmp_db, Side.SELL, 110.0, 0.5, 1, pair="SOL/USD", fee=0.0)
    second = add(tmp_db, Side.SELL, 90.0, 0.5, 2, pair="SOL/USD", fee=0.0)

    statistics.recompute_recorded_pnl(tmp_db)

    assert stored(tmp_db)[first] == pytest.approx(5.0 - 0.5)
    assert stored(tmp_db)[second] == pytest.approx(-5.0 - 0.5), "the old matcher left it NULL"


def test_rounding_dust_does_not_keep_a_lot_open(tmp_db):
    """Trade 2455 sold 0.0198646 against a 0.019864602866 buy."""
    add(tmp_db, Side.BUY, 2_517.04, 0.019864602866, 0, pair="ETH/USD", fee=0.0)
    add(tmp_db, Side.SELL, 2_626.99, 0.0198646, 1, pair="ETH/USD", fee=0.0)
    add(tmp_db, Side.BUY, 2_689.1, 0.0185935, 2, pair="ETH/USD", fee=0.0)
    sid = add(tmp_db, Side.SELL, 2_739.43, 0.0185935, 3, pair="ETH/USD", fee=0.0)

    statistics.recompute_recorded_pnl(tmp_db)

    assert stored(tmp_db)[sid] == pytest.approx((2_739.43 - 2_689.1) * 0.0185935)


def test_lots_are_kept_per_strategy(tmp_db):
    """Test mode runs every strategy on every pair; each closes its own buy."""
    add(tmp_db, Side.BUY, 100.0, 1.0, 0, strategy="ema", mode="test", fee=0.0)
    add(tmp_db, Side.BUY, 200.0, 1.0, 1, strategy="bollinger", mode="test", fee=0.0)
    sid = add(tmp_db, Side.SELL, 210.0, 1.0, 2, strategy="bollinger", mode="test", fee=0.0)

    statistics.recompute_recorded_pnl(tmp_db)

    assert stored(tmp_db, mode="test")[sid] == pytest.approx(10.0), "not 110 against ema's buy"


def test_compute_total_matches_the_stored_column(tmp_db):
    add(tmp_db, Side.BUY, 82_171.9, 0.00060848, 0)
    add(tmp_db, Side.SELL, 64_451.2, 0.001, 1)
    add(tmp_db, Side.SELL, 77_372.1, 0.001, 2)                 # unbacked
    add(tmp_db, Side.BUY, 80_638.8, 0.00062004, 3)
    add(tmp_db, Side.SELL, 85_665.4, 0.00062004, 4)

    statistics.recompute_recorded_pnl(tmp_db)

    total = statistics.compute(mode="production", db_path=tmp_db).total_pnl
    assert total == pytest.approx(sum(p for p in stored(tmp_db).values() if p is not None))
