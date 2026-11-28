"""An order Kraken accepted is never forgotten because a write failed (#48).

Each test fails the trade-log write, or the place_order reply, at the point the
issue names, and checks that the bot ends with the strategy, the trade log and
the exchange in agreement, or trading halted for the pair with a loud error.
It must never be silently flat.
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from cryptotrader import health, order_journal
from cryptotrader.config import get_settings
from cryptotrader.db import database
from cryptotrader.executor import TradeExecutor
from cryptotrader.maker import MakerBook
from cryptotrader.models import RejectReason, Side, Signal
from cryptotrader.statistics import open_position_quantity
from tests.test_maker_entries import _entry, _FakeExchange, _resting

PRICE = 68_539.70


class _Kraken:
    """place_order accepts (or raises); find_order_by_userref answers from `known`."""

    def __init__(self, place_raises: bool = False, lookup: str = "absent") -> None:
        self.place_raises = place_raises
        self.lookup = lookup  # "found" | "absent" | "error"
        self.placed: list[tuple] = []

    async def get_balance(self) -> dict[str, float]:
        return {"ZUSD": 10_000.0}

    async def place_order(self, pair, side, qty, userref=None) -> str:
        self.placed.append((pair, side, qty, userref))
        if self.place_raises:
            raise TimeoutError("reply lost")
        return f"OTX-{len(self.placed)}"

    async def find_order_by_userref(self, userref: int) -> str | None:
        if self.lookup == "error":
            raise ConnectionError("still down")
        return "OFOUND-1" if self.lookup == "found" else None


@pytest.fixture
def prod_db(tmp_path, monkeypatch):
    db = str(tmp_path / "j.db")
    database.init_db(db)
    get_settings.cache_clear()
    s = get_settings()
    monkeypatch.setattr(s.mode, "active", "production")
    monkeypatch.setattr(s.database, "path", db)
    yield db
    get_settings.cache_clear()


@pytest.fixture
def broken_log(monkeypatch):
    """Make every trade-log insert raise while `broken_log["on"]` is true."""
    state = {"on": True, "calls": 0}
    real = database.insert_trade

    def insert(path, trade):
        state["calls"] += 1
        if state["on"]:
            raise RuntimeError("database is locked")
        return real(path, trade)

    monkeypatch.setattr(database, "insert_trade", insert)
    monkeypatch.setattr(order_journal.time, "sleep", lambda s: None)
    return state


def _executor(kraken: _Kraken) -> TradeExecutor:
    ex = TradeExecutor()
    ex.set_rest_client(kraken)
    ex.lookup_delay = 0
    return ex


def _buy(ex: TradeExecutor):
    return asyncio.run(ex.execute(Signal.BUY, "BTC/USD", PRICE, strategy="bollinger"))


def _held(db: str) -> float:
    return open_position_quantity("BTC/USD", "production", strategy="bollinger", db_path=db)


# --- market order, write fails after Kraken accepted it -------------------

def test_failed_write_after_place_keeps_the_trade_and_halts_the_pair(prod_db, broken_log,
                                                                     caplog):
    ex = _executor(_Kraken())

    with caplog.at_level(logging.CRITICAL):
        trade = _buy(ex)

    assert trade is not None, "returning None would roll the strategy back to flat"
    assert trade.txid == "OTX-1" and trade.id is None
    assert broken_log["calls"] == 3, "retried before journalling"
    assert order_journal.halted_pairs(prod_db) == {"BTC/USD"}
    assert "TRADING HALTED for BTC/USD" in caplog.text


def test_halted_pair_refuses_orders_until_the_journal_replays(prod_db, broken_log):
    kraken = _Kraken()
    ex = _executor(kraken)
    _buy(ex)

    assert _buy(ex) is None
    assert len(kraken.placed) == 1, "no second order while halted"
    broken_log["on"] = False
    assert [r.reason for r in database.query_rejected_orders(prod_db)] == [
        RejectReason.PAIR_HALTED]

    sell = asyncio.run(ex.execute(Signal.SELL, "BTC/USD", PRICE * 1.02, strategy="bollinger"))

    assert sell is not None and sell.side is Side.SELL, "replay restored the position"
    assert order_journal.halted_pairs(prod_db) == set()
    sides = [t.side for t in database.query_trades(prod_db, mode="production")]
    assert sides == [Side.BUY, Side.SELL]


def test_restart_replays_the_journal_before_strategies_restore(prod_db, broken_log):
    _buy(_executor(_Kraken()))
    assert _held(prod_db) == 0
    broken_log["on"] = False

    assert order_journal.replay(prod_db) == set()

    assert _held(prod_db) > 0, "a restart now restores the strategy long, as the account is"
    assert not order_journal.journal_path(prod_db).exists()


def test_replay_of_a_trade_already_recorded_resolves_it(prod_db, broken_log):
    _buy(_executor(_Kraken()))
    broken_log["on"] = False
    trade = order_journal._trade_from(order_journal.load(prod_db)[0]["trade"])
    database.insert_trade(prod_db, trade)  # e.g. the first write did land

    assert order_journal.replay(prod_db) == set()
    assert len(database.query_trades(prod_db, mode="production")) == 1


# --- market order, place_order raises -----------------------------------

def test_lost_reply_with_the_order_on_kraken_is_recorded(prod_db):
    kraken = _Kraken(place_raises=True, lookup="found")

    trade = _buy(_executor(kraken))

    assert trade is not None and trade.txid == "OFOUND-1"
    assert kraken.placed[0][3] is not None, "the order carried a userref"
    assert [t.txid for t in database.query_trades(prod_db, mode="production")] == ["OFOUND-1"]
    assert order_journal.halted_pairs(prod_db) == set()


def test_order_kraken_confirms_absent_is_still_a_refusal(prod_db):
    with pytest.raises(TimeoutError):
        _buy(_executor(_Kraken(place_raises=True, lookup="absent")))

    assert database.query_trades(prod_db, mode="production") == []
    assert order_journal.halted_pairs(prod_db) == set()


def test_unknown_outcome_halts_then_resolves_once_kraken_answers(prod_db):
    kraken = _Kraken(place_raises=True, lookup="error")
    ex = _executor(kraken)

    trade = _buy(ex)

    assert trade is not None and trade.id is None, "treated as placed, not rolled back"
    assert order_journal.halted_pairs(prod_db) == {"BTC/USD"}
    assert order_journal.load(prod_db)[0]["status"] == order_journal.UNKNOWN

    kraken.lookup = "found"
    assert asyncio.run(order_journal.resolve(prod_db, kraken)) == set()
    assert [t.txid for t in database.query_trades(prod_db, mode="production")] == ["OFOUND-1"]


def test_unknown_outcome_kraken_never_had_is_dropped(prod_db):
    kraken = _Kraken(place_raises=True, lookup="error")
    _buy(_executor(kraken))

    kraken.lookup = "absent"
    assert asyncio.run(order_journal.resolve(prod_db, kraken)) == set()
    assert database.query_trades(prod_db, mode="production") == []


# --- maker fill, write fails ---------------------------------------------

def test_maker_fill_whose_write_fails_is_journalled_not_swallowed(prod_db, broken_log):
    ex = _FakeExchange({"status": "closed", "vol_exec": 0.000625, "price": 79_950.0})
    book = MakerBook(prod_db, rest_client=ex)
    book.add(_resting(prod_db))

    filled = asyncio.run(book.reconcile())

    assert len(filled) == 1 and filled[0].id is None
    assert order_journal.halted_pairs(prod_db) == {"BTC/USD"}

    broken_log["on"] = False
    order_journal.replay(prod_db)
    assert _held(prod_db) == pytest.approx(0.000625), "the later exit has a position to sell"


def test_paper_maker_fill_failure_halts_too(tmp_path, broken_log):
    db = str(tmp_path / "p.db")
    database.init_db(db)
    book = MakerBook(db)
    book.add(_entry(db))

    from tests.test_maker_entries import _tick
    book.on_tick(_tick(79_000.0))

    assert order_journal.halted_pairs(db) == {"BTC/USD"}


# --- visibility and the journal file ------------------------------------

def test_health_reports_a_halted_pair(prod_db, broken_log):
    _buy(_executor(_Kraken()))
    broken_log["on"] = False

    result = health._check_trading(prod_db, ["BTC/USD"], "production",
                                   health.STARTUP_GRACE_SECONDS + 1)

    assert result["status"] == "error"
    assert "halted" in result["detail"] and "BTC/USD" in result["detail"]


def test_a_corrupt_journal_line_halts_every_pair(prod_db):
    order_journal.journal_path(prod_db).write_text("{not json\n")

    halted = order_journal.halted_pairs(prod_db)

    assert order_journal.is_halted("ETH/USD", halted)
    assert order_journal.replay(prod_db) == {"*"}, "kept, never silently dropped"


# --- the Kraken client and the restart path ------------------------------

def test_place_order_sends_the_userref():
    from cryptotrader.exchange.kraken_rest import KrakenRest

    client = KrakenRest("k", "dGVzdF9zZWNyZXQ=")
    sent: list[tuple[str, dict]] = []

    async def post(endpoint, data):
        sent.append((endpoint, data))
        return {"txid": ["OTX-9"]}

    client._post = post  # type: ignore[method-assign]
    assert asyncio.run(client.place_order("BTC/USD", "buy", 0.001, userref=42)) == "OTX-9"
    assert sent == [("AddOrder", {"pair": "BTC/USD", "type": "buy", "ordertype": "market",
                                  "volume": "0.001", "userref": "42"})]


@pytest.mark.parametrize(("open_", "closed", "expected"), [
    ({"OOPEN": {}}, {}, "OOPEN"),
    ({}, {"OCLOSED": {}}, "OCLOSED"),
    ({}, {}, None),
])
def test_find_order_by_userref_checks_open_then_closed(open_, closed, expected):
    from cryptotrader.exchange.kraken_rest import KrakenRest

    client = KrakenRest("k", "dGVzdF9zZWNyZXQ=")

    async def post(endpoint, data):
        assert data == {"userref": "7"}
        return {"open": open_} if endpoint == "OpenOrders" else {"closed": closed}

    client._post = post  # type: ignore[method-assign]
    assert asyncio.run(client.find_order_by_userref(7)) == expected


def test_find_order_by_userref_raises_when_kraken_cannot_answer():
    from cryptotrader.exchange.kraken_rest import KrakenRest

    client = KrakenRest("k", "dGVzdF9zZWNyZXQ=")

    async def post(endpoint, data):
        raise RuntimeError("Kraken API error: ['EService:Unavailable']")

    client._post = post  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        asyncio.run(client.find_order_by_userref(7))


def test_trader_restart_restores_the_journalled_position(prod_db, broken_log, monkeypatch):
    from cryptotrader.trader import Trader

    _buy(_executor(_Kraken()))
    broken_log["on"] = False
    s = get_settings()
    monkeypatch.setattr(s.execution, "maker_entries", False)  # no live REST client

    trader = Trader(price_queue=asyncio.Queue())

    bollinger = trader._strategies["BTC/USD"][0]
    assert bollinger._in_position, "restored long, as the account is"
    assert order_journal.halted_pairs(prod_db) == set()
