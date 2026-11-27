"""Monitor-mode poller: survives DB failures and logs each outage once (#46)."""
from __future__ import annotations

import asyncio
import logging
from unittest.mock import patch

import pytest

from cryptotrader import main


async def test_poll_logs_an_outage_once_and_its_recovery(caplog):
    outcomes = [RuntimeError("locked"), RuntimeError("locked"), RuntimeError("locked"), []]
    sleeps = 0

    def query_trades(*_a, **_k):
        result = outcomes.pop(0) if outcomes else []
        if isinstance(result, Exception):
            raise result
        return result

    async def fake_sleep(_s):
        nonlocal sleeps
        sleeps += 1
        if sleeps > 5:
            raise asyncio.CancelledError

    with (
        patch.object(main.database, "query_trades", side_effect=query_trades),
        patch.object(main.database, "query_rejected_orders", return_value=[]),
        patch.object(main.asyncio, "sleep", fake_sleep),
        caplog.at_level(logging.INFO, logger="cryptotrader.main"),
        pytest.raises(asyncio.CancelledError),
    ):
        await main._poll_new_trades(asyncio.Queue(), "unused.db")

    failures = [r for r in caplog.records if "Monitor poll failed" in r.message]
    assert len(failures) == 1, "three failed polls, one warning"
    assert failures[0].exc_info is not None
    assert any("Monitor poll recovered" in r.message for r in caplog.records)
