# Operations

Running the bot is the easy part. Knowing when it has gone wrong is the job.

## The daily check

`scripts/daily_check.py` is a set of assertions, not a report. That distinction
is deliberate: a summary you have to read every morning is how six weeks of
bag-holding went unnoticed here. Checks stay silent until something fails.

```bash
CRYPTOTRADER_SSH_HOST=user@your-host ./scripts/daily_check.py
```

Exit code `0` means all clear, `1` means a check failed, `2` means it could not
run — and that last one alerts too, because a checker that dies quietly is
worse than none.

For a strategy report rather than assertions, keep the snapshot the check takes
and point the reporting scripts at it. They use the same P&L matcher as the bot:

```bash
CRYPTOTRADER_SSH_HOST=user@your-host ./scripts/daily_check.py --keep-snapshot snap.db
uv run python scripts/report.py --db snap.db --mode production --period monthly --back 3
uv run python scripts/stats.py  --db snap.db --mode production
```

This replaces `scripts/analysis-report.sh` (#32). That script stopped working
when the database became owner-only, and it computed P&L independently: gross of
fees, with test and production trades mixed together.

| Check | Fails when |
|---|---|
| `ledger_non_negative` | The bot has disposed of more than it holds. |
| `no_unbacked_sells` | A sell was recorded with no matching buy. |
| `no_declined_orders` | An order was refused in the window (see below). |
| `no_stale_position` | A position has been open longer than 21 days. |
| `stop_loss_honoured` | An open position is past its stop and still open. |
| `feed_fresh` | No candle has arrived for over 3 hours. |
| `service_healthy` | The unit is down, or `/health` is not answering. |
| `ledger_matches_exchange` | Holdings have drifted from the exchange beyond what the baseline explains. |

`deploy/monitoring/` has a systemd `--user` timer that runs it daily and alerts
only on failure.

## Why a declined order matters

An order can be refused for insufficient balance, a cap breach, or the daily
loss limit. That is not a non-event, and it is worth understanding why.

A strategy flips its own position state at the moment it emits a signal. If the
executor then declines the order, the strategy is left believing it holds a
position it never opened — and the next exit signal tries to sell coin nobody
bought. That defect is fixed (the trader now rolls the strategy back), but the
underlying condition remains a warning sign: **a bot that cannot fund its buys
is a bot whose accounting is under strain.** Fund it, or lower `budget_usd`.

Refusals are recorded in the `rejected_orders` table and shown in the TUI trade
log struck through, tagged with the reason.

## Reconciling against the exchange

Trade-log holdings and exchange balances are **not** supposed to be equal. Your
account probably predates the bot and may carry manual trades. What matters is
that the gap between them stays constant: everything the bot does moves both
sides equally, so the difference only shifts when the accounting is wrong.

So record a baseline once, then alert on drift from it:

```bash
./scripts/write_baseline.py --dry-run     # inspect first
./scripts/write_baseline.py               # then record
```

The script **refuses to run for any asset you have not explained** in
`config/reconciliation-attribution.json`. That is not bureaucracy: an
unexplained figure, once frozen into a baseline, becomes permanent and
invisible. Work out what each number is before recording it.

One limit worth knowing. An over-sell that the exchange *executes* moves both
sides equally and is invisible to this check — `ledger_non_negative` is what
catches that. The two are complementary.

## Trading by hand

A trade placed in Kraken's web UI is invisible to the bot. It moves the
exchange balance but not the trade log, so the reconciliation gap shifts and
has to be explained. Place discretionary trades through the bot instead, so
they're recorded like any other (#38):

```bash
CRYPTOTRADER_SSH_HOST=user@your-host ./scripts/trade.py buy  SOL/USD --usd 50
CRYPTOTRADER_SSH_HOST=user@your-host ./scripts/trade.py sell SOL/USD --qty 0.5 --dry-run
```

It quotes the trade and applies the bot's rails (`max_order_usd`, the daily
loss limit, the balance check), then asks you to type `yes`. Only then does it
stop the service, place one market order under the bot's instance lock, record
it and start the service again. Credentials stay on the Pi. The restart is
deliberate: strategies rebuild their positions from the log, so they see the
trade at once.

How the trade is recorded:

- A **buy** is recorded as `strategy='manual'`. It counts toward holdings but
  never becomes a strategy's position, so no strategy will ever sell it.
- A **sell** takes manual holdings first. If it needs more, it takes a
  strategy's coin, with a warning, and records that part as the strategy's
  sell. The strategy's lot closes, and it goes flat, or its next exit sells
  only what is left.
- Selling more than the trade log holds is refused. That coin is outside the
  bot's books. Selling it would trip `ledger_non_negative`.
- If the price moves more than 1% between your `yes` and placement, the order
  is not sent.

Market orders only. Manual trades do not use the bot's post-only maker path.

## Reading the trade log

WAL mode, so you can attach while the bot runs:

```sql
SELECT timestamp, side, pair, price, quantity, pnl, strategy
FROM trades WHERE mode='production' ORDER BY timestamp DESC LIMIT 20;

SELECT timestamp, pair, side, reason, detail
FROM rejected_orders ORDER BY timestamp DESC LIMIT 20;
```

`pnl` is recorded on the closing leg and is **net of fees** on both legs. A
sell closes its strategy's open buys oldest first (FIFO lots per pair and
strategy), and only the quantity those lots hold: a pre-2026-08-26 sell sized
from the static lot earns P&L on what was held, not on the excess (#29). `fee`
holds the USD fee for each leg: the exchange-reported fee on a maker fill,
otherwise `taker_fee_pct`/`maker_fee_pct` times notional. Rows written before
fees were tracked have a `NULL` fee and are charged the 0.80% taker rate.

The stored column is derived, not authoritative: the bot recomputes it from
the trade log on every start and logs a WARNING listing any row it changed.
`scripts/backfill_pnl.py --db <snapshot>` shows the same diff for a database
the bot never starts on. A `NULL` pnl on a sell means there was no matching
buy, which is the honest answer rather than a fabricated zero.

## Health endpoint

```bash
curl http://localhost:8080/health                                       # on the host
curl -H "Authorization: Bearer $HEALTH_TOKEN" http://your-host:8080/health  # elsewhere
```

Off the host, callers without `HEALTH_TOKEN` (set in the bot's `.env`) get the
status code and `{"status": ...}` only: enough to tell up from down, nothing
about mode, commit or positions.

Reports database and Kraken connectivity. It does **not** report whether the
bot is still trading sensibly — a bot that is connected and doing nothing wrong
looks identical to one that is connected and stuck. That is what the daily
check is for.

## Comparing strategies

`scripts/backtest.py` replays stored candles through strategy variants.

```bash
./scripts/backtest.py --validate     # do this first
./scripts/backtest.py
```

`--validate` asserts the baseline reproduces trades the bot actually made. If
it fails, the harness has drifted from the live strategy and every number it
prints is void. Run it before trusting any result.

Be sceptical of your own backtests. Every structural change measured here lost
to the unchanged baseline, and the only variant that beat it was a change to
the *fee*, not the logic.
