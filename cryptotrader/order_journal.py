"""Orders that reached Kraken but are not in the trade log (#48).

The trade log is the bot's only record of what it holds: strategies restore
from it and every sell is sized from it. So an order the exchange accepted must
never be forgotten because the write after it failed. Forgetting one left the
strategy flat while the account was long (a market buy), or the strategy long
while the log said flat, so the exit was refused and the coin never sold (a
maker fill).

When the write fails, or `place_order` raises and Kraken cannot say whether the
order exists, the trade goes into a journal file beside the database and its
pair is **halted**: the executor refuses every order on it until the journal
entry resolves. Resolution is automatic. Each refused order and each restart
first replays the journal into the trade log, and looks up unknown orders by
their `userref`. A pair with an entry that still will not resolve stays halted,
and /health reports it.

The journal is a plain JSONL file rather than a table on purpose: the database
is the thing that just failed.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
from datetime import datetime
from pathlib import Path

from cryptotrader.db import database
from cryptotrader.models import Side, Trade

logger = logging.getLogger(__name__)

#: Accepted by the exchange; only the trade-log write is missing.
UNRECORDED = "unrecorded"
#: `place_order` raised and the userref lookup could not tell whether it exists.
UNKNOWN = "unknown"


def journal_path(db_path: str) -> Path:
    """The journal for `db_path`, beside it so it lives on the same volume."""
    return Path(f"{db_path}.unrecorded.jsonl")


def new_userref() -> int:
    """A Kraken userref (signed 32-bit) to find an order by if the reply is lost."""
    return secrets.randbelow(2**31 - 2) + 1


def _trade_dict(trade: Trade) -> dict:
    return {
        "pair": trade.pair, "side": trade.side.value, "price": trade.price,
        "quantity": trade.quantity, "mode": trade.mode, "strategy": trade.strategy,
        "timestamp": trade.timestamp.isoformat(), "pnl": trade.pnl, "txid": trade.txid,
        "band_width": trade.band_width, "fee": trade.fee,
    }


def _trade_from(d: dict) -> Trade:
    return Trade(
        pair=d["pair"], side=Side(d["side"]), price=d["price"], quantity=d["quantity"],
        mode=d["mode"], strategy=d["strategy"],
        timestamp=datetime.fromisoformat(d["timestamp"]), pnl=d.get("pnl"),
        txid=d.get("txid"), band_width=d.get("band_width"), fee=d.get("fee"),
    )


def load(db_path: str) -> list[dict]:
    """Every journal entry; an unreadable line is kept as-is so its pair stays halted."""
    path = journal_path(db_path)
    if not path.exists():
        return []
    entries = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            logger.critical("Unreadable order-journal line in %s: %r", path, line)
            entries.append({"status": "corrupt", "raw": line, "trade": {"pair": "*"}})
    return entries


def _write(db_path: str, entries: list[dict]) -> None:
    path = journal_path(db_path)
    if not entries:
        path.unlink(missing_ok=True)
        return
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as fh:
        for e in entries:
            fh.write((e["raw"] if e.get("status") == "corrupt" else json.dumps(e)) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)


def _append(db_path: str, entry: dict) -> None:
    with journal_path(db_path).open("a") as fh:
        fh.write(json.dumps(entry) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def halted_pairs(db_path: str) -> set[str]:
    """Pairs with an unresolved journal entry; "*" (a corrupt line) halts every pair."""
    return {e["trade"]["pair"] for e in load(db_path)}


def is_halted(pair: str, halted: set[str]) -> bool:
    """Whether `pair` may not trade, given `halted_pairs()`."""
    return pair in halted or "*" in halted


def journal(db_path: str, trade: Trade, status: str, error: str,
            userref: int | None = None) -> None:
    """Write the trade to the journal and say loudly that its pair is halted."""
    _append(db_path, {"status": status, "trade": _trade_dict(trade),
                      "userref": userref, "error": error})
    logger.critical(
        "TRADING HALTED for %s: %s %s %.8f @ %.2f [%s] txid=%s is %s in the trade log "
        "(%s). Journalled to %s; the pair resumes once it replays.",
        trade.pair, trade.side.value.upper(), trade.pair, trade.quantity, trade.price,
        trade.strategy, trade.txid, "missing" if status == UNRECORDED else "of unknown outcome",
        error, journal_path(db_path))


def record_trade(db_path: str, trade: Trade, attempts: int = 3,
                 delay: float = 0.2) -> int | None:
    """Insert a trade the exchange accepted, or journal it and halt its pair.

    Never raises: the order already exists on the exchange, so a failure here
    must not reach a caller that would roll the strategy back.

    Returns:
    The trade-log row id, or None when the trade was journalled instead.
    """
    error = ""
    for attempt in range(attempts):
        try:
            return database.insert_trade(db_path, trade)
        except Exception as exc:  # noqa: BLE001 — every failure is retried, then journalled
            error = f"{type(exc).__name__}: {exc}"
            logger.error("Trade-log write failed for %s (attempt %d/%d): %s",
                         trade.pair, attempt + 1, attempts, error)
            if attempt + 1 < attempts:
                time.sleep(delay)
    journal(db_path, trade, UNRECORDED, error)
    return None


def _insert_resolves(db_path: str, trade: Trade) -> bool:
    """True when the trade is now in the log, inserted here or already present."""
    try:
        database.insert_trade(db_path, trade)
        return True
    except Exception:  # noqa: BLE001 — a failed replay keeps the entry, and the halt
        return bool(trade.txid) and database.has_txid(db_path, trade.txid)


def replay(db_path: str) -> set[str]:
    """Move every journalled trade with a known txid into the trade log.

    Returns the pairs still halted afterwards.
    """
    entries = load(db_path)
    if not entries:
        return set()
    kept = []
    for e in entries:
        if e.get("status") == UNRECORDED:
            trade = _trade_from(e["trade"])
            try:
                resolved = _insert_resolves(db_path, trade)
            except Exception:  # noqa: BLE001 — database still down; keep and retry later
                resolved = False
            if resolved:
                logger.warning("Order journal: recorded %s %s txid=%s in the trade log",
                               trade.side.value.upper(), trade.pair, trade.txid)
                continue
        kept.append(e)
    _write(db_path, kept)
    return {e["trade"]["pair"] for e in kept}


async def resolve(db_path: str, rest: object | None) -> set[str]:
    """Replay the journal, then ask Kraken about orders of unknown outcome.

    An unknown order found by its userref is recorded with its txid; one Kraken
    confirms it never had is dropped. A lookup that fails keeps the entry.

    Returns the pairs still halted afterwards.
    """
    replay(db_path)
    entries = load(db_path)
    if rest is None or not any(e.get("status") == UNKNOWN for e in entries):
        return {e["trade"]["pair"] for e in entries}
    kept = []
    for e in entries:
        if e.get("status") != UNKNOWN or e.get("userref") is None:
            kept.append(e)
            continue
        try:
            txid = await rest.find_order_by_userref(e["userref"])  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — Kraken still cannot tell; stay halted
            logger.warning("Order journal: lookup of userref %s failed", e["userref"],
                           exc_info=True)
            kept.append(e)
            continue
        if txid is None:
            logger.warning("Order journal: Kraken has no order with userref %s — "
                           "it was never placed; dropping it", e["userref"])
            continue
        trade = _trade_from(e["trade"])
        trade.txid = txid
        if not _insert_resolves(db_path, trade):
            kept.append({**e, "status": UNRECORDED, "trade": _trade_dict(trade)})
    _write(db_path, kept)
    return {e["trade"]["pair"] for e in kept}
