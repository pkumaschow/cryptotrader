"""Discretionary trades through the bot's rails (#38)."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from cryptotrader import manual, order_journal
from cryptotrader.config import get_settings
from cryptotrader.db import database
from cryptotrader.models import Side, Trade
from cryptotrader.statistics import open_position_quantity

PRICE = 100.0
PAIR = "SOL/USD"


@pytest.fixture
def prod(tmp_path, monkeypatch):
    db = str(tmp_path / "m.db")
    database.init_db(db)
    get_settings.cache_clear()
    s = get_settings()
    monkeypatch.setattr(s.mode, "active", "production")
    monkeypatch.setattr(s.database, "path", db)
    yield db
    get_settings.cache_clear()


def buy(db, qty, strategy="bollinger", hours=48, price=90.0):
    database.insert_trade(db, Trade(pair=PAIR, side=Side.BUY, price=price, quantity=qty,
                                    mode="production", strategy=strategy, fee=0.0,
                                    timestamp=datetime.now(UTC) - timedelta(hours=hours)))


def held(db, strategy):
    return open_position_quantity(PAIR, "production", strategy=strategy, db_path=db)


def plan(db, side, qty=None, usd=None, quote=10_000.0, base=100.0):
    return manual.plan(db, PAIR, side, PRICE, qty=qty, usd=usd,
                       quote_balance=quote, base_balance=base)


# --- the rails --------------------------------------------------------------

def test_buy_within_rails_is_one_manual_leg(prod):
    p = plan(prod, "buy", usd=50)
    assert p.refusal is None
    assert p.quantity == pytest.approx(0.5)
    assert [(leg.strategy, leg.quantity) for leg in p.legs] == [("manual", 0.5)]


@pytest.mark.parametrize("kwargs, why", [
    ({"usd": 600}, "max_order_usd"),
    ({"usd": 50, "quote": 20.0}, "need $50.00, have $20.00"),
])
def test_buy_refusals(prod, kwargs, why):
    assert why in plan(prod, "buy", **kwargs).refusal


def test_daily_loss_limit_refuses(prod):
    buy(prod, 1.0, hours=1, price=200.0)
    database.insert_trade(prod, Trade(pair=PAIR, side=Side.SELL, price=100.0, quantity=1.0,
                                      mode="production", strategy="bollinger", fee=0.0,
                                      timestamp=datetime.now(UTC)))
    assert "daily loss limit" in plan(prod, "buy", usd=10).refusal


def test_unconfigured_pair_and_test_mode_are_refused(prod, monkeypatch):
    p = manual.plan(prod, "XLM/USD", "buy", 1.0, usd=5, quote_balance=100, base_balance=0)
    assert "not a configured pair" in p.refusal
    monkeypatch.setattr(get_settings().mode, "active", "test")
    assert "production account" in plan(prod, "buy", usd=5).refusal


# --- sells: manual first, then the strategy's coin, loudly -----------------------

def test_sell_takes_manual_holdings_first(prod):
    buy(prod, 0.3, strategy="manual")
    buy(prod, 0.5)
    p = plan(prod, "sell", qty=0.2)
    assert [(leg.strategy, leg.quantity) for leg in p.legs] == [("manual", 0.2)]
    assert p.warnings == []


def test_sell_past_manual_takes_the_strategy_and_says_it_goes_flat(prod):
    buy(prod, 0.3, strategy="manual")
    buy(prod, 0.5)
    p = plan(prod, "sell", qty=0.8)
    assert [(leg.strategy, round(leg.quantity, 8)) for leg in p.legs] == [
        ("manual", 0.3), ("bollinger", 0.5)]
    assert any("bollinger goes FLAT" in w for w in p.warnings)


def test_partial_strategy_sell_says_what_is_left(prod):
    buy(prod, 0.5)
    p = plan(prod, "sell", qty=0.2)
    assert any("bollinger keeps 0.30000000" in w for w in p.warnings)


def test_selling_more_than_the_log_holds_is_refused(prod):
    buy(prod, 0.5)
    assert "outside the bot's books" in plan(prod, "sell", qty=0.6).refusal


def test_selling_more_than_kraken_holds_is_refused(prod):
    buy(prod, 0.5)
    assert "Kraken balance" in plan(prod, "sell", qty=0.5, base=0.4).refusal


# --- execute ----------------------------------------------------------------------

class _Kraken:
    def __init__(self, base=10.0, place_raises=False, lookup="found"):
        self.base, self.place_raises, self.lookup = base, place_raises, lookup
        self.orders: list[tuple] = []
        self.closed = False

    async def get_balance(self):
        return {"ZUSD": 10_000.0, "SOL": self.base}

    async def place_order(self, pair, side, qty, userref=None):
        self.orders.append((pair, side, qty))
        if self.place_raises:
            raise TimeoutError("reply lost")
        return "OMAN-1"

    async def find_order_by_userref(self, userref):
        if self.lookup == "error":
            raise ConnectionError("down")
        return "OMAN-LATE" if self.lookup == "found" else None

    async def close(self):
        self.closed = True


async def _price(pair):
    return PRICE


def run(**kw):
    defaults = dict(pair=PAIR, side="sell", usd=None, qty=0.8, confirmed_price=PRICE,
                    price_fn=_price, lookup_delay=0)
    defaults.update(kw)
    return asyncio.run(manual.execute(**defaults))


def test_execute_records_one_row_per_leg_and_closes_the_strategy_lot(prod):
    buy(prod, 0.3, strategy="manual")
    buy(prod, 0.5)
    k = _Kraken()

    out = run(rest=k)

    assert out["ok"] and out["txid"] == "OMAN-1"
    assert k.orders == [(PAIR, "sell", 0.8)], "one exchange order"
    rows = [t for t in database.query_trades(prod, mode="production") if t.side is Side.SELL]
    assert sorted((t.strategy, t.txid) for t in rows) == [("bollinger", "OMAN-1"),
                                                          ("manual", "OMAN-1")]
    assert held(prod, "bollinger") == 0 and held(prod, "manual") == 0
    assert all(t.pnl == pytest.approx(10 * t.quantity - t.fee) for t in rows)
    assert k.closed


def test_a_manual_buy_never_becomes_a_strategy_position(prod):
    run(rest=_Kraken(), side="buy", qty=None, usd=50)
    assert held(prod, "manual") == pytest.approx(0.5)
    assert held(prod, "bollinger") == 0, "the strategy's restore and exits ignore it"


def test_execute_refuses_while_the_bot_holds_the_lock(prod):
    lock = manual._take_lock(prod)
    try:
        out = run(rest=_Kraken())
    finally:
        lock.close()
    assert not out["ok"] and "stop the service" in out["error"]


def test_execute_aborts_if_the_price_moved(prod):
    buy(prod, 1.0)
    k = _Kraken()
    out = run(rest=k, confirmed_price=95.0)
    assert not out["ok"] and "price moved" in out["error"]
    assert k.orders == []


def test_halted_pair_is_refused(prod):
    order_journal.journal_path(prod).write_text("{broken\n")
    out = run(rest=_Kraken())
    assert not out["ok"] and "halted" in out["error"]


def test_lost_reply_found_on_kraken_is_recorded(prod):
    buy(prod, 1.0)
    out = run(rest=_Kraken(place_raises=True, lookup="found"), qty=0.5)
    assert out["ok"] and out["txid"] == "OMAN-LATE"


def test_lost_reply_kraken_cannot_answer_halts_the_pair(prod):
    buy(prod, 1.0)
    out = run(rest=_Kraken(place_raises=True, lookup="error"), qty=0.5)
    assert not out["ok"] and "UNKNOWN" in out["error"]
    assert order_journal.halted_pairs(prod) == {PAIR}


def test_lost_reply_kraken_never_had_is_a_refusal(prod):
    buy(prod, 1.0)
    out = run(rest=_Kraken(place_raises=True, lookup="absent"), qty=0.5)
    assert not out["ok"] and "refused" in out["error"]
    assert order_journal.halted_pairs(prod) == set()


# --- the workstation CLI ------------------------------------------------------------

def test_cli_always_restarts_the_service(monkeypatch):
    from scripts import trade
    seen = {}

    class R:
        returncode, stdout, stderr = 0, '{"ok": true}', ""

    def fake_run(argv, **kw):
        seen["cmd"] = argv[-1]
        return R()

    monkeypatch.setattr(trade.subprocess, "run", fake_run)
    trade._remote(["execute", "--pair", PAIR], wrap_service=True)
    cmd = seen["cmd"]
    assert cmd.index("systemctl stop") < cmd.index("cryptotrader.manual") < cmd.index(
        "systemctl start")
    assert "&& {" in cmd and "}; sudo -n systemctl start" in cmd, "start runs on any outcome"
