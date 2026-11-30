"""Past 7 Days panel (#54): counts only the active mode's trades."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from cryptotrader.db import database
from cryptotrader.models import Side, Trade
from cryptotrader.tui.weekly_summary_panel import weekly_counts

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
PAIRS = ["BTC/USD", "ETH/USD", "SOL/USD"]


def _t(side, mode, days_ago, pair="BTC/USD"):
    return Trade(pair=pair, side=side, price=100.0, quantity=0.1, mode=mode,
                 strategy="bollinger", timestamp=NOW - timedelta(days=days_ago))


def _db(tmp_path, trades) -> str:
    path = str(tmp_path / "t.db")
    database.init_db(path)
    for t in trades:
        database.insert_trade(path, t)
    return path


def test_counts_only_the_active_mode(tmp_path):
    db = _db(tmp_path, [
        _t(Side.BUY, "production", 1), _t(Side.SELL, "production", 0.5),
        _t(Side.BUY, "test", 1.1), _t(Side.BUY, "test", 2), _t(Side.SELL, "test", 1.2),
        _t(Side.BUY, "test", 3, pair="ETH/USD"),
    ])
    assert weekly_counts(db, PAIRS, "production", now=NOW) == [
        ("BTC/USD", 1, 1), ("ETH/USD", 0, 0), ("SOL/USD", 0, 0), ("TOTAL", 1, 1)]
    assert weekly_counts(db, PAIRS, "test", now=NOW) == [
        ("BTC/USD", 2, 1), ("ETH/USD", 1, 0), ("SOL/USD", 0, 0), ("TOTAL", 3, 1)]


def test_ignores_trades_older_than_seven_days(tmp_path):
    db = _db(tmp_path, [_t(Side.BUY, "production", 8), _t(Side.BUY, "production", 6)])
    assert weekly_counts(db, PAIRS, "production", now=NOW)[-1] == ("TOTAL", 1, 0)


def test_pair_no_longer_configured_still_counts(tmp_path):
    db = _db(tmp_path, [_t(Side.BUY, "production", 1, pair="XRP/USD")])
    rows = weekly_counts(db, PAIRS, "production", now=NOW)
    assert ("XRP/USD", 1, 0) in rows and rows[-1] == ("TOTAL", 1, 0)
