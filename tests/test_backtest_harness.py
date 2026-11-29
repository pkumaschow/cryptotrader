"""The backtest harness replays what the live strategy could actually see (#52)."""
from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backtest as bt

T0 = datetime(2026, 11, 23, 0, 0, tzinfo=UTC)


def _h(hours: int) -> datetime:
    return T0 + timedelta(hours=hours)


def test_trend_verdict_waits_for_the_4h_candle_to_complete():
    # 4h candle starting 12:00 completes at 16:00.
    trend = [(_h(8) + timedelta(hours=4), False), (_h(12) + timedelta(hours=4), True)]
    # Hourly candle 13:00 is decided at 14:00: the 12:00 4h candle is still open.
    assert bt.trend_up_at(trend, _h(13)) is False
    # Hourly candle 15:00 is decided at 16:00, the same tick the 4h candle closes.
    assert bt.trend_up_at(trend, _h(15)) is True


def test_trend_series_keys_by_completion_and_uses_the_restore_window():
    c240 = [(_h(4 * i), 100.0 + i) for i in range(80)]
    series = bt.trend_series(c240, period=50, tf_minutes=240)
    assert series[0][0] == _h(4)              # completed_at, not start
    assert series[-1][1] is True              # steadily rising closes


def test_refusal_maps_to_the_candle_that_signalled_it():
    rows = [("SOL/USD", "2026-11-23T14:00:05+00:00"),    # market-time refusal
            ("BTC/USD", "2026-11-04T16:05:08+00:00")]    # maker expiry, 5 min later
    out = bt._refused_candles(rows)
    assert out["SOL/USD"] == {_h(13)}
    assert out["BTC/USD"] == {datetime(2026, 11, 4, 15, tzinfo=UTC)}


def test_refused_signal_stays_flat_then_reenters_on_the_next_candle():
    # Flat history, then a jump that breaks the upper band twice running.
    closes = [100.0] * 30 + [100.5, 99.5] * 10 + [110.0, 112.0, 112.5]
    c60 = [(_h(i), c) for i, c in enumerate(closes)]
    p = bt.Params(trend_filter=False, min_bw_pct=0.0)
    free = bt.run("X/USD", c60, [], p, 50.0, 0.0, "free")
    first_buy = free.trades[0].ts
    refused = bt.run("X/USD", c60, [], p, 50.0, 0.0, "refused", refused={first_buy})
    assert refused.trades and refused.trades[0].ts > first_buy


def test_flat_gate_switches_to_percentage_on_the_day_production_did():
    p = bt.Params(legacy_flat_gate_usd=0.60, flat_gate_until=_h(10))
    # A +2.0 move on 0.5 units is +$1.00. The flat gate wants 2 x $0.60; the
    # percentage gate wants a move of (100 + 102) x 0.8% = 1.616 per unit.
    entry, close, qty = 100.0, 102.0, 0.5
    assert bt._clears_fees(p, _h(9), close, entry, qty) is False   # flat: 1.00 < 1.20
    assert bt._clears_fees(p, _h(11), close, entry, qty) is True   # pct: 2.0 >= 1.616


def test_daily_gate_uses_completed_days_only():
    # Falling for 30 days, then one strong up day still in progress.
    c60 = []
    for d in range(30):
        for h in range(24):
            c60.append((T0 + timedelta(days=d, hours=h), 200.0 - d))
    c60.append((T0 + timedelta(days=30, hours=1), 500.0))
    series = bt.daily_series(c60, period=20, mode="ema_rising")
    # The open day 30 is not in the series; the last completed day is falling.
    assert series[-1][0] == T0 + timedelta(days=30)
    assert series[-1][1] is False


def test_atr_stop_needs_high_low():
    c60 = [(_h(i), 100.0) for i in range(40)]
    p = bt.Params(trend_filter=False, stop_mode="atr", atr_mult=6.0)
    try:
        bt.run("X/USD", c60, [], p, 50.0, 0.0, "atr")
    except ValueError as exc:
        assert "hl" in str(exc)
    else:
        raise AssertionError("expected ValueError without highs and lows")
