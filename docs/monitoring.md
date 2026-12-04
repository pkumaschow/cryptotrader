# Monitoring

The bot exposes an HTTP health endpoint, and a desktop-side watcher turns failures into
audio + desktop notifications. This document describes both.

## Health endpoint (`/health`)

`cryptotrader/health.py` runs a small aiohttp server inside the bot process, started from
`main.py` on `0.0.0.0:${HEALTH_PORT}` (default `8080`). It is reachable on the LAN, but
only trusted callers get the detailed body below (#4): requests from the Pi itself, or
requests carrying `Authorization: Bearer $HEALTH_TOKEN`, with `HEALTH_TOKEN` set in the
bot's `.env`. Anyone else gets the same HTTP status with `{"status": "ok"}` or
`{"status": "degraded"}` alone. With no token configured, only the Pi sees details.

```bash
curl http://localhost:8080/health                                          # on the Pi
curl -H "Authorization: Bearer $HEALTH_TOKEN" http://your-pi-host:8080/health  # elsewhere
```

Illustrative values, not taken from a live bot:

```json
{
  "status": "ok",
  "deployed_at": "2026-01-01T00:00:00Z",
  "commit": "abc1234",
  "uptime_seconds": 86400,
  "mode": "production",
  "checks": {
    "database": { "status": "ok" },
    "kraken_api": { "status": "ok", "kraken_status": "online" },
    "trading": {
      "status": "ok",
      "pairs": {
        "BTC/USD": { "newest_candle_age_h": 1.5, "open_quantity": 0.0,
                     "position_age_h": null, "last_trade_age_h": 72.0 }
      }
    }
  }
}
```

- **HTTP 200** when every check passes; **HTTP 503** when any check is `error` (`status: degraded`).
- `database` — opens the SQLite file read-only and runs `SELECT 1`.
- `kraken_api` — GETs `https://api.kraken.com/0/public/SystemStatus` and reports Kraken's
  self-declared status.
- `trading` — liveness from the DB (#16). The strategies write a candle on every hourly
  close, so a newest candle older than 3 h (`STALE_CANDLE_HOURS`) means the tick-to-strategy
  loop has stopped. That is the silent-hang case connectivity checks miss. The first 75 min
  after a restart are exempt while the first live candle closes. Open positions, their age and
  the last trade are reported but never fail the check: a long idle spell in a quiet market is
  normal. Pairs with no stored candles are not judged. The check also fails, with no grace
  period, while any pair is **halted** (#48): an order Kraken accepted is missing from the
  trade log and waits in `<db>.unrecorded.jsonl`. See "Halted pairs" below.
- Results are cached for 10s (`CACHE_TTL`) so frequent polling can't hammer Kraken or the DB.

> **Note / future work:** `/health` does **not** directly reflect WebSocket feed staleness
> (the `trading` check catches a feed that stays dead for hours, not a brief drop) — the
> bot's actual price path (`wss://ws.kraken.com/v2`). The bot tracks this internally
> (`KrakenWebSocket.feed_healthy`), but it is not surfaced in `/health`. Wiring
> `feed_healthy` into the endpoint would let the monitor catch WS drops (the original
> "failing once an hour" symptom), which a REST `SystemStatus` check cannot see.

### Halted pairs (#48)

When the trade-log write fails after Kraken accepted an order, the bot retries three times.
If the write still fails, it appends the trade to `<db>.unrecorded.jsonl` (beside the
database) and halts that pair. The same happens when `place_order` raises and a lookup by the
order's `userref` cannot tell whether the order exists. A halted pair refuses every order,
recorded as `pair_halted` (`HALTED` in the TUI), and logs `TRADING HALTED for <pair>` at
CRITICAL.

No manual step is needed in the normal case. Each refused order, and each restart (before
strategies restore), replays the journal into the trade log and asks Kraken about unknown
orders. Once the journal is empty the pair trades again. A pair stays halted only while the
database keeps failing, Kraken keeps failing to answer, or a journal line is unreadable (that
halts every pair). Then fix the cause, or settle the entry by hand against Kraken's trade
history and delete its line.

## Desktop monitor (`kraken-monitor.sh`)

`deploy/monitoring/kraken-monitor.sh` runs on the **desktop** (where the PAI voice server
lives) via a systemd `--user` timer, every 5 minutes. On a failure or recovery it POSTs to
the voice server (`PAI_VOICE_URL`, default `http://localhost:31337/notify`, Pulse), which speaks the message and raises a
`notify-send` desktop banner.

### Why it queries `/health` (and not Kraken directly)

The previous monitor SSH'd to the Pi and curled a Kraken REST endpoint from there. When the
SSH/Pi/LAN hop blipped, the response was empty — **indistinguishable from a Kraken outage** —
so it fired "Kraken API connection failed" alerts that had nothing to do with Kraken. Over 40
days it logged **688 "unreachable" events, every one with an empty response** (i.e. not a
single real Kraken error payload).

The current monitor fixes this:

| Fix | How |
|-----|-----|
| Probe what the bot uses | Queries the bot's own `/health` (DB + Kraken), not an unrelated endpoint. |
| Run the probe on the Pi | The Kraken check executes inside the bot on the Pi; the desktop only does an HTTP GET — no SSH hop to misfire. |
| Distinguish failure modes | Separate states/messages for Kraken vs database vs bot-down vs Pi-down. |
| Suppress transient blips | Retries 3× (~10s apart) before declaring failure; alerts only on a state change. |

### States and messages

| State | Detected when | Spoken message |
|-------|---------------|----------------|
| `ok` | HTTP 200 | (recovery message, see below) |
| `kraken` | HTTP 503, `kraken_api.status != ok` | "Kraken API connection failed. Check the bot." |
| `database` | HTTP 503, `database.status != ok` | "CryptoTrader database check is failing on the Pi." |
| `bot` | no HTTP response, but Pi:22 reachable | "CryptoTrader bot is not responding on the Pi." |
| `pi` | no HTTP response, Pi:22 unreachable | "Cannot reach the Pi to check CryptoTrader." |

`pi`-vs-`bot` is distinguished with a dependency-free TCP connect to the Pi's SSH port via
bash `/dev/tcp` (no SSH session, so no key/agent failure modes). Recovery messages are chosen
from the prior failure state (e.g. recovering from `kraken` → "Kraken API connection
restored.").

### Configuration

Environment variables (with defaults) read by the script:

| Variable | Default | Meaning |
|----------|---------|---------|
| `CRYPTOTRADER_HOST` | `your-pi-host` | Pi hostname |
| `CRYPTOTRADER_HEALTH_PORT` | `8080` | bot health port |
| `CRYPTOTRADER_SSH_PORT` | `22` | port used for the Pi-up TCP check |
| `CRYPTOTRADER_RETRIES` | `3` | failed attempts before declaring a failure |
| `CRYPTOTRADER_RETRY_DELAY` | `10` | seconds between attempts |
| `CRYPTOTRADER_HTTP_TIMEOUT` | `6` | per-request timeout for `/health` |
| `CRYPTOTRADER_HEALTH_TOKEN` | *(empty)* | the bot's `HEALTH_TOKEN`; without it a 503 is reported as `degraded`, not as which check failed |

The unit reads these from `~/.env` (`EnvironmentFile=-%h/.env`); a `--user` unit
inherits nothing from your shell.

State and history live under `~/.local/share/ip-watcher/`:
`kraken-status.txt` (last state) and `kraken-monitor.log` (timestamped transitions).

### Install (desktop)

```bash
install -m 0755 deploy/monitoring/kraken-monitor.sh ~/.local/bin/kraken-monitor.sh
install -m 0644 deploy/monitoring/kraken-monitor.service ~/.config/systemd/user/kraken-monitor.service
install -m 0644 deploy/monitoring/kraken-monitor.timer   ~/.config/systemd/user/kraken-monitor.timer
systemctl --user daemon-reload
systemctl --user enable --now kraken-monitor.timer
```

Check it:

```bash
systemctl --user list-timers kraken-monitor.timer
systemctl --user start kraken-monitor.service   # run once now
tail ~/.local/share/ip-watcher/kraken-monitor.log
```

## Weekly strategy evaluation (`cryptotrader-weekly-eval.sh`)

Every Monday at 09:23 (catching up on next boot if missed) a systemd `--user` timer
snapshots production, requires `scripts/backtest.py --validate` to PASS, then runs
`scripts/backtest_alt.py --evaluate`. That measures every candidate strategy against the
live baseline and the daily-EMA20 gate over the full history and the last 90 days.

**Stage-1 bar.** A candidate earns a staging trial only if, in both windows, its NET after
fees beats both comparators on at least 5 round trips, and most of its own family beats the
baseline too. One lucky parameter setting in a family that otherwise loses is fitting.

The table is posted every week to the tracking issue (`CRYPTOTRADER_EVAL_ISSUE`). A voice
alert fires only when a candidate passes, or when the evaluation could not run or the
harness stopped reproducing production. Latest report:
`~/.local/share/cryptotrader/weekly-eval-latest.txt`.

It shares `~/.config/cryptotrader/daily-check.env` with the daily check
(`CRYPTOTRADER_SSH_HOST`, `CRYPTOTRADER_VOICE_ID`, plus `CRYPTOTRADER_EVAL_ISSUE`).

```bash
install -m 0755 deploy/monitoring/cryptotrader-weekly-eval.sh ~/.local/bin/
install -m 0644 deploy/monitoring/cryptotrader-weekly-eval.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now cryptotrader-weekly-eval.timer
systemctl --user start cryptotrader-weekly-eval.service   # run once now
```

The scheduled scripts pin `uv run --python 3.11`: an unpinned `uv run` picks the system
Python, and Fedora's 3.15 without `libxcrypt-compat` cannot start (rc=127, which silently
broke the daily check from 2026-11-29 to 2026-12-03).
