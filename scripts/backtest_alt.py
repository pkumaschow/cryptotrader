#!/usr/bin/env python3
"""Backtest non-bollinger strategies against the same candles and fee model.

`backtest.py` replays the live bollinger strategy and proves it with
`--validate`. This script measures candidate replacements (#55-#59) on the same
snapshot, the same taker fee and the same `Result` shape, and prints the live
baseline and the #52 daily-EMA20 gate beside them, so every row is comparable.

Daily strategies decide when a UTC day completes and fill at that day's last
hourly close, the same convention the hourly harness uses. A position still
open at the end of the window is closed at the last close (reason "end"), so a
strategy that is in the market is not flattered by leaving its loss unrealised.

Usage:
    ./scripts/backtest_alt.py --db snap.db
    ./scripts/backtest_alt.py --db snap.db --since 2026-08-26
    ./scripts/backtest_alt.py --db snap.db --evaluate   # weekly job: both windows + verdict
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import backtest as bt

BUDGET_USD = 50.0  # per pair, as live BTC and ETH
ROTATION_BUDGET_USD = 150.0  # one slot holding what three pairs would


@dataclass
class Day:
    """One completed UTC day built from hourly candles."""
    day: datetime
    high: float
    low: float
    close: float

    @property
    def done(self) -> datetime:
        """First moment the live bot could act on this day."""
        return self.day + timedelta(days=1)


def daily_bars(c60: list[tuple[datetime, float]],
               hl: dict[datetime, tuple[float, float]]) -> list[Day]:
    """Completed UTC days. The last day is dropped: it may still be open."""
    days: list[Day] = []
    for ts, close in c60:
        hi, lo = hl.get(ts, (close, close))
        day = ts.replace(hour=0, minute=0, second=0, microsecond=0)
        if days and days[-1].day == day:
            d = days[-1]
            d.high, d.low, d.close = max(d.high, hi), min(d.low, lo), close
        else:
            days.append(Day(day, hi, lo, close))
    return days[:-1]


class _Book:
    """Fills and the running equity curve, shared by every strategy here."""

    def __init__(self, res: bt.Result, fee_pct: float) -> None:
        self.res, self.fee_pct = res, fee_pct
        self.entry: float | None = None
        self.qty = 0.0
        self.equity = 0.0
        self.peak = 0.0

    @property
    def long(self) -> bool:
        return self.entry is not None

    def buy(self, ts: datetime, price: float, budget: float, reason: str) -> None:
        self.entry, self.qty = price, budget / price
        self.res.fees += price * self.qty * self.fee_pct / 100
        self.res.trades.append(bt.BtTrade(ts, "buy", price, self.qty, reason))

    def sell(self, ts: datetime, price: float, reason: str) -> None:
        assert self.entry is not None
        pnl = (price - self.entry) * self.qty
        both_legs = (price + self.entry) * self.qty * self.fee_pct / 100
        self.res.gross += pnl
        self.res.fees += price * self.qty * self.fee_pct / 100
        self.res.round_trips += 1
        self.res.wins += pnl - both_legs > 0
        self.res.trades.append(bt.BtTrade(ts, "sell", price, self.qty, reason))
        self.equity += pnl - both_legs
        self.peak = max(self.peak, self.equity)
        self.res.max_dd = max(self.res.max_dd, self.peak - self.equity)
        self.entry, self.qty = None, 0.0

    def finish(self) -> bt.Result:
        self.res.net = self.res.gross - self.res.fees
        return self.res


def donchian(pair: str, days: list[Day], entry_n: int, exit_n: int, stop_pct: float,
             trade_from: datetime, variant: str, budget: float = BUDGET_USD,
             fee_pct: float = bt.TAKER_PCT) -> bt.Result:
    """Buy a close above the prior `entry_n`-day high; sell a close below the
    prior `exit_n`-day low, or `stop_pct` below entry when that is set."""
    book = _Book(bt.Result(variant=variant, pair=pair), fee_pct)
    for i, d in enumerate(days):
        if i < entry_n or d.done < trade_from:
            continue
        book.res.hours_total += 24
        if book.long:
            book.res.hours_in_market += 24
            assert book.entry is not None
            if stop_pct and d.close <= book.entry * (1 - stop_pct / 100):
                book.sell(d.done, d.close, "stop_loss")
            elif d.close < min(x.low for x in days[i - exit_n:i]):
                book.sell(d.done, d.close, "channel_low")
        elif d.close > max(x.high for x in days[i - entry_n:i]):
            book.buy(d.done, d.close, budget, "channel_high")
    if book.long and days:
        book.sell(days[-1].done, days[-1].close, "end")
    return book.finish()


def rotation(series: dict[str, list[Day]], lookback: int, every_days: int,
             trade_from: datetime, variant: str, budget: float = ROTATION_BUDGET_USD,
             fee_pct: float = bt.TAKER_PCT) -> bt.Result:
    """Every `every_days`, hold the pair with the best `lookback`-day return,
    or cash when no pair's return is positive (absolute momentum)."""
    book = _Book(bt.Result(variant=variant, pair="ROTATION"), fee_pct)
    by_pair = {p: {d.done: d for d in ds} for p, ds in series.items()}
    when = sorted({d.done for ds in series.values() for d in ds if d.done >= trade_from})
    held: str | None = None
    for n, t in enumerate(when):
        book.res.hours_total += 24
        book.res.hours_in_market += 24 if held else 0
        if n % every_days:
            continue
        scores: dict[str, float] = {}
        for pair, idx in by_pair.items():
            now, then = idx.get(t), idx.get(t - timedelta(days=lookback))
            if now and then:
                scores[pair] = now.close / then.close - 1
        best = max(scores, key=lambda p: scores[p]) if scores else None
        want = best if best is not None and scores[best] > 0 else None
        if want == held:
            continue
        if held is not None:
            book.sell(t, by_pair[held][t].close, f"rotate:{held}")
        if want is not None:
            book.buy(t, by_pair[want][t].close, budget, f"momentum:{want}")
        held = want
    if held is not None and when:
        book.sell(when[-1], by_pair[held][when[-1]].close, "end")
    return book.finish()


DONCHIAN = {
    "donchian-20/10": (20, 10, 0.0),
    "donchian-20/10+stop10": (20, 10, 10.0),
    "donchian-10/5": (10, 5, 0.0),
    "donchian-30/15": (30, 15, 0.0),
}
ROTATION = {
    "rotation-30d-weekly": (30, 7),
    "rotation-14d-weekly": (14, 7),
    "rotation-60d-weekly": (60, 7),
    "rotation-30d-daily": (30, 1),
}
COMPARATORS = ("baseline", "daily-ema20-rising")


def _row(name: str, r: bt.Result) -> str:
    return (f"{name:<24}{r.round_trips:>6}{r.win_rate:>7.0f}{r.gross:>9.2f}"
            f"{r.fees:>8.2f}{r.net:>9.2f}{r.max_dd:>8.2f}{r.exposure:>7.0f}")


HEAD = (f"{'strategy':<24}{'trips':>6}{'win%':>7}{'gross':>9}{'fees':>8}"
        f"{'NET':>9}{'maxDD':>8}{'expo%':>7}")


def measure(db: str, since: datetime | None, verbose: bool = True) -> dict[str, bt.Result]:
    """Every strategy over one window, combined across pairs, keyed by name.

    `since` None measures from the latest pair's first candle plus the hourly
    harness's warm-up, so every row starts on the same day.
    """
    pairs = sorted(bt.PAIR_SIZING)
    loaded = {p: (bt.load_candles(db, p, 60), bt.load_candles(db, p, 240),
                  bt.load_high_low(db, p, 60)) for p in pairs}
    daily = {p: daily_bars(c60, hl) for p, (c60, _, hl) in loaded.items() if c60}
    start = since or max(c60[0][0] for c60, _, _ in loaded.values() if c60) + bt.WARMUP
    if verbose:
        print(f"Measured from {start:%Y-%m-%d} to the latest candle. "
              f"Taker {bt.TAKER_PCT}%/leg.")

    totals: dict[str, bt.Result] = {}
    for pair in pairs:
        c60, c240, hl = loaded[pair]
        if not c60:
            continue
        if verbose:
            print(f"\n=== {pair} ===\n{HEAD}\n{'-' * len(HEAD)}")
        budget, qty = bt.PAIR_SIZING[pair]
        rows: dict[str, bt.Result] = {}
        for name in COMPARATORS:
            rows[name] = bt.run(pair, c60, c240, bt.VARIANTS[name], budget, qty, name,
                                trade_from=start, hl=hl)
        for name, (en, ex, stop) in DONCHIAN.items():
            rows[name] = donchian(pair, daily[pair], en, ex, stop, start, name)
        for name, r in rows.items():
            if verbose:
                print(_row(name, r))
            agg = totals.setdefault(name, bt.Result(variant=name, pair="ALL"))
            for f in ("round_trips", "wins", "gross", "fees", "net", "max_dd",
                      "hours_in_market", "hours_total"):
                setattr(agg, f, getattr(agg, f) + getattr(r, f))
        if verbose:
            window = [c for t, c in c60 if t >= start]
            units = (budget / window[0]) if budget else qty
            print(f"{'buy & hold':<24}{(window[-1] - window[0]) * units:>45.2f}")

    for name, (lb, every) in ROTATION.items():
        totals[name] = rotation(daily, lb, every, start, name)
    return totals


# Stage-1 bar (docs/monitoring.md § Weekly strategy evaluation). A candidate is
# worth porting to staging only if, in BOTH windows, it beats the live baseline
# and the #52 daily gate after fees, on enough trades to mean something, and
# most of its own family beats the baseline too: one lucky parameter setting in
# a family that otherwise loses is fitting, not edge.
MIN_TRIPS = 5
FAMILIES = {"donchian": DONCHIAN, "rotation": ROTATION}


def verdicts(windows: dict[str, dict[str, bt.Result]]) -> dict[str, str]:
    """'PASS' or the first reason it fails, for every candidate strategy."""
    out: dict[str, str] = {}
    for family, members in FAMILIES.items():
        def beats_baseline(name: str) -> bool:
            return all(w[name].net > w["baseline"].net for w in windows.values())
        family_ok = sum(map(beats_baseline, members)) * 2 > len(members)
        for name in members:
            reason = ""
            for label, w in windows.items():
                bar = max(w[c].net for c in COMPARATORS)
                if w[name].round_trips < MIN_TRIPS:
                    reason = f"{label}: {w[name].round_trips} trips < {MIN_TRIPS}"
                elif w[name].net <= bar:
                    reason = f"{label}: NET {w[name].net:+.2f} <= bar {bar:+.2f}"
                if reason:
                    break
            if not reason and not family_ok:
                reason = f"{family} family mostly loses to baseline (unstable)"
            out[name] = reason or "PASS"
    return out


def evaluate(db: str, recent_days: int) -> int:
    """Print both windows and the stage-1 verdict. Exit 0 always ran; the
    `VERDICT:` line says whether anything earned a staging trial."""
    windows = {"full": measure(db, None, verbose=False)}
    latest = max(c[-1][0] for c in (bt.load_candles(db, p, 60) for p in bt.PAIR_SIZING) if c)
    recent_from = (latest - timedelta(days=recent_days)).replace(
        hour=0, minute=0, second=0, microsecond=0)
    windows[f"last {recent_days}d"] = measure(db, recent_from, verbose=False)
    verdict = verdicts(windows)

    labels = list(windows)
    print(f"Weekly strategy evaluation · snapshot to {latest:%Y-%m-%d %H:%M} UTC · "
          f"taker {bt.TAKER_PCT}%/leg")
    print(f"\n{'strategy':<24}" + "".join(f"{lb + ' trips·NET':>22}" for lb in labels)
          + "  verdict")
    for name in sorted(windows["full"], key=lambda n: -windows["full"][n].net):
        cells = "".join(f"{windows[lb][name].round_trips:>12} {windows[lb][name].net:>+9.2f}"
                        for lb in labels)
        print(f"{name:<24}{cells}  {verdict.get(name, '(comparator)')}")
    passing = [n for n, v in verdict.items() if v == "PASS"]
    print(f"\nVERDICT: {'promote ' + ' '.join(passing) if passing else 'none'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=bt.DEFAULT_DB, help="path to a DB snapshot")
    ap.add_argument("--since", help="ISO date: start measuring here; earlier candles warm up")
    ap.add_argument("--evaluate", action="store_true",
                    help="full and recent windows plus the stage-1 verdict (weekly job)")
    ap.add_argument("--recent-days", type=int, default=90,
                    help="length of the recent window for --evaluate")
    args = ap.parse_args()
    if args.evaluate:
        return evaluate(args.db, args.recent_days)
    since = datetime.fromisoformat(args.since) if args.since else None
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=UTC)

    totals = measure(args.db, since)
    print(f"\n=== ALL PAIRS (rotation: one ${ROTATION_BUDGET_USD:.0f} slot) ===\n"
          f"{HEAD}\n{'-' * len(HEAD)}")
    for name, r in sorted(totals.items(), key=lambda kv: -kv[1].net):
        print(_row(name, r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
