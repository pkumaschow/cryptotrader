"""Open positions panel (#44): what is held now, re-priced on each tick."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from textual.app import App, ComposeResult
from textual.widgets import DataTable

from cryptotrader.config import CurrencyConfig
from cryptotrader.models import PriceTick, Side, Trade
from cryptotrader.statistics import realized
from cryptotrader.tui.positions_panel import PositionsPanel, mark, positions_from_trades

T0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)

CURRENCIES = {
    "BTC/USD": CurrencyConfig(
        strategy="bollinger", quantity=0.001, max_order_usd=500,
        bollinger={"stop_loss_pct": 10.0, "fee_pct": 0.80}),
    "ETH/USD": CurrencyConfig(strategy="bollinger", quantity=0.03, max_order_usd=500),
}


def _t(side, price, qty, minutes, pair="BTC/USD", strategy="bollinger", fee=None):
    return Trade(pair=pair, side=side, price=price, quantity=qty, mode="production",
                 strategy=strategy, timestamp=T0 + timedelta(minutes=minutes), fee=fee)


def test_open_position_marks_net_of_both_fees():
    trades = [_t(Side.BUY, 90000.0, 0.0005, 0, fee=0.18)]
    [pos] = positions_from_trades(trades, CURRENCIES)
    assert pos.quantity == pytest.approx(0.0005)
    assert pos.avg_entry == 90000.0
    assert pos.opened_at == T0
    assert pos.stop_price == pytest.approx(81000.0)

    m = mark(pos, 92000.0)
    # +1.00 gross, -0.18 recorded maker entry, -0.368 taker exit at 0.80%
    assert m.unrealised == pytest.approx(1.00 - 0.18 - 0.368)
    assert m.stop_distance_pct == pytest.approx((92000 - 81000) / 92000 * 100)


def test_unrealised_matches_what_the_sell_would_realize():
    trades = [_t(Side.BUY, 90000.0, 0.0005, 0, fee=0.18),
              _t(Side.BUY, 88000.0, 0.0005, 60)]
    [pos] = positions_from_trades(trades, CURRENCIES)
    bid = 91000.0
    sell = _t(Side.SELL, bid, 0.001, 120, fee=bid * 0.001 * 0.008)
    [(_, realized_pnl)] = realized([*trades, sell])
    assert mark(pos, bid).unrealised == pytest.approx(realized_pnl)
    # The stop follows the latest entry, as the strategy restores it.
    assert pos.stop_price == pytest.approx(88000.0 * 0.9)
    assert pos.opened_at == T0


def test_flat_after_a_full_sell_and_partial_sell_leaves_remainder():
    flat = [_t(Side.BUY, 90000.0, 0.0005, 0), _t(Side.SELL, 91000.0, 0.0005, 30)]
    assert positions_from_trades(flat, CURRENCIES) == []

    partial = [_t(Side.BUY, 3000.0, 0.02, 0, pair="ETH/USD"),
               _t(Side.SELL, 3100.0, 0.005, 30, pair="ETH/USD")]
    [pos] = positions_from_trades(partial, CURRENCIES)
    assert pos.quantity == pytest.approx(0.015)
    assert pos.stop_price is None       # ETH has stop_loss_pct 0 in this config
    assert mark(pos, 3000.0).stop_distance_pct is None


def test_manual_buy_shows_without_a_stop():
    trades = [_t(Side.BUY, 150.0, 0.3, 0, pair="SOL/USD", strategy="manual")]
    [pos] = positions_from_trades(trades, CURRENCIES)
    assert pos.strategy == "manual" and pos.stop_price is None


class _Host(App):
    def compose(self) -> ComposeResult:
        yield PositionsPanel(id="positions-panel")


def _rows(app) -> list[list[str]]:
    table = app.query_one("#positions-table", DataTable)
    return [[str(c) for c in table.get_row_at(i)] for i in range(table.row_count)]


async def _no_db(self):  # the panel's 10 s DB refresh, kept out of these tests
    return None


async def test_panel_reprices_open_position_on_each_tick(monkeypatch):
    monkeypatch.setattr(PositionsPanel, "refresh_positions", _no_db)
    app = _Host()
    async with app.run_test() as pilot:
        panel = app.query_one(PositionsPanel)
        panel._positions = positions_from_trades(
            [_t(Side.BUY, 90000.0, 0.0005, 0, fee=0.18)], CURRENCIES)
        panel._render_rows()
        await pilot.pause()
        [row] = _rows(app)
        assert row[0] == "BTC/USD" and row[5] == "…"     # no tick yet

        panel.update_tick(PriceTick(pair="BTC/USD", bid=92000.0, ask=92010.0, last=92005.0))
        await pilot.pause()
        [row] = _rows(app)
        assert row[5] == "92,000.00" and "+0.45" in row[6] and "81,000.00" in row[7]

        panel.update_tick(PriceTick(pair="BTC/USD", bid=88000.0, ask=88010.0, last=88005.0))
        await pilot.pause()
        [row] = _rows(app)
        assert "-1.53" in row[6]


async def test_panel_says_flat_when_nothing_is_held(monkeypatch):
    monkeypatch.setattr(PositionsPanel, "refresh_positions", _no_db)
    app = _Host()
    async with app.run_test() as pilot:
        panel = app.query_one(PositionsPanel)
        panel._positions = []
        panel._render_rows()
        panel.update_tick(PriceTick(pair="BTC/USD", bid=92000.0, ask=92010.0, last=92005.0))
        await pilot.pause()
        [row] = _rows(app)
        assert "flat" in row[0]
