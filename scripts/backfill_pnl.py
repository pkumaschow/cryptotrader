"""Show, or write, the stored `pnl` the trade log implies (#15, #29).

The bot recomputes stored pnl on every start (`statistics.recompute_recorded_pnl`),
so production needs nothing run by hand. This is for inspecting a snapshot or a
database the bot never starts on: it lists every sell whose stored value differs
from the FIFO, net-of-fees, held-quantity convention.

Dry-run by default (prints old -> new, writes nothing). Pass --apply to persist.

    uv run python -m scripts.backfill_pnl --db snapshot.db            # dry run
    uv run python -m scripts.backfill_pnl --db snapshot.db --apply    # write it
"""

from __future__ import annotations

import argparse

from cryptotrader.config import get_settings
from cryptotrader.statistics import recompute_recorded_pnl


def _fmt(v: float | None) -> str:
    return "NULL" if v is None else f"{v:.4f}"


def main() -> None:
    ap = argparse.ArgumentParser(description="Recompute stored pnl on sells (#15, #29).")
    ap.add_argument("--db", default=None, help="DB path (default: settings.database.path)")
    ap.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    args = ap.parse_args()

    db_path = args.db or get_settings().database.path
    changed = recompute_recorded_pnl(db_path, apply=args.apply)

    print(f"Target: {db_path}")
    print(f"{'ID':>5}  {'MODE':<10} {'PAIR':<8} {'QTY':>12} {'STORED':>10} {'FIFO':>10}")
    for t, pnl in changed:
        print(f"{t.id:>5}  {t.mode:<10} {t.pair:<8} {t.quantity:>12.8f} "
              f"{_fmt(t.pnl):>10} {_fmt(pnl):>10}")
    verb = "APPLIED" if args.apply else "DRY RUN"
    print(f"\n{verb}: {len(changed)} sell(s) differ" + ("" if args.apply else
          ", nothing written. Re-run with --apply to persist."))


if __name__ == "__main__":
    main()
