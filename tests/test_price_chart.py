"""The 30-day price chart screen (#43): rendering, data sources, and the screen itself."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from textual.app import App

from cryptotrader.db import database
from cryptotrader.models import Candle, Side, Trade
from cryptotrader.tui import price_history
from cryptotrader.tui.chart import Marker, Series, render
from cryptotrader.tui.chart_screen import PriceChartScreen, build

NOW = datetime(2026, 11, 28, 9, tzinfo=UTC)
PAIRS = ["BTC/USD", "ETH/USD", "SOL/USD"]
BASE = {"BTC/USD": 60_000.0, "ETH/USD": 3_000.0, "SOL/USD": 100.0}
RISE = {"BTC/USD": 0.10, "ETH/USD": 0.04, "SOL/USD": -0.06}


def closes(pair: str, hours: int = 720) -> list[tuple[datetime, float]]:
    start = NOW - timedelta(hours=hours)
    return [(start + timedelta(hours=h), BASE[pair] * (1 + RISE[pair] * h / hours))
            for h in range(hours + 1)]


async def fake_fetch(pairs, since):
    return {p: closes(p) for p in pairs}


async def failing_fetch(pairs, since):
    raise ConnectionError("network down")


def _braille(text: str) -> int:
    return sum(1 for ch in text if 0x2801 <= ord(ch) <= 0x28FF)


# --- the renderer --------------------------------------------------------

def test_render_draws_a_line_with_axis_labels():
    out = render([Series("BTC/USD", closes("BTC/USD"))], [], 80, 12).plain
    assert _braille(out) > 60, "one dot column per cell at least"
    assert "60,000" in out and "66,000" in out
    assert "29 Oct" in out and "28 Nov" in out


def test_render_places_buy_and_sell_markers():
    t = NOW - timedelta(days=10)
    out = render([Series("BTC/USD", closes("BTC/USD"))],
                 [Marker(t, 62_000, True), Marker(t + timedelta(days=5), 63_500, False)],
                 80, 12).plain
    assert out.count("▲") == 1 and out.count("▼") == 1


def test_render_ignores_markers_outside_the_window():
    out = render([Series("BTC/USD", closes("BTC/USD"))],
                 [Marker(NOW - timedelta(days=40), 61_000, True)], 80, 12).plain
    assert "▲" not in out


def test_render_survives_empty_and_flat_input():
    assert "no data" in render([], [], 80, 12).plain
    flat = [(NOW - timedelta(hours=h), 5.0) for h in range(10, 0, -1)]
    assert _braille(render([Series("X", flat)], [], 80, 12).plain) > 0


def test_percent_mode_overlays_pairs_on_one_axis():
    history = price_history.History(closes={p: closes(p) for p in PAIRS})
    out = build(history, PAIRS, 100, 20, pct=True).plain
    assert "+10.0%" in out and "-6.0%" in out
    assert all(p in out for p in PAIRS), "legend names every pair"


def test_absolute_mode_gives_each_pair_its_own_panel():
    history = price_history.History(closes={p: closes(p) for p in PAIRS})
    out = build(history, PAIRS, 100, 36, pct=False).plain
    assert "66,000" in out and "3,120" in out and "94.00" in out


# --- data sources --------------------------------------------------------

async def test_load_uses_kraken_and_attaches_trades(tmp_db):
    database.insert_trade(tmp_db, Trade(pair="BTC/USD", side=Side.BUY, price=62_000,
                                        quantity=0.001, mode="production",
                                        timestamp=NOW - timedelta(days=3)))
    h = await price_history.load(tmp_db, PAIRS, "production", fetch=fake_fetch,
                                 now=NOW, use_cache=False)
    assert h.source == "Kraken" and h.notes == []
    assert len(h.closes["SOL/USD"]) == 721
    assert [t.price for t in h.trades["BTC/USD"]] == [62_000]


async def test_fetch_failure_falls_back_to_stored_candles_with_a_note(tmp_db):
    for hrs in range(48, 0, -1):
        database.insert_candle(tmp_db, Candle(
            pair="BTC/USD", timeframe=60, open=1, high=1, low=1, close=60_000 + hrs,
            tick_count=1, timestamp=NOW - timedelta(hours=hrs)))

    h = await price_history.load(tmp_db, PAIRS, "production", fetch=failing_fetch,
                                 now=NOW, use_cache=False)

    assert h.source == "stored candles"
    assert len(h.closes["BTC/USD"]) == 48
    assert any("Kraken unavailable" in n and "network down" in n for n in h.notes)
    assert any("ETH/USD" in n and "SOL/USD" in n for n in h.notes), "gaps are named"


async def test_tests_cannot_reach_the_live_ohlc_endpoint(tmp_db):
    h = await price_history.load(tmp_db, ["BTC/USD"], "production", now=NOW,
                                 use_cache=False)
    assert h.source == "stored candles", "the conftest guard refused the real fetch"


async def test_successful_loads_are_cached_for_an_hour(tmp_db, monkeypatch):
    monkeypatch.setattr(price_history, "_cache", {"at": 0.0, "history": None})
    calls = []

    async def counting(pairs, since):
        calls.append(1)
        return await fake_fetch(pairs, since)

    await price_history.load(tmp_db, PAIRS, "production", fetch=counting, now=NOW)
    await price_history.load(tmp_db, PAIRS, "production", fetch=counting, now=NOW)
    assert len(calls) == 1


# --- the screen ----------------------------------------------------------

class _Host(App):
    def __init__(self, screen: PriceChartScreen) -> None:
        super().__init__()
        self._chart = screen

    def on_mount(self) -> None:
        self.push_screen(self._chart)


@pytest.mark.parametrize("fetch, source", [(fake_fetch, "Kraken"),
                                           (failing_fetch, "stored candles")])
async def test_screen_renders_and_toggles_scale(tmp_db, fetch, source):
    screen = PriceChartScreen(tmp_db, PAIRS, "production", fetch=fetch)
    price_history._cache.update(at=0.0, history=None)
    async with _Host(screen).run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        status = str(screen.query_one("#chart-status").render())
        assert f"source: {source}" in status
        if source != "Kraken":
            assert "⚠" in status
        assert screen.pct
        await pilot.press("a")
        assert not screen.pct
        await pilot.press("escape")
        assert not isinstance(pilot.app.screen, PriceChartScreen)


def test_g_opens_the_chart_from_the_main_app():
    from cryptotrader.tui.app import CryptoTraderApp
    keys = {b.key: b.action for b in CryptoTraderApp.BINDINGS}
    assert keys["g"] == "price_chart"


async def test_screen_screenshot_shows_the_chart(tmp_db, tmp_path):
    """Saves chart.svg and chart-abs.svg under tmp_path, so the layout can be looked at."""
    for days, side, price in ((20, Side.BUY, 3_100), (8, Side.SELL, 3_250)):
        database.insert_trade(tmp_db, Trade(pair="ETH/USD", side=side, price=price,
                                            quantity=0.01, mode="production",
                                            timestamp=NOW - timedelta(days=days)))
    price_history._cache.update(at=0.0, history=None)
    screen = PriceChartScreen(tmp_db, PAIRS, "production", fetch=fake_fetch)
    async with _Host(screen).run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.3)
        pilot.app.save_screenshot("chart.svg", path=str(tmp_path))
        await pilot.press("a")
        await pilot.pause(0.1)
        pilot.app.save_screenshot("chart-abs.svg", path=str(tmp_path))
    svg = (tmp_path / "chart.svg").read_text()
    assert "▲" in svg and "▼" in svg
