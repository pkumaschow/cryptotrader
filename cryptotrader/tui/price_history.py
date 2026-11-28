"""Thirty days of hourly closes and the trades made over them, for the chart screen (#43).

Kraken's public OHLC endpoint is the source: one request per pair returns 720
hourly candles, exactly 30 days, with no API key. Stored candles are the
fallback, and a weaker one: they exist only for pairs whose strategy persists
candles, and only while the bot was running. So a fallback says so on screen
rather than passing a gappy line off as the market.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import aiohttp

from cryptotrader.db import database
from cryptotrader.models import Trade

OHLC_URL = "https://api.kraken.com/0/public/OHLC"
DAYS = 30
CACHE_TTL = 3600.0

Closes = dict[str, list[tuple[datetime, float]]]
Fetcher = Callable[[list[str], datetime], Awaitable[Closes]]


@dataclass
class History:
    """What the chart draws, and where it came from."""
    closes: Closes
    trades: dict[str, list[Trade]] = field(default_factory=dict)
    source: str = "Kraken"
    notes: list[str] = field(default_factory=list)


async def fetch_kraken_closes(pairs: list[str], since: datetime) -> Closes:
    """Hourly closes since `since` for each pair, from Kraken's public API."""
    out: Closes = {}
    async with aiohttp.ClientSession() as session:
        for pair in pairs:
            async with session.get(
                OHLC_URL, params={"pair": pair, "interval": 60,
                                  "since": int(since.timestamp())},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                resp.raise_for_status()
                body = await resp.json()
            if body.get("error"):
                raise RuntimeError(f"Kraken OHLC error for {pair}: {body['error']}")
            result = body.get("result", {})
            rows = next((v for k, v in result.items() if k != "last"), [])
            out[pair] = [(datetime.fromtimestamp(int(r[0]), UTC), float(r[4])) for r in rows]
    return out


def stored_closes(db_path: str, pairs: list[str], since: datetime) -> Closes:
    """Hourly closes the bot persisted, for pairs that have any."""
    out: Closes = {}
    for pair in pairs:
        candles = database.query_candles(db_path, pair, 60, limit=DAYS * 24 + 24,
                                         read_only=True)
        points = [(c.timestamp, c.close) for c in candles if c.timestamp >= since]
        if points:
            out[pair] = points
    return out


_cache: dict[str, object] = {"at": 0.0, "history": None}


async def load(db_path: str, pairs: list[str], mode: str,
               fetch: Fetcher | None = None, now: datetime | None = None,
               use_cache: bool = True) -> History:
    """Closes and trades for the last 30 days. Never raises: failures become notes."""
    if use_cache and _cache["history"] is not None and \
            time.monotonic() - float(_cache["at"]) < CACHE_TTL:  # type: ignore[arg-type]
        return _cache["history"]  # type: ignore[return-value]
    now = now or datetime.now(UTC)
    since = now - timedelta(days=DAYS)
    history = History(closes={})
    try:
        history.closes = await (fetch or fetch_kraken_closes)(pairs, since)
    except Exception as exc:  # noqa: BLE001 — any fetch failure falls back, and says so
        history.source = "stored candles"
        history.notes.append(f"Kraken unavailable ({type(exc).__name__}: {exc}); "
                             "showing stored candles, which have gaps")
        try:
            history.closes = stored_closes(db_path, pairs, since)
        except Exception as db_exc:  # noqa: BLE001 — shown on screen, not raised
            history.notes.append(f"stored candles unreadable ({type(db_exc).__name__})")
    missing = [p for p in pairs if not history.closes.get(p)]
    if missing:
        history.notes.append(f"no price data for {', '.join(missing)}")
    try:
        for t in database.query_trades(db_path, mode=mode, since=since, read_only=True):
            history.trades.setdefault(t.pair, []).append(t)
    except Exception as exc:  # noqa: BLE001 — markers are optional; the note says why
        history.notes.append(f"trade markers unavailable ({type(exc).__name__})")
    if use_cache and history.source == "Kraken":
        _cache.update(at=time.monotonic(), history=history)
    return history
