"""TUI panel: what is held right now, priced on every tick (#44).

Lots come from the trade log through the same FIFO matcher as realized P&L, so
the unrealised figure here is what the sell would record if it filled at the
current bid: net of the lots' entry fees and of a taker exit fee. The stop is
the one the strategy enforces, measured from its latest open entry (what
`restore()` rebuilds on start).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime

from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import DataTable, Label

from cryptotrader.config import get_settings
from cryptotrader.db import database
from cryptotrader.models import PriceTick
from cryptotrader.statistics import HISTORIC_TAKER_FEE_PCT, leg_fee, open_lots


@dataclass(frozen=True)
class OpenPosition:
    pair: str
    strategy: str
    quantity: float
    avg_entry: float
    entry_fees: float        # entry fees still attached to the open quantity
    opened_at: datetime      # oldest open lot
    stop_price: float | None
    exit_fee_pct: float


@dataclass(frozen=True)
class PositionMark:
    unrealised: float
    stop_distance_pct: float | None   # % the bid can fall before the stop; < 0 = through it


def positions_from_trades(trades, currencies) -> list[OpenPosition]:
    """Open positions per (pair, strategy), sorted by pair then strategy."""
    out: list[OpenPosition] = []
    for (pair, strategy), lots in sorted(open_lots(trades).items()):
        qty = sum(left for _, left in lots)
        if qty <= 1e-8:
            continue
        cost = sum(buy.price * left for buy, left in lots)
        fees = sum(leg_fee(buy) * (left / buy.quantity) for buy, left in lots
                   if buy.quantity > 0)
        cfg = currencies.get(pair)
        stop_price = None
        exit_fee_pct = HISTORIC_TAKER_FEE_PCT
        if cfg is not None and strategy == "bollinger":
            if cfg.bollinger.stop_loss_pct > 0:
                stop_price = lots[-1][0].price * (1 - cfg.bollinger.stop_loss_pct / 100)
            if cfg.bollinger.fee_pct > 0:
                exit_fee_pct = cfg.bollinger.fee_pct
        out.append(OpenPosition(
            pair=pair, strategy=strategy, quantity=qty, avg_entry=cost / qty,
            entry_fees=fees, opened_at=lots[0][0].timestamp,
            stop_price=stop_price, exit_fee_pct=exit_fee_pct,
        ))
    return out


def mark(pos: OpenPosition, bid: float) -> PositionMark:
    """Value `pos` as if sold at `bid` now, net of both legs' fees."""
    exit_fee = bid * pos.quantity * pos.exit_fee_pct / 100
    unrealised = (bid - pos.avg_entry) * pos.quantity - pos.entry_fees - exit_fee
    distance = None
    if pos.stop_price is not None and bid > 0:
        distance = (bid - pos.stop_price) / bid * 100
    return PositionMark(unrealised=unrealised, stop_distance_pct=distance)


def _fmt_price(p: float) -> str:
    return f"{p:,.2f}" if p >= 100 else f"{p:.4f}"


def _fmt_age(opened: datetime, now: datetime) -> str:
    if opened.tzinfo is None:
        opened = opened.replace(tzinfo=UTC)
    secs = max(0, int((now - opened).total_seconds()))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {rem // 60}m"


class PositionsPanel(Widget):
    DEFAULT_CSS = """
    PositionsPanel {
        height: auto;
        border: solid $accent;
        padding: 0 1;
    }
    PositionsPanel > DataTable {
        height: auto;
    }
    """

    COLUMNS = ("Pair", "Strategy", "Qty", "Entry", "Held", "Bid", "Unreal P&L", "Stop")

    def compose(self) -> ComposeResult:
        yield Label("[bold]Open Positions[/bold]")
        yield DataTable(id="positions-table")

    def on_mount(self) -> None:
        table = self.query_one("#positions-table", DataTable)
        table.add_columns(*self.COLUMNS)
        table.cursor_type = "none"
        self._positions: list[OpenPosition] = []
        self._bids: dict[str, float] = {}
        self.set_interval(10, self.refresh_positions)
        self.run_worker(self.refresh_positions(), exclusive=True)

    async def refresh_positions(self) -> None:
        def _query() -> list[OpenPosition]:
            settings = get_settings()
            trades = database.query_trades(
                settings.database.path, mode=settings.mode.active, read_only=True)
            return positions_from_trades(trades, settings.currencies)

        try:
            self._positions = await asyncio.to_thread(_query)
        except Exception:  # noqa: BLE001 — a locked DB retries on the next interval
            return
        self._render_rows()

    def update_tick(self, tick: PriceTick) -> None:
        if tick.bid > 0:
            self._bids[tick.pair] = tick.bid
        if any(p.pair == tick.pair for p in self._positions):
            self._render_rows()

    def _render_rows(self) -> None:
        table = self.query_one("#positions-table", DataTable)
        table.clear()
        if not self._positions:
            table.add_row("[dim]flat[/dim]", *([""] * (len(self.COLUMNS) - 1)))
            return
        now = datetime.now(UTC)
        for pos in self._positions:
            bid = self._bids.get(pos.pair)
            stop = _fmt_price(pos.stop_price) if pos.stop_price is not None else "—"
            if bid is None:
                bid_s, pnl_s = "…", "…"
            else:
                m = mark(pos, bid)
                colour = "green" if m.unrealised >= 0 else "red"
                bid_s = _fmt_price(bid)
                pnl_s = f"[{colour}]{m.unrealised:+,.2f}[/{colour}]"
                if m.stop_distance_pct is not None:
                    warn = "red" if m.stop_distance_pct < 2 else "dim"
                    stop = f"{stop} [{warn}]({m.stop_distance_pct:+.1f}%)[/{warn}]"
            table.add_row(
                pos.pair, pos.strategy, f"{pos.quantity:.8f}".rstrip("0").rstrip("."),
                _fmt_price(pos.avg_entry), _fmt_age(pos.opened_at, now),
                bid_s, pnl_s, stop,
            )
