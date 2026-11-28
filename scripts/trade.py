#!/usr/bin/env python3
"""Place a discretionary trade through the bot, from the workstation (#38).

    ./scripts/trade.py buy  SOL/USD --usd 50
    ./scripts/trade.py sell SOL/USD --qty 0.5
    ./scripts/trade.py sell BTC/USD --qty 0.0006 --dry-run    # quote only

Runs `cryptotrader.manual` on the Pi over SSH as the service user, the same way
`daily_check.py` reads balances, so credentials never leave the Pi. It shows
the quote and the rails' verdict, and asks you to type `yes`. Then it stops the
service, places and records the order under the bot's instance lock, and starts
the service again. The restart is how the running strategies learn of the trade:
they restore their positions from the log.

Spends real money. Limit orders (post-only) are not offered until #49 fixes
maker pricing.
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.daily_check import HOST, REMOTE_PATH, SSH, UNIT


def _remote(args: list[str], wrap_service: bool = False) -> tuple[int, dict | None, str]:
    module = (f"cd {shlex.quote(REMOTE_PATH)} && sudo -n -u cryptotrader "
              f"{shlex.quote(REMOTE_PATH)}/venv/bin/python -m cryptotrader.manual "
              + " ".join(shlex.quote(a) for a in args))
    if wrap_service:
        # Always restart, whatever the trade did: a stopped bot is the worst outcome.
        unit = shlex.quote(UNIT)
        module = (f"sudo -n systemctl stop {unit} && {{ {module}; rc=$?; }}; "
                  f"sudo -n systemctl start {unit}; exit ${{rc:-1}}")
    res = subprocess.run(  # noqa: S603
        [SSH, "-o", "ConnectTimeout=20", "-o", "BatchMode=yes", HOST, module],
        capture_output=True, text=True, timeout=180, check=False)
    try:
        out = json.loads(res.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        out = None
    return res.returncode, out, res.stderr.strip()


def render(plan: dict) -> str:
    base = plan["pair"].split("/")[0]
    lines = [f"  {plan['side'].upper()} {plan['quantity']:.8f} {base} on {plan['pair']}",
             f"  price ~{plan['price']:,.4f}   notional ~${plan['notional']:,.2f}",
             "  held per strategy: " + (", ".join(f"{s} {q:.8f}"
                                                  for s, q in plan["holdings"].items())
                                        or "nothing")]
    for leg in plan["legs"]:
        lines.append(f"  records {leg['quantity']:.8f} as strategy={leg['strategy']}")
    for w in plan["warnings"]:
        lines.append(f"  !! {w}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("side", choices=["buy", "sell"])
    ap.add_argument("pair", help="e.g. SOL/USD")
    size = ap.add_mutually_exclusive_group(required=True)
    size.add_argument("--usd", type=float, help="spend (buy) or raise (sell) this many USD")
    size.add_argument("--qty", type=float, help="this quantity of the coin")
    ap.add_argument("--dry-run", action="store_true", help="quote only; place nothing")
    a = ap.parse_args()

    sizing = ["--usd", str(a.usd)] if a.usd is not None else ["--qty", str(a.qty)]
    common = ["--pair", a.pair, "--side", a.side, *sizing]
    rc, plan, err = _remote(["quote", *common])
    if plan is None:
        print(f"quote failed (exit {rc}): {err[:400]}", file=sys.stderr)
        return 2
    print(render(plan))
    if plan.get("refusal"):
        print(f"\nREFUSED: {plan['refusal']}")
        return 1
    if datetime.now().minute in (58, 59, 0, 1, 2):
        print("  !! The hour is closing: stopping the bot now can skip a candle evaluation.")
    if a.dry_run:
        print("\nDRY RUN: nothing placed.")
        return 0
    if input("\nType 'yes' to stop the bot, place this order and restart it: ").strip() != "yes":
        print("Cancelled; nothing placed.")
        return 1

    rc, result, err = _remote(["execute", *common, "--confirmed-price", str(plan["price"])],
                              wrap_service=True)
    if result is None:
        print(f"execute failed (exit {rc}): {err[:400]}", file=sys.stderr)
        return 2
    if not result.get("ok"):
        print(f"NOT PLACED: {result.get('error')}")
        return 1
    print(f"PLACED: txid={result['txid']}  trade ids={result['trade_ids']}")
    alive = subprocess.run(  # noqa: S603
        [SSH, "-o", "BatchMode=yes", HOST, f"systemctl is-active {shlex.quote(UNIT)}"],
        capture_output=True, text=True, check=False).stdout.strip()
    print(f"bot service: {alive}")
    return 0 if alive == "active" else 3


if __name__ == "__main__":
    sys.exit(main())
