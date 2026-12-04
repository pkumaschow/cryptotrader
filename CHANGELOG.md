# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Weekly evaluation of candidate strategies** (#55, #56, #61). Additional
  strategies are being evaluated **only by a weekly backtest job**: none runs
  in production or in staging. `scripts/backtest_alt.py` replays a daily
  Donchian breakout and a BTC/ETH/SOL momentum rotation on the same snapshot,
  fees and result shape as `backtest.py`, beside the live baseline and the #52
  daily-EMA20 gate. Every Monday `deploy/monitoring/cryptotrader-weekly-eval.sh`
  snapshots production, requires `backtest.py --validate` to pass, runs
  `backtest_alt.py --evaluate` over the full history and the last 90 days, and
  posts the table to #61. A candidate earns a staging trial only if, in both
  windows, it beats both comparators after fees on at least 5 round trips with
  most of its own family agreeing. The voice alert fires only on a pass or a
  broken run. First verdict: none (Donchian loses in the downtrend; rotation
  flips sign between windows). Setup in `docs/monitoring.md`.

- **Open Positions panel in the TUI** (#44). One row per held pair and
  strategy: quantity, average entry, time held, bid, unrealised P&L net of the
  entry fees and a taker exit fee, and the stop-loss price with the bid's
  distance to it. Re-marked on every tick in full and monitor mode. Toggle with
  `o`, hide at start with `--hide-positions`. `statistics.open_lots()` exposes
  the FIFO lots the realized P&L already uses, so the two always agree.

- **Discretionary trades through the bot** (#38). `scripts/trade.py buy|sell PAIR
  --usd|--qty` quotes the trade over SSH, applies the bot's rails (`max_order_usd`,
  the daily loss limit, the balance check) and asks for `yes`. Then it stops the
  service, places one market order under the instance lock, records it and restarts
  the bot. Buys are recorded as `strategy='manual'` and never become a strategy's
  position. Sells take manual holdings first, then a strategy's coin with a loud
  warning, recorded as that strategy's sell so its lot closes. Selling more than the
  trade log holds is refused.
- **TUI: 30-day price chart** (#43). Press `g` for hourly closes of every pair over the last
  30 days, from Kraken's public OHLC endpoint and cached for an hour, with trade-log buys
  (▲) and sells (▼) drawn on top. `a` switches between % change and per-pair absolute
  panels. If Kraken is unreachable, the chart uses stored candles and says so on screen.
  It works in monitor mode. The chart is drawn in braille with Rich, so there is no new
  dependency.

### Changed

- **README badges.** Build status for CI, Publish Docker, Docs and SLSA Provenance; the SLSA
  Level 3 badge; Docker pulls and image size; project version and minimum Python from
  `pyproject.toml`; license; Ruff, uv, Trivy and Docker Scout.
- **GitHub mirror sync is a script.** `scripts/sync-github.sh` builds the squashed sync commit,
  refuses when GitHub holds changes GitLab lacks, when a private path is tracked, or when Trivy
  finds a secret in the delta, and confirms GitHub's tree after `--push`. Runbook in
  `docs/github-mirror.md`.
- **Production entries are market orders again; maker entries are staging-only** (#31).
  Production's first 10 maker entries filled 3. Four were cancelled on arrival: the limit
  sits at the last trade price, so post-only refuses an order that would cross the book.
  Missed signals then re-entered later at worse prices (ETH +2.4%, against a 0.40% fee
  saving). Staging keeps trialling maker entries; production returns to them once #49
  prices the limit at the bid.

### Fixed

- **The daily loss limit ignored losses on positions opened before UTC midnight**
  (#62). `statistics.compute(since=...)` filtered trades by time, so a sell in
  the window lost the buy it closes. `daily_pnl()` counted no loss for a
  position bought yesterday and stopped out today, which is nearly every
  bollinger loss, so `max_daily_loss_usd` never tripped on them. Sells in the
  window are now matched against full history; `scripts/report.py` windows are
  corrected the same way. Surfaced by a CI run at 00:29 UTC, the one hour in
  which the existing test's 1-hour-old buy fell on the previous day; the new
  regression test does not depend on the clock.

- **The daily check was dead for five days, and every alert was silent.** An
  unpinned `uv run` picked Fedora's Python 3.15, which cannot start without
  `libxcrypt-compat`, so each run from 2026-11-29 to 2026-12-03 exited 127
  before checking anything. The monitoring scripts now pin `--python 3.11`, and
  pre-commit runs ruff and pytest through `uv run` for the same reason. Alerts
  from the daily check and `kraken-monitor.sh` went to the retired voice server
  on port 8888; they default to Pulse on 31337 (`PAI_VOICE_URL` overrides). The
  repo's daily-check wrapper and unit also catch up with the installed copies
  (wait for the trading host before running; 600 s timeout).

- **TUI Past 7 Days counted paper and live trades together** (#54). It queried
  the trade log without a mode, so on a database that had seen test-mode runs it
  overstated live activity. It now counts only the active mode, like Open
  Positions; the counting moved into `weekly_counts()` with tests.

- **The backtest replays what the live strategy could see** (#52).
  `scripts/backtest.py --validate` had stopped matching production. The 4h
  trend filter read candles by start time, so a decision could see a candle
  still in progress (a look-ahead); it now waits for completion and uses the
  60-candle EMA window `restore()` loads. The replay switches from the flat to
  the percentage exit gate on the day production did, replays refused entries
  from `rejected_orders`, and allows for maker fill delay. `--since` no longer
  crashes on a date without a timezone. New variants: fixed 5%/7% stops, an
  ATR stop, and daily-trend entry gates. Restart-dependent trend readings in the
  live bot are #53.

- **The bot's logs survive a reboot again** (#34). Raspberry Pi OS ships
  `Storage=volatile` for journald to spare SD cards, so since 2026-04-21 the journal
  lived in RAM and every reboot erased it; that was the four-month hole. The playbook
  now installs `/etc/systemd/journald.conf.d/50-persistent.conf` (`Storage=persistent`,
  `SystemMaxUse=2G`, `MaxRetentionSec=1year`), then restarts journald and flushes the
  current boot's logs to disk. Apply it alone with `ansible-playbook --tags journald`.
- **Maker entries rest at the best bid, and paper honours post-only** (#49). The limit
  used to sit at the last trade, which can be at or above the ask, so Kraken cancelled
  the post-only order on arrival (4 of production's first 7 misses). It now rests at
  the bid from the tick the signal fired on. Paper records a no-fill (`post-only would
  cross`) for a limit at or above the ask instead of counting it as resting, so the
  staging fill rate stops overstating production's. A no-fill Kraken cancelled now
  records Kraken's `reason` with it.
- **An order Kraken accepted can no longer vanish from the trade log** (#48). Before this,
  a failed trade-log write after a market order rolled the strategy back and crashed. On
  restart the strategy was flat while the account was long. A failed maker-fill write was
  logged and swallowed, which left the strategy long and the log flat, so the exit was
  refused. Both writes now retry, and then go to a journal (`<db>.unrecorded.jsonl`) with the
  pair halted. The journal replays itself into the trade log on the next order attempt or
  restart. Market orders carry a `userref`, so when `place_order` raises, the bot asks Kraken
  whether the order exists before treating it as refused. `/health` fails while any pair is
  halted.
- **Stored and reported P&L now count only what was actually held** (#29). A sell closes
  its strategy's open buys FIFO, lot by lot, and only up to the quantity they hold. Two
  pre-2026-08-26 sells were sized from the static lot and carried inflated P&L, and the
  matcher now closes those correctly, earning P&L only on the quantity held. The same
  matcher drives `statistics.compute()`, the executor and the stored column. The bot
  recomputes stored `pnl` from the trade log on every start, which also converts the old
  gross rows to net, so reported lifetime P&L is lower than before: fees now count.

### Removed

- **`scripts/analysis-report.sh`** (#32). It could not read the database once the
  database became owner-only. Its P&L was its own FIFO, gross of fees, with test and
  production trades mixed. Use `daily_check.py --keep-snapshot snap.db`, then
  `report.py --db snap.db` or `stats.py --db snap.db`; both now accept `--db`. See
  `docs/manual/operations.md`.

### Security

- **`/health` details only for trusted callers** (#4). The endpoint still listens on
  the LAN, but off the host it returns the status code and `{"status": ...}` alone,
  unless the request carries `Authorization: Bearer $HEALTH_TOKEN`. Requests from the
  host itself (the TUI, the daily check) still get the full body. The desktop monitor
  sends `CRYPTOTRADER_HEALTH_TOKEN` and reads it from `~/.env`. Without the token, it
  reports a 503 as `degraded` rather than guessing which check failed.

## [1.3.0] - 2026-11-27

P&L and the daily loss limit are now net of fees, the exit gate charges maker
entries their real fee, deploys can no longer leave the bot on a wiped
virtualenv, and `/health` reports whether the strategies are still evaluating.
Two changes alter live trading: SOL/USD buys are sized by `budget_usd`, and
small mid-band exits that clear real fees now sell.

### Fixed

- **Broad `except Exception` handlers no longer fail silently** (#46). The
  monitor-mode poller swallowed every error without a trace. It now logs one
  warning per outage, with the traceback, plus a recovery line. The TUI trade
  log logs a failed history load, and the health panel catches only network
  and JSON errors. Ruff's `BLE` rule is on, so every remaining broad handler
  carries a `noqa` with its reason. The audit's larger finding, order
  recording after Kraken accepts an order, is #48.

- **The bollinger exit gate charged maker entries the taker fee** (#42). With
  maker entries live, a round trip costs ~1.2% (0.40% in, 0.80% out), but the
  gate demanded ~1.6% and held exits that would have been profitable. It now
  charges the entry what the trade log recorded it paying, and `fee_pct` for
  the market-order exit. Entries with no recorded fee still use `fee_pct`.

- **A failed deploy could leave the bot running on a wiped virtualenv** (#39).
  `deploy.sh` ran `python3 -m venv --clear venv` and `pip install` while the
  service was still up, so a PyPI failure aborted the deploy with the old process
  on a half-built venv. Each deploy now builds `venvs/<commit>-<timestamp>`,
  swaps the `venv` symlink only after the service stops, confirms the service
  is up, and keeps the previous venv for rollback. `deploy-local.sh` uses the
  same layout, and it and the Ansible sync now exclude `venvs/` so `--delete`
  cannot remove the live venv.

- **`--tui` and `--monitor-only` crashed on start with an ImportError.** The
  health panel imported `_deployed_at`, which the #40 fix replaced, and no test
  imported the TUI. The panel now shows the deploy time and commit from
  `BUILD_INFO`, and a new test imports every module so a broken import fails CI.

- **Realized P&L is now net of fees, so the daily loss limit sees real losses**
  (#41). It was gross, while each round trip costs ~1.2% (maker entry) to 1.6%
  (taker both legs) of notional, so `max_daily_loss_usd` tripped late and a
  flat round trip counted as break-even. Each trade now stores its USD `fee`
  (exchange-reported on maker fills, otherwise `[execution] taker_fee_pct` /
  `maker_fee_pct` times notional), and `pnl`, `compute()` and `daily_pnl()`
  subtract both legs. Legacy rows with no fee are charged the 0.80% taker rate.
  Their stored `pnl` stays gross until re-backfilled (#29).

- **`/health` `deployed_at` now changes on every deploy** (#40). It read the
  mtime of `__init__.py`, which rsync preserves. `deploy.sh` now writes a
  `BUILD_INFO` marker with the deploy time and commit, and `/health` reports
  both (`"unknown"` when the marker is absent).
- **`/health` polls no longer flood journald** (#21). The aiohttp access log is
  off for the health server, removing ~2,880 lines a day.
- **CI keys no longer sit in `/tmp` during a race window** (#9, #10). The deploy
  key is piped straight into `ssh-agent`; the cosign key is written to a
  `mktemp` file created 0600 and removed by a trap.

- **A crash in any task left the bot hung and silent.** When the trader, maker
  or health task raised, `asyncio.run` cancelled the WebSocket feed, which
  treated that cancel as a dropped connection and reconnected forever. The
  process stayed `active` with no trader, no candles, no `/health` and no
  traceback, so systemd never restarted it. The
  feed now lets a cancel aimed at itself propagate, so the error is logged, the
  process exits and `Restart=always` brings it back. The watchdog's reconnect
  path is unchanged.

### Changed

- **SOL/USD buys are sized by `budget_usd = 50.00`** like BTC and ETH (#22),
  replacing the fixed 0.5 SOL lot.

### Added

- **`/health` reports trading liveness** (#16). A new `trading` check reads the
  DB: a pair with no hourly candle for 3 h degrades `/health` to 503, which
  catches a stalled trader loop that connectivity checks reported as `ok`. Open
  positions, their age and the last trade are reported per pair. A 75-minute
  grace after restart avoids false alarms.
- **Suppressed bollinger breakouts are logged with the reason** (#17): bands not
  widening, band width under `min_band_width_pct`, or the trend filter. A quiet
  market can now be told apart from a bug in the logs.

- **`stop_on_tick` bollinger option** (default off). Checks the stop-loss on
  every tick instead of only at the hourly close, so a fast drop exits near the
  stop price rather than overshooting by the rest of the candle. Enabled for BTC/ETH in staging only; the
  shipped production config is tested to keep it off.

## [1.2.0] - 2026-08-28

Two of the fixes below correct bugs that could lose real money in production.
If you run this bot with `budget_usd` set, **upgrade before trading again**.

### Fixed

- **Production sells disposed of more than was bought.** `budget_usd` sized buys
  (`quantity = budget_usd / price`) while sells used the static `quantity` from
  config. With `budget_usd = 50` against a `quantity` of `0.001` BTC, each buy
  acquired ~0.00062 BTC and each sell disposed of 0.001 — 61% more than was ever
  held, drawn from the account's own balance. Sells are now sized from the open
  position in the trade log, and a sell with no open position is refused rather
  than placed.
- **A refused order left the strategy believing it held a position.** A strategy
  flips its own state when it emits a signal, but the executor can decline the
  order afterwards — insufficient balance, a hard cap, the daily loss limit — and
  that return value was discarded. The strategy was left long against an entry
  price that was never paid, and the next exit signal sold coin nobody had
  bought. Emitting a signal now arms a rollback which the trader resolves against
  what actually happened. The same applies when the price feed is unhealthy and
  the order is skipped, and when a hard-cap breach raises.
- **The exit gate measured profit against the wrong quantity** and, on any
  position not sized ~$75, against the wrong fee. Fees are a percentage of
  notional, not a flat amount.
- **Realized P&L is recorded on the closing leg** of each round trip, FIFO
  matched. Previously `pnl` was always NULL. A sell with no matching buy still
  stores NULL, which is the honest answer rather than a fabricated zero.

### Added

- **Stop-loss.** Per-currency `stop_loss_pct` exits a losing position regardless
  of the small-profit sell gate, which otherwise blocks every loss-making exit
  and holds a bag indefinitely. Disabled by default; set it deliberately.
- **Refused orders are recorded and displayed.** Insufficient balance, cap
  breaches, daily-loss halts and refused sells are written to a `rejected_orders`
  table and shown in the TUI trade log, instead of existing only as a log line.
  A declined order is not a non-event: it is what precedes a phantom position.
- **Daily invariant check** (`scripts/daily_check.py`) with a systemd timer.
  Assertions rather than a report — over-selling, unbacked sells, declined
  orders, stale positions, a position past its stop, feed freshness, service
  health. Deliberately not a daily summary: a report you must read every morning
  is how six weeks of bag-holding went unnoticed.
- **Backtest harness** (`scripts/backtest.py`) for comparing strategy variants,
  gated behind `--validate`, which asserts the baseline reproduces real recorded
  trades before any variant is trusted.
- **Reconciliation against exchange balances.** Compares trade-log holdings to
  what the exchange actually holds. Alerts on drift from a recorded baseline
  rather than on raw inequality, since an account that predates the bot or
  carries manual trades is expected to differ.
- **Post-only maker entries**, opt-in and off by default. Kraken charges 0.80%
  taker and 0.40% maker at low volume, so a resting limit halves the fee on any
  leg that fills. Entries only — an unfilled buy costs an opportunity, while an
  unfilled sell means holding a position the strategy decided to close. Refuses
  to run in production until fill confirmation reconciles against the exchange.

### Changed

- Fees are modelled as a percentage of notional throughout. A flat per-trade
  figure is only correct at one position size, and made larger positions look
  cheaper per trade than they are — position size does not move a percentage
  hurdle.
- `open_position_quantity` floors at zero on each sell, so a historical
  over-sell cannot carry a negative balance forward and swallow the next buy.

### Security

- The test suite can no longer reach the live exchange. The shipped
  `settings.toml` runs in production mode, so any test reaching `get_settings()`
  without pinning the mode took the production path and attempted a real balance
  check. Outbound calls are now refused by default.
- Trivy filesystem and image scans gate the pipeline; `pip` is stripped from the
  runtime image.

## [1.1.0] - 2026-05-26

### Added
- Bollinger higher-timeframe trend filter: when `trend_filter_enabled` is set, a breakout BUY
  only fires while the trend EMA (`trend_timeframe_minutes`, default 4h; `trend_ema_period`,
  default 50) is rising. Enabled for large-caps, which also raise `min_band_width_pct` to 4.0.
- Circuit breaker that halts trading when the price feed goes stale.
- Configurable daily loss limit, plus mandatory per-trade and per-day hard caps on order size.
- Per-buy USD budget configuration for production trading.
- SOL/USD added to production; XDG/USD, XLM/USD, and BABY/USD added to staging.
- Separate staging and production configs with dual deployment on distinct ports.
- Rate limiting and response caching on the health endpoint.
- Per-panel TUI toggle flags and keyboard shortcuts.
- Strategy-effectiveness analysis script and snapshot reports.
- Trivy dependency and container-image scanning in CI.
- Dedicated `cryptotrader` service account for the systemd service.

### Changed
- Bollinger strategy tuned to reduce false breakouts, and only takes trades whose expected move
  exceeds the Kraken per-trade fee.
- Threshold strategy now persists position state across restarts.
- Kraken API nonce uses a monotonic counter instead of the wall clock.
- Price queue drops the oldest tick when full (previously dropped the newest).
- Base container image upgraded to `python:3.14-slim`.
- CI lint and test dependencies pinned via `uv`.

### Fixed
- Graceful handling of Kraken server resets and network connection failures.
- Production monitoring filters out non-production log noise.

### Security
- Pinned Kraken SSL certificate and Python dependencies.
- systemd service hardening; the service runs under a dedicated low-privilege account.
- Restricted `.env` file permissions.
- Bumped aiohttp to patch CVEs; added Trivy scanning to the pipeline.

## [1.0.0] - 2026-04-06

### Added
- Initial release: asyncio trading bot consuming the Kraken WebSocket price feed.
- Multi-strategy engine with per-trade strategy tagging: `threshold`, `ema`, `bollinger`,
  and `trend_pullback`.
- OHLC candle aggregation with persistence to SQLite (WAL mode).
- Live Textual TUI: live prices, weekly summary, account balance, service health, trade log,
  and per-strategy test statistics.
- Monitor mode: a read-only TUI that runs alongside an active service.
- Production order execution via the Kraken REST API, account-balance display, and manual
  deposit logging.
- Instance lock that prevents duplicate trades from concurrent instances.
- Ansible + systemd deployment, a manual deploy script, and multi-arch (amd64/arm64)
  Docker/Podman images.
- Pre-commit hooks running ruff and pytest.

### Security
- SLSA build provenance attestations signed with cosign.
