#!/usr/bin/env python3
"""Regenerate the TUI screenshots in docs/manual/img/.

The screenshots are the real app, driven headless through Textual's test
pilot, so they show exactly what the current code draws. The data is not
real: a seeded random walk stands in for prices, and a temporary database
holds made-up trades. The docs are published, so a screenshot must never be
taken against the live trade log or account.

Nothing here touches the network. Kraken, the health endpoint and the
balance call are replaced with fixed answers for the length of the run.

Usage:
    uv run scripts/tui_screenshots.py            # writes docs/manual/img/*.svg
"""

from __future__ import annotations

import asyncio
import os
import random
import re
import shutil
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Must be set before cryptotrader is imported: config binds the settings path
# at import time, and without this the run would read the real settings.toml
# and its real database.
TMP = Path(tempfile.mkdtemp(prefix="tui-shots-"))
CONFIG = TMP / "settings.toml"
os.environ["CRYPTOTRADER_CONFIG"] = str(CONFIG)

from textual.widgets import RichLog  # noqa: E402

from cryptotrader.config import get_settings  # noqa: E402
from cryptotrader.db import database  # noqa: E402
from cryptotrader.models import Deposit, PriceTick, Side, Trade  # noqa: E402
from cryptotrader.tui import health_panel, price_history  # noqa: E402
from cryptotrader.tui.app import CryptoTraderApp  # noqa: E402
from cryptotrader.tui.trade_log_panel import TradeLogPanel  # noqa: E402

OUT = ROOT / "docs" / "manual" / "img"
SIZE = (170, 46)
NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
START = {"BTC/USD": 91000.0, "ETH/USD": 3050.0, "SOL/USD": 142.0}


def walk(seed: int) -> dict[str, list[tuple[datetime, float]]]:
    """720 hourly closes per pair: 30 days of plausible-looking prices."""
    rng = random.Random(seed)  # noqa: S311 — synthetic prices, not crypto
    out = {}
    for pair, price in START.items():
        points = []
        drift = rng.uniform(-0.0004, 0.0006)
        for i in range(720):
            price *= 1 + drift + rng.gauss(0, 0.006)
            points.append((NOW - timedelta(hours=719 - i), round(price, 2)))
        out[pair] = points
    return out


CLOSES = walk(seed=7)


def at(pair: str, hours_ago: int) -> tuple[datetime, float]:
    return CLOSES[pair][719 - hours_ago]


def trade(pair: str, side: Side, hours_ago: int, qty: float, mode: str,
          strategy: str) -> Trade:
    ts, price = at(pair, hours_ago)
    return Trade(pair=pair, side=side, price=price, quantity=qty, mode=mode,
                 strategy=strategy, timestamp=ts, fee=round(price * qty * 0.004, 4))


def seed_db(path: str, mode: str) -> None:
    """Round trips and open lots for `mode`, plus a deposit."""
    database.init_db(path)
    qty = {"BTC/USD": 0.00055, "ETH/USD": 0.016, "SOL/USD": 0.35}
    if mode == "production":
        plan = [  # (pair, buy hours ago, sell hours ago or None)
            ("BTC/USD", 600, 540), ("ETH/USD", 480, 430), ("SOL/USD", 400, 330),
            ("BTC/USD", 250, 190), ("ETH/USD", 150, 100), ("SOL/USD", 120, 70),
            ("BTC/USD", 40, None), ("SOL/USD", 18, None),
        ]
        strategies = ["bollinger"]
    else:
        plan = [
            ("BTC/USD", 160, 150), ("ETH/USD", 140, 120), ("SOL/USD", 130, 96),
            ("BTC/USD", 90, 72), ("ETH/USD", 60, 44), ("BTC/USD", 30, 12),
            ("ETH/USD", 20, None), ("SOL/USD", 8, None),
        ]
        strategies = ["threshold", "ema", "bollinger"]
    for n, (pair, buy, sell) in enumerate(plan):
        for k, strategy in enumerate(strategies):
            # Stagger strategies a few hours apart so they don't trade in lockstep.
            off = 3 * k if mode == "test" else 0
            if (n + k) % 4 == 3:
                continue
            database.insert_trade(path, trade(pair, Side.BUY, buy + off, qty[pair], mode,
                                              strategy))
            if sell is not None:
                database.insert_trade(path, trade(pair, Side.SELL, max(sell - off, 1),
                                                  qty[pair], mode, strategy))
    database.insert_deposit(path, Deposit(aud_amount=800.0, usd_amount=524.80,
                                          fee_usd=1.57, timestamp=NOW - timedelta(days=3),
                                          notes="top-up", rate_mid=0.6580))


def write_config(mode: str, db: str) -> None:
    toml = (ROOT / "config" / "settings.toml").read_text()
    toml = re.sub(r'(?m)^active = ".*?"', f'active = "{mode}"', toml)
    toml = re.sub(r'(?m)^path = ".*?"', f'path = "{db}"', toml)
    CONFIG.write_text(toml)
    get_settings.cache_clear()
    # The guard that matters: these images are published.
    if Path(get_settings().database.path).parent != TMP:
        raise SystemExit("refusing to screenshot: database is not the synthetic one")


def stub_network() -> None:
    """Fixed answers for everything the TUI would otherwise fetch."""
    async def kraken_ok() -> dict[str, str]:
        return {"status": "ok", "kraken_status": "online"}

    async def uptime() -> int:
        return 3 * 86400 + 5 * 3600 + 17 * 60

    async def closes(pairs: list[str], since: datetime):
        return {p: CLOSES[p] for p in pairs}

    async def balance(self) -> dict[str, float]:
        return {"ZUSD": 412.37, "XXBT": 0.00055, "XETH": 0.0, "SOL": 0.35}

    class Secrets:
        kraken_api_key = "example"

        class kraken_api_secret:  # mimics pydantic SecretStr
            @staticmethod
            def get_secret_value() -> str:
                return "ZXhhbXBsZQ=="

    import cryptotrader.config as config
    from cryptotrader.exchange.kraken_rest import KrakenRest

    health_panel._check_kraken = kraken_ok
    health_panel._fetch_service_uptime = uptime
    health_panel._BUILD.update(deployed_at="2026-11-28 09:14", commit="3c8a176")
    price_history.fetch_kraken_closes = closes
    config.get_secrets = lambda: Secrets()
    KrakenRest.get_balance = balance
    CryptoTraderApp._build_label = staticmethod(lambda: "Built: 2026-11-28 09:14")


async def shoot(mode: str, shots: list[tuple[str, list[str]]],
                hidden: set[str] | None = None) -> None:
    db = str(TMP / f"{mode}-{len(list(TMP.glob('*.db')))}.db")
    seed_db(db, mode)
    write_config(mode, db)
    price_history._cache.update(at=0.0, history=None)

    prices: asyncio.Queue[PriceTick] = asyncio.Queue()
    trades: asyncio.Queue = asyncio.Queue()
    app = CryptoTraderApp(prices, trades, hidden_panels=hidden)
    async with app.run_test(size=SIZE) as pilot:
        for pair, points in CLOSES.items():
            last = points[-1][1]
            prices.put_nowait(PriceTick(pair=pair, bid=round(last * 0.9998, 2),
                                        ask=round(last * 1.0002, 2), last=last))
        await pilot.pause(1.0)
        # Headless, the log writes its history before its size is known and
        # wraps at RichLog's 78-column minimum; a real terminal does not.
        log = app.query_one("#trade-log", RichLog)
        log.min_width = log.scrollable_content_region.width
        app.query_one("#trade-log-panel", TradeLogPanel).re_render()
        await pilot.pause(0.5)
        for name, keys in shots:
            if keys:
                await pilot.press(*keys)
                await pilot.pause(1.0)
            app.save_screenshot(f"{name}.svg", str(OUT))
            print(f"wrote {OUT / name}.svg")


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    stub_network()
    try:
        await shoot("test", [("tui-test-mode", [])])
        await shoot("production", [
            ("tui-production", []),
            ("tui-utc", ["t"]),
            ("tui-chart-percent", ["t", "g"]),
            ("tui-chart-absolute", ["a"]),
        ])
        await shoot("production", [("tui-hidden-panels", [])],
                    hidden={"weekly-summary-panel", "health-panel"})
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
