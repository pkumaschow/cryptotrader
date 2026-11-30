# The TUI

The TUI is a live terminal dashboard for the bot: prices, what it holds, what it
has traded, and whether it is healthy. It can run the bot itself, or watch a bot
that is already running as a service without ever being able to trade.

[![The production dashboard](img/tui-production.svg)](img/tui-production.svg)

> Every screenshot on this page is the real TUI, rendered from the current code
> by `scripts/tui_screenshots.py`. The prices and trades in them are synthetic.

## Starting it

```bash
python -m cryptotrader.main --tui                 # run the bot with the dashboard
python -m cryptotrader.main --monitor-only --tui  # watch a running bot, read-only
```

What `--tui` does depends on whether a bot already holds the instance lock on
the database:

| Command | Another bot running? | You get |
|---|---|---|
| `--tui` | no | **Full mode.** This process takes the lock, starts the trader and the WebSocket feed, and places orders (in production mode). |
| `--tui` | yes | **Monitor mode.** The lock is taken, so it falls back to read-only and logs `Service already running — starting in monitor mode (read-only)`. |
| `--monitor-only --tui` | either | **Monitor mode, always.** It never tries for the lock and skips the production secrets check. |

Use `--monitor-only` for anything that runs next to the service: an SSH session
on the Pi, an always-on display, the screen rotator. Plain `--tui` in monitor
mode is a fallback, and a fallback can lose a race: if the service is restarting
when you launch, plain `--tui` gets the lock and becomes the live trader.
`--monitor-only` cannot.

In monitor mode no strategy runs and no order can be placed. The dashboard opens
its own WebSocket for prices and polls the database every 3 seconds for new
trades, so a fill the service makes shows up within 3 seconds.

### On the Pi

Copy the whole line. It is one command:

```bash
# Production
cd /opt/cryptotrader && sudo -u cryptotrader venv/bin/python -m cryptotrader.main --monitor-only --tui

# Staging
cd /opt/cryptotrader-staging && sudo -u cryptotrader venv/bin/python -m cryptotrader.main --monitor-only --tui
```

| Part | Why it is there |
|---|---|
| `cd /opt/cryptotrader` | The bot finds `.env`, `config/` and the database relative to this directory. |
| `sudo -u cryptotrader` | `.env` and the database are mode `0600`, owned by `cryptotrader`. |
| `venv/bin/python` | The deploy's virtualenv holds the dependencies; the system Python does not. |
| `--monitor-only --tui` | Read-only. It can never take the lock from the running service. |

The three usual mistakes, and what each looks like:

| You typed | You see | Fix |
|---|---|---|
| `python -m cryptotrader.main …` | `ModuleNotFoundError: No module named 'pydantic'` | Use `venv/bin/python`. |
| `venv/bin/python -m cryptotrader.main …` | `PermissionError: [Errno 13] Permission denied: '.env'` | Put `sudo -u cryptotrader` in front. |
| `sudo -u cryptotrader` on its own line | `usage: sudo -h \| -K \| -k \| -V …` | Sudo needs the command on the same line. |

Over SSH, run it inside `tmux` so it survives a dropped connection:

```bash
tmux new -s trader
cd /opt/cryptotrader && sudo -u cryptotrader venv/bin/python -m cryptotrader.main --monitor-only --tui
# detach: ctrl-b d   ·   reattach: tmux attach -t trader
```

To put it on a monitor plugged into the Pi, start it on a virtual terminal:

```bash
sudo openvt -c 1 -f -s -- tmux new-session -s cryptotrader 'cd /opt/cryptotrader && venv/bin/python -m cryptotrader.main --monitor-only --tui --hide-stats'
```

`-c 1` picks tty1, `-f` takes it even if something is on it, `-s` switches the
screen to it. You can still attach from SSH with `tmux attach -t cryptotrader`.
For a display that cycles between this and other screens, see
`docs/screen-rotator.md` in the repository.

### Docker

```bash
make tui              # docker
make tui CTR=podman   # podman; handles the SELinux :Z label
```

## Reading the dashboard

The layout depends on the trading mode (`mode.active` in `config/settings.toml`),
not on whether you launched in full or monitor mode.

### Production mode

[![Production mode](img/tui-production.svg)](img/tui-production.svg)

Top row: Live Prices, Past 7 Days, **Account Balance**, Service Health. Below
them, Open Positions, then the Trade Log across the full width. The header shows
the mode and today's date.

### Test mode

[![Test mode](img/tui-test-mode.svg)](img/tui-test-mode.svg)

Account Balance is gone, since paper trading has no account to show. **Test
Statistics** sits beside the Trade Log instead, comparing the strategies that
all trade the same feed. Open Positions shows one row per pair *and* strategy,
because every strategy holds its own paper position.

## The panels

### Live Prices

One row per configured pair: `Bid`, `Ask`, `Last` and the time of the last
tick. Rows update in place on every tick from Kraken's WebSocket. If `Updated`
stops moving, the feed has stalled; check Service Health.

### Past 7 Days

Buys and sells per pair over the last seven days, with a TOTAL row. Read from
the database every 30 seconds. It counts only the active mode's trades, so paper
trades from a test run never show up as live activity in production.

### Account Balance *(production only)*

Your Kraken balances, fetched every 30 seconds with the API key. Fiat shows as
dollars, crypto to eight places, and dust below a display threshold is hidden.
If the call fails, the panel shows the error in red instead of a stale number.

### Service Health

| Line | Meaning |
|---|---|
| `Status` | `OK` only when the database and Kraken are both fine; otherwise `DEGRADED`. |
| `Uptime` | The service's uptime from its `/health` endpoint on port 8080. If that can't be reached, it is this TUI's own uptime. |
| `Deployed` | Deploy time and commit, from the `BUILD_INFO` file the deploy writes. |
| `Database` | Whether the SQLite file opens and answers. |
| `Kraken` | Kraken's own system status (`online`, `maintenance`, …), or `error` if it can't be reached. |

Checked every 30 seconds. On the Pi, `Status: OK` does not prove the clock is
right: after a power loss Kraken can reject orders while health still reads ok.
See the Operations page.

### Open Positions

What the trade log says is held right now, one row per pair and strategy, or
`flat` when nothing is.

| Column | Meaning |
|---|---|
| `Qty` | Open quantity after FIFO matching against sells. |
| `Entry` | Average price of the open lots. |
| `Held` | Time since the oldest open lot. |
| `Bid` | Current bid, re-marked on every tick. |
| `Unreal P&L` | What the sell would record if it filled at the bid now: net of the entry fees and a taker exit fee. Green or red by sign. |
| `Stop` | The strategy's stop-loss price, from its latest entry, with the bid's distance above it in brackets. |

The stop distance turns red inside 2% and goes negative once the bid is through
it. That can happen: the bollinger stop acts on the hourly **close**, not on a
tick, unless `stop_on_tick` is set. A `—` means no stop applies (strategies
without one, and manual buys).

Lots are re-read every 10 seconds and immediately when a trade arrives.

### Trade Log

Trades, deposits and refused orders, oldest at the top, newest at the bottom.
On start it loads the last 100 from the database and draws a
`── N historical · live below ──` divider, then appends live entries as they
happen. It keeps at most 500 lines. Production mode shows production trades only.

```
BUY   BTC/USD  0.00055 @  95579.84  [bollinger     ]  production  2026-11-29 04:00:00  bw: 4.21  P&L: +0.6600
DEPOSIT  A$800.00 → $524.80 USD  @ 0.6560  fee: -$1.57  2026-11-27 20:00:00  top-up
NO FUNDS BUY   ETH/USD  0.01600 @   4701.93  [bollinger     ]  production  2026-11-28 02:00:00
```

- Buys are green and sells red. `bw:` is the Bollinger band width at the signal,
  and `P&L:` is the realized result on a sell.

- Deposits are recorded by hand with `cryptotrader-deposit` (see below).

- A refused order starts with a red tag (`NO FUNDS`, `OVER CAP`, `LOSS CAP`,
  `NO POSN`, `BAL FAIL`, `NO FILL`, `HALTED`) and the order struck through. These
  are deliberately loud: a declined buy once caused an unbacked sell two days
  later, and nobody could see it here at the time.

Focus the log with `tab`, then scroll it with the arrow keys, `page up`/`page down`, `home` and `end`. Mouse input is switched off, because mouse reporting leaks escape codes over SSH.

### Test Statistics *(test mode only)*

One line per strategy, refreshed every 5 seconds:

```
threshold        B:6 S:5   80.0%  P&L +$9.4408
bollinger        B:6 S:4   50.0%  P&L +$1.3929
trend_pullback   no trades yet
```

Buys, sells, win rate and realized P&L. The win rate and P&L appear only after a
completed round trip; an open buy shows up straight away in the `B:` count.

### Status bar

`TZ: Local · Built: 2026-11-28 09:14` shows which timezone the log is in and when
the installed package was built. The footer under it lists the keys you can use.

## Keys

### Dashboard

| Key | Does |
|---|---|
| `t` | Switch log timestamps between local time and UTC |
| `g` | Open the 30-day price chart |
| `tab` / `shift+tab` | Move focus between panels |
| `ctrl+p` | Command palette (themes, keys, screenshot) |
| `ctrl+q` | Quit |

`ctrl+c` does **not** quit. Textual shows a reminder to press `ctrl+q`, so a
reflexive `ctrl+c` can't drop you out of a monitor by accident. Quitting a
monitor never affects the service; quitting a full-mode TUI stops the bot.

[![After pressing t: the log and status bar read UTC](img/tui-utc.svg)](img/tui-utc.svg)

### Showing and hiding panels

Each panel has a key that hides or shows it. Hidden panels keep updating in the
background, so a panel you bring back is current.

| Key | Panel | Start hidden with |
|---|---|---|
| `p` | Live Prices | `--hide-prices` |
| `w` | Past 7 Days | `--hide-weekly` |
| `b` | Account Balance | `--hide-balance` |
| `h` | Service Health | `--hide-health` |
| `o` | Open Positions | `--hide-positions` |
| `l` | Trade Log | `--hide-trades` |
| `s` | Test Statistics | `--hide-stats` |

These keys aren't listed in the footer. A key or flag for a panel the current
mode doesn't have (say `b` in test mode) does nothing. The remaining panels widen
to fill the space:

```bash
python -m cryptotrader.main --monitor-only --tui --hide-weekly --hide-health
```

[![Past 7 Days and Service Health hidden](img/tui-hidden-panels.svg)](img/tui-hidden-panels.svg)

### The 30-day chart

`g` opens a full-screen chart of the last 30 days of hourly closes for every
configured pair. The trade log's buys (▲ green) and sells (▼ red) are drawn on
the line where they happened, so you can see how good the entries and exits
were. It works in monitor mode.

By default every pair is on one axis as **% change from its first close**,
because BTC and SOL are three orders of magnitude apart: on one dollar axis,
SOL would be a flat line under BTC.

[![30-day chart, percent change](img/tui-chart-percent.svg)](img/tui-chart-percent.svg)

`a` switches to **absolute prices**, one panel per pair:

[![30-day chart, absolute prices](img/tui-chart-absolute.svg)](img/tui-chart-absolute.svg)

| Key | Does |
|---|---|
| `a` | Switch between % change and absolute prices |
| `r` | Refetch now, skipping the one-hour cache |
| `esc`, `g` or `q` | Back to the dashboard |

Prices come from Kraken's public OHLC endpoint, so no API key is needed: one
request per pair returns 720 hourly candles, exactly 30 days, cached for an
hour. The status line says where the data came from. If Kraken can't be
reached, the chart falls back to the candles the bot stored and adds a ⚠ line
saying so. Stored candles have gaps wherever the bot wasn't running.

## Where the data comes from

```
Full mode
  Kraken WS ─► Trader ─► TUI price queue ─► Live Prices, Open Positions (marks)
                    └──► TUI trade queue ─► Trade Log (live)

Monitor mode
  Kraken WS (its own, read-only) ─────────► Live Prices, Open Positions (marks)
  DB poller, every 3 s ─► trade queue ────► Trade Log (live)

Both modes
  SQLite (WAL, read-only) ─► Trade Log history · Past 7 Days (30 s)
                            Open Positions lots (10 s + on each trade)
                            Test Statistics (5 s)
  Kraken REST ─────────────► Account Balance (30 s) · 30-day chart (1 h cache)
  localhost:8080/health ───► Service Health uptime (30 s)
```

In full mode the trader sees every tick before the dashboard does. The
dashboard's queue holds 100 ticks; if the screen falls behind, ticks are dropped
from the display rather than slowing the trader.

Reading SQLite in WAL mode is safe next to the running bot, which is why any
number of monitors can watch one service.

## Recording deposits

AUD→USD top-ups are recorded by hand and appear in the Trade Log:

```bash
cryptotrader-deposit --aud 800.00 --usd 524.80
cryptotrader-deposit --aud 800.00 --usd 524.80 --fee 1.57 --notes "top-up"
cryptotrader-deposit --aud 800.00 --usd 524.80 --timestamp 2026-11-27T20:00:00
```

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Stray escape codes or garbage over SSH | Old terminal emulators. The TUI already forces `TERM=xterm-256color` and turns mouse reporting off; try another terminal or run inside `tmux`. |
| `Updated` frozen in Live Prices | The WebSocket feed has stalled. Check Service Health and the service log. |
| Account Balance shows a red error | The API key is missing or wrong, or Kraken is down. In monitor mode on the Pi, check you ran it as `cryptotrader`. |
| Trade Log empty at start | The configured database path has no trades in this mode, or you're in the wrong directory (`cd` first). |
| Chart shows ⚠ stored candles | Kraken's public API couldn't be reached. Press `r` to retry. |
| Monitor shows new trades a few seconds late | Expected: the DB poller runs every 3 seconds. |

## Regenerating the screenshots

```bash
uv run scripts/tui_screenshots.py
```

This drives the real app headless at 170×46 against a temporary database of
synthetic trades and a seeded random-walk price history. Kraken, the health
endpoint and the balance call are stubbed, so it needs no network and no
credentials. The script refuses to run unless the database it reads is the
temporary one: these images are published, and a screenshot must never show the
live account. Re-run it after any change to the TUI and commit the SVGs in
`docs/manual/img/`.
