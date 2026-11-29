"""
Lightweight HTTP health-check server.

GET /health — JSON with deploy time and commit, uptime, DB and Kraken status, and
trading liveness (fresh candles per pair, open positions, last trade).
Returns 200 if all checks pass, 503 if any check fails.

The server listens on every interface so a monitor elsewhere on the LAN can
poll it, but only trusted callers get the detailed body (#4): localhost, or a
request carrying `Authorization: Bearer <HEALTH_TOKEN>`. Anyone else gets the
same status code with `{"status": ...}` alone, enough to tell up from down
without learning the mode, the deployed commit or the open positions.
"""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import logging
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

import aiohttp
from aiohttp import web

from cryptotrader.models import Side

logger = logging.getLogger(__name__)

_start_time = time.monotonic()

CACHE_TTL = 10.0

#: A completed hourly candle is written within minutes of each hour, so its open
#: time is normally 1-2 h old. Past this, the strategies have stopped evaluating.
STALE_CANDLE_HOURS = 3.0
#: After a restart the newest stored candle predates the outage; give the first
#: live candle time to close before calling that stale.
STARTUP_GRACE_SECONDS = 75 * 60

_cached_result: dict | None = None
_cached_at: float = 0.0


# Written by deploy/deploy.sh at deploy time. A source file mtime cannot stand
# in for it: rsync preserves mtimes and skips unchanged files (#40).
_BUILD_INFO = Path(__file__).resolve().parent.parent / "BUILD_INFO"


def _build_info(path: Path = _BUILD_INFO) -> dict[str, str]:
    """Deploy time and commit from BUILD_INFO, or "unknown" for each when absent."""
    info = {"deployed_at": "unknown", "commit": "unknown"}
    try:
        for line in path.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() in info and value.strip():
                info[key.strip()] = value.strip()
    except OSError:
        pass
    return info


_BUILD: dict[str, str] = _build_info()


def _check_database(db_path: str) -> dict:
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3)
        conn.execute("SELECT 1")
        conn.close()
        return {"status": "ok"}
    except Exception as exc:  # noqa: BLE001 — any failure is a failed check, reported
        return {"status": "error", "detail": str(exc)}


def _check_trading(db_path: str, pairs: list[str], mode: str, uptime_s: float,
                   now: datetime | None = None) -> dict:
    """Trading liveness from the database: are the strategies still evaluating? (#16).

    Connectivity alone reported `ok` through a silent hang with no trader. Fresh
    candles prove the tick-to-strategy loop is running, since strategies write
    them on each close. Open positions and the last trade are reported, not
    judged: a long idle spell in a quiet market is normal.
    """
    from cryptotrader import order_journal
    from cryptotrader.db import database
    from cryptotrader.statistics import open_position_quantity

    now = now or datetime.now(UTC)
    try:
        stale: list[str] = []
        per_pair: dict[str, dict] = {}
        for pair in pairs:
            newest = database.latest_candle_time(db_path, pair, 60, read_only=True)
            trades = database.query_trades(db_path, pair=pair, mode=mode, read_only=True)
            held = open_position_quantity(pair, mode, db_path=db_path)
            entry = next((t for t in reversed(trades) if t.side == Side.BUY), None)
            info: dict = {
                "newest_candle_age_h": None,
                "open_quantity": held,
                "position_age_h": None,
                "last_trade_age_h": None,
            }
            if newest is not None:
                age_h = (now - newest).total_seconds() / 3600
                info["newest_candle_age_h"] = round(age_h, 2)
                if age_h > STALE_CANDLE_HOURS:
                    stale.append(pair)
            if held > 0 and entry is not None:
                info["position_age_h"] = round((now - entry.timestamp).total_seconds() / 3600, 1)
            if trades:
                info["last_trade_age_h"] = round(
                    (now - trades[-1].timestamp).total_seconds() / 3600, 1)
            per_pair[pair] = info
        halted = order_journal.halted_pairs(db_path)
    except Exception as exc:  # noqa: BLE001 — any failure is a failed check, reported
        return {"status": "error", "detail": str(exc)}
    if halted:
        # An order the trade log is missing (#48): no grace period applies.
        return {"status": "error",
                "detail": f"trading halted, order missing from the trade log: "
                          f"{', '.join(sorted(halted))}",
                "pairs": per_pair}
    if stale and uptime_s >= STARTUP_GRACE_SECONDS:
        return {"status": "error",
                "detail": f"no candle for >{STALE_CANDLE_HOURS:g}h: {', '.join(stale)}",
                "pairs": per_pair}
    return {"status": "ok", "pairs": per_pair}


async def _check_kraken() -> dict:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                "https://api.kraken.com/0/public/SystemStatus",
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
                kraken_status = data.get("result", {}).get("status", "unknown")
                return {"status": "ok", "kraken_status": kraken_status}
    except Exception as exc:  # noqa: BLE001 — any failure is a failed check, reported
        return {"status": "error", "detail": str(exc)}


def _is_local(request: web.Request) -> bool:
    """Whether the request came from this host (the TUI, an SSH session)."""
    try:
        return ipaddress.ip_address(request.remote or "").is_loopback
    except ValueError:
        return False


def _is_trusted(request: web.Request) -> bool:
    """Localhost, or a caller presenting the configured bearer token."""
    if _is_local(request):
        return True
    from cryptotrader.config import get_secrets
    token = get_secrets().health_token.get_secret_value()
    if not token:
        return False
    supplied = request.headers.get("Authorization", "")
    return hmac.compare_digest(supplied.encode(), f"Bearer {token}".encode())


async def _handle_health(request: web.Request) -> web.Response:
    global _cached_result, _cached_at
    from cryptotrader.config import get_settings
    settings = get_settings()

    if _cached_result is None or time.monotonic() - _cached_at >= CACHE_TTL:
        uptime_s = time.monotonic() - _start_time
        db_result, kraken_result, trading_result = await asyncio.gather(
            asyncio.to_thread(_check_database, settings.database.path),
            _check_kraken(),
            asyncio.to_thread(_check_trading, settings.database.path,
                              list(settings.currencies), settings.mode.active, uptime_s),
        )
        _cached_result = {"database": db_result, "kraken_api": kraken_result,
                          "trading": trading_result}
        _cached_at = time.monotonic()

    all_ok = all(check["status"] == "ok" for check in _cached_result.values())
    body: dict = {"status": "ok" if all_ok else "degraded"}
    if _is_trusted(request):
        body.update({
            "deployed_at": _BUILD["deployed_at"],
            "commit": _BUILD["commit"],
            "uptime_seconds": int(time.monotonic() - _start_time),
            "mode": settings.mode.active,
            "checks": _cached_result,
        })
    return web.Response(
        text=json.dumps(body, indent=2),
        content_type="application/json",
        status=200 if all_ok else 503,
    )


async def run(port: int = 8080) -> None:
    """Serve the health endpoint until cancelled.

    Reports database and exchange connectivity only. It deliberately does not
    claim the bot is trading sensibly — a stuck bot and a healthy idle one
    look identical from here. That is what the daily check is for.
    """
    app = web.Application()
    app.router.add_get("/health", _handle_health)
    # No access log: the 30s poll wrote ~2,880 journald lines a day (#21).
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)  # noqa: S104
    await site.start()
    logger.info("Health check server listening on :%d/health", port)
    try:
        await asyncio.get_event_loop().create_future()
    finally:
        await runner.cleanup()
