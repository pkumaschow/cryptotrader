"""TUI panel: feed and database health indicators."""

import asyncio
import time

import aiohttp
from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import Label, Static

from cryptotrader.health import _BUILD, _check_database, _check_kraken, _start_time

_HEALTH_URL = "http://localhost:8080/health"


async def _fetch_service_uptime() -> int | None:
    """Return uptime_seconds from the running service health endpoint, or None on failure."""
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(_HEALTH_URL, timeout=aiohttp.ClientTimeout(total=3)) as resp:
                if resp.status in (200, 503):
                    data = await resp.json(content_type=None)
                    return data.get("uptime_seconds")
    except (aiohttp.ClientError, TimeoutError, ValueError):
        pass  # service unreachable or not JSON: uptime unknown
    return None


def _fmt_uptime(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    hours, rem = divmod(seconds, 3600)
    minutes = rem // 60
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


class HealthPanel(Widget):
    DEFAULT_CSS = """
    HealthPanel {
        height: auto;
        border: solid $accent;
        padding: 0 1;
        min-width: 28;
        width: 1fr;
    }
    """

    def compose(self) -> ComposeResult:
        yield Label("[bold]Service Health[/bold]")
        yield Static("Checking…", id="health-body")

    def on_mount(self) -> None:
        self.set_interval(30, self.refresh_health)
        self.run_worker(self.refresh_health(), exclusive=True)

    async def refresh_health(self) -> None:
        from cryptotrader.config import get_settings
        settings = get_settings()

        db_result, kraken_result = await asyncio.gather(
            asyncio.to_thread(_check_database, settings.database.path),
            _check_kraken(),
        )

        all_ok = db_result["status"] == "ok" and kraken_result["status"] == "ok"
        status_markup = "[green]OK[/green]" if all_ok else "[red]DEGRADED[/red]"

        db_ok = db_result["status"] == "ok"
        db_markup = "[green]ok[/green]" if db_ok else "[red]error[/red]"

        kraken_ok = kraken_result["status"] == "ok"
        if kraken_ok:
            ks = kraken_result.get("kraken_status", "ok")
            kraken_markup = f"[green]{ks}[/green]"
        else:
            kraken_markup = "[red]error[/red]"

        service_uptime = await _fetch_service_uptime()
        elapsed = int(time.monotonic() - _start_time)
        uptime = _fmt_uptime(service_uptime if service_uptime is not None else elapsed)
        deployed = f"{_BUILD['deployed_at']} ({_BUILD['commit']})"

        lines = [
            f"[cyan]{'Status':>8}[/cyan]  {status_markup}",
            f"[cyan]{'Uptime':>8}[/cyan]  {uptime}",
            f"[cyan]{'Deployed':>8}[/cyan]  {deployed}",
            f"[cyan]{'Database':>8}[/cyan]  {db_markup}",
            f"[cyan]{'Kraken':>8}[/cyan]  {kraken_markup}",
        ]
        self.query_one("#health-body", Static).update("\n".join(lines))
