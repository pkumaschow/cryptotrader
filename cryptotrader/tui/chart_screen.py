"""The 30-day price chart screen, opened with `g` (#43).

Percent change is the default because the pairs differ by three orders of
magnitude: on one absolute axis, SOL would be a flat line under BTC. Absolute
prices get one panel per pair instead. Buys and sells from the trade log are
drawn over the line, so entry and exit quality can be read at a glance.
"""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import Footer, Static

from cryptotrader.models import Side
from cryptotrader.tui import price_history
from cryptotrader.tui.chart import PALETTE, Marker, Series, gutter_for, render


def build(history: price_history.History, pairs: list[str], width: int, height: int,
          pct: bool) -> Text:
    """The chart for `history` at this size, as one Rich Text."""
    pairs = [p for p in pairs if history.closes.get(p)]
    if not pairs:
        return Text("no price data", style="dim")
    if pct:
        series, markers = [], []
        for i, pair in enumerate(pairs):
            points = history.closes[pair]
            base = points[0][1]
            series.append(Series(pair, [(t, (v / base - 1) * 100) for t, v in points],
                                 PALETTE[i % len(PALETTE)]))
            markers += [Marker(t.timestamp, (t.price / base - 1) * 100, t.side is Side.BUY)
                        for t in history.trades.get(pair, [])]
        return render(series, markers, width, height, pct=True,
                      title="30 days, % change from the first close")
    out = Text(no_wrap=True, overflow="crop")
    each = max(6, height // len(pairs))
    # One gutter for every panel, so the plots start in the same column.
    gutter = max(gutter_for(min(v for _, v in history.closes[p]),
                            max(v for _, v in history.closes[p]), False) for p in pairs)
    for i, pair in enumerate(pairs):
        markers = [Marker(t.timestamp, t.price, t.side is Side.BUY)
                   for t in history.trades.get(pair, [])]
        out.append(render([Series(pair, history.closes[pair], PALETTE[i % len(PALETTE)])],
                          markers, width, each, title=pair, min_gutter=gutter))
        if i < len(pairs) - 1:
            out.append("\n")
    return out


class PriceChartScreen(Screen):
    """Thirty days of hourly closes for every configured pair, with trade markers."""

    BINDINGS = [
        Binding("escape,g,q", "app.pop_screen", "Back"),
        Binding("a", "toggle_scale", "% / absolute"),
        Binding("r", "reload", "Refresh"),
    ]
    CSS = """
    #chart-status { height: auto; padding: 0 1; color: $text-muted; }
    #chart-body { height: 1fr; padding: 0 1; }
    """

    def __init__(self, db_path: str, pairs: list[str], mode: str,
                 fetch: price_history.Fetcher | None = None) -> None:
        super().__init__()
        self._db_path, self._pairs, self._mode, self._fetch = db_path, pairs, mode, fetch
        self._history: price_history.History | None = None
        self.pct = True

    def compose(self) -> ComposeResult:
        yield Static("loading 30 days of prices…", id="chart-status")
        yield Static("", id="chart-body")
        yield Footer()

    def on_mount(self) -> None:
        self.run_worker(self._load(use_cache=True), exclusive=True)

    async def _load(self, use_cache: bool) -> None:
        self._history = await price_history.load(self._db_path, self._pairs, self._mode,
                                                 fetch=self._fetch, use_cache=use_cache)
        self._redraw()

    def _redraw(self) -> None:
        if self._history is None:
            return
        h = self._history
        n = sum(len(v) for v in h.trades.values())
        status = Text(f"source: {h.source}  ·  {n} trade(s)  ·  ▲ buy  ▼ sell")
        for note in h.notes:
            status.append("\n⚠ " + note, style="yellow")
        self.query_one("#chart-status", Static).update(status)
        body = self.query_one("#chart-body", Static)
        size = body.content_size
        body.update(build(h, self._pairs, max(size.width, 40), max(size.height, 12), self.pct))

    def on_resize(self) -> None:
        self.call_after_refresh(self._redraw)

    def action_toggle_scale(self) -> None:
        self.pct = not self.pct
        self._redraw()

    def action_reload(self) -> None:
        self.query_one("#chart-status", Static).update("refreshing…")
        self.run_worker(self._load(use_cache=False), exclusive=True)
