"""Trading liveness in /health (#16)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from cryptotrader import health
from cryptotrader.db import database
from cryptotrader.models import Candle, Side, Trade

NOW = datetime(2026, 11, 27, 10, 30, tzinfo=UTC)
PAST_GRACE = health.STARTUP_GRACE_SECONDS + 1


def candle(db: str, pair: str, hours_ago: float) -> None:
    database.insert_candle(db, Candle(
        pair=pair, timeframe=60, open=1, high=1, low=1, close=1, tick_count=1,
        timestamp=NOW - timedelta(hours=hours_ago)))


def test_fresh_candles_are_ok(tmp_db):
    candle(tmp_db, "BTC/USD", 1.5)
    result = health._check_trading(tmp_db, ["BTC/USD"], "test", PAST_GRACE, now=NOW)
    assert result["status"] == "ok"
    assert result["pairs"]["BTC/USD"]["newest_candle_age_h"] == 1.5


def test_stale_candles_degrade_after_the_startup_grace(tmp_db):
    candle(tmp_db, "BTC/USD", 1.0)
    candle(tmp_db, "ETH/USD", 5.0)
    result = health._check_trading(tmp_db, ["BTC/USD", "ETH/USD"], "test", PAST_GRACE, now=NOW)
    assert result["status"] == "error"
    assert "ETH/USD" in result["detail"] and "BTC/USD" not in result["detail"]


def test_stale_candles_are_tolerated_just_after_a_restart(tmp_db):
    candle(tmp_db, "BTC/USD", 8.0)
    result = health._check_trading(tmp_db, ["BTC/USD"], "test", 60, now=NOW)
    assert result["status"] == "ok"


def test_a_pair_with_no_candles_is_not_judged(tmp_db):
    """Strategies that do not persist candles leave nothing to judge."""
    result = health._check_trading(tmp_db, ["SOL/USD"], "test", PAST_GRACE, now=NOW)
    assert result["status"] == "ok"
    assert result["pairs"]["SOL/USD"]["newest_candle_age_h"] is None


def test_open_position_age_and_last_trade_are_reported(tmp_db):
    candle(tmp_db, "BTC/USD", 1.0)
    database.insert_trade(tmp_db, Trade(pair="BTC/USD", side=Side.BUY, price=100, quantity=0.5,
                                        mode="test", timestamp=NOW - timedelta(hours=48)))
    result = health._check_trading(tmp_db, ["BTC/USD"], "test", PAST_GRACE, now=NOW)
    info = result["pairs"]["BTC/USD"]
    assert info["open_quantity"] == 0.5
    assert info["position_age_h"] == 48.0
    assert info["last_trade_age_h"] == 48.0


def test_a_query_failure_is_a_failed_check(tmp_path):
    result = health._check_trading(str(tmp_path / "missing" / "x.db"), ["BTC/USD"], "test",
                                   PAST_GRACE, now=NOW)
    assert result["status"] == "error"
