"""TUI panel: rolling weekly performance summary."""

import asyncio
from datetime import UTC, datetime, timedelta

from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import DataTable, Label

from cryptotrader.config import get_settings
from cryptotrader.db import database
from cryptotrader.models import Side


def weekly_counts(db_path: str, pairs: list[str], mode: str,
                  now: datetime | None = None) -> list[tuple[str, int, int]]:
    """Buys and sells per pair over the last 7 days in `mode`, then a TOTAL row.

    Filtered by mode (#54): a database that has seen test-mode runs would
    otherwise count paper trades as live activity.
    """
    since = (now or datetime.now(UTC)) - timedelta(days=7)
    trades = database.query_trades(db_path, mode=mode, since=since, read_only=True)
    counts: dict[str, dict[str, int]] = {pair: {"buy": 0, "sell": 0} for pair in pairs}
    for trade in trades:
        entry = counts.setdefault(trade.pair, {"buy": 0, "sell": 0})
        entry["buy" if trade.side == Side.BUY else "sell"] += 1
    rows = [(pair, v["buy"], v["sell"]) for pair, v in sorted(counts.items())]
    rows.append(("TOTAL", sum(v["buy"] for v in counts.values()),
                 sum(v["sell"] for v in counts.values())))
    return rows


class WeeklySummaryPanel(Widget):
    DEFAULT_CSS = """
    WeeklySummaryPanel {
        height: auto;
        border: solid $accent;
        padding: 0 1;
        min-width: 36;
    }
    WeeklySummaryPanel > DataTable {
        height: auto;
    }
    """

    def compose(self) -> ComposeResult:
        yield Label("[bold]Past 7 Days[/bold]")
        yield DataTable(id="weekly-table")

    def on_mount(self) -> None:
        table = self.query_one("#weekly-table", DataTable)
        _, self._col_buys, self._col_sells = table.add_columns("Pair", "Buys", "Sells")
        table.cursor_type = "none"
        self._known_rows: set[str] = set()
        self.set_interval(30, self.refresh_summary)
        self.run_worker(self.refresh_summary(), exclusive=True)

    async def refresh_summary(self) -> None:
        settings = get_settings()
        rows = await asyncio.to_thread(weekly_counts, settings.database.path,
                                       list(settings.currencies), settings.mode.active)
        table = self.query_one("#weekly-table", DataTable)

        for pair, buys, sells in rows:
            buy_str = f"[green]{buys}[/green]"
            sell_str = f"[red]{sells}[/red]"
            if pair in self._known_rows:
                table.update_cell(pair, self._col_buys, buy_str, update_width=False)
                table.update_cell(pair, self._col_sells, sell_str, update_width=False)
            else:
                label = f"[bold]{pair}[/bold]" if pair == "TOTAL" else pair
                table.add_row(label, buy_str, sell_str, key=pair)
                self._known_rows.add(pair)
