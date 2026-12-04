"""Signal logic of the candidate strategies in scripts/backtest_alt.py (#55, #56)."""
from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backtest_alt as alt

D0 = datetime(2026, 6, 1, tzinfo=UTC)


def _days(closes: list[float]) -> list[alt.Day]:
    return [alt.Day(D0 + timedelta(days=i), c, c, c) for i, c in enumerate(closes)]


def test_daily_bars_take_high_low_close_and_drop_the_open_day():
    c60 = [(D0 + timedelta(hours=h), 100.0 + h) for h in range(30)]
    hl = {t: (c + 5, c - 5) for t, c in c60}
    days = alt.daily_bars(c60, hl)
    assert len(days) == 1  # day two is still open
    assert (days[0].high, days[0].low, days[0].close) == (128.0, 95.0, 123.0)
    assert days[0].done == D0 + timedelta(days=1)


def test_donchian_buys_a_new_high_and_sells_a_new_low():
    closes = [100.0] * 5 + [110.0] + [111.0] * 3 + [90.0]
    res = alt.donchian("X", _days(closes), entry_n=5, exit_n=3, stop_pct=0.0,
                       trade_from=D0, variant="t", fee_pct=0.0)
    assert [(t.side, t.price, t.reason) for t in res.trades] == [
        ("buy", 110.0, "channel_high"), ("sell", 90.0, "channel_low")]
    assert res.net < 0


def test_donchian_stop_fires_before_the_channel_exit():
    closes = [100.0] * 5 + [110.0, 98.0]
    res = alt.donchian("X", _days(closes), entry_n=5, exit_n=5, stop_pct=10.0,
                       trade_from=D0, variant="t", fee_pct=0.0)
    assert res.trades[-1].reason == "stop_loss"


def test_open_position_is_closed_at_the_last_close():
    res = alt.donchian("X", _days([100.0] * 5 + [120.0, 130.0]), entry_n=5, exit_n=5,
                       stop_pct=0.0, trade_from=D0, variant="t", fee_pct=0.0)
    assert res.trades[-1].reason == "end"
    assert round(res.gross, 6) == round((130.0 - 120.0) * 50.0 / 120.0, 6)


def test_rotation_holds_the_strongest_pair_and_goes_to_cash_when_all_fall():
    up_then_down = [100.0, 110.0, 120.0, 100.0, 90.0]
    flat_then_down = [100.0, 101.0, 102.0, 95.0, 85.0]
    series = {"A": _days(up_then_down), "B": _days(flat_then_down)}
    res = alt.rotation(series, lookback=1, every_days=1, trade_from=D0,
                       variant="t", fee_pct=0.0)
    sides = [(t.side, t.reason) for t in res.trades]
    assert sides[0] == ("buy", "momentum:A")
    # A turns negative and B is worse, so the next move is to cash, not into B.
    assert sides[1] == ("sell", "rotate:A")
    assert len(res.trades) == 2


def _windows(nets: dict[str, tuple[float, float]], trips: int = 10):
    """Two windows of combined results: {name: (full_net, recent_net)}."""
    names = [*alt.COMPARATORS, *alt.DONCHIAN, *alt.ROTATION]
    return {
        label: {n: alt.bt.Result(variant=n, pair="ALL", round_trips=trips,
                                 net=nets.get(n, (-100.0, -100.0))[i]) for n in names}
        for i, label in enumerate(("full", "recent"))
    }


def test_verdict_needs_to_beat_both_comparators_in_both_windows():
    don = list(alt.DONCHIAN)
    nets = {"baseline": (0.0, -20.0), "daily-ema20-rising": (10.0, 1.0)}
    nets |= {n: (15.0, 2.0) for n in don}           # the whole family is strong
    v = alt.verdicts(_windows(nets))
    assert v[don[0]] == "PASS"
    nets[don[0]] = (15.0, 0.5)                       # recent window under the gate
    assert alt.verdicts(_windows(nets))[don[0]].startswith("recent: NET")


def test_verdict_rejects_a_lone_winner_in_a_losing_family():
    rot = list(alt.ROTATION)
    nets = {"baseline": (0.0, 0.0), "daily-ema20-rising": (1.0, 1.0), rot[0]: (50.0, 50.0)}
    assert "unstable" in alt.verdicts(_windows(nets))[rot[0]]


def test_verdict_rejects_too_few_trades():
    don = list(alt.DONCHIAN)
    nets = {"baseline": (0.0, 0.0), "daily-ema20-rising": (1.0, 1.0)}
    nets |= {n: (9.0, 9.0) for n in don}
    v = alt.verdicts(_windows(nets, trips=alt.MIN_TRIPS - 1))
    assert "trips" in v[don[0]]


def test_fees_are_charged_on_both_legs():
    res = alt.donchian("X", _days([100.0] * 5 + [110.0, 110.0, 50.0]), entry_n=5,
                       exit_n=1, stop_pct=0.0, trade_from=D0, variant="t", fee_pct=1.0)
    qty = 50.0 / 110.0
    assert round(res.fees, 6) == round((110.0 + 50.0) * qty / 100, 6)
