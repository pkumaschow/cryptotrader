"""The health panel renders, including the deploy line that broke in !9."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

from textual.app import App, ComposeResult
from textual.widgets import Static

import cryptotrader.health as health
from cryptotrader.tui.health_panel import HealthPanel


class _Host(App):
    def compose(self) -> ComposeResult:
        yield HealthPanel(id="health-panel")


async def test_health_panel_shows_deploy_time_and_commit(test_config_path, monkeypatch):
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    monkeypatch.setitem(health._BUILD, "deployed_at", "2026-11-27T09:33:07Z")
    monkeypatch.setitem(health._BUILD, "commit", "47fdcbec")
    with (
        patch("cryptotrader.tui.health_panel._check_database", return_value={"status": "ok"}),
        patch("cryptotrader.tui.health_panel._check_kraken", new_callable=AsyncMock,
              return_value={"status": "ok", "kraken_status": "online"}),
        patch("cryptotrader.tui.health_panel._fetch_service_uptime", new_callable=AsyncMock,
              return_value=125),
    ):
        app = _Host()
        async with app.run_test() as pilot:
            panel = app.query_one(HealthPanel)
            await panel.refresh_health()
            await pilot.pause()
            text = str(app.query_one("#health-body", Static).render())
    assert "2026-11-27T09:33:07Z (47fdcbec)" in text
    assert "OK" in text and "2m" in text
