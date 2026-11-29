"""Tests for the health check server caching behaviour.

Every check is stubbed: the trading check reads whatever database the settings
point at, which differs between a dev checkout and a clean CI clone.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer

import cryptotrader.health as health_module


@pytest.fixture(autouse=True)
def reset_health_cache():
    """Reset module-level health cache between tests."""
    health_module._cached_result = None
    health_module._cached_at = 0.0
    yield
    health_module._cached_result = None
    health_module._cached_at = 0.0


@pytest.fixture
def mock_checks():
    db_ok = {"status": "ok"}
    kraken_ok = {"status": "ok", "kraken_status": "online"}
    return db_ok, kraken_ok


async def _make_app():
    from aiohttp import web

    app = web.Application()
    app.router.add_get("/health", health_module._handle_health)
    return app


async def test_cache_miss_makes_live_calls(test_config_path, mock_checks, monkeypatch):
    """First request triggers live DB and Kraken checks."""
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    db_ok, kraken_ok = mock_checks

    kraken_patch = patch(
        "cryptotrader.health._check_kraken", new_callable=AsyncMock, return_value=kraken_ok
    )
    with (
        patch("cryptotrader.health._check_database", return_value=db_ok) as mock_db,
        patch("cryptotrader.health._check_trading", return_value={"status": "ok"}),
        kraken_patch as mock_kraken,
    ):
        app = await _make_app()
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/health")
            assert resp.status == 200
            data = await resp.json()

    assert mock_db.call_count == 1
    assert mock_kraken.call_count == 1
    assert data["checks"]["database"] == db_ok
    assert data["checks"]["kraken_api"] == kraken_ok
    assert "uptime_seconds" in data


async def test_cache_hit_skips_live_calls(test_config_path, mock_checks, monkeypatch):
    """Second request within TTL uses cached result — no live calls."""
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    db_ok, kraken_ok = mock_checks

    kraken_patch = patch(
        "cryptotrader.health._check_kraken", new_callable=AsyncMock, return_value=kraken_ok
    )
    with (
        patch("cryptotrader.health._check_database", return_value=db_ok) as mock_db,
        patch("cryptotrader.health._check_trading", return_value={"status": "ok"}),
        kraken_patch as mock_kraken,
    ):
        app = await _make_app()
        async with TestClient(TestServer(app)) as client:
            await client.get("/health")
            resp2 = await client.get("/health")
            assert resp2.status == 200
            data = await resp2.json()

    assert mock_db.call_count == 1, "DB should only be called once within TTL"
    assert mock_kraken.call_count == 1, "Kraken should only be called once within TTL"
    assert data["checks"]["database"] == db_ok
    assert data["checks"]["kraken_api"] == kraken_ok


async def test_cache_expired_makes_new_calls(test_config_path, mock_checks, monkeypatch):
    """After TTL expires, next request triggers fresh live calls."""
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    db_ok, kraken_ok = mock_checks

    # Pre-seed an expired cache entry
    health_module._cached_result = {"database": db_ok, "kraken_api": kraken_ok}
    health_module._cached_at = 0.0  # epoch — always expired

    kraken_patch = patch(
        "cryptotrader.health._check_kraken", new_callable=AsyncMock, return_value=kraken_ok
    )
    with (
        patch("cryptotrader.health._check_database", return_value=db_ok) as mock_db,
        patch("cryptotrader.health._check_trading", return_value={"status": "ok"}),
        kraken_patch as mock_kraken,
    ):
        app = await _make_app()
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/health")
            assert resp.status == 200

    assert mock_db.call_count == 1, "Expired cache must trigger a fresh DB call"
    assert mock_kraken.call_count == 1, "Expired cache must trigger a fresh Kraken call"


async def test_uptime_seconds_is_live(test_config_path, mock_checks, monkeypatch):
    """uptime_seconds reflects current time, not cached value."""
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    db_ok, kraken_ok = mock_checks

    with (
        patch("cryptotrader.health._check_database", return_value=db_ok),
        patch("cryptotrader.health._check_trading", return_value={"status": "ok"}),
        patch("cryptotrader.health._check_kraken", new_callable=AsyncMock, return_value=kraken_ok),
    ):
        app = await _make_app()
        async with TestClient(TestServer(app)) as client:
            resp1 = await client.get("/health")
            d1 = await resp1.json()
            resp2 = await client.get("/health")
            d2 = await resp2.json()

    # Both responses should report uptime (non-negative); second >= first
    assert d1["uptime_seconds"] >= 0
    assert d2["uptime_seconds"] >= d1["uptime_seconds"]


async def test_degraded_status_on_check_failure(test_config_path, monkeypatch):
    """503 returned when any check reports error."""
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)

    db_err = {"status": "error", "detail": "connection refused"}
    kraken_ok = {"status": "ok", "kraken_status": "online"}

    with (
        patch("cryptotrader.health._check_database", return_value=db_err),
        patch("cryptotrader.health._check_trading", return_value={"status": "ok"}),
        patch("cryptotrader.health._check_kraken", new_callable=AsyncMock, return_value=kraken_ok),
    ):
        app = await _make_app()
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/health")
            assert resp.status == 503
            data = await resp.json()

    assert data["status"] == "degraded"
    assert data["checks"]["database"]["status"] == "error"


def test_build_info_reads_deploy_marker(tmp_path):
    """deployed_at and commit come from the BUILD_INFO deploy.sh writes (#40)."""
    marker = tmp_path / "BUILD_INFO"
    marker.write_text("deployed_at=2026-11-27T09:00:00Z\ncommit=abc1234\n")
    assert health_module._build_info(marker) == {
        "deployed_at": "2026-11-27T09:00:00Z", "commit": "abc1234",
    }


def test_build_info_missing_is_unknown(tmp_path):
    """No marker (a dev checkout) reports unknown rather than a misleading mtime."""
    assert health_module._build_info(tmp_path / "absent") == {
        "deployed_at": "unknown", "commit": "unknown",
    }


async def test_health_server_has_no_access_log(monkeypatch):
    """The 30s /health poll must not write an access line per request (#21)."""
    from aiohttp import web

    seen: dict = {}
    real_init = web.AppRunner.__init__

    def spy(self, app, **kwargs):
        seen.update(kwargs)
        real_init(self, app, **kwargs)

    monkeypatch.setattr(web.AppRunner, "__init__", spy)
    monkeypatch.setattr(web.TCPSite, "start", AsyncMock())
    task = asyncio.create_task(health_module.run(port=0))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "access_log" in seen and seen["access_log"] is None


async def test_stale_trading_degrades_health(test_config_path, monkeypatch):
    """A failed trading check alone turns /health into a 503 (#16)."""
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    with (
        patch("cryptotrader.health._check_database", return_value={"status": "ok"}),
        patch("cryptotrader.health._check_kraken", new_callable=AsyncMock,
              return_value={"status": "ok", "kraken_status": "online"}),
        patch("cryptotrader.health._check_trading",
              return_value={"status": "error", "detail": "no candle for >3h: BTC/USD"}),
    ):
        app = await _make_app()
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/health")
            data = await resp.json()
    assert resp.status == 503
    assert data["status"] == "degraded"
    assert data["checks"]["trading"]["detail"].startswith("no candle")


# --- who sees the details (#4) -------------------------------------------


@pytest.fixture
def stub_checks():
    with (
        patch("cryptotrader.health._check_database", return_value={"status": "ok"}),
        patch("cryptotrader.health._check_trading", return_value={"status": "ok"}),
        patch("cryptotrader.health._check_kraken", new_callable=AsyncMock,
              return_value={"status": "ok"}),
    ):
        yield


@pytest.fixture
def health_token(monkeypatch):
    """Configure a token, and make the caller look like it is on the LAN."""
    from cryptotrader.config import get_secrets

    monkeypatch.setenv("HEALTH_TOKEN", "s3cret")
    get_secrets.cache_clear()
    monkeypatch.setattr(health_module, "_is_local", lambda request: False)
    yield "s3cret"
    get_secrets.cache_clear()


async def _get(headers=None):
    app = await _make_app()
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/health", headers=headers or {})
        return resp.status, await resp.json()


async def test_localhost_sees_the_details(test_config_path, stub_checks, monkeypatch):
    """The TUI and SSH sessions poll from the Pi itself and need the full body."""
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    status, data = await _get()
    assert status == 200
    assert {"mode", "commit", "checks"} <= data.keys()


async def test_lan_caller_without_a_token_sees_status_only(
        test_config_path, stub_checks, health_token, monkeypatch):
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    status, data = await _get()
    assert status == 200
    assert data == {"status": "ok"}


async def test_lan_caller_with_the_token_sees_the_details(
        test_config_path, stub_checks, health_token, monkeypatch):
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    _, data = await _get({"Authorization": f"Bearer {health_token}"})
    assert {"mode", "commit", "checks"} <= data.keys()


async def test_wrong_token_sees_status_only(
        test_config_path, stub_checks, health_token, monkeypatch):
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    _, data = await _get({"Authorization": "Bearer wrong"})
    assert data == {"status": "ok"}


async def test_no_configured_token_never_unlocks(test_config_path, stub_checks, monkeypatch):
    """An empty HEALTH_TOKEN must not match an empty or bare 'Bearer ' header."""
    from cryptotrader.config import get_secrets

    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    monkeypatch.setenv("HEALTH_TOKEN", "")
    get_secrets.cache_clear()
    monkeypatch.setattr(health_module, "_is_local", lambda request: False)
    try:
        _, data = await _get({"Authorization": "Bearer "})
    finally:
        get_secrets.cache_clear()
    assert data == {"status": "ok"}


async def test_degraded_status_code_is_kept_for_untrusted_callers(
        test_config_path, health_token, monkeypatch):
    """Up/down monitoring must work without the token: the code still says 503."""
    monkeypatch.setenv("CRYPTOTRADER_CONFIG", test_config_path)
    with (
        patch("cryptotrader.health._check_database", return_value={"status": "error"}),
        patch("cryptotrader.health._check_trading", return_value={"status": "ok"}),
        patch("cryptotrader.health._check_kraken", new_callable=AsyncMock,
              return_value={"status": "ok"}),
    ):
        status, data = await _get()
    assert status == 503
    assert data == {"status": "degraded"}
