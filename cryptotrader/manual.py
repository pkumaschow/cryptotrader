"""Discretionary trades through the bot, so they land in the trade log (#38).

The account is shared with manual trading. A trade placed in Kraken's web UI is
invisible to everything the bot derives from its own log: sell sizing, strategy
restore, and the ledger-vs-exchange check. Routed through here, it is recorded
like any other trade, tagged `strategy='manual'`.

The rules, all enforced in `plan` before anything is sent:

- The bot's rails apply: `max_order_usd`, the daily loss limit, and the balance
  check (quote currency for a buy, the coin itself for a sell).
- A manual buy counts toward holdings but never satisfies a strategy's exit:
  strategies size and restore from their own rows only.
- A manual sell takes manual holdings first. Past those it may take a strategy's
  coin (Peter, 2026-11-28), loudly, recorded as that strategy's sell, so the
  strategy's lots close and its next exit is sized from what is left.
- Selling more than the trade log holds is refused. That coin is outside the
  bot's books, and recording it would break `ledger_non_negative`.

`execute` takes the bot's instance lock, so it cannot run beside a live bot: the
caller (`scripts/trade.py`) stops the service first and starts it afterwards. The
restart is also what makes the running strategies see the trade: they restore
their position from the log.

Run on the Pi as the service user (`python -m cryptotrader.manual quote|execute`);
both print one JSON object.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import logging
import os
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

import aiohttp

from cryptotrader import order_journal
from cryptotrader.config import get_secrets, get_settings
from cryptotrader.models import Side, Trade
from cryptotrader.reconcile import kraken_asset
from cryptotrader.statistics import daily_pnl, open_position_quantity, realized_pnl_for_sell

logger = logging.getLogger(__name__)

MANUAL = "manual"
#: Abort if the price moved more than this between confirmation and placement.
MAX_SLIPPAGE_PCT = 1.0
#: Holdings below this are rounding dust, not a lot.
QTY_EPS = 1e-8
TICKER_URL = "https://api.kraken.com/0/public/Ticker"


@dataclass
class Leg:
    """Part of one order, recorded as its own trade row under `strategy`."""
    strategy: str
    quantity: float


@dataclass
class Plan:
    """What would be sent, and why it may not be."""
    pair: str
    side: str
    quantity: float
    price: float
    notional: float
    legs: list[Leg] = field(default_factory=list)
    holdings: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    refusal: str | None = None


def _held_by_strategy(db_path: str, pair: str, mode: str) -> dict[str, float]:
    from cryptotrader.db import database
    names = {t.strategy for t in database.query_trades(db_path, pair=pair, mode=mode)}
    held = {s: open_position_quantity(pair, mode, strategy=s, db_path=db_path) for s in names}
    return {s: q for s, q in held.items() if q > QTY_EPS}


def plan(db_path: str, pair: str, side: str, price: float, *, usd: float | None = None,
         qty: float | None = None, quote_balance: float, base_balance: float) -> Plan:
    """Size the order and apply every rail. Pure apart from reading the trade log."""
    settings = get_settings()
    mode = settings.mode.active
    if (usd is None) == (qty is None):
        raise ValueError("give exactly one of usd or qty")
    quantity = qty if qty is not None else usd / price  # type: ignore[operator]
    quantity = int(quantity * 1e8) / 1e8
    p = Plan(pair=pair, side=side, quantity=quantity, price=price,
             notional=quantity * price,
             holdings=_held_by_strategy(db_path, pair, mode))

    def refuse(why: str) -> Plan:
        p.refusal = why
        return p

    if mode != "production":
        return refuse(f"mode is {mode!r}; manual trades are for the production account")
    if pair not in settings.currencies:
        return refuse(f"{pair} is not a configured pair")
    if side not in ("buy", "sell") or quantity <= 0:
        return refuse("side must be buy or sell, with a positive size")
    cap = settings.currencies[pair].max_order_usd
    if p.notional > cap:
        return refuse(f"${p.notional:.2f} exceeds max_order_usd ${cap:.2f} for {pair}")
    lost = -daily_pnl(mode=mode, db_path=db_path)
    if lost >= settings.mode.max_daily_loss_usd:
        return refuse(f"daily loss limit reached (${lost:.2f} lost today)")

    if side == "buy":
        if p.notional > quote_balance:
            return refuse(f"need ${p.notional:.2f}, have ${quote_balance:.2f}")
        p.legs = [Leg(MANUAL, quantity)]
        return p

    total = sum(p.holdings.values())
    if quantity > total + QTY_EPS:
        return refuse(f"the trade log holds {total:.8f} {pair.split('/')[0]}; selling "
                      f"{quantity:.8f} would sell coin outside the bot's books")
    if quantity > base_balance + QTY_EPS:
        return refuse(f"Kraken balance is {base_balance:.8f}, below {quantity:.8f}")
    remaining = quantity
    for strategy in [MANUAL, *sorted(s for s in p.holdings if s != MANUAL)]:
        take = min(remaining, p.holdings.get(strategy, 0.0))
        if take <= QTY_EPS:
            continue
        p.legs.append(Leg(strategy, take))
        remaining -= take
        if strategy != MANUAL:
            left = p.holdings[strategy] - take
            p.warnings.append(
                f"This sells {take:.8f} of the {strategy} position. "
                + (f"{strategy} goes FLAT when the bot restarts."
                   if left <= QTY_EPS else
                   f"{strategy} keeps {left:.8f}; its next exit sells only that."))
    return p


async def _last_price(pair: str) -> float:
    async with aiohttp.ClientSession() as s, s.get(
            TICKER_URL, params={"pair": pair}, timeout=aiohttp.ClientTimeout(total=10)) as r:
        body = await r.json()
    if body.get("error"):
        raise RuntimeError(f"Kraken ticker error: {body['error']}")
    return float(next(iter(body["result"].values()))["c"][0])


def _rest():
    from cryptotrader.exchange.kraken_rest import KrakenRest
    return KrakenRest(get_secrets().kraken_api_key,
                      get_secrets().kraken_api_secret.get_secret_value())


async def quote(pair: str, side: str, usd: float | None, qty: float | None,
                rest=None, price_fn=_last_price) -> Plan:
    """A plan priced at the last trade, with live balances."""
    settings = get_settings()
    own = rest is None
    rest = rest or _rest()
    try:
        balance = await rest.get_balance()
        price = await price_fn(pair)
    finally:
        if own:
            await rest.close()
    quote_key = {"USD": "ZUSD"}.get(pair.split("/")[1], pair.split("/")[1])
    return plan(settings.database.path, pair, side, price, usd=usd, qty=qty,
                quote_balance=float(balance.get(quote_key, 0.0)),
                base_balance=float(balance.get(kraken_asset(pair), 0.0)))


def _take_lock(db_path: str):
    fh = open(os.path.splitext(db_path)[0] + ".lock", "w")  # held until the caller closes it
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        return None
    return fh


async def execute(pair: str, side: str, usd: float | None, qty: float | None,
                  confirmed_price: float, rest=None, price_fn=_last_price,
                  lookup_delay: float = 2.0) -> dict:
    """Re-check everything, place one market order, and record its legs."""
    settings = get_settings()
    db_path = settings.database.path
    lock = _take_lock(db_path)
    if lock is None:
        return {"ok": False, "error": "the bot holds the instance lock; stop the service first"}
    rest = rest or _rest()
    try:
        if order_journal.is_halted(pair, order_journal.halted_pairs(db_path)):
            return {"ok": False, "error": f"{pair} is halted: an earlier order is not in the "
                                          "trade log yet"}
        p = await quote(pair, side, usd, qty, rest=rest, price_fn=price_fn)
        if p.refusal:
            return {"ok": False, "error": p.refusal, "plan": asdict(p)}
        moved = abs(p.price - confirmed_price) / confirmed_price * 100
        if moved > MAX_SLIPPAGE_PCT:
            return {"ok": False, "error": f"price moved {moved:.2f}% since you confirmed "
                                          f"({confirmed_price} -> {p.price}); not placed"}
        userref = order_journal.new_userref()
        try:
            txid = await rest.place_order(pair, side, p.quantity, userref=userref)
        except Exception as exc:  # noqa: BLE001 — resolved against Kraken below, never assumed
            txid = await _locate(rest, userref, lookup_delay)
            if txid is None:
                return {"ok": False, "error": f"order refused: {type(exc).__name__}: {exc}"}
            if txid == "":
                _record(p, None, db_path, settings, unknown_userref=userref,
                        error=f"{type(exc).__name__}: {exc}")
                return {"ok": False, "error": f"order outcome UNKNOWN ({exc}); {pair} is halted "
                                              "until Kraken confirms it"}
        ids = _record(p, txid, db_path, settings)
        return {"ok": True, "txid": txid, "trade_ids": ids, "plan": asdict(p)}
    finally:
        await rest.close()
        lock.close()


async def _locate(rest, userref: int, delay: float) -> str | None:
    """txid if Kraken has the order, None if it confirms it does not, "" if unknown."""
    absent = 0
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(delay)
        try:
            txid = await rest.find_order_by_userref(userref)
        except Exception:  # noqa: BLE001 — counts as "cannot tell"
            logger.warning("userref %d lookup failed", userref, exc_info=True)
            continue
        if txid is not None:
            return txid
        absent += 1
    return None if absent == 3 else ""


def _record(p: Plan, txid: str | None, db_path: str, settings, unknown_userref=None,
            error: str = "") -> list[int | None]:
    now = datetime.now(UTC)
    fee_pct = settings.execution.taker_fee_pct
    ids: list[int | None] = []
    for leg in p.legs:
        trade = Trade(pair=p.pair, side=Side(p.side), price=p.price, quantity=leg.quantity,
                      mode=settings.mode.active, strategy=leg.strategy, timestamp=now,
                      txid=txid, fee=p.price * leg.quantity * fee_pct / 100)
        if trade.side is Side.SELL:
            trade.pnl = realized_pnl_for_sell(p.pair, trade.mode, p.price, leg.quantity,
                                              strategy=leg.strategy, db_path=db_path,
                                              sell_fee=trade.fee)
        if unknown_userref is not None:
            order_journal.journal(db_path, trade, order_journal.UNKNOWN, error,
                                  userref=unknown_userref)
            ids.append(None)
        else:
            ids.append(order_journal.record_trade(db_path, trade))
    return ids


def main(argv: list[str] | None = None) -> int:
    """CLI entry: print the quote or the execution result as one JSON object."""
    ap = argparse.ArgumentParser(description="Manual trade through the bot's rails (#38).")
    ap.add_argument("action", choices=["quote", "execute"])
    ap.add_argument("--pair", required=True)
    ap.add_argument("--side", required=True, choices=["buy", "sell"])
    size = ap.add_mutually_exclusive_group(required=True)
    size.add_argument("--usd", type=float)
    size.add_argument("--qty", type=float)
    ap.add_argument("--confirmed-price", type=float,
                    help="price shown at confirmation; required for execute")
    a = ap.parse_args(argv)
    if a.action == "quote":
        out = asdict(asyncio.run(quote(a.pair, a.side, a.usd, a.qty)))
    else:
        if a.confirmed_price is None:
            ap.error("execute needs --confirmed-price")
        out = asyncio.run(execute(a.pair, a.side, a.usd, a.qty, a.confirmed_price))
    print(json.dumps(out))
    return 0 if out.get("ok", out.get("refusal") is None) else 1


if __name__ == "__main__":
    sys.exit(main())
